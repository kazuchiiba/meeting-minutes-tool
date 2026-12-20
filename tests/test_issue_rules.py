"""課題の書き方と共有（要件定義書 15章、テスト指示書 15章）のテスト。"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import export_public as ep  # noqa: E402

ISSUE_DIR = ROOT / "docs" / "issue" / "issue_md"
SKILL = ROOT / ".claude" / "skills" / "issue"
RULE = "会議の中身"


def test_T_L01_issue_list_is_exported():
    names = [p.relative_to(ROOT) for p in sorted(ISSUE_DIR.glob("*.md"))]
    names.append(Path("docs/issue/Issue一覧.xlsx"))
    assert any(p.name.startswith("ISSUE-") for p in names)
    assert [p.as_posix() for p in names if not ep.allowed(p)] == []


def test_T_L03_rule_in_skill_template_and_readme():
    templates = [ISSUE_DIR / "_template.md", SKILL / "assets" / "_template.md"]
    for path in [SKILL / "SKILL.md", *templates, ISSUE_DIR / "README.md", SKILL / "assets" / "README.md"]:
        assert RULE in path.read_text(encoding="utf-8"), path
    first, second = (p.read_text(encoding="utf-8") for p in templates)
    assert first == second
    evidence = first.split("## 根拠", 1)[1].split("##", 1)[0]
    assert "を引用" not in evidence


def test_T_L04_meeting_field_has_no_topic():
    found = []
    for path in sorted(ISSUE_DIR.glob("ISSUE-*.md")):
        field = re.search(r"^\| 対象会議 \|(.*)\|\s*$", path.read_text(encoding="utf-8"), re.M)
        if field and re.search(r"\d{1,2}/\d{1,2} [^、（）()\s]+[（(]", field.group(1)):
            found.append(path.name)
    assert found == []


VERIFY = ROOT / "docs" / "verification"
TOPIC = re.compile(r"\d{8}_[^_/\\]+[（(]")


def test_T_L06_verification_names_have_no_topic():
    found = [p.relative_to(ROOT).as_posix() for p in VERIFY.rglob("*") if TOPIC.search(p.name)]
    for path in sorted((VERIFY / "results").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        meeting = data.get("会議", {})
        for value in (meeting.get("名前", ""), meeting.get("会議名", ""), data.get("議事録ファイル", "")):
            if TOPIC.search(value or ""):
                found.append(f"{path.name}：{value}")
    assert found == []
    assert RULE in (ROOT / ".claude" / "skills" / "verification" / "SKILL.md").read_text(encoding="utf-8")
