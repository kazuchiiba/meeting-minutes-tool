"""議事録の確認（GitHub Issue #71・#98、要件 REQ-U26・U11。統合アプリの「議事録の確認」と同じ関数）。

output_MeetingMinutes/<名前>/evidence_log/<名前>_議事録.md（議事録の叩き）を一覧にし、
叩きの行ごとに根拠の発言（自己点検の根拠の結び付け <名前>_議事録.evidence.json。REQ-B01）を出す。
叩きを直して保存し（前の叩きは evidence_log/old/ に移して残す）、Word を出し直す（make_docx.py）。
打っている途中の文は、叩きとは別の下書き（<名前>_議事録.下書き.txt）に自動で残し、保存した前の版に戻せる（REQ-U11）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/minutes_check.py list            # 叩きのある会議の一覧
    .venv/Scripts/python src/minutes_check.py docx <名前>     # 叩きから Word を出し直す
    .venv/Scripts/python src/minutes_check.py versions <名前>        # 前の版の一覧
    .venv/Scripts/python src/minutes_check.py restore <名前> <版>    # 前の版に戻す（今の叩きも残る）
"""

import difflib
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from archive import latest_docx
from errors import ToolError
from new_meeting import is_input, kind_of, read_info
from paths import (
    EVIDENCE,
    INPUT,
    MINUTES,
    OLD,
    ROOT,
    TRANSCRIPTS,
    move_into,
    patiently,
    replace_text,
)
from run_status import read_or_empty

VERSION_COLUMNS = ["版", "種類", "書いた日時"]
WRITING = threading.RLock()  # 自動の保存と「叩きを保存」が、画面のサーバーの中で重ならないようにする
DRAFT_COLUMNS = ["名前", "最新の Word", "根拠の結び付け", "叩きの更新日時"]


def draft_of(folder: Path) -> Path:
    """会議フォルダの叩き（evidence_log/<名前>_議事録.md）。"""
    return folder / EVIDENCE / f"{folder.name}_議事録.md"


def find(name: str, minutes: Path | None = None) -> Path:
    """output_MeetingMinutes/ の直下の、叩きのある会議フォルダを名前で探す。ほかの場所は指せない。"""
    folder = (minutes or MINUTES) / name
    if not name or Path(name).name != name or name.startswith(".") or not draft_of(folder).is_file():
        raise ToolError("U101", f"「{name}」の議事録の叩きがありません")
    return folder


def latest_word(folder: Path) -> Path | None:
    try:
        return latest_docx(folder)
    except ToolError:
        return None


def drafts(minutes: Path | None = None) -> list[dict]:
    """叩きのある会議の一覧（新しい順）。"""
    minutes = minutes or MINUTES
    if not minutes.is_dir():
        return []
    rows = []
    for folder, md in ((f, draft_of(f)) for f in minutes.iterdir() if f.is_dir()):
        if not md.is_file():
            continue
        word = latest_word(folder)
        rows.append({"名前": folder.name, "最新の Word": word.name if word else "",
                     "根拠の結び付け": "あり" if md.with_suffix(".evidence.json").is_file() else "なし",
                     "叩きの更新日時": datetime.fromtimestamp(md.stat().st_mtime).astimezone().strftime("%Y/%m/%d %H:%M")})
    return sorted(rows, key=lambda r: r["叩きの更新日時"], reverse=True)


def source_of(name: str, input_dir: Path | None = None) -> tuple[Path, dict]:
    """その会議の input/ の録音（なければテキストの名前）と、会議情報（なければ空の値）。"""
    input_dir = input_dir or INPUT
    found = [p for p in sorted(input_dir.glob(f"{glob.escape(name)}.*")) if kind_of(p) == "録音" and is_input(p)]
    source = found[0] if found else input_dir / f"{name}.txt"
    return source, read_info(source)


def evidence_rows(folder: Path, text: str, transcripts: Path | None = None) -> list[dict]:
    """叩きの行と根拠の発言：[{"line": 行番号, "text": 行, "evidence": [文字起こしの発言]}]。

    根拠は自己点検の結び付け（.evidence.json の links：md の行番号 → 発言番号。REQ-B01）。結び付いた発言だけを持つ。
    """
    links = {r["line"]: r["segments"] for r in read_or_empty(draft_of(folder).with_suffix(".evidence.json")).get("links", [])}
    wanted, segments = {n for ns in links.values() for n in ns}, {}
    if wanted:
        transcript = (transcripts or TRANSCRIPTS) / folder.name / f"{folder.name}.json"
        try:
            listed = json.loads(transcript.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            listed = []
        segments = {no: s for i, s in enumerate(listed, 1) if (no := int(s.get("id", i))) in wanted}
    return [{"line": n, "text": line, "evidence": [segments[no] for no in links.get(n, []) if no in segments]}
            for n, line in enumerate(text.splitlines(), 1) if line.strip()]


def save(folder: Path, text: str) -> Path:
    """直した叩きを書く。前の叩きは evidence_log/old/ に移して残す（REQ-U26）。返すのは移した先。"""
    if not text.strip():
        raise ToolError("U101", "叩きが空です。中身を書いてから保存してください")
    md, text = draft_of(folder), text.replace("\r\n", "\n")
    with WRITING:
        kept = move_into(md, md.parent / OLD)
        try:
            replace_text(md, text)
        except OSError as e:  # 書けなければ、前の叩きを元の場所に戻す
            kept.rename(md)
            raise ToolError("U305", f"{md.name} を書けませんでした（ほかのアプリで開いていれば閉じてください）：{e}") from e
        typed = typed_of(folder)
        try:
            if typed.is_file() and typed.read_text(encoding="utf-8") == text:
                typed.unlink()  # 同じ文が叩きに入ったので、下書きは要らない
            else:
                discard(folder)
        except (OSError, ToolError):
            pass  # 叩きは書けている。残った下書きは叩きより古いので、欄には出ない
    return kept


def typed_of(folder: Path) -> Path:
    """画面で打っている途中の下書き。保管や点検が叩きと間違えないよう、md にしない。"""
    return folder / EVIDENCE / f"{folder.name}_議事録.下書き.txt"


def stamp_of(folder: Path) -> str:
    """叩きと下書きの中身の印。画面を開いた後に、別の画面や操作で変わっていないかを見分ける。"""
    return hashlib.sha256(json.dumps([draft_of(folder).read_text(encoding="utf-8"), unsaved(folder)]).encode()).hexdigest()[:16]


def unsaved(folder: Path) -> str | None:
    """叩きにまだ入っていない下書きの文（REQ-U11）。叩きの方が新しければ（④の作り直しなど）、古い下書きなので使わない。"""
    typed = typed_of(folder)
    if not typed.is_file() or typed.stat().st_mtime < draft_of(folder).stat().st_mtime:
        return None
    return typed.read_text(encoding="utf-8")


def autosave(folder: Path, text: str, stamp: str) -> tuple[str, str]:
    """打っている途中の文を下書きに残し、(画面に出す知らせ, 次に送る印) を返す（REQ-U11）。叩きと Word は変えない。

    stamp は、画面を開いたときか、前に残したときの印。叩きか下書きが変わっていれば残さない
    （ほかの画面の下書きに上書きしない。保存や「下書きをやめる」の後に遅れて届いた、古い文も防ぐ）。
    """
    text, typed = text.replace("\r\n", "\n"), typed_of(folder)
    with WRITING:
        saved = draft_of(folder).read_text(encoding="utf-8")
        if stamp_of(folder) != stamp:
            raise ToolError("U101", "叩きか下書きが、別の画面や操作で変わったので、ここで打った文は残せません。打った文を写してから、画面を開き直してください")
        try:
            if unsaved(folder) is None or text == saved:
                discard(folder)  # 古い下書きは消さずに残す
            if text != saved:
                replace_text(typed, text)
        except OSError as e:
            raise ToolError("U305", f"下書きを書けませんでした：{e}") from e
        message = "叩きと同じです" if text == saved else f"下書きを自動で保存しました（{datetime.now():%H:%M:%S}）"
        return message, stamp_of(folder)


def discard(folder: Path) -> Path | None:
    """下書きがあれば evidence_log/old/ に、日時を付けて移す（消さない。どの下書きも名前が重ならない）。"""
    typed = typed_of(folder)
    if not typed.is_file():
        return None
    kept = typed.parent / OLD / f"{typed.stem}_{datetime.now():%Y%m%d-%H%M%S-%f}{typed.suffix}"
    try:
        kept.parent.mkdir(exist_ok=True)
        patiently(lambda: typed.rename(kept))
    except OSError as e:
        raise ToolError("U305", f"下書きを移せませんでした（ほかのアプリで開いていれば閉じてください）：{e}") from e
    return kept


def versions(folder: Path) -> list[dict]:
    """戻せる前の版（保存した叩きと、使わなかった下書き）の一覧（新しい順）。"""
    kinds = {".md": "保存した叩き", ".txt": "下書き"}
    name = re.compile(re.escape(f"{folder.name}_議事録") + r"(\.下書き(_[\d-]+)?\.txt|(_\d{8}-\d{6})?\.md)")
    old = draft_of(folder).parent / OLD
    found = [p for p in old.iterdir() if name.fullmatch(p.name)] if old.is_dir() else []
    if typed_of(folder).is_file() and unsaved(folder) is None:
        found.append(typed_of(folder))
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"版": p.name, "種類": kinds[p.suffix], "書いた日時": f"{datetime.fromtimestamp(p.stat().st_mtime):%Y/%m/%d %H:%M:%S}", "_path": p}
            for p in found]


def version_text(folder: Path, name: str) -> str:
    """前の版の文。一覧にある版だけを読む（ほかのファイルは指せない）。"""
    path = next((v["_path"] for v in versions(folder) if v["版"] == name), None)
    if not path:
        raise ToolError("U101", f"「{name}」という前の版がありません")
    return path.read_text(encoding="utf-8")


def differences(now: str, before: str) -> list[str]:
    """今の叩きと前の版の違う行。「-」は今の叩きだけ、「+」は前の版だけ、「 」は前後の同じ行、「@」は離れた所の区切り。"""
    return list(difflib.unified_diff(now.splitlines(), before.splitlines(), lineterm="", n=1))[2:]


def restore(folder: Path, name: str) -> Path:
    """前の版の文を叩きにする。今の叩きと下書きは evidence_log/old/ に残る（REQ-U11）。返すのは今の叩きを移した先。"""
    with WRITING:
        return save(folder, version_text(folder, name))


def remake(folder: Path, input_dir: Path | None = None) -> tuple[Path, str]:
    """叩きから Word を出し直す（make_docx.py。古い Word は old/ へ）。返すのは新しい Word と、選んだテンプレートを使えなかったときの注意。"""
    command = [sys.executable, str(ROOT / "src" / "make_docx.py"), str(draft_of(folder))]
    kinds = source_of(folder.name, input_dir)[1]["会議の種類"]  # 書き方は make_docx が確かめる（空欄は汎用）
    if kinds:
        command += ["--type", kinds]
    done = subprocess.run(command, check=False, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=os.environ | {"PYTHONUTF8": "1"}, timeout=300)
    if done.returncode:
        tail = (done.stderr or done.stdout).strip().splitlines()
        raise ToolError("A102", "Word を出せませんでした" + (f"：{tail[-1]}" if tail else ""))
    word = latest_word(folder)
    if not word:
        raise ToolError("A102", f"{folder.name} に Word ができませんでした")
    return word, next((line.partition("：")[2] for line in done.stdout.splitlines() if line.startswith("テンプレート：注意")), "")


def open_word(folder: Path) -> Path:
    """最新の Word を、この PC の Word で開く（Windows だけ）。"""
    word = latest_docx(folder)
    starter = getattr(os, "startfile", None)
    if not starter:
        raise ToolError("S103", "この PC では Word を開けません。ダウンロードして開いてください")
    starter(str(word))
    return word


def main() -> None:  # 出力の文字コードは、入り口の step_main がそろえる
    args = sys.argv[1:]
    if args[:1] == ["list"]:
        for row in drafts():
            print("\t".join(row[c] for c in DRAFT_COLUMNS))
    elif args[:1] == ["docx"] and len(args) == 2:
        word, note = remake(find(args[1]))
        print(f"Word を出しました：{word.name}" + (f"\n{note}" if note else ""))
    elif args[:1] == ["versions"] and len(args) == 2:
        for row in versions(find(args[1])):
            print("\t".join(row[c] for c in VERSION_COLUMNS))
    elif args[:1] == ["restore"] and len(args) == 3:
        print(f"{args[2]} に戻しました。戻す前の叩き：{restore(find(args[1]), args[2]).name}")
    else:
        raise ToolError("U101", "使い方：minutes_check.py list | docx <名前> | versions <名前> | restore <名前> <版>")


if __name__ == "__main__":
    from errors import step_main

    step_main(main)
