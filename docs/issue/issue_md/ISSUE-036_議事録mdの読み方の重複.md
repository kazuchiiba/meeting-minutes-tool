# ISSUE-036 議事録 md の欄と見出しの読み方が2か所にある

| 項目 | 内容 |
|---|---|
| 区分 | 論点 |
| 状態 | 未着手 |
| 起票日 | 2026/12/13 |
| 対象会議 | |
| 関連 | ISSUE-034、GitHub Issue #45・#19（リファクタリング）、src/check_coverage.py（split_meetings）、src/check_evidence.py（minutes_lines） |

## 何が起きているか・何が分からないか

議事録 md の欄（【会議要旨】など）・見出し・項目を読み分ける処理が、書式の点検（check_coverage.py）と根拠の結び付け（check_evidence.py）の2か所にある。書式が変わったとき（欄を足すなど）に片方だけ直すと、2つの点検で対象の行が食い違う。

## 根拠

push 前の見直し（/simplify）の指摘。今回の変更では、check_coverage.py が別の作業（GitHub Issue #37）で変更中のため、共通にしなかった。

## 選択肢

| 案 | 内容 | 良い点 | 懸念 |
|---|---|---|---|
| A | check_coverage.py に、行番号・欄・見出し・文を順に返す共通の読み方を1つ作り、両方から使う | 食い違いがなくなる | check_coverage.py の作り直しが要る |
| B | 今のまま | 手間がない | 書式の変更で食い違うおそれ |

## ソフトへの影響

案 A なら check_coverage.py と check_evidence.py の両方が変わる（動きは変えない）。GitHub Issue #37 の変更が入った後に、#19 の中で行う案。

## 決定内容
