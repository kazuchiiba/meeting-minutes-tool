"""Whisper が無音や雑音から作った文らしい文に印を付ける（GitHub Issue #1。仕様書「文字起こしの信頼度」）。

fill_gaps.py（③）の最後に呼ぶ。文の中身は変えず、.json の文に次の項目を足す。
  suspect: true  作られた文らしい。.txt・.speakers.txt では文の前に印が付く（merge_speakers.MARK）
  omitted: true  suspect のうち、会議の前後にあるもの。.txt・.speakers.txt には出さない（.json には残る）
基準は setting.xlsx の「作られた文の見分け」シート。
"""

import re

import numpy as np

from audio_io import SAMPLE_RATE
from setting import choice, number

FLAGS = ("suspect", "omitted")
SNR_BASE = 18.0  # 声と雑音の差（dB）がこれより小さい文ほど、基準を 0 に近づける（検証した録音のほぼ中央の値）
LOUD_PERCENTILE = 80  # 文の音の大きさとみなす位置（上位20%の境目）
FLOOR_PERCENTILE = 10  # 雑音の床とみなす位置（静かな方から10%）
DIGITAL_SILENCE = -85.0  # これ以下の大きさ（dB）は無音処理で消された部分。雑音の床に数えない
FRAME = int(SAMPLE_RATE * 0.03)  # 音の大きさを測る細かさ（30ミリ秒）


def options(values: dict) -> dict:
    """setting.xlsx の値。範囲の外なら理由を示して止まる。"""
    return {
        "enabled": choice("suspect_mark", values) == "付ける",
        "in": (number("suspect_logprob_in", values), choice("suspect_target_in", values)),
        "out": (number("suspect_logprob_out", values), choice("suspect_target_out", values)),
        "snr_step": number("suspect_snr_step", values),
        "keep_chars": number("suspect_keep_chars", values),
        "phrases": [p.strip() for p in re.split(r"[、,]", str(values["suspect_phrases"])) if p.strip() not in ("", "なし")],
    }


def loudness(audio: np.ndarray) -> np.ndarray:
    """30ミリ秒ごとの音の大きさ（dB）。"""
    frames = audio[: len(audio) // FRAME * FRAME].reshape(-1, FRAME)
    return 10 * np.log10((frames**2).mean(axis=1) + 1e-9)


def snr(seg: dict, db: np.ndarray, floor: float) -> float:
    """文の音の大きさ（上位20%の境目）と、録音の雑音の床との差（dB）。"""
    i = int(seg["start"] * SAMPLE_RATE / FRAME)
    part = db[i : max(int(seg["end"] * SAMPLE_RATE / FRAME), i + 1)]
    return float(np.percentile(part, LOUD_PERCENTILE)) - floor if len(part) else 0.0


def outside(seg: dict, meeting: tuple[float | None, float | None]) -> bool:
    """文の全体が、会議の開始より前か終了より後にあるか。境目をまたぐ文は会議中とみなす。"""
    start, end = meeting
    return (start is not None and seg["end"] <= start) or (end is not None and seg["start"] >= end)


def mark(segments: list[dict], meeting: tuple[float | None, float | None], opt: dict, audio: np.ndarray | None = None) -> None:
    """作られた文らしい文に印を付ける（segments を書き換える）。audio は snr_step が 0 でないときだけ使う。"""
    for seg in segments:  # やり直したときに前の印を残さない
        for key in FLAGS:
            seg.pop(key, None)
    if not opt["enabled"]:
        return
    if opt["snr_step"]:
        db = loudness(audio)
        heard = db[db > DIGITAL_SILENCE]
        floor = float(np.percentile(heard if len(heard) else db, FLOOR_PERCENTILE))
    for seg in segments:
        out = outside(seg, meeting)
        limit, target = opt["out" if out else "in"]
        if opt["snr_step"]:
            limit += opt["snr_step"] * (SNR_BASE - snr(seg, db, floor))
        low = "avg_logprob" in seg and seg["avg_logprob"] < limit and (seg.get("filled") or target == "すべての文")
        short = opt["keep_chars"] > 0 and len(re.sub(r"[。、，．！？!?\s]", "", seg["text"])) <= opt["keep_chars"]
        if (low and not short) or any(p in seg["text"] for p in opt["phrases"]):
            seg["suspect"] = True
            if out:
                seg["omitted"] = True
