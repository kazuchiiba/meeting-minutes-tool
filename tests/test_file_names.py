"""確認用ファイルの名前のテスト（テスト指示書 T-F01〜T-F03。GitHub Issue #61）。

確認・比較・検証の資料は、名前の先頭に GitHub の Issue 番号（なければ PR 番号）を付ける（要件定義書 8章）。
private/ は GitHub に上げないので、ここでは docs/verification/ だけを調べる（private/ は T-F04 で Agent が見る）。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFICATION = ROOT / "docs" / "verification"

NAME = re.compile(r"^(?:Issue|PR)[0-9]+_(.+)_[0-9]{8}(?:\.[A-Za-z]+)?$")  # グループ1は内容
# 対象外（REQ-F04。理由は仕様書「確認用ファイルの名前」）
FIXED_NAMES = {"議事録検証計画.md", "テスト結果一覧.xlsx", "MinutesVerification.lean", "LedgerJudge.lean", "decision_ledger.als"}  # reports/・results/ はフォルダなので見ない
LEGACY = re.compile(r"^202611[0-9]{2}_")  # 2026/11 の、GitHub の Issue ができる前の比較（名前に人の記号が入り、公開版と作業フォルダで違うので日付で外す）
VAGUE = {"確認", "比較", "結果", "レポート"}
# docs/verification/ のファイルを指すリンクや書かれたパスを探す md
LINK_SOURCES = ["README.md", "CLAUDE.md", "docs/design/*.md", "docs/design/仕様書/*.md", "docs/issue/issue_md/*.md"]
LINK = re.compile(r"(?:docs/|\.\./)verification/([^\s`)\]|、，,（）*<{]+?\.(?:md|html|xlsx|json|lean|als))")


def targets() -> list[str]:
    return sorted(p.name for p in VERIFICATION.iterdir()
                  if p.is_file() and p.name not in FIXED_NAMES and not LEGACY.match(p.name))


def test_T_F01_確認用ファイルの名前に番号と日付がある():
    bad = [n for n in targets() if not NAME.match(n)]
    assert not bad, f"Issue番号_内容_日付 の形になっていない: {bad}"


def test_T_F02_シャープと内容の分からない名前がない():
    bad = [n for n in targets() if "#" in n or ((m := NAME.match(n)) and m.group(1) in VAGUE)]
    assert not bad, f"「#」か、何の確認か分からない名前: {bad}"


def test_T_F03_確認用ファイルへのリンクが切れていない():
    missing = []
    for md in (m for pattern in LINK_SOURCES for m in ROOT.glob(pattern)):
        for target in LINK.findall(md.read_text(encoding="utf-8")):
            if not (VERIFICATION / target).exists():
                missing.append(f"{md.relative_to(ROOT)} → verification/{target}")
    assert not missing, f"実在しないファイルを指している: {missing}"
