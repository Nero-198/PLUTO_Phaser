from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import rx1_delay_sum as doa  # noqa: E402


def ideal_calibration(frequency_hz: float) -> doa.FrequencyCalibration:
    phase_response = [doa.wrap_degrees(-code * 22.5) for code in range(16)]
    amplitudes = [1.0 + 0.08 * math.cos(math.radians(code * 22.5)) for code in range(16)]
    amplitude_dbfs = [20.0 * math.log10(value) - 35.0 for value in amplitudes]
    weakest = min(amplitude_dbfs)
    attenuation = [doa.quantize_attenuation_db(10.0 + level - weakest) for level in amplitude_dbfs]
    effective_levels = [
        level - (command - 10.0) for level, command in zip(amplitude_dbfs, attenuation)
    ]
    effective = [10.0 ** (level / 20.0) for level in effective_levels]
    return doa.FrequencyCalibration(
        frequency_hz=frequency_hz,
        tx_gain_db=-70.0,
        leveling_attenuation_db=10.0,
        phase_response_deg={1: phase_response[:], 2: phase_response[:]},
        amplitude_dbfs={1: amplitude_dbfs[:], 2: amplitude_dbfs[:]},
        attenuation_commands_db={1: attenuation[:], 2: attenuation[:]},
        effective_amplitudes={1: effective[:], 2: effective[:]},
        phase_polarity={1: -1, 2: -1},
        zero_peak_phase_deg=20.0,
        positive_peak_phase_deg=0.0,
        tx_phase_polarity=1,
        phase_residual_deg=0.0,
        balance_error_db=max(effective_levels) - min(effective_levels),
        minimum_snr_db=40.0,
    )


class MathTests(unittest.TestCase):
    def test_angle_phase_round_trip_and_no_alias(self) -> None:
        config = doa.ExperimentConfig()
        for frequency_hz in config.frequencies_hz:
            for angle in config.target_angles_deg:
                phase = doa.phase_delay_degrees(frequency_hz, angle, config.spacing_m)
                self.assertLess(abs(phase), 180.0)
                recovered = doa.phase_to_angle_degrees(
                    frequency_hz, phase, config.spacing_m
                )
                self.assertAlmostEqual(recovered, angle, places=10)
        self.assertAlmostEqual(
            max(
                abs(doa.phase_delay_degrees(f, angle, config.spacing_m))
                for f in config.frequencies_hz
                for angle in config.target_angles_deg
            ),
            150.10384283916844,
            places=8,
        )

    def test_quantization_and_limits(self) -> None:
        self.assertEqual(doa.quantize_phase_degrees(11.24), 0.0)
        self.assertEqual(doa.quantize_phase_degrees(11.25), 22.5)
        self.assertEqual(doa.quantize_phase_degrees(-22.5), 337.5)
        self.assertEqual(doa.quantize_attenuation_db(10.24), 10.0)
        self.assertEqual(doa.quantize_attenuation_db(10.25), 10.5)
        self.assertEqual(doa.quantize_attenuation_db(-1.0), 0.0)
        self.assertEqual(doa.quantize_attenuation_db(100.0), 31.5)

    def test_complex_weight_uses_delay_conjugate(self) -> None:
        weight = doa.ComplexWeight.for_angle(2.45e9, 30.0, 0.05)
        expected_phase = -doa.phase_delay_degrees(2.45e9, 30.0, 0.05)
        self.assertAlmostEqual(
            doa.wrap_degrees(math.degrees(np.angle(weight.ch2))),
            expected_phase,
            places=10,
        )

    def test_arbitrary_complex_weight_quantizes_both_devices(self) -> None:
        desired = doa.ComplexWeight(
            np.exp(1j * math.radians(31.0)),
            0.5 * np.exp(1j * math.radians(-70.0)),
        )
        actual = doa.quantize_complex_weight(desired, base_attenuation_db=4.0)
        self.assertEqual(actual.phase_ch1_deg, 22.5)
        self.assertEqual(actual.phase_ch2_deg, 292.5)
        self.assertEqual(actual.attenuation_ch1_db, 4.0)
        self.assertEqual(actual.attenuation_ch2_db, 10.0)
        self.assertNotEqual(actual.effective_ch1, 0j)
        self.assertNotEqual(actual.effective_ch2, 0j)

    def test_tone_measurement(self) -> None:
        config = doa.ExperimentConfig()
        index = np.arange(config.sample_count)
        amplitude = 512.0
        samples = amplitude * np.exp(
            1j * 2 * np.pi * config.tone_frequency_hz * index / config.sample_rate_hz
        )
        result = doa.measure_tone(samples, config)
        self.assertAlmostEqual(result.tone_dbfs, -12.0411998266, places=6)
        self.assertEqual(result.clipped_samples, 0)
        self.assertGreater(result.snr_db, 200.0)


class WeightAndEstimatorTests(unittest.TestCase):
    def test_single_rx_relative_tx_sweep_recovers_both_phaser_channels(self) -> None:
        physical_response = [doa.wrap_degrees(-code * 22.5) for code in range(16)]
        offset = 37.0
        ch1_peaks = [doa.wrap_degrees(offset + phase) for phase in physical_response]
        ch2_peaks = [doa.wrap_degrees(offset - phase) for phase in physical_response]
        recovered_ch1 = doa._phase_response_from_peak_tx_phases(1, ch1_peaks)
        recovered_ch2 = doa._phase_response_from_peak_tx_phases(2, ch2_peaks)
        for expected, actual1, actual2 in zip(
            physical_response, recovered_ch1, recovered_ch2
        ):
            self.assertAlmostEqual(
                doa.circular_error_degrees(actual1, expected), 0.0, places=10
            )
            self.assertAlmostEqual(
                doa.circular_error_degrees(actual2, expected), 0.0, places=10
            )

    def test_varatt_compensates_phase_state_loss(self) -> None:
        config = doa.ExperimentConfig(frequencies_hz=(2.45e9,), target_angles_deg=(0.0,))
        calibration = ideal_calibration(2.45e9)
        weights = [
            doa.quantized_weight_for_code(config, calibration, code)
            for code in range(16)
        ]
        self.assertTrue(all(weight.phase_ch1_deg == 0.0 for weight in weights))
        self.assertEqual(
            [weight.phase_ch2_deg for weight in weights],
            [code * 22.5 for code in range(16)],
        )
        self.assertGreater(
            len({weight.attenuation_ch2_db for weight in weights}),
            1,
            "VarATT must change to compensate phase-state insertion loss",
        )
        effective = [abs(weight.effective_ch2) for weight in weights]
        spread_db = 20.0 * math.log10(max(effective) / min(effective))
        self.assertLessEqual(spread_db, 0.5 + 1.0e-9)

    def test_ideal_two_path_model_recovers_all_angles(self) -> None:
        frequency_hz = 2.45e9
        config = doa.ExperimentConfig(
            frequencies_hz=(frequency_hz,),
            target_angles_deg=tuple(float(value) for value in range(-90, 91, 15)),
        )
        frequency_calibration = ideal_calibration(frequency_hz)
        calibration = doa.CalibrationResult({frequency_hz: frequency_calibration}, [])
        path_offset = -frequency_calibration.zero_peak_phase_deg
        rows = []
        for target in config.target_angles_deg:
            injected = doa.phase_delay_degrees(frequency_hz, target, config.spacing_m)
            for code, scan_phase in enumerate(
                frequency_calibration.phase_response_deg[2]
            ):
                phase = math.radians(path_offset + injected + scan_phase)
                power = max(1.0e-20, abs(1.0 + np.exp(1j * phase)) ** 2)
                rows.append(
                    {
                        "frequency_hz": frequency_hz,
                        "target_angle_deg": target,
                        "phase_code": code,
                        "scan_phase_coordinate_deg": scan_phase,
                        "tone_dbfs": 10.0 * math.log10(power) - 40.0,
                    }
                )
        estimates = doa.estimate_doa(rows, calibration, config)
        self.assertEqual(len(estimates), len(config.target_angles_deg))
        for estimate in estimates:
            self.assertTrue(estimate.angle_valid)
            self.assertAlmostEqual(
                estimate.estimated_angle_deg, estimate.target_angle_deg, places=8
            )


class FakeFrontend:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def open(self) -> None:
        self.calls.append("open")

    def power_on_internal(self) -> None:
        self.calls.append("power_on")

    def set_lna(self, channel: int | str, enabled: bool) -> None:
        self.calls.append(f"lna:{channel}:{enabled}")

    def apply_weight(self, weight: doa.QuantizedWeight) -> None:
        self.calls.append("weight")

    def safe(self) -> None:
        self.calls.append("safe")

    def close(self) -> None:
        self.calls.append("close")


class FakePluto:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def connect(self) -> None:
        self.calls.append("connect")

    def set_frequency(self, frequency_hz: float) -> None:
        self.calls.append("frequency")

    def set_tx_gain(self, gain_db: float) -> None:
        self.calls.append(f"gain:{gain_db}")

    def start_cw(
        self,
        relative_phase_deg: float,
        active_channels: tuple[bool, bool] = (True, True),
    ) -> None:
        self.calls.append("start_cw")

    def capture(self) -> np.ndarray:
        return np.zeros(4096, dtype=np.complex64)

    def safe(self) -> None:
        self.calls.append("safe")

    def close(self) -> None:
        self.calls.append("close")


class SequencePluto(FakePluto):
    def __init__(self, captures: list[np.ndarray]) -> None:
        super().__init__()
        self.captures = list(captures)

    def capture(self) -> np.ndarray:
        if not self.captures:
            raise RuntimeError("capture sequence exhausted")
        return self.captures.pop(0)


class BufferTrackingSdr:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def rx_destroy_buffer(self) -> None:
        self.calls.append("destroy")

    def rx(self) -> np.ndarray:
        self.calls.append("rx")
        return np.zeros(4096, dtype=np.complex64)


class SafetyAndArtifactTests(unittest.TestCase):
    def test_pluto_capture_recreates_rx_buffer_before_every_read(self) -> None:
        adapter = doa.PlutoSession(doa.ExperimentConfig())
        fake_sdr = BufferTrackingSdr()
        adapter.sdr = fake_sdr
        adapter.capture()
        adapter.capture()
        self.assertEqual(fake_sdr.calls, ["destroy", "rx", "destroy", "rx"])

    def test_transient_clipped_buffer_is_saved_flushed_and_retried(self) -> None:
        config = doa.ExperimentConfig(
            frequencies_hz=(2.4e9,),
            target_angles_deg=(0.0,),
            transient_capture_retries=2,
            retry_flush_buffers=2,
        )
        index = np.arange(config.sample_count)
        good = (
            64.0
            * np.exp(
                1j
                * 2
                * np.pi
                * config.tone_frequency_hz
                * index
                / config.sample_rate_hz
            )
        ).astype(np.complex64)
        clipped = good.copy()
        clipped[:32] = 3000.0 + 3000.0j
        pluto = SequencePluto([clipped, good, good, good])
        session = doa.DelaySumSession(config, frontend=FakeFrontend(), pluto=pluto)
        with tempfile.TemporaryDirectory() as temporary:
            session.diagnostic_directory = Path(temporary)
            captures, measurements = doa._capture_repeats(session, 1)
            self.assertEqual(captures.shape, (1, config.sample_count))
            self.assertEqual(measurements[0].clipped_samples, 0)
            self.assertEqual(len(list(Path(temporary).glob("unsafe_capture_*.npy"))), 1)
            self.assertEqual(len(list(Path(temporary).glob("unsafe_capture_*.json"))), 1)

    def test_session_cleanup_after_exception(self) -> None:
        frontend = FakeFrontend()
        pluto = FakePluto()
        config = doa.ExperimentConfig(rf_connections_verified=True)
        with self.assertRaisesRegex(RuntimeError, "forced failure"):
            with doa.DelaySumSession(config, frontend=frontend, pluto=pluto) as session:
                session.arm()
                raise RuntimeError("forced failure")
        self.assertIn("safe", frontend.calls)
        self.assertIn("safe", pluto.calls)
        self.assertEqual(frontend.calls[-1], "close")
        self.assertEqual(pluto.calls[-1], "close")

    def test_unverified_session_cannot_arm(self) -> None:
        config = doa.ExperimentConfig(rf_connections_verified=False)
        with doa.DelaySumSession(
            config, frontend=FakeFrontend(), pluto=FakePluto()
        ) as session:
            with self.assertRaisesRegex(RuntimeError, "not verified"):
                session.arm()

    def test_dry_run_size(self) -> None:
        result = doa.dry_run(doa.ExperimentConfig())
        self.assertEqual(result["frequency_count"], 21)
        self.assertEqual(result["target_angle_count"], 13)
        self.assertEqual(result["weight_states"], 4368)
        self.assertEqual(result["capture_count"], 8736)
        self.assertFalse(result["spatial_aliasing"])

    def test_notebook_code_cells_compile_and_dry_run(self) -> None:
        notebook_path = ROOT / "experience" / "pluto_rx1_delay_sum_doa.ipynb"
        if not notebook_path.exists():
            self.skipTest("notebook has not been generated yet")
        notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
        for index, cell in enumerate(notebook["cells"]):
            if cell.get("cell_type") != "code":
                continue
            source = "".join(cell.get("source", []))
            compile(source, f"notebook-cell-{index}", "exec")

        namespace: dict[str, object] = {}
        setup_source = "".join(notebook["cells"][4]["source"])
        dry_run_source = "".join(notebook["cells"][6]["source"])
        exec(compile(setup_source, "notebook-setup", "exec"), namespace)
        exec(compile(dry_run_source, "notebook-dry-run", "exec"), namespace)
        self.assertEqual(namespace["preview"]["frequency_count"], 21)  # type: ignore[index]
        notebook_config = namespace["config"]
        self.assertEqual(notebook_config.external_rx_attenuation_db, 20.0)  # type: ignore[attr-defined]
        self.assertEqual(notebook_config.rx_gain_max_db, 71.0)  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
