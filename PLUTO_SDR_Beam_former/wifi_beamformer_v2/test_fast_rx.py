import unittest
from types import SimpleNamespace
import numpy as np
from fast_rx import FastRx


class Buffer:
    def __init__(self, packed): self.packed=packed; self.refills=0; self.reads=0
    def refill(self): self.refills+=1
    def read(self): self.reads+=1; return self.packed.tobytes()


class FastRxTests(unittest.TestCase):
    def device(self, mismatch=False):
        packed=np.array([[-2048,2047],[-1,0],[17,-37],[2047,-2048]],dtype='<i2')
        buf=Buffer(packed); reads=[]
        def channel(i):
            def read(b):
                self.assertIs(b,buf);reads.append(i)
                return (packed[:,i]+(1 if mismatch else 0)).astype('<i2').tobytes()
            return SimpleNamespace(data_format=SimpleNamespace(length=16,shift=0,is_signed=True,is_be=False,repeat=1),read=read)
        channels=[channel(0),channel(1)]
        sdr=SimpleNamespace(_rxbuf=buf,rx_enabled_channels=[0],_rx_channel_names=['i','q'],rx_buffer_size=4,
             _rxadc=SimpleNamespace(sample_size=4,find_channel=lambda n:channels[['i','q'].index(n)]),
             rx=lambda:np.full(4,123+456j),rx_destroy_buffer=lambda:setattr(sdr,'_rxbuf',None))
        return sdr,buf,packed,reads

    def test_full_discard_then_exact_bulk_read_preserves_sample_order(self):
        s,b,p,reads=self.device();rx=FastRx(s)
        self.assertIsNone(rx.receive(discard=True))
        self.assertEqual((b.refills,b.reads,len(reads)),(1,0,0))
        np.testing.assert_array_equal(rx.receive(),p[:,0]+1j*p[:,1])
        self.assertTrue(rx.info['verified'])
        self.assertEqual((b.refills,b.reads,len(reads)),(2,1,2))
        rx.receive();self.assertEqual(len(reads),2)

    def test_conversion_mismatch_returns_sdk_same_block_and_falls_back(self):
        s,b,p,reads=self.device(mismatch=True);rx=FastRx(s)
        np.testing.assert_array_equal(rx.receive(),(p[:,0]+1)+1j*(p[:,1]+1))
        self.assertEqual(b.refills,1);self.assertFalse(rx.info['verified'])
        np.testing.assert_array_equal(rx.receive(),np.full(4,123+456j))

    def test_unexpected_byte_count_is_not_plotted(self):
        s,b,p,reads=self.device();s.rx_buffer_size=5
        with self.assertRaisesRegex(RuntimeError,'length'):FastRx(s).receive()

    def test_refill_failure_destroys_buffer_before_propagating(self):
        s,b,p,reads=self.device()
        def fail():raise OSError('USB disconnected')
        b.refill=fail
        with self.assertRaises(OSError):FastRx(s).receive()
        self.assertIsNone(s._rxbuf)
