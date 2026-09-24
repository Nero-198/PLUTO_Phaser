"""Compare attenuation experiments with a fixed short-window energy gate."""
import argparse,json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    p=argparse.ArgumentParser();p.add_argument('runs',nargs='+',type=Path);p.add_argument('--output',required=True,type=Path)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    states=['both_15','ch1_31.5','ch2_31.5','both_31.5']; summaries=[]
    fig,ax=plt.subplots(figsize=(9,5),layout='constrained')
    for i,run in enumerate(a.runs):
        data=np.load(run/'windows.npz'); items=[]
        for state in states:
            v=data['power'][data['state']==state]; s=v[v>1000]
            item=dict(state=state,blocks=len(v),active_blocks=int(np.any(v>1000,axis=1).sum()),
                      active_mean_db=float(10*np.log10(s.mean())) if len(s) else None)
            items.append(item)
        reference=items[0]['active_mean_db']
        for item in items:item['difference_from_both15_db']=item['active_mean_db']-reference if item['active_mean_db'] is not None else None
        summaries.append(dict(run=str(run),gate_db=30,states=items))
        ax.plot(states,[item['active_mean_db'] for item in items],'o-',label=f'Run {i+1}')
    ax.set(ylabel='Conditional mean power (dB ADC-count squared)',xlabel='Attenuator state (dB)',title='2412 MHz: response to individual path attenuation')
    ax.grid(alpha=.3);ax.legend();fig.savefig(a.output/'path_comparison.png',dpi=150)
    (a.output/'summary.json').write_text(json.dumps(summaries,indent=2),encoding='utf-8');print(json.dumps(summaries,indent=2))


if __name__=='__main__':main()
