"""push の前の確認スクリプトのテスト（テスト指示書 T-Q01〜T-Q08。GitHub Issue #18）。

git のリポジトリ・py・md は一時フォルダに作る。確認スクリプトの中のテストの項目（pytest）は、
テストの中でテストを流さないよう、小さなコマンドで確かめる。
"""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check", ROOT / "tools" / "check.py")
ck = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ck)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    """main の commit を1つ持つ git の見立て。(フォルダ, main の commit) を返す。"""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "test")
    write(root, "src/old.py", "import os\n\n\ndef old_unused():\n    return 1\n")  # 変えていない py（同じ誤りがある）
    write(root, "tools/.keep", "")
    write(root, "tests/.keep", "")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "main")
    return root, git(root, "rev-parse", "HEAD")


def test_T_Q01_items_in_order_and_only():
    names = [n for n, _ in ck.checks()]
    assert names == ck.NAMES == ["手元が最新か", "書き方（ruff）", "使われていないコード（vulture）", "テスト（pytest）",
                     "テスト（会議パターン）", "要件とテストの対応", "実名と公開してよいか", "説明書"]
    assert [n for n, _ in ck.select(ck.checks(), ["説明書", "ruff"])] == ["書き方（ruff）", "説明書"]
    assert len(ck.select(ck.checks(), None)) == 8


def test_T_Q02_latest_main(repo):
    root, main = repo
    git(root, "checkout", "-q", "-b", "work")
    write(root, "a.md", "x\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "work")
    assert ck.check_latest(main, root).status == ck.PASS
    git(root, "checkout", "-q", "main")
    write(root, "b.md", "y\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "newer main")
    newer = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "work")
    assert ck.check_latest(newer, root).status == ck.FAIL
    assert ck.check_latest(None, root).status == ck.SKIP


@pytest.mark.skipif(not (ck.installed("ruff") and ck.installed("vulture")), reason="ruff・vulture が入っていない")
def test_T_Q03_only_changed_py_are_checked(repo):
    root, main = repo
    assert ck.changed_py(main, root) == []
    assert ck.check_ruff([], root).status == ck.PASS
    assert ck.check_vulture([], root).status == ck.PASS
    write(root, "src/new.py", "import sys\n\n\ndef new_unused():\n    return 2\n\n\ndef style(ws):\n    ws.freeze_panes = 'A2'\n")
    files = ck.changed_py(main, root)
    assert files == ["src/new.py"]
    ruff = ck.check_ruff(files, root)
    assert ruff.status == ck.FAIL and any("new.py" in line for line in ruff.lines)
    assert not any("old.py" in line for line in ruff.lines)
    vulture = ck.check_vulture(files, root)
    assert vulture.status == ck.FAIL
    assert any("new_unused" in line for line in vulture.lines)
    assert not any("old_unused" in line or "freeze_panes" in line for line in vulture.lines)


def test_T_Q04_commands():
    assert ck.check_command("-c", "print('ok')").status == ck.PASS
    bad = ck.check_command("-c", "import sys; print('1 failed'); sys.exit(1)")
    assert bad.status == ck.FAIL and bad.lines[-1] == "1 failed"


REQUIREMENTS = """# 要件
## 1. 架空の機能
仕様書：[架空](仕様書/架空.md)

| ID | 要件 | 変更日 |
|---|---|---|
| REQ-Z01 | あ | 2026/12/20 |
| REQ-Z02 | い | 2026/12/20 |
| REQ-Z03 | う | 2026/12/20 |
| REQ-Z04 | え | 2026/12/20 |
| REQ-Z05 | お | 2026/12/20 |

## 2. 仕様書のない機能

| REQ-Y01 | か | 2026/12/20 |

## 3. ない仕様書を指す機能
仕様書：[なし](仕様書/ない.md)

| REQ-Y02 | き | 2026/12/20 |
"""
TESTS = """| ID | 要件 | 種類 | 確かめ方 | 合格の条件 |
|---|---|---|---|---|
| T-Z01 | REQ-Z01〜Z03・Y01 | 自動 | a | b |
| T-Z02 | REQ-Y02 | 自動 | a | b |
| T-Z03 | REQ-Z05 | 人 | a | b |
"""
CODE = "def test_T_Z01_and_T_Z09_x():\n    pass\n"


def test_T_Q05_mapping():
    found = ck.mapping_problems(REQUIREMENTS, TESTS, CODE, {"架空"}, known={"REQ-Z05": "理由", "T-Z09": "理由"})
    assert "REQ-Z04：テスト項目がない" in found
    assert not any(f.startswith(("REQ-Z01", "REQ-Z02", "REQ-Z03", "REQ-Y01：")) for f in found)  # 続けた書き方も開く
    assert any(f.startswith("T-Z02：「自動」なのにテストコード") for f in found)
    assert not any(f.startswith("T-Z03") for f in found)  # 人の項目にはコードは要らない
    assert any("2章（仕様書のない機能）：仕様書へのリンクがない" in f for f in found)
    assert "要件定義書 3章：仕様書「ない」がない" in found
    assert "REQ-Z05：抜けていなくなった。check.py の KNOWN_GAPS から消す" in found  # T-Z03 で確かめている
    assert "T-Z09：抜けていなくなった。check.py の KNOWN_GAPS から消す" in found


def test_T_Q05_current_documents_pass():
    assert ck.check_mapping().status == ck.PASS, ck.check_mapping().lines


def test_T_Q06_public_check(tmp_path):
    assert ck.check_public(table_path=tmp_path / "ない.tsv").status == ck.SKIP
    table = tmp_path / "table.tsv"
    table.write_text("# 架空\n架空の固有名詞ゼット\tAさん\tplain\n", encoding="utf-8")
    before = git(ROOT, "status", "--porcelain")
    result = ck.check_public(table_path=table)
    assert result.status == ck.PASS, result.lines
    assert git(ROOT, "status", "--porcelain") == before  # 手元のファイルは変わらない


def test_T_Q07_manual_freshness(tmp_path):
    bm = ck.load("build_manual", ROOT / ".claude/skills/tool-manual/scripts/build_manual.py")
    fresh = '<nav><div class="gen">2026/12/20 10:00 生成</div></nav><p>中身</p>'
    same = tmp_path / "same.html"
    same.write_text('<nav><div class="gen">2026/12/19 09:00 生成</div></nav><p>中身</p>', encoding="utf-8")
    old = tmp_path / "old.html"
    old.write_text('<nav><div class="gen">2026/12/20 10:00 生成</div></nav><p>古い中身</p>', encoding="utf-8")
    assert ck.same_manual(same, fresh, bm.without_generated)
    assert not ck.same_manual(old, fresh, bm.without_generated)
    assert not ck.same_manual(tmp_path / "ない.html", fresh, bm.without_generated)


def test_T_Q08_summary():
    text, code = ck.summary([ck.Result(ck.PASS), ck.Result(ck.SKIP, ["理由"])])
    assert code == 0 and "確かめられない項目 1 件" in text
    text, code = ck.summary([ck.Result(ck.FAIL), ck.Result(ck.SKIP)])
    assert code == 1 and "1 項目が不合格" in text
