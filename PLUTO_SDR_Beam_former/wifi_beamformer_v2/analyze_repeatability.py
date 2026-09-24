"""Read-only, per-setting repeatability audit of completed live receive sweeps.

This does not estimate or apply a direction/phase calibration. Band powers come
from frames.csv and are integrated over each observed tile, not Wi-Fi packets.
"""
import argparse
import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path

import numpy as np

from spectrum_report import markdown_fragment


def completed_cycles(rows, tiles, position):
    expected = {(ti, ai) for ti, t in enumerate(tiles) for ai in range(len(t['phases']))}
    groups = {}
    for row in rows:
        if int(row['position_id']) != position:
            continue
        groups.setdefault(int(row['cycle']), []).append(row)
    result = {}
    for cycle, group in groups.items():
        keys = [(int(r['tile_index']), int(r['angle_index'])) for r in group]
        valid = all(int(r['valid']) == 1 and int(r['included_in_average']) == 1
                    and float(r['clip_fraction']) == 0 and np.isfinite(float(r['power_counts2']))
                    and float(r['power_counts2']) > 0 for r in group)
        for r, key in zip(group, keys):
            if key not in expected:
                valid = False
                continue
            ti, ai = key
            pair = tiles[ti]['phases'][ai]
            valid &= all(abs(float(r[f'ch{ch}_command_deg'])-pair[f'ch{ch}_command_deg']) < 1e-6
                         for ch in (1, 2))
        if valid and len(keys) == len(expected) and set(keys) == expected:
            result[cycle] = {(int(r['tile_index']), int(r['angle_index'])): r for r in group}
    return result


def analyze(rows, plan, position, last_cycles=3):
    if last_cycles < 2:
        raise ValueError('last-cycles must be at least 2')
    tiles = plan['tiles']
    all_cycles = completed_cycles(rows, tiles, position)
    chosen = sorted(all_cycles)[-last_cycles:]
    if len(chosen) < 2:
        raise ValueError('同じ位置で欠測・移動中取得のない完全な周回が2周以上必要です')
    bands = []
    for ti, tile in enumerate(tiles):
        values = np.array([[float(all_cycles[c][ti, ai]['power_counts2'])
                            for ai in range(len(tile['phases']))] for c in chosen])
        db = 10*np.log10(values)
        spread = np.ptp(db, axis=0)
        mean_db = 10*np.log10(values.mean(axis=0))
        best = db.argmax(axis=1).tolist()
        bands.append(dict(tile_index=ti, low_mhz=tile['low_hz']/1e6, high_mhz=tile['high_hz']/1e6,
                          setting_count=values.shape[1], cycle_power_db=db.tolist(),
                          mean_power_db=mean_db.tolist(), same_setting_range_db=spread.tolist(),
                          median_repeat_range_db=float(np.median(spread)),
                          p90_repeat_range_db=float(np.quantile(spread, .9)),
                          between_setting_range_db=float(np.ptp(mean_db)),
                          best_setting_by_cycle=best,
                          best_table_angle_by_cycle=[tile['phases'][ai]['angle_deg'] for ai in best],
                          mean_band_density_db=float(10*np.log10(values.mean()/(tile['high_hz']-tile['low_hz'])))))
    capture_rows = [r for c in chosen for r in all_cycles[c].values()]
    times = lambda key: [datetime.fromisoformat(r[key]) for r in capture_rows]
    return dict(position_id=position, cycles=chosen, available_complete_cycles=sorted(all_cycles),
                frames=len(capture_rows), start_utc=min(times('start_utc')).isoformat(),
                end_utc=max(times('end_utc')).isoformat(),
                time_span_s=(max(times('end_utc'))-min(times('start_utc'))).total_seconds(), bands=bands,
                calibration_applied=False)


def report(source, output, last_cycles=3, context=None):
    if last_cycles < 2:
        raise ValueError('last-cycles must be at least 2')
    plan_bytes = (source/'plan.json').read_bytes()
    plan = json.loads(plan_bytes)
    # The active logger flushes each newline. Drop only an unfinished trailing row.
    raw = (source/'frames.csv').read_bytes()
    raw = raw[:raw.rfind(b'\n')+1]
    rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    if not rows:
        raise ValueError('No completed frame rows')
    position = max(int(r['position_id']) for r in rows)
    result = analyze(rows, plan, position, last_cycles)
    output.mkdir(parents=True, exist_ok=False)
    (output/'frames_snapshot.csv').write_bytes(raw)
    (output/'plan_snapshot.json').write_bytes(plan_bytes)
    result.update(source=str(source.resolve()),
                  plan_sha256=hashlib.sha256(plan_bytes).hexdigest(),
                  frames_snapshot_sha256=hashlib.sha256(raw).hexdigest(),
                  settings=plan['arguments'], user_context=context or {})
    (output/'analysis.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    fields = ['tile_index', 'low_mhz', 'high_mhz', 'setting_count', 'median_repeat_range_db',
              'p90_repeat_range_db', 'between_setting_range_db', 'mean_band_density_db']
    with (output/'bands.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
        writer.writeheader(); writer.writerows(result['bands'])
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(2, 1, figsize=(11, 8), layout='constrained')
    x = [(b['low_mhz']+b['high_mhz'])/2 for b in result['bands']]
    metrics = [('median_repeat_range_db','Median across settings','o-'),
                               ('p90_repeat_range_db','90th percentile across settings','s-'),
                               ('between_setting_range_db','Range across settings (linear-power mean)','.--')]
    if len(x)==1:
        heights=[result['bands'][0][name] for name,_,_ in metrics]
        bars=axes[0].bar(range(3), heights, color=['#1675b8','#e48224','#249747'],width=.55)
        axes[0].bar_label(bars,fmt='%.2f dB',padding=4)
        axes[0].set_xticks(range(3),['Same-setting range\nmedian','Same-setting range\n90th percentile','Between-setting range\nafter linear-power mean'])
        axes[0].set_ylim(0,max(heights)*1.2)
    else:
        for name,label,style in metrics:
            axes[0].plot(x, [b[name] for b in result['bands']], style, label=label)
        axes[0].legend();axes[0].set_xlabel('Observed tile center (MHz)')
    axes[0].set(ylabel='Power range (dB)', title=f"Same-setting variation over {len(result['cycles'])} completed sweeps")
    axes[0].grid(axis='y',alpha=.3);axes[0].set_axisbelow(True)
    strongest = max(result['bands'], key=lambda b:b['mean_band_density_db'])
    mesh=axes[1].imshow(strongest['cycle_power_db'],aspect='auto',interpolation='nearest',cmap='jet',origin='lower')
    fig.colorbar(mesh,ax=axes[1],label='Integrated band power (dB count squared)')
    axes[1].set_yticks(range(len(result['cycles'])),result['cycles'])
    axes[1].set(xlabel='Physical phase-pair index (not direction of arrival)', ylabel='Completed cycle ID',
                title=f"Highest mean density tile: {strongest['low_mhz']:g}-{strongest['high_mhz']:g} MHz")
    fig.savefig(output/'repeatability.png', dpi=150); plt.close(fig)
    args = plan['arguments']
    user_notes = (context or {}).get('notes', '現物のアンテナ間隔、送信機の方向・距離・チャネルは、この解析では確認していない。')
    lines = ['# 基準測定前の受信再現性チェック', '',
             f"対象：{source.name} / 位置ID {position} / 完全な周回 {result['cycles']} / {result['frames']}取得。",
             f"取得時刻（UTC）：{result['start_utc']}〜{result['end_utc']}。時間幅 {result['time_span_s']:.1f}秒。",
             f"設定上の間隔 {args['spacing_m']} m、位相補正 {args['offset_deg']}°、IQ {args['samples']}、RX {args['rx_gain']} dB、ATT {args['attenuation_db']} dB。",
             'ユーザーからの条件確認：'+user_notes,
             '', '## 評価の意味', '',
             '同じ物理的な位相設定で、今回選んだ周回間の最大電力と最小電力の差を計算する。その差の中央値と90パーセンタイルを帯域内の設定全体で集計した。信頼区間や測定器固有の誤差ではなく、信号の時間変動・雑音・環境変化を含む観測値。',
             '設定間の差は、周回を線形電力で平均してから、各設定の最大と最小の差を取る。同じ設定の周回差が設定間の差と同程度なら、このデータだけから方位による差と断定しない。帯域ごとの8 MHz積分電力（最後は4 MHz）を使い、特定Wi-Fi送信機やパケットを識別した値ではない。',
             '下段は、設定・周回で平均した帯域内PSDが最大だった帯域を表示した。帯域幅の違いを除くため帯域幅で割って選んだ。横軸は指令の組合せ番号、縦軸は周回ID、色は帯域積分電力。縦の同じ列が同じ設定の反復であり、到来角の推定ではない。',
             '', '## 帯域ごとの結果', '']
    for b in result['bands']:
        lines.append(f"- {b['low_mhz']:g}〜{b['high_mhz']:g} MHz：同一設定の周回差 中央値 {b['median_repeat_range_db']:.2f} dB / 90%点 {b['p90_repeat_range_db']:.2f} dB、平均後の設定間差 {b['between_setting_range_db']:.2f} dB。")
    lines += ['', '## 次の基準測定', '',
              '既知方向の送信機をほかの信号から識別してから校正する。可能なら対象だけをON→OFF→ONとし、同じ位置・受信条件・位相設定で繰り返して変化を比較する。時間変動もあるため、一度の差や最大ピークだけでは送信機の識別・校正が成立したとしない。距離とチャネルも記録する。',
              '基準は位置を固定し、単一帯域で同じ設定を複数回取得する。Wi-Fiの送信量変化や他の送信源がある場合は、最大の設定をそのまま校正値にしない。必要に応じて安定した基準信号を用意し、既知の正面と左右の位置で符号・固定経路位相・再現性を確認する。',
              '今回の作業は既存ログの読取りのみ。位相補正・受信条件・送信出力は変更していない。校正値の推定や適用は未実施。',
              '', '## 保存物', '',
              '- repeatability.png：周回変動と各設定・周回の電力マップ。',
              '- bands.csv / analysis.json：数値結果と設定。',
              '- frames_snapshot.csv / plan_snapshot.json：解析時点の入力。SHA256をanalysis.jsonに保存。']
    md='\n'.join(lines)+'\n'
    (output/'REPORT.md').write_text(md,encoding='utf-8')
    html='<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>基準測定前の受信再現性</title><style>body{font:16px/1.8 system-ui;background:#edf3f7;color:#173148}main{max-width:1050px;margin:24px auto;background:white;padding:28px;border-radius:12px}img{width:100%;height:auto}h2{margin-top:32px}li{margin:8px 0}</style><main>'
    html+=markdown_fragment(md)+'<img src="repeatability.png" alt="帯域ごとの同一設定の周回差と、最大平均PSDの帯域の各周回の受信電力"></main></html>'
    (output/'REPORT.html').write_text(html,encoding='utf-8')
    return result


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--last-cycles',type=int,default=3)
    parser.add_argument('--context',type=Path,help='JSON containing user-confirmed geometry/source notes')
    a=parser.parse_args()
    context=json.loads(a.context.read_text(encoding='utf-8')) if a.context else None
    result=report(a.session,a.output,a.last_cycles,context)
    print(json.dumps({k:result[k] for k in ['cycles','frames','time_span_s']},ensure_ascii=False))
