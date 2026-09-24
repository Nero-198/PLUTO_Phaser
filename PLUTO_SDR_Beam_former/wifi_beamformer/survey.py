"""Finite receive-only band survey using the beamformer hardware session."""
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from beamformer import Hardware, parser
from core import power_metrics, db


def main():
    a = parser().parse_args()
    if a.simulate:
        raise ValueError('Survey requires hardware')
    out = a.output / ('survey_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
    out.mkdir(parents=True)
    rows = []
    metadata = {'settings': {k: str(v) if isinstance(v, Path) else v for k,v in vars(a).items()}, 'status': 'started'}
    try:
        with Hardware(a) as h, (out/'survey.csv').open('w',newline='',encoding='utf-8') as f:
            writer = csv.DictWriter(f,fieldnames=['frequency_mhz','block','power_counts2','db_counts2','clip_fraction'])
            writer.writeheader()
            metadata['actual_device_settings'] = h.actual
            for frequency in [2412,2422,2432,2442,2452,2462,2472,2484,2490]:
                h.sdr.rx_lo = int(frequency*1e6)
                h.phase(0)
                powers = []
                spectra = []
                for block in range(a.repeats):
                    iq = np.asarray(h.capture())
                    power, clip = power_metrics(iq,a.sample_rate,a.bandwidth)
                    row = dict(frequency_mhz=frequency,block=block,power_counts2=power,db_counts2=db(power),clip_fraction=clip)
                    writer.writerow(row); f.flush(); rows.append(row)
                    if clip:
                        raise RuntimeError('ADC clipping; lower gain before continuing')
                    powers.append(power)
                    chunks=iq[:len(iq)//1024*1024].reshape(-1,1024)
                    chunks=chunks-chunks.mean(axis=1,keepdims=True)
                    spectra.append(np.mean(np.abs(np.fft.fftshift(np.fft.fft(chunks,axis=1),axes=1))**2,axis=0)/1024**2)
                np.savez_compressed(out/f'spectrum_{frequency}.npz',frequency_hz=frequency*1e6+np.fft.fftshift(np.fft.fftfreq(1024,1/a.sample_rate)),mean_power=np.mean(spectra,axis=0))
                print(f'{frequency} MHz: mean={db(np.mean(powers)):.2f}, max={db(max(powers)):.2f} dB(count^2)',flush=True)
        metadata['status']='complete'
    except BaseException as e:
        metadata.update(status='failed',error=str(e))
        raise
    finally:
        (out/'run.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8')
        print(out,flush=True)


if __name__=='__main__':
    main()
