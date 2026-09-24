import tempfile
import time
import unittest
from unittest.mock import patch
import numpy as np
from live_engine import LiveEngine


class TimeMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.e=LiveEngine(self.temp.name)
        self.e.start(dict(mode='angle',angle_step=90,simulate=True,samples=65536,average_count=3))
        deadline=time.monotonic()+5
        while self.e.total_frames<1 and time.monotonic()<deadline:time.sleep(.01)
        self.e.stop();self.e.thread.join(5)
        self.assertFalse(self.e.thread.is_alive())
        self.e._reset_position()
        self.p=np.ones(160)

    def tearDown(self):
        self.e.stop()
        if self.e.thread:self.e.thread.join(5)
        self.temp.cleanup()

    def test_window_timestamps_follow_actual_average_membership(self):
        e=self.e
        for i in range(1,9):e._add_average(0,0,self.p*i,i*10,i*10+2)
        for count,first in [(3,60),(5,40),(0,10),(1,80)]:
            e._set_average_count(count)
            f,l=e._average_time_bounds()
            self.assertEqual(f[0,0],first);self.assertEqual(l[0,0],82)
            r=e._freshness_snapshot(0,0,0,'mean')['selected_average']
            self.assertEqual(r['span_seconds'],82-first)
        e._checkpoint()
        with np.load(e.out/'positions/position_0000.npz') as z:
            self.assertEqual(z['average_oldest_unix_s'][0,0],80)
            self.assertEqual(z['average_newest_unix_s'][0,0],82)
            self.assertTrue(np.isnan(z['average_oldest_unix_s'][1,0]))

    def test_cumulative_origin_survives_bounded_recent_history(self):
        e=self.e;e._set_average_count(0)
        for i in range(1,56):e._add_average(0,0,self.p,i,i+.2)
        self.assertEqual(e._average_time_bounds()[0][0,0],1)
        self.assertEqual(len(e.recent_times[(0,0)]),50)
        e._set_average_count(50)
        self.assertEqual(e._average_time_bounds()[0][0,0],6)

    def test_moving_latest_data_does_not_change_average_time(self):
        e=self.e;e._add_average(0,0,self.p,100,101)
        e.moving=True;e.latest_started[0,:]=200;e.updated[0,:]=201
        f=e._freshness_snapshot(0,0,0,'last')
        self.assertEqual(f['selected_display']['newest_unix_s'],201)
        self.assertEqual(f['selected_average']['newest_unix_s'],101)
        self.assertEqual(f['bands'][0]['received_settings'],1)
        self.assertEqual(f['bands'][0]['total_settings'],3)
        self.assertEqual(e._freshness_snapshot(1,0,0,'mean')['selected_display'],None)

    def test_eta_reset_first_cycle_completed_cycle_and_stopped(self):
        e=self.e;e.status='running';e.cycle_active=True
        e.cycle_started_monotonic=100;e.cycle_done=2;e.cycle_last_completed_monotonic=104
        with patch('live_engine.time.monotonic',return_value=104):
            self.assertIsNone(e._scan_timing_snapshot()['estimated_cycle_seconds'])
        e.cycle_done=3;e.cycle_last_completed_monotonic=106
        with patch('live_engine.time.monotonic',return_value=106):
            s=e._scan_timing_snapshot()
        self.assertEqual(s['estimated_cycle_seconds'],6)
        self.assertEqual(s['estimate_source'],'partial_first_cycle')
        self.assertIsNone(s['last_complete_seconds'])
        e.cycle_seconds=6;e.cycle_history.extend([6,9,12]);e.cycle_done=1
        with patch('live_engine.time.monotonic',return_value=102):
            s=e._scan_timing_snapshot()
        self.assertEqual(s['estimated_cycle_seconds'],9)
        self.assertEqual(s['remaining_seconds'],7)
        e.status='stopped'
        self.assertIsNone(e._scan_timing_snapshot()['remaining_seconds'])
        e._reset_position()
        self.assertIsNone(e.cycle_seconds)
        self.assertIsNone(e._scan_timing_snapshot()['estimated_cycle_seconds'])
        self.assertIsNone(e._freshness_snapshot(0,0,0,'mean')['position_average'])

    def test_fill_eta_accounts_for_local_counts_and_next_job(self):
        e=self.e;e.status='running';e.cycle_active=True;e.cycle_done=1
        e.cycle_started_monotonic=100;e.cycle_seconds=6;e.cycle_history.append(6)
        for ai,n in enumerate([3,2,1]):
            for j in range(n):e._add_average(ai,0,self.p,10+j,11+j)
        # Next job is row 1. Row 2 needs 2 captures: 5 jobs, 2 seconds each.
        with patch('live_engine.time.monotonic',return_value=102):
            self.assertEqual(e._scan_timing_snapshot()['average_ready_eta_seconds'],10)
        e.moving=True;self.assertIsNone(e._scan_timing_snapshot()['average_ready_eta_seconds'])
        e.moving=False;e._set_average_count(0)
        self.assertIsNone(e._scan_timing_snapshot()['average_ready_eta_seconds'])
