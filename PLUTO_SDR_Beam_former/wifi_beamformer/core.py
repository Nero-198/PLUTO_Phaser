"""Receive phase conventions and broadband IQ power; no hardware imports."""
import math
import numpy as np

C = 299_792_458.0


def steering_phase(frequency_hz, spacing_m, angle_deg, offset_deg=0.0, polarity=1):
    """x2/x1 = exp(j*(2*pi*f*d*sin(theta)/c + offset)).

    A positive phase command adds polarity * command to CH2's RF phase.
    """
    if not all(math.isfinite(v) for v in (frequency_hz, spacing_m, angle_deg, offset_deg)):
        raise ValueError("Parameters must be finite")
    if not 2.4e9 <= frequency_hz <= 2.5e9 or not 0 < spacing_m < C / (2 * frequency_hz):
        raise ValueError("Use 2.4-2.5 GHz and spacing strictly below half a wavelength")
    if not -90 <= angle_deg <= 90 or polarity not in (-1, 1):
        raise ValueError("Angle must be -90..90; polarity must be -1 or +1")
    arrival = 360 * frequency_hz * spacing_m / C * math.sin(math.radians(angle_deg))
    requested = (-(arrival + offset_deg) / polarity) % 360
    quantized = (math.floor(requested / 22.5 + 0.5) % 16) * 22.5
    return requested, quantized


def power_metrics(iq, sample_rate, bandwidth):
    """Integrated FFT-band power in ADC-count squared, after block DC removal.

    Rectangular-window Parseval normalization. No dBm/dBFS calibration assumed.
    """
    x = np.asarray(iq)
    if x.ndim != 1 or x.size < 16 or not np.all(np.isfinite(x)):
        raise ValueError("Expected a finite 1-D IQ block of at least 16 samples")
    if not 0 < bandwidth <= sample_rate:
        raise ValueError("Bandwidth must be positive and no larger than sample rate")
    clipped = np.mean((np.abs(x.real) >= 2047) | (np.abs(x.imag) >= 2047))
    spectrum = np.fft.fft(x - np.mean(x))
    bins = np.abs(np.fft.fftfreq(x.size, 1 / sample_rate)) <= bandwidth / 2
    power = float(np.sum(np.abs(spectrum[bins]) ** 2) / x.size ** 2)
    return power, float(clipped)


def db(value):
    return 10 * math.log10(max(float(value), 1e-30))
