"""GitHub に上げる公開用コピーを作り、録音・実名などが入っていないかを検査する（GitHub Issue #17）。

作業フォルダからは push しない。許可リストにあるファイルだけを公開用コピーに書き出し、
private/公開用の置き換え表.tsv の語（実名・社名・部署名）を置き換えてから、公開用コピーで commit・push する。
手元のファイルは変えない。

公開用コピー（既定）：作業フォルダの1つ上の GitHub_Repositories/meeting-minutes-tool-public/
（GitHub のリポジトリを clone したもの。最初の1回は README の手順で clone する）

使い方（プロジェクトルートで）:
    .venv/Scripts/python tools/export_public.py --branch <作業ブランチ名>   書き出して検査する
    .venv/Scripts/python tools/export_public.py --check                    検査だけ行う（pre-push フックからも呼ぶ）
    .venv/Scripts/python tools/export_public.py --install-hook             公開用コピーに pre-push フックを入れる

- 書き出しの前に、公開用コピーで GitHub の main を取り込み、作業ブランチに切り替える（なければ main から作る）。
- 置き換えは、文章・ファイル名・フォルダ名・Excel のセルとリンク先・Word/PowerPoint の本文（XML）・作成者情報に行う。
- 前回の書き出しにあって今回は作られないファイルは、消さずに GitHub_Repositories/_stale/<リポジトリ名>/<日時>/ へ移す。
- 検査で1件でも引っかかれば、終了コード 1 で止める。
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from archive import ARCHIVE, FRAME  # noqa: E402
from paths import move_into  # noqa: E402
from setting import PRIVATE, publish_max_bytes  # noqa: E402

REPO = "meeting-minutes-tool"
DEST = ROOT.parent / "GitHub_Repositories" / f"{REPO}-public"
TABLE = ROOT / "private" / "公開用の置き換え表.tsv"
MAX_BYTES = publish_max_bytes()  # setting.xlsx の publish_max_mb。5MB より大きくはできない（REQ-V13）

# 許可リスト：書き出すのはここに当てはまるファイルだけ（GitHub Issue #17）
ALLOW_FILES = {"README.md", "CLAUDE.md", ".gitignore", "requirements-diar.txt", "requirements-diar4.txt",
               "requirements-whisper.txt",
               "setting/setting.xlsx", ".claude/settings.json", ".github/pull_request_template.md",
               ".github/workflows/checks.yml",  # CI（GitHub Issue #49・#29）
               "docs/issue/Issue一覧.xlsx", "docs/verification/テスト結果一覧.xlsx"}  # Excel は1つずつ許可する
ALLOW_DIRS = {  # フォルダ（その下すべて）: 許可する拡張子
    "src": {".py"},
    "tools": {".py"},
    "tests": {".py", ".md", ".json"},
    "docs": {".md", ".html", ".json", ".lean", ".als"},
    ".claude/agents": {".md"},
    ".claude/skills": {".md", ".py", ".txt", ".docx", ".html", ".json"},
}
# 議事録の保管場所：外枠（FRAME）のファイルだけを名前で許可し、ほかは拡張子に関係なく上げない（REQ-M09）
ARCHIVE_DIR = ARCHIVE.name
ARCHIVE_FRAME = {f"{ARCHIVE_DIR}/{f}" for f in FRAME}
# 許可リストに当てはまっても上げないもの
DENY_NAMES = [r"^~\$"]  # Office の一時ファイル
# 許可リストに当てはまっても上げないファイルと、検査で止めるときの理由
DENY_FILES = {"docs/ツール説明書.html": "手元用の説明書（GitHub に上げない）"}  # 課題一覧と評価を含む。上げるのは公開用だけ（REQ-J05）
# 中にあれば必ず止めるフォルダ
BLOCK_DIRS = {"input", "output_MeetingMinutes", "transcripts", "logs", "private", "publish",
              ".venv", ".venv-diar", ".venv-diar4", "__pycache__"}
MEDIA_EXT = {".m4a", ".mp3", ".wav", ".mp4", ".aac", ".flac", ".ogg", ".webm", ".mov", ".wma", ".mkv", ".avi"}
TEXT_EXT = {".md", ".py", ".json", ".html", ".lean", ".als", ".yml", ".txt", ".gitignore", ".csv"}
OFFICE_EXT = {".xlsx", ".docx", ".pptx"}
MAIL_OK = ("@anthropic.com", "@users.noreply.github.com", "@example.com")

BOUNDARY = {"plain": ("", ""),
            "kanji1": (r"(?<![一-龥々])", r"(?![一-龥々])"),
            "kana": (r"(?<![ァ-ヶー])", r"(?![ァ-ヶー])"),
            "ascii": (r"(?<![A-Za-z])", r"(?![A-Za-z])")}


def load_table(path: Path = TABLE) -> list[tuple[re.Pattern, str, str]]:
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        word, repl, kind = line.split("\t")
        before, after = BOUNDARY[kind]
        rows.append((re.compile(before + re.escape(word) + after), repl, word))
    return sorted(rows, key=lambda r: -len(r[2]))  # 長い語から（「A」を「J」より先に）


def anonymize(text: str, table) -> str:
    for pattern, repl, _ in table:
        text = pattern.sub(repl, text)
    return text


def allowed(rel: Path) -> bool:
    """許可リストに当てはまるか（rel はプロジェクトルートからの相対パス）。"""
    posix = rel.as_posix()
    if (any(p in BLOCK_DIRS for p in rel.parts) or any(re.search(p, rel.name) for p in DENY_NAMES)
            or posix in DENY_FILES):
        return False
    if rel.parts[0] == ARCHIVE_DIR:
        return posix in ARCHIVE_FRAME
    if posix in ALLOW_FILES:
        return True
    return any(posix.startswith(d + "/") and rel.suffix.lower() in ext for d, ext in ALLOW_DIRS.items())


def is_media(path: Path) -> bool:
    """拡張子か、ファイルの先頭の印（拡張子を変えてあっても）で、音声・動画かを判定する。"""
    if path.suffix.lower() in MEDIA_EXT:
        return True
    with path.open("rb") as f:
        head = f.read(12)
    return (head[4:8] == b"ftyp"  # m4a・mp4・mov
            or head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")  # mp3
            or (head[:4] == b"RIFF" and head[8:12] in (b"WAVE", b"AVI "))
            or head[:4] in (b"fLaC", b"OggS", b"\x1a\x45\xdf\xa3")  # flac・ogg・webm/mkv
            or head[:2] in (b"\xff\xf1", b"\xff\xf9"))  # aac


def is_text(path: Path) -> bool:
    return path.suffix.lower() in TEXT_EXT or path.name.startswith(".")


def read_text(path: Path) -> str:
    """検査用に中身を文字で読む。Word・Excel・PowerPoint は中の XML（作成者情報を含む）を読む。
    文字のファイルは UTF-8 として読めなければ（NUL を含むものも）ValueError にする（中身を検査できないため）。"""
    if path.suffix.lower() in OFFICE_EXT:
        with zipfile.ZipFile(path) as z:
            return " ".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.endswith((".xml", ".rels")))
    if is_text(path):
        text = path.read_bytes().decode("utf-8")  # 読めなければ UnicodeDecodeError（ValueError の一種）
        if "\x00" in text:
            raise ValueError("NUL を含む")
        return text
    return ""


def tree_files(folder: Path) -> list[Path]:
    """folder の下のファイル（.git の中には入らない）。"""
    found = []
    for here, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".git"]
        found += [Path(here) / f for f in files]
    return sorted(found)


def check(dest: Path, table) -> list[str]:
    """公開用コピーを検査し、引っかかったものを返す（空なら合格）。"""
    problems = []
    for f in tree_files(dest):
        rel = f.relative_to(dest)
        name = rel.as_posix()  # OS によらず「/」区切りで表示する
        if any(p in BLOCK_DIRS for p in rel.parts):
            problems.append(f"{name}：上げないフォルダのファイル")
        elif name in DENY_FILES:
            problems.append(f"{name}：{DENY_FILES[name]}")
        elif rel.parts[0] == ARCHIVE_DIR and name not in ARCHIVE_FRAME:
            problems.append(f"{name}：保管場所の中身（外枠以外は GitHub に上げない）")
        elif not allowed(rel):
            problems.append(f"{name}：許可リストにないファイル")
        if is_media(f):
            problems.append(f"{name}：音声・動画のファイル")
            continue  # 中身は読まない
        if (size := f.stat().st_size) > MAX_BYTES:
            problems.append(f"{name}：{MAX_BYTES / 1024 / 1024:g}MB を超える（{size:,} バイト）")
            continue  # 中身は読まない
        try:
            text = f"{name}\n{read_text(f)}"
        except (zipfile.BadZipFile, ValueError):
            problems.append(f"{name}：中身を文字として読めない（Office として開けない、または UTF-8 でない）。中身を検査できない")
            continue
        problems += [f"{name}：置き換え表の語「{word}」{len(hits)}件"
                     for pattern, _, word in table if (hits := pattern.findall(text))]
        problems += [f"{name}：メールアドレス {m}"
                     for m in sorted(set(re.findall(r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.]+", text))) if not m.endswith(MAIL_OK)]
    return problems


def write_xlsx(src: Path, dst: Path, table) -> None:
    from openpyxl import load_workbook

    wb = load_workbook(src)
    for ws in wb.worksheets:
        header = [c.value for c in ws[1]]
        if "キー" in header and "設定値" in header:
            for row in ws.iter_rows(min_row=2):
                if row[header.index("キー")].value in PRIVATE:  # 通知メールの宛先は上げない
                    row[header.index("設定値")].value = None
        ws.title = anonymize(ws.title, table)
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str):
                    c.value = anonymize(c.value, table)
                if c.hyperlink is not None and c.hyperlink.target:
                    c.hyperlink.target = anonymize(c.hyperlink.target, table)
    wb.properties.creator = wb.properties.lastModifiedBy = ""
    wb.save(dst)


def write_zip_xml(src: Path, dst: Path, table) -> None:
    """Word・PowerPoint：中の XML の文字を置き換え、作成者情報を消す。"""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.endswith((".xml", ".rels")):
                s = anonymize(data.decode("utf-8"), table)
                if item.filename == "docProps/core.xml":
                    s = re.sub(r"<(dc:creator|cp:lastModifiedBy)>.*?</\1>", r"<\1></\1>", s)
                data = s.encode("utf-8")
            zout.writestr(item, data)


def write_one(src: Path, dst: Path, table) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".xlsx":
        write_xlsx(src, dst, table)
    elif src.suffix.lower() in OFFICE_EXT:
        write_zip_xml(src, dst, table)
    elif is_text(src):
        dst.write_text(anonymize(src.read_text(encoding="utf-8"), table), encoding="utf-8", newline="")
    else:
        shutil.copy2(src, dst)


def export(root: Path, dest: Path, table) -> tuple[int, int]:
    """許可リストのファイルを dest に書き出す。(書き出した数, 前回だけにあって移した数) を返す。"""
    made = set()
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in BLOCK_DIRS and d != ".git")  # 上げないフォルダの中には入らない
        for name in sorted(files):
            src = Path(folder) / name
            rel = src.relative_to(root)
            if not allowed(rel):
                continue
            dst = dest / Path(*[anonymize(p, table) for p in rel.parts])
            write_one(src, dst, table)
            made.add(dst.resolve())
    stale = [f for f in tree_files(dest) if f.resolve() not in made]
    stale_dir = dest.parent / "_stale" / dest.name / datetime.now().strftime("%Y%m%d-%H%M%S")
    for f in stale:  # 消さずに移す（ファイルは削除しない）
        move_into(f, (stale_dir / f.relative_to(dest)).parent)
    return len(made), len(stale)


def git(dest: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(dest), *args], check=True, capture_output=True, text=True).stdout.strip()


def prepare_branch(dest: Path, branch: str) -> None:
    """公開用コピーで GitHub の main を取り込み、作業ブランチに切り替える（なければ main から作る）。"""
    if git(dest, "status", "--porcelain"):
        sys.exit(f"{dest}：commit していない変更があります。片付けてからやり直してください")
    git(dest, "fetch", "origin", "main")
    if git(dest, "branch", "--list", branch):  # レビューを受けて直すときなど：前の commit を残したまま main を取り込む
        git(dest, "switch", branch)
        try:
            git(dest, "merge", "--no-edit", "origin/main")
        except subprocess.CalledProcessError:
            sys.exit(f"{dest}：GitHub の main を作業ブランチに取り込めませんでした（食い違い）。公開用コピーで解決してからやり直してください")
    else:
        git(dest, "switch", "-c", branch, "origin/main")


HOOK = """#!/bin/sh
# 公開用コピーの push の直前に、録音・実名などが入っていないかを検査する（GitHub Issue #17）。
# tools/export_public.py --install-hook で作る。
if [ -n "$(git status --porcelain)" ]; then
  echo "commit していない変更があります。commit した内容を検査できないので push しません" >&2
  exit 1
fi
exec "{python}" "{script}" --check --dest "{dest}"
"""


def install_hook(dest: Path) -> Path:
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    hook = dest / ".git" / "hooks" / "pre-push"
    hook.write_text(HOOK.format(python=python.as_posix(), script=Path(__file__).resolve().as_posix(),
                                dest=dest.resolve().as_posix()), encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hook


def report(problems: list[str]) -> int:
    for p in problems:
        print("  止める：", p)
    print(f"検査：{'合格' if not problems else f'{len(problems)} 件引っかかりました。push しないでください'}")
    return 1 if problems else 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--branch", help="公開用コピーの作業ブランチ（なければ GitHub の main から作る）")
    parser.add_argument("--check", action="store_true", help="検査だけ行う")
    parser.add_argument("--install-hook", action="store_true", help="公開用コピーに pre-push フックを入れる")
    parser.add_argument("--dest", type=Path, default=DEST, help=f"公開用コピーの場所（既定：{DEST}）")
    args = parser.parse_args()

    if not (args.dest / ".git").exists():
        sys.exit(f"公開用コピーがありません：{args.dest}\n"
                 f"  最初の1回は git clone https://github.com/kazuchiiba/{REPO}.git \"{args.dest}\" で作ってください")
    if args.install_hook:
        print(f"pre-push フックを入れました：{install_hook(args.dest)}")
        return
    table = load_table()
    if not args.check:
        if not args.branch:
            sys.exit("--branch で作業ブランチの名前を指定してください（main には直接書き出さない）")
        prepare_branch(args.dest, args.branch)
        made, moved = export(ROOT, args.dest, table)
        print(f"書き出し：{made} ファイル → {args.dest}（ブランチ {args.branch}）。前回だけにあったファイル {moved} 件を _stale へ移動")
    sys.exit(report(check(args.dest, table)))


if __name__ == "__main__":
    main()
