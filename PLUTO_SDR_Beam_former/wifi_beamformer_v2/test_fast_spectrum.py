import unittest
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from fast_spectrum import welch_mean
from spectrum_math import welch_complex,rebin_psd


class FastSpectrumTests(unittest.TestCase):
    def test_same_iq_same_psd_all_sample_lengths(self):
        rng=np.random.default_rng(925)
        with ThreadPoolExecutor(max_workers=2) as executor:
            for n in (65536,262144,1048576):
                x=(rng.normal(size=n)+1j*rng.normal(size=n))*50
                x+=300*np.exp(2j*np.pi*5.125e6*np.arange(n)/25e6)+71+23j
                f,reference,_,_=welch_complex(x,25e6,4096)
                actual_f,actual=welch_mean(x,25e6,4096,executor)
                np.testing.assert_array_equal(f,actual_f)
                np.testing.assert_allclose(actual,reference,rtol=1e-12,atol=1e-15)
                edges=np.linspace(2408e6,2416e6,161)
                np.testing.assert_allclose(rebin_psd(2407e6+f,actual,edges),rebin_psd(2407e6+f,reference,edges),rtol=1e-12,atol=1e-15)
            np.testing.assert_array_equal(welch_mean(np.zeros(65536),25e6,4096,executor)[1],np.zeros(4096))
            short=x[:65536].astype(np.complex64)
            np.testing.assert_array_equal(welch_mean(short,25e6,4096,executor)[1],welch_complex(short,25e6,4096)[1])
            with self.assertRaises(ValueError):welch_mean(np.full(65536,np.nan),25e6,4096,executor)
