#!/usr/bin/env python3
"""Measure a two-channel Pluto phase sweep with a tinySA Ultra/Ultra+.

The script drives both AD9361 transmit channels, reads narrow-band scans from
the tinySA USB serial console, and records the phase of the combined-signal
peak and null.  Hardware imports are lazy so ``selftest`` and unit tests can
run without either instrument connected.

Physical path::

    Pluto TX0 --\
                 Wilkinson used as combiner -- fixed attenuator -- tinySA
    Pluto TX1 --/

RF transmission is disabled unless ``measure`` is invoked with the explicit
``--rf-connections-verified`` flag.  Every exit path first sets both Pluto TX
gains to maximum attenuation and destroys the cyclic buffer.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np


SAFE_TX_GAIN_DB = -89.75
DEFAULT_SAMPLE_RATE_HZ = 30_720_000
DEFAULT_TX_LO_HZ = 2_412_000_000
DEFAULT_TONE_HZ = 1_000_000
DEFAULT_SAMPLE_COUNT = 15_360
DEFAULT_IQ_AMPLITUDE = 0.5 * (2**14)
DEFAULT_TINYSA_ZERO_DBM = -174.0
_LIBIIO_DLL_HANDLE: Any = None


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def prepare_libiio_windows(directory: Path | None = None) -> Path | None:
    """Register the project-bundled libiio DLL for native Windows Python."""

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
    ).resolve()
    if not (candidate / "libiio.dll").is_file():
        raise FileNotFoundError(f"libiio.dll was not found in {candidate}")
    normalized_path = {
        os.path.normcase(os.path.abspath(entry))
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry
    }
    if os.path.normcase(str(candidate)) not in normalized_path:
        os.environ["PATH"] = str(candidate) + os.pathsep + os.environ.get("PATH", "")
    if _LIBIIO_DLL_HANDLE is None and hasattr(os, "add_dll_directory"):
        _LIBIIO_DLL_HANDLE = os.add_dll_directory(str(candidate))
    return candidate


def wrap_phase_deg(value: float) -> float:
    """Wrap a phase into [0, 360)."""

    wrapped = float(value) % 360.0
    return 0.0 if math.isclose(wrapped, 360.0, abs_tol=1e-10) else wrapped


def circular_separation_deg(first: float, second: float) -> float:
    """Return the shortest unsigned angular separation in [0, 180]."""

    difference = abs(wrap_phase_deg(first) - wrap_phase_deg(second))
    return min(difference, 360.0 - difference)


def coarse_phase_grid(step_deg: float) -> list[float]:
    if step_deg <= 0.0 or step_deg > 180.0:
        raise ValueError("coarse phase step must be in (0, 180] degrees")
    count = int(math.ceil(360.0 / step_deg))
    phases = [wrap_phase_deg(index * step_deg) for index in range(count)]
    return _unique_phases(phases)


def local_phase_grid(center_deg: float, half_width_deg: float, step_deg: float) -> list[float]:
    if half_width_deg < 0.0 or step_deg <= 0.0:
        raise ValueError("phase half-width must be non-negative and step must be positive")
    count_each_side = int(math.ceil(half_width_deg / step_deg))
    offsets = range(-count_each_side, count_each_side + 1)
    phases = [wrap_phase_deg(center_deg + offset * step_deg) for offset in offsets]
    return _unique_phases(phases)


def _unique_phases(values: Iterable[float]) -> list[float]:
    result: list[float] = []
    seen: set[int] = set()
    for value in values:
        wrapped = wrap_phase_deg(value)
        key = int(round(wrapped * 1_000_000)) % 360_000_000
        if key not in seen:
            seen.add(key)
            result.append(wrapped)
    return result


def scan_frequencies(start_hz: int, stop_hz: int, points: int) -> np.ndarray:
    """Return frequencies used by tinySA ``scanraw``.

    Current tinySA firmware calculates ``step = (stop-start)/points`` and
    measures ``start + step*i`` for ``i=0..points-1``; the stop frequency is
    therefore an exclusive upper bound.
    """

    if points < 1 or stop_hz <= start_hz:
        raise ValueError("scan requires positive points and stop > start")
    return float(start_hz) + (
        (float(stop_hz) - float(start_hz)) / float(points)
    ) * np.arange(points, dtype=np.float64)


def parse_scanraw_frame(
    frame: bytes,
    points: int,
    *,
    zero_dbm: float = DEFAULT_TINYSA_ZERO_DBM,
) -> np.ndarray:
    """Decode ``{xLSBMSB...}`` scanraw data into dBm values."""

    expected_length = 2 + 3 * points
    if len(frame) != expected_length:
        raise ValueError(
            f"scanraw frame length is {len(frame)}, expected {expected_length}"
        )
    if frame[:1] != b"{" or frame[-1:] != b"}":
        raise ValueError("scanraw frame is missing opening or closing brace")
    values = np.empty(points, dtype=np.float64)
    for index in range(points):
        offset = 1 + 3 * index
        if frame[offset : offset + 1] != b"x":
            raise ValueError(f"scanraw point {index} is missing its x marker")
        raw = int.from_bytes(frame[offset + 1 : offset + 3], "little", signed=False)
        values[index] = raw / 32.0 + float(zero_dbm)
    return values


def make_synthetic_scanraw_frame(levels_dbm: Sequence[float], zero_dbm: float) -> bytes:
    """Create a firmware-compatible frame for tests; never used with hardware."""

    payload = bytearray(b"{")
    for level in levels_dbm:
        raw = int(round((float(level) - zero_dbm) * 32.0))
        if not 0 <= raw <= 0xFFFF:
            raise ValueError("synthetic dBm level is outside scanraw encoding range")
        payload.extend(b"x")
        payload.extend(raw.to_bytes(2, "little", signed=False))
    payload.extend(b"}")
    return bytes(payload)


_SCAN_LINE = re.compile(
    r"^\s*(?P<frequency>\d+)\s+"
    r"(?P<level>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
)


def parse_frequency_level_rows(response: str) -> tuple[np.ndarray, np.ndarray]:
    """Parse textual frequency/level rows returned by scan or hop."""

    frequencies: list[float] = []
    levels: list[float] = []
    for line in response.splitlines():
        # Some tinySA firmware revisions occasionally inject ':' into a scan
        # row while streaming text over USB.  It is not measurement data.
        match = _SCAN_LINE.match(line.replace(":", ""))
        if match is None:
            continue
        frequencies.append(float(match.group("frequency")))
        levels.append(float(match.group("level")))
    return np.asarray(frequencies, dtype=np.float64), np.asarray(levels, dtype=np.float64)


def parse_scan_response(response: str, expected_points: int) -> tuple[np.ndarray, np.ndarray]:
    """Parse textual ``scan ... 3`` output into frequency and dBm arrays."""

    frequency_array, level_array = parse_frequency_level_rows(response)
    if len(frequency_array) != expected_points:
        raise ValueError(
            f"tinySA scan returned {len(frequency_array)} points, expected {expected_points}"
        )
    return frequency_array, level_array


@dataclass(frozen=True)
class MeasurementConfig:
    pluto_uri: str = "ip:192.168.2.1"
    tx_source: str = "dds"
    tinysa_acquisition: str = "hop"
    measurement_frequency_hz: int = 0
    hop_span_hz: int = 100_000
    hop_points: int = 11
    sample_rate_hz: int = DEFAULT_SAMPLE_RATE_HZ
    tx_lo_hz: int = DEFAULT_TX_LO_HZ
    tone_hz: int = DEFAULT_TONE_HZ
    tx_rf_bandwidth_hz: int = 20_000_000
    sample_count: int = DEFAULT_SAMPLE_COUNT
    iq_amplitude: float = DEFAULT_IQ_AMPLITUDE
    tx0_gain_db: float = -30.0
    tx1_gain_db: float = -29.0
    external_attenuation_db: float = 10.0
    scan_span_hz: int = 4_000_000
    scan_points: int = 401
    analysis_half_width_hz: int = 100_000
    tinysa_rbw_khz: float = 10.0
    tinysa_internal_attenuation_db: int = 0
    tinysa_zero_dbm: float = DEFAULT_TINYSA_ZERO_DBM
    tinysa_abort_level_dbm: float = -10.0
    settle_time_s: float = 0.30
    branch_repeats: int = 3
    coarse_repeats: int = 3
    fine_repeats: int = 5
    precision_repeats: int = 7
    coarse_step_deg: float = 10.0
    fine_half_width_deg: float = 10.0
    fine_step_deg: float = 1.0
    null_half_width_deg: float = 1.0
    null_step_deg: float = 0.1
    maximum_branch_difference_db: float = 0.30
    maximum_branch_spread_db: float = 2.0
    minimum_branch_snr_db: float = 10.0
    maximum_tone_frequency_error_hz: float = 50_000.0
    minimum_null_noise_margin_db: float = 6.0
    serial_timeout_s: float = 120.0

    def __post_init__(self) -> None:
        if self.tx_source not in {"dds", "dma"}:
            raise ValueError("tx_source must be 'dds' or 'dma'")
        if self.tinysa_acquisition not in {"hop", "scan"}:
            raise ValueError("tinysa_acquisition must be 'hop' or 'scan'")
        if self.measurement_frequency_hz < 0:
            raise ValueError("measurement frequency must be zero or positive")
        if self.hop_span_hz <= 0 or not 2 <= self.hop_points <= 449:
            raise ValueError("hop span must be positive and hop points must be 2..449")
        if self.sample_rate_hz <= 0:
            raise ValueError("sample rate must be positive")
        if not 0 < self.tone_hz < self.sample_rate_hz / 2:
            raise ValueError("tone must be inside the first Nyquist zone")
        if self.sample_count < 1:
            raise ValueError("sample count must be positive")
        cycles = self.sample_count * self.tone_hz / self.sample_rate_hz
        if not math.isclose(cycles, round(cycles), abs_tol=1e-9):
            raise ValueError(
                "sample_count*tone_hz/sample_rate_hz must be an integer "
                f"for a seamless cyclic buffer; got {cycles}"
            )
        if not 0.0 < self.iq_amplitude <= 0.5 * (2**14):
            raise ValueError("IQ amplitude must be in (0, 8192] for this safety profile")
        for name, gain in (("TX0", self.tx0_gain_db), ("TX1", self.tx1_gain_db)):
            if not SAFE_TX_GAIN_DB <= gain <= -10.0:
                raise ValueError(f"{name} gain must be within [-89.75, -10] dB")
        if not 0.0 <= self.external_attenuation_db <= 100.0:
            raise ValueError("external attenuation must be within [0, 100] dB")
        if self.scan_span_hz <= 0 or not 2 <= self.scan_points <= 10_000:
            raise ValueError("scan span must be positive and scan points must be 2..10000")
        if not 0 < self.analysis_half_width_hz <= self.scan_span_hz / 2:
            raise ValueError(
                "analysis half-width must be positive and no larger than half the scan span"
            )
        if not 0.2 <= self.tinysa_rbw_khz <= 850.0:
            raise ValueError("tinySA Ultra RBW must be within 0.2..850 kHz")
        if not 0 <= self.tinysa_internal_attenuation_db <= 31:
            raise ValueError("tinySA internal attenuation must be within 0..31 dB")
        if self.tinysa_abort_level_dbm > 0.0:
            raise ValueError("tinySA abort level must not exceed 0 dBm")
        if self.settle_time_s < 0.0 or self.serial_timeout_s <= 0.0:
            raise ValueError("settle time must be non-negative and timeout positive")
        for repeats in (
            self.branch_repeats,
            self.coarse_repeats,
            self.fine_repeats,
            self.precision_repeats,
        ):
            if repeats < 1:
                raise ValueError("all repeat counts must be positive")
        coarse_phase_grid(self.coarse_step_deg)
        local_phase_grid(0.0, self.fine_half_width_deg, self.fine_step_deg)
        local_phase_grid(0.0, self.null_half_width_deg, self.null_step_deg)
        if self.maximum_branch_difference_db <= 0.0:
            raise ValueError("maximum branch difference must be positive")
        if self.maximum_branch_spread_db <= 0.0 or self.minimum_branch_snr_db <= 0.0:
            raise ValueError("branch spread and SNR limits must be positive")
        if self.maximum_tone_frequency_error_hz <= 0.0:
            raise ValueError("maximum tone frequency error must be positive")

    @property
    def rf_tone_hz(self) -> int:
        return self.tx_lo_hz + self.tone_hz

    @property
    def scan_start_hz(self) -> int:
        return int(round(self.rf_tone_hz - self.scan_span_hz / 2.0))

    @property
    def scan_stop_hz(self) -> int:
        return int(round(self.rf_tone_hz + self.scan_span_hz / 2.0))

    @property
    def measured_tone_hz(self) -> int:
        return self.measurement_frequency_hz or self.rf_tone_hz

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["rf_tone_hz"] = self.rf_tone_hz
        result["scan_start_hz"] = self.scan_start_hz
        result["scan_stop_hz"] = self.scan_stop_hz
        result["measured_tone_hz"] = self.measured_tone_hz
        result["exact_cycles_per_buffer"] = (
            self.sample_count * self.tone_hz / self.sample_rate_hz
        )
        return result


@dataclass(frozen=True)
class PhaseAggregate:
    stage: str
    phase_deg: float | None
    active_tx0: bool
    active_tx1: bool
    repeats: int
    median_dbm: float
    minimum_dbm: float
    maximum_dbm: float
    standard_deviation_db: float
    median_peak_frequency_hz: float


class TinySA:
    """Minimal tinySA USB serial client using the official scanraw framing."""

    def __init__(
        self,
        port: str,
        *,
        timeout_s: float,
        zero_dbm: float = DEFAULT_TINYSA_ZERO_DBM,
    ) -> None:
        self.port = port
        self.timeout_s = float(timeout_s)
        self.zero_dbm = float(zero_dbm)
        self.serial: Any = None

    def __enter__(self) -> "TinySA":
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def open(self) -> None:
        if self.serial is not None:
            return
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("pyserial is required; install the 'pyserial' package") from exc
        self.serial = serial.Serial(
            self.port,
            baudrate=115_200,
            timeout=0.20,
            write_timeout=2.0,
        )
        time.sleep(0.15)
        self.serial.reset_input_buffer()
        self.serial.write(b"\r")
        self.serial.flush()
        response = self._read_until_prompt(timeout_s=3.0)
        if b"ch>" not in response:
            self.close()
            raise RuntimeError(f"{self.port} did not return a tinySA console prompt")

    def close(self) -> None:
        serial_port = self.serial
        self.serial = None
        if serial_port is None:
            return
        try:
            try:
                serial_port.reset_input_buffer()
                serial_port.write(b"resume\r")
                serial_port.flush()
                self._read_until_prompt_from(serial_port, timeout_s=2.0)
            except Exception:
                pass
        finally:
            serial_port.close()

    def command(self, command: str, *, timeout_s: float = 5.0) -> str:
        if self.serial is None:
            raise RuntimeError("tinySA is not connected")
        self.serial.reset_input_buffer()
        self.serial.write(command.encode("ascii") + b"\r")
        self.serial.flush()
        response = self._read_until_prompt(timeout_s=timeout_s)
        if b"ch>" not in response:
            raise TimeoutError(f"tinySA command did not finish: {command}")
        return response.decode("utf-8", errors="replace")

    def info(self) -> str:
        return self.command("info", timeout_s=5.0)

    def configure_input(self, config: MeasurementConfig) -> None:
        commands = ["mode input"]
        if config.rf_tone_hz > 800_000_000:
            commands.append("ultra on")
        commands.extend(
            (
                f"rbw {config.tinysa_rbw_khz:g}",
                f"attenuate {config.tinysa_internal_attenuation_db}",
                "refresh off",
                "pause",
            )
        )
        for command in commands:
            response = self.command(command, timeout_s=5.0)
            lower = response.lower()
            if "usage:" in lower or "invalid" in lower:
                raise RuntimeError(
                    f"tinySA rejected '{command}'. Response:\n{response.strip()}"
                )

    def scan_raw(self, start_hz: int, stop_hz: int, points: int) -> tuple[np.ndarray, np.ndarray]:
        if self.serial is None:
            raise RuntimeError("tinySA is not connected")
        command = f"scanraw {int(start_hz)} {int(stop_hz)} {int(points)} 0"
        self.serial.reset_input_buffer()
        self.serial.write(command.encode("ascii") + b"\r")
        self.serial.flush()

        deadline = time.monotonic() + self.timeout_s
        prefix = bytearray()
        while time.monotonic() < deadline:
            byte = self.serial.read(1)
            if byte == b"{":
                break
            if byte:
                prefix.extend(byte)
                if len(prefix) > 4096:
                    prefix = prefix[-4096:]
        else:
            text = prefix.decode("utf-8", errors="replace")
            raise TimeoutError(f"tinySA scanraw did not start. Response: {text!r}")

        remainder = self._read_exact(3 * points + 1, deadline)
        frame = b"{" + remainder
        levels = parse_scanraw_frame(frame, points, zero_dbm=self.zero_dbm)
        frequencies = scan_frequencies(start_hz, stop_hz, points)
        try:
            self._read_until_prompt(timeout_s=2.0)
        except TimeoutError:
            pass
        return frequencies, levels

    def scan(self, start_hz: int, stop_hz: int, points: int) -> tuple[np.ndarray, np.ndarray]:
        """Run the normal tinySA scan path, including Ultra spur handling."""

        response = self.command(
            f"scan {int(start_hz)} {int(stop_hz)} {int(points)} 3",
            timeout_s=self.timeout_s,
        )
        return parse_scan_response(response, points)

    def hop(
        self,
        center_hz: int,
        span_hz: int,
        points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Measure a small Ultra frequency window without a display sweep."""

        start_hz = int(round(center_hz - span_hz / 2.0))
        stop_hz = int(round(center_hz + span_hz / 2.0))
        response = self.command(
            f"hop {start_hz} {stop_hz} {int(points)} 3",
            timeout_s=self.timeout_s,
        )
        frequencies, levels = parse_frequency_level_rows(response)
        if len(frequencies) < 2:
            raise ValueError("tinySA hop returned fewer than two frequency points")
        return frequencies, levels

    def _read_exact(self, length: int, deadline: float) -> bytes:
        if self.serial is None:
            raise RuntimeError("tinySA is not connected")
        result = bytearray()
        while len(result) < length and time.monotonic() < deadline:
            chunk = self.serial.read(length - len(result))
            if chunk:
                result.extend(chunk)
        if len(result) != length:
            raise TimeoutError(
                f"tinySA scanraw returned {len(result)} of {length} expected bytes"
            )
        return bytes(result)

    def _read_until_prompt(self, *, timeout_s: float) -> bytes:
        if self.serial is None:
            raise RuntimeError("tinySA is not connected")
        return self._read_until_prompt_from(self.serial, timeout_s=timeout_s)

    @staticmethod
    def _read_until_prompt_from(serial_port: Any, *, timeout_s: float) -> bytes:
        deadline = time.monotonic() + timeout_s
        result = bytearray()
        while time.monotonic() < deadline:
            chunk = serial_port.read(256)
            if chunk:
                result.extend(chunk)
                if b"ch>" in result:
                    return bytes(result)
        raise TimeoutError("tinySA console prompt timed out")


class PlutoTransmitter:
    """Own the Pluto TX endpoint and guarantee muted cleanup."""

    def __init__(self, config: MeasurementConfig) -> None:
        self.config = config
        self.sdr: Any = None
        self.sample_rate_hz = config.sample_rate_hz
        self.base: np.ndarray | None = None
        self.zeros: np.ndarray | None = None

    def __enter__(self) -> "PlutoTransmitter":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        try:
            self.safe()
        finally:
            self.close()

    def connect(self) -> None:
        if self.sdr is not None:
            return
        prepare_libiio_windows()
        try:
            import adi
        except ImportError as exc:
            raise RuntimeError("pyadi-iio is required; install the 'pyadi-iio' package") from exc
        self.sdr = adi.ad9361(uri=self.config.pluto_uri)
        try:
            self._set_gains(SAFE_TX_GAIN_DB, SAFE_TX_GAIN_DB)
            self._destroy_buffer()
            self.sdr.tx_enabled_channels = [0, 1]
            self.sdr.sample_rate = int(self.config.sample_rate_hz)
            self.sample_rate_hz = int(self.sdr.sample_rate)
            if self.sample_rate_hz != self.config.sample_rate_hz:
                raise RuntimeError(
                    "Pluto sample-rate readback differs from the request: "
                    f"{self.sample_rate_hz} != {self.config.sample_rate_hz}"
                )
            self.sdr.tx_lo = int(self.config.tx_lo_hz)
            self.sdr.tx_rf_bandwidth = int(self.config.tx_rf_bandwidth_hz)
            if self.config.tx_source == "dma":
                self.sdr.tx_cyclic_buffer = True
                self._build_waveforms()
            else:
                self.sdr.disable_dds()
        except Exception:
            try:
                self.safe()
            finally:
                self.close()
            raise

    def status(self) -> dict[str, Any]:
        if self.sdr is None:
            raise RuntimeError("Pluto is not connected")
        return {
            "uri": self.config.pluto_uri,
            "tx_source": self.config.tx_source,
            "sample_rate_hz": int(self.sdr.sample_rate),
            "tx_lo_hz": int(self.sdr.tx_lo),
            "tx_rf_bandwidth_hz": int(self.sdr.tx_rf_bandwidth),
        }

    def start(
        self,
        phase_deg: float,
        *,
        active_tx0: bool = True,
        active_tx1: bool = True,
    ) -> None:
        if self.sdr is None:
            raise RuntimeError("Pluto is not connected and configured")
        self._set_gains(SAFE_TX_GAIN_DB, SAFE_TX_GAIN_DB)
        self._destroy_buffer()
        if self.config.tx_source == "dds":
            try:
                self._configure_dds(
                    phase_deg,
                    active_tx0=active_tx0,
                    active_tx1=active_tx1,
                )
                # DDS channels share the FPGA fabric clock and do not need the
                # external-trigger sync gate.  Arming that gate without an
                # external sync event can leave a standalone Pluto waiting
                # indefinitely with no RF tone at its output.
                self._set_gains(
                    self.config.tx0_gain_db if active_tx0 else SAFE_TX_GAIN_DB,
                    self.config.tx1_gain_db if active_tx1 else SAFE_TX_GAIN_DB,
                )
            except Exception:
                self.safe()
                raise
            return
        if self.base is None or self.zeros is None:
            raise RuntimeError("Pluto DMA waveforms are not configured")
        tx0 = self.base if active_tx0 else self.zeros
        tx1 = (
            self.base * np.complex64(np.exp(1j * math.radians(phase_deg)))
            if active_tx1
            else self.zeros
        )
        try:
            self.sdr.tx([tx0, tx1])
            self._arm_tx_sync()
            self._set_gains(
                self.config.tx0_gain_db if active_tx0 else SAFE_TX_GAIN_DB,
                self.config.tx1_gain_db if active_tx1 else SAFE_TX_GAIN_DB,
            )
        except Exception:
            self.safe()
            raise

    def safe(self) -> None:
        if self.sdr is None:
            return
        try:
            self._set_gains(SAFE_TX_GAIN_DB, SAFE_TX_GAIN_DB)
        finally:
            if self.config.tx_source == "dds":
                try:
                    self.sdr.dds_scales = [0.0] * 8
                    self.sdr.disable_dds()
                except Exception:
                    pass
            self._destroy_buffer()

    def close(self) -> None:
        sdr = self.sdr
        self.sdr = None
        self.base = None
        self.zeros = None
        if sdr is not None:
            try:
                sdr.close()
            except Exception:
                pass

    def _build_waveforms(self) -> None:
        count = self.config.sample_count
        sample_index = np.arange(count, dtype=np.float64)
        waveform = self.config.iq_amplitude * np.exp(
            1j
            * 2.0
            * np.pi
            * self.config.tone_hz
            * sample_index
            / self.sample_rate_hz
        )
        self.base = waveform.astype(np.complex64)
        self.zeros = np.zeros(count, dtype=np.complex64)

    def _configure_dds(
        self,
        phase_deg: float,
        *,
        active_tx0: bool,
        active_tx1: bool,
    ) -> None:
        if self.sdr is None:
            raise RuntimeError("Pluto is not connected")
        phase_millidegrees = int(round(wrap_phase_deg(phase_deg) * 1000.0)) % 360_000
        scale = self.config.iq_amplitude / float(2**14)
        tx0_scale = scale if active_tx0 else 0.0
        tx1_scale = scale if active_tx1 else 0.0
        self.sdr.dds_scales = [0.0] * 8
        self.sdr.dds_enabled = [1] * 8
        self.sdr.dds_frequencies = [
            self.config.tone_hz,
            0,
            self.config.tone_hz,
            0,
            self.config.tone_hz,
            0,
            self.config.tone_hz,
            0,
        ]
        self.sdr.dds_phases = [
            90_000,
            0,
            0,
            0,
            (90_000 + phase_millidegrees) % 360_000,
            0,
            phase_millidegrees,
            0,
        ]
        self.sdr.dds_scales = [
            tx0_scale,
            0.0,
            tx0_scale,
            0.0,
            tx1_scale,
            0.0,
            tx1_scale,
            0.0,
        ]

    def _set_gains(self, tx0_db: float, tx1_db: float) -> None:
        if self.sdr is None:
            return
        self.sdr.tx_hardwaregain_chan0 = float(tx0_db)
        self.sdr.tx_hardwaregain_chan1 = float(tx1_db)

    def _arm_tx_sync(self) -> None:
        """Issue the AXI DDS sync request after creating the DMA buffer."""

        if self.sdr is None:
            return
        context = getattr(self.sdr, "_ctx", None)
        if context is None:
            return
        device = context.find_device("cf-ad9361-dds-core-lpc")
        if device is None or "sync_start_enable" not in device.attrs:
            return
        device.attrs["sync_start_enable"].value = "arm"

    def _destroy_buffer(self) -> None:
        if self.sdr is None:
            return
        try:
            self.sdr.tx_destroy_buffer()
        except Exception:
            pass


class MeasurementRecorder:
    FIELDNAMES = (
        "timestamp_utc",
        "stage",
        "phase_deg",
        "active_tx0",
        "active_tx1",
        "repeat_index",
        "peak_frequency_hz",
        "tinysa_input_dbm",
        "estimated_wilkinson_output_dbm",
        "external_attenuation_db",
        "tx0_gain_db",
        "tx1_gain_db",
        "rbw_khz",
        "scan_start_hz",
        "scan_stop_hz",
        "scan_points",
    )

    def __init__(self, root: Path, config: MeasurementConfig, tinysa_info: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.directory = Path(root) / f"tinysa_phase_{stamp}"
        self.directory.mkdir(parents=True, exist_ok=False)
        self.config = config
        self.aggregates: list[PhaseAggregate] = []
        self.raw_path = self.directory / "raw_measurements.csv"
        self._raw_file = self.raw_path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._raw_file, fieldnames=self.FIELDNAMES)
        self._writer.writeheader()
        metadata = {
            "created_at_utc": utc_timestamp(),
            "config": config.to_dict(),
            "tinysa_info": tinysa_info,
        }
        (self.directory / "measurement_config.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def close(self) -> None:
        if not self._raw_file.closed:
            self._raw_file.flush()
            self._raw_file.close()

    def record_raw(
        self,
        *,
        stage: str,
        phase_deg: float | None,
        active_tx0: bool,
        active_tx1: bool,
        repeat_index: int,
        peak_frequency_hz: float,
        level_dbm: float,
    ) -> None:
        self._writer.writerow(
            {
                "timestamp_utc": utc_timestamp(),
                "stage": stage,
                "phase_deg": "" if phase_deg is None else f"{phase_deg:.6f}",
                "active_tx0": int(active_tx0),
                "active_tx1": int(active_tx1),
                "repeat_index": repeat_index,
                "peak_frequency_hz": f"{peak_frequency_hz:.3f}",
                "tinysa_input_dbm": f"{level_dbm:.6f}",
                "estimated_wilkinson_output_dbm": (
                    f"{level_dbm + self.config.external_attenuation_db:.6f}"
                ),
                "external_attenuation_db": self.config.external_attenuation_db,
                "tx0_gain_db": (
                    self.config.tx0_gain_db if active_tx0 else SAFE_TX_GAIN_DB
                ),
                "tx1_gain_db": (
                    self.config.tx1_gain_db if active_tx1 else SAFE_TX_GAIN_DB
                ),
                "rbw_khz": self.config.tinysa_rbw_khz,
                "scan_start_hz": self.config.scan_start_hz,
                "scan_stop_hz": self.config.scan_stop_hz,
                "scan_points": self.config.scan_points,
            }
        )
        self._raw_file.flush()

    def add_aggregate(self, aggregate: PhaseAggregate) -> None:
        self.aggregates.append(aggregate)

    def write_aggregates(self) -> Path:
        path = self.directory / "phase_summary.csv"
        fields = tuple(PhaseAggregate.__dataclass_fields__) + (
            "estimated_wilkinson_output_median_dbm",
        )
        with path.open("w", newline="", encoding="utf-8") as file_handle:
            writer = csv.DictWriter(file_handle, fieldnames=fields)
            writer.writeheader()
            for aggregate in self.aggregates:
                row = asdict(aggregate)
                row["estimated_wilkinson_output_median_dbm"] = (
                    aggregate.median_dbm + self.config.external_attenuation_db
                )
                writer.writerow(row)
        return path

    def write_summary(self, summary: dict[str, Any]) -> Path:
        path = self.directory / "result_summary.json"
        path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return path


def measure_repeats(
    tinysa: TinySA,
    recorder: MeasurementRecorder,
    config: MeasurementConfig,
    *,
    stage: str,
    phase_deg: float | None,
    active_tx0: bool,
    active_tx1: bool,
    repeats: int,
    locked_frequency_hz: float | None = None,
) -> PhaseAggregate:
    levels: list[float] = []
    peak_frequencies: list[float] = []
    for repeat_index in range(1, repeats + 1):
        if config.tinysa_acquisition == "hop":
            frequencies, trace = tinysa.hop(
                config.measured_tone_hz,
                config.hop_span_hz,
                config.hop_points,
            )
            if locked_frequency_hz is None:
                peak_index = int(np.argmax(trace))
            else:
                peak_index = int(np.argmin(np.abs(frequencies - locked_frequency_hz)))
        else:
            frequencies, trace = tinysa.scan(
                config.scan_start_hz,
                config.scan_stop_hz,
                config.scan_points,
            )
            analysis_mask = (
                np.abs(frequencies - float(config.rf_tone_hz))
                <= config.analysis_half_width_hz
            )
            analysis_indices = np.flatnonzero(analysis_mask)
            if analysis_indices.size == 0:
                raise RuntimeError(
                    "tinySA scan contains no points inside the tone analysis window"
                )
            peak_index = int(
                analysis_indices[int(np.argmax(trace[analysis_indices]))]
            )
        level_dbm = float(trace[peak_index])
        peak_frequency_hz = float(frequencies[peak_index])
        if level_dbm >= config.tinysa_abort_level_dbm:
            raise RuntimeError(
                "tinySA safety threshold exceeded: "
                f"{level_dbm:.2f} dBm >= {config.tinysa_abort_level_dbm:.2f} dBm"
            )
        levels.append(level_dbm)
        peak_frequencies.append(peak_frequency_hz)
        recorder.record_raw(
            stage=stage,
            phase_deg=phase_deg,
            active_tx0=active_tx0,
            active_tx1=active_tx1,
            repeat_index=repeat_index,
            peak_frequency_hz=peak_frequency_hz,
            level_dbm=level_dbm,
        )
    aggregate = PhaseAggregate(
        stage=stage,
        phase_deg=phase_deg,
        active_tx0=active_tx0,
        active_tx1=active_tx1,
        repeats=repeats,
        median_dbm=float(np.median(levels)),
        minimum_dbm=float(np.min(levels)),
        maximum_dbm=float(np.max(levels)),
        standard_deviation_db=float(np.std(levels)),
        median_peak_frequency_hz=float(np.median(peak_frequencies)),
    )
    recorder.add_aggregate(aggregate)
    return aggregate


def measure_phase_grid(
    transmitter: PlutoTransmitter,
    tinysa: TinySA,
    recorder: MeasurementRecorder,
    config: MeasurementConfig,
    *,
    stage: str,
    phases_deg: Sequence[float],
    repeats: int,
    locked_frequency_hz: float,
) -> list[PhaseAggregate]:
    results: list[PhaseAggregate] = []
    total = len(phases_deg)
    for index, phase_deg in enumerate(phases_deg, start=1):
        transmitter.start(phase_deg, active_tx0=True, active_tx1=True)
        time.sleep(config.settle_time_s)
        aggregate = measure_repeats(
            tinysa,
            recorder,
            config,
            stage=stage,
            phase_deg=phase_deg,
            active_tx0=True,
            active_tx1=True,
            repeats=repeats,
            locked_frequency_hz=locked_frequency_hz,
        )
        results.append(aggregate)
        print(
            f"[{stage} {index:03d}/{total:03d}] "
            f"phase={phase_deg:7.3f} deg  level={aggregate.median_dbm:8.3f} dBm"
        )
    return results


def minimum_result(results: Sequence[PhaseAggregate]) -> PhaseAggregate:
    if not results:
        raise ValueError("no phase results")
    return min(results, key=lambda item: item.median_dbm)


def maximum_result(results: Sequence[PhaseAggregate]) -> PhaseAggregate:
    if not results:
        raise ValueError("no phase results")
    return max(results, key=lambda item: item.median_dbm)


def save_plot(recorder: MeasurementRecorder) -> Path | None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    phase_rows = [row for row in recorder.aggregates if row.phase_deg is not None]
    if not phase_rows:
        return None
    stage_order = (
        "coarse",
        "peak_fine",
        "null_fine",
        "null_precision",
        "verify_peak_1",
        "verify_null_1",
        "verify_peak_2",
        "verify_null_2",
    )
    figure, axes = plt.subplots(2, 1, figsize=(10, 9), constrained_layout=True)
    coarse = [row for row in phase_rows if row.stage == "coarse"]
    axes[0].plot(
        [row.phase_deg for row in coarse],
        [row.median_dbm for row in coarse],
        marker="o",
    )
    axes[0].set_xlim(0.0, 360.0)
    axes[0].set_xlabel("Commanded TX1 phase relative to TX0 [deg]")
    axes[0].set_ylabel("tinySA input [dBm]")
    axes[0].set_title("Coarse 0-360 degree phase sweep")
    axes[0].grid(True, alpha=0.3)
    for stage in stage_order[1:]:
        rows = [row for row in phase_rows if row.stage == stage]
        if rows:
            axes[1].plot(
                [row.phase_deg for row in rows],
                [row.median_dbm for row in rows],
                marker=".",
                linestyle="-" if len(rows) > 1 else "none",
                label=stage,
            )
    axes[1].set_xlabel("Commanded TX1 phase relative to TX0 [deg]")
    axes[1].set_ylabel("tinySA input [dBm]")
    axes[1].set_title("Fine searches and verification")
    axes[1].grid(True, alpha=0.3)
    if axes[1].lines:
        axes[1].legend(loc="best")
    path = recorder.directory / "phase_sweep.png"
    figure.savefig(path, dpi=160)
    plt.close(figure)
    return path


def run_measurement(
    config: MeasurementConfig,
    *,
    tinysa_port: str,
    output_root: Path,
    rf_connections_verified: bool,
) -> Path:
    if not rf_connections_verified:
        raise RuntimeError(
            "RF output is locked. Verify Pluto TX0/TX1 -> Wilkinson -> 10 dB ATT "
            "-> tinySA, then pass --rf-connections-verified."
        )
    recorder: MeasurementRecorder | None = None
    transmitter: PlutoTransmitter | None = None
    try:
        with TinySA(
            tinysa_port,
            timeout_s=config.serial_timeout_s,
            zero_dbm=config.tinysa_zero_dbm,
        ) as tinysa:
            info = tinysa.info()
            if "tinysa" not in info.lower():
                raise RuntimeError(
                    "The selected serial port did not identify itself as a tinySA:\n"
                    + info.strip()
                )
            tinysa.configure_input(config)
            recorder = MeasurementRecorder(output_root, config, info)
            print(f"Output directory: {recorder.directory}")
            if config.tinysa_acquisition == "hop":
                print(
                    f"RF tone: {config.rf_tone_hz / 1e9:.9f} GHz, "
                    f"tinySA hop: {config.measured_tone_hz} Hz"
                )
            else:
                print(
                    f"RF tone: {config.rf_tone_hz / 1e9:.9f} GHz, "
                    f"scan: {config.scan_start_hz}..{config.scan_stop_hz} Hz"
                )

            with PlutoTransmitter(config) as transmitter:
                print("Pluto:", json.dumps(transmitter.status(), ensure_ascii=False))

                noise_before = measure_repeats(
                    tinysa,
                    recorder,
                    config,
                    stage="noise_before",
                    phase_deg=None,
                    active_tx0=False,
                    active_tx1=False,
                    repeats=config.branch_repeats,
                )
                print(f"TX OFF noise peak: {noise_before.median_dbm:.3f} dBm")

                transmitter.start(0.0, active_tx0=True, active_tx1=False)
                time.sleep(config.settle_time_s)
                tx0_only = measure_repeats(
                    tinysa,
                    recorder,
                    config,
                    stage="tx0_only",
                    phase_deg=0.0,
                    active_tx0=True,
                    active_tx1=False,
                    repeats=config.branch_repeats,
                )
                transmitter.start(0.0, active_tx0=False, active_tx1=True)
                time.sleep(config.settle_time_s)
                tx1_only = measure_repeats(
                    tinysa,
                    recorder,
                    config,
                    stage="tx1_only",
                    phase_deg=0.0,
                    active_tx0=False,
                    active_tx1=True,
                    repeats=config.branch_repeats,
                )
                branch_difference_db = tx1_only.median_dbm - tx0_only.median_dbm
                print(
                    f"Branch levels: TX0={tx0_only.median_dbm:.3f} dBm, "
                    f"TX1={tx1_only.median_dbm:.3f} dBm, "
                    f"TX1-TX0={branch_difference_db:+.3f} dB"
                )
                for label, branch in (("TX0", tx0_only), ("TX1", tx1_only)):
                    spread_db = branch.maximum_dbm - branch.minimum_dbm
                    snr_db = branch.median_dbm - noise_before.median_dbm
                    frequency_error_hz = abs(
                        branch.median_peak_frequency_hz - config.rf_tone_hz
                    )
                    if spread_db > config.maximum_branch_spread_db:
                        raise RuntimeError(
                            f"{label} tone is not stable across repeats: spread "
                            f"{spread_db:.3f} dB exceeds "
                            f"{config.maximum_branch_spread_db:.3f} dB."
                        )
                    if snr_db < config.minimum_branch_snr_db:
                        raise RuntimeError(
                            f"{label} tone is not sufficiently above the TX-OFF scan peak: "
                            f"{snr_db:.3f} dB < {config.minimum_branch_snr_db:.3f} dB."
                        )
                    if frequency_error_hz > config.maximum_tone_frequency_error_hz:
                        raise RuntimeError(
                            f"{label} scan peak is not at the expected RF tone: error "
                            f"{frequency_error_hz:.0f} Hz exceeds "
                            f"{config.maximum_tone_frequency_error_hz:.0f} Hz."
                        )
                if abs(branch_difference_db) > config.maximum_branch_difference_db:
                    raise RuntimeError(
                        "Branch amplitude mismatch is too large for a deep-null sweep: "
                        f"{branch_difference_db:+.3f} dB; limit is "
                        f"+/-{config.maximum_branch_difference_db:.3f} dB. "
                        "Adjust --tx1-gain or the RF path, then rerun."
                    )

                locked_frequency_hz = float(
                    np.median(
                        [
                            tx0_only.median_peak_frequency_hz,
                            tx1_only.median_peak_frequency_hz,
                        ]
                    )
                )
                transmitter.safe()
                noise_locked_before = measure_repeats(
                    tinysa,
                    recorder,
                    config,
                    stage="noise_locked_before",
                    phase_deg=None,
                    active_tx0=False,
                    active_tx1=False,
                    repeats=config.branch_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )
                print(f"Locked tone bin: {locked_frequency_hz:.0f} Hz")

                coarse = measure_phase_grid(
                    transmitter,
                    tinysa,
                    recorder,
                    config,
                    stage="coarse",
                    phases_deg=coarse_phase_grid(config.coarse_step_deg),
                    repeats=config.coarse_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )
                coarse_null = minimum_result(coarse)
                assert coarse_null.phase_deg is not None
                constructive_center_deg = wrap_phase_deg(coarse_null.phase_deg + 180.0)

                peak_fine = measure_phase_grid(
                    transmitter,
                    tinysa,
                    recorder,
                    config,
                    stage="peak_fine",
                    phases_deg=local_phase_grid(
                        constructive_center_deg,
                        config.fine_half_width_deg,
                        config.fine_step_deg,
                    ),
                    repeats=config.fine_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )
                null_fine = measure_phase_grid(
                    transmitter,
                    tinysa,
                    recorder,
                    config,
                    stage="null_fine",
                    phases_deg=local_phase_grid(
                        coarse_null.phase_deg,
                        config.fine_half_width_deg,
                        config.fine_step_deg,
                    ),
                    repeats=config.fine_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )
                _ = maximum_result(peak_fine)
                fine_null = minimum_result(null_fine)
                assert fine_null.phase_deg is not None

                null_precision = measure_phase_grid(
                    transmitter,
                    tinysa,
                    recorder,
                    config,
                    stage="null_precision",
                    phases_deg=local_phase_grid(
                        fine_null.phase_deg,
                        config.null_half_width_deg,
                        config.null_step_deg,
                    ),
                    repeats=config.precision_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )
                null = minimum_result(null_precision)
                assert null.phase_deg is not None

                peak_phase_deg = wrap_phase_deg(null.phase_deg + 180.0)
                peak = measure_phase_grid(
                    transmitter,
                    tinysa,
                    recorder,
                    config,
                    stage="peak_from_null",
                    phases_deg=[peak_phase_deg],
                    repeats=config.precision_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )[0]
                assert peak.phase_deg is not None

                verification: list[PhaseAggregate] = []
                for stage, phase in (
                    ("verify_peak_1", peak.phase_deg),
                    ("verify_null_1", null.phase_deg),
                    ("verify_peak_2", peak.phase_deg),
                    ("verify_null_2", null.phase_deg),
                ):
                    verification.extend(
                        measure_phase_grid(
                            transmitter,
                            tinysa,
                            recorder,
                            config,
                            stage=stage,
                            phases_deg=[phase],
                            repeats=config.precision_repeats,
                            locked_frequency_hz=locked_frequency_hz,
                        )
                    )

                transmitter.safe()
                noise_after = measure_repeats(
                    tinysa,
                    recorder,
                    config,
                    stage="noise_after",
                    phase_deg=None,
                    active_tx0=False,
                    active_tx1=False,
                    repeats=config.precision_repeats,
                    locked_frequency_hz=locked_frequency_hz,
                )

                separation = circular_separation_deg(peak.phase_deg, null.phase_deg)
                null_depth_db = peak.median_dbm - null.median_dbm
                noise_margin_db = null.median_dbm - noise_after.median_dbm
                verify_peak_levels = [
                    row.median_dbm for row in verification if "verify_peak" in row.stage
                ]
                verify_null_levels = [
                    row.median_dbm for row in verification if "verify_null" in row.stage
                ]
                summary = {
                    "status": "complete",
                    "completed_at_utc": utc_timestamp(),
                    "measurement_scope": (
                        "Pluto TX paths, cables, Wilkinson combiner, external attenuator, "
                        "and tinySA; not Wilkinson alone"
                    ),
                    "peak": asdict(peak),
                    "null": asdict(null),
                    "peak_estimated_wilkinson_output_dbm": (
                        peak.median_dbm + config.external_attenuation_db
                    ),
                    "null_estimated_wilkinson_output_dbm": (
                        null.median_dbm + config.external_attenuation_db
                    ),
                    "null_depth_db": null_depth_db,
                    "peak_null_separation_deg": separation,
                    "peak_null_separation_error_from_180_deg": abs(180.0 - separation),
                    "tx0_only_dbm": tx0_only.median_dbm,
                    "tx1_only_dbm": tx1_only.median_dbm,
                    "tx1_minus_tx0_db": branch_difference_db,
                    "noise_before_dbm": noise_before.median_dbm,
                    "noise_locked_before_dbm": noise_locked_before.median_dbm,
                    "noise_after_dbm": noise_after.median_dbm,
                    "null_noise_margin_db": noise_margin_db,
                    "null_is_noise_limited": (
                        noise_margin_db < config.minimum_null_noise_margin_db
                    ),
                    "verification_peak_dbm": verify_peak_levels,
                    "verification_null_dbm": verify_null_levels,
                    "verification_peak_spread_db": (
                        max(verify_peak_levels) - min(verify_peak_levels)
                    ),
                    "verification_null_spread_db": (
                        max(verify_null_levels) - min(verify_null_levels)
                    ),
                    "locked_tone_frequency_hz": locked_frequency_hz,
                    "external_attenuation_db": config.external_attenuation_db,
                    "absolute_output_note": (
                        "Corrected output levels add the configured external attenuation; "
                        "they are estimates if the attenuator value is nominal."
                    ),
                }
                recorder.write_aggregates()
                recorder.write_summary(summary)
                save_plot(recorder)
                print("\nMeasurement result")
                print(
                    f"  Peak: {peak.phase_deg:.3f} deg, {peak.median_dbm:.3f} dBm "
                    "at tinySA input"
                )
                print(
                    f"  Null: {null.phase_deg:.3f} deg, {null.median_dbm:.3f} dBm "
                    "at tinySA input"
                )
                print(f"  Null depth: {null_depth_db:.3f} dB")
                print(f"  Peak-null separation: {separation:.3f} deg")
                print(
                    f"  Null-to-noise margin: {noise_margin_db:.3f} dB "
                    f"({'NOISE LIMITED' if summary['null_is_noise_limited'] else 'measurable'})"
                )
                return recorder.directory
    except BaseException as exc:
        if recorder is not None:
            failure = {
                "status": "failed" if not isinstance(exc, KeyboardInterrupt) else "interrupted",
                "timestamp_utc": utc_timestamp(),
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            try:
                recorder.write_aggregates()
                recorder.write_summary(failure)
                save_plot(recorder)
            except Exception:
                pass
        raise
    finally:
        if transmitter is not None:
            transmitter.safe()
        if recorder is not None:
            recorder.close()


def list_serial_ports() -> int:
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise RuntimeError("pyserial is required; install the 'pyserial' package") from exc
    ports = list(list_ports.comports())
    if not ports:
        print("No serial ports found.")
        return 1
    for port in ports:
        print(f"{port.device}\t{port.description}\tHWID={port.hwid}")
    return 0


def check_hardware(tinysa_port: str, pluto_uri: str, timeout_s: float) -> int:
    with TinySA(tinysa_port, timeout_s=timeout_s) as tinysa:
        print("tinySA info:")
        print(tinysa.info().strip())
    prepare_libiio_windows()
    try:
        import adi
    except ImportError as exc:
        raise RuntimeError("pyadi-iio is required; install the 'pyadi-iio' package") from exc
    sdr = adi.ad9361(uri=pluto_uri)
    try:
        print("Pluto status (read only):")
        print(f"  URI: {pluto_uri}")
        print(f"  sample_rate_hz: {int(sdr.sample_rate)}")
        print(f"  tx_lo_hz: {int(sdr.tx_lo)}")
        print(f"  tx_rf_bandwidth_hz: {int(sdr.tx_rf_bandwidth)}")
    finally:
        sdr.close()
    return 0


def run_selftest() -> int:
    config = MeasurementConfig()
    assert config.rf_tone_hz == 2_413_000_000
    assert config.sample_count * config.tone_hz / config.sample_rate_hz == 500
    assert coarse_phase_grid(10.0) == [float(value) for value in range(0, 360, 10)]
    local = local_phase_grid(0.0, 1.0, 0.1)
    assert len(local) == 21
    assert math.isclose(local[0], 359.0)
    assert math.isclose(local[-1], 1.0)
    source_levels = [-91.25, -62.5, -33.125, -70.0]
    frame = make_synthetic_scanraw_frame(source_levels, DEFAULT_TINYSA_ZERO_DBM)
    decoded = parse_scanraw_frame(
        frame, len(source_levels), zero_dbm=DEFAULT_TINYSA_ZERO_DBM
    )
    assert np.allclose(decoded, source_levels, atol=1.0 / 32.0)
    frequencies = scan_frequencies(100, 200, 4)
    assert np.allclose(frequencies, [100.0, 125.0, 150.0, 175.0])
    assert circular_separation_deg(62.6, 242.6) == 180.0
    print("selftest: PASS")
    return 0


def config_from_args(args: argparse.Namespace) -> MeasurementConfig:
    return MeasurementConfig(
        pluto_uri=args.pluto_uri,
        tx_source=args.tx_source,
        tinysa_acquisition=args.tinysa_acquisition,
        measurement_frequency_hz=args.measurement_frequency_hz,
        hop_span_hz=args.hop_span_hz,
        hop_points=args.hop_points,
        sample_rate_hz=args.sample_rate_hz,
        tx_lo_hz=args.tx_lo_hz,
        tone_hz=args.tone_hz,
        tx_rf_bandwidth_hz=args.tx_rf_bandwidth_hz,
        sample_count=args.sample_count,
        iq_amplitude=args.iq_amplitude,
        tx0_gain_db=args.tx0_gain_db,
        tx1_gain_db=args.tx1_gain_db,
        external_attenuation_db=args.external_attenuation_db,
        scan_span_hz=args.scan_span_hz,
        scan_points=args.scan_points,
        analysis_half_width_hz=args.analysis_half_width_hz,
        tinysa_rbw_khz=args.tinysa_rbw_khz,
        tinysa_internal_attenuation_db=args.tinysa_internal_attenuation_db,
        tinysa_zero_dbm=args.tinysa_zero_dbm,
        tinysa_abort_level_dbm=args.tinysa_abort_level_dbm,
        settle_time_s=args.settle_time_s,
        branch_repeats=args.branch_repeats,
        coarse_repeats=args.coarse_repeats,
        fine_repeats=args.fine_repeats,
        precision_repeats=args.precision_repeats,
        coarse_step_deg=args.coarse_step_deg,
        fine_half_width_deg=args.fine_half_width_deg,
        fine_step_deg=args.fine_step_deg,
        null_half_width_deg=args.null_half_width_deg,
        null_step_deg=args.null_step_deg,
        maximum_branch_difference_db=args.maximum_branch_difference_db,
        maximum_branch_spread_db=args.maximum_branch_spread_db,
        minimum_branch_snr_db=args.minimum_branch_snr_db,
        maximum_tone_frequency_error_hz=args.maximum_tone_frequency_error_hz,
        minimum_null_noise_margin_db=args.minimum_null_noise_margin_db,
        serial_timeout_s=args.serial_timeout_s,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Measure Pluto 2TX Wilkinson peak/null with a tinySA Ultra+."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("selftest", help="run hardware-free parser/math checks")
    subparsers.add_parser("ports", help="list Windows serial ports")

    check = subparsers.add_parser("check", help="identify tinySA and read Pluto status")
    check.add_argument("--tinysa-port", required=True, help="explicit COM port, e.g. COM6")
    check.add_argument("--pluto-uri", default="ip:192.168.2.1")
    check.add_argument("--serial-timeout-s", type=float, default=120.0)

    measure = subparsers.add_parser("measure", help="perform the guarded RF measurement")
    measure.add_argument("--tinysa-port", required=True, help="explicit COM port, e.g. COM6")
    measure.add_argument("--pluto-uri", default="ip:192.168.2.1")
    measure.add_argument("--tx-source", choices=("dds", "dma"), default="dds")
    measure.add_argument(
        "--tinysa-acquisition", choices=("hop", "scan"), default="hop"
    )
    measure.add_argument("--measurement-frequency-hz", type=int, default=0)
    measure.add_argument("--hop-span-hz", type=int, default=100_000)
    measure.add_argument("--hop-points", type=int, default=11)
    measure.add_argument("--output-root", type=Path, default=Path("captures"))
    measure.add_argument(
        "--rf-connections-verified",
        action="store_true",
        help="required acknowledgment of Wilkinson, 10 dB ATT, tinySA, and 50-ohm wiring",
    )
    measure.add_argument("--sample-rate-hz", type=int, default=DEFAULT_SAMPLE_RATE_HZ)
    measure.add_argument("--tx-lo-hz", type=int, default=DEFAULT_TX_LO_HZ)
    measure.add_argument("--tone-hz", type=int, default=DEFAULT_TONE_HZ)
    measure.add_argument("--tx-rf-bandwidth-hz", type=int, default=20_000_000)
    measure.add_argument("--sample-count", type=int, default=DEFAULT_SAMPLE_COUNT)
    measure.add_argument("--iq-amplitude", type=float, default=DEFAULT_IQ_AMPLITUDE)
    measure.add_argument("--tx0-gain-db", type=float, default=-30.0)
    measure.add_argument("--tx1-gain-db", type=float, default=-29.0)
    measure.add_argument("--external-attenuation-db", type=float, default=10.0)
    measure.add_argument("--scan-span-hz", type=int, default=4_000_000)
    measure.add_argument("--scan-points", type=int, default=401)
    measure.add_argument("--analysis-half-width-hz", type=int, default=100_000)
    measure.add_argument("--tinysa-rbw-khz", type=float, default=10.0)
    measure.add_argument("--tinysa-internal-attenuation-db", type=int, default=0)
    measure.add_argument("--tinysa-zero-dbm", type=float, default=DEFAULT_TINYSA_ZERO_DBM)
    measure.add_argument("--tinysa-abort-level-dbm", type=float, default=-10.0)
    measure.add_argument("--settle-time-s", type=float, default=0.30)
    measure.add_argument("--branch-repeats", type=int, default=3)
    measure.add_argument("--coarse-repeats", type=int, default=3)
    measure.add_argument("--fine-repeats", type=int, default=5)
    measure.add_argument("--precision-repeats", type=int, default=7)
    measure.add_argument("--coarse-step-deg", type=float, default=10.0)
    measure.add_argument("--fine-half-width-deg", type=float, default=10.0)
    measure.add_argument("--fine-step-deg", type=float, default=1.0)
    measure.add_argument("--null-half-width-deg", type=float, default=1.0)
    measure.add_argument("--null-step-deg", type=float, default=0.1)
    measure.add_argument("--maximum-branch-difference-db", type=float, default=0.30)
    measure.add_argument("--maximum-branch-spread-db", type=float, default=2.0)
    measure.add_argument("--minimum-branch-snr-db", type=float, default=10.0)
    measure.add_argument("--maximum-tone-frequency-error-hz", type=float, default=50_000.0)
    measure.add_argument("--minimum-null-noise-margin-db", type=float, default=6.0)
    measure.add_argument("--serial-timeout-s", type=float, default=120.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "selftest":
            return run_selftest()
        if args.command == "ports":
            return list_serial_ports()
        if args.command == "check":
            return check_hardware(args.tinysa_port, args.pluto_uri, args.serial_timeout_s)
        if args.command == "measure":
            config = config_from_args(args)
            directory = run_measurement(
                config,
                tinysa_port=args.tinysa_port,
                output_root=args.output_root,
                rf_connections_verified=args.rf_connections_verified,
            )
            print(f"Saved measurement artifacts to {directory}")
            return 0
        parser.error(f"unknown command: {args.command}")
    except KeyboardInterrupt:
        print("\nInterrupted; Pluto TX was returned to the safe state.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
