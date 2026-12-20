"""人が読む説明書（手元用・公開用）のテスト（テスト指示書 T-J01〜T-J05・T-J07。GitHub Issue #18）。

架空の md を一時フォルダに置いて説明書を作り、手元用と公開用に入る章を確かめる。
"""

import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip("markdown")

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_manual", ROOT / ".claude/skills/tool-manual/scripts/build_manual.py")
bm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bm)

ISSUE_TITLE = "架空の課題の題名"
REPORT_TEXT = "架空の評価の報告の文"


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def manuals(tmp_path, monkeypatch):
    """架空の docs から説明書を作り、（手元用, 公開用）の中身を返す。"""
    docs = tmp_path / "docs"
    write(docs, "design/要件定義書.md", "# 要件\n\n関連：[ISSUE-001](../issue/issue_md/ISSUE-001_架空.md)、[評価](#verification)\n")
    write(docs, "design/仕様書/架空の機能.md", "# 仕様書：架空の機能\n\n中身\n")
    write(docs, "design/テスト指示書.md", "# テスト\n\n| ID |\n|---|\n| T-X01 |\n")
    write(docs, "design/会議パターン対応_要件定義書.md", "# 会議パターン\n")
    write(docs, "design/会議パターン対応_テスト項目.md", "# 会議パターンのテスト\n")
    write(docs, "design/議事録作成ツール設計書.md", "# 設計書\n")
    write(docs, "issue/issue_md/ISSUE-001_架空.md", f"# ISSUE-001 {ISSUE_TITLE}\n\n| 項目 | 内容 |\n|---|---|\n| 区分 | 論点 |\n| 状態 | 検討中 |\n")
    write(docs, "verification/results/run1.json", json.dumps({"run_id": "run1"}))
    write(docs, "verification/reports/run1.md", f"# run1\n\n{REPORT_TEXT}\n")
    monkeypatch.setattr(bm, "ROOT", tmp_path)
    monkeypatch.setattr(bm, "DOCS", docs)
    bm.main()
    return docs / bm.OUT_NAME, docs / bm.OUT_PUBLIC_NAME


def test_T_J01_one_run_makes_both(manuals):
    full, public = manuals
    assert full.exists() and public.exists()


def test_T_J02_full_has_every_section(manuals):
    text = manuals[0].read_text(encoding="utf-8")
    for anchor in ("overview", "requirements", "spec", "tests", "patterns", "patterns-tests", "design", "detail", "verification", "issue"):
        assert f'<section id="{anchor}">' in text
    assert ISSUE_TITLE in text and REPORT_TEXT in text


def test_T_J03_public_leaves_out_issues_and_verification(manuals):
    text = manuals[1].read_text(encoding="utf-8")
    for anchor in ("overview", "requirements", "spec", "tests", "patterns", "patterns-tests", "design", "detail"):
        assert f'<section id="{anchor}">' in text
    assert '<section id="verification">' not in text and '<section id="issue">' not in text
    assert ISSUE_TITLE not in text and REPORT_TEXT not in text
    assert "Issue（全体）" not in text and "テスト結果<b>" not in text


def test_T_J04_public_has_no_links_to_left_out_sections(manuals):
    full, public = (p.read_text(encoding="utf-8") for p in manuals)
    assert 'href="#issue-001"' in full and 'href="#verification"' in full
    for target in ('href="#issue', 'href="#verification', 'href="#report-', 'href="#verif-'):
        assert target not in public
    assert "関連：ISSUE-001、評価" in public  # リンクの文字は残る


def test_T_J07_no_outside_resources(manuals):
    for p in manuals:
        text = p.read_text(encoding="utf-8")
        for bad in ("<script src=", "<link ", "http://", "https://"):
            assert bad not in text, (p.name, bad)
