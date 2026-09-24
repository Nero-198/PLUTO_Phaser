#!/usr/bin/env python3
"""Two-transmitter, single-receiver delay-and-sum DoA experiment.

The module is intentionally importable without ADALM-Pluto or the RP2040
connected.  Hardware-only dependencies are imported lazily, which keeps the
math, serialization, and synthetic tests usable on development machines.

Physical signal path::

    Pluto Tx1 -> frontend CH1 --\
                                 Wilkinson combiner -> Pluto Rx1
    Pluto Tx2 -> frontend CH2 --/

The two Pluto transmit channels synthesize an incoming two-element wavefront.
The MAPS phase shifters and PE4302 attenuators implement the receive weights.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Protocol, Sequence

import numpy as np


SPEED_OF_LIGHT_M_S = 299_792_458.0
PHASE_STEP_DEG = 22.5
ATTENUATION_STEP_DB = 0.5
MAX_ATTENUATION_DB = 31.5
ADC_FULL_SCALE = 2048.0
_LIBIIO_DLL_HANDLE: Any = None


def prepare_libiio_windows(directory: Path | None = None) -> Path | None:
    """Register the bundled libiio DLL directory for pylibiio on Windows.

    pylibiio 0.25 calls ``ctypes.util.find_library('libiio.dll')`` before
    loading the library.  ``os.add_dll_directory`` affects ``LoadLibrary`` but
    not that lookup, so the directory must also be present in ``PATH``.
    """

    global _LIBIIO_DLL_HANDLE
    if os.name != "nt":
        return None
    candidate = (
        Path(directory)
        if directory is not None
        else Path(__file__).resolve().parents[1]
        / "tmp"
        / "libiio-v0.26"
        / "Windows-VS-2022-x64"
    )
    candidate = candidate.resolve()
    if not (candidate / "libiio.dll").is_file():
        raise FileNotFoundError(f"libiio.dll was not found in {candidate}")
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    normalized = {os.path.normcase(os.path.abspath(entry)) for entry in path_entries if entry}
    if os.path.normcase(str(candidate)) not in normalized:
        os.environ["PATH"] = str(candidate) + os.pathsep + os.environ.get("PATH", "")
    if _LIBIIO_DLL_HANDLE is None and hasattr(os, "add_dll_directory"):
        _LIBIIO_DLL_HANDLE = os.add_dll_directory(str(candidate))
    return candidate


def _default_frequencies() -> tuple[float, ...]:
    return tuple(float(value) for value in range(2_400_000_000, 2_500_000_001, 5_000_000))


def _default_angles() -> tuple[float, ...]:
    return tuple(float(value) for value in range(-90, 91, 15))


def wrap_degrees(value: float) -> float:
    """Wrap an angle to [-180, 180)."""

    return (float(value) + 180.0) % 360.0 - 180.0


def circular_error_degrees(measured: float, expected: float) -> float:
    return wrap_degrees(measured - expected)


def delay_seconds(angle_deg: float, spacing_m: float) -> float:
    return float(spacing_m) * math.sin(math.radians(float(angle_deg))) / SPEED_OF_LIGHT_M_S


def phase_delay_degrees(frequency_hz: float, angle_deg: float, spacing_m: float) -> float:
    """Return the unwrapped inter-element phase delay in degrees."""

    return 360.0 * float(frequency_hz) * delay_seconds(angle_deg, spacing_m)


def phase_to_angle_degrees(
    frequency_hz: float,
    phase_deg: float,
    spacing_m: float,
    *,
    tolerance: float = 1.0e-9,
) -> float:
    denominator = 360.0 * float(frequency_hz) * float(spacing_m) / SPEED_OF_LIGHT_M_S
    if denominator <= 0.0:
        raise ValueError("frequency_hz and spacing_m must be positive")
    sine_value = float(phase_deg) / denominator
    if abs(sine_value) > 1.0 + tolerance:
        raise ValueError(f"phase {phase_deg} deg is outside the visible region")
    return math.degrees(math.asin(max(-1.0, min(1.0, sine_value))))


def amplitude_from_attenuation(attenuation_db: float) -> float:
    return 10.0 ** (-float(attenuation_db) / 20.0)


def quantize_phase_degrees(phase_deg: float) -> float:
    steps = int(math.floor((float(phase_deg) % 360.0) / PHASE_STEP_DEG + 0.5)) % 16
    return steps * PHASE_STEP_DEG


def quantize_attenuation_db(attenuation_db: float) -> float:
    clipped = max(0.0, min(MAX_ATTENUATION_DB, float(attenuation_db)))
    steps = int(math.floor(clipped / ATTENUATION_STEP_DB + 0.5))
    return steps * ATTENUATION_STEP_DB


def quantize_complex_weight(
    weight: ComplexWeight,
    *,
    base_attenuation_db: float = 0.0,
) -> QuantizedWeight:
    """Convert an arbitrary two-channel complex weight to nominal RF commands.

    The largest requested magnitude receives ``base_attenuation_db`` and the
    other channel is attenuated relative to it.  Live measurements should use
    :func:`quantized_weight_for_code`, which additionally applies the measured
    phase-state and path calibration.
    """

    magnitudes = (abs(weight.ch1), abs(weight.ch2))
    reference = max(magnitudes)
    if reference <= 0.0:
        raise ValueError("at least one complex weight must be non-zero")

    def attenuation(magnitude: float) -> float:
        if magnitude <= 0.0:
            return MAX_ATTENUATION_DB
        return quantize_attenuation_db(
            base_attenuation_db - 20.0 * math.log10(magnitude / reference)
        )

    phase1 = quantize_phase_degrees(math.degrees(np.angle(weight.ch1)))
    phase2 = quantize_phase_degrees(math.degrees(np.angle(weight.ch2)))
    attenuation1 = attenuation(magnitudes[0])
    attenuation2 = attenuation(magnitudes[1])
    return QuantizedWeight(
        desired=weight,
        phase_ch1_deg=phase1,
        phase_ch2_deg=phase2,
        attenuation_ch1_db=attenuation1,
        attenuation_ch2_db=attenuation2,
        effective_ch1=amplitude_from_attenuation(attenuation1)
        * np.exp(1j * math.radians(phase1)),
        effective_ch2=amplitude_from_attenuation(attenuation2)
        * np.exp(1j * math.radians(phase2)),
    )


@dataclass(frozen=True)
class ExperimentConfig:
    frequencies_hz: tuple[float, ...] = field(default_factory=_default_frequencies)
    target_angles_deg: tuple[float, ...] = field(default_factory=_default_angles)
    spacing_m: float = 0.050
    sample_rate_hz: int = 8_000_000
    tone_frequency_hz: int = 1_000_000
    rf_bandwidth_hz: int = 4_000_000
    sample_count: int = 4096
    repeats: int = 2
    calibration_repeats: int = 2
    rx_gain_db: float = 30.0
    rx_gain_max_db: float = 60.0
    external_rx_attenuation_db: float = 0.0
    tx_gain_start_db: float = -89.0
    tx_gain_max_db: float = -60.0
    dds_scale: float = 0.05
    target_branch_dbfs: float = -36.0
    abort_level_dbfs: float = -12.0
    minimum_snr_db: float = 15.0
    maximum_balance_error_db: float = 1.0
    maximum_phase_residual_deg: float = 10.0
    settle_time_s: float = 0.020
    keepalive_interval_s: float = 0.5
    transient_capture_retries: int = 2
    retry_flush_buffers: int = 2
    serial_port: str = "COM4"
    pluto_uri: str = "ip:192.168.2.1"
    output_root: Path = Path("captures")
    rf_connections_verified: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "frequencies_hz", tuple(float(x) for x in self.frequencies_hz))
        object.__setattr__(self, "target_angles_deg", tuple(float(x) for x in self.target_angles_deg))
        object.__setattr__(self, "output_root", Path(self.output_root))
        if not self.frequencies_hz or any(f <= 0.0 for f in self.frequencies_hz):
            raise ValueError("frequencies_hz must contain positive values")
        if not self.target_angles_deg or any(abs(a) > 90.0 for a in self.target_angles_deg):
            raise ValueError("target angles must be within [-90, 90] degrees")
        if self.spacing_m <= 0.0:
            raise ValueError("spacing_m must be positive")
        if self.sample_count < 4096:
            raise ValueError("sample_count must be at least 4096")
        if self.repeats < 1 or self.calibration_repeats < 1:
            raise ValueError("capture repeat counts must be positive")
        if self.transient_capture_retries < 0 or self.retry_flush_buffers < 0:
            raise ValueError("capture retry settings must be non-negative")
        if not 0.0 < self.tone_frequency_hz < self.sample_rate_hz / 2:
            raise ValueError("tone_frequency_hz must be inside Nyquist")
        if self.tx_gain_start_db > self.tx_gain_max_db or self.tx_gain_max_db > -60.0:
            raise ValueError("Tx gain range must start low and may not exceed -60 dB")
        if not -3.0 <= self.rx_gain_db <= self.rx_gain_max_db <= 71.0:
            raise ValueError("Rx gain range must stay within the AD9361 manual gain range")
        if not 0.0 <= self.external_rx_attenuation_db <= 100.0:
            raise ValueError("external_rx_attenuation_db must be in [0, 100] dB")
        if not 0.0 < self.dds_scale <= 0.05:
            raise ValueError("dds_scale must be in (0, 0.05]")
        maximum_phase = max(
            abs(phase_delay_degrees(f, angle, self.spacing_m))
            for f in self.frequencies_hz
            for angle in self.target_angles_deg
        )
        if maximum_phase >= 180.0:
            raise ValueError(
                "array spacing aliases at one or more configured frequency/angle points"
            )

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["output_root"] = str(self.output_root)
        result["frequencies_hz"] = list(self.frequencies_hz)
        result["target_angles_deg"] = list(self.target_angles_deg)
        return result


@dataclass(frozen=True)
class ComplexWeight:
    ch1: complex
    ch2: complex

    @classmethod
    def for_angle(
        cls,
        frequency_hz: float,
        angle_deg: float,
        spacing_m: float,
        amplitudes: tuple[float, float] = (1.0, 1.0),
    ) -> "ComplexWeight":
        phase = math.radians(phase_delay_degrees(frequency_hz, angle_deg, spacing_m))
        return cls(
            complex(float(amplitudes[0]), 0.0),
            float(amplitudes[1]) * np.exp(-1j * phase),
        )


@dataclass(frozen=True)
class QuantizedWeight:
    desired: ComplexWeight
    phase_ch1_deg: float
    phase_ch2_deg: float
    attenuation_ch1_db: float
    attenuation_ch2_db: float
    effective_ch1: complex
    effective_ch2: complex
    steering_angle_deg: float | None = None

    def to_row(self) -> dict[str, Any]:
        return {
            "desired_ch1_real": self.desired.ch1.real,
            "desired_ch1_imag": self.desired.ch1.imag,
            "desired_ch2_real": self.desired.ch2.real,
            "desired_ch2_imag": self.desired.ch2.imag,
            "phase_ch1_deg": self.phase_ch1_deg,
            "phase_ch2_deg": self.phase_ch2_deg,
            "attenuation_ch1_db": self.attenuation_ch1_db,
            "attenuation_ch2_db": self.attenuation_ch2_db,
            "effective_ch1_real": self.effective_ch1.real,
            "effective_ch1_imag": self.effective_ch1.imag,
            "effective_ch2_real": self.effective_ch2.real,
            "effective_ch2_imag": self.effective_ch2.imag,
            "steering_angle_deg": self.steering_angle_deg,
        }


@dataclass(frozen=True)
class ToneMeasurement:
    phasor: complex
    tone_dbfs: float
    noise_dbfs: float
    snr_db: float
    peak_code: float
    clipped_samples: int


@dataclass
class FrequencyCalibration:
    frequency_hz: float
    tx_gain_db: float
    leveling_attenuation_db: float
    phase_response_deg: dict[int, list[float]]
    amplitude_dbfs: dict[int, list[float]]
    attenuation_commands_db: dict[int, list[float]]
    effective_amplitudes: dict[int, list[float]]
    phase_polarity: dict[int, int]
    zero_peak_phase_deg: float
    positive_peak_phase_deg: float
    tx_phase_polarity: int
    phase_residual_deg: float
    balance_error_db: float
    minimum_snr_db: float
    rx_gain_db: float = 30.0

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        for key in (
            "phase_response_deg",
            "amplitude_dbfs",
            "attenuation_commands_db",
            "effective_amplitudes",
            "phase_polarity",
        ):
            result[key] = {str(k): v for k, v in result[key].items()}
        return result


@dataclass
class CalibrationResult:
    frequencies: dict[float, FrequencyCalibration]
    rows: list[dict[str, Any]]

    def for_frequency(self, frequency_hz: float) -> FrequencyCalibration:
        try:
            return self.frequencies[float(frequency_hz)]
        except KeyError as exc:
            raise KeyError(f"no calibration for {frequency_hz} Hz") from exc


@dataclass(frozen=True)
class DoAEstimate:
    frequency_hz: float
    target_angle_deg: float
    estimated_angle_deg: float
    injected_phase_deg: float
    estimated_phase_deg: float
    phase_error_deg: float
    angle_error_deg: float
    fitted_peak_phase_deg: float
    peak_power_dbfs: float
    is_calibration_angle: bool
    angle_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class FrontendLike(Protocol):
    def open(self) -> None: ...
    def power_on_internal(self) -> None: ...
    def set_lna(self, channel: int | str, enabled: bool) -> None: ...
    def apply_weight(self, weight: QuantizedWeight) -> None: ...
    def safe(self) -> None: ...
    def close(self) -> None: ...


class PlutoLike(Protocol):
    def connect(self) -> None: ...
    def set_frequency(self, frequency_hz: float) -> None: ...
    def set_tx_gain(self, gain_db: float) -> None: ...
    def set_rx_gain(self, gain_db: float) -> None: ...
    def start_cw(
        self,
        relative_phase_deg: float,
        active_channels: tuple[bool, bool] = (True, True),
    ) -> None: ...
    def capture(self) -> np.ndarray: ...
    def safe(self) -> None: ...
    def close(self) -> None: ...


class RfFrontendSession:
    """Thread-safe RP2040 CDC client with an automatic keepalive."""

    def __init__(self, config: ExperimentConfig) -> None:
        self.config = config
        self._serial: Any = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._keepalive_thread: threading.Thread | None = None
        self._powered = False
        self._background_error: Exception | None = None

    def open(self) -> None:
        try:
            import serial  # type: ignore
        except ImportError as exc:
            raise RuntimeError("pyserial is required for RF frontend control") from exc
        self._serial = serial.Serial(
            self.config.serial_port,
            baudrate=115200,
            timeout=2.5,
            write_timeout=2.5,
        )
        self._serial.dtr = True
        time.sleep(0.12)
        self._serial.reset_input_buffer()
        self._serial.reset_output_buffer()
        try:
            status = self.command("STATUS", r"^OK ")
            if "FAULT=NONE" not in status:
                raise RuntimeError(f"RF frontend is faulted: {status}")
            if not all(
                token in status
                for token in ("STATE=OFF", "POWER=OFF", "SOURCE=NONE")
            ):
                raise RuntimeError(
                    "internal-power experiment requires a safe OFF frontend: "
                    + status
                )
        except Exception:
            self.close()
            raise

    def _read_line(self) -> str:
        if self._serial is None:
            raise RuntimeError("serial port is not open")
        while True:
            raw = self._serial.readline()
            if not raw:
                raise TimeoutError("timeout waiting for RF frontend response")
            line = raw.decode("ascii", errors="replace").strip()
            if line.startswith("READY RF_FRONTEND"):
                continue
            return line

    def command(self, command: str, expected: str = r"^OK(?: |$)") -> str:
        with self._lock:
            if self._background_error is not None:
                raise RuntimeError("RF keepalive failed") from self._background_error
            if self._serial is None:
                raise RuntimeError("serial port is not open")
            self._serial.write((command + "\n").encode("ascii"))
            response = self._read_line()
            if re.search(expected, response) is None:
                raise RuntimeError(f"unexpected response to {command!r}: {response}")
            return response

    def _keepalive_loop(self) -> None:
        while not self._stop.wait(self.config.keepalive_interval_s):
            if not self._powered:
                continue
            try:
                self.command("KEEPALIVE", r"^OK KEEPALIVE$")
            except Exception as exc:  # pragma: no cover - exercised with hardware
                self._background_error = exc
                self._stop.set()
                return

    def power_on_internal(self) -> None:
        self.command("POWER ON", r"^OK POWER=ON SOURCE=INTERNAL$")
        self._powered = True
        self.command("ATT ALL 31.5", r"^OK$")
        self.command("PHASE ALL 0", r"^OK$")
        self.command("LNA ALL OFF", r"^OK$")
        self._stop.clear()
        self._keepalive_thread = threading.Thread(
            target=self._keepalive_loop,
            name="rf-frontend-keepalive",
            daemon=True,
        )
        self._keepalive_thread.start()

    def set_lna(self, channel: int | str, enabled: bool) -> None:
        token = str(channel).upper()
        self.command(f"LNA {token} {'ON' if enabled else 'OFF'}", r"^OK$")

    def set_attenuation(self, channel: int | str, attenuation_db: float) -> None:
        value = quantize_attenuation_db(attenuation_db)
        self.command(f"ATT {str(channel).upper()} {value:.1f}", r"^OK$")

    def set_phase(self, channel: int | str, phase_deg: float) -> None:
        value = quantize_phase_degrees(phase_deg)
        self.command(f"PHASE {str(channel).upper()} {value:.1f}", r"^OK$")

    def apply_weight(self, weight: QuantizedWeight) -> None:
        # Both physical devices on both channels are always written explicitly.
        self.set_attenuation(1, weight.attenuation_ch1_db)
        self.set_attenuation(2, weight.attenuation_ch2_db)
        self.set_phase(1, weight.phase_ch1_deg)
        self.set_phase(2, weight.phase_ch2_deg)
        time.sleep(self.config.settle_time_s)

    def safe(self) -> None:
        self._stop.set()
        if self._keepalive_thread is not None:
            self._keepalive_thread.join(timeout=1.0)
            self._keepalive_thread = None
        if self._serial is None:
            return
        self._background_error = None
        for command, expected in (
            ("LNA ALL OFF", r"^OK$"),
            ("ATT ALL 31.5", r"^OK$"),
            ("PHASE ALL 0", r"^OK$"),
            ("SAFE", r"^OK SAFE$"),
        ):
            try:
                self.command(command, expected)
            except Exception:
                pass
        self._powered = False

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            finally:
                self._serial = None


class PlutoSession:
    """Minimal pyadi-iio adapter that always leaves both transmitters safe."""

    def __init__(self, config: ExperimentConfig) -> None:
        self.config = config
        self.sdr: Any = None
        self.tx_gain_db = config.tx_gain_start_db

    def connect(self) -> None:
        prepare_libiio_windows()
        try:
            import adi  # type: ignore
        except ImportError as exc:
            raise RuntimeError("pyadi-iio is required for Pluto control") from exc
        self.sdr = adi.ad9361(uri=self.config.pluto_uri)
        self.sdr.rx_enabled_channels = [0]
        self.sdr.tx_enabled_channels = [0, 1]
        self.sdr.sample_rate = int(self.config.sample_rate_hz)
        self.sdr.rx_rf_bandwidth = int(self.config.rf_bandwidth_hz)
        self.sdr.tx_rf_bandwidth = int(self.config.rf_bandwidth_hz)
        self.sdr.gain_control_mode_chan0 = "manual"
        self.set_rx_gain(self.config.rx_gain_db)
        self.sdr.rx_buffer_size = int(self.config.sample_count)
        # Keep only one kernel buffer because frontend settling makes RX reads
        # intermittent; queued buffers otherwise overrun before they are read.
        self.sdr._rxadc.set_kernel_buffers_count(1)
        self.sdr.tx_cyclic_buffer = True
        self.set_tx_gain(self.config.tx_gain_start_db)

    def set_frequency(self, frequency_hz: float) -> None:
        if self.sdr is None:
            raise RuntimeError("Pluto is not connected")
        lo_hz = int(round(float(frequency_hz) - self.config.tone_frequency_hz))
        self.sdr.tx_lo = lo_hz
        self.sdr.rx_lo = lo_hz
        time.sleep(0.1)

    def set_tx_gain(self, gain_db: float) -> None:
        if gain_db > self.config.tx_gain_max_db:
            raise ValueError(f"Tx gain {gain_db} dB exceeds the configured safety cap")
        self.tx_gain_db = float(gain_db)
        if self.sdr is not None:
            self.sdr.tx_hardwaregain_chan0 = self.tx_gain_db
            self.sdr.tx_hardwaregain_chan1 = self.tx_gain_db

    def set_rx_gain(self, gain_db: float) -> None:
        if not -3.0 <= float(gain_db) <= self.config.rx_gain_max_db:
            raise ValueError(f"Rx gain {gain_db} dB is outside the configured range")
        if self.sdr is not None:
            self.sdr.rx_hardwaregain_chan0 = float(gain_db)

    def _destroy_buffer(self) -> None:
        if self.sdr is None:
            return
        try:
            self.sdr.tx_destroy_buffer()
        except Exception:
            pass

    def start_cw(
        self,
        relative_phase_deg: float,
        active_channels: tuple[bool, bool] = (True, True),
    ) -> None:
        if self.sdr is None:
            raise RuntimeError("Pluto is not connected")
        self._destroy_buffer()
        count = int(self.config.sample_count)
        sample_index = np.arange(count, dtype=np.float64)
        amplitude = self.config.dds_scale * (2**14)
        base = amplitude * np.exp(
            1j
            * 2.0
            * np.pi
            * self.config.tone_frequency_hz
            * sample_index
            / self.config.sample_rate_hz
        )
        tx1 = base if active_channels[0] else np.zeros(count, dtype=np.complex128)
        tx2 = (
            base * np.exp(1j * math.radians(relative_phase_deg))
            if active_channels[1]
            else np.zeros(count, dtype=np.complex128)
        )
        self.sdr.tx_hardwaregain_chan0 = (
            self.tx_gain_db if active_channels[0] else self.config.tx_gain_start_db
        )
        self.sdr.tx_hardwaregain_chan1 = (
            self.tx_gain_db if active_channels[1] else self.config.tx_gain_start_db
        )
        self.sdr.tx([tx1.astype(np.complex64), tx2.astype(np.complex64)])
        time.sleep(0.05)

    def capture(self) -> np.ndarray:
        if self.sdr is None:
            raise RuntimeError("Pluto is not connected")
        # Measurements are intentionally intermittent while Phaser/VarATT
        # commands settle.  Reusing pyadi's continuously queued RX buffer can
        # therefore return overrun DMA blocks (observed as ~1024 samples stuck
        # at +2047).  Destroy it so every call creates and fills a fresh buffer.
        self.sdr.rx_destroy_buffer()
        received = np.asarray(self.sdr.rx())
        if received.ndim > 1:
            received = received[0]
        return received.astype(np.complex64, copy=False)

    def safe(self) -> None:
        if self.sdr is None:
            return
        self._destroy_buffer()
        try:
            self.sdr.tx_hardwaregain_chan0 = self.config.tx_gain_start_db
            self.sdr.tx_hardwaregain_chan1 = self.config.tx_gain_start_db
        except Exception:
            pass

    def close(self) -> None:
        if self.sdr is not None:
            try:
                self.sdr.close()
            finally:
                self.sdr = None


class DelaySumSession:
    """Own both hardware endpoints and guarantee fail-safe cleanup."""

    def __init__(
        self,
        config: ExperimentConfig,
        *,
        frontend: FrontendLike | None = None,
        pluto: PlutoLike | None = None,
    ) -> None:
        self.config = config
        self.frontend = frontend if frontend is not None else RfFrontendSession(config)
        self.pluto = pluto if pluto is not None else PlutoSession(config)
        self.armed = False
        self.diagnostic_directory: Path | None = None
        self._unsafe_capture_index = 0

    def __enter__(self) -> "DelaySumSession":
        self.frontend.open()
        try:
            self.pluto.connect()
        except Exception:
            try:
                self.pluto.safe()
                self.pluto.close()
            finally:
                self.frontend.close()
            raise
        return self

    def arm(self) -> None:
        if not self.config.rf_connections_verified:
            raise RuntimeError(
                "RF connections are not verified; set rf_connections_verified=True only "
                "after checking the Wilkinson combiner, 50-ohm terminations, and Rx1 path"
            )
        self.frontend.power_on_internal()
        self.pluto.set_tx_gain(self.config.tx_gain_start_db)
        self.armed = True

    def safe(self) -> None:
        # Stop RF generation before changing the frontend to its safe state.
        try:
            self.pluto.safe()
        finally:
            self.frontend.safe()
            self.armed = False

    def save_unsafe_capture(
        self, samples: np.ndarray, measurement: ToneMeasurement, attempt: int
    ) -> Path | None:
        if self.diagnostic_directory is None:
            return None
        self.diagnostic_directory.mkdir(parents=True, exist_ok=True)
        self._unsafe_capture_index += 1
        stem = f"unsafe_capture_{self._unsafe_capture_index:04d}_attempt{attempt + 1}"
        iq_path = self.diagnostic_directory / f"{stem}.npy"
        json_path = self.diagnostic_directory / f"{stem}.json"
        np.save(iq_path, np.asarray(samples, dtype=np.complex64))
        json_path.write_text(
            json.dumps(
                {
                    "tone_dbfs": measurement.tone_dbfs,
                    "noise_dbfs": measurement.noise_dbfs,
                    "snr_db": measurement.snr_db,
                    "peak_code": measurement.peak_code,
                    "clipped_samples": measurement.clipped_samples,
                    "attempt": attempt + 1,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return iq_path

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        try:
            self.safe()
        finally:
            try:
                self.pluto.close()
            finally:
                self.frontend.close()
        return False


def measure_tone(samples: np.ndarray, config: ExperimentConfig) -> ToneMeasurement:
    samples = np.asarray(samples, dtype=np.complex128).reshape(-1)
    if samples.size == 0:
        raise ValueError("empty IQ capture")
    sample_index = np.arange(samples.size, dtype=np.float64)
    reference = np.exp(
        -1j
        * 2.0
        * np.pi
        * config.tone_frequency_hz
        * sample_index
        / config.sample_rate_hz
    )
    centered = samples - np.mean(samples)
    phasor = complex(np.mean(centered * reference))
    reconstructed = phasor * np.conjugate(reference)
    residual = centered - reconstructed
    tone_amplitude = max(abs(phasor), 1.0e-12)
    noise_rms = max(float(np.sqrt(np.mean(np.abs(residual) ** 2))), 1.0e-12)
    tone_dbfs = 20.0 * math.log10(tone_amplitude / ADC_FULL_SCALE)
    noise_dbfs = 20.0 * math.log10(noise_rms / ADC_FULL_SCALE)
    peak_code = float(max(np.max(np.abs(samples.real)), np.max(np.abs(samples.imag))))
    clipped = int(
        np.count_nonzero(
            (np.abs(samples.real) >= 2040.0) | (np.abs(samples.imag) >= 2040.0)
        )
    )
    # The tone phasor is a coherent average of N samples.  Report the SNR of
    # that estimate (raw per-sample SNR plus the coherent processing gain),
    # which is the relevant quantity for phase/power fitting.
    coherent_snr_db = 20.0 * math.log10(tone_amplitude / noise_rms) + 10.0 * math.log10(samples.size)
    return ToneMeasurement(
        phasor=phasor,
        tone_dbfs=tone_dbfs,
        noise_dbfs=noise_dbfs,
        snr_db=coherent_snr_db,
        peak_code=peak_code,
        clipped_samples=clipped,
    )


def _check_measurement_safety(measurement: ToneMeasurement, config: ExperimentConfig) -> None:
    if measurement.clipped_samples > 0 or measurement.tone_dbfs > config.abort_level_dbfs:
        raise RuntimeError(
            "unsafe Rx1 level detected: "
            f"tone={measurement.tone_dbfs:.2f} dBFS, clips={measurement.clipped_samples}"
        )


def _capture_repeats(
    session: DelaySumSession,
    repeats: int,
) -> tuple[np.ndarray, list[ToneMeasurement]]:
    captures: list[np.ndarray] = []
    measurements: list[ToneMeasurement] = []
    for _ in range(repeats):
        for attempt in range(session.config.transient_capture_retries + 1):
            samples = session.pluto.capture()
            measurement = measure_tone(samples, session.config)
            if measurement.tone_dbfs > session.config.abort_level_dbfs:
                _check_measurement_safety(measurement, session.config)
            if measurement.clipped_samples == 0:
                captures.append(samples)
                measurements.append(measurement)
                break
            diagnostic = session.save_unsafe_capture(samples, measurement, attempt)
            if attempt >= session.config.transient_capture_retries:
                location = f"; diagnostic={diagnostic}" if diagnostic else ""
                raise RuntimeError(
                    "unsafe Rx1 clipping persisted after "
                    f"{attempt + 1} captures: tone={measurement.tone_dbfs:.2f} dBFS, "
                    f"clips={measurement.clipped_samples}{location}"
                )
            for _ in range(session.config.retry_flush_buffers):
                session.pluto.capture()
        else:  # pragma: no cover - loop always breaks or raises
            raise RuntimeError("capture retry loop ended unexpectedly")
    return np.stack(captures), measurements


def fit_peak_phase(points: Iterable[tuple[float, float]]) -> tuple[float, float]:
    """Least-squares fit P(phi)=C+A*cos(phi)+B*sin(phi)."""

    data = [(float(phase), float(power)) for phase, power in points]
    if len(data) < 8:
        raise ValueError("at least eight phase points are required")
    phases = np.radians([item[0] for item in data])
    powers = np.asarray([item[1] for item in data], dtype=np.float64)
    design = np.column_stack((np.ones(len(data)), np.cos(phases), np.sin(phases)))
    coefficients, _, _, _ = np.linalg.lstsq(design, powers, rcond=None)
    mean_power, cosine, sine = coefficients
    peak = math.degrees(math.atan2(float(sine), float(cosine)))
    modulation = math.hypot(float(cosine), float(sine)) / max(float(mean_power), 1.0e-30)
    return wrap_degrees(peak), modulation


def dry_run(config: ExperimentConfig) -> dict[str, Any]:
    states = len(config.frequencies_hz) * len(config.target_angles_deg) * 16
    raw_bytes = states * config.repeats * config.sample_count * np.dtype(np.complex64).itemsize
    calibration_captures = len(config.frequencies_hz) * (
        # Two single-path, 16-code amplitude scans.
        2 * 16 * config.calibration_repeats
        # Two Phaser channels, 16 codes, eight coherent Tx phase states.
        + 2 * 16 * 8 * config.calibration_repeats
        # Combined 0/+30-degree validation scans.
        + 2 * 16 * config.calibration_repeats
    )
    calibration_raw_bytes = (
        calibration_captures
        * config.sample_count
        * np.dtype(np.complex64).itemsize
    )
    maximum_phase = max(
        abs(phase_delay_degrees(f, angle, config.spacing_m))
        for f in config.frequencies_hz
        for angle in config.target_angles_deg
    )
    return {
        "frequency_count": len(config.frequencies_hz),
        "target_angle_count": len(config.target_angles_deg),
        "weight_states": states,
        "capture_count": states * config.repeats,
        "estimated_raw_iq_bytes": raw_bytes,
        "estimated_raw_iq_mib": raw_bytes / (1024.0**2),
        "estimated_calibration_iq_mib": calibration_raw_bytes / (1024.0**2),
        "estimated_total_iq_mib": (raw_bytes + calibration_raw_bytes) / (1024.0**2),
        "maximum_absolute_phase_deg": maximum_phase,
        "spatial_aliasing": maximum_phase >= 180.0,
    }


def create_run_directory(config: ExperimentConfig) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = config.output_root / f"pluto_rx1_delay_sum_{stamp}"
    path.mkdir(parents=True, exist_ok=False)
    (path / "iq").mkdir()
    (path / "plots").mkdir()
    return path


def _mean_measurement(measurements: Sequence[ToneMeasurement]) -> ToneMeasurement:
    if not measurements:
        raise ValueError("at least one measurement is required")
    phasor = sum((item.phasor for item in measurements), 0j) / len(measurements)
    return ToneMeasurement(
        phasor=phasor,
        tone_dbfs=float(np.mean([item.tone_dbfs for item in measurements])),
        noise_dbfs=float(np.mean([item.noise_dbfs for item in measurements])),
        snr_db=float(np.mean([item.snr_db for item in measurements])),
        peak_code=max(item.peak_code for item in measurements),
        clipped_samples=sum(item.clipped_samples for item in measurements),
    )


def _direct_weight(
    phase_ch1_deg: float,
    phase_ch2_deg: float,
    attenuation_ch1_db: float,
    attenuation_ch2_db: float,
) -> QuantizedWeight:
    att1 = quantize_attenuation_db(attenuation_ch1_db)
    att2 = quantize_attenuation_db(attenuation_ch2_db)
    phase1 = quantize_phase_degrees(phase_ch1_deg)
    phase2 = quantize_phase_degrees(phase_ch2_deg)
    desired = ComplexWeight(
        amplitude_from_attenuation(att1) * np.exp(1j * math.radians(phase1)),
        amplitude_from_attenuation(att2) * np.exp(1j * math.radians(phase2)),
    )
    return QuantizedWeight(
        desired=desired,
        phase_ch1_deg=phase1,
        phase_ch2_deg=phase2,
        attenuation_ch1_db=att1,
        attenuation_ch2_db=att2,
        effective_ch1=desired.ch1,
        effective_ch2=desired.ch2,
    )


def _level_measurement(
    session: DelaySumSession,
    active_channel: int,
) -> ToneMeasurement:
    active = (active_channel == 1, active_channel == 2)
    session.pluto.start_cw(0.0, active)
    session.pluto.capture()  # discard one buffer after a Tx configuration change
    _, measurements = _capture_repeats(session, 1)
    return measurements[0]


def _auto_level_frequency(
    session: DelaySumSession,
    frequency_hz: float,
) -> tuple[float, float, float]:
    """Reach the branch target monotonically from the safest RF settings."""

    config = session.config
    session.pluto.set_frequency(frequency_hz)
    session.pluto.set_rx_gain(config.rx_gain_db)
    session.pluto.set_tx_gain(config.tx_gain_start_db)
    session.frontend.apply_weight(_direct_weight(0.0, 0.0, 31.5, 31.5))
    session.pluto.start_cw(0.0, (True, False))
    session.frontend.set_lna(1, True)
    _check_measurement_safety(_level_measurement(session, 1), config)
    session.frontend.set_lna(2, True)
    _check_measurement_safety(_level_measurement(session, 2), config)

    gain_values = list(np.arange(config.tx_gain_start_db, config.tx_gain_max_db, 5.0))
    gain_values.append(config.tx_gain_max_db)
    selected_gain = config.tx_gain_max_db
    selected_attenuation = MAX_ATTENUATION_DB
    selected_rx_gain = config.rx_gain_db
    reached_target = False
    for gain_db in gain_values:
        session.pluto.set_tx_gain(float(gain_db))
        levels = [_level_measurement(session, channel).tone_dbfs for channel in (1, 2)]
        selected_gain = float(gain_db)
        if max(levels) >= config.target_branch_dbfs:
            reached_target = True
            break

    if not reached_target:
        # Tx gain is now at its hard cap.  Reduce only the frontend attenuation.
        attenuation_values = list(np.arange(28.5, -0.1, -3.0))
        if attenuation_values[-1] != 0.0:
            attenuation_values.append(0.0)
        for attenuation_db in attenuation_values:
            session.frontend.apply_weight(
                _direct_weight(0.0, 0.0, attenuation_db, attenuation_db)
            )
            levels = [_level_measurement(session, channel).tone_dbfs for channel in (1, 2)]
            selected_attenuation = float(attenuation_db)
            if max(levels) >= config.target_branch_dbfs:
                reached_target = True
                break

    if not reached_target:
        # Preserve the Tx cap and improve ADC utilization with receive gain.
        rx_gain_values = list(
            np.arange(config.rx_gain_db + 5.0, config.rx_gain_max_db, 5.0)
        )
        rx_gain_values.append(config.rx_gain_max_db)
        for rx_gain_db in rx_gain_values:
            session.pluto.set_rx_gain(float(rx_gain_db))
            levels = [_level_measurement(session, channel).tone_dbfs for channel in (1, 2)]
            selected_rx_gain = float(rx_gain_db)
            if max(levels) >= config.target_branch_dbfs:
                reached_target = True
                break
    if not reached_target:
        # A later coherent-SNR check gives the useful diagnostic; never exceed
        # either the Tx or Rx gain caps.
        selected_gain = config.tx_gain_max_db
        selected_rx_gain = config.rx_gain_max_db
    return selected_gain, selected_attenuation, selected_rx_gain


def _phase_polarity_and_residual(phases: Sequence[float]) -> tuple[int, float]:
    if len(phases) != 16:
        raise ValueError("a complete 16-state phase response is required")
    best_sign = 1
    best_residual = math.inf
    for sign in (1, -1):
        errors = [
            abs(circular_error_degrees(phases[index], sign * index * PHASE_STEP_DEG))
            for index in range(16)
        ]
        residual = max(errors)
        if residual < best_residual:
            best_sign = sign
            best_residual = residual
    return best_sign, best_residual


def quantized_weight_for_code(
    config: ExperimentConfig,
    calibration: FrequencyCalibration,
    phase_code: int,
) -> QuantizedWeight:
    if not 0 <= int(phase_code) < 16:
        raise ValueError("phase_code must be in [0, 15]")
    code = int(phase_code)
    relative_scan_phase = calibration.phase_response_deg[2][code]
    candidate_phase = -calibration.tx_phase_polarity * wrap_degrees(
        relative_scan_phase - calibration.zero_peak_phase_deg
    )
    try:
        steering_angle = phase_to_angle_degrees(
            calibration.frequency_hz, candidate_phase, config.spacing_m
        )
    except ValueError:
        steering_angle = None

    desired_angle = steering_angle if steering_angle is not None else 0.0
    desired = ComplexWeight.for_angle(
        calibration.frequency_hz,
        desired_angle,
        config.spacing_m,
    )
    attenuation1 = calibration.attenuation_commands_db[1][0]
    attenuation2 = calibration.attenuation_commands_db[2][code]
    amplitude1 = calibration.effective_amplitudes[1][0]
    amplitude2 = calibration.effective_amplitudes[2][code]
    effective_relative_phase = wrap_degrees(
        relative_scan_phase - calibration.zero_peak_phase_deg
    )
    normalization = max(amplitude1, amplitude2, 1.0e-30)
    return QuantizedWeight(
        desired=desired,
        phase_ch1_deg=0.0,
        phase_ch2_deg=code * PHASE_STEP_DEG,
        attenuation_ch1_db=attenuation1,
        attenuation_ch2_db=attenuation2,
        effective_ch1=complex(amplitude1 / normalization, 0.0),
        effective_ch2=(amplitude2 / normalization)
        * np.exp(1j * math.radians(effective_relative_phase)),
        steering_angle_deg=steering_angle,
    )


def _phase_response_from_peak_tx_phases(
    channel: int, peak_tx_phases: Sequence[float]
) -> list[float]:
    if channel not in (1, 2) or len(peak_tx_phases) != 16:
        raise ValueError("channel must be 1 or 2 and exactly 16 peaks are required")
    reference_peak = float(peak_tx_phases[0])
    direction = 1.0 if channel == 1 else -1.0
    return [
        direction * wrap_degrees(float(peak) - reference_peak)
        for peak in peak_tx_phases
    ]


def _phase_response_from_relative_tx_sweep(
    session: DelaySumSession,
    config: ExperimentConfig,
    frequency_hz: float,
    attenuation_commands: dict[int, list[float]],
    output_directory: Path | None,
) -> tuple[dict[int, list[float]], list[dict[str, Any]]]:
    """Measure Phaser states without relying on absolute Tx/Rx LO phase.

    For every hardware phase code, sweep the coherent Tx2-vs-Tx1 phase and fit
    the Rx1 combined power.  The fitted Tx phase at maximum power reveals the
    relative frontend phase.  Eight 45-degree Tx states are sufficient for the
    first-harmonic fit and keep calibration time bounded.
    """

    injected_phases = tuple(float(value) for value in range(0, 360, 45))
    rows: list[dict[str, Any]] = []
    response: dict[int, list[float]] = {}
    for channel in (1, 2):
        peak_tx_phases: list[float] = []
        raw = np.empty(
            (
                16,
                len(injected_phases),
                config.calibration_repeats,
                config.sample_count,
            ),
            dtype=np.complex64,
        )
        for code in range(16):
            phase1 = code * PHASE_STEP_DEG if channel == 1 else 0.0
            phase2 = code * PHASE_STEP_DEG if channel == 2 else 0.0
            attenuation1 = attenuation_commands[1][code if channel == 1 else 0]
            attenuation2 = attenuation_commands[2][code if channel == 2 else 0]
            session.frontend.apply_weight(
                _direct_weight(phase1, phase2, attenuation1, attenuation2)
            )
            points: list[tuple[float, float]] = []
            for phase_index, injected_phase in enumerate(injected_phases):
                session.pluto.start_cw(injected_phase, (True, True))
                session.pluto.capture()
                captures, measurements = _capture_repeats(
                    session, config.calibration_repeats
                )
                raw[code, phase_index] = captures
                mean_power = float(
                    np.mean([10.0 ** (item.tone_dbfs / 10.0) for item in measurements])
                )
                points.append((injected_phase, mean_power))
                for repeat, measurement in enumerate(measurements):
                    rows.append(
                        {
                            "calibration_type": "relative_tx_phase_map",
                            "frequency_hz": frequency_hz,
                            "channel": channel,
                            "target_angle_deg": "",
                            "injected_phase_deg": injected_phase,
                            "phase_code": code,
                            "commanded_phase_deg": code * PHASE_STEP_DEG,
                            "scan_phase_coordinate_deg": "",
                            "attenuation_ch1_db": attenuation1,
                            "attenuation_ch2_db": attenuation2,
                            "repeat": repeat,
                            "tone_dbfs": measurement.tone_dbfs,
                            "snr_db": measurement.snr_db,
                            "phasor_real": measurement.phasor.real,
                            "phasor_imag": measurement.phasor.imag,
                            "clipped_samples": measurement.clipped_samples,
                        }
                    )
            peak_tx_phase, _ = fit_peak_phase(points)
            peak_tx_phases.append(peak_tx_phase)

        # Tx2 phase follows a CH1 phase change and opposes a CH2 phase change
        # when restoring constructive combination.
        response[channel] = _phase_response_from_peak_tx_phases(
            channel, peak_tx_phases
        )
        if output_directory is not None:
            np.save(
                output_directory
                / "iq"
                / f"cal_phase_map_f{frequency_hz / 1e6:.0f}_ch{channel}.npy",
                raw,
            )
    return response, rows


def _combined_calibration_scan(
    session: DelaySumSession,
    config: ExperimentConfig,
    calibration: FrequencyCalibration,
    target_angle_deg: float,
    output_directory: Path | None,
) -> tuple[float, list[dict[str, Any]], float]:
    injected_phase = phase_delay_degrees(
        calibration.frequency_hz, target_angle_deg, config.spacing_m
    )
    session.pluto.start_cw(injected_phase, (True, True))
    session.pluto.capture()
    raw_cube = np.empty(
        (16, config.calibration_repeats, config.sample_count), dtype=np.complex64
    )
    points: list[tuple[float, float]] = []
    rows: list[dict[str, Any]] = []
    minimum_snr = math.inf
    for code in range(16):
        weight = quantized_weight_for_code(config, calibration, code)
        session.frontend.apply_weight(weight)
        captures, measurements = _capture_repeats(session, config.calibration_repeats)
        raw_cube[code] = captures
        coordinate = calibration.phase_response_deg[2][code]
        mean_power = float(np.mean([10.0 ** (m.tone_dbfs / 10.0) for m in measurements]))
        points.append((coordinate, mean_power))
        minimum_snr = min(minimum_snr, *(m.snr_db for m in measurements))
        for repeat, measurement in enumerate(measurements):
            rows.append(
                {
                    "calibration_type": "combined_known_angle",
                    "frequency_hz": calibration.frequency_hz,
                    "channel": "ALL",
                    "target_angle_deg": target_angle_deg,
                    "injected_phase_deg": injected_phase,
                    "phase_code": code,
                    "commanded_phase_deg": code * PHASE_STEP_DEG,
                    "scan_phase_coordinate_deg": coordinate,
                    "attenuation_ch1_db": weight.attenuation_ch1_db,
                    "attenuation_ch2_db": weight.attenuation_ch2_db,
                    "repeat": repeat,
                    "tone_dbfs": measurement.tone_dbfs,
                    "snr_db": measurement.snr_db,
                    "phasor_real": measurement.phasor.real,
                    "phasor_imag": measurement.phasor.imag,
                    "clipped_samples": measurement.clipped_samples,
                }
            )
    if output_directory is not None:
        token = f"p{target_angle_deg:05.1f}" if target_angle_deg >= 0 else f"m{abs(target_angle_deg):05.1f}"
        np.save(
            output_directory / "iq" / f"cal_combined_f{calibration.frequency_hz / 1e6:.0f}_{token}.npy",
            raw_cube,
        )
    peak, _ = fit_peak_phase(points)
    return peak, rows, minimum_snr


def calibrate_system(
    session: DelaySumSession,
    config: ExperimentConfig | None = None,
    *,
    output_directory: Path | None = None,
) -> CalibrationResult:
    """Measure path transfer functions and build Phaser/VarATT weights."""

    config = config if config is not None else session.config
    if not session.armed:
        raise RuntimeError("the hardware session must be armed before calibration")
    if output_directory is not None:
        output_directory = Path(output_directory)
        (output_directory / "iq").mkdir(parents=True, exist_ok=True)
        session.diagnostic_directory = output_directory / "iq"

    all_rows: list[dict[str, Any]] = []
    frequency_results: dict[float, FrequencyCalibration] = {}
    for frequency_hz in config.frequencies_hz:
        gain_db, leveling_att, rx_gain_db = _auto_level_frequency(
            session, frequency_hz
        )
        session.pluto.set_tx_gain(gain_db)
        session.pluto.set_rx_gain(rx_gain_db)
        amplitude_dbfs: dict[int, list[float]] = {}
        single_path_state_snrs: list[float] = []

        for channel in (1, 2):
            session.pluto.start_cw(0.0, (channel == 1, channel == 2))
            session.pluto.capture()
            levels: list[float] = []
            raw_cube = np.empty(
                (16, config.calibration_repeats, config.sample_count), dtype=np.complex64
            )
            for code in range(16):
                phase1 = code * PHASE_STEP_DEG if channel == 1 else 0.0
                phase2 = code * PHASE_STEP_DEG if channel == 2 else 0.0
                session.frontend.apply_weight(
                    _direct_weight(phase1, phase2, leveling_att, leveling_att)
                )
                captures, measurements = _capture_repeats(
                    session, config.calibration_repeats
                )
                raw_cube[code] = captures
                mean_measurement = _mean_measurement(measurements)
                levels.append(mean_measurement.tone_dbfs)
                # One impulsive USB/Rx sample must not invalidate an otherwise
                # repeatable phase state, so gate on the per-state median.
                single_path_state_snrs.append(
                    float(np.median([item.snr_db for item in measurements]))
                )
                for repeat, measurement in enumerate(measurements):
                    all_rows.append(
                        {
                            "calibration_type": "single_path_phase_state",
                            "frequency_hz": frequency_hz,
                            "channel": channel,
                            "target_angle_deg": "",
                            "injected_phase_deg": 0.0,
                            "phase_code": code,
                            "commanded_phase_deg": code * PHASE_STEP_DEG,
                            "scan_phase_coordinate_deg": "",
                            "attenuation_ch1_db": leveling_att,
                            "attenuation_ch2_db": leveling_att,
                            "repeat": repeat,
                            "tone_dbfs": measurement.tone_dbfs,
                            "snr_db": measurement.snr_db,
                            "phasor_real": measurement.phasor.real,
                            "phasor_imag": measurement.phasor.imag,
                            "clipped_samples": measurement.clipped_samples,
                        }
                    )
            amplitude_dbfs[channel] = levels
            if output_directory is not None:
                np.save(
                    output_directory / "iq" / f"cal_path_f{frequency_hz / 1e6:.0f}_ch{channel}.npy",
                    raw_cube,
                )

        weakest_level = min(min(values) for values in amplitude_dbfs.values())
        requested_attenuations = {
            channel: [leveling_att + level - weakest_level for level in amplitude_dbfs[channel]]
            for channel in (1, 2)
        }
        overflow = max(
            0.0,
            max(max(values) for values in requested_attenuations.values())
            - MAX_ATTENUATION_DB,
        )
        underflow = max(
            0.0,
            -min(min(value - overflow for value in values) for values in requested_attenuations.values()),
        )
        attenuation_commands = {
            channel: [
                quantize_attenuation_db(value - overflow + underflow)
                for value in requested_attenuations[channel]
            ]
            for channel in (1, 2)
        }
        effective_levels = {
            channel: [
                amplitude_dbfs[channel][code]
                - (attenuation_commands[channel][code] - leveling_att)
                for code in range(16)
            ]
            for channel in (1, 2)
        }
        flattened_levels = [value for values in effective_levels.values() for value in values]
        balance_error = max(flattened_levels) - min(flattened_levels)
        effective_amplitudes = {
            channel: [10.0 ** (level / 20.0) for level in effective_levels[channel]]
            for channel in (1, 2)
        }

        # Absolute Pluto Tx/Rx carrier phase is not stable between captures.
        # Recover each Phaser state from coherent Tx1/Tx2 relative-phase sweeps
        # and the single Rx1 combined power instead.
        phase_response, phase_map_rows = _phase_response_from_relative_tx_sweep(
            session,
            config,
            frequency_hz,
            attenuation_commands,
            output_directory,
        )
        all_rows.extend(phase_map_rows)
        phase_polarity: dict[int, int] = {}
        phase_residual = 0.0
        for channel in (1, 2):
            sign, residual = _phase_polarity_and_residual(phase_response[channel])
            phase_polarity[channel] = sign
            phase_residual = max(phase_residual, residual)
        minimum_snr = min(single_path_state_snrs)

        provisional = FrequencyCalibration(
            frequency_hz=frequency_hz,
            tx_gain_db=gain_db,
            leveling_attenuation_db=leveling_att,
            phase_response_deg=phase_response,
            amplitude_dbfs=amplitude_dbfs,
            attenuation_commands_db=attenuation_commands,
            effective_amplitudes=effective_amplitudes,
            phase_polarity=phase_polarity,
            zero_peak_phase_deg=0.0,
            positive_peak_phase_deg=0.0,
            tx_phase_polarity=1,
            phase_residual_deg=phase_residual,
            balance_error_db=balance_error,
            minimum_snr_db=minimum_snr,
            rx_gain_db=rx_gain_db,
        )
        zero_peak, zero_rows, _ = _combined_calibration_scan(
            session, config, provisional, 0.0, output_directory
        )
        provisional.zero_peak_phase_deg = zero_peak
        positive_peak, positive_rows, _ = _combined_calibration_scan(
            session, config, provisional, 30.0, output_directory
        )
        all_rows.extend(zero_rows)
        all_rows.extend(positive_rows)
        delta_30 = phase_delay_degrees(frequency_hz, 30.0, config.spacing_m)
        observed_shift = wrap_degrees(positive_peak - zero_peak)
        tx_sign = min(
            (1, -1),
            key=lambda sign: abs(circular_error_degrees(observed_shift, -sign * delta_30)),
        )
        provisional.positive_peak_phase_deg = positive_peak
        provisional.tx_phase_polarity = tx_sign
        # Combined scans intentionally contain deep nulls.  Their low tone SNR
        # is part of the beam pattern, so the quality gate uses only single-path
        # calibration captures where a tone must be present in every state.
        provisional.minimum_snr_db = minimum_snr

        for channel in (1, 2):
            for code in range(16):
                all_rows.append(
                    {
                        "calibration_type": "calibrated_weight_solution",
                        "frequency_hz": frequency_hz,
                        "channel": channel,
                        "target_angle_deg": "",
                        "injected_phase_deg": "",
                        "phase_code": code,
                        "commanded_phase_deg": code * PHASE_STEP_DEG,
                        "scan_phase_coordinate_deg": phase_response[channel][code],
                        "attenuation_ch1_db": (
                            attenuation_commands[1][code] if channel == 1 else ""
                        ),
                        "attenuation_ch2_db": (
                            attenuation_commands[2][code] if channel == 2 else ""
                        ),
                        "repeat": "",
                        "tone_dbfs": amplitude_dbfs[channel][code],
                        "snr_db": "",
                        "phasor_real": "",
                        "phasor_imag": "",
                        "clipped_samples": "",
                        "phase_polarity": phase_polarity[channel],
                        "effective_amplitude": effective_amplitudes[channel][code],
                        "balance_error_db": balance_error,
                        "phase_residual_deg": phase_residual,
                    }
                )

        failures: list[str] = []
        if provisional.minimum_snr_db < config.minimum_snr_db:
            failures.append(
                f"minimum SNR {provisional.minimum_snr_db:.2f} dB < {config.minimum_snr_db:.2f} dB"
            )
        if provisional.balance_error_db > config.maximum_balance_error_db:
            failures.append(
                f"balance error {provisional.balance_error_db:.2f} dB > {config.maximum_balance_error_db:.2f} dB"
            )
        if provisional.phase_residual_deg > config.maximum_phase_residual_deg:
            failures.append(
                f"phase residual {provisional.phase_residual_deg:.2f} deg > "
                f"{config.maximum_phase_residual_deg:.2f} deg"
            )
        if failures:
            raise RuntimeError(
                f"calibration quality gate failed at {frequency_hz / 1e6:.1f} MHz: "
                + "; ".join(failures)
            )
        frequency_results[float(frequency_hz)] = provisional

    return CalibrationResult(frequency_results, all_rows)


def _angle_token(angle_deg: float) -> str:
    return (
        f"p{angle_deg:05.1f}" if angle_deg >= 0.0 else f"m{abs(angle_deg):05.1f}"
    ).replace(".", "p")


def run_delay_sum_sweep(
    session: DelaySumSession,
    calibration: CalibrationResult,
    config: ExperimentConfig | None = None,
    *,
    output_directory: Path,
) -> list[dict[str, Any]]:
    """Apply all 16 calibrated complex weights and record Rx1 IQ/power."""

    config = config if config is not None else session.config
    if not session.armed:
        raise RuntimeError("the hardware session must be armed before measurement")
    output_directory = Path(output_directory)
    (output_directory / "iq").mkdir(parents=True, exist_ok=True)
    session.diagnostic_directory = output_directory / "iq"
    rows: list[dict[str, Any]] = []

    for frequency_hz in config.frequencies_hz:
        frequency_calibration = calibration.for_frequency(frequency_hz)
        session.pluto.set_frequency(frequency_hz)
        session.pluto.set_tx_gain(frequency_calibration.tx_gain_db)
        session.pluto.set_rx_gain(frequency_calibration.rx_gain_db)
        session.frontend.set_lna("ALL", True)
        for target_angle in config.target_angles_deg:
            injected_phase = phase_delay_degrees(
                frequency_hz, target_angle, config.spacing_m
            )
            session.pluto.start_cw(injected_phase, (True, True))
            session.pluto.capture()
            raw_cube = np.empty(
                (16, config.repeats, config.sample_count), dtype=np.complex64
            )
            raw_name = (
                f"sweep_f{frequency_hz / 1e6:.0f}_angle_{_angle_token(target_angle)}.npy"
            )
            raw_relative = str(Path("iq") / raw_name)
            for code in range(16):
                weight = quantized_weight_for_code(config, frequency_calibration, code)
                session.frontend.apply_weight(weight)
                captures, measurements = _capture_repeats(session, config.repeats)
                raw_cube[code] = captures
                for repeat, measurement in enumerate(measurements):
                    row: dict[str, Any] = {
                        "frequency_hz": frequency_hz,
                        "target_angle_deg": target_angle,
                        "injected_phase_deg": injected_phase,
                        "phase_code": code,
                        "scan_phase_coordinate_deg": frequency_calibration.phase_response_deg[2][code],
                        "repeat": repeat,
                        "tone_dbfs": measurement.tone_dbfs,
                        "noise_dbfs": measurement.noise_dbfs,
                        "snr_db": measurement.snr_db,
                        "phasor_real": measurement.phasor.real,
                        "phasor_imag": measurement.phasor.imag,
                        "peak_code": measurement.peak_code,
                        "clipped_samples": measurement.clipped_samples,
                        "raw_iq_file": raw_relative,
                        "raw_iq_phase_index": code,
                        "raw_iq_repeat_index": repeat,
                    }
                    row.update(weight.to_row())
                    rows.append(row)
            np.save(output_directory / raw_relative, raw_cube)
    return rows


def estimate_doa(
    measurements: Sequence[dict[str, Any]],
    calibration: CalibrationResult,
    config: ExperimentConfig,
) -> list[DoAEstimate]:
    grouped: dict[tuple[float, float], list[dict[str, Any]]] = {}
    for row in measurements:
        key = (float(row["frequency_hz"]), float(row["target_angle_deg"]))
        grouped.setdefault(key, []).append(row)

    estimates: list[DoAEstimate] = []
    for (frequency_hz, target_angle), rows in sorted(grouped.items()):
        frequency_calibration = calibration.for_frequency(frequency_hz)
        state_groups: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            state_groups.setdefault(int(row["phase_code"]), []).append(row)
        points: list[tuple[float, float]] = []
        state_powers: list[float] = []
        for code, state_rows in sorted(state_groups.items()):
            power = float(np.mean([10.0 ** (float(r["tone_dbfs"]) / 10.0) for r in state_rows]))
            coordinate = float(state_rows[0]["scan_phase_coordinate_deg"])
            points.append((coordinate, power))
            state_powers.append(power)
        peak_phase, _ = fit_peak_phase(points)
        estimated_phase = -frequency_calibration.tx_phase_polarity * wrap_degrees(
            peak_phase - frequency_calibration.zero_peak_phase_deg
        )
        injected_phase = phase_delay_degrees(
            frequency_hz, target_angle, config.spacing_m
        )
        try:
            estimated_angle = phase_to_angle_degrees(
                frequency_hz, estimated_phase, config.spacing_m
            )
            angle_valid = True
        except ValueError:
            estimated_angle = math.nan
            angle_valid = False
        phase_error = estimated_phase - injected_phase
        angle_error = estimated_angle - target_angle if angle_valid else math.nan
        estimates.append(
            DoAEstimate(
                frequency_hz=frequency_hz,
                target_angle_deg=target_angle,
                estimated_angle_deg=estimated_angle,
                injected_phase_deg=injected_phase,
                estimated_phase_deg=estimated_phase,
                phase_error_deg=phase_error,
                angle_error_deg=angle_error,
                fitted_peak_phase_deg=peak_phase,
                peak_power_dbfs=10.0 * math.log10(max(state_powers)),
                is_calibration_angle=target_angle in (0.0, 30.0),
                angle_valid=angle_valid,
            )
        )
    return estimates


def _write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def save_results(
    output_directory: Path,
    config: ExperimentConfig,
    calibration: CalibrationResult,
    measurements: Sequence[dict[str, Any]],
    estimates: Sequence[DoAEstimate],
) -> dict[str, Path]:
    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    manifest_path = output_directory / "manifest.json"
    calibration_path = output_directory / "calibration.csv"
    measurements_path = output_directory / "measurements.csv"
    summary_path = output_directory / "summary.csv"
    manifest = {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(),
        "experiment": "pluto_tx1_tx2_rx1_physical_delay_sum",
        "config": config.to_dict(),
        "dry_run": dry_run(config),
        "calibration": {
            f"{frequency_hz:.0f}": result.to_dict()
            for frequency_hz, result in calibration.frequencies.items()
        },
        "calibration_angles_deg": [0.0, 30.0],
        "independent_accuracy_excludes_calibration_angles": True,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    _write_csv(calibration_path, calibration.rows)
    _write_csv(measurements_path, list(measurements))
    _write_csv(summary_path, [item.to_dict() for item in estimates])
    return {
        "manifest": manifest_path,
        "calibration": calibration_path,
        "measurements": measurements_path,
        "summary": summary_path,
    }


def create_plots(
    output_directory: Path,
    measurements: Sequence[dict[str, Any]],
    estimates: Sequence[DoAEstimate],
    config: ExperimentConfig,
) -> dict[str, Path]:
    """Create the three compact plots used by the notebook."""

    # Construct Figure objects directly so PNG generation does not depend on a
    # working Tk/Qt GUI backend.  This also works with Jupyter's inline backend.
    from matplotlib.figure import Figure

    output_directory = Path(output_directory)
    plot_directory = output_directory / "plots"
    plot_directory.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    figure = Figure(figsize=(7, 6))
    axis = figure.subplots()
    for frequency_hz in config.frequencies_hz:
        selected = [item for item in estimates if item.frequency_hz == frequency_hz]
        axis.plot(
            [item.target_angle_deg for item in selected],
            [item.estimated_angle_deg for item in selected],
            alpha=0.35,
            linewidth=1.0,
        )
    axis.plot([-90, 90], [-90, 90], "k--", label="ideal")
    axis.set(xlabel="Target angle [deg]", ylabel="Estimated angle [deg]", title="Rx1 delay-and-sum DoA")
    axis.grid(True, alpha=0.3)
    axis.legend()
    figure.tight_layout()
    paths["estimated_vs_target"] = plot_directory / "estimated_vs_target.png"
    figure.savefig(paths["estimated_vs_target"], dpi=160)

    frequencies = list(config.frequencies_hz)
    angles = list(config.target_angles_deg)
    error_grid = np.full((len(frequencies), len(angles)), np.nan)
    lookup = {(item.frequency_hz, item.target_angle_deg): item for item in estimates}
    for row_index, frequency_hz in enumerate(frequencies):
        for column_index, angle in enumerate(angles):
            error_grid[row_index, column_index] = lookup[(frequency_hz, angle)].angle_error_deg
    figure = Figure(figsize=(10, 6))
    axis = figure.subplots()
    image = axis.imshow(error_grid, aspect="auto", origin="lower", cmap="coolwarm")
    axis.set_xticks(range(len(angles)), [f"{angle:g}" for angle in angles], rotation=45)
    axis.set_yticks(range(len(frequencies)), [f"{f / 1e6:.0f}" for f in frequencies])
    axis.set(xlabel="Target angle [deg]", ylabel="RF frequency [MHz]", title="Angle error [deg]")
    figure.colorbar(image, ax=axis, label="Estimated - target [deg]")
    figure.tight_layout()
    paths["angle_error_heatmap"] = plot_directory / "angle_error_heatmap.png"
    figure.savefig(paths["angle_error_heatmap"], dpi=160)

    center_frequency = min(frequencies, key=lambda value: abs(value - 2_450_000_000.0))
    figure = Figure(figsize=(9, 5))
    axis = figure.subplots()
    for target in (-60.0, 0.0, 60.0):
        selected_rows = [
            row
            for row in measurements
            if float(row["frequency_hz"]) == center_frequency
            and float(row["target_angle_deg"]) == target
        ]
        by_code: dict[int, list[float]] = {}
        steering: dict[int, float | None] = {}
        for row in selected_rows:
            code = int(row["phase_code"])
            by_code.setdefault(code, []).append(float(row["tone_dbfs"]))
            value = row.get("steering_angle_deg")
            steering[code] = None if value in (None, "") else float(value)
        plot_points = sorted(
            (steering[code], float(np.mean(values)))
            for code, values in by_code.items()
            if steering.get(code) is not None
        )
        if plot_points:
            axis.plot(
                [point[0] for point in plot_points],
                [point[1] for point in plot_points],
                "o-",
                label=f"target {target:+.0f} deg",
            )
    axis.set(xlabel="Calibrated steering angle [deg]", ylabel="Rx1 tone [dBFS]", title=f"Measured beam scan at {center_frequency / 1e6:.0f} MHz")
    axis.grid(True, alpha=0.3)
    axis.legend()
    figure.tight_layout()
    paths["beam_pattern"] = plot_directory / "beam_pattern_2450MHz.png"
    figure.savefig(paths["beam_pattern"], dpi=160)
    return paths


__all__ = [
    "CalibrationResult",
    "ComplexWeight",
    "DelaySumSession",
    "DoAEstimate",
    "ExperimentConfig",
    "FrequencyCalibration",
    "QuantizedWeight",
    "ToneMeasurement",
    "calibrate_system",
    "create_plots",
    "create_run_directory",
    "delay_seconds",
    "dry_run",
    "estimate_doa",
    "fit_peak_phase",
    "measure_tone",
    "phase_delay_degrees",
    "phase_to_angle_degrees",
    "prepare_libiio_windows",
    "quantize_attenuation_db",
    "quantize_complex_weight",
    "quantize_phase_degrees",
    "quantized_weight_for_code",
    "run_delay_sum_sweep",
    "save_results",
    "wrap_degrees",
]
