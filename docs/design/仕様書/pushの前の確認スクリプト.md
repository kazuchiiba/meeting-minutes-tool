# 仕様書：push の前の確認スクリプト

- 満たす要件：REQ-Q01〜Q09（[要件定義書](../要件定義書.md) 12章）
- 対象：`tools/check.py`（新規）、`.claude/skills/tool-manual/scripts/build_manual.py`（書き出し先を指定できるようにした）、`requirements-whisper.txt`・`.github/workflows/checks.yml`（ruff・vulture を入れる）、`CLAUDE.md`「push 前の見直し」
- テスト：T-Q01〜T-Q09（[テスト指示書](../テスト指示書.md) 12章）

## 使い方

```powershell
.venv\Scripts\python tools\check.py                 # 全部
.venv\Scripts\python tools\check.py --list          # 項目の一覧
.venv\Scripts\python tools\check.py --only 説明書   # 名前にこの語を含む項目だけ
```

出力：項目ごとに「合格／不合格／確かめられない」と、その下に理由の行。最後に1行のまとめ。1つでも不合格なら終了コード 1、確かめられない項目だけなら 0。

## 項目と確かめ方

| 順 | 項目 | 確かめ方 | 確かめられないとき |
|---|---|---|---|
| 1 | 手元が最新か | `git fetch origin main` のあと、取り込んだ main の commit が `HEAD` の祖先か（`git merge-base --is-ancestor`） | GitHub につながらない、origin がない |
| 2 | 書き方（ruff） | 変えた py に `ruff check --select E4,E7,E9,F` | — |
| 3 | 使われていないコード（vulture） | `vulture src tools tests --ignore-names do_GET,do_POST,log_message` の結果のうち、変えた src・tools の py の行。「unused attribute」は見ない | — |
| 4 | テスト（pytest） | `python -m pytest -q tests`。設定値の直書きの検査（`tests/test_settings.py`）もここで流れる | — |
| 5 | テスト（会議パターン） | `python tests/meeting_patterns/run_tests.py` | — |
| 6 | 要件とテストの対応 | 要件定義書・テスト指示書・`tests/**/*.py` を読む（下の「対応の見方」） | — |
| 7 | 実名と公開してよいか | 一時フォルダに `export_public.export` で書き出し、`export_public.check` をかける | 置き換え表（`private/公開用の置き換え表.tsv`）がない |
| 8 | 説明書 | `build_manual.main(一時フォルダ)` で作り直し、`<div class="gen">`（作った日時）を除いて docs の2つと比べる | — |

「変えた py」は、取り込んだ main と今の作業フォルダの差（`git diff --name-only --diff-filter=d <main>`）と、git にまだ入れていないファイル（`git ls-files --others --exclude-standard`）のうち、`.py` で、今あるもの。main を取り込めなかったときは `HEAD` との差にする。

## 対応の見方（項目6）

- 要件：要件定義書の表の1列目にある `REQ-` の ID。
- テスト項目：テスト指示書の表で、1列目が `T-` の行。2列目の REQ-ID は、「REQ-M13〜M16・E09」のような続けた書き方を1つずつに開く。
- テストコード：`tests` の下の `def test_…` の名前に入っている `T_X00`（1つの関数に複数あってもよい）。
- 仕様書：要件定義書の `## 番号.` の章の中に `(仕様書/<名前>.md)` のリンクがあり、`docs/design/仕様書/<名前>.md` があること。
- 抜けていてよいもの：`KNOWN_GAPS`（ID と理由）。理由を書いてから足し、直したら消す。今は、未実装の画面（REQ-U09〜U11・U13・U14・U19）と、録音の範囲の中だけの処理（REQ-U28）、決定台帳の書き出し（T-M11〜M15・M18〜M20、GitHub Issue #5）、会議情報の残りの項目（T-M21〜M23）、テストコードがない理由が分からないもの（T-M24・T-M29・T-N03。ISSUE-057）。

## 設定と既定値（コードの中）

| 名前 | 値 | 理由 |
|---|---|---|
| `RUFF_SELECT` | `E4,E7,E9,F` | 文法の誤りと、使っていない import・変数。ruff の昔の既定と同じ |
| `VULTURE_IGNORE` | `do_GET,do_POST,log_message` | 画面の要求を受ける関数で、外から呼ばれる |
| `KNOWN_GAPS` | 上のとおり | `tests/test_settings.py` の固定値の一覧に、理由を書いてある |
