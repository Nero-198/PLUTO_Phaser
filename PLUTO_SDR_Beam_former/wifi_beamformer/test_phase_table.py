import unittest
import numpy as np
from phase_table import load_table,select_pair,angle_to_pair,wrap,single_channel_states,equivalent_angles,combined_channel_states,representative_states,endfire_states


class TableTests(unittest.TestCase):
    def test_endfire_is_actual_constrained_array_factor_maximum(self):
        for spacing in (.05,.5,.02):
            for offset in (0,37,-170):
                states=combined_channel_states(load_table(2.412e9),spacing,offset)
                selected=endfire_states(states,2.412e9,spacing,offset)
                self.assertLessEqual(len(selected),2)
                k=360*2.412e9*spacing/299792458
                grid=np.linspace(-90,90,18001)
                for p in selected:
                    self.assertEqual(p['equivalent_angles_deg'],[])
                    response=np.cos(np.deg2rad(k*np.sin(np.deg2rad(grid))+p['actual_relative_deg']+offset))
                    for angle in p['response_peak_angles_deg']:
                        self.assertIn(angle,(-90,90))
                        at_edge=np.cos(np.deg2rad(k*np.sin(np.deg2rad(angle))+p['actual_relative_deg']+offset))
                        self.assertAlmostEqual(at_edge,float(response.max()),places=8)
        chosen=endfire_states(combined_channel_states(load_table(2.412e9),.05),2.412e9,.05)
        self.assertEqual({p['angle_deg'] for p in chosen},{-90,90})
        self.assertTrue(all(p['ideal_coherent_loss_db']>-.03 for p in chosen))

    def test_zero_and_sign(self):
        t=load_table(2.4e9)
        self.assertEqual(t['states'][0]['rf_phase_deg'],0)
        self.assertEqual(t['states'][16]['rf_phase_deg'],0)
        self.assertAlmostEqual(t['states'][4]['rf_phase_deg'],-90.827)

    def test_interpolation(self):
        lo=load_table(2.4e9);hi=load_table(2.5e9);mid=load_table(2.412e9)
        for i in range(32):self.assertAlmostEqual(mid['states'][i]['rf_phase_deg'],lo['states'][i]['rf_phase_deg']*.88+hi['states'][i]['rf_phase_deg']*.12)

    def test_pairs_optimal(self):
        t=load_table(2.412e9)
        for target in np.arange(16)*22.5:
            p=select_pair(t,target)
            errors=[abs(wrap(b['rf_phase_deg']-a['rf_phase_deg']-target)) for a in t['states'][:16] for b in t['states'][16:]]
            self.assertAlmostEqual(abs(p['error_deg']),min(errors))
            self.assertLess(abs(p['error_deg']),3)

    def test_wide_spacing_supported_without_unique_doa(self):
        p=angle_to_pair(load_table(2.412e9),.5,30)
        self.assertAlmostEqual(p['target_relative_deg'],wrap(-360*2.412e9*.5*.5/299792458))
        self.assertLess(abs(p['error_deg']),11.25)

    def test_no_extrapolation(self):
        with self.assertRaises(ValueError):load_table(2.6e9)

    def test_single_channel_states_inverse_and_aliases(self):
        table=load_table(2.412e9)
        for count in (8,16):
            states=single_channel_states(table,.5,state_count=count)
            self.assertEqual(len(states),count)
            self.assertEqual(len(set(p['ch2_command_deg'] for p in states)),count)
            self.assertTrue(all(p['ch1_command_deg']==0 for p in states))
            self.assertEqual([p['angle_deg'] for p in states],sorted(p['angle_deg'] for p in states))
            for p in states:
                for angle in p['equivalent_angles_deg']:
                    phase=360*2.412e9*.5/299792458*np.sin(np.deg2rad(angle))
                    self.assertAlmostEqual(wrap(phase+p['actual_relative_deg']),0,places=9)
        self.assertEqual(len(equivalent_angles(2.412e9,.5,0)),9)
        self.assertEqual(equivalent_angles(2.412e9,.05,0),[0.0])
        self.assertEqual(equivalent_angles(2.412e9,.001,180),[])

    def test_all_command_pairs_include_180_difference(self):
        states=combined_channel_states(load_table(2.412e9),.5)
        self.assertEqual(len(states),256)
        self.assertEqual(len(set((p['ch1_command_deg'],p['ch2_command_deg']) for p in states)),256)
        self.assertEqual(sum(abs(wrap(p['ch2_command_deg']-p['ch1_command_deg']))==180 for p in states),16)
        for p in states:
            for angle in p['equivalent_angles_deg']:
                self.assertAlmostEqual(wrap(360*2.412e9*.5/299792458*np.sin(np.deg2rad(angle))+p['actual_relative_deg']),0,places=9)

    def test_representatives_cover_bins_with_real_nearest_settings(self):
        for spacing in (.05,.5):
            states=combined_channel_states(load_table(2.412e9),spacing)
            selected,summary=representative_states(states,10,True)
            self.assertEqual(len(set((p['ch1_command_deg'],p['ch2_command_deg']) for p in selected)),len(selected))
            all_angles=[angle for p in states for angle in p['equivalent_angles_deg']]
            centers={10*int(np.floor(angle/10+.5)) for angle in all_angles}
            self.assertEqual({b['center_deg'] for p in selected for b in p.get('representative_bins',[])},centers)
            for p in selected:
                for b in p.get('representative_bins',[]):
                    self.assertIn(b['angle_deg'],p['equivalent_angles_deg'])
                    candidates=[x for x in all_angles if 10*int(np.floor(x/10+.5))==b['center_deg']]
                    self.assertAlmostEqual(abs(b['angle_deg']-b['center_deg']),min(abs(x-b['center_deg']) for x in candidates))
            self.assertEqual(summary['no_angle_selected'],sum(not p['equivalent_angles_deg'] for p in states))
            fast,stats=representative_states(states,10,False)
            self.assertTrue(all(p['angle_deg'] is not None for p in fast))
        with self.assertRaises(ValueError):representative_states(states,float('nan'))


if __name__=='__main__':unittest.main()
