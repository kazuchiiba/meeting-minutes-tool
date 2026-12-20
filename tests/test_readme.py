"""README のファイルの一覧と、設計書の対応表が古くなっていないかのテスト（テスト指示書 13章 T-K02〜T-K05。GitHub Issue #20）。

対象のファイルの決め方は、仕様書「README と設計書」の「README のファイルの一覧」の表。
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
DESIGN = ROOT / "docs" / "design" / "議事録作成ツール設計書.md"
SPECS = ROOT / "docs" / "design" / "仕様書"

# 1ファイル1行で README に載せるもの（仕様書「README のファイルの一覧」の表）
LISTED = ["src/*.py", "tools/*.py", "tests/test_*.py", "tests/conftest.py", "tests/meeting_patterns/run_tests.py",
          ".claude/skills/*/SKILL.md", ".claude/skills/*/scripts/*.py", ".claude/agents/*.md",
          "docs/design/*.md", "docs/design/仕様書/*.md"]
FOLDED = ".claude/skills/skill-creator/"  # この下は、フォルダの1行で載っているとみなす
CODE = re.compile(r"`([^`\s]+)`")
SPEC_LINK = re.compile(r"\]\(仕様書/([^)]+\.md)\)")


def listed(f: str) -> bool:
    """LISTED のどれかに、パスの段の数まで含めて当てはまるか（Path.match は右から合わせるため段の数も比べる）。"""
    return any(Path(f).match(g) and f.count("/") == g.count("/") for g in LISTED)


def tracked_files() -> list[str]:
    """git の管理下のファイル。git がなければ LISTED に当てはまるファイルをフォルダから集める。"""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        files = [f for f in out.decode("utf-8").split("\0") if f]
    except (OSError, subprocess.CalledProcessError):
        files = []
    return files or [p.relative_to(ROOT).as_posix() for g in LISTED for p in ROOT.glob(g) if p.is_file()]


def section(path: Path, heading: str) -> str:
    """見出し（## か ###）から、同じかより上の段の次の見出しまでを返す。見出しがなければ不合格にする。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"(#+) (.+)", line)
        if m and heading in m.group(2):
            level = len(m.group(1))
            end = next((j for j in range(i + 1, len(lines))
                        if (n := re.match(r"(#+) ", lines[j])) and len(n.group(1)) <= level), len(lines))
            return "\n".join(lines[i + 1:end])
    raise AssertionError(f"{path.name} に見出し「{heading}」がない")


def readme_paths() -> set[str]:
    """README のファイルの一覧の表の1列目のパス。"""
    paths = set()
    for line in section(README, "ファイルの一覧").splitlines():
        cells = line.split("|")
        if len(cells) > 2 and (m := CODE.fullmatch(cells[1].strip())):
            paths.add(m.group(1))
    return paths


def test_T_K02_対象のファイルがすべてREADMEに載っている():
    in_readme = readme_paths()
    want = {f for f in tracked_files() if listed(f) and not f.startswith(FOLDED)}
    missing = sorted(want - in_readme)
    assert not missing, f"README のファイルの一覧に載っていない：{missing}"


def test_T_K03_READMEの一覧のパスが実在する():
    gone = sorted(p for p in readme_paths() if not (ROOT / p).exists() or (p.endswith("/") and not (ROOT / p).is_dir()))
    assert not gone, f"README のファイルの一覧に、実在しないパスがある：{gone}"


def test_T_K04_設計書の対応表にsrcと仕様書がすべて載っている():
    table = section(DESIGN, "機能と資料の対応")
    written = set(re.findall(r"`(src/[^`]+\.py)`", table)) | {f"仕様書/{p}" for p in SPEC_LINK.findall(table)}
    actual = {f"src/{p.name}" for p in (ROOT / "src").glob("*.py")} | {f"仕様書/{p.name}" for p in SPECS.glob("*.md")}
    problems = [f"対応表にない：{p}" for p in sorted(actual - written)] + [f"実在しない：{p}" for p in sorted(written - actual)]
    assert not problems, f"設計書の「機能と資料の対応」が古い：{problems}"


def test_T_K05_設計書の仕様書へのリンクが切れていない():
    links = SPEC_LINK.findall(DESIGN.read_text(encoding="utf-8"))
    assert links, "設計書に仕様書へのリンクがない"
    gone = sorted({p for p in links if not (SPECS / p).exists()})
    assert not gone, f"設計書が実在しない仕様書を指している：{gone}"
