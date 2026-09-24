"""Summarize energy-selected phase scans, including threshold sensitivity."""
import argparse,json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    p=argparse.ArgumentParser();p.add_argument('runs',nargs='+',type=Path);p.add_argument('--output',required=True,type=Path)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    fig,axes=plt.subplots(2,1,figsize=(10,8),layout='constrained');summary=[]
    for i,run in enumerate(a.runs,1):
        data=np.load(run/'windows.npz'); items=[];split=(int(data['round'].max())+1)//2
        for ph in np.unique(data['phase']):
            item={'phase_deg':float(ph)}
            for gate in [20,30,40]:
                v=data['power'][data['phase']==ph];s=v[v>10**(gate/10)]
                item[str(gate)]={'active_blocks':int(np.any(v>10**(gate/10),axis=1).sum()),'active_percent':float(np.mean(v>10**(gate/10))*100),
                                'mean_db':float(10*np.log10(s.mean())) if len(s) else None}
            for label,mask in [('first',data['round']<split),('second',data['round']>=split)]:
                v=data['power'][(data['phase']==ph)&mask];s=v[v>1000]
                item[label+'_db']=float(10*np.log10(s.mean())) if len(s) else None
            items.append(item)
        result={'run':str(run),'phases':items,'extrema':{}}
        for key in ['20','30','40']:
            valid=[v for v in items if v[key]['mean_db'] is not None]
            if valid:
                best=max(valid,key=lambda v:v[key]['mean_db']);worst=min(valid,key=lambda v:v[key]['mean_db'])
                result['extrema'][key]={'peak_deg':best['phase_deg'],'minimum_deg':worst['phase_deg'],'difference_db':best[key]['mean_db']-worst[key]['mean_db']}
        for key in ['first_db','second_db']:
            valid=[v for v in items if v[key] is not None]
            if valid:result['extrema'][key]={'peak_deg':max(valid,key=lambda v:v[key])['phase_deg'],'minimum_deg':min(valid,key=lambda v:v[key])['phase_deg']}
        summary.append(result)
        x=[v['phase_deg'] for v in items]
        axes[0].plot(x,[v['30']['mean_db'] for v in items],'o-',label=f'Run {i}: >30 dB')
        axes[0].plot(x,[v['40']['mean_db'] for v in items],'--',alpha=.6,label=f'Run {i}: >40 dB')
        axes[1].plot(x,[v['30']['active_blocks'] for v in items],'o-',label=f'Run {i}')
        print(json.dumps({'run':str(run),'extrema':result['extrema']}))
    axes[0].set(xlabel='CH2 phase command (deg)',ylabel='Conditional power (dB count squared)',title='2412 MHz: energy-selected windows, source not identified')
    axes[1].set(xlabel='CH2 phase command (deg)',ylabel='Capture blocks containing selected windows',title='Number of captures with activity (not packet count)')
    for ax in axes:ax.grid(alpha=.25);ax.legend()
    fig.savefig(a.output/'burst_comparison.png',dpi=150)
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')


if __name__=='__main__':main()
