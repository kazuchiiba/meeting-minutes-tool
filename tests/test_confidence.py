"""Whisper の信頼度の保存のテスト（GitHub Issue #1。テスト指示書 3章）。

Whisper と音声の読み込みは仮のものに置き換える（モデルも録音も使わない）。
"""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import fill_gaps
import setting
import suspect
import transcribe

CONFIDENCE = {"no_speech_prob": 0.7123, "avg_logprob": -0.9877, "compression_ratio": 1.2346}  # 仮の Whisper の値（丸めた後）


def whisper_segment(start, end, text):
    return SimpleNamespace(start=start, end=end, seek=0, text=text,
                           no_speech_prob=0.71234, avg_logprob=-0.98765, compression_ratio=1.23456)


class FakeModel:
    def __init__(self, *args, **kwargs):
        pass

    def transcribe(self, audio, **kwargs):
        return iter([whisper_segment(0.0, 2.0, " 補完した文 ")]), SimpleNamespace(duration=60.0)


@pytest.fixture
def stem(tmp_path, monkeypatch):
    for module in (transcribe, fill_gaps):
        monkeypatch.setattr(module, "load_audio", lambda path: np.zeros(16000 * 60, dtype=np.float32))
        monkeypatch.setattr(module, "transcript_stem", lambda name: tmp_path / "x")
    monkeypatch.setattr(fill_gaps, "WhisperModel", FakeModel)
    monkeypatch.setattr(fill_gaps, "SUSPECT", suspect.options(setting.DEFAULTS))  # setting.xlsx の調整に左右されないようにする
    return tmp_path / "x"


def read_json(stem):
    return json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))


def run_fill_gaps(stem, segments, monkeypatch):
    """30〜40秒に発話があるのに文字起こしがない状態で、③を話者分離なしで実行する。"""
    stem.with_suffix(".json").write_text(json.dumps(segments), encoding="utf-8")
    Path(f"{stem}.meta.json").write_text("{}", encoding="utf-8")
    Path(f"{stem}.speech.json").write_text('[{"start": 30, "end": 40, "speaker": "SPEECH"}]', encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["fill_gaps.py", "x.m4a", "--no-diarize"])
    fill_gaps.main()


def test_T_N01_N03_transcribe_saves_confidence(stem):
    transcribe.transcribe(FakeModel(), Path("x.m4a"))
    (row,) = read_json(stem)
    assert row == {"id": 1, "start": 0.0, "end": 2.0, "text": "補完した文", **CONFIDENCE}
    assert stem.with_suffix(".txt").read_text(encoding="utf-8") == "[00:00:00] 補完した文\n"
    assert stem.with_suffix(".srt").read_text(encoding="utf-8") == "1\n00:00:00,000 --> 00:00:02,000\n補完した文\n"


def test_T_N02_N03_fill_gaps_saves_confidence(stem, monkeypatch):
    original = {"id": 1, "start": 0.0, "end": 2.0, "text": "元の文",
                "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.0}
    stem.with_suffix(".srt").write_text("①の字幕", encoding="utf-8")
    run_fill_gaps(stem, [original], monkeypatch)
    kept, filled = read_json(stem)
    assert kept == original
    assert filled["filled"] and CONFIDENCE.items() <= filled.items()
    for suffix in (".txt", ".speakers.txt"):
        assert Path(f"{stem}{suffix}").read_text(encoding="utf-8") == "[00:00:00] 元の文\n[00:00:29] 補完した文\n"
    assert stem.with_suffix(".srt").read_text(encoding="utf-8") == "①の字幕"  # ③は .srt を書き換えない


def test_T_N04_fill_gaps_accepts_old_json_without_confidence(stem, monkeypatch):
    original = {"id": 1, "start": 0.0, "end": 2.0, "text": "元の文"}
    run_fill_gaps(stem, [original], monkeypatch)
    kept, filled = read_json(stem)
    assert kept == original
    assert CONFIDENCE.items() <= filled.items()
