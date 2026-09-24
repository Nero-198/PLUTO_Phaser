"""Keep the browser's historical phase data tied to the receiver calibration."""
import json
from pathlib import Path
import re
import unittest

from phase_table import load_table


class BrowserPhaseTableTests(unittest.TestCase):
    def test_export_matches_source_and_unwrapped_channel_phases(self):
        source = Path(__file__).with_name('live_view.js').read_text(encoding='utf-8')
        table = json.loads(re.search(r'const BEAM_PHASE_TABLE=(.*);', source).group(1))
        for fi, frequency in enumerate([table['low_hz'], table['high_hz']]):
            actual = load_table(frequency)
            self.assertEqual(table['sha256'], actual['sha256'])
            for channel in range(2):
                self.assertEqual(table['phase_deg'][fi][channel],
                                 [s['rf_phase_deg'] for s in actual['states'][channel*16:(channel+1)*16]])
        # Interior frequencies must follow the backend's unwrapped interpolation,
        # for every pair (including phase states beyond 180 degrees).
        for frequency in [2.404e9, 2.450025e9, 2.498e9]:
            actual = load_table(frequency)['states']
            t = (frequency-table['low_hz'])/(table['high_hz']-table['low_hz'])
            for a in range(16):
                for b in range(16):
                    phases = [table['phase_deg'][0][ch][code]*(1-t) +
                              table['phase_deg'][1][ch][code]*t
                              for ch,code in [(0,a),(1,b)]]
                    self.assertAlmostEqual(phases[1]-phases[0],
                                           actual[16+b]['rf_phase_deg']-actual[a]['rf_phase_deg'], places=10)


if __name__ == '__main__':
    unittest.main()
