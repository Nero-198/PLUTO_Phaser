# Wi-Fi帯 2素子アナログ受信ビームフォーマ

## 連続測定GUI（アンテナ位置の比較）

[Start-GUI.cmd](Start-GUI.cmd)で起動し、[PLUTO Live](http://127.0.0.1:8765/)を開きます。
固定ビームの連続スペクトル・時間変化・ウォーターフォール、方位スキャン、全100 MHz走査に対応。
「移動中」で平均を止め、位置名を確定すると新しい位置の平均を開始して前の位置と比較できます。

[操作説明（HTML）](GUI_GUIDE.html) / [Markdown](LIVE_GUI.md)。実測位相テーブルを使用し、TXはミュート、停止時はSAFEに戻します。

## 方位 × 周波数の全域走査（追加）

`angle_spectrum.py` で **−90°〜＋90°を1°刻み、2.400〜2.500 GHz全域**の受信スペクトルを取得します。
50 cm間隔と既存のCH1/CH2実測位相表を使い、LOを切り替えた13区間をFFTで結合します。

- [システムの説明・再実行方法（HTML）](SPECTRUM_SYSTEM.html) / [Markdown](SPECTRUM_SYSTEM.md)
- [181方位の実測マップ（クリックして周波数・方位を選択）](results/angle_spectrum_20260922T123556_737478Z/report.html)
- [今回の測定条件・限界（Markdown）](results/angle_spectrum_20260922T123556_737478Z/report.md)

2026-09-22 21:35:56〜21:59:26 JSTに1周の実測が完了。2,353取得、362,000マップ点、欠測・クリッピング0。
方位は設定値であり、1°刻みが1°の角度分解能や一意の到来角を保証するものではありません。

```powershell
python wifi_beamformer/angle_spectrum.py --port COM4 --uri usb:2.17.5 --angle-step 1 --repeats 1
```

標準の `--repeats 3` は約70分の目安です（今回の1周は約23分30秒）。接続し直すとUSB URIが変わる場合があります。
このアプリは両TXをミュートしてRX0のみ取得し、終了時にフロントエンドをSAFEへ戻します。

最新の50 cm間隔アンテナ・実測位相表による受信結果:
[HTMLレポート](reports/calibrated_wifi_20260922/STATUS.html) / [Markdown](reports/calibrated_wifi_20260922/STATUS.md)。
選択設定はCH1指令22.5°・CH2指令225°、今回の長時間比較では両位相0°比で約3.8 dBの受信電力差。

測定経緯と現在の判断は、[HTML版の状況整理](reports/status_20260922/STATUS.html)または
[Markdown版](reports/status_20260922/STATUS.md)を参照してください（2026-09-22時点）。

## 実測位相テーブルを使う受信（50 cm間隔の構成）

現在のバーアンテナ2本・間隔0.50 mの構成では `calibrated_scan.py` を使用します。
`phase_table.py` が `reports/phase_frequency_sweep_20260727/phase_error_all_points.csv`
のCH1/CH2実測値を読み、2.4/2.5 GHz間でアンラップ位相を補間します。
RF位相の符号は実測記録に従い負方向。CH2−CH1の相対付加位相が目標値に近くなる
指令の組み合わせを256通りから選びます。過去のTX Wilkinsonの最大・最小位相を
代わりに使用するものではありません。

```powershell
python wifi_beamformer/calibrated_scan.py scan --port COM4 --uri usb:2.17.5 --libiio-dir tmp/libiio-v0.26/Windows-VS-2022-x64 --frequency-mhz 2412 --spacing-m 0.5 --repeats 30
```

`--targets 0 157.5` なら2種類の相対RF位相を比較します。単一値なら有限回の固定設定受信です。
**targetsは物理角度でもCH2指令値でもなく、実測表によるCH2−CH1の目標付加位相**です。
例: 157.5°目標はCH1指令22.5°、CH2指令225°となり、表による予測は157.627°。
各試験終了後はSAFEへ戻り、最大設定を維持する常駐動作ではありません。

この受信アプリはPLUTOの両TXを最大減衰・DDSゼロに設定します。
50 cm間隔では複数の方向が同じ位相差に対応するため、到来角を一意に出しません。
校正元は外部電源・ATT0の相対測定で、現状の内部電源・ATT15やケーブルの固定差は再校正していません。
位相状態ごとの過去の振幅変化は記録しますが、今回振幅補償は行いません。
以前の `beamformer.py` は公称位相による簡易版で、角度指定は半波長未満の間隔に制限されています。

このフォルダは `experience` から独立したアプリです。既存の
`tools/rx1_delay_sum.py` のRP2040通信クラスだけを再利用します。
受信アプリではそのファイルの送信・校正実験用セッションは使用しません。
別途追加した有線診断の `tx0_ch1_check.py` はTXを使用するため、アンテナ受信時は実行しないでください。

## 前提

```text
アンテナ1 → RFフロントエンド CH1 ─┐
                                ├→ Wilkinson → PLUTO RX1 → USB → Python
アンテナ2 → RFフロントエンド CH2 ─┘
                        ↑ RP2040 USB CDC
```

- MAPS-010144の22.5°刻み16状態、PE4302、既存ファームウェアを使用。
- 現版の起動は **内部電源モード** (`POWER ON`) 専用。外部±3.3 V給電構成では
  このハードウェアモードを実行しないでください。外部電源の投入・取り外しを
  確認する別の手順が必要です。既存の `docs/hardware_interface.md` を参照。
- 起動時にフロントエンドのOFF状態を要求。終了時はSAFE、LNA OFF、最大減衰。
  通信断時の停止は既存ファームウェアの2秒リースにも依存します。
- このアプリはTX設定や送信開始を行いません。既存の別アプリによる送信を停止する機能もありません。
- 2026-09-22に実機で受信・位相走査・終了時SAFEを検証しました。
  この動作確認は、Wi-Fi送信源の特定や校正済みビームパターンの検証とは区別してください。

## 起動

リポジトリのルートで実行します。PythonとOSに合うlibiioを別途用意してください。
既存Python環境を使う場合は必要なパッケージの有無を確認してください。

```powershell
python -m venv wifi_beamformer/.venv
wifi_beamformer/.venv/Scripts/python -m pip install -r wifi_beamformer/requirements.txt
wifi_beamformer/.venv/Scripts/python wifi_beamformer/beamformer.py scan --simulate
```

模擬信号は位相差67.5°の広帯域ランダムIQで、最大はCH2補償292.5°です。
802.11パケット生成・復号シミュレータではありません。

内部電源構成での実機コマンド例（COM番号とDLLパスは実環境に合わせる）:

```powershell
python wifi_beamformer/beamformer.py scan --port COM4 --frequency-mhz 2437 --repeats 20 --libiio-dir tmp/libiio-v0.26/Windows-VS-2022-x64
python wifi_beamformer/beamformer.py steer --port COM4 --frequency-mhz 2437 --spacing-m 0.05 --angle-deg 30 --offset-deg 0 --polarity 1 --repeats 100
```

LNAの既定値はOFFです。回路で必要なら `--lna on` を明示してください。
LNA OFFはバイパスを意味しません。信号が見えない場合は回路の通過条件も確認します。
減衰は既定15 dB、RX利得20 dB。`--attenuation-db` と `--rx-gain` で変更できます。
飽和サンプルを検出すると測定を失敗として停止します。

`steer` は指定位相で有限回の受信を行い、終了するとSAFEへ戻します。
恒久的に位相設定を保持するコマンドではありません。

## 処理と解釈

周波数は2.4〜2.5 GHzの範囲で選べます。既定はWi-Fiチャネル6の中心2437 MHz。
中心周波数を切り替える方式であり、100 MHz同時受信ではありません。
既定25 MSPS、アナログ帯域20 MHzで有限長IQを取得します。USB経由の
連続・無欠落受信は保証しません。各位相変更後に古いバッファを破棄します。
測定対象は中心±10 MHzの合計電力で、DCは除去します。40 MHzチャネル全体は対象外です。

`scan` は16位相の順番をラウンドごとにランダム化し、各位相の**線形電力平均**を
比較します。単一FFTトーンではなく、指定帯域のFFT電力を積算します。
ADC値の二乗が単位で、dBm換算や厳密なdBFS校正はしていません。
Wi-Fiの無送信時間も平均に含みます。最大値は「観測した平均電力が最大の設定」です。
AP識別、パケット検出、RSSI抽出、MAC復号、送信占有率の補正は行いません。
同じAPへの一定のトラフィック条件で繰り返し、ばらつきと再現性を確認してください。
他のAPやBluetooth、マルチパスも結果に含まれます。
ランダム順序と反復だけではトラフィック変動による誤差を除去できません。

位相の定義は `x2/x1 = exp(j*(2π f d sinθ/c + offset))`。
θ=0°は配列正面で、アンテナ番号を入れ替えると角度符号も変わります。
CH2位相器の実際の付加位相を `polarity × command` とすると、
`command = -(360 f d sinθ/c + offset)/polarity` を22.5°へ丸めます。
例えば2437 MHz、間隔50 mm、θ=30°なら幾何位相は約73.2°です。
offset=0、polarity=+1なら補償要求は286.8°、設定は292.5°です。

`offset` は位相器0°時のCH2−CH1経路差、`polarity` は実機の位相変化の符号です。
既定値は未校正の仮定です。正面の既知信号、または分配した同一信号で校正し、
周波数・ケーブル・回路変更時に見直してください。過去のTX Wilkinson実験の
位相値を受信系の校正として流用しないでください。
位相状態別の損失・位相誤差や周波数依存校正テーブルは現版には未実装です。
2素子・単一ADCの走査結果から到来方向を一意に保証することはできません。

## 出力・検証

`results/<UTC時刻>/measurements.csv` に全測定、`run.json` に設定、
読み戻した受信設定、平均・標準偏差、完了/失敗状態を保存します。
生IQとWi-Fi通信内容は保存しません。Ctrl+Cでも途中のCSVと状態を残します。

```powershell
python -m unittest discover -s wifi_beamformer -p "test_*.py" -v
python wifi_beamformer/beamformer.py scan --simulate --repeats 3
python wifi_beamformer/beamformer.py steer --simulate --angle-deg 30
```

参考:
- https://analogdevicesinc.github.io/pyadi-iio/devices/adi.ad936x.html
- https://analogdevicesinc.github.io/pyadi-iio/buffers/index.html
- https://www.analog.com/en/resources/evaluation-hardware-and-software/evaluation-boards-kits/adalm-pluto.html

## 有限長の帯域調査と結果比較

`survey.py` は2412〜2490 MHzの9つの中心周波数で受信電力と平均スペクトルを
保存します（連続帯域掃引ではなく重複する20 MHz窓）。`beamformer.py`と同じ
引数・ハードウェア接続条件を使用します。

```powershell
python wifi_beamformer/survey.py scan --port COM4 --uri usb:2.18.5 --lna on --repeats 16 --libiio-dir tmp/libiio-v0.26/Windows-VS-2022-x64
python wifi_beamformer/analyze_runs.py <run-folder-1> <run-folder-2> --output <report-folder>
```

USB URIは再接続で変わる場合があります。解析グラフの生成には追加で`matplotlib`が必要です。
実機でLO設定値の読み戻しに数Hzの量子化差が見られたため、現在は100 Hz以内を
許容し、実際の設定値もrun.jsonへ保存します。

