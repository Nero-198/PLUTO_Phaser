from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import measure_wilkinson_phase_tinysa as phase_measurement  # noqa: E402


class PhaseGridTests(unittest.TestCase):
    def test_coarse_grid_covers_circle_without_duplicate_360(self) -> None:
        self.assertEqual(
            phase_measurement.coarse_phase_grid(10.0),
            [float(value) for value in range(0, 360, 10)],
        )

    def test_local_grid_wraps_around_zero(self) -> None:
        phases = phase_measurement.local_phase_grid(0.0, 1.0, 0.1)
        self.assertEqual(len(phases), 21)
        self.assertAlmostEqual(phases[0], 359.0)
        self.assertAlmostEqual(phases[10], 0.0)
        self.assertAlmostEqual(phases[-1], 1.0)

    def test_peak_null_separation(self) -> None:
        self.assertAlmostEqual(
            phase_measurement.circular_separation_deg(62.6, 242.6), 180.0
        )


class ScanRawTests(unittest.TestCase):
    def test_scanraw_round_trip(self) -> None:
        expected = [-101.25, -73.0, -32.875]
        frame = phase_measurement.make_synthetic_scanraw_frame(
            expected, phase_measurement.DEFAULT_TINYSA_ZERO_DBM
        )
        measured = phase_measurement.parse_scanraw_frame(
            frame,
            len(expected),
            zero_dbm=phase_measurement.DEFAULT_TINYSA_ZERO_DBM,
        )
        np.testing.assert_allclose(measured, expected, atol=1.0 / 32.0)

    def test_scanraw_rejects_bad_marker(self) -> None:
        frame = bytearray(
            phase_measurement.make_synthetic_scanraw_frame(
                [-50.0], phase_measurement.DEFAULT_TINYSA_ZERO_DBM
            )
        )
        frame[1] = ord("y")
        with self.assertRaisesRegex(ValueError, "missing its x marker"):
            phase_measurement.parse_scanraw_frame(bytes(frame), 1)

    def test_firmware_frequency_grid_uses_exclusive_stop(self) -> None:
        frequencies = phase_measurement.scan_frequencies(100, 200, 4)
        np.testing.assert_allclose(frequencies, [100.0, 125.0, 150.0, 175.0])

    def test_text_scan_parser_ignores_echo_and_prompt(self) -> None:
        response = (
            "scan 100 200 3 3\r\n"
            "100 -9.500000e+01 0.0\r\n"
            "150 -4.250000e+01 0.0\r\n"
            "200 -9.700000e+01 0.0\r\n"
            "ch> "
        )
        frequencies, levels = phase_measurement.parse_scan_response(response, 3)
        np.testing.assert_allclose(frequencies, [100.0, 150.0, 200.0])
        np.testing.assert_allclose(levels, [-95.0, -42.5, -97.0])

    def test_text_scan_parser_removes_firmware_colon_artifact(self) -> None:
        response = (
            "100 -9.500000e+01 0.0\r\n"
            "1:50 -4.250000e+01 0.0\r\n"
            "200 -9.700000e+01 0.0\r\n"
        )
        frequencies, levels = phase_measurement.parse_scan_response(response, 3)
        np.testing.assert_allclose(frequencies, [100.0, 150.0, 200.0])
        np.testing.assert_allclose(levels, [-95.0, -42.5, -97.0])


class ConfigurationTests(unittest.TestCase):
    def test_default_buffer_contains_exact_500_cycles(self) -> None:
        config = phase_measurement.MeasurementConfig()
        cycles = config.sample_count * config.tone_hz / config.sample_rate_hz
        self.assertEqual(cycles, 500.0)
        self.assertEqual(config.rf_tone_hz, 2_413_000_000)

    def test_rejects_discontinuous_cyclic_buffer(self) -> None:
        with self.assertRaisesRegex(ValueError, "seamless cyclic buffer"):
            phase_measurement.MeasurementConfig(sample_count=16_384)

    def test_rejects_unsafe_tx_gain(self) -> None:
        with self.assertRaisesRegex(ValueError, "TX0 gain"):
            phase_measurement.MeasurementConfig(tx0_gain_db=-5.0)

    def test_expected_power_math_is_finite(self) -> None:
        config = phase_measurement.MeasurementConfig()
        estimated_output = -42.5 + config.external_attenuation_db
        self.assertTrue(math.isfinite(estimated_output))
        self.assertAlmostEqual(estimated_output, -32.5)


class _FakeSdr:
    def __init__(self) -> None:
        self.dds_scales: list[float] = []
        self.dds_enabled: list[int] = []
        self.dds_frequencies: list[int] = []
        self.dds_phases: list[int] = []
        self.tx_hardwaregain_chan0 = phase_measurement.SAFE_TX_GAIN_DB
        self.tx_hardwaregain_chan1 = phase_measurement.SAFE_TX_GAIN_DB

    def tx_destroy_buffer(self) -> None:
        return None


class PlutoTransmitterTests(unittest.TestCase):
    def test_dds_start_does_not_arm_external_sync_gate(self) -> None:
        transmitter = phase_measurement.PlutoTransmitter(
            phase_measurement.MeasurementConfig(
                tx_source="dds",
                tx1_gain_db=-28.75,
            )
        )
        transmitter.sdr = _FakeSdr()

        with patch.object(transmitter, "_arm_tx_sync") as arm_sync:
            transmitter.start(62.5, active_tx0=True, active_tx1=True)

        arm_sync.assert_not_called()
        self.assertEqual(transmitter.sdr.tx_hardwaregain_chan0, -30.0)
        self.assertEqual(transmitter.sdr.tx_hardwaregain_chan1, -28.75)
        self.assertEqual(transmitter.sdr.dds_scales[0], 0.5)
        self.assertEqual(transmitter.sdr.dds_scales[4], 0.5)


if __name__ == "__main__":
    unittest.main()
