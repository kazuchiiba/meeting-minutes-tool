# meeting-minutes-tool（議事録作成ツール）

## 目的

会議の録音から、**人手で書いた議事録と同じ書式の Word 議事録を、事実に忠実に作る**ツールです。
文字起こし・話者分離はすべてローカルの PC で行い、**会議の音声を外部のサービスに送りません**。
議事録の文章を書く工程だけ Claude（Claude Code）を使い、そこでは文字起こしのテキストだけを渡します。

## 処理の流れ

```
input/<名前>.m4a（録音）＋ input/<名前>.会議情報.txt（会議名・会議パターン・参加者など）
   │ ⓪ 会議パターンの確認・見込みの処理時間   src/meeting_info.py / src/run_pipeline.py --estimate
   │ ① 文字起こし        src/transcribe.py   faster-whisper large-v3-turbo（CPU）
   │ ② 話者分離（任意）  src/diarize.py      pyannote（CPU）。ON/OFF とモデル（4.x / 3.1）を設定で切り替える
   │ ③ 抜けの補完        src/fill_gaps.py    Whisper が取りこぼした発言を探し直す
   │ 声の照合（任意）    src/voice_match.py   登録済みの声と照合し、src/voice_review.py の画面で人が確定する
   ▼                     （①〜③と声の照合は src/run_pipeline.py でまとめて実行する）
transcripts/<名前>/<名前>.speakers.txt
   │ ④ 議事録の作成      Claude Code の minutes スキル（書き方のルールは .claude/skills/minutes/references/）
   │                     長い録音は src/split_transcript.py で区間に分け、区間ごとに Agent が並行で書く
   │ ⑤ 自己点検          src/check_coverage.py   抜け・根拠のない語・書式の候補を出し、④に戻って直す
   │                     src/check_evidence.py   議事録の各行を根拠の発言と結び付けて採点する（知らせるだけ。直さない）
   │ ⑤-2 レビュー        .claude/agents/minutes-reviewer.md   書き手とは別の Agent が点検する（設定で ON/OFF）
   │ ⑥ Word 出力         src/make_docx.py        固定テンプレート（.claude/skills/minutes/assets/）
   │ ⑦ 用語集の追加候補   src/glossary_tool.py
   ▼
output_MeetingMinutes/<名前>/<名前>_議事録[_VerN.0].docx（記録者が確認・修正して最終版にする）
```

`<名前>` は音声ファイル名（拡張子なし）です。会議ごとにフォルダを分けます。

## 必要なもの

| 項目 | 内容 |
|---|---|
| OS | Windows 11（検証環境）。GPU は不要 |
| Python | 3.12 |
| ディスク | モデル約1.7GB ＋ Python 環境2つで約3GB |
| アカウント | Hugging Face（pyannote の利用規約への同意とトークン。話者分離を使う場合）、Claude Code（④） |
| ネットワーク | 初回のモデルのダウンロードと、④での Claude との通信のみ |

## 環境の作り方

faster-whisper と pyannote は依存ライブラリのバージョンが衝突するため、Python 環境を分けます。話者分離は、モデル（4.x と 3.1）ごとに環境が要ります。既定は 4.x です。

```powershell
# 1. 文字起こしなど用（.venv）
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements-whisper.txt

# 2. 話者分離の 3.1 と、話者分離をしないときの区間検出用（.venv-diar）。torch は CPU 版の配布元を指定する
py -3.12 -m venv .venv-diar
.venv-diar\Scripts\python -m pip install --upgrade pip
.venv-diar\Scripts\python -m pip install -r requirements-diar.txt --extra-index-url https://download.pytorch.org/whl/cpu

#    話者分離の 4.x 用（.venv-diar4）
py -3.12 -m venv .venv-diar4
.venv-diar4\Scripts\python -m pip install --upgrade pip
.venv-diar4\Scripts\python -m pip install -r requirements-diar4.txt --extra-index-url https://download.pytorch.org/whl/cpu

# 3. Hugging Face の準備（話者分離を使う場合、初回のみ）
#    (a) https://huggingface.co/pyannote/speaker-diarization-community-1（4.x）、
#        https://huggingface.co/pyannote/speaker-diarization-3.1、
#        https://huggingface.co/pyannote/segmentation-3.0 で利用規約に同意する
#    (b) https://huggingface.co/settings/tokens で Read 権限のトークンを作る
#    (c) トークンを保存する
.venv-diar\Scripts\python -c "from huggingface_hub import login; login()"
```

- モデルは初回の実行時に自動でダウンロードされます。
- 日本語を含むパスで動かすため、スクリプトを直接実行するときは `PYTHONUTF8=1` を設定します（`run_pipeline.py` は自動で設定します）。
- 用語集（`docs/design/議事録作成用の用語集.xlsx`）は社内の情報を含むため、このリポジトリには入っていません。用語・人名・候補シートを持つ Excel を各自で用意します（なくても動きますが、誤変換の補正と自己点検が弱くなります）。

## 設定のしかた

### 1. 処理のパラメータ：`setting/setting.xlsx`

黄色の「設定値」の列だけを変えます。空欄なら既定値で動きます。下は主な項目です（全部の項目は仕様書「処理の設定」）。

| シート | 項目 | 既定値 | 内容 |
|---|---|---|---|
| 文字起こし | Whisper に用語集を渡す | **渡さない** | 渡すと参加者名と用語集の語を Whisper に渡す。既定では渡さず、用語集は④で全部使う |
| 文字起こし | 渡す語の上限（文字数） | 120 | Whisper に渡せる長さには上限がある |
| 文字起こし | 抜けの補完の発話区間の検出 | pyannote | 話者分離をしないときに③で使う（pyannote / Silero） |
| 抜けの補完 | 補う最短の区間（秒） | 3 | 短くすると「確かに」のような短い返事を拾いやすくなるが、処理時間が延び、雑音から作られた文も増えやすい |
| 抜けの補完 | 直す合計時間の上限（分） | 0（上限なし） | 1か所の拾い直しに約30秒かかる。上限を決めると長い区間から直し、直さなかった区間の時刻を知らせる |
| 作られた文の見分け | 会議中：自信の度合いの基準 | -1.1 | Whisper が無音や雑音から作った文らしい文に「（作られた文の可能性）」と印を付ける。0 に近づけると印が増える。会議の前後の基準・定型文もこのシートで変えられる |
| 話者分離 | 話者分離（pyannote）を行う | **しない** | ②を行うか。会議パターン B・D では既定で「する」（下の目安を参照） |
| 話者分離 | 窓のずらし幅（秒） | 2.0 | 大きいほど速い。2.0 で 1.0 の約2倍速・精度の落ち約2%。3.0 以上は精度が大きく落ちる |
| 話者分離 | 1話者あたりの最低特徴量数 | 自動 | ずらし幅に合わせて自動で決まる |
| 議事録作成 | レビュー Agent を使う | 使う | ⑤-2 を行うか |
| 議事録作成 | レビュー Agent のモデル | sonnet | 「モデル一覧」シートの名前から選ぶ。行を足せば新しいモデルを選べる |
| 議事録作成 | 区間に分ける文字数 | 20000 | 文字起こしがこの文字数（話している時間で約60分）を超えたら区間に分けて書く |

### 2. 会議ごとの情報：`input/<名前>.会議情報.txt`

議事録を作る前に記録者が書きます。ひな形は次のコマンドで作れます。

```powershell
.venv\Scripts\python src\meeting_info.py init input\<名前>.m4a --participants 氏名,氏名 --recorder 氏名
.venv\Scripts\python src\meeting_info.py show input\<名前>.m4a     # 内容と、話者分離を行うかの判定を表示
```

```
会議名: 定例会                    ← 既定は入力ファイル名。既定のままなら AI が【会議要旨】から題名を付ける
日時: 2026年11月20日(金) 16:30-17:00(仮)   ← 録音ファイルの記録から自動で入る（(仮)）。分からなければ XX:XX-XX:XX
会議の種類: D                     ← 会議パターン（A〜G・汎用。下の表）。空欄なら汎用。1本に会議が複数なら「F、A」
記録者: 氏名
参加者: 氏名、氏名、氏名
会議の開始位置: 4:40              ← 録音を再生したときの時間。書くと、その前の雑音から作られた文を議事録に渡さない。空欄なら全体を会議中とみなす
会議の終了位置:
話者分離: する                    ← 空欄なら setting.xlsx の設定。この会議だけ変えるときに「する / しない」
Whisperに用語集を渡す:            ← 空欄なら setting.xlsx の設定
Whisperに渡す追加の語: 固有名詞、…

[話者対応表]                      ← 話者分離する場合。SPEAKER_00: 氏名 の形で1行ずつ
SPEAKER_00: 氏名
```

### 3. 会議パターン

会議の進み方に合わせて、本文の区切り方と特に落とさないものを変えます。**パターンは記録者が決めます（AI は判定しません）。** Claude Code に「Aの会議種類で」「今回は報告会議型」などと伝えるか、会議情報ファイルの「会議の種類」欄に書きます（両方あれば指示が優先）。どちらもなければ汎用です。「定例」のようにどれとも読める言い方なら、Claude が聞き返します。

| パターン | 会議の進み方 | 本文の区切り | 話者分離の既定 |
|---|---|---|---|
| A 定例会型 | 参加者が順番に担当業務の進捗・予定・相談を報告する | 報告者の報告内容 | しない |
| B 議題討議型 | 複数人が議題に沿って自由に議論する | 議題・話題 | **する** |
| C レビュー・壁打ち型 | 資料・仮説を見せ、相手からコメントをもらう | 資料の内容・論点 | しない |
| D ヒアリング型 | 聞き手が質問し、相手から業務を引き出す（引継ぎを含む） | 業務・内容 | **する** |
| E 説明・レクチャー型 | 説明者が資料に沿って説明し、聞き手が質問する | 説明の内容 | しない |
| F 1on1・相談型 | 2〜3人で相談・情報交換・雑談 | 話題 | しない |
| G 報告会議型 | 部署・チーム単位で成果を報告し、上位者が講評する | 部署・チームの報告内容 | しない |
| 汎用 | 指定がないとき | 話題 | しない |

- 旧名（チェックイン→A、ヒアリング→D、その他→汎用）もそのまま使えます。
- 書式（Word のテンプレート、見出しの形 `話題名/区分：内容`、1ページ目の欄）は全パターン共通です。1ページ目に【会議要旨】【決定事項】【TODO】【残論点】【参考】をまとめ、【会議内容】（本文）の前で改ページします。
- 1本の録音に会議が複数あるときは、同じ Word の中で会議ごとに表〜本文を作り、会議の間で改ページします。
- 要件の詳細は `docs/design/会議パターン対応_要件定義書.md`。

### 4. 話者分離（pyannote）を使うかの目安

社内の会議で、同じ文字起こしから議事録を作り、人手版と発言者を照合した結果です。

| 会議の性質 | pyannote なし（Claude が内容から推定） | pyannote あり＋人が確かめた話者対応表 | 目安 |
|---|---|---|---|
| ヒアリング（D）・議題討議（B）のように自由に発言し、質問する人が複数いる会議 | 話者誤り 約21% | 話者誤り 約2% | **「する」にする**。話者対応表は人が確かめる |
| 司会が順に指名する会議（定例会型 A など） | 話者誤り 0件 | 話者誤り 0件 | 「しない」でよい |

- 話者対応表を AI の推定だけで作ると、1か所の取り違えで1人分の発言がすべて誤ります（約20%）。pyannote を使うときは、冒頭を聞いて対応表を確かめてください。
- 話者分離は CPU で音声の約1.9倍の時間がかかります（「しない」なら①③だけで、音声の約1倍）。
- ②を行うかは、会議情報ファイルの「話者分離」欄 ＞ 会議パターンの既定（B・D は「する」）＞ `setting.xlsx` の順で決まります。Teams・Notion の文字起こしがあれば②は行いません。

## 実行のしかた

### ①〜③ 文字起こし・話者分離・抜けの補完

```powershell
# 見込みの処理時間（全パターン分。処理はしない）。過去の処理時間の記録から求める
.venv\Scripts\python src\run_pipeline.py input\<名前>.m4a --estimate
# 実行
.venv\Scripts\python src\run_pipeline.py input\<名前>.m4a --speakers <参加人数> > logs\run_<名前>.log
```

- 時間がかかる（CPU で音声の1〜3倍）ので、終わるまで PC をスリープさせないでください（実行中は自動でスリープを抑止しますが、蓋を閉じた時の動作は電源設定に従います）。
- Teams・Notion の文字起こし（`.vtt` / `.docx` / `.txt` / `.md`）を同じ名前で `input/` に置くと、その話者名を使います（話者分離は不要）。
- 結果は `transcripts/<名前>/`、工程ごとの処理時間は `transcripts/<名前>/<名前>.timing.json`。
- 途中で止まったら、同じコマンドに `--resume` を付けると続きから始まります（終わった工程は飛ばし、①は途中の文から続けます）。画面なら、録音ステータス確認の「再処理」で同じことができます。`--from 2` のように工程を指定したやり直しもできます。前の結果は `old/` に残ります。
- PC の停止などで途中で止まった録音は、次に一括実行を始めたとき、頼んだ録音のあとに自動で続きから行います（`setting.xlsx` の「お知らせと再開」シートで変えられます）。
- 自分やシステム管理者が直すエラーは、窓でも知らせます（同じシートで、出さないこともできます）。
- 宛先を登録すると、エラーで止まったときと処理が終わったときに、メールでも知らせます。用意のしかたは、画面の「ユーザーの通知先」「管理者の通知先」に出ます（送る側の Gmail のアドレスとアプリ パスワードを `.env` の `GMAIL_ADDRESS`・`GMAIL_APP_PASSWORD` に書く。`.env` は GitHub に上がりません）。
- どこまで終わったかと止まった理由は `.venv\Scripts\python src\run_status.py <名前>` で見られます。エラーの最後の（S301）などのコードの意味は、ツール説明書の要件定義書 9章にあります。

### 声の確認と登録（話者分離をした会議）

```powershell
# 確認画面を開く（候補がなければ先に照合する）。聞いて「確定」を押すと登録され、次の録音から照合に使われる
.venv\Scripts\python src\voice_review.py input\<名前>.m4a
```

- 画面はこの PC の中だけで動き、音声と氏名は外に送りません。登録した声は `private/voices/` に置き、GitHub には上げません。
- 基準に届かない声には名前を付けません。確定した名前は、会議情報ファイルの話者対応表にも入ります。
- 照合を使うかと基準の値は `setting/setting.xlsx` で変えられます。

### ④〜⑦ 議事録の作成〜Word 出力

このフォルダで Claude Code を起動し、「`input/<名前>.m4a` から議事録を作って。Dの会議種類で」のように頼みます（`minutes` スキルが手順どおりに進めます）。手で実行する場合は次のとおりです。

```powershell
# ④ 長い録音を区間に分ける（基準の文字数以下なら「分けない」と表示される）
.venv\Scripts\python src\split_transcript.py <名前>
# ⑤ 自己点検（④で書いた md に対して。抜け・根拠のない語・書式）
.venv\Scripts\python src\check_coverage.py transcripts\<名前>\<名前>.json output_MeetingMinutes\<名前>\evidence_log\<名前>_議事録.md
.venv\Scripts\python src\check_coverage.py --format-only output_MeetingMinutes\<名前>\evidence_log\<名前>_議事録.md   # 書式の点検だけ
# ⑤ 根拠の結び付けと採点（拾えている割合・拾えていない発言・根拠の見つからない行。議事録は書き換えない）
.venv\Scripts\python src\check_evidence.py transcripts\<名前>\<名前>.json output_MeetingMinutes\<名前>\evidence_log\<名前>_議事録.md
# ⑥ Word 出力（--type は会議パターン。複数の会議なら "F、A"）
.venv\Scripts\python src\make_docx.py output_MeetingMinutes\<名前>\evidence_log\<名前>_議事録.md --type D
# ⑦ 用語集の追加候補
.venv\Scripts\python src\glossary_tool.py candidates transcripts\<名前>\<名前>.json output_MeetingMinutes\<名前>\evidence_log\<名前>_議事録.md
# 議事録を見直した後：見直した Word と下書きを比べて、直した語を用語集の候補に足す（保管するときは自動で行う）
.venv\Scripts\python src\glossary_revise.py <名前> --word <見直した Word>
```

- Word は上書きしません。同じ名前があれば `_Ver2.0`、`_Ver3.0` … と版を上げて保存し、古い版は `old/` へ移します。
- 【推定】【聞き取り不明】【要確認】は黄色の蛍光ペンで示します。記録者が確認・修正して最終版にしてください。

## 画面（統合アプリケーション・作成中）

ツールの機能を1つの画面から使えるようにする統合アプリケーションを、作れる画面から順に作っています（GitHub Issue #71）。今使えるのは、ホーム（ツールの目的・使い方と各画面への入口、保管されている会議の一覧）、録音の範囲の編集（録音を置いて会議の範囲を決める）、新しい会議（会議情報と、モデルを選んで①〜④をまとめて始める。①〜③で止める・④だけも選べる。ほかの録音の処理中でも受け付け、PC に余裕がなければ順番待ちになって自動で始まる）、議事録の確認（叩きと根拠の発言の音声を見比べて直し、Word を出し直す）、録音ステータス確認（処理中・順番待ちの録音の完了予定時刻も出す）、処理の記録と精度、設定、議事録のテンプレート（会議体ごとに Word の見た目を選ぶ）、ユーザーと管理者の通知先（お知らせのメールの宛先とテスト送信）、会議体と保管、決定・課題・TODO、用語集（議事録の後に出る追加の候補と、見直した議事録から出た候補の確定、語の足す・直す・使わないにする）、人と声の台帳（会議の声の候補を聞いて確定、人の足す・直す・使わないにする）です。エラーで止まった録音があると、どの画面でもポップアップで知らせます。ほかの画面は「作成中」と表示されます。できるまでは、上のコマンドで使ってください。

```powershell
.venv\Scripts\python src\app.py          # 画面を開く（この PC の中だけで動く。Ctrl+C で終わる）
.venv\Scripts\python src\app.py list     # ホームと同じ会議の一覧をコマンドで出す
.venv\Scripts\python src\run_status.py --all  # 録音ステータス確認と同じ一覧
.venv\Scripts\python src\records.py      # 処理の記録と精度と同じ一覧
.venv\Scripts\python src\records.py <名前>  # 録音ステータス確認の「①〜③の記録」と同じ中身（工程ごとの記録・数・実行ログ・話者付き文字起こし）
.venv\Scripts\python src\setting.py show  # 設定の一覧
.venv\Scripts\python src\setting.py set gap_min_span_sec 4  # 設定を変える（前の設定は setting\old\ に残る）
.venv\Scripts\python src\archive.py bodies      # 会議体と保管と同じ一覧
.venv\Scripts\python src\word_templates.py list  # 議事録のテンプレートと同じ一覧（add・replace・stop・resume・choose で登録や会議体の選択もできる）
.venv\Scripts\python src\archive.py decisions --status 有効  # 決定・課題・TODO と同じ一覧
.venv\Scripts\python src\new_meeting.py list   # 新しい会議と同じ、input\ の録音・テキストの一覧
.venv\Scripts\python src\new_meeting.py range <ファイル名> 4:40 1:02:30  # 会議の開始・終了の位置を会議情報に書く
.venv\Scripts\python src\new_meeting.py start <ファイル名> sonnet  # ①〜④を、選んだモデルで続けて行う（新しい会議の「①〜④」と同じ。終わるのを待たない。PC に余裕がなければ順番待ちに入る）
.venv\Scripts\python src\new_meeting.py start <ファイル名>     # ①〜③で止める（終わるのを待たない）
.venv\Scripts\python src\new_meeting.py minutes <ファイル名> sonnet  # ④〜Word だけを、選んだモデルの Claude Code で始める（終わり・失敗は録音ステータス確認に出る。④まで終わると「済」）
.venv\Scripts\python src\new_meeting.py rerun <録音の名前> sonnet  # 「エラー」「止まった」の録音の続きを行う（録音ステータス確認の「再処理」と同じ。①〜③だけで始めたものは、モデルを付けなくてよい）
.venv\Scripts\python src\minutes_check.py list    # 議事録の確認と同じ、叩きのある会議の一覧
.venv\Scripts\python src\minutes_check.py docx <名前>  # 叩きから Word を出し直す
.venv\Scripts\python src\minutes_check.py versions <名前>  # 叩きの前の版の一覧
.venv\Scripts\python src\minutes_check.py restore <名前> <版>  # 前の版に戻す（今の叩きも残る）
```

## テストのしかた

```powershell
# 初回だけ：テストに使うライブラリを入れる（CI と同じもの）
.venv\Scripts\python -m pip install pytest hypothesis
# 自動のテスト（pytest。テスト項目は docs/design/テスト指示書.md。CI でも PR のたびに動く）
$env:PYTHONUTF8=1; .venv\Scripts\python -m pytest -q tests
# 会議パターン対応の自動テスト（テスト項目は docs/design/会議パターン対応_テスト項目.md）
$env:PYTHONUTF8=1; .venv\Scripts\python tests\meeting_patterns\run_tests.py
# GitHub に上げる前の確認を全部まとめて流す（上の2つも含む）
.venv\Scripts\python tools\check.py
```

- 会議パターンのテストの結果は `logs/test_reports/` に出ます。
- Agent が判定する項目は、Claude Code で `minutes-test-checker` Agent に「会議パターンのテストをして」のように頼みます。
- README のファイルの一覧と設計書の対応表が古くなっていないかも、pytest が確かめます（`tests/test_readme.py`）。ファイルを足したり消したりしたら、下の一覧も直してください。

## 詳しい説明の置き場所

| 知りたいこと | 資料 |
|---|---|
| 要件・仕様・テスト・設計書をまとめて読む（人が読むのはこれ） | `docs/ツール説明書_公開用.html`（ダウンロードしてブラウザで開く。課題と評価は入れていない） |
| ツール全体の構成と工程のつながり | `docs/design/議事録作成ツール設計書.md` |
| 機能ごとの要件と動き | `docs/design/要件定義書.md`、`docs/design/仕様書/` |

## フォルダ構成

```
input/                         録音・会議情報ファイル・人手版（リポジトリには入れない）
transcripts/<名前>/            ①〜③の出力（リポジトリには入れない）
output_MeetingMinutes/<名前>/  議事録（リポジトリには入れない）
  <名前>_議事録[_VerN.0].docx   最新の Word だけを置く
  old/                         古い Word（自動で移す）
  evidence_log/                議事録の md・自己点検の結果など
MeetingMinutesFiles/           議事録の保管場所（会議体ごと）。リポジトリには外枠（説明・ひな形・サンプル）だけを入れる
logs/                          実行ログ（リポジトリには入れない）
private/                       声の登録・公開用の置き換え表・確認用ファイル（リポジトリには入れない）
setting/setting.xlsx           処理のパラメータ
src/                           ツールのコード
tools/                         開発用の道具（公開用コピーの書き出しと検査、Alloy の検査）
tests/                         自動のテスト
.claude/skills/                Claude Code のスキル（minutes：議事録作成、dev-cycle・issue・verification など：開発用）
.claude/agents/                Agent（minutes-reviewer：議事録のレビュー、minutes-test-checker：テストの判定）
docs/                          要件定義書・仕様書・テスト指示書・設計書・Issue・検証結果と、人が読むツール説明書（HTML）
```

## ファイルの一覧

リポジトリに入っているファイルです（同じ種類の多いものはフォルダで1行にしています）。

### ツールのコード（`src/`）

| パス | 役割 |
|---|---|
| `src/run_pipeline.py` | ①〜③の一括実行。見込みの処理時間、工程ごとの処理時間の記録、スリープの抑止 |
| `src/meeting_info.py` | 会議情報ファイルのひな形作成・表示・読み込み |
| `src/patterns.py` | 会議パターン（A〜G・汎用）の定義 |
| `src/setting.py` | `setting/setting.xlsx` の読み出しと、設定の既定値・範囲 |
| `src/paths.py` | 出力先のパスと、ファイルを消さずに移す片付け |
| `src/timecode.py` | 秒と時刻の文字（`00:01:02`・字幕の `00:01:02,500`）の変換（各工程で共通） |
| `src/audio_io.py` | 音声ファイルの読み込み（①②で共通） |
| `src/transcribe.py` | ① 文字起こし（faster-whisper） |
| `src/diarize.py` | ② 話者分離（pyannote） |
| `src/diar_timing.py` | 話者分離の工程ごとの処理時間の計測と、窓の幅などの調整 |
| `src/diar_step_eval.py` | 話者分離の窓をずらす幅ごとの、処理時間と精度の比較（検証用） |
| `src/detect_speech.py` | 話者分離をしないときの発話区間の検出（③で使う） |
| `src/merge_speakers.py` | 文字起こしの各文への話者の割り当てと、話者付きテキストの書き出し |
| `src/fill_gaps.py` | ③ 抜けの補完 |
| `src/suspect.py` | 無音や雑音から作られた文らしい文に印を付ける |
| `src/import_text.py` | Teams・Notion などの文字起こしテキストの取り込みと、音声の文字起こしとの突き合わせ |
| `src/speaker_samples.py` | 話者対応表を作るための、話者ごとの発言例の表示 |
| `src/voice_store.py` | 声の台帳と、声の照合の計算 |
| `src/voice_match.py` | 録音の声と登録済みの声の照合 |
| `src/voice_review.py` | 声の確認画面（確定した声を登録する） |
| `src/split_transcript.py` | ④ 長い録音の文字起こしを、議事録を書く区間に分ける |
| `src/check_coverage.py` | ⑤ 自己点検（抜け・根拠のない語・書式） |
| `src/check_evidence.py` | ⑤ 議事録の各行と根拠の発言の結び付けと採点 |
| `src/openai_review.py` | ⑤-2 レビューを OpenAI の API で行う版 |
| `src/make_docx.py` | ⑥ Word 出力 |
| `src/word_templates.py` | 議事録のテンプレートの登録と、会議体ごとの選び方（画面とコマンドで共通） |
| `src/glossary_tool.py` | 用語集の読み出しと、⑦ 追加候補の抽出 |
| `src/timing.py` | ④〜⑦の作業時間の記録 |
| `src/run_status.py` | 処理の状態の記録と表示 |
| `src/resume.py` | 続きからの再開と、工程のやり直し |
| `src/errors.py` | エラーコードの一覧 |
| `src/notice_mail.py` | お知らせのメール（エラーで止まった・処理が終わった） |
| `src/alerts.py` | 画面に出すエラーのお知らせ |
| `src/archive.py` | 議事録の保管場所への保管・会議の移動・台帳の作り直し |
| `src/body_candidates.py` | 会議体の候補を出す |
| `src/body_review.py` | 会議体の候補の確認画面 |
| `src/decision_ledger.py` | 決定台帳の行の追加・置き換え・状態の変更 |
| `src/app.py` | 統合アプリケーションの画面 |
| `src/app_screens.py` | 統合アプリケーションの画面の一覧 |
| `src/new_meeting.py` | 新しい会議と録音の範囲、処理を始める・順番待ちにする判断（画面とコマンドで共通） |
| `src/run_queue.py` | 順番待ちの列の読み書きと、PC の空き（メモリ・CPU）の確認 |
| `src/forecast.py` | 処理中・順番待ちの録音の完了予定時刻 |
| `src/minutes_check.py` | 議事録の確認（画面とコマンドで共通） |
| `src/records.py` | 処理の記録と精度の一覧と、1つの録音の①〜③の処理の記録（画面とコマンドで共通） |
| `src/ledger_review.py` | 会議のたびに候補を確かめて台帳を育てる共通の仕組み（候補の決め方の読み取りと、変更の履歴） |
| `src/glossary_book.py` | 用語集の一覧・足す・直す・使わないにする・追加候補の確定（画面とコマンドで共通） |
| `src/glossary_revise.py` | 見直した議事録（Word）と下書きを比べて、用語集の追加候補を出す（画面とコマンドで共通） |
| `src/people_ledger.py` | 人と声の台帳の一覧・足す・直す・使わないにする・声の候補の確定・声の録音を消す（画面とコマンドで共通） |

### 開発用の道具（`tools/`）

| パス | 役割 |
|---|---|
| `tools/check_open_issues.py` | PR をマージした後に、閉じ忘れの Issue の候補を理由付きで出す（読むだけで、閉じない） |
| `tools/check.py` | GitHub に上げる前の確認を1回で全部流す（ruff・vulture・テスト・要件とテストの対応・実名・説明書など） |
| `tools/export_public.py` | 公開用コピーへの書き出しと、録音・実名などの検査 |
| `tools/run_alloy.py` | 決定台帳の約束の Alloy のモデルの検査 |

### テスト（`tests/`）

| パス | 役割 |
|---|---|
| `tests/conftest.py` | pytest の共通設定（重いモデルの代わりの空のモジュールなど） |
| `tests/test_export_public.py` | 公開用コピーへの書き出しと検査 |
| `tests/test_archive.py` | 議事録の保管場所と会議体の候補 |
| `tests/test_decision_ledger.py` | 決定台帳の処理と約束（Lean の採点役とランダムな操作） |
| `tests/test_promise_table.py` | 決定台帳の約束の対応表 |
| `tests/test_alloy.py` | 決定台帳の約束の Alloy の検査 |
| `tests/test_check.py` | push の前の確認スクリプト |
| `tests/test_check_open_issues.py` | 閉じ忘れの Issue の確認 |
| `tests/test_review_levels.py` | PR のレビューの段階（開発の決まりと PR のひな形） |
| `tests/test_confidence.py` | Whisper の信頼度の保存 |
| `tests/test_suspect.py` | 作られた文らしい文の印 |
| `tests/test_interval_edge_cases.py` | 区間の計算の特殊な入力 |
| `tests/test_interval_properties.py` | 区間の計算の性質（ランダムな入力） |
| `tests/test_voice.py` | 声の登録と確認画面 |
| `tests/test_diar_model.py` | 話者分離のモデルの選択 |
| `tests/test_settings.py` | 処理の設定と、設定値の直書きの検査 |
| `tests/test_evidence.py` | 議事録の根拠の結び付けと採点 |
| `tests/test_file_names.py` | 確認用ファイルの名前 |
| `tests/test_notice_mail.py` | お知らせのメール |
| `tests/test_word_templates.py` | 議事録のテンプレートの登録と選び方 |
| `tests/test_resume.py` | 処理の再開とエラーコード |
| `tests/test_app.py` | 統合アプリケーションの画面 |
| `tests/test_glossary_revise.py` | 見直した議事録から用語集の候補を出す仕組み |
| `tests/test_ledgers.py` | 会議のたびに確認して育てる仕組み（用語集と人と声の台帳の画面） |
| `tests/test_manual.py` | 人が読む説明書（手元用と公開用に入る章） |
| `tests/test_readme.py` | README のファイルの一覧と、設計書の対応表が古くなっていないか |
| `tests/test_code_cleanup.py` | コードの整理（時刻の変換、議事録 md の読み分け、テキストの取り込み、録音の読み取り、出力の文字コード） |
| `tests/test_issue_rules.py` | 課題の書き方と共有（課題を書き出すこと、会議の中身を書かない決まり） |
| `tests/meeting_patterns/run_tests.py` | 会議パターン対応の自動テスト |
| `tests/meeting_patterns/fixtures/` | 会議パターン対応のテストの入力 |

### Claude Code のスキルと Agent（`.claude/`）

| パス | 役割 |
|---|---|
| `.claude/settings.json` | 音声のアップロードを防ぐフックの登録 |
| `.claude/skills/minutes/SKILL.md` | 議事録の作成の手順（録音から Word まで） |
| `.claude/skills/minutes/references/` | 議事録の書き方のルールと書式の固定仕様 |
| `.claude/skills/minutes/assets/` | Word の固定テンプレート |
| `.claude/skills/dev-cycle/SKILL.md` | 開発サイクルの進め方 |
| `.claude/skills/issue/SKILL.md` | 課題（ISSUE の md）の起票と一覧の作り直し |
| `.claude/skills/issue/scripts/build_issue_list.py` | 課題の md から Issue 一覧（Excel と表）を作る |
| `.claude/skills/issue/assets/` | 課題の md のひな形 |
| `.claude/skills/verification/SKILL.md` | 評価の結果の記録 |
| `.claude/skills/verification/scripts/record_result.py` | 1回の評価の結果を JSON に記録する |
| `.claude/skills/verification/scripts/build_report.py` | テスト結果一覧（Excel）と回ごとの報告を作る |
| `.claude/skills/tool-manual/SKILL.md` | ツール説明書（HTML）の作り方 |
| `.claude/skills/tool-manual/scripts/build_manual.py` | md と JSON からツール説明書（手元用と公開用の HTML）を作る |
| `.claude/skills/design-detail/SKILL.md` | コードごとの詳細設計書の作り方（まだ作っていない） |
| `.claude/skills/design-detail/scripts/stale.py` | 詳細設計書がコードと合っているかを調べる |
| `.claude/skills/design-detail/assets/` | 詳細設計書のひな形 |
| `.claude/skills/skill-creator/` | スキルを作る・直すためのスキル（Anthropic 公式の複製） |
| `.claude/agents/minutes-reviewer.md` | 議事録を書き手とは別に点検するレビュー担当 |
| `.claude/agents/minutes-test-checker.md` | テスト項目の合否を判定するテスト担当 |

### 資料（`docs/`）

| パス | 役割 |
|---|---|
| `docs/ツール説明書_公開用.html` | 人が読む説明書の公開用（下の md から作る。手で直さない。課題と評価を入れた手元用は GitHub に上げない） |
| `docs/design/要件定義書.md` | ツール全体の要件（機能ごとの章） |
| `docs/design/テスト指示書.md` | 要件を確かめるテスト項目 |
| `docs/design/議事録作成ツール設計書.md` | ツール全体の構成・工程のつながり・使い方の流れ |
| `docs/design/会議パターン対応_要件定義書.md` | 会議パターン対応の要件（要件定義書へ移す途中） |
| `docs/design/会議パターン対応_テスト項目.md` | 会議パターン対応のテスト項目（テスト指示書へ移す途中） |
| `docs/design/開発サイクル記録.md` | 開発サイクルのどの工程まで終わったか |
| `docs/design/仕様書/公開用コピーへの書き出し.md` | 仕様書：公開用コピーへの書き出しと検査 |
| `docs/design/仕様書/会議データの保管と決定台帳.md` | 仕様書：議事録の保管場所と会議体 |
| `docs/design/仕様書/会議体の候補.md` | 仕様書：会議体の候補を出す仕組み |
| `docs/design/仕様書/決定台帳.md` | 仕様書：決定台帳の処理と約束の確かめ |
| `docs/design/仕様書/文字起こしの信頼度.md` | 仕様書：作られた文の見分けと抜けの補完の基準 |
| `docs/design/仕様書/声の登録と確認画面.md` | 仕様書：声の登録・照合と確認画面 |
| `docs/design/仕様書/話者分離のモデルの選択.md` | 仕様書：話者分離のモデルの切り替え |
| `docs/design/仕様書/処理の設定.md` | 仕様書：`setting.xlsx` の項目と固定値の一覧 |
| `docs/design/仕様書/議事録の根拠の結び付けと採点.md` | 仕様書：議事録の各行と根拠の発言の結び付けと採点 |
| `docs/design/仕様書/確認用ファイルの名前.md` | 仕様書：確認用ファイルの名前の付け方 |
| `docs/design/仕様書/処理の再開とエラーコード.md` | 仕様書：止まった処理の再開とエラーコード |
| `docs/design/仕様書/統合アプリケーション.md` | 仕様書：統合アプリケーションの画面 |
| `docs/design/仕様書/人が読む説明書.md` | 仕様書：手元用と公開用の説明書（HTML）の作り方 |
| `docs/design/仕様書/pushの前の確認スクリプト.md` | 仕様書：GitHub に上げる前の確認スクリプト |
| `docs/design/仕様書/READMEと設計書.md` | 仕様書：README と設計書の書き分けと、古くならないための確かめ |
| `docs/design/仕様書/コードの整理.md` | 仕様書：時刻の変換・議事録 md の読み分けなど、共通にまとめた処理 |
| `docs/design/仕様書/課題の書き方と共有.md` | 仕様書：課題の置き場所と共有、会議の中身を書かない書き方 |
| `docs/design/仕様書/閉じ忘れのIssueの確認.md` | 仕様書：マージの後に閉じ忘れの Issue の候補を出す確認 |
| `docs/design/仕様書/PRのレビューの段階.md` | 仕様書：軽い変更と人のレビューの PR の分け方と、軽い変更のマージまでの手順 |
| `docs/design/仕様書/会議のたびに確認して育てる仕組み.md` | 仕様書：用語集と人と声の台帳を、会議のたびに候補を確かめて育てる仕組み |
| `docs/issue/Issue一覧.xlsx` | 課題の一覧（課題の md から作る） |
| `docs/issue/issue_md/` | 課題の md（1件1ファイル。正本） |
| `docs/verification/議事録検証計画.md` | 議事録の検証の計画 |
| `docs/verification/テスト結果一覧.xlsx` | 評価の結果の一覧（結果の JSON から作る） |
| `docs/verification/results/` | 評価の結果（1回1ファイルの JSON。正本） |
| `docs/verification/reports/` | 評価の回ごとの報告 |
| `docs/verification/decision_ledger.als` | 決定台帳の約束の Alloy のモデル |
| `docs/verification/LedgerJudge.lean` | 決定台帳の約束の Lean の採点役 |
| `docs/verification/MinutesVerification.lean` | 議事録の検証の Lean のモデル |
| `docs/verification/` | ほかに、Issue ごとの比較・確認の結果（`Issue番号_内容_日付`） |

### そのほか

| パス | 役割 |
|---|---|
| `setting/setting.xlsx` | 処理のパラメータ（黄色の「設定値」の列だけを変える） |
| `MeetingMinutesFiles/` | 議事録の保管場所の外枠（説明・ひな形・サンプル） |
| `requirements-whisper.txt` | 文字起こしなど用の環境（`.venv`）のライブラリ |
| `requirements-diar.txt` | 話者分離 3.1 と区間検出用の環境（`.venv-diar`）のライブラリ |
| `requirements-diar4.txt` | 話者分離 4.x 用の環境（`.venv-diar4`）のライブラリ |
| `CLAUDE.md` | Claude Code が守る開発の決まり |
| `.github/workflows/checks.yml` | PR のたびに動く自動のチェック（テスト・Alloy・Lean） |
| `.github/pull_request_template.md` | PR の本文のひな形 |
| `.gitignore` | GitHub に上げないもの（録音・議事録・用語集・Python 環境など） |

## 守ること・注意

- **会議の音声・動画をクラウドサービスや外部 API に送らないでください。**
- `.claude/settings.json` は、親フォルダにある音声アップロード防止のフック（`../.claude/hooks/block-audio-upload.ps1`）を呼びます。このリポジトリだけを取り出して使う場合は、フックを用意するか、設定から外してください。
- ファイルは削除せず、片付けは移動で行います（`src/paths.py` の `move_into`）。
- 議事録は AI の下書きです。最終版にする前に、必ず人が確認してください。

## このリポジトリについて

- 社内の検証で作ったツールの公開用コピーです。会議のデータ（音声・文字起こし・議事録・用語集・ログ）は含みません。
- ドキュメント中の人名・社名・部署名は、記号（A、B…、当社、取引先P など）に置き換えています。
- 公開用コピーは `tools/export_public.py` で作ります（置き換え表は別に管理し、リポジトリには入れません）。

### GitHub への上げ方（作業フォルダからは push しない）

最初の1回だけ、作業フォルダで次を行います（`<作業フォルダ>` は自分の作業フォルダ）。

```powershell
# 公開用コピーを、作業フォルダの1つ上の GitHub_Repositories の下に作る
git clone https://github.com/kazuchiiba/meeting-minutes-tool.git ..\GitHub_Repositories\meeting-minutes-tool-public
# 公開用コピーに、push の直前の検査（pre-push フック）を入れる
.venv\Scripts\python tools\export_public.py --install-hook
# 作業フォルダが GitHub の clone なら、push 先を無効にする（誤って push しないため）
git remote set-url --push origin no_push
```

上げるたびに、作業フォルダで書き出して検査し、公開用コピーで commit・push します。

```powershell
.venv\Scripts\python tools\export_public.py --branch <作業ブランチ名>   # 書き出し → 検査（引っかかれば止まる）
cd ..\GitHub_Repositories\meeting-minutes-tool-public
git status                      # 変わったファイルを確かめる
git add <ファイル>               # 1つずつ指定する
git commit -m "<変更内容>"
git push -u origin <作業ブランチ名>   # push の直前にも同じ検査が走る
```

許可リストと検査の中身は `docs/design/仕様書/公開用コピーへの書き出し.md` にあります。
