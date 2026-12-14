"""長い録音の文字起こしを、議事録を書くための区間に分ける（会議パターン対応 REQ-L01・L02）。

録音の長さではなく文字起こしの文字数で判断する（無音が長い録音を分けないため）。
setting/setting.xlsx の split_chars（既定 20,000字。話している時間で約60分）以下なら分けない。
超えたら、ほぼ同じ文字数の区間に分ける。切る位置は、目標の位置の前後（区間の長さの ±15%）で
発言の間が一番長い所（長い無音・話題の切り替わりらしい所）にする。次の区間の頭には、前の区間の最後の
数発言（OVERLAP_SEC 秒ぶん）を重ねて入れる（境目の発言を落とさないため）。±15% と重ねる秒数は
setting.xlsx の split_window・split_overlap_sec で変えられる（GitHub Issue #37）。

区間ごとの議事録は、SKILL.md の手順4-1のとおり、区間ごとに Agent を並行で起動して書く。
Agent のモデルは setting.xlsx の section_writer_model（既定 opus）で、分けたときに表示し、split.json に残す。

使い方:
    .venv/Scripts/python src/split_transcript.py <名前>            # transcripts/<名前>/<名前>.speakers.txt を読む
    .venv/Scripts/python src/split_transcript.py <名前> --chars 30000   # 基準を変えて試す
出力（分けたときだけ）:
    transcripts/<名前>/split/<名前>.part<N>.txt   区間ごとの文字起こし（重なり部分に印の行）
    transcripts/<名前>/split/<名前>.split.json    区間の一覧（時刻・文字数・重なり）
    既に split/ があれば、old/ に日時付きで移してから作る（消さない・上書きしない）
"""

import argparse
import json
import math
import re
from pathlib import Path

from errors import ToolError, step_main
from paths import move_into, transcript_stem
from setting import load, number, section_writer, split_chars

_SETTING = load()
OVERLAP_SEC = number("split_overlap_sec", _SETTING)  # 次の区間の頭に重ねる長さ（秒）
WINDOW = number("split_window", _SETTING)  # 切る位置を探す幅（区間の長さに対する割合）
TS = re.compile(r"^\[(\d{2}):(\d{2}):(\d{2})\]")
OVERLAP_MARK = "（ここまでは前の区間の終わりと同じ。重なり部分）"


def seconds(line: str) -> float | None:
    m = TS.match(line)
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def fmt(sec: float | None) -> str:
    if sec is None:
        return "--:--:--"
    return f"{int(sec) // 3600:02}:{int(sec) % 3600 // 60:02}:{int(sec) % 60:02}"


def plan(lines: list[str], limit: int) -> list[int]:
    """区間の切れ目（次の区間の最初の行の番号）の一覧。分けなければ空。"""
    total = sum(len(l) for l in lines)
    if total <= limit:
        return []
    parts = math.ceil(total / limit)
    size = total / parts
    times = [seconds(l) for l in lines]
    cum, acc = [], 0
    for l in lines:
        acc += len(l)
        cum.append(acc)  # cum[i]：i 行目までの文字数
    cuts = []
    for k in range(1, parts):
        target = size * k
        cands = [i for i in range(1, len(lines)) if abs(cum[i - 1] - target) <= size * WINDOW and (not cuts or i > cuts[-1])]
        if not cands:
            # 前の切れ目より後ろの行から、目標に最も近い所を選ぶ。選べる行がなければ（1行が長すぎるなど）ここで止める（GitHub Issue #10）
            rest = range(cuts[-1] + 1 if cuts else 1, len(lines))
            if not rest:
                break
            cands = [min(rest, key=lambda i: abs(cum[i - 1] - target))]

        def gap(i: int) -> float:
            a, b = times[i - 1], times[i]
            return (b - a) if a is not None and b is not None else 0

        cuts.append(max(cands, key=lambda i: (gap(i), -abs(cum[i - 1] - target))))
    return cuts


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="会議の名前（transcripts/<名前>/）")
    parser.add_argument("--chars", type=int, default=None, help="区間に分ける文字数（既定：setting.xlsx の split_chars）")
    parser.add_argument("--source", type=Path, default=None, help="分ける文字起こし（既定：<名前>.speakers.txt。なければ <名前>.txt）")
    args = parser.parse_args()

    stem = transcript_stem(args.name)
    src = args.source or next((p for p in (Path(f"{stem}.speakers.txt"), Path(f"{stem}.txt")) if p.exists()), None)
    if src is None or not src.exists():
        raise ToolError("A102", f"文字起こしがありません：{stem}.speakers.txt")
    limit = args.chars or split_chars(_SETTING)
    lines = [l for l in src.read_text(encoding="utf-8").splitlines() if l.strip()]
    total = sum(len(l) for l in lines)
    cuts = plan(lines, limit)
    if not cuts:
        why = f"基準 {limit:,}字以下" if total <= limit else f"基準 {limit:,}字を超えるが、切れる行の境目がない"
        print(f"分けない：{src.name} は {total:,}字（{why}）。本体がそのまま書く")
        return

    writer = section_writer()  # 設定がおかしければ、前の区間分けを動かす前に止める
    folder = stem.parent / "split"
    if folder.exists():
        moved = move_into(folder, stem.parent / "old")
        print(f"前の区間分けを移動：{moved.relative_to(stem.parent)}")
    folder.mkdir(parents=True)
    bounds = [0, *cuts, len(lines)]
    index = []
    for n in range(len(bounds) - 1):
        start, end = bounds[n], bounds[n + 1]
        head = []
        if n > 0:  # 前の区間の最後の OVERLAP_SEC 秒ぶんを重ねる
            t0 = seconds(lines[start])
            o = start
            while o > bounds[n - 1] + 1 and t0 is not None and (s := seconds(lines[o - 1])) is not None and t0 - s <= OVERLAP_SEC:
                o -= 1
            o = min(o, start - 1)
            head = lines[o:start] + [OVERLAP_MARK]
        body = lines[start:end]
        path = folder / f"{args.name}.part{n + 1}.txt"
        path.write_text("\n".join(head + body) + "\n", encoding="utf-8")
        index.append({"part": n + 1, "file": path.name, "start": fmt(seconds(body[0])), "end": fmt(seconds(body[-1])),
                      "chars": sum(len(l) for l in body), "overlap_lines": max(len(head) - 1, 0)})
    (folder / f"{args.name}.split.json").write_text(json.dumps({"source": src.name, "total_chars": total, "limit": limit,
                                                                 "overlap_sec": OVERLAP_SEC, "window": WINDOW,
                                                                 "writer_model": writer or "書き手と同じ", "parts": index},
                                                                ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(index)} 区間に分けた：{src.name} は {total:,}字（基準 {limit:,}字を超える）→ {folder}")
    for p in index:
        print(f"  区間{p['part']}：{p['start']}〜{p['end']}（{p['chars']:,}字、重なり {p['overlap_lines']} 行）{p['file']}")
    model = f"model={writer}" if writer else "model を指定しない（書き手と同じ）"
    print(f"区間ごとに Agent を並行で起動して本文を書く（SKILL.md 手順4-1）：{model}（setting.xlsx の section_writer_model）")


if __name__ == "__main__":
    step_main(main)
