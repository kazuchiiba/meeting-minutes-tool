"""見直した議事録（確定版の Word）と AI の下書きを比べ、用語集の追加候補を出す（GitHub Issue #125、要件 REQ-G14〜G16）。

記録者が直した語は、次の会議でも聞き間違えやすい。下書きの語が別の語に置き換わったところと、確定版にだけある固有名詞らしい語を、
用語集の「候補」シートに、種類「見直しの直し」・未確認で書く。「用語」「人名」のシートは変えない（画面で OK を押したときだけ。REQ-G17）。
見分け方は機械的な基準だけで、AI は使わず、外に送らない。基準の値は setting.xlsx の revise_max_chars・revise_min_similarity。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/glossary_revise.py <会議フォルダの名前>                  # 会議フォルダの最新の Word と比べる
    .venv/Scripts/python src/glossary_revise.py <会議フォルダの名前> --word <Word>    # 別の場所の Word と比べる
"""

import argparse
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError

from archive import latest_docx
from errors import ToolError, step_main
from glossary_book import (
    ACTIVE,
    C_CHECK,
    C_GUESS,
    C_HEARD,
    C_KIND,
    C_SOURCE,
    CANDIDATE_SHEET,
    LOCK,
    REVISED,
    UNUSED,
    entries,
    meeting_of,
    norm,
    open_book,
    padded,
    save_book,
    split_misreads,
    text,
)
from glossary_tool import COMMON, append_candidates, known_terms
from ledger_review import PRIVATE
from make_docx import MARK, TABLE_ROWS, parse
from minutes_check import draft_of, find
from paths import EVIDENCE, GLOSSARY, MINUTES
from setting import load, number

NOTES = "【AI作成メモ】"
TABLE_LABEL = re.compile(rf"(?:{'|'.join(TABLE_ROWS)})(?:[(（][^()（）]*[)）])?")
TAIL = re.compile(r"[(（][^()（）]*[)）]$")  # 行の最後の括弧（発言者、担当と期限）
ORIGIN = re.compile(r"【(?:推定|聞き取り不明)[^「】]*「([^」]+)」[^】]*】")
KANJI, KANA, LATIN = "一-鿿々", "ァ-ヺー", "A-Za-z0-9"
WORD = rf"(?:[{KANJI}{KANA}]|[{LATIN}](?:[ .\-]?(?=[{LATIN}]))?)+"  # 漢字・カタカナ・英数字の続き。英数字の間の空白・点は語に含む
TOKEN = re.compile(rf"({WORD})|[ぁ-ゖ]+|\S")
PART = re.compile(rf"[{KANJI}]+|[{KANA}]+|[{LATIN} .\-]+")
PROPER = re.compile(rf"[{KANA}]{{3,}}|[A-Za-z](?:[ .\-]?[A-Za-z0-9])+")  # 固有名詞らしい語（英字は、間の空白・点も含めて1語）
HONORIFIC = re.compile(r"さん|(?<![仕同模多異各])様|(?<![各両])氏")  # 「仕様」「各氏」などは敬称ではない
NAME = re.compile(rf"[{KANJI}]{{2,3}}|[{KANA}]{{2,}}")  # 新しい人名の候補にする形。長い漢字の続きは、前の語がくっついている（「来週○○さん」など）
NOT_NAMES = {"業者", "担当者", "患者", "社長", "部長", "課長", "店員", "職人", "学生"}  # 「さん」が付いても人名ではない語


def draft_lines(md: str) -> list[str]:
    """下書き（議事録 md）の行。Word に出る順で、会議名・冒頭の表の値・本文（【AI作成メモ】は入れない）。"""
    lines = []
    for m in parse(md)["meetings"]:
        lines += [m["title"], *(v for cell in m["table"].values() for v in cell.split(" / ")), *(t for _, t in m["blocks"])]
    return [line for line in lines if line.strip()]


def word_lines(path: Path) -> list[str]:
    """Word の段落を上から（表の中も）。変更履歴で足した文字は入れ、消した文字と移す前の文字は入れない。【AI作成メモ】から後ろは読まない。"""
    try:
        body = Document(BytesIO(path.read_bytes())).element.body  # 読めないファイルを開いたままにしない
    except (ValueError, KeyError, BadZipFile, PackageNotFoundError, XMLSyntaxError) as e:
        raise ToolError("U103", f"{path.name} を Word として読めません。Word（.docx）で保存し直してください") from e
    lines = []
    for p in body.iter(qn("w:p")):
        moved = {t for old in p.iter(qn("w:moveFrom")) for t in old.iter(qn("w:t"))}  # 消した文字は w:delText なので、w:t には出ない
        line = "".join(t.text or "" for t in p.iter(qn("w:t")) if t not in moved).strip()
        if line == NOTES:
            break
        if line and not TABLE_LABEL.fullmatch(line):  # 冒頭の表の見出しは、下書きの行には入っていない
            lines.append(line)
    return lines


def clean(line: str) -> tuple[str, dict[int, str]]:
    """比べる形にそろえる：NFKC、印と行の最後の括弧を取る。返すのは (行, {印のあった位置: 印の中の元の語})。"""
    out, origins = "", {}
    for part in MARK.split(unicodedata.normalize("NFKC", line).strip()):
        if not MARK.fullmatch(part):
            out += part
        elif m := ORIGIN.fullmatch(part):
            origins[len(out)] = m[1]
    return TAIL.sub("", out.rstrip()).rstrip(), origins


def tokens(lines: list[tuple[str, dict[int, str]]]) -> list[dict]:
    """行を、語・ひらがなの続き・記号に分ける。語には、印の中の元の語（origin）と、後ろの文字（人名の見分け）を付ける。"""
    found = []
    for line, origins in lines:
        for m in TOKEN.finditer(line):
            word, person = m[0], bool(HONORIFIC.match(line, m.end()))
            if m[1] and len(word) > 2 and (h := HONORIFIC.search(word, len(word) - 1)):  # 「様」「氏」は漢字なので、語にくっついている
                word, person = word[: h.start()], True
            origin = next((o for at, o in origins.items() if at >= m.end() and line[m.end():at] in ("", "さん")), "")
            found.append({"text": word, "word": bool(m[1]), "origin": origin, "person": person, "line": line})
        found.append({"text": "\n", "word": False, "origin": "", "person": False, "line": line})
    return found


def trim(old: str, new: str) -> tuple[str, str]:
    """両端の同じ部分（文字の種類の区切りで分けたもの）を除く。どちらかが短くなりすぎるなら、そのまま。"""
    a, b = PART.findall(old), PART.findall(new)
    while a and b and a[0] == b[0]:
        a, b = a[1:], b[1:]
    while a and b and a[-1] == b[-1]:
        a, b = a[:-1], b[:-1]
    left, right = "".join(a).strip(), "".join(b).strip()
    return (left, right) if min(len(left), len(right)) > 1 else (old, new)


def replaced(before: list[tuple[str, dict]], after: list[tuple[str, dict]]) -> list[dict]:
    """1つの語が別の1つの語に置き換わったところ：[{"heard", "official", "draft", "person", "line"}]。"""
    pairs = []
    lines = SequenceMatcher(None, [t for t, _ in before], [t for t, _ in after], autojunk=False)
    for tag, i1, i2, j1, j2 in lines.get_opcodes():
        if tag != "replace":
            continue
        a, b = tokens(before[i1:i2]), tokens(after[j1:j2])
        diff = SequenceMatcher(None, [norm(t["text"]) for t in a], [norm(t["text"]) for t in b], autojunk=False)
        for kind, x1, x2, y1, y2 in diff.get_opcodes():
            if kind == "replace" and x2 - x1 == y2 - y1 == 1 and a[x1]["word"] and b[y1]["word"]:
                origin, old, new = a[x1]["origin"], a[x1]["text"], b[y1]["text"]
                if not origin:
                    old, new = trim(old, new)
                pairs.append({"heard": origin or old, "official": new, "draft": old, "marked": bool(origin),
                              "person": b[y1]["person"], "line": b[y1]["line"]})
    return pairs


def is_term_fix(pair: dict, official: dict[str, dict], draft_text: str, values: dict) -> bool:
    """語の聞き間違い・表記の直しか（True）、言い回しや中身の直しか（False）。基準は REQ-G15 の (3)。"""
    old, new = pair["draft"], pair["official"]
    longest = number("revise_max_chars", values)
    if any(re.fullmatch(r"[\d .\-]+", w) or not 1 < len(w) <= longest for w in (old, new, pair["heard"])):
        return False
    if norm(new) == norm(pair["heard"]) or new in COMMON:
        return False
    if pair["marked"]:  # AI が推定・聞き取り不明の印を付けた所の直しは、聞き間違いの直し
        return True
    if norm(old) in official or norm(old) in norm(new) or norm(new) in norm(old):  # 正しい語からの直し、語の一部を足した・削っただけ
        return False
    proper, registered = bool(PROPER.fullmatch(new)), norm(new) in official
    if not (proper or registered) and norm(new) in draft_text:
        return False
    if any(re.search(f"[{c}]", old) and re.search(f"[{c}]", new) for c in (KANJI, KANA, LATIN)):
        return SequenceMatcher(None, norm(old), norm(new), autojunk=False).ratio() >= number("revise_min_similarity", values)
    return proper or registered or pair["person"]


def new_words(before: list[tuple[str, dict]], after: list[tuple[str, dict]], known: set[str]) -> list[dict]:
    """確定版にだけあって、用語集にも候補にもない、固有名詞らしい語（REQ-G15 の (4)）。"""
    def words(lines: list[tuple[str, dict]]):
        for t in tokens(lines):
            if t["person"] and NAME.fullmatch(t["text"]) and t["text"] not in NOT_NAMES:
                yield t["text"], True, t["line"]
            elif t["word"]:
                yield from ((w, False, t["line"]) for w in PROPER.findall(t["text"]))

    old = known | {norm(w) for w, _, _ in words(before)}
    draft_text = norm("\n".join(t for t, _ in before))
    found = {}
    for word, person, line in words(after):
        if norm(word) not in old and word not in COMMON and not (person and norm(word) in draft_text):
            found.setdefault(norm(word), {"heard": word, "official": word, "person": person, "line": line})
    return list(found.values())


def compare(draft: list[str], final: list[str], used: list[dict], known: set[str], values: dict | None = None) -> list[dict]:
    """下書きと確定版の行から候補を作る：[{"heard", "official", "sheet", "line"}]。同じ入力からはいつも同じ結果。

    used は用語集の使っている行（glossary_book.entries の形）、known は用語集と候補にある語（glossary_tool.known_terms）。
    """
    values = load() if values is None else values
    before, after = [clean(t) for t in draft], [clean(t) for t in final]
    draft_text = norm("\n".join(t for t, _ in before))
    official = {norm(r["正式表記"]): r for r in used}
    pairs = [p for p in replaced(before, after) if is_term_fix(p, official, draft_text, values)]
    votes = Counter((norm(p["heard"]), norm(p["official"])) for p in pairs)
    best = {}
    for p in pairs:  # 同じ聞こえた表記からの直しが分かれたら、多い方（同じ数なら先に出た方）
        now = best.get(key := norm(p["heard"]))
        if now is None or votes[key, norm(p["official"])] > votes[key, norm(now["official"])]:
            best[key] = p
    fixes = [p for p in best.values() if not registered_misread(p, official)]
    taken = {norm(w) for p in best.values() for w in (p["official"], *PROPER.findall(p["official"]))}
    found = fixes + new_words(before, after, known | taken)
    return [{"heard": p["heard"], "official": p["official"], "line": p["line"],
             "sheet": official[norm(p["official"])]["シート"] if norm(p["official"]) in official else "人名" if p["person"] else "用語"}
            for p in found]


def registered_misread(pair: dict, official: dict[str, dict]) -> bool:
    entry = official.get(norm(pair["official"]))
    return bool(entry) and norm(pair["heard"]) in {norm(m) for m in split_misreads(entry["誤変換例"])}


def already_seen(wb, meeting: str) -> set[tuple[str, str]]:
    """もう出さない直し（聞こえた表記, 正式表記）：記録者がもう決めたものと、この会議でもう出したもの（REQ-G16）。"""
    if CANDIDATE_SHEET not in wb.sheetnames:
        return set()
    rows = (padded(r, C_CHECK + 1) for r in wb[CANDIDATE_SHEET].iter_rows(min_row=2, values_only=True))
    return {(norm(r[C_HEARD]), norm(r[C_GUESS])) for r in rows
            if text(r[C_KIND]) == REVISED and (text(r[C_CHECK]) == ACTIVE or meeting_of(r[C_SOURCE]) == meeting)}


def from_folder(folder: Path, word: Path | None = None, path: Path = GLOSSARY, private: Path = PRIVATE) -> list[dict]:
    """会議フォルダの下書きと、見直した Word（なければフォルダの最新の Word）を比べ、候補を「候補」シートに足す。返すのは足した候補。"""
    md = draft_of(folder)
    if not md.is_file():
        raise ToolError("U101", f"「{folder.name}」の議事録の下書きがないので、比べられません")
    word = word or latest_docx(folder)
    draft, final = draft_lines(md.read_text(encoding="utf-8")), word_lines(word)
    with LOCK:
        wb = open_book(path)
        used = [r for r in entries(path) if r["状態"] != UNUSED]
        found = compare(draft, final, used, known_terms(wb))
        seen = already_seen(wb, folder.name)
        found = [f for f in found if (norm(f["heard"]), norm(f["official"])) not in seen]
        if found:
            source = f"{MINUTES.name}/{folder.name}/{EVIDENCE}/{md.name}\n{word.name}"
            append_candidates(wb, [{"種類": REVISED, "文字起こしでの表記": f["heard"], "推定した表記": f["official"], "議事録の該当箇所": f["line"][:100],
                                    "登録先": f["sheet"], "正式表記（確認後）": f["official"]} for f in found], source)
            save_book(wb, path, private)
    return found


def message(found: list[dict]) -> str:
    """結果の知らせ（画面とコマンドで共通）。"""
    if not found:
        return "用語集の新しい候補はありませんでした（直された語が見つからないか、もう登録・確認済みです）。"
    return f"見直した議事録から、用語集の候補を {len(found)} 件出しました。用語集の画面で確かめて、合っていれば OK を押してください。"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="会議フォルダの名前（output_MeetingMinutes/ の直下）")
    parser.add_argument("--word", type=Path, help="見直した Word（なければ会議フォルダの最新の Word）")
    args = parser.parse_args()
    if args.word and not args.word.is_file():
        raise ToolError("U101", f"{args.word} がありません")
    print(message(from_folder(find(args.name), args.word)))


if __name__ == "__main__":
    step_main(main)
