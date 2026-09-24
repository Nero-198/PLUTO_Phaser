"""Summarize scans in measured relative RF phase, with block bootstrap comparisons."""
import argparse,json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def summarize(run):
    with np.load(run/'windows.npz') as data:
        power=data['power'];phase=data['phase'];rounds=data['round']
    meta=json.loads((run/'run.json').read_text())
    pairs={p['target_relative_deg']:p for p in meta['phase_plan']};rows=[]
    for ph in np.unique(phase):
        v=power[phase==ph];item={**pairs[float(ph)],'blocks':len(v),'all_mean_db':float(10*np.log10(v.mean()))}
        for threshold in [20,30,40]:
            mask=v>10**(threshold/10);active=v[mask]
            item[str(threshold)]={'mean_db':float(10*np.log10(active.mean())) if active.size else None,
                                 'active_blocks':int(np.any(mask,axis=1).sum()),'fraction':float(mask.mean())}
        split=(int(rounds.max())+1)//2
        for label,select in [('first',rounds<split),('second',rounds>=split)]:
            x=power[(phase==ph)&select];active=x[x>1000]
            item[label+'_db']=float(10*np.log10(active.mean())) if active.size else None
        rows.append(item)
    comparisons=[]
    if 0.0 in phase:
        rng=np.random.default_rng(771)
        # Resample entire acquisition blocks, not correlated short windows.
        for gate in [30,40]:
            threshold=10**(gate/10)
            for ph in np.unique(phase):
                if ph==0:continue
                a=power[phase==ph];b=power[phase==0]
                asum=np.where(a>threshold,a,0).sum(axis=1);acount=(a>threshold).sum(axis=1)
                bsum=np.where(b>threshold,b,0).sum(axis=1);bcount=(b>threshold).sum(axis=1)
                idx=rng.integers(0,len(a),size=(2000,len(a)))
                # Both targets have one block per randomized round, keeping round pairing.
                good=(acount[idx].sum(axis=1)>0)&(bcount[idx].sum(axis=1)>0)
                ai=asum[idx].sum(axis=1)[good]/acount[idx].sum(axis=1)[good]
                bi=bsum[idx].sum(axis=1)[good]/bcount[idx].sum(axis=1)[good]
                delta=10*np.log10(ai/bi)
                if len(delta):comparisons.append({'target_deg':float(ph),'gate_db':gate,'bootstrap_valid':len(delta),'conditional_delta_ci95_db':np.quantile(delta,[.025,.975]).tolist()})
    return {'run':str(run),'rows':rows,'comparisons_vs_zero':comparisons,'bootstrap_note':'Exploratory round-block bootstrap; stationarity/source identity not guaranteed; full-scan multiple selection not corrected'}


def main():
    p=argparse.ArgumentParser();p.add_argument('runs',nargs='+',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    fig,axes=plt.subplots(2,1,figsize=(10,8),layout='constrained');results=[]
    for i,run in enumerate(a.runs,1):
        result=summarize(run);results.append(result);rows=sorted(result['rows'],key=lambda r:r['actual_relative_deg']);x=[r['actual_relative_deg'] for r in rows]
        for gate,style in [('30','o-'),('40','s--')]:axes[0].plot(x,[r[gate]['mean_db'] for r in rows],style,label=f'Run {i}, gate >{gate} dB')
        axes[1].plot(x,[r['30']['active_blocks'] for r in rows],'o-',label=f'Run {i}')
        print('Run',run)
        for gate in ['30','40']:
            valid=[r for r in rows if r[gate]['mean_db'] is not None]
            if valid:
                best=max(valid,key=lambda r:r[gate]['mean_db']);worst=min(valid,key=lambda r:r[gate]['mean_db'])
                print(gate,'peak target',best['target_relative_deg'],'pair',best['ch1_command_deg'],best['ch2_command_deg'],'delta',best[gate]['mean_db']-worst[gate]['mean_db'])
    axes[0].set(xlabel='Table-predicted relative RF phase CH2 - CH1 (deg)',ylabel='Conditional power (dB count squared)',title='Measured-table receive scan: two antennas, spacing 0.50 m')
    axes[1].set(xlabel='Table-predicted relative RF phase CH2 - CH1 (deg)',ylabel='Captures containing selected windows',title='Activity counts (not packet counts)')
    for ax in axes:ax.grid(alpha=.25);ax.legend()
    fig.savefig(a.output/'calibrated_comparison.png',dpi=150)
    (a.output/'summary.json').write_text(json.dumps(results,indent=2),encoding='utf-8')


if __name__=='__main__':main()
