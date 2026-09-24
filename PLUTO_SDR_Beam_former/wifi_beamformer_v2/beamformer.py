"""External two-element RF phase beamformer -> Wilkinson -> Pluto RX1."""
import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import numpy as np

from core import db, power_metrics, steering_phase


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["scan", "steer"])
    p.add_argument("--simulate", action="store_true", help="No hardware access")
    p.add_argument("--frequency-mhz", type=float, default=2437)
    p.add_argument("--spacing-m", type=float, default=0.05)
    p.add_argument("--angle-deg", type=float, default=0)
    p.add_argument("--offset-deg", type=float, default=0, help="CH2 minus CH1 measured phase at broadside, phase commands zero")
    p.add_argument("--polarity", type=int, choices=[-1, 1], default=1)
    p.add_argument("--port", help="RP2040 USB CDC port; required for hardware")
    p.add_argument("--uri", default="ip:192.168.2.1")
    p.add_argument("--libiio-dir", type=Path)
    p.add_argument("--sample-rate", type=int, default=25_000_000)
    p.add_argument("--bandwidth", type=int, default=20_000_000)
    p.add_argument("--samples", type=int, default=65536)
    p.add_argument("--repeats", type=int, default=8, help="Randomized complete scan rounds, or steer blocks")
    p.add_argument("--rx-gain", type=float, default=20)
    p.add_argument("--attenuation-db", type=float, default=15)
    p.add_argument("--lna", choices=["off", "on"], default="off")
    p.add_argument("--settle-ms", type=float, default=30)
    p.add_argument("--output", type=Path, default=Path(__file__).parent / "results")
    return p


class Hardware:
    def __init__(self, args):
        self.args, self.front, self.sdr = args, None, None

    def __enter__(self):
        # Reuse only the existing CDC transport, never its TX experiment session.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        from rx1_delay_sum import ExperimentConfig, RfFrontendSession, prepare_libiio_windows
        try:
            if self.args.libiio_dir is not None:
                prepare_libiio_windows(self.args.libiio_dir)
            import adi
            self.sdr = adi.ad9361(uri=self.args.uri)
            if getattr(self.args, 'receive_only_mute_tx', False):
                self.sdr.tx_hardwaregain_chan0 = -89.75
                self.sdr.tx_hardwaregain_chan1 = -89.75
                self.sdr.dds_scales = [0.0] * 8
                self.sdr.disable_dds()
                self.sdr.tx_destroy_buffer()
            self.sdr.rx_enabled_channels = [0]
            self.sdr.sample_rate = self.args.sample_rate
            self.sdr.rx_rf_bandwidth = self.args.bandwidth
            self.sdr.rx_lo = int(self.args.frequency_mhz * 1e6)
            self.sdr.gain_control_mode_chan0 = "manual"
            self.sdr.rx_hardwaregain_chan0 = self.args.rx_gain
            self.sdr.rx_buffer_size = self.args.samples
            self.actual = {k: getattr(self.sdr, k) for k in
                           ("sample_rate", "rx_rf_bandwidth", "rx_lo", "rx_hardwaregain_chan0")}
            if int(self.actual["sample_rate"]) != self.args.sample_rate:
                raise RuntimeError(f"Unexpected sample rate: {self.actual}")
            # AD9361 fractional-N tuning can read back a few Hz off target.
            if abs(int(self.actual["rx_lo"]) - int(self.args.frequency_mhz * 1e6)) > 100:
                raise RuntimeError(f"Unexpected LO: {self.actual}")
            self.front = RfFrontendSession(ExperimentConfig(serial_port=self.args.port))
            self.front.open()
            self.front.power_on_internal()
            self.front.set_attenuation("ALL", self.args.attenuation_db)
            self.front.set_lna("ALL", self.args.lna == "on")
            from fast_rx import FastRx
            self.fast_rx = FastRx(self.sdr) if getattr(self.args, 'fast_rx', False) else None
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def phase(self, value):
        self.front.set_phase(1, 0)
        self.front.set_phase(2, value)
        time.sleep(self.args.settle_ms / 1000)
        # Destroy pre-switch buffered data before starting a fresh snapshot.
        self.sdr.rx_destroy_buffer()
        self.sdr.rx()

    def capture(self):
        self.front.command("KEEPALIVE", r"^OK KEEPALIVE$")
        return self.fast_rx.receive() if self.fast_rx else self.sdr.rx()

    def discard(self):
        self.front.command("KEEPALIVE", r"^OK KEEPALIVE$")
        if self.fast_rx: self.fast_rx.receive(discard=True)
        else: self.sdr.rx()

    def __exit__(self, *exc):
        try:
            if self.front is not None:
                try:
                    self.front.safe()
                finally:
                    self.front.close()
        finally:
            if self.sdr is not None:
                self.sdr.rx_destroy_buffer()


class Simulation:
    def __init__(self, args):
        self.args, self.rng, self.value = args, np.random.default_rng(104), 0
        self.actual = {"simulation": True, "source_phase_deg": 67.5}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def phase(self, value):
        self.value = value

    def capture(self):
        n = self.args.samples
        signal = (self.rng.normal(size=n) + 1j * self.rng.normal(size=n)) * 80
        # A broadband stochastic test source, not an 802.11 waveform generator.
        response = 1 + np.exp(1j * np.deg2rad(67.5 + self.value))
        noise = (self.rng.normal(size=n) + 1j * self.rng.normal(size=n)) * 3
        return signal * response + noise


def main(argv=None):
    p = parser()
    a = p.parse_args(argv)
    try:
        requested, phase = steering_phase(a.frequency_mhz * 1e6, a.spacing_m,
                                         a.angle_deg, a.offset_deg, a.polarity)
        if not 1_000_000 <= a.bandwidth <= 20_000_000 or not a.bandwidth <= a.sample_rate <= 30_720_000:
            raise ValueError("Use bandwidth 1..20 MHz and bandwidth <= sample rate <= 30.72 MSPS")
        if not 4096 <= a.samples <= 4_194_304 or a.repeats < 1:
            raise ValueError("Use samples 4096..4194304 and repeats >= 1")
        if not -3 <= a.rx_gain <= 71 or not 0 <= a.attenuation_db <= 31.5:
            raise ValueError("Invalid receiver gain or attenuation")
        if a.attenuation_db * 2 != round(a.attenuation_db * 2):
            raise ValueError("Attenuation must be in 0.5 dB steps")
        if not 0 <= a.settle_ms <= 5000:
            raise ValueError("Settle time must be 0..5000 ms")
        if not a.simulate and not a.port:
            raise ValueError("Hardware mode requires --port COMx (internal frontend power only)")
    except ValueError as e:
        p.error(str(e))
    out = a.output / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out.mkdir(parents=True, exist_ok=False)
    meta = {"arguments": {k: str(v) if isinstance(v, Path) else v for k, v in vars(a).items()},
            "requested_phase_deg": requested, "quantized_phase_deg": phase,
            "status": "started", "power_unit": "ADC count squared, integrated selected baseband"}
    metadata = out / "run.json"
    metadata.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    totals = {}
    rng = np.random.default_rng(42)
    try:
        with (Simulation(a) if a.simulate else Hardware(a)) as device, (out / "measurements.csv").open("w", newline="", encoding="utf-8") as f:
            meta["actual_device_settings"] = device.actual
            writer = csv.DictWriter(f, fieldnames=["round", "time_utc", "phase_deg", "power_counts2", "power_db_counts2", "clip_fraction"])
            writer.writeheader()
            for repeat in range(a.repeats):
                phases = rng.permutation(np.arange(16) * 22.5) if a.mode == "scan" else [phase]
                for value in phases:
                    device.phase(float(value))
                    power, clip = power_metrics(device.capture(), a.sample_rate, a.bandwidth)
                    writer.writerow(dict(round=repeat, time_utc=datetime.now(timezone.utc).isoformat(),
                                         phase_deg=float(value), power_counts2=power,
                                         power_db_counts2=db(power), clip_fraction=clip))
                    f.flush()
                    if clip > 0:
                        raise RuntimeError("ADC clipping detected; reduce gain/increase attenuation. Result is invalid.")
                    totals.setdefault(float(value), []).append(power)
                print(f"Round {repeat + 1}/{a.repeats} complete", flush=True)
            means = {value: float(np.mean(values)) for value, values in totals.items()}
            best = max(means, key=means.get)
            meta.update(status="complete", maximum_observed_phase_deg=best,
                        phase_statistics=[dict(phase_deg=k, mean_power_counts2=means[k],
                                               std_power_counts2=float(np.std(v)), blocks=len(v))
                                          for k, v in sorted(totals.items())])
            print(f"Maximum observed phase: {best:g} deg (not a calibrated arrival angle)")
    except BaseException as e:
        meta.update(status="interrupted" if isinstance(e, KeyboardInterrupt) else "failed", error=str(e))
        raise
    finally:
        metadata.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"Results: {out}")


if __name__ == "__main__":
    main()
