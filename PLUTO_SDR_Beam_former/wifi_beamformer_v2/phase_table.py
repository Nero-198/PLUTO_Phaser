"""Measured MAPS phase states, relative to each channel's command-zero state."""
import csv
import hashlib
from pathlib import Path
import numpy as np

DEFAULT_TABLE=Path(__file__).resolve().parents[1]/'reports/phase_frequency_sweep_20260727/phase_error_all_points.csv'


def wrap(angle):
    return (float(angle)+180)%360-180


def load_table(frequency_hz, path=DEFAULT_TABLE):
    path=Path(path)
    with path.open(encoding='utf-8-sig') as file:
        rows=list(csv.DictReader(file))
    f=float(frequency_hz)/1e9
    if not np.isfinite(f) or not 2.4<=f<=2.5:
        raise ValueError('This receiver calibration is limited to 2.4..2.5 GHz')
    states=[]
    # Interpolate unwrapped measured magnitudes, NOT wrapped phase angles.
    for ch in [1,2]:
        grid={}
        for freq in [2.4,2.5]:
            points=[r for r in rows if float(r['frequency_ghz'])==freq and int(r['channel'])==ch]
            values={float(r['commanded_phase_deg']):r for r in points}
            if len(points)!=16 or set(values)!=set(np.arange(16)*22.5):
                raise ValueError(f'Incomplete/duplicate phase table at {freq} GHz CH{ch}')
            grid[freq]=values
        for code in range(16):
            command=code*22.5
            mags=[float(grid[freq][command]['measured_phase_magnitude_deg'])-float(grid[freq][0.0]['measured_phase_magnitude_deg']) for freq in [2.4,2.5]]
            amp=[float(grid[freq][command]['amplitude_delta_db']) for freq in [2.4,2.5]]
            signed=-float(np.interp(f,[2.4,2.5],mags))
            states.append(dict(channel=ch,code=code,command_deg=command,rf_phase_deg=signed,
                               historical_amplitude_delta_db=float(np.interp(f,[2.4,2.5],amp))))
    return {'source':str(path.resolve()),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'frequency_hz':frequency_hz,'method':'2.4/2.5 GHz linear interpolation of unwrapped magnitudes; negative RF sign; each CH zero normalized',
            'calibration_conditions':'2026-07-27, external supply, ATT0, both LNA ON; current internal supply/ATT15 unverified transfer',
            'absolute_path_phase_calibrated':False,'states':states}


def select_pair(table,target_relative_deg,fixed_ch1=False):
    if not np.isfinite(target_relative_deg):raise ValueError('Target phase must be finite')
    candidates=[]
    for a in table['states'][:1] if fixed_ch1 else table['states'][:16]:
        for b in table['states'][16:]:
            actual=wrap(b['rf_phase_deg']-a['rf_phase_deg'])
            err=wrap(actual-target_relative_deg)
            candidates.append((abs(err),abs(a['historical_amplitude_delta_db'])+abs(b['historical_amplitude_delta_db']),a['code']+b['code'],a,b,actual,err))
    _,_,_,a,b,actual,err=min(candidates,key=lambda x:x[:3])
    return dict(target_relative_deg=wrap(target_relative_deg),ch1_command_deg=a['command_deg'],ch2_command_deg=b['command_deg'],
                actual_relative_deg=actual,error_deg=err,ch1_phase_deg=a['rf_phase_deg'],ch2_phase_deg=b['rf_phase_deg'],
                ch1_historical_amplitude_db=a['historical_amplitude_delta_db'],ch2_historical_amplitude_db=b['historical_amplitude_delta_db'])


def angle_to_pair(table,spacing_m,angle_deg,offset_deg=0,fixed_ch1=False):
    if not np.isfinite(spacing_m) or spacing_m<=0 or not np.isfinite(angle_deg) or abs(angle_deg)>90 or not np.isfinite(offset_deg):
        raise ValueError('Invalid geometry')
    phase=360*table['frequency_hz']*spacing_m/299792458*np.sin(np.deg2rad(angle_deg))
    return select_pair(table,-phase-offset_deg,fixed_ch1=fixed_ch1)


def equivalent_angles(frequency_hz, spacing_m, relative_deg, offset_deg=0):
    """All visible constructive array-factor directions, not measured DOAs."""
    k = 360*frequency_hz*spacing_m/299792458
    if not np.isfinite(k) or k <= 0 or not np.isfinite(relative_deg+offset_deg):
        raise ValueError('Invalid geometry or phase')
    delta = relative_deg+offset_deg
    lower = int(np.ceil((delta-k)/360-1e-12))
    upper = int(np.floor((delta+k)/360+1e-12))
    return [float(np.rad2deg(np.arcsin(np.clip((360*n-delta)/k,-1,1))))
            for n in range(lower,upper+1)]


def single_channel_states(table, spacing_m, offset_deg=0, state_count=16):
    if state_count not in (8,16):
        raise ValueError('Phase state count must be 8 or 16')
    states=[]
    for b in table['states'][16::(16//state_count)]:
        relative=wrap(b['rf_phase_deg']-table['states'][0]['rf_phase_deg'])
        aliases=equivalent_angles(table['frequency_hz'],spacing_m,relative,offset_deg)
        representative=min(aliases,key=lambda angle:(abs(angle),angle)) if aliases else None
        pair=select_pair(table,relative,fixed_ch1=True)
        states.append(dict(**pair,angle_deg=representative,equivalent_angles_deg=aliases))
    if not states: raise ValueError('No visible directions for these phase states')
    return sorted(states,key=lambda p:float('inf') if p['angle_deg'] is None else p['angle_deg'])


def combined_channel_states(table, spacing_m, offset_deg=0):
    """Every physical command pair, with all its predicted visible directions."""
    states=[]
    for a in table['states'][:16]:
        for b in table['states'][16:]:
            relative=wrap(b['rf_phase_deg']-a['rf_phase_deg'])
            aliases=equivalent_angles(table['frequency_hz'],spacing_m,relative,offset_deg)
            states.append(dict(ch1_command_deg=a['command_deg'],ch2_command_deg=b['command_deg'],
                               ch1_phase_deg=a['rf_phase_deg'],ch2_phase_deg=b['rf_phase_deg'],
                               actual_relative_deg=relative,target_relative_deg=relative,error_deg=0.0,
                               angle_deg=min(aliases,key=lambda angle:(abs(angle),angle)) if aliases else None,
                               equivalent_angles_deg=aliases))
    if not states: raise ValueError('No visible directions for these phase pairs')
    return sorted(states,key=lambda p:float('inf') if p['angle_deg'] is None else p['angle_deg'])


def endfire_states(states, frequency_hz, spacing_m, offset_deg=0):
    """Best boundary maxima of the two-element array factor, not exact phase roots.

    With no constructive root in the visible interval, cos(K*sin(theta)+delta)
    has its global maximum at one (or both) interval boundaries. Preserve the
    empty exact-root list; expose these constrained maxima separately.
    """
    k = 360*frequency_hz*spacing_m/299792458
    candidates = {-90.0: [], 90.0: []}
    for p in states:
        if p['equivalent_angles_deg']: continue
        errors = {angle: wrap(k*np.sin(np.deg2rad(angle))+p['actual_relative_deg']+offset_deg)
                  for angle in candidates}
        best = min(abs(v) for v in errors.values())
        peaks = [angle for angle,error in errors.items() if abs(abs(error)-best)<1e-9]
        for angle in peaks:
            candidates[angle].append((best,p,peaks,errors[angle]))
    selected = {}
    for angle, choices in candidates.items():
        if not choices: continue
        _,p,peaks,error = min(choices,key=lambda item:(item[0],item[1]['ch1_command_deg']+item[1]['ch2_command_deg'],item[1]['ch1_command_deg']))
        key = (p['ch1_command_deg'],p['ch2_command_deg'])
        selected[key] = dict(p, angle_deg=min(peaks), response_peak_angles_deg=peaks,
                             angle_kind='endfire_array_factor_maximum',
                             endfire_residual_deg=error,
                             ideal_coherent_loss_db=float(10*np.log10(max(1e-15,np.cos(np.deg2rad(error)/2)**2))))
    return list(selected.values())


def representative_states(states, width_deg=10, include_no_angle=True):
    """Select real pairs nearest fixed angular bin centers; never invent angles.

    A pair selected by multiple grating-lobe bins is captured only once.
    No-solution states cannot be grouped by angle and are retained separately.
    """
    if width_deg not in (0,3,5,10,15,20):
        raise ValueError('Representative width must be 0, 3, 5, 10, 15 or 20 degrees')
    no_angle = [p for p in states if not p['equivalent_angles_deg']]
    selected = {}
    bins = {}
    if width_deg:
        for p in states:
            for angle in p['equivalent_angles_deg']:
                index = int(np.floor(angle/width_deg+.5))
                bins.setdefault(index,[]).append((angle,p))
        for index, members in sorted(bins.items()):
            center = index*width_deg
            angle,p = min(members,key=lambda ap:(abs(ap[0]-center),
                         ap[1]['ch1_command_deg']+ap[1]['ch2_command_deg'],ap[1]['ch1_command_deg']))
            key = (p['ch1_command_deg'],p['ch2_command_deg'])
            if key not in selected:
                selected[key] = dict(p,angle_deg=angle,representative_bins=[])
            selected[key]['representative_bins'].append(dict(center_deg=center,angle_deg=angle,
                                                            candidate_count=len(members)))
        result = sorted(selected.values(),key=lambda p:p['angle_deg'])
    else:
        result = [dict(p) for p in states if p['equivalent_angles_deg']]
    if include_no_angle: result.extend(dict(p) for p in no_angle)
    if not result: raise ValueError('No settings remain; include states without an angular solution')
    return result, dict(width_deg=width_deg,original_settings=len(states),selected_settings=len(result),
                        angle_settings=len(result)-(len(no_angle) if include_no_angle else 0),
                        angle_bins=len(bins) if width_deg else None,
                        no_angle_available=len(no_angle),no_angle_selected=len(no_angle) if include_no_angle else 0)
