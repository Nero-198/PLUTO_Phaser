import unittest
import numpy as np
from core import C, power_metrics, steering_phase
from beamformer import Simulation, parser


class CoreTests(unittest.TestCase):
    def test_steering_cancels_arrival(self):
        for polarity in [-1, 1]:
            requested, quantized = steering_phase(2.437e9, .05, 30, 41, polarity)
            arrival = 360 * 2.437e9 * .05 / C * .5 + 41
            residual = (arrival + polarity * requested + 180) % 360 - 180
            self.assertAlmostEqual(residual, 0)
            self.assertLessEqual(abs((quantized - requested + 180) % 360 - 180), 11.25)

    def test_parseval_and_dc(self):
        x = 13 * np.exp(2j * np.pi * 100 * np.arange(4096) / 4096) + 50
        power, clipping = power_metrics(x, 4096, 4096)
        self.assertAlmostEqual(power, 169)
        self.assertEqual(clipping, 0)
        self.assertLess(power_metrics(x, 4096, 100)[0], 1e-20)

    def test_clipping(self):
        self.assertEqual(power_metrics(np.full(32, 2047 + 0j), 100, 100)[1], 1)

    def test_invalid_geometry(self):
        for spacing in [0, .07, float('nan')]:
            with self.assertRaises(ValueError):
                steering_phase(2.437e9, spacing, 0)

    def test_broadband_scan_peak(self):
        args = parser().parse_args(['scan', '--simulate'])
        device = Simulation(args)
        powers = []
        for phase in np.arange(16) * 22.5:
            device.phase(phase)
            powers.append(power_metrics(device.capture(), args.sample_rate, args.bandwidth)[0])
        self.assertEqual(int(np.argmax(powers)) * 22.5, 292.5)
        self.assertGreater(max(powers) / min(powers), 1000)


if __name__ == '__main__':
    unittest.main()
