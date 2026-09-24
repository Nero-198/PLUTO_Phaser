import copy
import unittest

import numpy as np

from analyze_repeatability import analyze, completed_cycles


class RepeatabilityTests(unittest.TestCase):
    def setUp(self):
        self.tiles = [dict(low_hz=2408e6, high_hz=2416e6, phases=[
            dict(angle_deg=a, ch1_command_deg=0, ch2_command_deg=i*90)
            for i,a in enumerate([-30,30])])]
        self.rows = [dict(position_id=0,cycle=c,tile_index=0,angle_index=i,
                          ch1_command_deg=0,ch2_command_deg=i*90,
                          valid=1,included_in_average=1,clip_fraction=0,
                          power_counts2=10**((10+i*6+c)/10),
                          start_utc=f'2026-09-25T00:00:{c*10+i*2:02d}+00:00',
                          end_utc=f'2026-09-25T00:00:{c*10+i*2+1:02d}+00:00')
                     for c in range(3) for i in range(2)]

    def test_known_repeat_variation_and_linear_mean(self):
        result=analyze(self.rows,dict(tiles=self.tiles),0,3)
        self.assertEqual(result['cycles'],[0,1,2])
        self.assertEqual(result['frames'],6)
        band=result['bands'][0]
        self.assertAlmostEqual(band['median_repeat_range_db'],2)
        self.assertAlmostEqual(band['between_setting_range_db'],6)
        self.assertAlmostEqual(band['mean_power_db'][0],10*np.log10(np.mean(10**(np.array([10,11,12])/10))))
        self.assertEqual(band['best_setting_by_cycle'],[1,1,1])

    def test_partial_and_duplicate_cycles_are_excluded(self):
        self.assertEqual(list(completed_cycles(self.rows[:-1],self.tiles,0)),[0,1])
        self.assertEqual(list(completed_cycles(self.rows+[self.rows[0]],self.tiles,0)),[1,2])

    def test_invalid_moving_clipping_and_command_mismatch(self):
        for field,value in [('valid',0),('included_in_average',0),('clip_fraction',.001),
                            ('power_counts2',0),('power_counts2',float('nan')),('ch2_command_deg',45)]:
            rows=copy.deepcopy(self.rows); rows[0][field]=value
            self.assertEqual(list(completed_cycles(rows,self.tiles,0)),[1,2],field)

    def test_position_and_recent_window(self):
        rows=copy.deepcopy(self.rows);rows[0]['position_id']=1
        self.assertEqual(list(completed_cycles(rows,self.tiles,0)),[1,2])
        self.assertEqual(analyze(self.rows,dict(tiles=self.tiles),0,2)['cycles'],[1,2])
        with self.assertRaises(ValueError):analyze(rows,dict(tiles=self.tiles),1,3)

    def test_band_density_accounts_for_bandwidth(self):
        tiles=copy.deepcopy(self.tiles)*2
        tiles[1]=copy.deepcopy(tiles[1]);tiles[1]['low_hz']=2496e6;tiles[1]['high_hz']=2500e6
        extra=copy.deepcopy(self.rows)
        for row in extra:row['tile_index']=1;row['power_counts2']/=2
        result=analyze(self.rows+extra,dict(tiles=tiles),0,3)
        self.assertAlmostEqual(result['bands'][0]['mean_band_density_db'],result['bands'][1]['mean_band_density_db'])


if __name__=='__main__':unittest.main()
