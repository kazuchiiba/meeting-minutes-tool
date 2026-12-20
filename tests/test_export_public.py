"""公開用コピーへの書き出しと検査のテスト（テスト指示書 T-E01〜T-E09。GitHub Issue #17）。

実名の代わりに架空の語（「山田太郎」「架空商事」）を置き換え表に入れて確かめる。
"""

import importlib.util
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("export_public", Path(__file__).resolve().parents[1] / "tools" / "export_public.py")
ep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ep)

TABLE = "# 架空の置き換え表\n山田太郎\tAさん\tplain\n架空商事\t取引先X\tplain\nYMD\tsysZ\tascii\n"
M4A_HEAD = b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00"


@pytest.fixture
def table(tmp_path):
    p = tmp_path / "table.tsv"
    p.write_text(TABLE, encoding="utf-8")
    return ep.load_table(p)


def write(root: Path, rel: str, data: str | bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        p.write_bytes(data)
    else:
        p.write_text(data, encoding="utf-8")
    return p


def make_docx(path: Path, body: str, creator: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:t>{body}</w:t></w:document>")
        z.writestr("docProps/core.xml", f"<cp:coreProperties><dc:creator>{creator}</dc:creator></cp:coreProperties>")


@pytest.fixture
def work(tmp_path):
    """作業フォルダの見立て：上げてよいファイルと、上げてはいけないファイルを混ぜる。"""
    root = tmp_path / "work"
    write(root, "src/a.py", "# 山田太郎の指示\nprint('ok')\n")
    write(root, "README.md", "架空商事 向けのツール。YMD と YMDX\n")
    write(root, "docs/design/要件定義書.md", "# 要件\n")
    write(root, "docs/design/議事録作成用の用語集.xlsx", b"PK\x03\x04dummy")
    write(root, "docs/説明資料.pptx", b"PK\x03\x04dummy")
    write(root, "docs/別の一覧.xlsx", b"PK\x03\x04dummy")  # 許可していない Excel
    write(root, "input/会議.m4a", M4A_HEAD)
    write(root, "logs/run.log", "山田太郎\n")
    write(root, "private/公開用の置き換え表.tsv", TABLE)
    write(root, "transcripts/x/x.txt", "山田太郎\n")
    write(root, "src/__pycache__/a.cpython-313.pyc", b"\x00")
    write(root, "notes.txt", "メモ\n")
    write(root, ".github/pull_request_template.md", "## なぜ変えたか（目的）\n")  # PR のひな形（#50）
    write(root, ".github/workflows/x.yml", "on: push\n")  # .github のほかのファイルは許可しない
    write(root, ".github/workflows/checks.yml", "on: pull_request\n")  # CI は許可する（#49・#29）
    write(root, "docs/verification/m.als", "sig A {}\n")  # Alloy のモデル（#29）
    make_docx(root / ".claude/skills/minutes/assets/t.docx", "架空商事の議事録", "山田太郎")
    dest = tmp_path / "GitHub_Repositories" / "repo-public"
    dest.mkdir(parents=True)
    return root, dest


def test_T_E01_only_allowlisted_files_are_exported(work, table):
    root, dest = work
    ep.export(root, dest, table)
    got = sorted(p.relative_to(dest).as_posix() for p in ep.tree_files(dest))
    assert got == [".claude/skills/minutes/assets/t.docx", ".github/pull_request_template.md", ".github/workflows/checks.yml",
                   "README.md", "docs/design/要件定義書.md", "docs/verification/m.als", "src/a.py"]


def test_T_E02_names_are_replaced_in_text_and_office(work, table):
    root, dest = work
    ep.export(root, dest, table)
    assert (dest / "src/a.py").read_text(encoding="utf-8").startswith("# Aさんの指示")
    assert (dest / "README.md").read_text(encoding="utf-8") == "取引先X 向けのツール。sysZ と YMDX\n"  # ascii は語の境目だけ
    docx = ep.read_text(dest / ".claude/skills/minutes/assets/t.docx")
    assert "取引先X" in docx and "山田太郎" not in docx and "<dc:creator></dc:creator>" in docx
    assert ep.check(dest, table) == []


def test_T_E03_media_is_blocked_even_if_renamed(work, table):
    _, dest = work
    write(dest, "docs/memo.md", M4A_HEAD)  # 拡張子を変えた録音
    write(dest, "src/voice.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ")
    write(dest, "docs/rec.md", b"\x00\x01\x02\xfe\xff")  # 印のない形式の録音などを md にしたもの
    problems = ep.check(dest, table)
    assert any(p.startswith("docs/rec.md：中身を文字として読めない") for p in problems)
    assert any(p.startswith("docs/memo.md：音声・動画") for p in problems)
    assert any(p.startswith("src/voice.wav：音声・動画") for p in problems)


def test_T_E04_large_file_is_blocked(work, table):
    _, dest = work
    write(dest, "docs/big.json", "0" * (ep.MAX_BYTES + 1))
    assert any("big.json：5MB を超える" in p for p in ep.check(dest, table))


def test_T_E05_private_folders_and_unlisted_files_are_blocked(work, table):
    _, dest = work
    write(dest, "logs/run.log", "x\n")
    write(dest, "output_MeetingMinutes/a/a.md", "x\n")
    write(dest, "docs/説明資料.pptx", b"PK\x03\x04")
    problems = ep.check(dest, table)
    assert any(p.startswith("logs/run.log：上げないフォルダ") for p in problems)
    assert any(p.startswith("output_MeetingMinutes/a/a.md：上げないフォルダ") for p in problems)
    assert any(p.startswith("docs/説明資料.pptx：許可リストにない") for p in problems)


def test_T_E06_names_and_mail_left_in_copy_are_blocked(work, table):
    _, dest = work
    mail = "someone" + "@" + "example.org"  # このファイル自体が検査に引っかからないよう、組み立てる
    write(dest, "docs/山田太郎.md", f"連絡先 {mail}\n")
    make_docx(dest / ".claude/skills/x/t.docx", "本文", "架空商事")
    problems = ep.check(dest, table)
    assert any("docs/山田太郎.md：置き換え表の語「山田太郎」" in p for p in problems)  # ファイル名
    assert any(f"メールアドレス {mail}" in p for p in problems)
    assert any("t.docx：置き換え表の語「架空商事」" in p for p in problems)  # 作成者情報


def test_T_E07_files_only_in_previous_copy_are_moved_not_deleted(work, table):
    root, dest = work
    old = write(dest, "src/old.py", "print('old')\n")
    _, moved = ep.export(root, dest, table)
    assert moved == 1 and not old.exists()
    assert len(list((dest.parent / "_stale" / dest.name).rglob("old.py"))) == 1


git = ep.git


def test_T_E08_branch_is_made_from_latest_main(tmp_path):
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(seed))
    git(seed, "config", "user.name", "t")
    git(seed, "config", "user.email", "t@example.com")
    write(seed, "README.md", "v1\n")
    git(seed, "add", "README.md")
    git(seed, "commit", "-q", "-m", "v1")
    git(seed, "push", "-q", "origin", "HEAD:main")
    dest = tmp_path / "public"
    git(tmp_path, "clone", "-q", str(origin), str(dest))
    git(seed, "commit", "-q", "--allow-empty", "-m", "v2")
    git(seed, "push", "-q", "origin", "HEAD:main")  # 公開用コピーより GitHub の main が新しい

    ep.prepare_branch(dest, "feature/x")
    assert git(dest, "branch", "--show-current") == "feature/x"
    assert git(dest, "rev-parse", "HEAD") == git(seed, "rev-parse", "HEAD")
    git(dest, "config", "user.name", "t")
    git(dest, "config", "user.email", "t@example.com")
    git(dest, "commit", "-q", "--allow-empty", "-m", "on branch")
    git(seed, "commit", "-q", "--allow-empty", "-m", "v3")
    git(seed, "push", "-q", "origin", "HEAD:main")
    ep.prepare_branch(dest, "feature/x")  # 2回目：ブランチの commit を残したまま、新しい main を取り込む
    log = git(dest, "log", "--format=%s")
    assert "on branch" in log and "v3" in log
    write(dest, "README.md", "changed\n")  # commit していない変更があれば止める
    with pytest.raises(SystemExit):
        ep.prepare_branch(dest, "feature/x")


def test_T_E09_pre_push_hook_runs_the_check(tmp_path):
    dest = tmp_path / "public"
    git(tmp_path, "init", "-q", str(dest))
    hook = ep.install_hook(dest)
    text = hook.read_text(encoding="utf-8")
    assert hook.name == "pre-push" and "--check" in text and "git status --porcelain" in text
    assert dest.resolve().as_posix() in text


def test_T_J05_local_manual_is_not_exported_and_is_blocked(work, table):
    root, dest = work
    write(root, "docs/ツール説明書.html", "<p>手元用</p>\n")
    write(root, "docs/ツール説明書_公開用.html", "<p>公開用</p>\n")
    ep.export(root, dest, table)
    assert not (dest / "docs/ツール説明書.html").exists()
    assert (dest / "docs/ツール説明書_公開用.html").exists()
    write(dest, "docs/ツール説明書.html", "<p>手元用</p>\n")
    assert "docs/ツール説明書.html：手元用の説明書（GitHub に上げない）" in ep.check(dest, table)
    gitignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "docs/ツール説明書.html" in gitignore
