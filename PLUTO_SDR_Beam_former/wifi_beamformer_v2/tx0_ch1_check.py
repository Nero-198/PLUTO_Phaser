"""Low-level conducted TX0 -> selected Phaser input -> Wilkinson -> RX0 check."""
import csv,json,sys,time
from datetime import datetime,timezone
from pathlib import Path
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from measure_wilkinson_phase_tinysa import MeasurementConfig,PlutoTransmitter
from rx1_delay_sum import ExperimentConfig,RfFrontendSession


def tone_metrics(iq,fs=8_000_000,tone=1_000_000):
    x=np.asarray(iq);n=len(x);window=np.hanning(n)
    power=abs(np.fft.fft((x-x.mean())*window))**2/(n*np.sum(window**2))
    freq=np.fft.fftfreq(n,1/fs)
    candidates=np.where(abs(freq-tone)<10_000)[0]
    peak=int(candidates[np.argmax(power[candidates])]);bins=np.arange(peak-2,peak+3)
    noise=float(np.median(power[(abs(freq-tone)>20_000)&(abs(freq-tone)<100_000)]))
    wide=np.where((abs(freq)>100_000)&(abs(freq)<2_000_000))[0]
    wide_peak=int(wide[np.argmax(power[wide])])
    measured=float(power[bins].sum());floor=max(noise*5,1e-30)
    return dict(tone_counts2=measured,tone_db=10*np.log10(max(measured,1e-30)),
                snr_db=10*np.log10(max(measured,1e-30)/floor),peak_hz=float(freq[peak]),
                adc_peak=float(max(abs(x.real).max(),abs(x.imag).max())))


def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--uri',required=True);p.add_argument('--port',required=True)
    p.add_argument('--input-channel',type=int,choices=[1,2],default=1,help='Physical Phaser input connected to TX0; records wiring only')
    p.add_argument('--cable-label',default=None,help='User label for the TX0-to-Phaser input cable; metadata only')
    a=p.parse_args()
    out=Path(__file__).parent/'results'/(f'tx0_ch{a.input_channel}_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
    out.mkdir(parents=True)
    config=MeasurementConfig(pluto_uri=a.uri,sample_rate_hz=8_000_000,tx_lo_hz=2_411_000_000,
                             tone_hz=1_000_000,sample_count=65536,iq_amplitude=.05*2**14,
                             tx0_gain_db=-80,tx1_gain_db=-89.75,external_attenuation_db=0)
    front=RfFrontendSession(ExperimentConfig(serial_port=a.port))
    meta={'status':'started','path_user_report':f'TX0 -> Phaser CH{a.input_channel} -> Wilkinson -> RX0; both Phaser outputs connected',
          'input_cable_label':a.cable_label,
          'fixed_attenuation_assumed_db':0,'dds_scale':.05,'rf_tone_hz':2_412_000_000,'rx_gain_db':40,
          'tx0_gain_cap_db':-60,'tx1_signal':False,'sample_rate_hz':8_000_000,'samples':65536}
    try:
        with PlutoTransmitter(config) as tx, (out/'measurements.csv').open('w',newline='',encoding='utf-8') as file:
            s=tx.sdr;s.rx_enabled_channels=[0];s.rx_lo=2_411_000_000;s.rx_rf_bandwidth=4_000_000
            s.gain_control_mode_chan0='manual';s.rx_hardwaregain_chan0=40;s.rx_buffer_size=65536
            s._rxadc.set_kernel_buffers_count(1)
            meta['readback']={k:getattr(s,k) for k in ['sample_rate','rx_lo','tx_lo','rx_hardwaregain_chan0','tx_hardwaregain_chan0','tx_hardwaregain_chan1']}
            writer=csv.DictWriter(file,fieldnames=['stage','repeat','tx_gain_db','att1','att2','tone_counts2','tone_db','snr_db','peak_hz','adc_peak'])
            writer.writeheader()
            front.open();front.power_on_internal();front.set_lna('ALL',True)
            def capture(stage,gain,att1,att2,count=4):
                front.set_attenuation(1,att1);front.set_attenuation(2,att2);time.sleep(.05)
                values=[]
                for repeat in range(count):
                    front.command('KEEPALIVE');s.rx_destroy_buffer();iq=s.rx();m=tone_metrics(iq)
                    writer.writerow(dict(stage=stage,repeat=repeat,tx_gain_db=gain,att1=att1,att2=att2,**m));file.flush()
                    if m['adc_peak']>=512:raise RuntimeError('Conservative ADC headroom limit reached')
                    values.append(m['tone_db'])
                print(stage,'mean tone dB(count^2)',round(float(np.mean(values)),2),flush=True)
            capture('TX_off_before',-89.75,31.5,31.5)
            tx.start(0,active_tx0=True,active_tx1=False)
            meta['dds_active_readback']={k:getattr(s,k) for k in ['dds_scales','dds_enabled','dds_frequencies','tx_hardwaregain_chan0','tx_hardwaregain_chan1']}
            for gain in [-80,-70,-60]:
                s.tx_hardwaregain_chan0=gain
                capture('ramp',gain,31.5,31.5)
            meta['tx_gain_at_comparison_db']=s.tx_hardwaregain_chan0
            # Randomized attenuation changes; TX remains at the verified low cap.
            rng=np.random.default_rng(11)
            conditions=[('both15',15,15),('ch1max',31.5,15),('ch2max',15,31.5),('bothmax',31.5,31.5)]
            for cycle in range(3):
                for index in rng.permutation(4):
                    name,att1,att2=conditions[index];capture(f'{name}_{cycle}',-60,att1,att2)
            tx.safe();capture('TX_off_after',-89.75,15,15)
            meta['tx_final']={'gains':[s.tx_hardwaregain_chan0,s.tx_hardwaregain_chan1],'dds_scales':s.dds_scales}
            s.rx_destroy_buffer();meta['status']='complete'
    except BaseException as e:
        meta.update(status='failed',error=str(e));raise
    finally:
        try:
            front.safe()
            if front._serial is not None:meta['frontend_final']=front.command('STATUS')
        finally:
            front.close();(out/'run.json').write_text(json.dumps(meta,indent=2),encoding='utf-8');print(out,flush=True)


if __name__=='__main__':main()
