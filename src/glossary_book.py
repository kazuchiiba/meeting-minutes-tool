"""用語集の台帳を画面とコマンドから見て直し、会議のたびに出る追加候補を確定する（GitHub Issue #34・#36、要件 REQ-G04〜G06・G10）。

用語集（paths.GLOSSARY の Excel）の「用語」「人名」シートは、列が No.・正式表記・意味（読み・所属）・誤変換例・説明・状態。
状態が「確認済」の行を使い、「使わない」の行は使わない（論理削除。戻せる。REQ-U10）。
「候補」シートは glossary_tool.py candidates が議事録を作るたびに「未確認」で書き足す。ここでは、記録者が決めた候補だけを反映する。
書く前に、今の用語集を private/old/ に日時付きの名前で写す。変えたことは private/台帳の履歴.jsonl に残す（ledger_review）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/glossary_book.py list            # 用語・人名の一覧（使わない行も）
    .venv/Scripts/python src/glossary_book.py candidates      # 未確認の追加候補（同じ表記をまとめたもの）
    .venv/Scripts/python src/glossary_book.py history         # 用語集の変更の履歴
"""

import argparse
import re
import threading
import unicodedata
from datetime import date
from functools import lru_cache
from pathlib import Path

from openpyxl import load_workbook

from errors import ToolError
from ledger_review import (
    DEFAULT_BY,
    HISTORY_COLUMNS,
    PRIVATE,
    append_history,
    print_rows,
    read_history,
)
from paths import GLOSSARY, OLD
from setting import save_workbook

LEDGER = "用語集"
SHEETS = ("用語", "人名")
CANDIDATE_SHEET = "候補"
ACTIVE, UNUSED = "確認済", "使わない"
NOT_NEEDED = "不要"
# 「用語」「人名」シートの列（0 から数える）。setting.py・check_coverage.py・glossary_tool.py と同じ並び
NO, OFFICIAL, MEANING, MISREAD, NOTE, STATE = range(6)
ENTRY_COLUMNS = ["シート", "No.", "正式表記", "意味", "誤変換例", "説明", "状態"]
# 「候補」シートの列（glossary_tool.CANDIDATE_HEADER と「Claudeの推奨」）
C_KIND, C_HEARD, C_GUESS, C_LINE, C_SOURCE, _, C_TARGET, C_OFFICIAL, C_MEANING, C_CHECK, C_COMMENT, C_ADVICE = range(1, 13)
CANDIDATE_COLUMNS = ["ID", "文字起こしでの表記", "種類", "推定した表記", "出た会議の数", "出た会議", "議事録の該当箇所", "AIのおすすめ"]
REVISED = "見直しの直し"  # 見直した議事録から出た候補の種類（glossary_revise.py。REQ-G14〜G17）
LOCK = threading.Lock()  # 用語集を読んでから書くまでを1つずつ行う（glossary_revise.py も使う）


def norm(s) -> str:
    """表記の揺れ（全角・半角、大文字・小文字、前後の空白）をそろえる。"""
    return unicodedata.normalize("NFKC", str(s or "")).strip().casefold()


def padded(row, width: int = 6) -> list:
    """Excel の行を、短い行も同じ列の数にする（後ろの空のセルは読まれないことがある）。"""
    return (list(row) + [None] * width)[:width]


def in_use(row) -> bool:
    """「用語」「人名」の行が、正式表記があり「使わない」でないか（REQ-G06）。dump・自己点検の補正で使う。"""
    row = padded(row)
    return bool(row[OFFICIAL]) and text(row[STATE]) != UNUSED


def _rows(wb, sheets=SHEETS):
    """(シート, Excel の行, 列をそろえた行) を順に返す。"""
    for sheet in sheets:
        if sheet in wb.sheetnames:
            for i, row in enumerate(wb[sheet].iter_rows(min_row=2, values_only=True), start=2):
                yield sheet, i, padded(row)


def _next_no(ws) -> int:
    return max((c for c in (r[NO] for r in ws.iter_rows(min_row=2, values_only=True)) if isinstance(c, int)), default=0) + 1


def text(v) -> str:
    return "" if v is None else str(v)


def open_book(path: Path, read_only: bool = False):
    if not path.exists():
        raise ToolError("U101", f"用語集（{path.name}）がありません。配布された用語集を {path.parent.name}/ に置いてください")
    return load_workbook(path, read_only=read_only)


def save_book(wb, path: Path, private: Path) -> Path:
    """今の用語集を private/old/ に写してから書く。返すのは写した前の用語集。Excel で開いていれば U305。"""
    try:
        return save_workbook(wb, path, private / OLD)  # 設定の保存と同じ書き方（別名に書いて入れ替える）
    finally:  # 同じ時刻の刻みで書き直しても古い行を出さないよう、この処理の中で書いたら覚えた値を捨てる（REQ-G18）
        _read_entries.cache_clear()
        _read_pending.cache_clear()


def entries(path: Path = GLOSSARY) -> list[dict]:
    """「用語」「人名」の行の一覧。行の番号（Excel の行）も持つ。ファイルが変わらない間は読み直さない（REQ-G18）。"""
    if not path.exists():
        return []
    return [dict(r) for r in _read_entries(path, *_stamp(path))]


def _stamp(path: Path) -> tuple[int, int, int]:
    """ファイルが変わったかを見分ける値（更新日時・大きさ・ファイルの番号。別名に書いて入れ替えると番号が変わる）。"""
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


@lru_cache(maxsize=4)
def _read_entries(path: Path, *_stamp: int) -> tuple[dict, ...]:
    wb = open_book(path, read_only=True)
    try:
        return tuple({"シート": sheet, "行": i, "No.": text(row[NO]), "正式表記": text(row[OFFICIAL]), "意味": text(row[MEANING]),
                      "誤変換例": text(row[MISREAD]), "説明": text(row[NOTE]), "状態": text(row[STATE])}
                     for sheet, i, row in _rows(wb) if row[OFFICIAL])
    finally:
        wb.close()


def key_of(row: dict) -> str:
    """画面で行を指す ID（シート・Excel の行・正式表記）。画面を開いた後に行が動いても、別の語を変えないよう正式表記も持つ。"""
    return f"{row['シート']}:{row['行']}:{row['正式表記']}"


def _sheet(wb, sheet: str):
    if sheet not in SHEETS:
        raise ToolError("U306", f"シートは {'・'.join(SHEETS)} から選んでください（今の値 {sheet}）")
    if sheet not in wb.sheetnames:
        ws = wb.create_sheet(sheet)
        ws.append(ENTRY_COLUMNS[1:])
    return wb[sheet]


def _find_row(wb, key: str):
    sheet, _, rest = key.partition(":")
    row, _, official = rest.partition(":")
    ws = _sheet(wb, sheet)
    if not row.isdigit() or not 2 <= int(row) <= ws.max_row or text(ws.cell(int(row), OFFICIAL + 1).value) != official or not official:
        raise ToolError("U306", f"直す行が見つかりません（{key}）。用語集が変わったかもしれないので、画面を開き直してください")
    return ws, int(row)


def _same_official(wb, official: str, sheets=SHEETS, skip: tuple[str, int] | None = None) -> tuple[str, int] | None:
    """同じ正式表記の、使っている行（シート, 行）。表記の揺れ（全角・半角、大文字・小文字）は同じとみなす。"""
    return next(((sheet, i) for sheet, i, row in _rows(wb, sheets)
                 if (sheet, i) != skip and in_use(row) and norm(row[OFFICIAL]) == norm(official)), None)


def _need(official: str) -> str:
    official = official.strip()
    if not official:
        raise ToolError("U306", "正式表記を入れてください")
    return official


def add(sheet: str, official: str, meaning: str = "", misread: str = "", note: str = "", by: str = DEFAULT_BY,
        path: Path = GLOSSARY, private: Path = PRIVATE) -> str:
    """用語集に1行足す（状態は確認済）。同じ正式表記を使っている行があれば足さない（重複を作らない）。返すのは足した行の ID。"""
    official = _need(official)
    with LOCK:
        wb = open_book(path)
        if found := _same_official(wb, official):
            raise ToolError("U306", f"「{official}」は、もう「{found[0]}」シートの {found[1]} 行目にあります。そちらを直してください")
        ws = _sheet(wb, sheet)
        ws.append([_next_no(ws), official, meaning.strip(), misread.strip(), note.strip(), ACTIVE])
        row = ws.max_row
        save_book(wb, path, private)
    append_history(private, LEDGER, "足す", f"{sheet}：{official}", by, after=official)
    return f"{sheet}:{row}:{official}"


def edit(key: str, official: str, meaning: str, misread: str, note: str, by: str = DEFAULT_BY,
         path: Path = GLOSSARY, private: Path = PRIVATE) -> None:
    """行の正式表記・意味・誤変換例・説明を直す。ほかの使っている行と同じ正式表記にはしない。"""
    official = _need(official)
    with LOCK:
        wb = open_book(path)
        ws, row = _find_row(wb, key)
        if found := _same_official(wb, official, skip=(ws.title, row)):
            raise ToolError("U306", f"「{official}」は、もう「{found[0]}」シートの {found[1]} 行目にあります")
        before = " ／ ".join(text(ws.cell(row, c + 1).value) for c in (OFFICIAL, MEANING, MISREAD, NOTE))
        for c, v in ((OFFICIAL, official), (MEANING, meaning), (MISREAD, misread), (NOTE, note)):
            ws.cell(row, c + 1, v.strip())
        after = " ／ ".join(text(ws.cell(row, c + 1).value) for c in (OFFICIAL, MEANING, MISREAD, NOTE))
        if before == after:
            return
        save_book(wb, path, private)
    append_history(private, LEDGER, "直す", f"{ws.title}：{official}", by, before=before, after=after)


def set_state(key: str, state: str, by: str = DEFAULT_BY, path: Path = GLOSSARY, private: Path = PRIVATE) -> str:
    """行を「使わない」にする（消す）か「確認済」に戻す。行そのものは消さない（REQ-U10）。返すのは正式表記。"""
    if state not in (ACTIVE, UNUSED):
        raise ToolError("U306", f"状態は {ACTIVE}・{UNUSED} から選んでください")
    with LOCK:
        wb = open_book(path)
        ws, row = _find_row(wb, key)
        official = text(ws.cell(row, OFFICIAL + 1).value)
        before = text(ws.cell(row, STATE + 1).value)
        if before == state:
            return official
        if state == ACTIVE and (found := _same_official(wb, official, skip=(ws.title, row))):
            raise ToolError("U306", f"「{official}」は、もう「{found[0]}」シートの {found[1]} 行目で使っています")
        ws.cell(row, STATE + 1, state)
        save_book(wb, path, private)
    append_history(private, LEDGER, "消す（使わない）" if state == UNUSED else "戻す", f"{ws.title}：{official}", by, before=before, after=state)
    return official


def meeting_of(source: str) -> str:
    """候補の「出典」（議事録 md のパス）から会議の名前を取る。output_MeetingMinutes/<名前>/... の <名前>。"""
    first = text(source).splitlines()[0] if text(source) else ""
    parts = Path(first).parts
    return parts[1] if len(parts) > 1 and parts[0] == "output_MeetingMinutes" else Path(first).stem.removesuffix("_議事録")


def pending(path: Path = GLOSSARY) -> list[dict]:
    """未確認の追加候補を、同じ文字起こしでの表記ごとにまとめて返す（REQ-G05）。

    同じ語が次の会議でも出ると「候補」シートに行が増えるので、1つにまとめ、出た会議の数を数える。古い候補から並べる。
    ファイルが変わらない間は読み直さない（REQ-G18）。
    """
    if not path.exists():
        return []
    return [{**g, "rows": list(g["rows"]), "meetings": list(g["meetings"])} for g in _read_pending(path, *_stamp(path))]


@lru_cache(maxsize=4)
def _read_pending(path: Path, *_stamp: int) -> tuple[dict, ...]:
    wb = open_book(path, read_only=True)
    if CANDIDATE_SHEET not in wb.sheetnames:
        wb.close()
        return ()
    rows = [(i, padded(row, 13)) for i, row in enumerate(wb[CANDIDATE_SHEET].iter_rows(min_row=2, values_only=True), start=2)]
    rows = [(i, row) for i, row in rows if row[C_HEARD] and text(row[C_CHECK]) != ACTIVE]
    fixed = {norm(row[C_HEARD]): norm(row[C_GUESS]) for _, row in rows if text(row[C_KIND]) == REVISED}  # 記録者の直し（最後のもの）
    groups: dict[tuple, dict] = {}
    for i, row in rows:
        revised, heard = text(row[C_KIND]) == REVISED, norm(row[C_HEARD])
        # 記録者の直しは、直した先が違えば別の候補にする。ほかの種類は、同じ表記の直しがあればそこにまとめる（推定より確か）
        g = groups.setdefault((heard, norm(row[C_GUESS]) if revised else fixed.get(heard)), {
            "ID": f"C{i}", "文字起こしでの表記": text(row[C_HEARD]), "種類": text(row[C_KIND]), "推定した表記": text(row[C_GUESS]),
            "議事録の該当箇所": text(row[C_LINE]), "AIのおすすめ": text(row[C_ADVICE]), "登録先": "", "rows": [], "meetings": []})
        if revised:
            g |= {"種類": REVISED, "推定した表記": text(row[C_GUESS]), "議事録の該当箇所": text(row[C_LINE]), "登録先": text(row[C_TARGET])}
        g["rows"].append(i)
        if (m := meeting_of(row[C_SOURCE])) and m not in g["meetings"]:
            g["meetings"].append(m)
        g["推定した表記"] = g["推定した表記"] or text(row[C_GUESS])
        g["AIのおすすめ"] = g["AIのおすすめ"] or text(row[C_ADVICE])
    wb.close()
    for g in groups.values():
        g["出た会議の数"] = str(len(g["meetings"]) or len(g["rows"]))
        g["出た会議"] = "、".join(g["meetings"])
    return tuple(groups.values())


def suggested_target(advice: str) -> str:
    """AI のおすすめ（「用語：理由」など）の先頭から、登録先を読む。読めなければ空（未確認のまま）。"""
    head = re.split(r"[：:\s（(]", advice.strip(), maxsplit=1)[0] if advice else ""
    return head if head in (*SHEETS, NOT_NEEDED) else ""


def split_misreads(value) -> list[str]:
    """誤変換例の欄を、1つずつに分ける。"""
    return [m.strip() for m in re.split(r"[、,\n]", text(value)) if m.strip()]


def _add_misreads(ws, row: int, heard: list[str]) -> tuple[str, str]:
    """既にある行の誤変換例に、聞こえた表記を足す。もうあるか正式表記と同じなら足さない。返すのは (前, 後)。"""
    official = text(ws.cell(row, OFFICIAL + 1).value)
    old = text(ws.cell(row, MISREAD + 1).value)
    have = {norm(m) for m in split_misreads(old)} | {norm(official)}
    if new := [h for h in heard if norm(h) not in have]:
        ws.cell(row, MISREAD + 1, "、".join([old, *new] if old.strip() else new))
    return old, text(ws.cell(row, MISREAD + 1).value)


def confirm(picked: dict[str, dict], by: str = DEFAULT_BY, path: Path = GLOSSARY, private: Path = PRIVATE) -> dict[str, int]:
    """記録者が決めた候補だけを用語集に反映する（REQ-G05）。決めなかった候補は「未確認」のまま残す。

    picked：{候補の ID: {"choice": 用語 / 人名 / 不要, "正式表記", "意味"}}（ledger_review.decisions の形）。
    "誤変換例" もあれば、聞こえた表記の代わりにそれを使う（「、」区切り。空なら足さない。REQ-G17）。
    用語・人名にした候補は、同じ正式表記を使っている行が「用語」「人名」のどちらかにあれば、その行の誤変換例に聞こえた表記を足す（重複を作らない）。
    なければ新しい行を足す。どの候補も「候補」シートの登録先・正式表記・意味・確認（確認済）を書く。全部を確かめてから書く。
    """
    count = {"新しい行": 0, "誤変換例に追加": 0, "不要": 0}
    logs = []
    with LOCK:  # 二度押しや2つの画面から同じ候補を送っても、2回反映しない
        groups = {g["ID"]: g for g in pending(path)}
        unknown = [i for i in picked if i not in groups]
        if unknown:
            raise ToolError("U306", f"もう確定したか、見つからない候補があります（{'・'.join(unknown)}）。画面を開き直してください")
        for i, d in picked.items():
            if d["choice"] not in (*SHEETS, NOT_NEEDED):
                raise ToolError("U306", f"{groups[i]['文字起こしでの表記']}：登録先は 用語・人名・不要 から選んでください")
            if d["choice"] != NOT_NEEDED and not d.get("正式表記", "").strip():
                raise ToolError("U306", f"{groups[i]['文字起こしでの表記']}：正式表記を入れてください")
        wb = open_book(path)
        cand = wb[CANDIDATE_SHEET]
        for i, d in picked.items():
            g, choice = groups[i], d["choice"]
            official, meaning = d.get("正式表記", "").strip(), d.get("意味", "").strip()
            heard = g["文字起こしでの表記"]
            misreads = split_misreads(d.get("誤変換例", heard))
            if choice == NOT_NEEDED:
                count["不要"] += 1
                logs.append(("不要にする", f"候補：{heard}", "", heard))
            elif found := _same_official(wb, official):  # もう一方のシートにあっても、その行に足す（同じ語を2つ作らない）
                before, after = _add_misreads(wb[found[0]], found[1], misreads)
                count["誤変換例に追加"] += 1
                logs.append(("誤変換例を足す", f"{found[0]}：{official}", before, after))
            else:
                ws = _sheet(wb, choice)
                ws.append([_next_no(ws), official, meaning, "、".join(m for m in misreads if norm(m) != norm(official)),
                           f"{g['出た会議'] or '会議'}の候補から登録", ACTIVE])
                count["新しい行"] += 1
                logs.append(("候補から足す", f"{choice}：{official}", "", official))
            for r in g["rows"]:
                for col, v in ((C_TARGET, choice), (C_OFFICIAL, official), (C_MEANING, meaning), (C_CHECK, ACTIVE),
                               (C_COMMENT, f"画面で確定（{date.today().isoformat()}、{by}）")):
                    cand.cell(r, col + 1, v)
        if picked:
            save_book(wb, path, private)
    for (action, target, before, after), i in zip(logs, picked):
        append_history(private, LEDGER, action, target, by, groups[i]["出た会議"], before, after)
    return count


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["list", "candidates", "history"])
    args = parser.parse_args()
    if args.command == "list":
        print_rows(entries(GLOSSARY), ENTRY_COLUMNS)
    elif args.command == "candidates":
        print_rows(pending(GLOSSARY), CANDIDATE_COLUMNS)
    else:
        print_rows(read_history(PRIVATE, LEDGER, None), HISTORY_COLUMNS)


if __name__ == "__main__":
    main()
