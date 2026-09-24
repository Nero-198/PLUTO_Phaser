"""Measured-phase analog beam sweep x stitched RF spectrum, RX0 only.

Default: -90..90 degrees / 1 degree, 2400..2500 MHz / 50 kHz output bins.
Use --plan-only for an inspectable plan, --simulate for synthetic verification.
"""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import numpy as np

from beamformer import Hardware
from phase_table import DEFAULT_TABLE, load_table, angle_to_pair
from spectrum_math import angle_grid, frequency_plan, welch_complex, rebin_psd


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan-only', action='store_true')
    p.add_argument('--simulate', action='store_true')
    p.add_argument('--angle-start', type=float, default=-90)
    p.add_argument('--angle-stop', type=float, default=90)
    p.add_argument('--angle-step', type=float, default=1)
    p.add_argument('--start-mhz', type=float, default=2400)
    p.add_argument('--stop-mhz', type=float, default=2500)
    p.add_argument('--bin-khz', type=float, default=50)
    p.add_argument('--tile-mhz', type=float, default=8)
    p.add_argument('--spacing-m', type=float, default=.5)
    p.add_argument('--offset-deg', type=float, default=0,
                   help='Assumed constant CH2-CH1 fixed-path phase, not an automatic cable calibration')
    p.add_argument('--phase-table', type=Path, default=DEFAULT_TABLE)
    p.add_argument('--nfft', type=int, default=4096)
    p.add_argument('--samples', type=int, default=1048576)
    p.add_argument('--repeats', type=int, default=3)
    p.add_argument('--sample-rate', type=int, default=25000000)
    p.add_argument('--bandwidth', type=int, default=20000000)
    p.add_argument('--rx-gain', type=float, default=20)
    p.add_argument('--attenuation-db', type=float, default=15)
    p.add_argument('--lna', choices=['on', 'off'], default='on')
    p.add_argument('--settle-ms', type=float, default=30)
    p.add_argument('--port')
    p.add_argument('--uri', default='ip:192.168.2.1')
    p.add_argument('--libiio-dir', type=Path, default=Path(__file__).resolve().parents[1]/'tmp/libiio-v0.26/Windows-VS-2022-x64')
    p.add_argument('--save-iq', action='store_true', help='Also save complex64 IQ per shot (large)')
    p.add_argument('--seed', type=int, default=922)
    p.add_argument('--output', type=Path, default=Path(__file__).parent/'results')
    return p


def make_plan(a):
    angles = angle_grid(a.angle_start, a.angle_stop, a.angle_step)
    edges, tiles = frequency_plan(a.start_mhz*1e6, a.stop_mhz*1e6, a.bin_khz*1e3, a.tile_mhz*1e6)
    if not 2000000 <= a.sample_rate <= 30720000 or not 1000000 <= a.bandwidth <= min(20000000, a.sample_rate):
        raise ValueError('Invalid sample rate / RF bandwidth')
    if not 256 <= a.nfft <= 65536 or a.nfft & (a.nfft-1) or not a.nfft <= a.samples <= 4194304:
        raise ValueError('FFT must be a power of 2 in 256..65536; samples must be FFT length..4194304')
    if a.repeats < 1 or a.bin_khz*1000 < a.sample_rate/a.nfft:
        raise ValueError('Positive repeats and output bins >= FFT bin spacing required')
    if not np.isfinite(a.rx_gain) or not -3 <= a.rx_gain <= 71 or not 0 <= a.attenuation_db <= 31.5 or a.attenuation_db*2 != round(a.attenuation_db*2):
        raise ValueError('Invalid gain or 0.5 dB attenuator step')
    if not np.isfinite(a.settle_ms) or not 0 <= a.settle_ms <= 5000:
        raise ValueError('Settle time must be 0..5000 ms')
    tables = []
    for tile in tiles:
        lower, upper = tile['low_hz']-tile['lo_hz'], tile['high_hz']-tile['lo_hz']
        if lower < 500000 or upper > min(a.bandwidth/2-500000, a.sample_rate/2-500000):
            raise ValueError('RF tile must avoid LO by >=0.5 MHz and RF/Nyquist edges by >=0.5 MHz; reduce tile width')
        table = load_table(tile['steering_hz'], a.phase_table)
        tables.append(table)
        tile['phases'] = [dict(angle_deg=float(angle), **angle_to_pair(table, a.spacing_m, angle, a.offset_deg)) for angle in angles]
    shots = len(angles)*len(tiles)*a.repeats
    if a.repeats*len(angles)*(len(edges)-1) > 20000000:
        raise ValueError('Map too large; reduce repeats / frequency / angle resolution')
    return angles, edges, tiles, tables


def phase_error_map(a, angles, frequencies, tiles):
    """Predicted residual at each bin, NOT a new phase measurement."""
    low, high = load_table(2.4e9, a.phase_table), load_table(2.5e9, a.phase_table)
    error = np.full((len(angles), len(frequencies)), np.nan)
    for tile in tiles:
        sl = slice(tile['first'], tile['last'])
        f = frequencies[sl]
        for ai, pair in enumerate(tile['phases']):
            i = round(pair['ch1_command_deg']/22.5)
            j = 16+round(pair['ch2_command_deg']/22.5)
            relative = np.interp(f, [2.4e9, 2.5e9], [t['states'][j]['rf_phase_deg']-t['states'][i]['rf_phase_deg'] for t in (low, high)])
            target = -360*f*a.spacing_m/299792458*np.sin(np.deg2rad(angles[ai]))-a.offset_deg
            error[ai, sl] = (relative-target+180)%360-180
    return error


def synthetic_iq(a, tile, pair, rng):
    # Deterministic statistical test, not an 802.11 waveform or calibration.
    n = a.samples
    t = np.arange(n)/a.sample_rate
    iq = (rng.normal(size=n)+1j*rng.normal(size=n))*2
    for rf, source_angle in [(2412.025e6, 20), (2462.025e6, -30)]:
        offset = rf-tile['lo_hz']
        if abs(offset) < a.sample_rate*.45:
            table = load_table(rf, a.phase_table)
            i, j = round(pair['ch1_command_deg']/22.5), 16+round(pair['ch2_command_deg']/22.5)
            relative = table['states'][j]['rf_phase_deg']-table['states'][i]['rf_phase_deg']
            geometric = 360*rf*a.spacing_m/299792458*np.sin(np.deg2rad(source_angle))
            response = 1+np.exp(1j*np.deg2rad(geometric+relative))
            iq += 25*response*np.exp(2j*np.pi*offset*t)
    return iq


def acquire(a, out, meta, angles, edges, tiles, means, peaks):
    rng = np.random.default_rng(a.seed)
    signal_rng = np.random.default_rng(a.seed+1)
    h = None
    shot = 0
    fields = ['shot', 'round', 'tile', 'angle_index', 'angle_deg', 'capture_start_utc', 'capture_end_utc',
              'lo_hz', 'steering_hz', 'ch1_command_deg', 'ch2_command_deg', 'phase_error_center_deg',
              'fft_frames', 'clip_fraction', 'valid', 'spectrum_file']
    try:
        if not a.simulate:
            a.frequency_mhz = tiles[0]['lo_hz']/1e6
            a.receive_only_mute_tx = True
            h = Hardware(a)
            h.__enter__()
            h.sdr._rxadc.set_kernel_buffers_count(1)
            meta['actual_device_settings'] = h.actual
            meta['tx_muted'] = dict(gains=[h.sdr.tx_hardwaregain_chan0, h.sdr.tx_hardwaregain_chan1], dds_scales=h.sdr.dds_scales)
        with (out/'captures.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            for repeat in range(a.repeats):
                for ti in rng.permutation(len(tiles)):
                    tile = tiles[ti]
                    lo = tile['lo_hz']
                    if h:
                        h.sdr.rx_destroy_buffer()
                        h.sdr.rx_lo = lo
                        lo = int(h.sdr.rx_lo)
                        if abs(lo-tile['lo_hz']) > 100:
                            raise RuntimeError('LO readback mismatch')
                    for ai in rng.permutation(len(angles)):
                        pair = tile['phases'][ai]
                        if h:
                            h.front.set_phase(1, pair['ch1_command_deg'])
                            h.front.set_phase(2, pair['ch2_command_deg'])
                            time.sleep(a.settle_ms/1000)
                            h.sdr.rx_destroy_buffer()
                            h.capture()  # Discard one new buffer after LO/phase change.
                        start = utc()
                        iq = h.capture() if h else synthetic_iq(a, tile, pair, signal_rng)
                        end = utc()
                        clip = float(np.mean((abs(iq.real) >= 2047) | (abs(iq.imag) >= 2047)))
                        baseband, mean, peak, frames = welch_complex(iq, a.sample_rate, a.nfft)
                        rf = lo+baseband
                        filename = f'spectra/shot_{shot:06d}.npz'
                        np.savez_compressed(out/filename, frequency_hz=rf, omega_rad_s=2*np.pi*rf,
                                            mean_psd_counts2_hz=mean.astype('float32'),
                                            peak_frame_psd_counts2_hz=peak.astype('float32'))
                        if a.save_iq:
                            np.save(out/'spectra'/f'iq_{shot:06d}.npy', np.asarray(iq, dtype='complex64'))
                        writer.writerow(dict(shot=shot, round=repeat, tile=int(ti), angle_index=int(ai),
                                             angle_deg=float(angles[ai]), capture_start_utc=start, capture_end_utc=end,
                                             lo_hz=lo, steering_hz=tile['steering_hz'],
                                             ch1_command_deg=pair['ch1_command_deg'], ch2_command_deg=pair['ch2_command_deg'],
                                             phase_error_center_deg=pair['error_deg'], fft_frames=frames,
                                             clip_fraction=clip, valid=int(clip == 0), spectrum_file=filename))
                        stream.flush()
                        if clip:
                            raise RuntimeError('ADC clipping; rejected shot saved, excluded from map. Reduce gain / increase ATT.')
                        sl = slice(tile['first'], tile['last'])
                        dest_edges = edges[tile['first']:tile['last']+1]
                        means[repeat, ai, sl] = rebin_psd(rf, mean, dest_edges)
                        peaks[repeat, ai, sl] = rebin_psd(rf, peak, dest_edges)
                        means.flush(); peaks.flush()
                        shot += 1
                        meta['completed_shots'] = shot
                    meta.update(completed_shots=shot, updated_utc=utc())
                    write_json(out/'run.json', meta)
                    print(f'Round {repeat+1}/{a.repeats}, tile {ti+1}/{len(tiles)}, {shot}/{meta["planned_shots"]} captures', flush=True)
    finally:
        if h is not None:
            try:
                if h.front is not None and getattr(h.front, '_serial', None) is not None:
                    h.front.safe()
                    meta['frontend_final'] = h.front.command('STATUS')
                    if not all(part in meta['frontend_final'] for part in ['STATE=OFF', 'POWER=OFF', 'FAULT=NONE', 'CH1_LNA=OFF', 'CH2_LNA=OFF']):
                        raise RuntimeError('Unexpected shutdown status: '+meta['frontend_final'])
            except Exception as exc:
                meta['shutdown_status_error'] = str(exc)
            finally:
                h.__exit__(None, None, None)


def main(argv=None):
    p = parser()
    a = p.parse_args(argv)
    try:
        angles, edges, tiles, tables = make_plan(a)
        if not (a.plan_only or a.simulate) and not a.port:
            raise ValueError('Hardware run requires --port COMx')
    except (ValueError, OSError) as exc:
        p.error(str(exc))
    out = a.output/('angle_spectrum_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
    (out/'spectra').mkdir(parents=True, exist_ok=False)
    frequency = (edges[1:]+edges[:-1])/2
    phase_error = phase_error_map(a, angles, frequency, tiles)
    meta = dict(status='planned' if a.plan_only else 'running', simulation=a.simulate, started_utc=utc(),
                arguments={k:str(v) if isinstance(v, Path) else v for k,v in vars(a).items()},
                planned_shots=len(angles)*len(tiles)*a.repeats, completed_shots=0,
                fft_bin_spacing_hz=a.sample_rate/a.nfft, hann_enbw_hz=1.5*a.sample_rate/a.nfft,
                capture_duration_s=a.samples/a.sample_rate,
                raw_iq_bytes_if_enabled=len(angles)*len(tiles)*a.repeats*a.samples*8,
                max_predicted_phase_residual_deg=float(np.max(abs(phase_error))),
                units='two-sided PSD: ADC count^2/Hz; output bin power: ADC count^2; not calibrated dBm',
                angle_definition='Commanded steering angle relative to broadside, assumed CH2 incident phase +2*pi*f*d*sin(theta)/c. Physical sign, cable offset and absolute azimuth not calibrated.',
                acquisition='Sequential RF tiles and sequential angles; randomized complete rounds; not simultaneous 100 MHz',
                calibration='Historical per-channel zero-normalized phase table, interpolated at tile RF center. No amplitude or current-path calibration.',
                tables=tables, tiles=tiles,
                code_sha256={name:hashlib.sha256((Path(__file__).parent/name).read_bytes()).hexdigest()
                             for name in ['angle_spectrum.py','spectrum_math.py','spectrum_report.py','phase_table.py','beamformer.py']})
    write_json(out/'run.json', meta)
    write_json(out/'phase_plan.json', tiles)
    np.savez_compressed(out/'axes.npz', angle_deg=angles, frequency_hz=frequency,
                        frequency_edges_hz=edges, omega_rad_s=2*np.pi*frequency,
                        predicted_phase_residual_deg=phase_error)
    print(f'Results: {out.resolve()}\nPlan: {len(angles)} angles x {len(tiles)} RF tiles x {a.repeats} rounds; {len(frequency)} frequency bins', flush=True)
    if a.plan_only:
        return out
    shape = (a.repeats, len(angles), len(frequency))
    means = np.lib.format.open_memmap(out/'round_mean_psd.npy', mode='w+', dtype='float64', shape=shape)
    peaks = np.lib.format.open_memmap(out/'round_peak_psd.npy', mode='w+', dtype='float64', shape=shape)
    means[:] = np.nan; peaks[:] = np.nan
    means.flush(); peaks.flush()
    try:
        acquire(a, out, meta, angles, edges, tiles, means, peaks)
        if 'shutdown_status_error' in meta:
            raise RuntimeError(meta['shutdown_status_error'])
        meta['status'] = 'complete'
    except BaseException as exc:
        meta.update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed', error=repr(exc))
        raise
    finally:
        meta['finished_utc'] = utc()
        meta['valid_map_cells'] = int(np.isfinite(means).sum())
        write_json(out/'run.json', meta)
        from spectrum_report import build_report
        build_report(out)
        print(f'Report: {(out/"report.html").resolve()}', flush=True)
    return out


if __name__ == '__main__':
    main()
