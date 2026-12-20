"""PR のレビューの段階（要件定義書 18章、テスト指示書 18章）のテスト。"""
from pathlib import Path

from test_readme import section

ROOT = Path(__file__).resolve().parent.parent


def test_T_Z01_template_and_rule_have_review_level():
    level = section(ROOT / ".github" / "pull_request_template.md", "レビューの段階")
    for word in ["軽い変更", "人のレビュー", "理由"]:
        assert word in level, word
    assert "軽い変更" in section(ROOT / "CLAUDE.md", "PR のレビューの段階")


def test_T_Z07_changing_scope_needs_human_review():
    rule = section(ROOT / "CLAUDE.md", "PR のレビューの段階")
    lines = [line for line in rule.splitlines() if "軽い変更の範囲を" in line]
    assert lines and all("ルールの変更" in line and "人のレビュー" in line for line in lines)
