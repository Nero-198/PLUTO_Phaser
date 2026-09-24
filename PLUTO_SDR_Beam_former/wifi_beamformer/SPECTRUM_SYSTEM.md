# 1°刻みの方位走査と2.4〜2.5 GHz受信スペクトル

2026-09-23整理。実装と全範囲の1周実測を完了。コード・成果物はwifi_beamformer内に保存し、experienceは変更していない。

## 今回の結果を開く

[実測インタラクティブHTML](results/angle_spectrum_20260922T123556_737478Z/report.html)を開くと、方位×周波数のヒートマップをクリックして、その方位のスペクトルと、その周波数の方位応答を確認できる。

- [PNGヒートマップ](results/angle_spectrum_20260922T123556_737478Z/map.png)
- [全362,000点のCSV](results/angle_spectrum_20260922T123556_737478Z/map.csv)
- [NumPy配列](results/angle_spectrum_20260922T123556_737478Z/map.npz)
- [測定条件・実測表・終了状態](results/angle_spectrum_20260922T123556_737478Z/run.json)
- [取得時刻・位相設定のログ](results/angle_spectrum_20260922T123556_737478Z/captures.csv)

測定日時は2026-09-22 21:35:56〜21:59:26 JST、約23分30秒。181方位×13周波数区間×1周＝2,353回の取得を完了。181×2,000＝362,000マップ点すべてに値があり、クリッピングは0。図では2410〜2416 MHz付近に比較的強い信号が繰り返し見えるが、特定のWi-Fi送信機の識別や到来方位の確定はしていない。

## 接続と方位の定義

アンテナCH1 → Phaser CH1 → Wilkinson → PLUTO RX0。
アンテナCH2 → Phaser CH2 → 同じWilkinson。
アンテナ間隔は0.50 m。PLUTO RX0はPython APIの受信チャネル0。

モデル上の0°はアンテナ2本を結ぶ線に垂直な方向。入射信号のCH2−CH1位相を `+360 f d sinθ / c` とする座標を採用する。実際の設置の左右と符号の対応、ケーブル固定位相は未校正なので、表示角をそのまま部屋の方位とみなさない。

## 位相テーブルの使い方

使用元は [2026-07-27の実測位相表](../reports/phase_frequency_sweep_20260727/phase_error_all_points.csv)。2.4 GHzと2.5 GHzの測定点の間を、ラップ前の位相で線形補間する。各CHの指令0°を基準にし、実測で確認された負方向のRF位相回転を適用する。

```text
目標のCH2−CH1付加位相 = −360 × f_center × d × sinθ / c − offset
c = 299792458 m/s
```

CH1の16設定×CH2の16設定＝256組から、目標との循環位相誤差が最小の組を選ぶ。各8 MHz区間のRF中心周波数で選択するため、周波数区間が変わると同じ方位でも指令値が変わり得る。LO周波数で位相を計算しない。

`phase_plan.json` に全組み合わせの選択結果を保存。`axes.npz` と `map.npz` に各RFビンの表から予測した位相残差を保存する。今回の最大残差は約12.02°であり、これは付加位相の予測残差で、方位角の誤差ではない。表の移植誤差や現在の経路差はこの値に含まない。

## 全100 MHzの取得とFFT

- 方位範囲: −90°〜＋90°、1°刻み、181点。
- RF範囲: 2.400〜2.500 GHz。表示上の両端はビン境界。
- RF分割: 8 MHz幅×12区間＋最後の4 MHz＝13区間。
- 受信: 25 MSPS、RF帯域20 MHz、手動RXゲイン20 dB、ATT両CH15 dB、LNA両CH ON。
- 1取得: 1,048,576複素サンプル＝約41.943 ms。LO・位相変更後に30 ms待ち、受信バッファを破棄して新規1バッファを捨て、その次を使用。
- FFT: 4,096点、周期的Hann窓、50%重複。1取得で511フレーム。
- 元FFT間隔: 25,000,000÷4,096＝約6,103.516 Hz。Hann等価雑音帯域は約9,155.273 Hz。
- マップ保存幅: 50 kHz、2,000ビン。元FFTの細かなスペクトルも取得ごとに保存する。

各区間のLOをRF中心より5 MHz低くする。8 MHz区間ではLOから+1〜+9 MHzだけを採用し、DC付近と受信帯域の端を避ける。最後の4 MHz区間では+3〜+7 MHz。各区間は連続しており、RF範囲内に隙間はない。

```text
f_RF[k] = 実際に読み戻したRX LO + fftfreq(N, 1/Fs)[k]
ω_RF[k] = 2π × f_RF[k]  [rad/s]
PSD[k] = |FFT((IQ − 区間平均) × Hann)|² / (Fs × ΣHann²)
```

複素IQなので両側PSDを使い、実数信号の片側PSDのような2倍補正はしない。各FFTフレームのPSDを線形値で平均する。50 kHzへの集約はFFTビンの重なる幅で電力を積分し、50 kHzで割る。dB値を直接平均しない。

ここで「角周波数」はω＝2πfという時間周波数の表現であり、方位角θとは別の量。マップにはfとωの両方を保存している。

## 画面と保存形式

- 平均PSD: 無送信時間も含む平均受信スペクトル。単位はdB(ADC count²/Hz)。絶対dBmではない。
- 短時間最大PSD: 元FFTビンごとの時間最大値を集約した包絡。ビンごとに最大時刻が異なる可能性がある。平均電力や同時帯域電力には使わない。
- 周波数ごとの相対値: 各周波数で観測された最大値を0 dBにして、方位による違いを表示。
- 位相残差: 実測表から予測した付加位相誤差。測定された到来角誤差ではない。
- `map.npz`: `angle_deg`, `frequency_hz`, `omega_rad_s`, `mean_psd_counts2_hz`, `mean_power_per_bin_counts2`, `peak_frame_psd_counts2_hz`, `valid_rounds`, `predicted_phase_residual_deg`。
- `round_mean_psd.npy`: 周回×方位×周波数。未取得はNaN。`round_peak_psd.npy`は最大包絡。
- `spectra/shot_*.npz`: 各取得の元FFT格子のRF周波数・ω・平均PSD・最大PSD。
- `captures.csv`: 実際のLO、取得開始/終了時刻、方位、位相指令、クリッピング、元スペクトルファイルの対応。
- `run.json`: 取得条件、校正元とコードのSHA256、進捗・完了状態。`report_build.json`はレポート生成コードのSHA256。

CSVとNumPyは方位を昇順に並べるが、実機の取得順は送信タイミングの偏りを減らすため、周回ごとに周波数区間と区間内の方位を乱数で入れ替える。指定した全方位を各区間で必ず取得する。

## 再実行

プロジェクトのルートで実行する。現在確認した接続はCOM4 / usb:2.17.5。USBを再接続するとURIが変わる場合がある。

```powershell
# 機器を操作せず、181方位・13区間の位相指令表を作る
python wifi_beamformer/angle_spectrum.py --plan-only

# 機器なしの合成信号による確認（実測結果とは明記して区別する）
python wifi_beamformer/angle_spectrum.py --simulate --repeats 1 --samples 32768

# 今回と同じ1°刻み・全100 MHz・1周（約23分30秒）
python wifi_beamformer/angle_spectrum.py --port COM4 --uri usb:2.17.5 --angle-step 1 --repeats 1

# 3周取得し、周回別の結果と線形平均を保存（約70分の目安）
python wifi_beamformer/angle_spectrum.py --port COM4 --uri usb:2.17.5 --angle-step 1 --repeats 3

# 保存済み結果からHTML・PNG・CSVを再生成
python wifi_beamformer/spectrum_report.py wifi_beamformer/results/angle_spectrum_20260922T123556_737478Z
```

出力は毎回新しい日時フォルダを作る。既存測定は上書きしない。Ctrl+Cでは取得済み配列・ログを残し、欠測をNaNとしてレポートを生成する。強制終了やUSB抜去では終了時の状態確認ができない場合があるため、run.jsonの完了状態と終了ログを確認する。中断位置からの自動再開は実装していない。

生IQが必要な場合だけ `--save-iq` を指定する。標準設定の1周では生IQだけで約18.38 GiB、3周では約55.15 GiBになる。標準ではPSDだけを保存し、今回の生IQは保存していない。

## 解釈上の制約

今回の1周では、同じ方位・同じ周波数区間を1回ずつ約41.94 ms観測した。Wi-Fiは間欠送信なので、信号を捉えたタイミングで強度が変わる。ランダム順にしても1周だけでは送信量の変動を平均しきれない。強い信号の方向を比較する用途では複数周の反復や制御した送信条件が必要。

50 cm間隔は2.4 GHzで約4波長。複数の方位が同じ相対位相になるため、一意の到来方向を求められない。1°刻みはサンプリング間隔であり、アンテナの角度分解能ではない。2素子・離散位相設定・位相設定に伴う振幅差・反射も結果に影響する。

今回の系はWilkinsonで合成した後の1本のIQをFFTする。FFTは周波数成分を分けるが、合成前に打ち消された信号を復元できない。13区間の中心ごとに位相を設定することで広帯域のずれを抑え、区間内の残差は保存している。各FFT周波数へ独立に素子重みを掛け直すデジタルビームフォーマではない。

測定は順次取得で、100 MHz同時観測ではない。RF区間間の受信機の周波数応答、現在のケーブルの位相・振幅差、絶対電力は未校正。元の位相表は外部電源・ATT0での測定であり、内部電源・ATT15への移植誤差も未検証。

参考: [NumPyのFFT定義](https://numpy.org/doc/2.2/reference/routines.fft.html)、[Analog Devicesのグレーティングローブとビームスクイント](https://www.analog.com/en/resources/analog-dialogue/articles/phased-array-antenna-patterns-part2.html)。

## 検証と終了状態

FFTの符号、単一トーンの積分電力、白色雑音のPSD正規化、分数FFTビンの電力保存、周波数分割の隙間・重複、実測位相の補間と残差、無効設定の拒否を単体テストで確認。181方位の合成信号による全サイズ試験と、実機での全範囲1周取得を実施した。

完了時にフロントエンド電源OFF、LNA両CH OFF、ATT両CH31.5 dB、位相両CH0°、FAULT=NONEを取得ログで確認。PLUTOの両TXは最大減衰・DDSゼロの設定で測定した。測定は常駐せず終了している。
