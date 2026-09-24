import csv
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from types import SimpleNamespace
import numpy as np
from live_engine import LiveEngine, plan_config
from live_gui import create_server


def until(fn, timeout=8):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        if fn(): return
        time.sleep(.02)
    raise AssertionError('Timed out')


class FakeHardware:
    clip = False
    fail_after = 0
    def __init__(self, a):
        self.a=a; self.calls=0; self.closed=False; self.safe_called=False
        self.actual={'sample_rate':a.sample_rate}
        self.sdr=SimpleNamespace(rx_lo=round(a.frequency_mhz*1e6), rx_destroy_buffer=lambda:None,
                                 _rxadc=SimpleNamespace(set_kernel_buffers_count=lambda n:None),
                                 _ctx=SimpleNamespace(set_timeout=lambda n:None),
                                 tx_hardwaregain_chan0=-89.75,tx_hardwaregain_chan1=-89.75,dds_scales=[0]*8)
        self.front=SimpleNamespace(_serial=object(),set_phase=lambda *args:None,safe=self.safe,
                                   command=lambda x:'OK STATE=OFF POWER=OFF FAULT=NONE CH1_LNA=OFF CH2_LNA=OFF')
    def safe(self): self.safe_called=True
    def __enter__(self): return self
    def __exit__(self,*args): self.safe(); self.closed=True
    def capture(self):
        self.calls+=1
        if self.fail_after and self.calls>self.fail_after: raise OSError('simulated unplug')
        amplitude=3000 if self.clip else 20
        return amplitude*np.exp(2j*np.pi*5e6*np.arange(self.a.samples)/self.a.sample_rate)


class LiveTests(unittest.TestCase):
    def test_endfire_plan_preserves_exact_directions_and_has_no_duplicates(self):
        for include_no_angle in (False,True):
            a,mode,angles,edges,tiles,tables=plan_config(dict(mode='pairs',spacing_m=.05,center_mhz=2412,
                representative_width_deg=3,include_no_angle=include_no_angle,include_endfire=True))
            phases=tiles[0]['phases']; summary=tiles[0]['selection']
            self.assertIn(-90,angles);self.assertIn(90,angles)
            self.assertEqual(len(phases),len({(p['ch1_command_deg'],p['ch2_command_deg']) for p in phases}))
            self.assertEqual(summary['endfire_settings'],2)
            self.assertEqual(len(phases),summary['angle_settings']+summary['endfire_settings']+summary['no_angle_selected'])
            if not include_no_angle:
                self.assertEqual(len(phases),34)
                self.assertTrue(np.all(np.isfinite(angles)))
                self.assertTrue(np.all(np.abs(angles)<=90))
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.engine=LiveEngine(self.temp.name)
    def tearDown(self):
        self.engine.stop()
        if self.engine.thread:self.engine.thread.join(8)
        self.temp.cleanup()
    def test_wide_uses_calibrated_pair_selection_at_each_band(self):
        a,mode,angles,edges,tiles,tables=plan_config({'mode':'wide','spacing_m':.05,'representative_width_deg':3,'include_endfire':True})
        self.assertEqual(len(tiles),13)
        self.assertEqual(len(angles),max(len(t['phases']) for t in tiles))
        for tile in tiles:
            center=tile['steering_hz']/1e6
            # The final 4 MHz tile has a different observation width, but the
            # phase selection at its RF center must equal single-band pairs.
            config={'mode':'pairs','center_mhz':min(center,2496),'spacing_m':.05,'representative_width_deg':3,'include_endfire':True}
            if center<=2496:self.assertEqual(tile['phases'],plan_config(config)[4][0]['phases'])
            self.assertTrue(any(p['ch1_command_deg']!=0 for p in tile['phases']))
            self.assertTrue(all(abs(p['angle_deg'])<=90 for p in tile['phases']))
        self.assertTrue(a.receive_only_mute_tx)
        self.assertEqual(edges[[0,-1]].tolist(),[2.4e9,2.5e9])
        self.assertTrue(all(t['sha256']==tables[0]['sha256'] for t in tables))
        for invalid in [{'center_mhz':2399},{'spacing_m':0},{'mode':'bad'},{'samples':17}]:
            with self.assertRaises(ValueError):plan_config(invalid)
    def test_wide_scan_finishes_angles_before_changing_frequency(self):
        e=self.engine;e.start({'simulate':True,'mode':'wide','spacing_m':.05,'representative_width_deg':20,'include_endfire':True,'samples':65536})
        first_count=len(e.tiles[0]['phases']);second_count=len(e.tiles[1]['phases'])
        until(lambda:e.total_frames>=first_count+second_count+1)
        state=e.snapshot()
        self.assertEqual(state['scan_cursor']['tile_count'],13)
        self.assertAlmostEqual(state['scan_cursor']['lo_mhz'],e.tiles[state['scan_cursor']['tile_index']]['lo_hz']/1e6)
        e.stop();e.thread.join(8)
        with (e.out/'frames.csv').open(newline='',encoding='utf-8') as f: rows=list(csv.DictReader(f))
        n=first_count+second_count
        self.assertEqual([(int(r['angle_index']),int(r['tile_index'])) for r in rows[:n]],
                         [(a,t) for t in range(2) for a in range(len(e.tiles[t]['phases']))])
        for r in rows:
            p=e.tiles[int(r['tile_index'])]['phases'][int(r['angle_index'])]
            self.assertAlmostEqual(float(r['angle_deg']),p['angle_deg'])

    def test_wide_band_local_axes_averages_and_saved_shape(self):
        e=self.engine;e.start({'simulate':True,'mode':'wide','spacing_m':.05,'representative_width_deg':3,'include_endfire':True,'samples':65536,'average_count':1})
        until(lambda:e.total_frames>=1);e.stop();e.thread.join(8)
        with e.lock:
            for ti,tile in enumerate(e.tiles):
                for ai in range(len(tile['phases'])):
                    e.count[ai,tile['first']:tile['last']]=1
                    e.window_count[ai,tile['first']:tile['last']]=1
                    e.window_sum[ai,tile['first']:tile['last']]=ti*100+ai+1
            for ti,tile in enumerate(e.tiles):
                s=e.snapshot(frequency_index=tile['first'],angle_index=999)
                self.assertEqual(s['selected_tile_index'],ti)
                self.assertEqual(len(s['angles']),len(tile['phases']))
                self.assertEqual(s['selected_angle_index'],len(tile['phases'])-1)
                self.assertEqual(s['phase_plan'],tile['phases'])
                self.assertEqual(s['average_progress']['min'],1)
                self.assertEqual(s['coverage'],1)
                self.assertEqual(s['average_progress']['complete_fraction'],1)
                for mapping in s['spectrum_settings']:
                    target=e.angle_by_tile[ti,len(tile['phases'])-1];candidate=e.angle_by_tile[mapping['tile_index']]
                    self.assertAlmostEqual(abs(mapping['angle_deg']-target),np.nanmin(abs(candidate-target)))
            e._checkpoint()
            with np.load(e.out/'axes.npz') as axes:
                np.testing.assert_equal(axes['angle_deg_by_tile'],e.angle_by_tile)
                np.testing.assert_equal(axes['valid_cells'],e.valid_cells)

    def test_single_band_never_retunes_lo_and_phase_matches_applied_pair(self):
        class TrackedSDR(SimpleNamespace):
            def __setattr__(self, name, value):
                if name == 'rx_lo' and hasattr(self, 'lo_writes'):
                    self.lo_writes.append(value)
                super().__setattr__(name, value)
        instances=[]
        def factory(a):
            h=FakeHardware(a)
            h.sdr=TrackedSDR(**vars(h.sdr));h.sdr.lo_writes=[]
            h.phase_writes=[]
            h.front.set_phase=lambda channel,value:h.phase_writes.append((channel,value))
            instances.append(h);return h
        e=LiveEngine(self.temp.name,hardware_factory=factory)
        try:
            e.start({'mode':'angle','angle_step':90,'samples':65536})
            until(lambda:e.cycles>=2)
            with e.lock:
                p=e.snapshot()['phase_state']
                self.assertEqual(p['state'],'acknowledged')
                self.assertTrue(all(p['ch'+str(ch)]==next(v for c,v in reversed(instances[0].phase_writes) if c==ch) for ch in (1,2)))
            self.assertEqual(instances[0].sdr.lo_writes,[])
        finally:
            e.stop();e.thread.join(8)
        self.assertEqual(e.snapshot()['phase_state']['state'],'safe')
        with (e.out/'frames.csv').open(newline='',encoding='utf-8') as f: rows=list(csv.DictReader(f))
        self.assertEqual([float(r['angle_deg']) for r in rows[:6]],[-90,0,90,-90,0,90])
        self.assertEqual(len(set(r['lo_hz'] for r in rows)),1)

    def test_discrete_phase_mode_scans_each_state_once(self):
        e=self.engine
        e.start({'mode':'phase','simulate':True,'samples':65536,'phase_states':16})
        until(lambda:e.cycles>=1)
        e.stop();e.thread.join(8)
        self.assertEqual(len(e.angles),16)
        with (e.out/'frames.csv').open(newline='',encoding='utf-8') as f: rows=list(csv.DictReader(f))
        first=rows[:16]
        self.assertTrue(all(float(r['ch1_command_deg'])==0 for r in rows))
        self.assertEqual(set(float(r['ch2_command_deg']) for r in first),set(np.arange(16)*22.5))
        self.assertEqual([float(r['angle_deg']) for r in first],e.angles.tolist())
        self.assertEqual(len(e.snapshot()['phase_plan']),16)

    def test_default_representative_scan_has_only_visible_angles(self):
        a,mode,angles,edges,tiles,tables=plan_config({'mode':'pairs','spacing_m':.05,'representative_width_deg':10})
        self.assertEqual(len(angles),16)
        self.assertTrue(np.all(np.isfinite(angles)))
        self.assertTrue(np.all(abs(angles)<=90))
        self.assertEqual(tiles[0]['selection']['no_angle_selected'],0)
        self.assertTrue(all(p['equivalent_angles_deg'] and all(abs(x)<=90 for x in p['equivalent_angles_deg']) for p in tiles[0]['phases']))

    def test_combined_pairs_retain_180_even_without_visible_solution(self):
        a,mode,angles,edges,tiles,tables=plan_config({'mode':'pairs','spacing_m':.05,'include_no_angle':True})
        self.assertEqual(len(angles),256)
        pair=next(p for p in tiles[0]['phases'] if p['ch1_command_deg']==0 and p['ch2_command_deg']==180)
        self.assertIsNone(pair['angle_deg'])
        self.assertEqual(pair['equivalent_angles_deg'],[])
        self.assertTrue(np.isnan(angles).any())

    def test_movement_and_position_boundaries_do_not_mix_means(self):
        e=self.engine;e.start({'simulate':True,'samples':65536,'label':'A'})
        until(lambda:e.total_frames>=4)
        with self.assertRaises(ValueError):e.start({'simulate':True})
        e.command('moving');until(lambda:e.moving)
        with e.lock: count=e.count.copy(); mean=e.mean.copy(); total=e.total_frames
        until(lambda:e.total_frames>=total+3)
        with e.lock:
            np.testing.assert_equal(e.count,count);np.testing.assert_equal(e.mean,mean)
        e.command('position','B');until(lambda:e.position_id==1 and e.position_frames>=2)
        with e.lock:
            self.assertFalse(e.moving);self.assertEqual(e.reference_label,'A')
            np.testing.assert_allclose(e.reference,mean)
        e.stop();e.thread.join(8)
        self.assertEqual(e.status,'stopped')
        positions=json.loads((e.out/'positions.json').read_text())
        self.assertEqual([p['label'] for p in positions],['A','B'])
        with (e.out/'frames.csv').open(encoding='utf-8') as stream:
            frames=list(csv.DictReader(stream))
        self.assertTrue(any(r['included_in_average']=='0' for r in frames))
        self.assertTrue(list((e.out/'spectra').glob('chunk_*.npz')))
        e.command('reference','0')  # Comparison remains available after stop.
        json.dumps(e.snapshot('delta'),allow_nan=False)

    def test_window_average_values_switching_isolation_and_saved_reference(self):
        e=self.engine
        e.start({'simulate':True,'mode':'wide','angle_step':90,'samples':65536,'average_count':5})
        until(lambda:e.total_frames>=1);e.stop();e.thread.join(8)
        with e.lock:
            e._reset_position()
            def add(ai,ti,value):
                tile=e.tiles[ti]
                e._add_average(ai,ti,np.full(tile['last']-tile['first'],float(value)))
            for value in range(1,11):add(0,0,value)
            add(0,1,100);add(1,0,50)
            avg=e._current_average()
            self.assertEqual(avg[0,0],8)  # Linear mean of 6,7,8,9,10.
            self.assertEqual(avg[0,e.tiles[1]['first']],100)
            self.assertEqual(avg[1,0],50)
            self.assertTrue(np.isnan(avg[2,0]))
            self.assertEqual(e.snapshot('mean')['spectrum'][0],round(float(10*np.log10(8)),3))
            e._set_reference('current');reference=e.reference.copy()
            e._set_average_count(10)
            self.assertEqual(e._current_average()[0,0],5.5)
            np.testing.assert_equal(e.reference,reference)
            self.assertEqual(e.reference_average_count,5)
            add(0,0,11)
            self.assertEqual(e._current_average()[0,0],6.5)
            e._set_average_count(0)
            self.assertEqual(e._current_average()[0,0],6)
            e._set_average_count(5);e._checkpoint()
            with np.load(e.out/'positions/position_0000.npz') as z:
                self.assertEqual(int(z['average_count']),5)
                self.assertEqual(z['average_counts'][0,0],5)
                self.assertEqual(z['valid_counts'][0,0],11)
                self.assertEqual(z['mean_psd_counts2_hz'][0,0],9)
            e._reset_position()
            self.assertFalse(e.recent)
            self.assertTrue(np.isnan(e._current_average()).all())
        for bad in (-1,51,1.5,'bad',None,True):
            with self.assertRaises(ValueError):e.command('average',bad)

    def test_moving_does_not_enter_window_and_average_changes_live(self):
        e=self.engine;e.start({'simulate':True,'samples':65536,'average_count':5})
        until(lambda:e.total_frames>=6)
        e.command('moving');until(lambda:e.moving)
        with e.lock:
            mean=e._current_average().copy();recent=len(e.recent[(0,0)]);total=e.total_frames
        until(lambda:e.total_frames>=total+2)
        with e.lock:
            np.testing.assert_equal(mean,e._current_average())
            self.assertEqual(len(e.recent[(0,0)]),recent)
        e.command('average',10);until(lambda:e.average_count==10)
        with e.lock:self.assertEqual(int(e.window_count[0,0]),min(recent,10))
        e.command('position','next');until(lambda:e.position_id==1 and e.position_frames>=1)
        self.assertEqual(e.average_count,10)
        self.assertLess(int(e.snapshot()['average_progress']['max']),10)
    def test_partial_scan_stays_missing_and_saves_on_stop(self):
        e=self.engine;e.start({'simulate':True,'samples':65536,'mode':'angle','angle_step':1})
        until(lambda:e.total_frames>=3);e.stop();e.thread.join(8)
        data=np.load(e.out/'positions/position_0000.npz')
        self.assertTrue(np.isnan(data['mean_psd_counts2_hz']).any())
        self.assertTrue(np.isfinite(data['mean_psd_counts2_hz']).any())
        self.assertLess(e.snapshot()['coverage'],1)
    def test_hardware_exception_and_clipping_close_and_safe(self):
        for clipping in (False,True):
            instances=[]
            def factory(a):
                h=FakeHardware(a);h.clip=clipping;h.fail_after=0 if clipping else 5;instances.append(h);return h
            e=LiveEngine(self.temp.name,hardware_factory=factory)
            e.start({'samples':65536})
            until(lambda:e.thread is not None and not e.thread.is_alive())
            self.assertEqual(e.status,'error');self.assertTrue(instances[0].safe_called);self.assertTrue(instances[0].closed)
            if clipping:self.assertEqual(int(e.count.sum()),0)
            self.assertIn('STATE=OFF',e.final_state)
            self.assertTrue((e.out/'session.json').exists())
    def test_http_start_requires_token_and_stop_works(self):
        server=create_server(self.engine,0)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base=f'http://127.0.0.1:{server.server_port}'
        try:
            page=urllib.request.urlopen(base).read().decode()
            token=re.search(r"const TOKEN='([^']+)'",page).group(1)
            def post(path,token_value):
                request=urllib.request.Request(base+'/api/'+path,data=b'{"simulate":true,"samples":65536}',headers={'X-Control-Token':token_value,'Content-Type':'application/json'})
                return urllib.request.urlopen(request).read()
            with self.assertRaises(urllib.error.HTTPError) as ctx:post('start','bad')
            self.assertEqual(ctx.exception.code,403)
            post('start',token);until(lambda:self.engine.total_frames>=2)
            state=json.load(urllib.request.urlopen(base+'/api/state'))
            self.assertTrue(state['simulation']);self.assertEqual(state['status'],'running')
            request=urllib.request.Request(base+'/api/average',data=b'{"count":5}',headers={'X-Control-Token':token,'Content-Type':'application/json'})
            urllib.request.urlopen(request).close()
            until(lambda:self.engine.average_count==5)
            bad=urllib.request.Request(base+'/api/average',data=b'{"count":5.5}',headers={'X-Control-Token':token,'Content-Type':'application/json'})
            with self.assertRaises(urllib.error.HTTPError) as invalid:urllib.request.urlopen(bad)
            self.assertEqual(invalid.exception.code,400)
            post('stop',token);self.engine.thread.join(8)
            self.assertEqual(self.engine.status,'stopped')
        finally:server.shutdown();server.server_close();thread.join(2)


if __name__=='__main__':unittest.main()
