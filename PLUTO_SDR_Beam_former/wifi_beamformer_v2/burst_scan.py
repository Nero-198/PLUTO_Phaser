"""Phase scan with short-window statistics; energy gate is NOT an 802.11 detector."""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import numpy as np
from beamformer import Hardware, Simulation, parser
from core import db, power_metrics


def window_powers(iq, sample_rate, bandwidth, size=512):
    x=np.asarray(iq)
    x=x[:len(x)//size*size].reshape(-1,size)
    x=x-x.mean(axis=1,keepdims=True)
    spectrum=np.fft.fft(x,axis=1)
    bins=np.abs(np.fft.fftfreq(size,1/sample_rate))<=bandwidth/2
    return np.sum(abs(spectrum[:,bins])**2,axis=1)/size**2


def main():
    p=parser()
    p.add_argument('--gate-db',type=float,default=30,help='Fixed energy threshold in dB ADC-count squared')
    a=p.parse_args()
    if a.mode!='scan' or a.repeats<1 or a.samples<4096:
        p.error('Use scan mode, repeats >=1 and samples >=4096')
    if not 2.4e9<=a.frequency_mhz*1e6<=2.5e9 or not 0<a.bandwidth<=a.sample_rate<=30_720_000:
        p.error('Invalid frequency or sample rate/bandwidth')
    out=a.output/('burst_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
    out.mkdir(parents=True,exist_ok=False)
    meta={'arguments':{k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()},
          'status':'started','window_samples':512,'gate_is_wifi_detector':False}
    values=[]; phases=[]; rounds=[]
    rng=np.random.default_rng(99)
    try:
        with (Simulation(a) if a.simulate else Hardware(a)) as device, (out/'blocks.csv').open('w',newline='',encoding='utf-8') as f:
            meta['actual_device_settings']=device.actual
            w=csv.DictWriter(f,fieldnames=['round','phase_deg','power_counts2','clip_fraction','active_fraction','active_mean_counts2','p99_counts2','peak_counts2'])
            w.writeheader()
            for repeat in range(a.repeats):
                for phase in rng.permutation(np.arange(16)*22.5):
                    device.phase(float(phase))
                    iq=device.capture()
                    power,clip=power_metrics(iq,a.sample_rate,a.bandwidth)
                    v=window_powers(iq,a.sample_rate,a.bandwidth)
                    active=v[v>10**(a.gate_db/10)]
                    w.writerow(dict(round=repeat,phase_deg=phase,power_counts2=power,clip_fraction=clip,
                                    active_fraction=len(active)/len(v),active_mean_counts2=float(active.mean()) if len(active) else '',
                                    p99_counts2=float(np.quantile(v,.99)),peak_counts2=float(v.max())))
                    f.flush()
                    values.append(v); phases.append(float(phase)); rounds.append(repeat)
                    if clip:
                        raise RuntimeError('ADC clipping')
                print(f'Burst round {repeat+1}/{a.repeats}',flush=True)
            meta['status']='complete'
    except BaseException as e:
        meta.update(status='failed',error=str(e))
        raise
    finally:
        np.savez_compressed(out/'windows.npz',power=np.array(values),phase=np.array(phases),round=np.array(rounds))
        (out/'run.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
        print(out,flush=True)


if __name__=='__main__':
    main()
