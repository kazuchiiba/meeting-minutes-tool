"""Whisper のセグメントに、pyannote の話者区間から話者を割り当て、議事録の作成に渡すテキストを書く。

diarize.py (.venv-diar) と fill_gaps.py (.venv) の両方から使うので、torch などに依存しない。
"""

import hashlib
import json
from pathlib import Path

from paths import replace_text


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


CONFIDENCE_KEYS = ("no_speech_prob", "avg_logprob", "compression_ratio")  # ①・③が文ごとに残す、Whisper の信頼度


def first_path(stem: Path) -> Path:
    """①文字起こしの元の結果。②・③は書き換えない（REQ-R08）。"""
    return Path(f"{stem}.whisper.json")


def first_result(stem: Path) -> list[dict]:
    """①の元の結果。②・③はいつもここから作る。残す前の古い文字起こしでは、.json から③で足した文を除いたもの。"""
    path = first_path(stem)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return [s for s in json.loads(stem.with_suffix(".json").read_text(encoding="utf-8")) if not s.get("filled")]


def write_work(stem: Path, rows: list[dict]) -> None:
    """②・③が書き足していく .json・.txt を、①の結果で作る。"""
    stem.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    stem.with_suffix(".txt").write_text(plain_lines(rows), encoding="utf-8")


def write_first(stem: Path, rows: list[dict]) -> None:
    """①の結果を、書き換えられない .whisper.json と、.json・.txt に書く。"""
    replace_text(first_path(stem), json.dumps(rows, ensure_ascii=False, indent=1))
    write_work(stem, rows)


def fingerprint(path: Path) -> str:
    """今の話者分離の結果から作られたものかを確かめるための値。"""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def split_path(stem: Path) -> Path:
    """声で分けた発言（確認画面で確定したときに voice_review.py が書く。REQ-A13）。"""
    return Path(f"{stem}.speaker_split.json")


def split_speaker(seg: dict, turns: list[dict], pieces: list[dict]) -> str:
    """声で分けた話者記号（pieces の label）を返す。その話者が話している時間の半分を超える記号がなければ、元の記号のままにする。"""
    def overlap(spans: list[dict]) -> float:
        return sum(max(0.0, min(seg["end"], s["end"]) - max(seg["start"], s["start"])) for s in spans)

    speaker = seg["speaker"]
    own = [p for p in pieces if p["speaker"] == speaker]
    spoken = overlap([t for t in turns if t["speaker"] == speaker])
    return next((label for label in {p["label"] for p in own} if overlap([p for p in own if p["label"] == label]) * 2 > spoken), speaker)


def merge(stem: Path) -> None:
    """<stem>.json に speaker を付け、<stem>.speakers.txt を書き出す。声で分けた発言があれば、人ごとの記号に分ける。"""
    segments = json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))
    source = Path(f"{stem}.diarization.json")
    turns = json.loads(source.read_text(encoding="utf-8"))
    path = split_path(stem)
    split = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    pieces = split["pieces"] if split.get("diarization") == fingerprint(source) else []  # 話者分離をやり直したら使わない

    for seg in segments:
        seg["speaker"] = assign_speaker(seg["start"], seg["end"], turns)
        seg["speaker"] = split_speaker(seg, turns, pieces)
    stem.with_suffix(".json").write_text(json.dumps(segments, ensure_ascii=False, indent=1), encoding="utf-8")

    Path(f"{stem}.speakers.txt").write_text(speaker_lines(segments), encoding="utf-8")
