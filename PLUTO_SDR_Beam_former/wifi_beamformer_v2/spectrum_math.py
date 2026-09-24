"""Complex-IQ PSD and power-conserving RF tiling (no hardware imports)."""
import numpy as np


def angle_grid(start=-90, stop=90, step=5):
    if not np.all(np.isfinite([start, stop, step])) or not -90 <= start <= stop <= 90 or step <= 0:
        raise ValueError('Use -90 <= start <= stop <= 90 and positive step')
    count = (stop - start) / step
    if not np.isclose(count, round(count), atol=1e-8):
        raise ValueError('Angle range must be an integer multiple of angle step')
    return np.linspace(start, stop, round(count) + 1)


def frequency_plan(start=2.4e9, stop=2.5e9, bin_hz=50000, tile_hz=8e6, lo_offset_hz=5e6):
    if not np.all(np.isfinite([start, stop, bin_hz, tile_hz, lo_offset_hz])):
        raise ValueError('Frequency parameters must be finite')
    if not 2.4e9 <= start < stop <= 2.5e9 or bin_hz <= 0 or tile_hz <= 0:
        raise ValueError('Use 2.4..2.5 GHz, positive output bin and tile widths')
    n = (stop - start) / bin_hz
    nt = tile_hz / bin_hz
    if not np.isclose(n, round(n)) or not np.isclose(nt, round(nt)) or nt < 1:
        raise ValueError('Frequency range and tile width must divide into whole output bins')
    edges = start + np.arange(round(n) + 1) * bin_hz
    tiles = []
    for first in range(0, round(n), round(nt)):
        last = min(first + round(nt), round(n))
        center = (edges[first] + edges[last]) / 2
        tiles.append(dict(index=len(tiles), first=first, last=last,
                          low_hz=float(edges[first]), high_hz=float(edges[last]),
                          steering_hz=float(center), lo_hz=round(center-lo_offset_hz)))
    return edges, tiles


def welch_complex(iq, sample_rate, nfft):
    """Two-sided, periodic Hann, 50% overlap. Units: ADC count^2/Hz.

    No factor of two for complex IQ. Peak is a per-frequency maximum over
    short FFT frames, not the PSD of one simultaneous waveform.
    """
    iq = np.asarray(iq)
    if iq.ndim != 1 or len(iq) < nfft or nfft < 16 or nfft % 2 or sample_rate <= 0:
        raise ValueError('Invalid IQ length, even FFT length, or sample rate')
    if not np.all(np.isfinite(iq)):
        raise ValueError('IQ contains non-finite samples')
    w = .5 - .5 * np.cos(2*np.pi*np.arange(nfft)/nfft)
    frames = np.lib.stride_tricks.sliding_window_view(iq, nfft)[::nfft//2]
    mean = np.zeros(nfft)
    peak = np.zeros(nfft)
    # Bound temporary allocations even for long blocks / large FFTs.
    for begin in range(0, len(frames), 64):
        x = frames[begin:begin+64]
        x = (x-x.mean(axis=1, keepdims=True))*w
        p = abs(np.fft.fft(x, axis=1))**2/(sample_rate*np.sum(w*w))
        mean += p.sum(axis=0)
        peak = np.maximum(peak, p.max(axis=0))
    return (np.fft.fftshift(np.fft.fftfreq(nfft, 1/sample_rate)),
            np.fft.fftshift(mean/len(frames)), np.fft.fftshift(peak), len(frames))


def rebin_psd(freq_hz, psd, output_edges_hz):
    """Integrate piecewise-constant FFT-bin densities into exact output bins.

    Fractional overlap at edges preserves power; interpolation of dB would not.
    No extrapolation: uncovered bins raise, rather than silently becoming zero.
    """
    freq_hz, psd, edges = map(np.asarray, (freq_hz, psd, output_edges_hz))
    df = freq_hz[1]-freq_hz[0]
    if df <= 0 or not np.allclose(np.diff(freq_hz), df) or len(freq_hz) != len(psd):
        raise ValueError('FFT frequencies must be a uniform increasing grid')
    src_edges = np.r_[freq_hz-df/2, freq_hz[-1]+df/2]
    if np.any(np.diff(edges) <= 0) or edges[0] < src_edges[0] or edges[-1] > src_edges[-1]:
        raise ValueError('Requested RF bins are not covered by this FFT')
    integral = np.r_[0., np.cumsum(psd)*df]
    return np.diff(np.interp(edges, src_edges, integral))/np.diff(edges)


def db10(value):
    return 10*np.log10(np.maximum(value, 1e-30))
