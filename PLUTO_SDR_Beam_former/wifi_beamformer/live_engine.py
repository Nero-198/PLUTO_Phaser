"""Single-owner RX worker for the local live GUI. No GUI/browser dependencies."""
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
import csv
import json
import threading
import time
import numpy as np

from angle_spectrum import parser, make_plan, synthetic_iq, write_json
from beamformer import Hardware
from spectrum_math import welch_complex, rebin_psd, db10
from phase_table import single_channel_states, combined_channel_states, angle_to_pair, equivalent_angles, representative_states, endfire_states

ROOT = Path(__file__).resolve().parent
MAX_AVERAGES = 50


def average_count(value):
    try:
        count = int(value)
        if isinstance(value, bool) or float(value) != count or not 0 <= count <= MAX_AVERAGES:
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        raise ValueError('平均回数は0（累積）または1〜50の整数です') from None
    return count


def utc():
    return datetime.now(timezone.utc).isoformat()


def plan_config(config):
    a = parser().parse_args([])
    mode = config.get('mode', 'fixed')
    if mode not in ('fixed', 'angle', 'wide', 'phase', 'pairs'):
        raise ValueError('測定モードが不正です')
    allowed = {'spacing_m', 'offset_deg', 'rx_gain', 'attenuation_db', 'angle_step'}
    for name in allowed:
        if name in config:
            setattr(a, name, float(config[name]))
    a.samples = int(config.get('samples', 262144))
    if a.samples not in (65536, 262144, 1048576):
        raise ValueError('取得長は65536 / 262144 / 1048576から選んでください')
    a.simulate = bool(config.get('simulate', False))
    a.port = str(config.get('port', 'COM4'))[:100]
    a.uri = str(config.get('uri', 'usb:2.17.5'))[:200]
    a.lna = str(config.get('lna', 'on'))
    if a.lna not in ('on', 'off'):
        raise ValueError('LNA設定が不正です')
    a.repeats = 1
    if a.angle_step not in (1, 5, 10, 15, 30, 90):
        raise ValueError('方位刻みが不正です')
    if mode != 'wide':
        center = float(config.get('center_mhz', 2412))
        if not np.isfinite(center) or not 2404 <= center <= 2496:
            raise ValueError('中心周波数は2404〜2496 MHzにしてください')
        a.start_mhz, a.stop_mhz = center-4, center+4
    if mode == 'fixed':
        a.angle_start = a.angle_stop = float(config.get('angle_deg', 0))
    angles, edges, tiles, tables = make_plan(a)
    a.phase_states = int(config.get('phase_states',16))
    if a.phase_states not in (8,16): raise ValueError('位相状態数は8または16です')
    a.representative_width_deg = float(config.get('representative_width_deg',0))
    a.include_no_angle = bool(config.get('include_no_angle',False))
    a.include_endfire = bool(config.get('include_endfire',False))
    if mode in ('phase','pairs'):
        tiles[0]['phases'] = (combined_channel_states(tables[0],a.spacing_m,a.offset_deg) if mode=='pairs'
                              else single_channel_states(tables[0],a.spacing_m,a.offset_deg,a.phase_states))
        boundary = endfire_states(tiles[0]['phases'],tables[0]['frequency_hz'],a.spacing_m,a.offset_deg) if a.include_endfire else []
        tiles[0]['phases'],tiles[0]['selection'] = representative_states(
            tiles[0]['phases'],a.representative_width_deg,a.include_no_angle)
        boundary_keys = {(p['ch1_command_deg'],p['ch2_command_deg']) for p in boundary}
        replaced = sum((p['ch1_command_deg'],p['ch2_command_deg']) in boundary_keys for p in tiles[0]['phases'])
        tiles[0]['phases'] = sorted([p for p in tiles[0]['phases'] if (p['ch1_command_deg'],p['ch2_command_deg']) not in boundary_keys]+boundary,
                                   key=lambda p:float('inf') if p['angle_deg'] is None else p['angle_deg'])
        tiles[0]['selection'].update(endfire_settings=len(boundary), selected_settings=len(tiles[0]['phases']),
                                     no_angle_selected=tiles[0]['selection']['no_angle_selected']-replaced)
        angles = np.array([p['angle_deg'] for p in tiles[0]['phases']], dtype=float)
    else:
        for tile,table in zip(tiles,tables):
            tile['phases'] = [dict(angle_deg=float(angle),**angle_to_pair(table,a.spacing_m,angle,a.offset_deg,fixed_ch1=True)) for angle in angles]
    a.frequency_mhz = tiles[0]['lo_hz']/1e6
    a.receive_only_mute_tx = True
    a.average_count = average_count(config.get('average_count',0))
    return a, mode, angles, edges, tiles, tables


def finite_list(a):
    a = np.asarray(a)
    return np.where(np.isfinite(a), np.round(a, 3), None).tolist()


class LiveEngine:
    def __init__(self, output=ROOT/'results', hardware_factory=Hardware):
        self.output = Path(output)
        self.hardware_factory = hardware_factory
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.commands = deque()
        self.thread = None
        self.status = 'idle'
        self.error = ''
        self.final_state = ''
        self.last_heartbeat = time.monotonic()
        self.latest = None
        self.positions = []
        self.history = deque(maxlen=360)
        self.waterfall = deque(maxlen=120)
        self.reference = None
        self.reference_label = ''

    def start(self, config):
        args, mode, angles, edges, tiles, tables = plan_config(config)
        label = str(config.get('label', '位置A')).strip()[:80] or '位置A'
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError('測定中です。停止完了後に設定を変更してください')
            self.a, self.mode = args, mode
            self.angles, self.edges, self.tiles = angles, edges, tiles
            self.frequency = (edges[:-1]+edges[1:])/2
            self.out = self.output/('live_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
            (self.out/'positions').mkdir(parents=True)
            (self.out/'spectra').mkdir()
            write_json(self.out/'plan.json', dict(arguments={k:str(v) if isinstance(v, Path) else v for k,v in vars(args).items()},
                                                 mode=mode, fixed_ch1_command_deg=None if mode=='pairs' else 0,
                                                 scan_order='frequency_outer_angle_inner_ascending', tables=tables, tiles=tiles))
            np.savez_compressed(self.out/'axes.npz', angle_deg=angles, frequency_hz=self.frequency,
                                frequency_edges_hz=edges, omega_rad_s=2*np.pi*self.frequency)
            self.config = dict(config)
            self.average_count = args.average_count
            self.config['average_count'] = self.average_count
            self.reference_average_count = None
            self.positions, self.reference, self.reference_label = [], None, ''
            self.history.clear(); self.commands.clear(); self.stop_event.clear()
            self.waterfall.clear()
            self.error = ''; self.final_state = ''; self.total_frames = 0
            self.phase_state = None
            self.started = utc(); self.start_clock = time.monotonic()
            self.last_heartbeat = time.monotonic()
            self.position_id = 0; self.label = label
            self._reset_position()
            self.status = 'starting'
            self.thread = threading.Thread(target=self._run, name='pluto-live-rx', daemon=True)
            self.thread.start()

    def _reset_position(self):
        shape = (len(self.angles), len(self.frequency))
        self.latest = np.full(shape, np.nan)
        self.mean = np.zeros(shape)
        self.count = np.zeros(shape, dtype=np.int64)
        self.recent = {}
        self.window_sum = np.zeros(shape)
        self.window_count = np.zeros(shape, dtype=np.int64)
        self.updated = np.full(shape, np.nan)
        self.position_started = utc()
        self.position_frames = 0
        self.moving = False
        self.cycles = 0
        self.progress = 0
        self.last_frame = {}
        self.scan_cursor = None

    def _average_counts(self):
        return self.count if self.average_count == 0 else self.window_count

    def _current_average(self):
        if self.average_count == 0:
            return np.where(self.count > 0, self.mean, np.nan)
        return np.divide(self.window_sum,self.window_count,
                         out=np.full_like(self.window_sum,np.nan),where=self.window_count>0)

    def _add_average(self, ai, ti, p):
        tile=self.tiles[ti]; sl=slice(tile['first'],tile['last'])
        self.count[ai,sl] += 1
        self.mean[ai,sl] += (p-self.mean[ai,sl])/self.count[ai,sl]
        recent=self.recent.setdefault((ai,ti),deque(maxlen=MAX_AVERAGES))
        n=self.average_count
        if n:
            if len(recent)>=n: self.window_sum[ai,sl] -= recent[-n]
            self.window_sum[ai,sl] += p
            self.window_count[ai,sl] = min(len(recent)+1,n)
        recent.append(p.copy())

    def _set_average_count(self, value):
        self.average_count=average_count(value)
        self.config['average_count']=self.average_count
        self.window_sum.fill(0);self.window_count.fill(0)
        if self.average_count:
            for (ai,ti),recent in self.recent.items():
                tile=self.tiles[ti];sl=slice(tile['first'],tile['last'])
                selected=list(recent)[-self.average_count:]
                self.window_sum[ai,sl]=np.sum(selected,axis=0)
                self.window_count[ai,sl]=len(selected)

    def stop(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                self.status = 'stopping'
                self.stop_event.set()

    def command(self, kind, value=''):
        with self.lock:
            if kind == 'average':
                value = average_count(value)
                if self.latest is not None and (not self.thread or not self.thread.is_alive()):
                    self._set_average_count(value);self._checkpoint()
                    return
            if kind == 'reference' and self.latest is not None and (not self.thread or not self.thread.is_alive()):
                self._set_reference(str(value))
                return
            if not self.thread or not self.thread.is_alive() or self.stop_event.is_set():
                raise ValueError('測定を開始してください')
            if kind not in ('position', 'reference', 'save', 'moving','average'):
                raise ValueError('操作が不正です')
            value = str(value).strip()[:80]
            if kind == 'position' and not value:
                raise ValueError('位置名を入力してください')
            self.commands.append((kind, value))

    def _set_reference(self, value):
        if value == 'current':
            self._checkpoint()
            self.reference = self._current_average().copy()
            self.reference_average_count = self.average_count
            self.reference_label = self.label+'（固定した比較基準）'
        else:
            index = int(value)
            if not 0 <= index < len(self.positions):
                raise ValueError('比較する位置が見つかりません')
            with np.load(self.out/'positions'/self.positions[index]['file']) as z:
                self.reference = z['mean_psd_counts2_hz']
                self.reference_average_count = int(z['average_count']) if 'average_count' in z else 0
            self.reference_label = self.positions[index]['label']

    def _checkpoint(self):
        # Called only by worker under lock, never read half-written by the GUI.
        mean = self._current_average()
        filename = f'position_{self.position_id:04d}.npz'
        temporary = self.out/'positions'/(filename+'.tmp')
        with temporary.open('wb') as stream:
            np.savez_compressed(stream, mean_psd_counts2_hz=mean, last_psd_counts2_hz=self.latest,
                                average_count=self.average_count, average_counts=self._average_counts(),
                                cumulative_mean_psd_counts2_hz=np.where(self.count>0,self.mean,np.nan),
                                valid_counts=self.count, last_capture_unix_s=self.updated,
                                angle_deg=self.angles, frequency_hz=self.frequency,
                                omega_rad_s=2*np.pi*self.frequency)
        temporary.replace(self.out/'positions'/filename)
        entry = dict(id=self.position_id, label=self.label, frames=self.position_frames, cycles=self.cycles,
                     started_utc=self.position_started, saved_utc=utc(), file=filename,
                     coverage_fraction=float(np.mean(self.count > 0)))
        entry['average_count']=self.average_count
        if len(self.positions) <= self.position_id:
            self.positions.append(entry)
        else:
            self.positions[self.position_id] = entry
        write_json(self.out/'positions.json', self.positions)
        write_json(self.out/'session.json', dict(status=self.status, error=self.error, final_state=self.final_state,
                                                started_utc=self.started, updated_utc=utc(), mode=self.mode,
                                                total_frames=self.total_frames, simulation=self.a.simulate,
                                                average_count=self.average_count,
                                                output=str(self.out.resolve())))

    def _apply_commands(self, event_writer):
        restart = False
        with self.lock:
            while self.commands:
                kind, value = self.commands.popleft()
                if kind == 'position':
                    self._checkpoint()
                    self.reference = self._current_average().copy()
                    self.reference_average_count = self.average_count
                    self.reference_label = self.label
                    self.position_id += 1; self.label = value
                    self._reset_position()
                    restart = True
                elif kind == 'reference':
                    self._set_reference(value)
                elif kind == 'moving':
                    self._checkpoint()
                    self.moving = True
                elif kind == 'average':
                    self._set_average_count(value)
                    self._checkpoint()
                else:
                    self._checkpoint()
                event_writer.writerow([utc(), kind, self.position_id, self.label, value])
        return restart

    def _run(self):
        h = None
        chunk = []
        chunk_id = 0
        signal_rng = np.random.default_rng(924)
        last_setting = None
        actual_lo = None
        last_save = time.monotonic()

        def save_chunk():
            nonlocal chunk_id
            if not chunk:
                return
            # Dense local RF bins padded with NaN; first/last recover global bin indices.
            width = max(len(r[1]) for r in chunk)
            values = np.full((len(chunk), width), np.nan, dtype=np.float32)
            for index, (_, p) in enumerate(chunk):
                values[index, :len(p)] = p
            np.savez_compressed(self.out/'spectra'/f'chunk_{chunk_id:06d}.npz',
                                index=np.array([r[0] for r in chunk]), mean_psd_counts2_hz=values)
            chunk.clear(); chunk_id += 1

        try:
            if not self.a.simulate:
                h = self.hardware_factory(self.a)
                h.__enter__()
                h.sdr._ctx.set_timeout(3000)
                h.sdr._rxadc.set_kernel_buffers_count(1)
                actual_lo = int(h.sdr.rx_lo)
                write_json(self.out/'device.json', dict(actual=h.actual,
                           tx_gains=[h.sdr.tx_hardwaregain_chan0, h.sdr.tx_hardwaregain_chan1],
                           dds_scales=h.sdr.dds_scales))
            with self.lock:
                if not self.stop_event.is_set(): self.status = 'running'
            with (self.out/'frames.csv').open('w', newline='', encoding='utf-8') as frames_file, (self.out/'events.csv').open('w', newline='', encoding='utf-8') as events_file:
                writer = csv.writer(frames_file); events = csv.writer(events_file)
                writer.writerow(['frame', 'position_id', 'label', 'cycle', 'angle_index', 'angle_deg', 'tile_index',
                                 'start_utc', 'end_utc', 'lo_hz', 'ch1_command_deg', 'ch2_command_deg',
                                 'power_counts2', 'clip_fraction', 'valid', 'included_in_average', 'chunk_id', 'chunk_row'])
                events.writerow(['utc', 'event', 'position_id', 'label', 'value'])
                while not self.stop_event.is_set():
                    cycle_start = time.monotonic()
                    jobs = [(ti, ai) for ti in range(len(self.tiles)) for ai in range(len(self.angles))]
                    completed = True
                    for ji, (ti, ai) in enumerate(jobs):
                        if self.stop_event.is_set():
                            completed = False; break
                        if time.monotonic()-self.last_heartbeat > 60:
                            raise RuntimeError('GUIとの通信が60秒途切れたため測定を停止しました')
                        if self._apply_commands(events):
                            completed = False; break
                        events_file.flush()
                        tile = self.tiles[ti]; pair = tile['phases'][ai]
                        setting = (tile['lo_hz'], pair['ch1_command_deg'], pair['ch2_command_deg'])
                        lo = tile['lo_hz']
                        if h:
                            h.sdr.rx_destroy_buffer()  # Each plotted block is newly captured.
                            # Keep the synthesizer untouched during a horizontal scan.
                            if actual_lo is None or abs(actual_lo-lo) > 100:
                                h.sdr.rx_lo = lo
                                actual_lo = int(h.sdr.rx_lo)
                            with self.lock:
                                self.phase_state = None  # Do not show a stale pair during two serial writes.
                            for channel in (1, 2):
                                if last_setting is None or setting[channel] != last_setting[channel]:
                                    h.front.set_phase(channel, setting[channel])
                            lo = actual_lo
                            if abs(lo-tile['lo_hz']) > 100:
                                raise RuntimeError('LO周波数の読戻しが設定値と一致しません')
                        with self.lock:
                            self.scan_cursor = dict(angle_index=ai, angle_deg=pair['angle_deg'],
                                                    tile_index=ti, tile_count=len(self.tiles),
                                                    center_mhz=tile['steering_hz']/1e6)
                            self.phase_state = dict(ch1=setting[1], ch2=setting[2],
                                                    angle_deg=pair['angle_deg'], lo_hz=lo,
                                                    center_mhz=tile['steering_hz']/1e6,
                                                    relative_rf_deg=pair['actual_relative_deg'],
                                                    equivalent_angles_deg=equivalent_angles(tile['steering_hz'],self.a.spacing_m,pair['actual_relative_deg'],self.a.offset_deg),
                                                    response_peak_angles_deg=pair.get('response_peak_angles_deg',[]),
                                                    angle_kind=pair.get('angle_kind','constructive'),
                                                    state='simulation' if self.a.simulate else 'acknowledged',
                                                    unix_s=time.time())
                        if h and setting != last_setting:
                            if self.stop_event.wait(self.a.settle_ms/1000):
                                completed = False; break
                            h.capture()
                        start = utc()
                        iq = h.capture() if h else synthetic_iq(self.a, tile, pair, signal_rng)
                        ended = utc(); stamp = time.time()
                        last_setting = setting
                        clip = float(np.mean((abs(iq.real) >= 2047) | (abs(iq.imag) >= 2047)))
                        f, psd, _, _ = welch_complex(iq, self.a.sample_rate, self.a.nfft)
                        p = rebin_psd(lo+f, psd, self.edges[tile['first']:tile['last']+1])
                        power = float(np.sum(p)*self.a.bin_khz*1000)
                        writer.writerow([self.total_frames, self.position_id, self.label, self.cycles, ai, self.angles[ai], ti,
                                         start, ended, lo, setting[1], setting[2], power, clip, int(clip == 0), int(not self.moving and clip == 0), chunk_id, len(chunk)])
                        frames_file.flush()
                        if clip:
                            raise RuntimeError('ADCクリッピングを検出。RXゲインを下げるかATTを増やしてください。該当取得は平均から除外しました')
                        chunk.append(([self.total_frames, self.position_id, ai, ti, tile['first'], tile['last'], stamp], p.astype(np.float32)))
                        with self.lock:
                            sl = slice(tile['first'], tile['last'])
                            self.latest[ai, sl] = p
                            if not self.moving:
                                self._add_average(ai,ti,p)
                                self.position_frames += 1
                            self.updated[ai, sl] = stamp
                            self.total_frames += 1
                            self.progress = (ji+1)/len(jobs)
                            self.last_frame = dict(unix_s=stamp, angle_deg=pair['angle_deg'], lo_hz=lo,
                                                   center_mhz=tile['steering_hz']/1e6, power_db=float(db10(power)),
                                                   ch1=setting[1], ch2=setting[2], exposure_ms=self.a.samples/self.a.sample_rate*1000)
                            self.history.append([stamp, float(db10(power)), self.position_id])
                            if self.mode == 'fixed':
                                self.waterfall.append((stamp, self.position_id, p.copy()))
                        if len(chunk) >= 120: save_chunk()
                        if time.monotonic()-last_save > 5:
                            with self.lock: self._checkpoint()
                            last_save = time.monotonic()
                        if self.a.simulate: self.stop_event.wait(.05)
                    if completed and not self.moving:
                        with self.lock:
                            self.cycles += 1
                            self.cycle_seconds = time.monotonic()-cycle_start
                    if self.mode != 'fixed' and completed:
                        with self.lock: self._checkpoint()
        except BaseException as exc:
            with self.lock:
                self.error = str(exc)
                self.status = 'error'
        finally:
            if h:
                try:
                    if h.front and getattr(h.front, '_serial', None) is not None:
                        h.front.safe()
                        final = h.front.command('STATUS')
                        self.final_state = final
                        if not all(v in final for v in ['STATE=OFF', 'POWER=OFF', 'FAULT=NONE', 'CH1_LNA=OFF', 'CH2_LNA=OFF']):
                            raise RuntimeError('終了状態の確認に失敗: '+final)
                        with self.lock:
                            self.phase_state = dict(ch1=0.0, ch2=0.0, state='safe', unix_s=time.time())
                except Exception as exc:
                    with self.lock: self.phase_state = None
                    self.error = (self.error+' / '+str(exc)).strip(' /')
                    self.status = 'error'
                finally:
                    try: h.__exit__(None, None, None)
                    except Exception as exc:
                        self.error = str(exc); self.status = 'error'
            else:
                self.final_state = 'SIMULATION: hardware not accessed'
            try:
                save_chunk()
                with self.lock:
                    if self.status != 'error': self.status = 'stopped'
                    self._checkpoint()
            except Exception as exc:
                with self.lock:
                    self.status = 'error'; self.error = '保存エラー: '+str(exc)

    def snapshot(self, view='mean', angle_index=0, frequency_index=0):
        with self.lock:
            self.last_heartbeat = time.monotonic()
            result = dict(status=self.status, error=self.error, final_state=self.final_state,
                          positions=list(self.positions), reference_label=self.reference_label)
            if self.latest is None: return result
            mean = self._current_average()
            display = self.latest if view == 'last' else mean
            ai = max(0, min(int(angle_index), len(self.angles)-1))
            fi = max(0, min(int(frequency_index), len(self.frequency)-1))
            counts=self._average_counts()
            # Display aggregation is in linear power; full resolution is saved.
            step = max(1, int(np.ceil(len(self.frequency)/250)))
            def reduce(x):
                if x is None: return None
                groups = []
                for begin in range(0, x.shape[1], step):
                    a = x[:, begin:begin+step]
                    n = np.isfinite(a).sum(axis=1)
                    groups.append(np.divide(np.nansum(a, axis=1), n, out=np.full(len(n), np.nan), where=n > 0))
                return np.array(groups).T
            compressed = reduce(display)
            if view == 'delta':
                reference = reduce(self.reference)
                plot = db10(compressed)-db10(reference) if reference is not None else np.full_like(compressed, np.nan)
            else: plot = db10(compressed)
            result.update(mode=self.mode, simulation=self.a.simulate, output=str(self.out.resolve()), label=self.label,
                          average_count=self.average_count,reference_average_count=self.reference_average_count,
                          average_progress=dict(min=int(counts.min()),max=int(counts.max()),
                                                selected=int(counts[ai,fi]),
                                                complete_fraction=float(np.mean(counts>=self.average_count)) if self.average_count else None),
                          moving=self.moving, selected_angle_index=ai, selected_frequency_index=fi,
                          position_id=self.position_id, frames=self.position_frames, total_frames=self.total_frames,
                          cycles=self.cycles, progress=self.progress, coverage=float(np.mean(self.count > 0)),
                          cycle_seconds=getattr(self, 'cycle_seconds', None),
                          elapsed_s=time.monotonic()-self.start_clock,
                          angles=finite_list(self.angles), frequency_mhz=(self.frequency/1e6).tolist(),
                          heat_frequency_mhz=[float(np.mean(self.frequency[i:i+step])/1e6) for i in range(0,len(self.frequency),step)],
                          heat=finite_list(plot), spectrum=finite_list(db10(display[ai])),
                          reference_spectrum=finite_list(db10(self.reference[ai])) if self.reference is not None else None,
                          angle_response=finite_list(db10(display[:, fi])),
                          reference_angle_response=finite_list(db10(self.reference[:, fi])) if self.reference is not None else None,
                          history=list(self.history), last_frame=self.last_frame, scan_cursor=self.scan_cursor,
                          phase_state=self.phase_state, configuration=self.config,
                          phase_plan=self.tiles[0]['phases'] if self.mode in ('phase','pairs') else [],
                          selection_summary=self.tiles[0].get('selection'),
                          waterfall=finite_list(db10(np.array([r[2] for r in self.waterfall]))) if self.waterfall else [],
                          waterfall_times=[r[0] for r in self.waterfall],
                          waterfall_positions=[r[1] for r in self.waterfall],
                          pending=bool(self.commands), settings=dict(spacing_m=self.a.spacing_m, angle_step=self.a.angle_step,
                                                                    rx_gain=self.a.rx_gain, attenuation_db=self.a.attenuation_db))
            return result
