"""議事録の根拠の結び付けと採点（GitHub Issue #45。要件定義書 7章 REQ-B01〜B09）。

議事録 md の各行を、根拠になった文字起こしの発言（発言番号）と結び付け、
拾うべき発言のうち議事録に結び付いた割合（拾えている割合）と、根拠の見つからない行を数える。
AlignMeet のやり方を取り入れたもの（プログラムは使っていない）。AI は使わず、共通する内容語で機械的に決める。
議事録は読むだけで書き換えない（知らせるだけ。REQ-B04）。

人が「正解の根拠」を .evidence.xlsx に書き込むと、次の実行で自動の結び付けと比べる（REQ-B06・B07）。

使い方:
    .venv/Scripts/python src/check_evidence.py transcripts/<名前>/<名前>.json output_MeetingMinutes/<名前>/evidence_log/<名前>_議事録.md
出力（議事録 md と同じフォルダ＝evidence_log/）:
    <名前>_議事録.evidence.md    点数・拾えていない発言・根拠の見つからない行・行ごとの根拠・正解との比較
    <名前>_議事録.evidence.json  件数と結び付け（評価の記録に使う）
    <名前>_議事録.evidence.xlsx  正解を書き込む表（前回のファイルに書き込みがあれば old/ へ移して引き継ぐ）
"""

import argparse
import json
import re
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from check_coverage import (
    CONTENT,
    FIELDS,
    SPEAKER,
    contained,
    correct,
    fmt_ts,
    load_glossary,
    norm,
    tokens,
)
from errors import ToolError, step_main
from merge_speakers import marked
from paths import OLD, move_into
from setting import load, number

NONE_WORDS = ("なし", "特になし")
PER_LINE = "## 3. 行ごとの根拠"  # 報告のうち、レビュー Agent が読むのはこの見出しの前まで（量を抑えるため）
LINK_SHEET, SEG_SHEET = "結び付け", "発言"
LINK_HEADER = ("md の行", "欄・見出し", "議事録の行", "自動の根拠", "正解の根拠", "メモ")
GOLD_COL, MEMO_COL = LINK_HEADER.index("正解の根拠"), LINK_HEADER.index("メモ")
STRIP = re.compile(rf"[(（][^()（）]*(担当：|期限：)[^()（）]*[)）]|【[^】]*】|{SPEAKER.pattern}")  # TODO の（担当…）・印・末尾の (氏名)
KEYS = ("evidence_min_shared", "evidence_min_ratio", "evidence_max_links", "evidence_target_min_tokens")


def settings(values: dict | None = None) -> dict:
    """「自己点検」シートの基準の値（REQ-B08）。"""
    values = values or load()
    return {k: number(k, values) for k in KEYS}


def minutes_lines(text: str) -> list[dict]:
    """対象の行（REQ-B01）：[{"line": md の行番号, "section": 欄か見出し, "text": 行}]。"""
    rows, section, heading = [], None, ""
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if s.startswith("# "):
            section, heading = None, ""
            continue
        if s.startswith("###"):  # 小見出しは見出しと同じく対象外（直前の ## 見出しを使い続ける）
            continue
        if s in FIELDS or s == CONTENT or re.fullmatch(r"【[^】]{1,10}】", s):
            section = s
            continue
        if s.startswith("## "):
            heading = s[3:].strip()
            continue
        if not s or section is None or s[0] in "|>" or s.startswith("※記") or re.fullmatch(r"\[[^\]]*\]", s):
            continue
        if section in FIELDS:
            if not s.startswith("- "):
                continue
            s = s[2:].strip()
        elif section != CONTENT:
            continue
        if s in NONE_WORDS:
            continue
        rows.append({"line": n, "section": section if section in FIELDS else heading, "text": s})
    return rows


def link(lines: list[dict], segments: list[dict], conf: dict) -> list[list[int]]:
    """行ごとの根拠の発言番号（発言番号の順）。結び付けの決まりは仕様書の「結び付けの決まり」（REQ-B02）。

    lines の各行は内容語（tokens）が1つ以上あるもの。segments の各発言は body（誤変換を直した文）と tokens を持つ。
    """
    result = []
    for row in lines:
        lt = row["tokens"]
        need = min(conf["evidence_min_shared"], len(lt))  # 語の少ない行は、その数でよい
        found = []
        for seg in segments:
            if not seg["tokens"]:
                continue
            shared = sum(contained(t, seg["body"]) for t in lt)
            ratio = min(1.0, shared / min(len(lt), len(seg["tokens"])))
            if shared >= need and ratio >= conf["evidence_min_ratio"]:
                found.append((-shared, -ratio, seg["no"]))
        result.append(sorted(no for _, _, no in sorted(found)[: conf["evidence_max_links"]]))
    return result


def score(lines: list[dict], links: list[list[int]], targets: list[int]) -> dict:
    """点数（REQ-B03）。targets は拾うべき発言の番号。"""
    linked = {no for ls in links for no in ls}
    picked = [no for no in targets if no in linked]
    ungrounded = [row["line"] for row, ls in zip(lines, links) if not ls]
    return {
        "target_segments": len(targets),
        "picked_segments": len(picked),
        "coverage": len(picked) / len(targets) if targets else None,
        "missed_segments": [no for no in targets if no not in linked],
        "lines": len(lines),
        "ungrounded_lines": ungrounded,
        "ungrounded_ratio": len(ungrounded) / len(lines) if lines else None,
    }


def parse_gold(value, known: set[int]) -> tuple[list[int] | None, list[str]]:
    """「正解の根拠」のセル → (発言番号の一覧。空欄なら None, 問題の一覧)（REQ-B06）。"""
    if value is None or str(value).strip() == "":
        return None, []
    text = str(value).strip()
    if text in NONE_WORDS:
        return [], []
    nos, seen, problems = [], set(), []
    text = re.sub(r"\s*[-－〜~～]\s*", "-", text)  # 「12 - 14」「12〜14」→「12-14」
    for part in (p for p in re.split(r"[,、，\s]+", text) if p):
        m = re.fullmatch(r"(\d+)(?:\.0)?(?:-(\d+))?", part)
        if not m:
            problems.append(f"「{part}」は発言番号として読めない")
            continue
        lo, hi = int(m[1]), int(m[2] or m[1])
        if hi < lo:
            problems.append(f"「{part}」は範囲が逆（小さい番号から書く）")
            continue
        for no in range(lo, hi + 1):
            if no not in known:
                problems.append(f"発言番号 {no} は文字起こしにない")
            elif no in seen:
                problems.append(f"発言番号 {no} が重複している")
            else:
                nos.append(no)
                seen.add(no)
    return sorted(nos), problems


def compare(links: list[list[int]], gold: list[list[int] | None], targets: list[int]) -> dict | None:
    """自動の結び付けを人の正解と比べる（正解が書かれた行だけ。REQ-B07）。"""
    rows = [(set(a), set(g)) for a, g in zip(links, gold) if g is not None]
    if not rows:
        return None
    hit = sum(len(a & g) for a, g in rows)
    gold_pairs, auto_pairs = sum(len(g) for _, g in rows), sum(len(a) for a, _ in rows)
    result = {
        "gold_lines": len(rows),
        "recall": hit / gold_pairs if gold_pairs else None,  # 正解の結び付きのうち自動でも付いた割合
        "precision": hit / auto_pairs if auto_pairs else None,  # 自動の結び付きのうち正解にもある割合
        "grounded_agree": sum(bool(a) == bool(g) for a, g in rows),
        "gold_coverage": None,
    }
    if all(g is not None for g in gold) and targets:
        linked = {no for g in gold for no in g}
        result["gold_coverage"] = sum(no in linked for no in targets) / len(targets)
    return result


def text_keys(texts) -> list[tuple[str, int]]:
    """行の文 → (文, 同じ文の何回目か)。同じ文の行が複数あっても、正解を取り違えずに引き継ぐため。"""
    seen: dict[str, int] = {}
    keys = []
    for s in texts:
        seen[s] = seen.get(s, 0) + 1
        keys.append((s, seen[s]))
    return keys


def filled(v) -> bool:
    return v not in (None, "")


def read_previous(path: Path) -> dict[tuple[str, int], tuple]:
    """前回の .evidence.xlsx の書き込み：(議事録の行, 何回目か) → (正解の根拠, メモ)。書き込みがなければ空。"""
    if not path.exists():
        return {}
    wb = load_workbook(path, read_only=True, data_only=True)
    rows = []
    if LINK_SHEET in wb.sheetnames:
        for row in wb[LINK_SHEET].iter_rows(min_row=2, values_only=True):
            row = tuple(row) + (None,) * (len(LINK_HEADER) - len(row))
            if row[2]:
                rows.append((str(row[2]).strip(), row[GOLD_COL], row[MEMO_COL]))
    wb.close()
    keys = text_keys(r[0] for r in rows)
    return {k: (gold, memo) for k, (_, gold, memo) in zip(keys, rows) if filled(gold) or filled(memo)}


def cell(s) -> str:
    """md の表のセル（「|」を全角にする）。"""
    return str(s).replace("|", "｜")


def review_part(text: str) -> str:
    """報告のうち、レビュー Agent に渡す部分（点数・拾えていない発言・根拠の見つからない行）。"""
    return text.split(PER_LINE, 1)[0].rstrip() + "\n"


def pct(v: float | None) -> str:
    return "—" if v is None else f"{v:.0%}"


def nos_with_time(nos: list[int], by_no: dict[int, dict]) -> str:
    return "、".join(f"{no}（{fmt_ts(by_no[no]['start'])}）" for no in nos) or "—"


def write_xlsx(path: Path, lines, links, gold_cells, segments, missed: set[int]) -> None:
    line_of_seg: dict[int, list[int]] = {}
    for row, ls in zip(lines, links):
        for no in ls:
            line_of_seg.setdefault(no, []).append(row["line"])
    wb = Workbook()
    ws = wb.active
    ws.title = LINK_SHEET
    ws.append(LINK_HEADER)
    yellow = PatternFill("solid", fgColor="FFF2CC")
    for row, ls, (gold, memo) in zip(lines, links, gold_cells):
        ws.append([row["line"], row["section"], row["text"], "、".join(map(str, ls)) or "なし", gold, memo])
        ws.cell(ws.max_row, GOLD_COL + 1).fill = yellow
        for col in (GOLD_COL, MEMO_COL):  # 「12-14」が日付に、「1,234」が数に変わらないよう文字列にする
            ws.cell(ws.max_row, col + 1).number_format = "@"
    for col, width in zip("ABCDEF", (8, 24, 70, 16, 16, 30)):
        ws.column_dimensions[col].width = width
    ss = wb.create_sheet(SEG_SHEET)
    ss.append(("発言番号", "時刻", "話者", "発言", "拾うべき発言", "結び付いた md の行"))
    for seg in segments:
        ss.append([seg["no"], fmt_ts(seg["start"]), seg.get("speaker", ""), marked(seg),
                   ("○（拾えていない）" if seg["no"] in missed else "○") if seg["target"] else "",
                   "、".join(map(str, line_of_seg.get(seg["no"], [])))])
    for col, width in zip("ABCDEF", (10, 10, 12, 70, 16, 18)):
        ss.column_dimensions[col].width = width
    for sheet in (ws, ss):
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for r in sheet.iter_rows(min_row=2):
            for cell in r:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.freeze_panes = "A2"
    us = wb.create_sheet("使い方")
    for s in (
        "根拠の結び付けの正解を書き込む表（要件定義書 REQ-B06）",
        "・「結び付け」シートの黄色の「正解の根拠」列に、その行の根拠になった発言番号を書いてください（「発言」シートで探せます）。",
        "・区切りは「,」「、」か空白、続いた番号は「12-14」。根拠になる発言がない行は「なし」。分からない行は空欄のままにします（比べるのに使いません）。",
        "・決定事項と TODO の行だけ書く、のように一部の行だけでもかまいません。",
        "・保存して Excel を閉じてから、もう一度 check_evidence.py を実行すると、自動の結び付けと比べた結果が .evidence.md の4章に出ます。",
        "・作り直すと、このファイルは old/ に移り、書き込んだ正解とメモは文が同じ行に引き継がれます。",
        "・会議の内容が入るので、GitHub やクラウドに上げないでください。",
    ):
        us.append([s])
    us.column_dimensions["A"].width = 120
    wb.save(path)


def report(minutes: Path, transcript: Path, lines, links, segments, result, conf, cmp, problems, lost) -> str:
    by_no = {s["no"]: s for s in segments}
    out = [
        f"# 根拠の結び付けと採点：{minutes.name}",
        "",
        f"- 文字起こし：`{transcript}`（{len(segments)} 発言）",
        (f"- 拾えている割合：{pct(result['coverage'])}（拾うべき発言 {result['target_segments']} 件のうち、"
         f"議事録の行に結び付いた発言 {result['picked_segments']} 件）"),
        f"- 根拠の見つからない行：{len(result['ungrounded_lines'])} 行（対象の行 {result['lines']} 行の {pct(result['ungrounded_ratio'])}）",
        (f"- 基準：共通の内容語 {conf['evidence_min_shared']} 語以上・割合 {conf['evidence_min_ratio']:.0%} 以上で結び付け、"
         f"1行に {conf['evidence_max_links']} 件まで。拾うべき発言は内容語 {conf['evidence_target_min_tokens']} 語以上（setting.xlsx「自己点検」）"),
        "- 結び付けは共通する語で機械的に決めた候補。**知らせるだけで、この結果で議事録は直さない。**本当に抜け・根拠なしかは、文字起こしを見て判断する。",
        "",
        "## 1. 拾えていない発言",
        "",
        "| 発言番号 | 時刻 | 話者 | 発言 |",
        "|---|---|---|---|",
    ]
    out += [f"| {no} | {fmt_ts(by_no[no]['start'])} | {by_no[no].get('speaker', '')} | {cell(marked(by_no[no]))} |"
            for no in result["missed_segments"]]
    out += ["", "## 2. 根拠の見つからない行", "", "| md の行 | 欄・見出し | 議事録の行 |", "|---|---|---|"]
    out += [f"| {r['line']} | {cell(r['section'])} | {cell(r['text'])} |" for r, ls in zip(lines, links) if not ls]
    out += ["", PER_LINE, "", "| md の行 | 欄・見出し | 議事録の行 | 根拠の発言（番号と時刻） |", "|---|---|---|---|"]
    out += [f"| {r['line']} | {cell(r['section'])} | {cell(r['text'])} | {nos_with_time(ls, by_no)} |"
            for r, ls in zip(lines, links)]
    out += ["", "## 4. 人の正解との比較", ""]
    if cmp is None:
        out.append("正解はまだ書かれていない（`.evidence.xlsx` の「正解の根拠」列に書くと、次の実行で比べる）。")
    else:
        out += [
            f"- 正解が書かれた行：{cmp['gold_lines']} 行",
            f"- 正解の結び付きのうち自動でも付いた割合：{pct(cmp['recall'])}",
            f"- 自動の結び付きのうち正解にもある割合：{pct(cmp['precision'])}",
            f"- 根拠の有無が一致した行：{cmp['grounded_agree']} / {cmp['gold_lines']} 行",
            f"- 正解で数えた拾えている割合：{pct(cmp['gold_coverage'])}"
            + ("" if cmp["gold_coverage"] is not None else "（すべての行に正解が書かれたときだけ出す）"),
        ]
    if problems:
        out += ["", "### 正解の書き込みの問題（比較に使っていない）", "", "| md の行 | 書き込み | 問題 |", "|---|---|---|"]
        out += [f"| {line} | {cell(value)} | {p} |" for line, value, p in problems]
    if lost:
        out += ["", "### 議事録の文が変わって引き継げなかった正解（前回のファイルは old/ にある）", "",
                "| 前回の議事録の行 | 正解の根拠 | メモ |", "|---|---|---|"]
        out += [f"| {cell(t)} | {cell(g if g is not None else '')} | {cell(m if m is not None else '')} |" for (t, _), (g, m) in lost.items()]
    return "\n".join(out) + "\n"


def run(transcript: Path, minutes: Path, values: dict | None = None) -> dict:
    conf = settings(values)
    pairs, _ = load_glossary()
    segments = [s for s in json.loads(transcript.read_text(encoding="utf-8")) if not s.get("omitted")]
    for i, seg in enumerate(segments, 1):
        fixed = correct(seg["text"], pairs)
        seg["no"] = int(seg.get("id", i))
        seg["body"] = norm(fixed)
        seg["tokens"] = list(dict.fromkeys(tokens(fixed)))
        seg["target"] = len(seg["tokens"]) >= conf["evidence_target_min_tokens"]
    lines = minutes_lines(minutes.read_text(encoding="utf-8"))
    for row in lines:
        row["tokens"] = list(dict.fromkeys(tokens(correct(STRIP.sub(" ", row["text"]), pairs))))
    lines = [row for row in lines if row["tokens"]]  # 内容語のない行は数えない
    links = link(lines, segments, conf)
    targets = [s["no"] for s in segments if s["target"]]
    result = score(lines, links, targets)

    xlsx = minutes.with_suffix(".evidence.xlsx")
    previous = read_previous(xlsx)
    try:
        if previous:
            move_into(xlsx, minutes.parent / OLD)
        elif xlsx.exists():
            xlsx.open("r+b").close()  # 開いていて書けないなら、何も書き換える前に止める
    except PermissionError:
        raise ToolError("U305", f"{xlsx.name} を Excel で開いていると作り直せません。閉じてから、もう一度実行してください")
    known = {s["no"] for s in segments}
    keys = text_keys(row["text"] for row in lines)
    gold_cells = [previous.get(k, (None, None)) for k in keys]
    gold, problems = [], []
    for row, (value, _) in zip(lines, gold_cells):
        nos, ps = parse_gold(value, known)
        gold.append(None if ps else nos)
        problems += [(row["line"], value, p) for p in ps]
    cmp = compare(links, gold, targets)
    current = set(keys)
    lost = {k: v for k, v in previous.items() if k not in current}
    write_xlsx(xlsx, lines, links, gold_cells, segments, set(result["missed_segments"]))

    minutes.with_suffix(".evidence.md").write_text(
        report(minutes, transcript, lines, links, segments, result, conf, cmp, problems, lost), encoding="utf-8")
    summary = {
        **result,
        "compare": cmp,
        "gold_problems": len(problems),
        "settings": conf,
        "links": [{"line": r["line"], "segments": ls} for r, ls in zip(lines, links)],
    }
    minutes.with_suffix(".evidence.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="議事録の各行を根拠の発言と結び付け、拾えている割合を出す（議事録は書き換えない）")
    parser.add_argument("transcript", type=Path, help="transcripts/<名前>/<名前>.json")
    parser.add_argument("minutes", type=Path, help="output_MeetingMinutes/<名前>/evidence_log/<名前>_議事録.md")
    args = parser.parse_args()
    s = run(args.transcript, args.minutes)
    print(f"{args.minutes.with_suffix('.evidence.md')}: 拾えている割合 {pct(s['coverage'])}"
          f"（{s['picked_segments']}/{s['target_segments']} 発言）/ 根拠の見つからない行 {len(s['ungrounded_lines'])}/{s['lines']} 行")


if __name__ == "__main__":
    step_main(main)
