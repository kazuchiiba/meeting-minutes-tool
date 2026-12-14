"""Whisper のセグメントに、pyannote の話者区間から話者を割り当て、議事録の作成に渡すテキストを書く。

diarize.py (.venv-diar) と fill_gaps.py (.venv) の両方から使うので、torch などに依存しない。
"""

import json
from pathlib import Path


def fmt_ts(sec: float) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02}:{m:02}:{s:02}"


UNKNOWN_SPEAKER = "不明"  # 話者区間がないとき（speaker_samples.py の「不明」に合わせる。GitHub Issue #10）


def assign_speaker(start: float, end: float, turns: list[dict]) -> str:
    """セグメントと最も長く重なる話者を返す。重なりがなければ最寄りの話者。話者区間がなければ「不明」。"""
    if not turns:
        return UNKNOWN_SPEAKER
    overlap: dict[str, float] = {}
    for t in turns:
        o = min(end, t["end"]) - max(start, t["start"])
        if o > 0:
            overlap[t["speaker"]] = overlap.get(t["speaker"], 0.0) + o
    if overlap:
        return max(overlap, key=overlap.get)
    mid = (start + end) / 2
    return min(turns, key=lambda t: min(abs(mid - t["start"]), abs(mid - t["end"])))["speaker"]


MARK = "（作られた文の可能性）"  # suspect.py が印を付けた文の前に付ける


def plain_lines(segments: list[dict]) -> str:
    """時刻と文の行（.txt の形）。印の付いた文には MARK を付け、会議の前後の印の付いた文（omitted）は出さない。"""
    return "\n".join(f"[{fmt_ts(s['start'])}] {marked(s)}" for s in segments if not s.get("omitted")) + "\n"


def speaker_lines(segments: list[dict]) -> str:
    """時刻・話者・文の行（.speakers.txt の形）。同じ話者が続く間は1行にまとめる。印の扱いは plain_lines と同じ。"""
    lines: list[dict] = []
    for seg in segments:
        if seg.get("omitted"):
            continue
        if lines and lines[-1]["speaker"] == seg["speaker"]:
            lines[-1]["text"] += " " + marked(seg)
        else:
            lines.append({"start": seg["start"], "speaker": seg["speaker"], "text": marked(seg)})
    return "\n".join(f"[{fmt_ts(l['start'])}] {l['speaker']}: {l['text']}" for l in lines) + "\n"


def marked(seg: dict) -> str:
    return (MARK if seg.get("suspect") else "") + seg["text"]


def merge(stem: Path) -> None:
    """<stem>.json に speaker を付け、<stem>.speakers.txt を書き出す。"""
    segments = json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))
    turns = json.loads(Path(f"{stem}.diarization.json").read_text(encoding="utf-8"))

    for seg in segments:
        seg["speaker"] = assign_speaker(seg["start"], seg["end"], turns)
    stem.with_suffix(".json").write_text(json.dumps(segments, ensure_ascii=False, indent=1), encoding="utf-8")

    Path(f"{stem}.speakers.txt").write_text(speaker_lines(segments), encoding="utf-8")
