"""Mean-only Welch PSD with identical window, overlap, detrend and normalization.

Independent FFT batches may run on two CPU threads. Never downsample the IQ.
"""
from functools import lru_cache, partial
import numpy as np


@lru_cache(maxsize=8)
def _constants(sample_rate,nfft):
    w=.5-.5*np.cos(2*np.pi*np.arange(nfft)/nfft)
    frequency=np.fft.fftshift(np.fft.fftfreq(nfft,1/sample_rate))
    w.setflags(write=False);frequency.setflags(write=False)
    return w,frequency,sample_rate*np.sum(w*w)


def _power_sum(frames,window):
    x=np.array(frames,copy=True)
    x-=x.mean(axis=1,keepdims=True)
    x*=window
    fft=np.fft.fft(x,axis=1)
    return (fft.real**2+fft.imag**2).sum(axis=0)


def welch_mean(iq,sample_rate,nfft,executor=None):
    iq=np.asarray(iq)
    if iq.ndim!=1 or len(iq)<nfft or nfft<16 or nfft%2 or sample_rate<=0:
        raise ValueError('Invalid IQ length, even FFT length, or sample rate')
    if not np.all(np.isfinite(iq)):raise ValueError('IQ contains non-finite samples')
    # The RX path supplies complex128. Preserve V1's dtype-specific detrend
    # behavior for other callers rather than changing intermediate precision.
    if iq.dtype != np.complex128:
        from spectrum_math import welch_complex
        frequency,mean,_,_=welch_complex(iq,sample_rate,nfft)
        return frequency,mean
    window,frequency,normalization=_constants(sample_rate,nfft)
    frames=np.lib.stride_tricks.sliding_window_view(iq,nfft)[::nfft//2]
    batches=(frames[i:i+64] for i in range(0,len(frames),64))
    operation=partial(_power_sum,window=window)
    values=executor.map(operation,batches) if executor else map(operation,batches)
    mean=np.zeros(nfft)
    for value in values:mean+=value
    return frequency,np.fft.fftshift(mean/(len(frames)*normalization))
