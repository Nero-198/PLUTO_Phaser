"""Avoid decoding discarded blocks; validate bulk RX decoding against libiio.

Acquisition sequence, buffer length, refill count and settle time are unchanged.
Only libiio 0.x, RX0 I/Q, signed little-endian 16-bit storage is supported.
Other layouts retain the normal pyadi-iio path.
"""
import time
import numpy as np


class FastRx:
    def __init__(self, sdr):
        self.sdr = sdr
        self.channels = None
        self.bulk_verified = False
        self.info = dict(supported=False, verified=False, reason='not initialized')
        self.last_timing = {}

    def _initialize(self):
        if not self.sdr._rxbuf:
            self.sdr._rx_init_channels()
        if self.channels is not None:
            return
        names = getattr(self.sdr, '_rx_channel_names', [])
        if self.sdr.rx_enabled_channels != [0] or len(names)<2:
            self.channels = []; self.info['reason']='not RX0 I/Q'; return
        channels = [self.sdr._rxadc.find_channel(n) for n in names[:2]]
        formats = [c.data_format for c in channels]
        supported = (hasattr(self.sdr._rxbuf,'refill') and hasattr(self.sdr._rxbuf,'read')
                     and self.sdr._rxadc.sample_size == 4
                     and all(f.length==16 and f.shift==0 and f.is_signed and not f.is_be and getattr(f,'repeat',1)==1 for f in formats))
        self.channels = channels if supported else []
        self.info.update(supported=bool(supported), reason='same-buffer validation pending' if supported else 'unsupported buffer layout')

    def receive(self, discard=False):
        start=time.perf_counter()
        # The deployed pyadi/libiio uses _rxbuf/refill. Preserve SDK fallback.
        if hasattr(self.sdr,'_rx_stream'):
            result=self.sdr.rx();self.info.update(supported=False,reason='libiio 1.x fallback')
            self.last_timing={'sdk_s':time.perf_counter()-start}
            return None if discard else result
        self._initialize(); initialized=time.perf_counter()
        if not self.channels:
            result=self.sdr.rx();self.last_timing={'sdk_s':time.perf_counter()-start}
            return None if discard else result
        try:
            self.sdr._rxbuf.refill()
        except Exception:
            self.sdr.rx_destroy_buffer()
            raise
        refilled=time.perf_counter()
        if discard:
            result=None
        else:
            raw=self.sdr._rxbuf.read()
            if len(raw)!=self.sdr.rx_buffer_size*4:
                raise RuntimeError('Unexpected RX buffer length')
            packed=np.frombuffer(raw,dtype='<i2').reshape(-1,2)
            result=packed[:,0]+1j*packed[:,1]
            if not self.bulk_verified:
                parts=[np.frombuffer(c.read(self.sdr._rxbuf),dtype='<i2') for c in self.channels]
                reference=parts[0]+1j*parts[1]
                if not np.array_equal(result,reference):
                    self.channels=[]
                    self.info.update(supported=False,verified=False,reason='bulk mismatch; SDK fallback')
                    result=reference
                else:
                    self.bulk_verified=True
                    self.info.update(verified=True,reason='exact equality with libiio channel.read on same captured block',verified_samples=len(result))
        self.last_timing=dict(init_s=initialized-start,refill_s=refilled-initialized,decode_s=time.perf_counter()-refilled)
        return result
