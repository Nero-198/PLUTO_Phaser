import tempfile
import unittest
from pathlib import Path
import numpy as np
from spectrum_math import angle_grid, frequency_plan, welch_complex, rebin_psd
from angle_spectrum import parser, make_plan, phase_error_map, synthetic_iq


class SpectrumTests(unittest.TestCase):
    def test_full_grid_and_no_gaps(self):
        angles = angle_grid(-90, 90, 1)
        self.assertEqual(len(angles), 181)
        edges, tiles = frequency_plan()
        self.assertEqual(len(tiles), 13)
        self.assertEqual(edges[0], 2.4e9)
        self.assertEqual(edges[-1], 2.5e9)
        counts = np.zeros(len(edges)-1)
        for tile in tiles:
            counts[tile['first']:tile['last']] += 1
            self.assertGreaterEqual(tile['low_hz']-tile['lo_hz'], 1e6)
            self.assertLessEqual(tile['high_hz']-tile['lo_hz'], 9e6)
        np.testing.assert_equal(counts, 1)

    def test_complex_tone_power_and_frequency_sign(self):
        fs, nfft, amplitude = 25000000, 4096, 7
        t = np.arange(nfft*4)/fs
        tone = -301*fs/nfft
        f, mean, peak, frames = welch_complex(amplitude*np.exp(2j*np.pi*tone*t), fs, nfft)
        self.assertAlmostEqual(mean.sum()*fs/nfft, amplitude**2, places=9)
        self.assertAlmostEqual(f[mean.argmax()], tone)
        self.assertEqual(frames, 7)
        np.testing.assert_allclose(peak, mean, atol=1e-12)

    def test_white_noise_density_normalization(self):
        rng = np.random.default_rng(7)
        iq = (rng.normal(size=262144)+1j*rng.normal(size=262144))*3
        _, psd, _, _ = welch_complex(iq, 25000000, 4096)
        self.assertAlmostEqual(psd.sum()*25000000/4096, 18, delta=.2)

    def test_fractional_bin_conservation_and_flat_tile_seams(self):
        f = np.arange(-20., 21.)
        p = np.ones(len(f))*3
        edges = np.array([-10.25, -.3, 7.875])
        np.testing.assert_allclose(rebin_psd(f, p, edges), 3)
        p = np.arange(len(f), dtype=float)
        fine = rebin_psd(f, p, np.linspace(-10, 10, 81))
        coarse = rebin_psd(f, p, np.array([-10., 10.]))
        self.assertAlmostEqual(fine.sum()*.25, coarse[0]*20)
        with self.assertRaises(ValueError): rebin_psd(f, p, [-30, 10])

    def test_reject_invalid_and_dc_crossing_plans(self):
        for options in [['--angle-step','7'], ['--start-mhz','2399'], ['--tile-mhz','12'],
                        ['--bin-khz','1'], ['--nfft','3000'], ['--attenuation-db','15.1']]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                make_plan(parser().parse_args(options))

    def test_measured_phase_and_frequency_residual(self):
        a = parser().parse_args(['--angle-step','30'])
        angles, edges, tiles, tables = make_plan(a)
        frequencies = (edges[:-1]+edges[1:])/2
        residual = phase_error_map(a, angles, frequencies, tiles)
        self.assertEqual(residual.shape, (7, 2000))
        self.assertTrue(np.all(np.isfinite(residual)))
        center_residual = phase_error_map(a, angles, np.array([tile['steering_hz'] for tile in tiles]),
                                         [dict(tile, first=i, last=i+1) for i, tile in enumerate(tiles)])
        for i, tile in enumerate(tiles):
            np.testing.assert_allclose(center_residual[:, i], [p['error_deg'] for p in tile['phases']], atol=1e-10)
        self.assertEqual(tables[0]['frequency_hz'], 2404e6)
        self.assertEqual(tables[-1]['frequency_hz'], 2498e6)
        # Broadside uses equal zero command; no geometrical residual.
        np.testing.assert_allclose(residual[3], 0, atol=1e-10)

    def test_synthetic_source_maps_to_rf_and_constructive_setting(self):
        a = parser().parse_args(['--angle-start','20','--angle-stop','20','--samples','32768'])
        angles, edges, tiles, _ = make_plan(a)
        tile = tiles[1]  # 2408..2416 MHz covers the 2412.025 MHz test tone.
        iq = synthetic_iq(a, tile, tile['phases'][0], np.random.default_rng(9))
        f, psd, _, _ = welch_complex(iq, a.sample_rate, a.nfft)
        rf = f+tile['lo_hz']
        self.assertLess(abs(rf[psd.argmax()]-2412.025e6), a.sample_rate/a.nfft)
        self.assertAlmostEqual(psd.sum()*a.sample_rate/a.nfft, 2508, delta=25)


if __name__ == '__main__':
    unittest.main()
