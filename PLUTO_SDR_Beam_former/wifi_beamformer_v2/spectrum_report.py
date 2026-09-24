"""Rebuild a standalone interactive HTML / PNG / CSV from a completed or partial sweep."""
import argparse
import csv
import html
import json
import hashlib
import re
from pathlib import Path
import numpy as np
from spectrum_math import db10


def markdown_fragment(text):
    """Render the small, trusted Markdown subset produced by this application."""
    def inline(s):
        s = html.escape(s)
        s = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', s)
        s = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', s)
        return re.sub(r'`([^`]+)`', r'<code>\1</code>', s)
    blocks, items, code = [], [], None
    for line in text.splitlines()+['']:
        if line.startswith('```'):
            if code is None:
                code = []
            else:
                blocks.append('<pre>'+html.escape('\n'.join(code))+'</pre>')
                code = None
            continue
        if code is not None:
            code.append(line)
            continue
        if line.startswith('- '):
            items.append('<li>'+inline(line[2:])+'</li>')
            continue
        if items:
            blocks.append('<ul>'+''.join(items)+'</ul>')
            items = []
        if line.startswith('## '):
            blocks.append('<h2>'+inline(line[3:])+'</h2>')
        elif line.startswith('# '):
            blocks.append('<h2>'+inline(line[2:])+'</h2>')
        elif line.strip():
            blocks.append('<p>'+inline(line)+'</p>')
    return ''.join(blocks)


def build_report(directory):
    out = Path(directory)
    meta = json.loads((out/'run.json').read_text(encoding='utf-8'))
    axes = np.load(out/'axes.npz')
    angles, frequency, edges = (axes[k] for k in ['angle_deg', 'frequency_hz', 'frequency_edges_hz'])
    phase_residual = axes['predicted_phase_residual_deg']
    rounds = np.load(out/'round_mean_psd.npy', mmap_mode='r')
    peak_rounds = np.load(out/'round_peak_psd.npy', mmap_mode='r')
    count = np.isfinite(rounds).sum(axis=0)
    mean = np.divide(np.nansum(rounds, axis=0), count, out=np.full(count.shape, np.nan), where=count > 0)
    peak = np.max(np.where(np.isfinite(peak_rounds), peak_rounds, -np.inf), axis=0)
    peak[count == 0] = np.nan
    db_mean, db_peak = db10(mean), db10(peak)
    widths = np.diff(edges)
    np.savez_compressed(out/'map.npz', angle_deg=angles, frequency_hz=frequency,
                        frequency_edges_hz=edges, omega_rad_s=2*np.pi*frequency,
                        mean_psd_counts2_hz=mean, peak_frame_psd_counts2_hz=peak,
                        mean_power_per_bin_counts2=mean*widths, valid_rounds=count,
                        predicted_phase_residual_deg=phase_residual)
    with (out/'map.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['angle_deg','frequency_hz','omega_rad_s','mean_psd_counts2_hz',
                         'mean_psd_db_counts2_hz','mean_power_per_bin_counts2',
                         'peak_frame_psd_counts2_hz','valid_rounds','predicted_phase_residual_deg'])
        for ai, angle in enumerate(angles):
            for fi, f in enumerate(frequency):
                writer.writerow([angle, f, 2*np.pi*f, mean[ai, fi], db_mean[ai, fi],
                                 mean[ai, fi]*widths[fi], peak[ai, fi], count[ai, fi],
                                 phase_residual[ai, fi]])
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axs = plt.subplots(1, 2, figsize=(14, 7), constrained_layout=True, sharey=True)
    for ax, data, title in zip(axs, [db_mean, db_peak], ['Mean PSD (includes silent intervals)', 'Max short-frame PSD (not mean power)']):
        image = ax.imshow(data, origin='lower', aspect='auto',
                          extent=[edges[0]/1e6, edges[-1]/1e6, angles[0]-.5, angles[-1]+.5], cmap='viridis')
        ax.set(xlabel='RF frequency (MHz)', title=title)
        fig.colorbar(image, ax=ax, label='dB(ADC count^2/Hz)')
    axs[0].set_ylabel('Commanded steering angle (deg), not unique DOA')
    fig.suptitle(('SIMULATION | ' if meta['simulation'] else 'RX0 measurement | ')+meta['status'])
    fig.savefig(out/'map.png', dpi=150)
    plt.close(fig)
    def clean(data):
        return [[round(float(x), 3) if np.isfinite(x) else None for x in row] for row in data]
    payload = dict(angles=angles.tolist(), mhz=(frequency/1e6).tolist(),
                   mean=clean(db_mean), peak=clean(db_peak), phase=clean(phase_residual))
    title = '方位 × 周波数 受信スペクトル' + ('【シミュレーション】' if meta['simulation'] else '【実測】')
    text = f'''# {title}

状態: **{meta['status']}**。{len(angles)}方位、{len(frequency)}周波数ビン。
有効な取得条件: {meta['completed_shots']} / {meta['planned_shots']}。
開始UTC: {meta['started_utc']}。終了UTC: {meta.get('finished_utc', '未終了')}。

## 測定の定義

- RF範囲: {edges[0]/1e6:g}〜{edges[-1]/1e6:g} MHz（端はビン境界）。保存ビン幅: {widths[0]/1e3:g} kHz。
- FFT: {meta['arguments']['nfft']}点、標本化 {meta['arguments']['sample_rate']/1e6:g} MSPS。FFT間隔 {meta['fft_bin_spacing_hz']:.4f} Hz、Hann等価雑音帯域 {meta['hann_enbw_hz']:.4f} Hz。
- 各取得は {meta['capture_duration_s']*1e3:.3f} ms。周期的Hann窓・50%重複・複素両側PSD。電力を線形値で平均してからdBに変換。
- 位相表は2026-07-27のCH1/CH2測定から2.4/2.5 GHz間を補間。区間のRF中心で位相設定を選択。各ビンの予測位相残差も保存。
- 表に基づく最大予測残差: {meta['max_predicted_phase_residual_deg']:.3f}°。これは再測定した精度や絶対角度誤差ではない。
- LOから+1〜+9 MHzの内側を主に使用（末尾の短区間は+3〜+7 MHz）。DC付近を避け、実際のLO読戻しでRF軸を計算。
- 線形PSDをビン重なり幅で積分して結合。未取得はNaN。再チューニング区間は同時観測ではなく、区間境界の受信機応答差は未校正。

## 読み方と限界

- 平均PSDは無送信時間も含む。最大表示は、各元FFTビンの短時間最大値を集約した包絡である。同じ50 kHzビン内でも最大になった時刻が異なり得るため、50 kHz帯域の同時最大電力・平均電力・ビーム利得の代用ではない。
- 単位はdB(ADC count²/Hz)。各ビンの電力はPSD×ビン幅。アンテナ入力dBmへの換算校正はしていない。
- RF周波数f[Hz]と角周波数ω=2πf[rad/s]を保存。「角周波数」は方位角とは別の量。
- 方位0°はアンテナを結ぶ線に垂直な方向というモデル上の定義。正方向の物理的対応・ケーブル固定位相・現在の経路の振幅は未校正。
- 間隔{meta['arguments']['spacing_m']:g} mでは複数の方向にローブが出る。1°刻みは角度分解能1°を保証せず、最大値から一意の到来方向を断定できない。
- Wilkinsonで合成した後の1本のIQをFFTする。合成前に打ち消された成分を後処理で復元したり、各FFTビンへ別の素子重みを掛け直したりはできない。
- Wi-Fiパケット/AP識別は行わない。各方位・周波数・周回は異なる時刻で、送信量や環境変動の影響を含む。
- 元表は外部電源・ATT0での相対位相測定。現状の内部電源・ATT{meta['arguments']['attenuation_db']:g}への移植誤差は未検証。

## 出力

- [インタラクティブHTML](report.html) / [静的ヒートマップ](map.png)
- [全マップCSV](map.csv) / [NumPyマップ](map.npz) / [測定条件](run.json) / [取得ログ](captures.csv)
- round_mean_psd.npy / round_peak_psd.npy: 周回×方位×RFビン。欠測はNaN。
- spectra/shot_*.npz: 取得ごとの元FFT格子の平均PSD・短時間最大PSD・RF周波数・ω。生IQは --save-iq 指定時だけ保存。
- [位相指令表](phase_plan.json): 方位、区間、CH1/CH2指令値、目標相対位相、表で予測する相対位相。

終了時のフロントエンド状態: `{meta.get('frontend_final', 'シミュレーション、またはSTATUS未取得')}`

理論参照: [NumPy FFT](https://numpy.org/doc/2.2/reference/routines.fft.html)、[Analog Devices: grating lobes / beam squint](https://www.analog.com/en/resources/analog-dialogue/articles/phased-array-antenna-patterns-part2.html)。
'''
    (out/'report.md').write_text(text, encoding='utf-8')
    # Keep HTML self-contained: no CDN, server or Internet needed for inspection.
    page = HTML.replace('__TITLE__', html.escape(title)).replace('__STATUS__', html.escape(meta['status']))
    page = page.replace('__DETAILS__', markdown_fragment(text)).replace('__DATA__', json.dumps(payload, separators=(',', ':')))
    (out/'report.html').write_text(page, encoding='utf-8')
    (out/'report_build.json').write_text(json.dumps(dict(renderer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()), indent=2), encoding='utf-8')


HTML = '''<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>
body{font:16px/1.7 system-ui,sans-serif;background:#f1f5f9;color:#172033;margin:0}main{max-width:1250px;margin:auto;padding:28px}h1{font-size:27px;margin-bottom:4px}.card{background:white;border:1px solid #dbe3ed;border-radius:12px;padding:20px;margin:20px 0}canvas{display:block;width:100%;height:450px}#trace{height:260px}.controls{display:flex;flex-wrap:wrap;gap:18px;align-items:center}select,input,button{font:inherit}input[type=range]{width:230px}#readout{font-variant-numeric:tabular-nums}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.8 system-ui}a{color:#1d4ed8}.note{color:#475569}.badge{background:#dbeafe;padding:3px 10px;border-radius:5px}#legend{font-size:14px}
</style><main><h1>__TITLE__</h1><span class="badge">__STATUS__</span>
<p>縦軸＝設定方位、横軸＝RF周波数。ヒートマップをクリックすると、その方位のスペクトルと、その周波数の方位応答を表示します。</p>
<p class="note">順次取得した測定です。50 cm間隔・2素子のため、最大値は一意の到来方位を表しません。1°刻みは1°分解能を保証しません。</p>
<section class="card"><div class="controls"><label>表示 <select id="mode"><option value="mean">平均PSD</option><option value="peak">短時間FFTの最大PSD</option><option value="relative">周波数ごとの最大値を0 dBにする</option><option value="phase">表から予測した位相残差</option></select></label><label>方位 <input id="angle" type="range" min="0" value="0"><span id="angleText"></span></label><label>周波数 <input id="freq" type="range" min="0" value="0"><span id="freqText"></span></label></div>
<canvas id="heat" width="1180" height="450"></canvas><div id="legend"></div><div id="readout"></div></section>
<section class="card"><canvas id="trace" width="1180" height="260"></canvas><p class="note">青＝選択方位の周波数スペクトル、橙＝選択周波数の方位応答。灰色は欠測です。</p></section>
<p><a href="map.csv">CSV</a> · <a href="map.npz">NumPy配列</a> · <a href="map.png">PNG</a> · <a href="report.md">Markdown</a> · <a href="run.json">条件JSON</a> · <a href="captures.csv">取得時刻・位相指令ログ</a></p>
<details class="card" open><summary>取得方式・保存形式・解釈</summary>__DETAILS__</details></main>
<script>const D=__DATA__;const $=s=>document.getElementById(s), A=D.angles.length,F=D.mhz.length;let data,lo,hi;
$('angle').max=A-1;$('angle').value=Math.floor(A/2);$('freq').max=F-1;$('freq').value=Math.floor(F*.12);
function color(t){t=Math.max(0,Math.min(1,t));return `rgb(${Math.round(35+210*t)},${Math.round(30+200*t)},${Math.round(130-85*t)})`}
function matrix(){const mode=$('mode').value;data=mode==='phase'?D.phase:mode==='peak'?D.peak:D.mean;
if(mode==='relative'){let mx=Array.from({length:F},(_,f)=>Math.max(...D.mean.map(r=>r[f]===null?-Infinity:r[f])));data=D.mean.map(r=>r.map((v,f)=>v===null?null:v-mx[f]));}
let valid=data.flat().filter(v=>v!==null);lo=valid.length?Math.min(...valid.slice(0,1)):0;hi=lo;for(const v of valid){lo=Math.min(lo,v);hi=Math.max(hi,v)}if(hi===lo)hi=lo+1;}
function draw(){matrix();const c=$('heat'),ctx=c.getContext('2d'),x0=70,y0=20,w=1060,h=360;ctx.clearRect(0,0,c.width,c.height);ctx.fillStyle='#172033';ctx.font='15px sans-serif';
const off=document.createElement('canvas');off.width=F;off.height=A;const o=off.getContext('2d');for(let a=0;a<A;a++)for(let f=0;f<F;f++){const v=data[a][f];o.fillStyle=v===null?'#b7bec8':color((v-lo)/(hi-lo));o.fillRect(f,A-1-a,1,1)}ctx.imageSmoothingEnabled=false;ctx.drawImage(off,x0,y0,w,h);
ctx.fillStyle='#172033';for(let k=0;k<=5;k++){let f=Math.round((F-1)*k/5);ctx.fillText(D.mhz[f].toFixed(2),x0+w*k/5-25,y0+h+25)}for(let k=0;k<=4;k++){let a=Math.round((A-1)*k/4);ctx.fillText(D.angles[a]+'°',15,y0+h-h*k/4+5)}ctx.fillText('RF frequency [MHz]',x0+w/2-50,435);
let ai=+$('angle').value,fi=+$('freq').value;ctx.strokeStyle='white';ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(x0,y0+h*(1-(ai+.5)/A));ctx.lineTo(x0+w,y0+h*(1-(ai+.5)/A));ctx.moveTo(x0+w*(fi+.5)/F,y0);ctx.lineTo(x0+w*(fi+.5)/F,y0+h);ctx.stroke();
$('angleText').textContent=D.angles[ai]+'°';$('freqText').textContent=D.mhz[fi].toFixed(3)+' MHz';let unit=$('mode').value==='phase'?'deg':$('mode').value==='relative'?'dB relative':'dB(ADC count²/Hz)';$('legend').textContent=`暗紫 ${lo.toFixed(2)} → 黄 ${hi.toFixed(2)} ${unit} ／ 灰＝欠測`;
let v=data[ai][fi];$('readout').textContent=`選択: ${D.angles[ai]}° / ${D.mhz[fi].toFixed(3)} MHz / ${v===null?'欠測':v.toFixed(3)+' '+unit} / ω = ${(2*Math.PI*D.mhz[fi]*1e6).toExponential(7)} rad/s`;
const t=$('trace'),q=t.getContext('2d');q.clearRect(0,0,t.width,t.height);function line(values,start,width,label,col,first,last){q.fillStyle='#172033';q.font='14px sans-serif';q.fillText(label,start,20);q.strokeStyle='#cbd5e1';q.strokeRect(start,35,width,180);q.fillText(hi.toFixed(1),start,32);q.fillText(lo.toFixed(1),start,232);q.fillText(first,start,253);q.fillText(last,start+width-70,253);q.strokeStyle=col;q.beginPath();let open=false;values.forEach((v,i)=>{if(v===null){open=false;return}let x=start+width*i/Math.max(1,values.length-1),y=215-180*(v-lo)/(hi-lo);if(open)q.lineTo(x,y);else q.moveTo(x,y);open=true});q.stroke()}
line(data[ai],50,510,`方位 ${D.angles[ai]}° のスペクトル`,'#2563eb',D.mhz[0].toFixed(2)+' MHz',D.mhz[F-1].toFixed(2));line(data.map(r=>r[fi]),650,480,`${D.mhz[fi].toFixed(3)} MHz の方位応答`,'#ea580c',D.angles[0]+'°',D.angles[A-1]+'°');}
$('heat').onclick=e=>{let b=e.target.getBoundingClientRect(),x=(e.clientX-b.left)*1180/b.width,y=(e.clientY-b.top)*450/b.height;$('freq').value=Math.max(0,Math.min(F-1,Math.floor((x-70)/1060*F)));$('angle').value=Math.max(0,Math.min(A-1,A-1-Math.floor((y-20)/360*A)));draw()};for(const id of ['mode','angle','freq'])$(id).oninput=draw;draw();</script></html>'''


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory', type=Path)
    build_report(p.parse_args().directory)
