"""Finite two-path attenuation response check, using short-window power."""
import csv,json
from pathlib import Path
from datetime import datetime,timezone
import numpy as np
from beamformer import Hardware,parser
from core import power_metrics
from burst_scan import window_powers


def main():
    a=parser().parse_args()
    if a.simulate or not a.port or a.mode!='scan' or a.repeats<1:
        raise ValueError('Use hardware scan mode with an explicit port and positive repeat count')
    out=a.output/('paths_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
    out.mkdir(parents=True,exist_ok=False)
    meta={'arguments':{k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()},'status':'started'}
    values=[]; states=[]; rounds=[]
    conditions={'both_15':(15,15),'ch1_31.5':(31.5,15),'ch2_31.5':(15,31.5),'both_31.5':(31.5,31.5)}
    rng=np.random.default_rng(88)
    try:
        with Hardware(a) as h, (out/'blocks.csv').open('w',newline='',encoding='utf-8') as f:
            meta['actual_device_settings']=h.actual
            w=csv.DictWriter(f,fieldnames=['round','state','power_counts2','clip_fraction'])
            w.writeheader()
            for repeat in range(a.repeats):
                for state in rng.permutation(list(conditions)):
                    att1,att2=conditions[state]
                    h.front.set_attenuation(1,att1); h.front.set_attenuation(2,att2)
                    h.phase(0)
                    iq=h.capture()
                    power,clip=power_metrics(iq,a.sample_rate,a.bandwidth)
                    w.writerow(dict(round=repeat,state=state,power_counts2=power,clip_fraction=clip)); f.flush()
                    values.append(window_powers(iq,a.sample_rate,a.bandwidth)); states.append(state); rounds.append(repeat)
                    if clip: raise RuntimeError('ADC clipping')
                if (repeat+1)%5==0: print(f'Path round {repeat+1}/{a.repeats}',flush=True)
            meta['status']='complete'
    except BaseException as e:
        meta.update(status='failed',error=str(e)); raise
    finally:
        np.savez_compressed(out/'windows.npz',power=np.array(values),state=np.array(states),round=np.array(rounds))
        (out/'run.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
        print(out,flush=True)


if __name__=='__main__': main()
