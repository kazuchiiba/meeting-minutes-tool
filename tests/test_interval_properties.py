"""区間の計算の性質テスト（Hypothesis。GitHub Issue #10）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python -m pip install pytest hypothesis   # 初回だけ
    .venv/Scripts/python -m pytest tests/
Hypothesis がなければ、このファイルのテストは飛ばす。
"""

import math

import pytest

import fill_gaps
import merge_speakers

EPS = 1e-9

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import given
from hypothesis import strategies as st

times = st.floats(min_value=0, max_value=600, allow_nan=False, allow_infinity=False)


@st.composite
def turn(draw):
    a, b = draw(times), draw(times)
    return {"start": min(a, b), "end": max(a, b), "speaker": draw(st.sampled_from(["A", "B", "C"]))}


@st.composite
def interval(draw):
    a, b = draw(times), draw(times)
    return min(a, b), max(a, b)


@given(interval(), st.lists(turn(), max_size=20))
def test_chunks_properties(iv, turns):
    start, end = iv
    pieces = fill_gaps.chunks(start, end, turns)
    for s, e in pieces:
        assert e - s <= fill_gaps.CHUNK_SEC + EPS  # 25秒以内
        assert start - EPS <= s < e <= end + EPS  # 元の区間の中
    for (_, e1), (s2, _) in zip(pieces, pieces[1:]):
        assert e1 <= s2 + EPS  # 重ならない（時刻順）


def _overlap(start, end, turns, spk):
    return sum(max(0.0, min(end, t["end"]) - max(start, t["start"])) for t in turns if t["speaker"] == spk)


def _distance(mid, t):
    return min(abs(mid - t["start"]), abs(mid - t["end"]))


@given(interval(), st.lists(turn(), max_size=20))
def test_assign_speaker_properties(iv, turns):
    start, end = iv
    got = merge_speakers.assign_speaker(start, end, turns)
    if not turns:
        assert got == "不明"
        return
    best = max(_overlap(start, end, turns, t["speaker"]) for t in turns)
    if best > 0:  # 重なりが最も長い話者
        assert math.isclose(_overlap(start, end, turns, got), best, rel_tol=1e-9, abs_tol=1e-9)
    else:  # 重なりがなければ最寄りの話者
        mid = (start + end) / 2
        nearest = min(_distance(mid, t) for t in turns)
        assert any(t["speaker"] == got and math.isclose(_distance(mid, t), nearest, abs_tol=1e-9) for t in turns)
