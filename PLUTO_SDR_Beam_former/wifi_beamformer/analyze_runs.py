"""Plot repeated phase scans and report reproducibility without a DOA claim."""
import argparse
import csv
import json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    p=argparse.ArgumentParser()
    p.add_argument('runs',nargs='+',type=Path)
    p.add_argument('--output',required=True,type=Path)
    a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=True)
    fig,axes=plt.subplots(2,1,figsize=(10,8),layout='constrained')
    summary=[]
    for number,path in enumerate(a.runs,1):
        rows=list(csv.DictReader((path/'measurements.csv').open()))
        phase=np.array([float(r['phase_deg']) for r in rows])
        power=np.array([float(r['power_counts2']) for r in rows])
        rounds=np.array([int(r['round']) for r in rows])
        phases=np.unique(phase)
        means=np.array([np.mean(power[phase==v]) for v in phases])
        split=(rounds.max()+1)//2
        halves=[]
        for select in [rounds<split,rounds>=split]:
            values=np.array([np.mean(power[(phase==v)&select]) for v in phases])
            halves.append(dict(peak_deg=float(phases[np.argmax(values)]),mean_db=(10*np.log10(values)).tolist()))
        item=dict(run=str(path),blocks=len(rows),rounds=int(rounds.max()+1),
                  peak_deg=float(phases[np.argmax(means)]),min_deg=float(phases[np.argmin(means)]),
                  max_mean_db=float(10*np.log10(means.max())),min_mean_db=float(10*np.log10(means.min())),
                  spread_db=float(10*np.log10(means.max()/means.min())),halves=halves,
                  clipping_blocks=sum(float(r['clip_fraction'])>0 for r in rows))
        summary.append(item)
        axes[0].plot(phases,10*np.log10(means),'o-',label=f'Run {number}: full mean')
        for i,half in enumerate(halves):
            axes[0].plot(phases,half['mean_db'],alpha=.35,linestyle=['--',':'][i],label=f'Run {number}: half {i+1}')
        axes[1].scatter(np.arange(len(rows)),10*np.log10(power),s=8,alpha=.5,label=f'Run {number}')
    axes[0].set(xlabel='CH2 phase command (deg), CH1 = 0 deg',ylabel='Mean power (dB ADC-count squared)',title='2412 MHz / 20 MHz band: repeated phase scans')
    axes[1].set(xlabel='Acquisition order within run',ylabel='Block power (dB ADC-count squared)',title='Time variation (includes signal-off intervals)')
    for ax in axes:
        ax.grid(alpha=.25); ax.legend(fontsize=8)
    fig.savefig(a.output/'phase_comparison.png',dpi=150)
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    main()
