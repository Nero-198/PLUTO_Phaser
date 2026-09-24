"""Receive-only scan using historical measured CH1/CH2 phase tables."""
import csv,json,time,hashlib
from datetime import datetime,timezone
from pathlib import Path
import numpy as np
from beamformer import Hardware,parser
from burst_scan import window_powers
from core import power_metrics
from phase_table import load_table,select_pair,DEFAULT_TABLE


def main():
    p=parser();p.set_defaults(spacing_m=.5,samples=262144,repeats=30,lna='on')
    p.add_argument('--phase-table',type=Path,default=DEFAULT_TABLE)
    p.add_argument('--targets',nargs='+',type=float,default=list(np.arange(16)*22.5))
    p.add_argument('--seed',type=int,default=223)
    a=p.parse_args()
    a.receive_only_mute_tx=True
    if a.simulate or a.mode!='scan' or not a.port:p.error('Use hardware scan mode with explicit --port')
    if a.repeats<1 or a.samples<4096 or not 0<a.bandwidth<=min(20_000_000,a.sample_rate) or a.sample_rate>30_720_000:p.error('Invalid acquisition parameters')
    if not 0<a.spacing_m or not -3<=a.rx_gain<=71 or not 0<=a.attenuation_db<=31.5 or not 0<=a.settle_ms<=5000:p.error('Invalid frontend parameters')
    table=load_table(a.frequency_mhz*1e6,a.phase_table)
    plan=[select_pair(table,target) for target in a.targets]
    out=a.output/('calibrated_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'));out.mkdir(parents=True,exist_ok=False)
    meta={'status':'started','arguments':{k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()},
          'table':table,'phase_plan':plan,'amplitude_compensation':False,'window_samples':512,
          'geometry':'Two Wi-Fi bar antennas, reported 0.50 m spacing; no absolute cable phase calibration; multiple angular aliases',
          'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    (out/'phase_plan.json').write_text(json.dumps(plan,indent=2),encoding='utf-8')
    values=[];targets=[];rounds=[];rng=np.random.default_rng(a.seed)
    try:
        with Hardware(a) as h, (out/'blocks.csv').open('w',newline='',encoding='utf-8') as f:
            h.sdr.tx_hardwaregain_chan0=-89.75;h.sdr.tx_hardwaregain_chan1=-89.75
            h.sdr.dds_scales=[0.0]*8;h.sdr.disable_dds();h.sdr.tx_destroy_buffer()
            meta['tx_muted']={'gains':[h.sdr.tx_hardwaregain_chan0,h.sdr.tx_hardwaregain_chan1],'dds_scales':h.sdr.dds_scales}
            meta['actual_device_settings']=h.actual
            h.sdr._rxadc.set_kernel_buffers_count(1)
            w=csv.DictWriter(f,fieldnames=['round','target_relative_deg','actual_relative_deg','ch1_command_deg','ch2_command_deg','power_counts2','clip_fraction','active_fraction','active_mean_counts2'])
            w.writeheader()
            for repeat in range(a.repeats):
                for idx in rng.permutation(len(plan)):
                    pair=plan[idx]
                    h.front.set_phase(1,pair['ch1_command_deg']);h.front.set_phase(2,pair['ch2_command_deg'])
                    time.sleep(a.settle_ms/1000);h.sdr.rx_destroy_buffer();h.capture()
                    iq=h.capture();power,clip=power_metrics(iq,a.sample_rate,a.bandwidth)
                    v=window_powers(iq,a.sample_rate,a.bandwidth);active=v[v>1000]
                    w.writerow({**{k:pair[k] for k in ['target_relative_deg','actual_relative_deg','ch1_command_deg','ch2_command_deg']},'round':repeat,'power_counts2':power,'clip_fraction':clip,'active_fraction':len(active)/len(v),'active_mean_counts2':float(active.mean()) if len(active) else ''});f.flush()
                    values.append(v);targets.append(pair['target_relative_deg']);rounds.append(repeat)
                    if clip:raise RuntimeError('ADC clipping detected; reduce receiver gain before a new run')
                if len(plan)>4 or (repeat+1)%10==0:print(f'Calibrated round {repeat+1}/{a.repeats}',flush=True)
            meta['status']='complete'
            h.front.safe();meta['frontend_final']=h.front.command('STATUS')
    except BaseException as e:
        meta.update(status='failed',error=str(e));raise
    finally:
        np.savez_compressed(out/'windows.npz',power=np.array(values),phase=np.array(targets),round=np.array(rounds))
        (out/'run.json').write_text(json.dumps(meta,indent=2),encoding='utf-8');print(out,flush=True)


if __name__=='__main__':main()
