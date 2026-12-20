"""声の登録と確認画面（GitHub Issue #33、要件 REQ-A）のテスト。項目は docs/design/テスト指示書.md の4章。

氏名は架空。声の特徴と音は計算で作るので、録音もモデルも使わない。
"""

import ast
import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pytest
from openpyxl import load_workbook

import run_pipeline
import setting
import voice_match
import voice_review
from meeting_info import parse, update_table
from merge_speakers import merge, split_path, split_speaker
from voice_store import (
    LIVE,
    MATCH,
    MIC,
    NEW,
    UNSURE,
    judge,
    load_ledger,
    read_json,
    register,
    review_dir,
    sound_type,
    speaker_table,
    split_labels,
    unit,
    write_json,
)

pytest.importorskip("scipy")
ROOT = Path(__file__).resolve().parents[1]
MEETING = "20260101_架空の会議"
RATE = voice_match.SAMPLE_RATE


def axis(i: int, size: int = 8) -> np.ndarray:
    return np.eye(size)[i]


def near(i: int, similarity: float, other: int = 7) -> np.ndarray:
    """axis(i) との似ている度合いが similarity の特徴。"""
    return axis(i) * similarity + axis(other) * np.sqrt(1 - similarity ** 2)


def save_wav(path: Path, value: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(np.full(RATE, value, "<i2").tobytes())


def answer(name: str, clips: dict[str, bool], kind: str = LIVE) -> dict:
    return {"name": name, "type": kind,
            "clips": [{"file": f, "start": float(i * 20), "end": i * 20 + 5.0, "use": use}
                      for i, (f, use) in enumerate(clips.items())]}


# --- 照合 ---------------------------------------------------------------------------------------


def test_T_A01_区間の選び方と声のまとめ方():
    turns = [{"speaker": "S0", "start": 0, "end": 20}, {"speaker": "S1", "start": 18, "end": 22.9},  # 重なる
             {"speaker": "S1", "start": 12, "end": 13},  # S0 の発言中の相づち
             {"speaker": "S1", "start": 40, "end": 42},  # 短い
             {"speaker": "S1", "start": 50, "end": 68.2}]
    turns += [{"speaker": "S2", "start": 100 + i * 10, "end": 106 + i * 10} for i in range(voice_match.MAX_PER_SPEAKER + 20)]
    windows = voice_match.voice_windows(turns)
    assert [(w["start"], w["end"]) for w in windows if w["speaker"] == "S0"] == [(0.1, 6.0), (6.0, 11.9), (13.1, 17.9)]  # 相づちと重なりを除く
    assert [w["start"] for w in windows if w["speaker"] == "S1"] == [50.1, 56.1, 62.1]
    last = [w for w in windows if w["speaker"] == "S2"]
    assert len(last) == voice_match.MAX_PER_SPEAKER
    assert last[-1]["start"] == turns[-1]["start"] + 0.1  # 録音の最後まで選ぶ

    vectors = np.array([near(i, 0.95) for i in (0, 1, 2) for _ in range(4)] + [axis(5)])
    groups = voice_match.group_voices(vectors)
    assert sorted(sorted(g.tolist()) for g in groups) == [[0, 1, 2, 3], [4, 5, 6, 7], [8, 9, 10, 11]]  # 1区間だけの声は入らない


def test_T_A01_話者分離の結果がなければ何もしない(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_match, "transcript_stem", lambda name: tmp_path / name)
    assert voice_match.match(tmp_path / "a.m4a", 0.55, tmp_path / "voices", embed=None) is None
    assert not (tmp_path / "voices").exists()


@pytest.mark.parametrize("similarity, status, candidate", [(0.60, MATCH, "山田"), (0.5501, MATCH, "山田"), (0.54, NEW, ""), (0.1, NEW, "")])
def test_T_A02_基準に届かない声に名前を付けない(similarity, status, candidate):
    got = judge(np.array([near(0, similarity)] * 3), LIVE, "", {("山田", LIVE): axis(0)}, 0.55, [])
    assert (got["status"], got["candidate"]) == (status, candidate)


def test_T_A02_基準ちょうどは候補を出す():
    vectors = np.array([near(0, 0.6)] * 3)
    score = judge(vectors, LIVE, "", {("山田", LIVE): axis(0)}, 0.0, [])["nearest"][0][1]
    assert judge(vectors, LIVE, "", {("山田", LIVE): axis(0)}, score, [])["candidate"] == "山田"


def test_T_A02_登録がなければ新しい():
    assert judge(np.array([axis(0)] * 3), LIVE, "", {}, 0.55, [])["status"] == NEW


def test_T_A05_近い方の種類と比べる():
    references = {("山田", LIVE): axis(0), ("山田", MIC): axis(1), ("佐藤", LIVE): axis(2)}
    got = judge(np.array([near(1, 0.9)] * 3), MIC, "", references, 0.55, [])
    assert got["status"] == MATCH and got["candidate"] == "山田"
    assert got["nearest"][0][1] == pytest.approx(0.9)  # 2種類の平均と比べると約0.64になる
    got = judge(np.array([near(2, 0.9)] * 3), MIC, "", references, 0.55, [])
    assert got["status"] == UNSURE and "まだ登録されていません" in got["warnings"][0]


def test_T_A05_音の種類を推定する():
    noise = np.random.default_rng(0).normal(size=RATE * 3)
    freq = np.fft.rfftfreq(len(noise), 1 / RATE)
    spectrum = np.fft.rfft(noise)

    def shaped(low: float, high: float) -> np.ndarray:
        gain = np.where(freq < 300, low, np.where(freq > 4000, high, 1.0))
        return np.fft.irfft(spectrum * gain)

    assert sound_type(shaped(low=4.0, high=0.03)) == LIVE
    assert sound_type(shaped(low=0.3, high=0.5)) == MIC


def test_T_A06_注意を出す():
    references = {("山田", LIVE): axis(0), ("佐藤", LIVE): axis(1)}
    both = unit(axis(0) * 1.02 + axis(1))
    alike = judge(np.array([both] * 3), LIVE, "", references, 0.55, [])
    assert alike["status"] == UNSURE and any("よく似ています" in w for w in alike["warnings"])
    mixed = judge(np.array([axis(0)] * 4 + [axis(1)]), LIVE, "", references, 0.55, [])
    assert mixed["suspects"] == [4] and any("別の人の声に近い区間が 1 か所" in w for w in mixed["warnings"])
    wrong = judge(np.array([axis(0)] * 3), LIVE, "佐藤", references, 0.55, [])
    assert wrong["status"] == UNSURE and any("佐藤" in w for w in wrong["warnings"])
    for table, warned in (("山田", False), ("山田 太郎", False), ("佐藤・山田", False), ("山田川", True)):
        assert bool(judge(np.array([axis(0)] * 3), LIVE, table, references, 0.55, [])["warnings"]) == warned


@pytest.fixture
def matched(tmp_path, monkeypatch):
    """3人（一致・新しい・迷う）が話す架空の会議を照合した結果。区間の音の代わりに、声の番号を値にした音を使う。"""
    voices, stem = tmp_path / "voices", tmp_path / "transcripts" / MEETING
    audio = tmp_path / f"{MEETING}.m4a"
    for number, name in ((1, "山田"), (3, "佐藤")):
        save_wav(tmp_path / "old" / f"{name}.wav", number)
        register(voices, f"前の会議{number}", "記録者", [answer(name, {f"{name}.wav": True})], tmp_path / "old")
    # S0 は山田、S1 は知らない人、S2 は佐藤と知らない人が混ざる
    who = [(0, 1)] * 7 + [(1, 2)] * 7 + [(2, 3)] * 7 + [(2, 4)] * 4
    turns = [{"speaker": f"S{s}", "start": i * 20.0, "end": i * 20 + 6.2, "voice": v} for i, (s, v) in enumerate(who)]
    turns += [{"speaker": "S2", "start": 500.0, "end": 502.0, "voice": 3}, {"speaker": "S2", "start": 510.0, "end": 512.0, "voice": 6}]  # 短い佐藤と、だれにも似ていない声
    write_json(Path(f"{stem}.diarization.json"), turns)
    write_json(Path(f"{stem}.json"), [{"start": t["start"], "end": t["end"], "text": "<b>発言</b>"} for t in turns])
    voice_at = {round(t["start"] + 0.1, 2): t["voice"] for t in turns}
    monkeypatch.setattr(voice_match, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(voice_review, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(voice_match, "read_windows",
                        lambda audio, windows: (np.full(RATE, voice_at[w["start"]] / 32768) for w in windows))
    monkeypatch.setattr(voice_match, "sound_type", lambda x: LIVE)
    monkeypatch.setattr(voice_match, "load_audio", voice_match_wav)
    monkeypatch.setattr(voice_review, "voice_split_enabled", lambda: True)
    audio.with_name(f"{MEETING}.会議情報.txt").write_text(
        "会議名: 架空の会議\n記録者: 鈴木\n参加者: 山田、佐藤\n\n[話者対応表]\nS0: \nS1: 高橋\nS2: 佐藤（AI推定）\n", encoding="utf-8")

    def run(split: bool = True):
        return voice_match.match(audio, 0.55, voices, embed=lambda x: axis(round(float(x[0]) * 32768)), split=split)

    run()
    return audio, voices, run


def voice_match_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as f:
        return np.frombuffer(f.readframes(f.getnframes()), "<i2") / 32768


def test_T_A03_並び順と音声の数(matched):
    _, voices, _ = matched
    data = read_json(review_dir(voices, MEETING) / "候補.json")
    assert [(g["status"], g["candidate"]) for g in data["groups"]] == [(UNSURE, "佐藤"), (NEW, ""), (NEW, ""), (MATCH, "山田")]
    assert [len(g["clips"]) for g in data["groups"]] == [5, 5, 4, 2]
    assert any("ほかの声も混ざっています" in w for w in data["groups"][0]["warnings"])  # T-A06：S2 に2人の声
    for g in data["groups"]:
        assert all((review_dir(voices, MEETING) / "clips" / c["file"]).exists() for c in g["clips"])
    page = voice_review.page(data, ["山田"], [], "t")
    assert "<b>発言" not in page and "&lt;b&gt;発言" in page


# --- 2人以上の声が入っている話者を分ける -------------------------------------------------------------


def test_T_A16_混ざった話者の発言ごとに声を決める(matched):
    _, voices, _ = matched
    data = read_json(review_dir(voices, MEETING) / "候補.json")
    sato = next(g["id"] for g in data["groups"] if g["candidate"] == "佐藤")
    pieces = data["pieces"]
    assert {p["speaker"] for p in pieces} == {"S2"}  # 1人の声だけの話者は調べない
    assert [p["voice"] == sato for p in pieces] == [True] * 7 + [False] * 4 + [True, False]
    assert pieces[-1]["voice"] == "" and [(c["start"], len(c["voices"])) for c in data["held"]] == [(510.1, 2)]
    assert (review_dir(voices, MEETING) / "clips" / data["held"][0]["file"]).exists()


@pytest.mark.parametrize("own, other, names, voice", [
    (0.60, 0.50, {"声1": "", "声2": ""}, "声1"),
    (0.60, 0.57, {"声1": "", "声2": ""}, ""),  # 差がない
    (0.60, 0.57, {"声1": "山田", "声2": "山田"}, "声1"),  # 同じ人の2つの声
    (0.50, 0.10, {"声1": "", "声2": ""}, ""),  # 基準に届かない
    (0.55, 0.10, {"声1": "", "声2": ""}, "声1"),  # 基準ちょうど
    (0.75, 0.70, {"声1": "", "声2": ""}, "声1"),  # 差がちょうど 0.05
    (0.40, 0.80, {"声1": "", "声2": ""}, "声2")])
def test_T_A16_迷う発言には声を付けない(own, other, names, voice):
    vector = np.array([own, other, np.sqrt(max(0, 1 - own ** 2 - other ** 2))])
    models = {"声1": [np.eye(3)[0]], "声2": [np.eye(3)[1]]}
    got = voice_match.split_mixed([piece("")], [vector], {"S0": ["声1", "声2"]}, models, names, 0.55)
    assert [p["voice"] for p in got] == [voice]


def test_T_A16_ほかの話者の声や同じ人の2つの声があるとき():
    def voice(models: dict, names: dict) -> str:
        return voice_match.split_mixed([piece("")], [axis(0)], {"S0": ["声2", "声3"]}, models, names, 0.55)[0]["voice"]

    far = [axis(5)]
    assert voice({"声1": [near(0, 0.9)], "声2": [near(0, 0.6)], "声3": far}, dict.fromkeys(("声1", "声2", "声3"), "")) == ""
    # 声1（別の話者）と声3 が同じ山田。登録した声（2つ目の手本）がどちらの手本にも入るので、この話者の中の声3 にする
    names = {"声1": "山田", "声2": "", "声3": "山田"}
    assert voice({"声1": [near(0, 0.7), near(0, 0.9)], "声2": far, "声3": [near(0, 0.6), near(0, 0.9)]}, names) == "声3"
    # 2つともこの話者の中にあるときは、同じ会議の声に近い方にする
    assert voice({"声1": far, "声2": [near(0, 0.6), near(0, 0.9)], "声3": [near(0, 0.7), near(0, 0.9)]}, dict.fromkeys(("声1", "声2", "声3"), "山田")) == "声3"


def test_T_A16_1秒より短い発言は調べない():
    turns = [{"speaker": "S0", "start": 0, "end": 1.3}, {"speaker": "S0", "start": 5, "end": 6.1}]  # 前後 0.1 秒を除いた長さで決める
    assert [w["start"] for w in voice_match.voice_windows(turns, voice_match.PIECE_MIN_SEC, None)] == [0.1]


@pytest.mark.parametrize("third, fourth, found", [(6, 4, {1, 2, 3}), (6, 5, {1, 2, 3, 4})])
def test_T_A22_発言の少ない人の声も候補に出す(third, fourth, found, tmp_path, monkeypatch):
    stem = tmp_path / "transcripts" / MEETING
    # 1人の話者に4人。最大40か所を等間隔に選ぶと、3人目と4人目は候補に要る3か所に届かない
    spoken = [1] * 170 + [2] * 40
    for voice, n in ((3, third), (4, fourth)):
        for i in range(n):
            spoken.insert(voice + i * 20 + (1 if i % 2 else 2), voice)
    turns = [{"speaker": "S0", "start": i * 10.0, "end": i * 10 + 6.2, "voice": v} for i, v in enumerate(spoken)]
    turns += [{"speaker": "S1", "start": 9000.0 + i * 10, "end": 9006.2 + i * 10, "voice": 5} for i in range(3)]  # 混ざっていない話者は、3か所でも候補に出す
    write_json(Path(f"{stem}.diarization.json"), turns)
    write_json(Path(f"{stem}.json"), [])
    voice_at = {round(t["start"] + 0.1, 2): t["voice"] for t in turns}
    read = []
    monkeypatch.setattr(voice_match, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(voice_match, "read_windows", lambda audio, windows: read.append(len(windows)) or (np.full(RATE, voice_at[w["start"]] / 32768) for w in windows))
    monkeypatch.setattr(voice_match, "sound_type", lambda x: LIVE)

    def match(split: bool) -> tuple[dict, set[int]]:
        read.clear()
        path = voice_match.match(tmp_path / f"{MEETING}.m4a", 0.55, tmp_path / "voices",
                                 embed=lambda x: axis(round(float(x[0]) * 32768)), split=split)
        data = read_json(path)
        return data, {voice_at[g["clips"][0]["start"]] for g in data["groups"]}

    assert match(split=False)[1] == {1, 2, 5}
    data, voices = match(split=True)
    assert voices == found | {5}
    number = {voice_at[g["clips"][0]["start"]]: g["id"] for g in data["groups"]}
    assert all(p["voice"] == number.get(voice_at[p["start"]], "") for p in data["pieces"]) and len(data["pieces"]) == len(spoken)
    assert sum(read[:-1]) == len(turns)  # 同じ区間の声を2回計算しない（最後は画面に出す音声の読み込み）


def piece(voice: str, start: float = 0.0, speaker: str = "S0") -> dict:
    return {"speaker": speaker, "start": start, "end": start + 5, "voice": voice}


def test_T_A17_確定した人ごとの記号に分ける():
    pieces = [piece("声3"), piece("声1"), piece("声3"), piece("")]
    labeled, table = split_labels(pieces, {"声1": "山田", "声3": "佐藤"})
    assert [p["label"] for p in labeled] == ["S0-3", "S0-1", "S0-3", "S0"]  # 番号は声の番号。発言の数では変わらない
    assert table == {"S0": "山田・佐藤（声で確認。混在）", "S0-1": "山田（声で確認）", "S0-3": "佐藤（声で確認）"}
    labeled, table = split_labels(pieces, {"声3": "佐藤"})  # 1人だけ確定
    assert [p["label"] for p in labeled] == ["S0-3", "S0-1", "S0-3", "S0"]
    assert table == {"S0": "佐藤（声で確認。混在）", "S0-1": "", "S0-3": "佐藤（声で確認）"}
    assert update_table("[話者対応表]\nS0: \n", table).endswith("S0-1: \nS0-3: 佐藤（声で確認）\n")  # 氏名が空でも行を足す
    for names in ({}, {"声1": "山田", "声3": "山田"}):  # だれも確定していない、同じ人の2つの声
        labeled, table = split_labels(pieces, names)
        assert {p["label"] for p in labeled} == {"S0"} and not table


def test_T_A17_文字起こしの文は重なりの多い人に付ける():
    pieces = [{**piece("", 0), "label": "S0-1"}, {**piece("", 5), "label": "S0-2"}, {**piece("", 20, "S1"), "label": "S1-1"}]
    turns = [{"speaker": "S0", "start": 0, "end": 10}, {"speaker": "S0", "start": 12, "end": 20}, {"speaker": "S1", "start": 20, "end": 25}]
    for start, end, want in ((0, 4, "S0-1"), (1, 7, "S0-1"), (2.5, 7.5, "S0"), (12, 15, "S0"), (9, 15, "S0")):  # 最後は、確かめた発言が一部だけ
        assert split_speaker({"start": start, "end": end, "speaker": "S0"}, turns, pieces) == want


# --- 登録 ---------------------------------------------------------------------------------------


@pytest.fixture
def clips(tmp_path):
    for name in ("a.wav", "b.wav", "c.wav"):
        save_wav(tmp_path / "clips" / name)
    return tmp_path / "clips"


def test_T_A07_2つの会議から同じ人を登録する(tmp_path, clips):
    voices = tmp_path / "voices"
    register(voices, "会議1", "鈴木", [answer("山田さん", {"a.wav": True})], clips)
    register(voices, "会議2", "鈴木", [answer("山田", {"a.wav": True}, MIC)], clips)
    people = load_ledger(voices)["people"]
    assert [(p["id"], p["name"]) for p in people] == [("P001", "山田")]
    assert [(s["meeting"], s["type"]) for s in people[0]["samples"]] == [("会議1", LIVE), ("会議2", MIC)]
    assert all((voices / s["file"]).exists() for s in people[0]["samples"])


def test_T_A07_声は_Git_の対象外():
    for path in ("private/voices/人の台帳.json", "private/voices/samples/P001_x_0.00.wav"):
        assert subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT, check=False).returncode == 0


def test_T_A08_確定し直しても二重に登録しない(tmp_path, clips):
    voices = tmp_path / "voices"
    first = [answer("山田", {"a.wav": True, "b.wav": True, "c.wav": True})]
    register(voices, "会議1", "鈴木", first, clips)
    assert register(voices, "会議1", "鈴木", first, clips) == {"登録": 0, "付け替え": 0, "取り消し": 0, "新しい人": 0}
    files = set((voices / "samples").iterdir())
    again = answer("山田", {"a.wav": True, "b.wav": False})
    moved = {"name": "佐藤", "type": LIVE, "clips": first[0]["clips"][2:]}
    count = register(voices, "会議1", "高橋", [again, moved], clips)
    assert count == {"登録": 0, "付け替え": 1, "取り消し": 1, "新しい人": 1}
    ledger = load_ledger(voices)
    assert [(p["name"], len(p["samples"])) for p in ledger["people"]] == [("山田", 1), ("佐藤", 1)]
    assert [(h["action"], h["by"], h["meeting"], h["person"]) for h in ledger["history"][3:]] == \
        [("取り消し", "高橋", "会議1", "P001"), ("付け替え", "高橋", "会議1", "P002")]
    assert all(h["at"] for h in ledger["history"])
    assert files <= set((voices / "samples").iterdir())
    # 話者分離をやり直して区間の境目が少し動いても、同じ発言として扱う
    again["clips"] = [{**again["clips"][0], "start": 0.4, "end": 5.3}]
    assert register(voices, "会議1", "高橋", [again], clips)["登録"] == 0


def test_T_A05_登録済みの声の特徴は計算し直さない(matched, monkeypatch):
    _, voices, _ = matched
    calls = []
    references = voice_match.reference_vectors(voices, calls.append, MEETING)
    assert not calls and set(references) == {("山田", LIVE), ("佐藤", LIVE)}
    # 照合する会議から登録した声は使わない（誤った登録が自分自身と一致してしまうため）
    assert set(voice_match.reference_vectors(voices, calls.append, "前の会議1")) == {("佐藤", LIVE)}


def test_T_A08_照合をやり直しても前の候補が残る(matched):
    _, voices, run = matched
    (review_dir(voices, MEETING) / "下書き.json").write_text("[]", encoding="utf-8")
    run()
    assert (voices / "確認_old" / MEETING / "下書き.json").exists()
    assert (review_dir(voices, MEETING) / "候補.json").exists()


def test_T_A09_話者対応表に入れる():
    speakers = {"S0": {"声1": 10}, "S1": {"声2": 5}, "S2": {"声1": 5, "声2": 5}, "S3": {"声3": 9}, "S4": {"声1": 9, "声2": 1}}
    table = speaker_table(speakers, {"声1": "山田", "声2": "佐藤"})
    assert table == {"S0": "山田（声で確認）", "S1": "佐藤（声で確認）", "S2": "山田・佐藤（声で確認。混在）", "S3": "", "S4": "山田（声で確認）"}
    text = "会議名: 例\n\n[話者対応表]\nS0: \nS1: 高橋\nS2: AB（AI推定）\nS3: \n"
    assert update_table(text, table) == ("会議名: 例\n\n[話者対応表]\nS0: 山田（声で確認）\nS1: 高橋\n"
                                         "S2: 山田・佐藤（声で確認。混在）\nS3: \nS4: 山田（声で確認）\n")
    assert update_table("会議名: 例\n", table) == "会議名: 例\n"
    # 確定を取り消すと、声で確認した行だけが空欄に戻る
    assert update_table("[話者対応表]\nS0: 山田（声で確認）\nS1: 高橋\nS2: AB（AI推定）\n", {"S0": "", "S1": "", "S2": "", "S5": ""}) == \
        "[話者対応表]\nS0: \nS1: 高橋\nS2: AB（AI推定）\n"


# --- 設定と処理の流れ -----------------------------------------------------------------------------


def test_T_A10_設定の値を確かめる():
    assert {"voice_match": "使う", "voice_threshold": 0.55}.items() <= setting.load().items()  # 配布する setting.xlsx
    sheet = load_workbook(setting.SETTING)["話者分離"]
    assert {"voice_match", "voice_split", "voice_threshold"} <= {row[0].value for row in sheet.iter_rows()}
    values = dict(setting.DEFAULTS)
    assert setting.voice_match_enabled(values) and setting.voice_match_command("a.m4a", values)[-3:] == ["a.m4a", "--threshold", "0.55"]
    assert not setting.voice_match_enabled({**values, "voice_match": "使わない"})
    for wrong in (0.2, 0.95, "高い", None):
        with pytest.raises(SystemExit, match="0.3"):
            setting.voice_match_command("a.m4a", {**values, "voice_threshold": wrong})
    with pytest.raises(SystemExit, match="使わない"):
        setting.voice_match_enabled({**values, "voice_match": "はい"})


def run_steps(tmp_path: Path, monkeypatch, env: bool) -> list[str]:
    """話者分離をする会議を、各工程を偽物にして流し、動いた工程を返す。照合は必ず失敗させる。"""
    audio = tmp_path / "会議.m4a"
    audio.write_bytes(b"")
    audio.with_name("会議.会議情報.txt").write_text("話者分離: する\n会議の種類: D\n", encoding="utf-8")
    stem = tmp_path / "transcripts" / "会議"
    stem.parent.mkdir()
    done = []

    def fake_run(cmd, **_):
        done.append(cmd[1])
        return subprocess.CompletedProcess(cmd, 1 if cmd[1] == "src/voice_match.py" else 0)

    python = tmp_path / ".venv-diar" / "Scripts" / "python.exe"
    if env:
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
    monkeypatch.setattr(run_pipeline, "venv_python", lambda venv: python)
    monkeypatch.setattr(run_pipeline, "diar_python", lambda model, models: python)
    monkeypatch.setattr(run_pipeline, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(run_pipeline, "print_estimate", lambda *a: None)
    monkeypatch.setattr(run_pipeline, "keep_awake", lambda on, values=None: None)
    monkeypatch.setattr(run_pipeline.subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", str(audio)])
    run_pipeline.main()  # 照合が失敗しても止まらない
    return done


YAMADA = {"name": "山田", "samples": [{"file": "s.wav"}]}


@pytest.mark.parametrize("people, enabled, env, runs", [
    ([YAMADA], True, True, True), ([], True, True, False), ([YAMADA], False, True, False), ([YAMADA], True, False, False),
    ([{"name": "山田", "samples": []}], True, True, False),  # 画面で足しただけで声のない人（T-G06）
    ([{**YAMADA, "state": "使わない"}], True, True, False)])  # 使わないにした人だけ（T-G06）
def test_T_A10_照合の工程(people, enabled, env, runs, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_pipeline, "voice_match_enabled", lambda values: enabled)
    monkeypatch.setattr(run_pipeline, "load_ledger", lambda voices: {"people": people})
    done = run_steps(tmp_path, monkeypatch, env)  # 照合が失敗しても止まらない
    assert done == ["src/transcribe.py", "src/diarize.py", "src/fill_gaps.py"] + ["src/voice_match.py"] * runs
    out = capsys.readouterr().out
    assert "完了" in out and ("声の照合が失敗しました" in out) == runs


def test_T_A10_台帳が読めなくても文字起こしは止まらない(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_pipeline, "VOICES", tmp_path / "voices")
    (tmp_path / "voices").mkdir()
    (tmp_path / "voices" / "人の台帳.json").write_text("{壊れた", encoding="utf-8")
    monkeypatch.setattr(run_pipeline, "load_ledger", load_ledger)
    assert run_steps(tmp_path, monkeypatch, env=True) == ["src/transcribe.py", "src/diarize.py", "src/fill_gaps.py"]
    assert "人の台帳を読めない" in capsys.readouterr().out


def loaded_at_start(name: str, seen: set[str] | None = None) -> set[str]:
    """src/<name>.py を起動したときに読み込む部品の名前。src の中のファイルは、読み込み先までたどる（関数の中の import は除く）。"""
    seen = set() if seen is None else seen
    seen.add(name)
    path = ROOT / "src" / f"{name}.py"
    if path.exists():
        todo = list(ast.parse(path.read_text(encoding="utf-8")).body)
        while todo:
            node = todo.pop()
            if isinstance(node, ast.Import):
                found = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                found = [node.module]
            else:
                found = []
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    todo += ast.iter_child_nodes(node)
            for module in {f.split(".")[0] for f in found} - seen:
                loaded_at_start(module, seen)
    return seen


@pytest.mark.parametrize("name", ["voice_match", "diarize", "detect_speech"])
def test_T_A14_話者分離の環境で動く処理は_Excel_の部品を起動時に読み込まない(name):
    loaded = loaded_at_start(name)
    assert {"audio_io", "paths"} <= loaded  # 読み込み先までたどれている
    assert "openpyxl" not in loaded


def test_T_A14_openpyxl_がなくても照合のファイルを読み込める():
    code = "import sys; sys.modules['openpyxl'] = None; import voice_match"  # None を入れると import が失敗する
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT / "src", capture_output=True, check=False)
    assert done.returncode == 0, done.stderr.decode(errors="replace")


# --- 確認画面 ------------------------------------------------------------------------------------


@pytest.fixture
def screen(matched):
    audio, voices, _ = matched
    server, url = voice_review.make_server(audio, voices)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield audio, voices, server, url
    server.shutdown()
    thread.join()
    server.server_close()


def request(url: str, data=None) -> tuple[int, str]:
    body = None if data is None else json.dumps(data).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body), timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_T_A04_確定した声だけを登録する(screen):
    audio, voices, _, url = screen
    base, query = url.split("?")
    groups = read_json(review_dir(voices, MEETING) / "候補.json")["groups"]
    before = load_ledger(voices)
    answers = [{"id": g["id"], "name": g["candidate"], "type": g["type"], "clips": {c["file"]: "use" for c in g["clips"]}} for g in groups]
    answers[1]["name"], answers[2]["name"] = "", "G"
    first = groups[0]["clips"][0]["file"]
    answers[0]["clips"][first] = "skip"

    assert request(f"{base}draft?{query}", answers)[0] == 200
    assert load_ledger(voices) == before
    assert 'value="G"' in request(url)[1]

    assert request(f"{base}save?{query}", answers)[0] == 400  # 名前がない
    assert load_ledger(voices) == before
    half = json.loads(json.dumps(answers))
    half[1]["name"], half[0]["clips"][first] = "Q", ""
    assert request(f"{base}save?{query}", half)[0] == 400  # 選んでいない音声がある
    assert load_ledger(voices) == before

    answers[1]["name"] = "Q"
    status, message = request(f"{base}save?{query}", answers)
    assert status == 200 and "確定しました" in message
    samples = {p["name"]: [s for s in p["samples"] if s["meeting"] == MEETING] for p in load_ledger(voices)["people"]}
    assert {n: len(s) for n, s in samples.items()} == {"山田": 2, "佐藤": 4, "Q": 5, "G": 4}
    assert load_ledger(voices)["history"][-1]["by"] == "鈴木"
    info = audio.with_name(f"{MEETING}.会議情報.txt").read_text(encoding="utf-8")
    assert "S0: 山田（声で確認）\nS1: 高橋\nS2: 佐藤・G（声で確認。混在）" in info


def test_T_A17_確定すると文字起こしの話者を分け_確定し直すと元に戻る(matched, tmp_path):
    audio, voices, _ = matched
    folder, stem = review_dir(voices, MEETING), tmp_path / "transcripts" / MEETING
    data = read_json(folder / "候補.json")
    answers = [{"id": g["id"], "name": g["candidate"] or f"新しい人{g['id']}", "type": g["type"],
                "clips": {c["file"]: "use" for c in g["clips"]}} for g in data["groups"]]
    given = {a["id"]: a for a in answers}
    sato, other = data["held"][0]["voices"]
    sato, other = (sato, other) if given[sato]["name"] == "佐藤" else (other, sato)
    s, o = f"S2-{sato[1:]}", f"S2-{other[1:]}"

    def speakers() -> list[str]:
        return [s["speaker"] for s in read_json(Path(f"{stem}.json"))][14:]

    def table() -> dict[str, str]:
        return parse(audio.with_name(f"{MEETING}.会議情報.txt").read_text(encoding="utf-8"))["話者対応表"]

    merge(stem)
    assert set(speakers()) == {"S2"}  # 確定するまでは分けない
    diarization = Path(f"{stem}.diarization.json").read_bytes()
    voice_review.confirm(voices, audio, data, answers)
    assert speakers() == [s] * 7 + [o] * 4 + [s, "S2"]
    assert (table()[s], table()[o]) == ("佐藤（声で確認）", f"{given[other]['name']}（声で確認）")
    assert f"{s}: " in Path(f"{stem}.speakers.txt").read_text(encoding="utf-8")
    merge(stem)  # 抜けの補完などをやり直しても、分けた記号が残る
    assert speakers()[:7] == [s] * 7

    held = {"id": voice_review.HELD, "clips": {data["held"][0]["file"]: other}}  # 迷う発言を記録者が決める
    before = len(load_ledger(voices)["history"])
    voice_review.confirm(voices, audio, data, [*answers, held])
    assert speakers()[-1] == o and len(load_ledger(voices)["history"]) == before  # 登録はしない
    given[sato]["clips"][next(iter(given[sato]["clips"]))] = "skip"  # 違う人と答えた発言は、だれの声か決まっていない
    voice_review.confirm(voices, audio, data, answers)
    assert speakers().count(s) == 7 and speakers().count("S2") == 2
    with pytest.raises(ValueError, match="答えが違います"):
        voice_review.confirm(voices, audio, data, [*answers, {**held, "clips": {data["held"][0]["file"]: "声99"}}])

    wrong = json.loads(json.dumps(data))  # 照合が違う声と決めた発言でも、「この人の声」と答えればその人にする
    heard = next(c for g in wrong["groups"] if g["id"] == sato for c in g["clips"] if given[sato]["clips"][c["file"]] == "use")
    next(p for p in wrong["pieces"] if p["start"] == heard["start"])["voice"] = other
    voice_review.confirm(voices, audio, wrong, answers)
    assert speakers().count(s) == 7

    for a in answers:
        a["clips"] = dict.fromkeys(a["clips"], "skip")
    voice_review.confirm(voices, audio, data, answers)
    assert set(speakers()) == {"S2"} and not {s, o} & set(table())
    assert "S2-" not in Path(f"{stem}.speakers.txt").read_text(encoding="utf-8")
    assert Path(f"{stem}.diarization.json").read_bytes() == diarization  # 話者分離の結果は変えない


def test_T_A17_話者分離をやり直したら前の分け方を使わない(matched, tmp_path):
    stem = tmp_path / "transcripts" / MEETING
    write_json(split_path(stem), {"diarization": "前の結果", "pieces": [{**piece("声1", 0, "S0"), "label": "S0-1"}]})
    merge(stem)
    assert read_json(Path(f"{stem}.json"))[0]["speaker"] == "S0"


def test_T_A18_迷う発言は選ばなくても確定できる(matched):
    _, voices, _ = matched
    data = read_json(review_dir(voices, MEETING) / "候補.json")
    page = voice_review.page(data, [], [], "t")
    section = page.split(f'data-id="{voice_review.HELD}"')[1]
    assert section.count('type="radio"') == 3 and 'value="unknown" checked' in section
    chosen = data["held"][0]["voices"][0]
    draft = [{"id": voice_review.HELD, "clips": {data["held"][0]["file"]: chosen}}]
    assert f'value="{chosen}" checked' in voice_review.page(data, [], draft, "t")
    assert f'data-id="{voice_review.HELD}"' not in voice_review.page({**data, "held": []}, [], [], "t")


def test_T_A18_画面から迷う発言を聞いて確定する(screen):
    _, voices, _, url = screen
    base, query = url.split("?")
    data = read_json(review_dir(voices, MEETING) / "候補.json")
    file = data["held"][0]["file"]
    assert "<audio" in request(url)[1].split(f'data-id="{voice_review.HELD}"')[1]
    assert request(f"{base}clips/{quote(file)}?{query}")[0] == 200
    answers = [{"id": g["id"], "name": g["candidate"] or f"新しい人{g['id']}", "type": g["type"],
                "clips": {c["file"]: "use" for c in g["clips"]}} for g in data["groups"]]

    def save(choice: str) -> int:
        return request(f"{base}save?{query}", [*answers, {"id": voice_review.HELD, "name": "", "type": "", "clips": {file: choice}}])[0]

    before = load_ledger(voices)
    assert save("声99") == 400 and load_ledger(voices) == before  # 一覧にない声
    assert save("unknown") == 200  # 選ばなくても確定できる


def test_T_A21_既定では発言ごとに分けない(matched, tmp_path, monkeypatch, capsys):
    values = dict(setting.DEFAULTS)
    assert setting.load()["voice_split"] == values["voice_split"] == "使わない"  # 配布する setting.xlsx とコードの既定値
    assert "--split" not in setting.voice_match_command("a.m4a", values)
    assert setting.voice_match_command("a.m4a", {**values, "voice_split": "使う"})[-1] == "--split"
    with pytest.raises(SystemExit, match="使わない"):
        setting.voice_match_command("a.m4a", {**values, "voice_split": "はい"})

    audio, voices, run = matched
    stem = tmp_path / "transcripts" / MEETING
    read, original = [], voice_match.read_windows
    monkeypatch.setattr(voice_match, "read_windows", lambda audio, windows: (read.append(windows) if windows else None) or original(audio, windows))
    run(split=False)
    assert read[0] == voice_match.voice_windows(read_json(Path(f"{stem}.diarization.json"))) and len(read) == 2  # 読むのは、まとめる区間と、画面に出す音声だけ
    assert "「混ざった話者を声で分ける」を「使う」に" in capsys.readouterr().out
    data = read_json(review_dir(voices, MEETING) / "候補.json")
    assert (data["mixed"], data["split"], data["pieces"], data["held"]) == (True, False, [], [])
    hint = "「混ざった話者を声で分ける」を「使う」に"
    assert hint in voice_review.page(data, [], [], "t")
    assert hint not in voice_review.page({**data, "split": True}, [], [], "t") + voice_review.page({**data, "mixed": False}, [], [], "t")
    answers = [{"id": g["id"], "name": g["candidate"] or f"新しい人{g['id']}", "type": g["type"],
                "clips": {c["file"]: "use" for c in g["clips"]}} for g in data["groups"]]
    before = Path(f"{stem}.json").read_bytes()
    voice_review.confirm(voices, audio, data, answers)
    assert Path(f"{stem}.json").read_bytes() == before and not split_path(stem).exists()


def test_T_A21_設定を変えたら照合し直す(matched, monkeypatch):
    audio, voices, _ = matched
    path, ran = review_dir(voices, MEETING) / "候補.json", []
    monkeypatch.setattr(voice_review, "voice_match_command", lambda a: [sys.executable, "match"])
    monkeypatch.setattr(voice_review.subprocess, "run", lambda cmd, **_: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    for made, now, times in ((True, True, 0), (True, False, 1), (False, False, 0), (False, True, 1)):
        write_json(path, {**read_json(path), "split": made})
        monkeypatch.setattr(voice_review, "voice_split_enabled", lambda now=now: now)
        ran.clear()
        voice_review.ensure_candidates(audio, voices)
        assert len(ran) == times, (made, now)


def test_T_A11_合言葉を知らない要求に答えない(screen):
    _, voices, server, url = screen
    base, query = url.split("?")
    assert server.server_address[0] == "127.0.0.1"
    file = read_json(review_dir(voices, MEETING) / "候補.json")["groups"][0]["clips"][0]["file"]
    file = quote(file)
    assert request(f"{base}clips/{file}?{query}")[0] == 200
    part = urllib.request.Request(f"{base}clips/{file}?{query}", headers={"Range": "bytes=4-7"})  # 再生の位置を動かしたとき
    with urllib.request.urlopen(part, timeout=10) as r:
        assert (r.status, r.headers["Content-Range"], len(r.read())) == (206, "bytes 4-7/32044", 4)
    for path in (base, f"{base}?t=x", f"{base}clips/{file}", f"{base}clips/{quote('../候補.json', safe='')}?{query}"):
        assert request(path)[0] == 404
    assert request(f"{base}save?t=x", [])[0] == 404


def test_T_A04_古い候補では確認画面を開かない(matched, tmp_path, monkeypatch):
    audio, voices, _ = matched
    stem, ran = tmp_path / "transcripts" / MEETING, []
    monkeypatch.setattr(voice_review, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(voice_review, "voice_match_command", lambda a: [sys.executable, "match"])
    monkeypatch.setattr(voice_review.subprocess, "run", lambda cmd, **_: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    voice_review.ensure_candidates(audio, voices)
    assert not ran
    path = review_dir(voices, MEETING) / "候補.json"
    data = read_json(path)
    write_json(path, {k: v for k, v in data.items() if k not in ("split", "pieces", "held")})  # 前の版で作った候補
    voice_review.ensure_candidates(audio, voices)
    assert len(ran) == 1
    write_json(path, data)
    ran.clear()
    Path(f"{stem}.diarization.json").write_text("[]", encoding="utf-8")  # 話者分離をやり直した
    voice_review.ensure_candidates(audio, voices)
    assert len(ran) == 1
    monkeypatch.setattr(voice_review, "voice_match_command", lambda a: [str(tmp_path / ".venv-diar/Scripts/python.exe")])
    with pytest.raises(SystemExit, match=".venv-diar"):
        voice_review.ensure_candidates(audio, voices)


def test_T_A09_話者対応表がなければ画面で知らせる(screen):
    audio, voices, _, url = screen
    audio.with_name(f"{MEETING}.会議情報.txt").unlink()
    groups = read_json(review_dir(voices, MEETING) / "候補.json")["groups"]
    answers = [{"id": g["id"], "name": "", "type": g["type"], "clips": {c["file"]: "skip" for c in g["clips"]}} for g in groups]
    status, message = request(url.replace("/?", "/save?"), answers)
    assert status == 200 and "会議情報に入れていません" in message


def test_T_A04_ファイルに書けなければ理由を返す(screen, monkeypatch):
    _, _, _, url = screen

    def locked(*_):
        raise PermissionError("使用中")

    monkeypatch.setattr(voice_review, "write_json", locked)
    status, message = request(url.replace("/?", "/draft?"), [])
    assert status == 500 and "使用中" in message
