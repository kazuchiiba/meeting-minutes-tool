"""区間の計算の特殊な入力のテスト（GitHub Issue #10）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python -m pip install pytest hypothesis   # 初回だけ
    .venv/Scripts/python -m pytest tests/
性質テスト（Hypothesis）は test_interval_properties.py。
"""

from pathlib import Path

import pytest

import fill_gaps
import merge_speakers
import split_transcript

# ---- 1. assign_speaker ----

def test_assign_speaker_no_turns_returns_unknown():
    assert merge_speakers.assign_speaker(0.0, 1.0, []) == merge_speakers.UNKNOWN_SPEAKER == "不明"


def test_assign_speaker_max_overlap():
    turns = [{"start": 0, "end": 2, "speaker": "A"}, {"start": 1, "end": 10, "speaker": "B"}]
    assert merge_speakers.assign_speaker(0.5, 5, turns) == "B"


def test_assign_speaker_nearest_when_no_overlap():
    turns = [{"start": 0, "end": 1, "speaker": "A"}, {"start": 20, "end": 30, "speaker": "B"}]
    assert merge_speakers.assign_speaker(15, 16, turns) == "B"


def test_merge_with_empty_diarization(tmp_path):
    """pyannote が話者区間を1つも出さなくても、merge が止まらない。"""
    stem = tmp_path / "x"
    stem.with_suffix(".json").write_text('[{"start": 0, "end": 1, "text": "はい"}]', encoding="utf-8")
    Path(f"{stem}.diarization.json").write_text("[]", encoding="utf-8")
    merge_speakers.merge(stem)
    assert Path(f"{stem}.speakers.txt").read_text(encoding="utf-8") == "[00:00:00] 不明: はい\n"


# ---- 2. coverage・chunks ----

def test_coverage_zero_length():
    assert fill_gaps.coverage(5.0, 5.0, []) == 1.0
    assert fill_gaps.coverage(5.0, 5.0, [{"start": 0, "end": 10}]) == 1.0


def test_coverage_normal():
    assert fill_gaps.coverage(0, 10, [{"start": 0, "end": 5}]) == pytest.approx(0.5)


def test_chunks_zero_length():
    assert fill_gaps.chunks(5.0, 5.0, [{"start": 0, "end": 10, "speaker": "A"}]) == []
    assert fill_gaps.chunks(5.0, 5.0, []) == []


def test_chunks_overlapping_turns_do_not_overlap():
    turns = [{"start": 0, "end": 20, "speaker": "A"}, {"start": 10, "end": 40, "speaker": "B"}]
    assert fill_gaps.chunks(0, 60, turns) == [(0, 20), (20, 40)]


# ---- 3. plan ----

def test_plan_single_long_line():
    assert split_transcript.plan(["[00:00:00] " + "あ" * 100], 50) == []


def test_plan_cuts_strictly_increasing():
    lines = ["[00:00:00] a", "[00:00:05] " + "あ" * 100]
    cuts = split_transcript.plan(lines, 30)
    assert cuts == [1]


def test_plan_normal_split():
    lines = [f"[00:{m:02}:00] " + "あ" * 10 for m in range(10)]
    cuts = split_transcript.plan(lines, 60)
    assert cuts and cuts == sorted(set(cuts)) and all(0 < c < len(lines) for c in cuts)
