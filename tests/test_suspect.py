"""作られた文らしい文に印を付けるテスト（GitHub Issue #1。テスト指示書 T-N06・T-N08〜T-N10・T-N12）。録音もモデルも使わない。"""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import check_coverage
import check_evidence
import fill_gaps
import import_text
import meeting_info
import run_pipeline
import setting
import suspect
from merge_speakers import MARK, plain_lines, speaker_lines

WHOLE = (None, None)


def seg(text, logprob=None, start=100.0, filled=True, speaker="A"):
    s = {"start": start, "end": start + 2.0, "text": text, "speaker": speaker}
    if logprob is not None:
        s["avg_logprob"] = logprob
    if filled:
        s["filled"] = True
    return s


def opts(**values):
    return suspect.options({**setting.DEFAULTS, **values})


def marked(segments, meeting=WHOLE, audio=None, **values):
    suspect.mark(segments, meeting, opts(**values), audio)
    return [s["text"] for s in segments if s.get("suspect")]


def samples():
    return [
        seg("意味の通らない文", -1.5),
        seg("確かに", -1.05),  # 小さい声の短い返事
        seg("①の自信のない文", -1.5, filled=False),
        seg("ご視聴ありがとうございました。", -0.06, filled=False),
        seg("値のない文"),
    ]


def test_T_N06_marks_only_matching_sentences_and_keeps_text():
    segments = samples()
    assert marked(segments) == ["意味の通らない文", "ご視聴ありがとうございました。"]
    assert not any(s.get("omitted") for s in segments)
    assert [{k: v for k, v in s.items() if k not in suspect.FLAGS} for s in segments] == samples()
    text = plain_lines(segments)
    assert text.count("\n") == len(segments)
    assert f"[00:01:40] {MARK}意味の通らない文\n[00:01:40] 確かに\n" in text
    assert speaker_lines(segments) == (f"[00:01:40] A: {MARK}意味の通らない文 確かに ①の自信のない文 "
                                       f"{MARK}ご視聴ありがとうございました。 値のない文\n")


def test_T_N06_marking_again_clears_old_marks():
    segments = [{**seg("普通の発言", -0.2), "suspect": True, "omitted": True}]
    assert marked(segments) == []
    assert segments == [seg("普通の発言", -0.2)]


@pytest.mark.parametrize("start, where", [(0, "前"), (59, "中"), (60, "中"), (200, "中"), (299, "中"), (300, "後")])
def test_T_N08_meeting_and_outside_use_their_own_limits(start, where):
    """会議は 60〜300秒。文の長さは2秒。境目をまたぐ文は会議中の基準を使う。"""
    s = seg("文", -0.9, start=start, filled=False)
    marked([s], meeting=(60.0, 300.0))
    assert bool(s.get("suspect")) == bool(s.get("omitted")) == (where != "中")
    assert (plain_lines([s]).strip() == "") == (where != "中")  # 前後の印の付いた文は議事録に渡さない
    s = seg("文", -0.9, start=start, filled=False)
    assert marked([s]) == []  # 開始・終了が分からなければ、全体が会議中


def test_T_N08_meeting_range_from_info_file(tmp_path, monkeypatch):
    info = tmp_path / "x.会議情報.txt"
    assert meeting_info.meeting_range(info) == WHOLE
    blank = meeting_info.template(tmp_path / "x.m4a", [], "A")
    info.write_text(blank, encoding="utf-8")
    assert meeting_info.meeting_range(info) == WHOLE

    def write(start, end):
        info.write_text(blank.replace("会議の開始位置: ", f"会議の開始位置: {start}").replace("会議の終了位置: ", f"会議の終了位置: {end}"),
                        encoding="utf-8")
        return meeting_info.meeting_range(info)

    assert write("4:40", "1:02:30") == (280.0, 3750.0)
    assert write("4：40", "") == (280.0, None)
    values = meeting_info.parse(info.read_text(encoding="utf-8"))
    assert "会議の開始位置: 4：40\n" in meeting_info.template(tmp_path / "x.m4a", [], "A", values)  # reformat で引き継ぐ
    for bad in (("16時30分", ""), ("4:75", ""), ("1:75:00", ""), ("5:00", "4:00")):
        with pytest.raises(SystemExit, match="会議の"):
            write(*bad)
    write("16:30", "")  # 時計の時刻の書き間違い（10分の録音）
    with pytest.raises(SystemExit, match="録音の長さ（10分）"):
        meeting_info.check_meeting_range(info, 600.0)


def test_T_N08_reused_transcript_keeps_confidence(tmp_path):
    """①をやり直さずに前の文字起こしを使うときも、自信の度合いを引き継いで印を付けられる。"""
    src, dst = tmp_path / "old", tmp_path / "new"
    src.with_suffix(".srt").write_text("1\n00:00:01,050 --> 00:00:03,000\n雑音の文\n\n2\n00:00:05,000 --> 00:00:06,000\n置き換わった文\n",
                                       encoding="utf-8")
    old = [seg("雑音の文", -0.9, start=1.0512, filled=False), seg("置き換わった文", -0.9, start=5.0)]
    src.with_suffix(".json").write_text(json.dumps(old), encoding="utf-8")
    Path(f"{src}.meta.json").write_text('{"suspect": {}}', encoding="utf-8")
    run_pipeline.reuse_srt(src, dst)
    first, second = json.loads(dst.with_suffix(".json").read_text(encoding="utf-8"))
    assert first["avg_logprob"] == -0.9 and "avg_logprob" not in second
    assert marked([first, second], (60.0, None)) == ["雑音の文"]


def test_T_N09_every_setting_changes_the_marks():
    assert marked(samples(), suspect_mark="付けない") == []
    assert "確かに" in marked(samples(), suspect_logprob_in=-1.0)
    assert "①の自信のない文" in marked(samples(), suspect_target_in="すべての文")
    assert marked(samples(), suspect_keep_chars=8) == ["ご視聴ありがとうございました。"]
    assert marked(samples(), suspect_phrases="なし") == ["意味の通らない文"]
    assert "確かに" in marked(samples(), suspect_phrases="おやすみなさい、確かに")
    before = (200.0, None)
    assert "確かに" in marked(samples(), before)
    assert "確かに" not in marked(samples(), before, suspect_logprob_out=-1.2)
    assert "①の自信のない文" not in marked(samples(), before, suspect_target_out="補完した文だけ")


def test_T_N09_snr_step_moves_the_limit():
    """雑音の床に近い小さい声の文ほど印が付きやすく、大きい声の文ほど付きにくい。"""
    rate = suspect.SAMPLE_RATE
    audio = np.full(rate * 60, 0.001, dtype=np.float32)
    audio[rate * 10 : rate * 12] = 0.002  # 差 6dB
    audio[rate * 20 : rate * 22] = 0.1  # 差 40dB
    quiet, loud = seg("小さい声", -0.9, start=10), seg("大きい声", -1.2, start=20)
    assert marked([quiet, loud]) == ["大きい声"]
    assert marked([quiet, loud], audio=audio, suspect_snr_step=0.03) == ["小さい声"]
    audio[rate * 30 :] = 0.0  # 無音処理で消された部分は、雑音の床に数えない
    assert marked([quiet, loud], audio=audio, suspect_snr_step=0.03) == ["小さい声"]
    assert marked([seg("。", -2.0)]) == ["。"]  # 0文字以下は「使わない」


@pytest.mark.parametrize("key, value", [("suspect_logprob_in", 0.5), ("suspect_logprob_out", -6), ("suspect_snr_step", 0.5),
                                        ("suspect_keep_chars", 2.5), ("suspect_mark", "はい"), ("suspect_target_in", "全部")])
def test_T_N09_bad_value_stops(key, value):
    with pytest.raises(SystemExit, match=f"{key}.*今の値 {value}"):
        opts(**{key: value})


def test_T_N09_fill_gaps_records_settings_and_consumers_follow_marks(tmp_path, monkeypatch):
    """③の最後に印が付き、使った値が .meta.json に残る。話者の対応付けと自己点検も印に従う。"""
    stem = tmp_path / "x"
    segments = [seg("会議前の雑音の文", -0.9, start=0, filled=False), seg("重要な決定の発言", -0.2, start=100, filled=False)]
    stem.with_suffix(".json").write_text(json.dumps(segments), encoding="utf-8")
    Path(f"{stem}.meta.json").write_text("{}", encoding="utf-8")
    Path(f"{stem}.speech.json").write_text("[]", encoding="utf-8")
    Path(f"{stem}.会議情報.txt").write_text("会議の開始位置: 1:00\n", encoding="utf-8")
    monkeypatch.setattr(fill_gaps, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(fill_gaps, "_SETTING", setting.DEFAULTS)  # setting.xlsx の調整に左右されないようにする
    monkeypatch.setattr(fill_gaps, "SUSPECT", opts())
    monkeypatch.setattr("sys.argv", ["fill_gaps.py", str(tmp_path / "x.m4a"), "--no-diarize"])
    fill_gaps.main()

    meta = json.loads(Path(f"{stem}.meta.json").read_text(encoding="utf-8"))["suspect"]
    assert meta == {"settings": {k: v for k, v in setting.DEFAULTS.items() if k.startswith("suspect_")},
                    "meeting_range": [60.0, None], "marked": 1, "omitted": 1}
    assert len(json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))) == 2
    for suffix in (".txt", ".speakers.txt"):
        assert Path(f"{stem}{suffix}").read_text(encoding="utf-8") == "[00:01:40] 重要な決定の発言\n"

    Path(f"{stem}.text.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(import_text, "transcript_stem", lambda name: stem)
    import_text.cmd_align("x")
    assert Path(f"{stem}.speakers.txt").read_text(encoding="utf-8") == "[00:01:40] 不明: 重要な決定の発言\n"

    minutes = tmp_path / "x_議事録.md"
    minutes.write_text("# 題名\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_coverage.py", str(stem.with_suffix(".json")), str(minutes)])
    check_coverage.main()
    report = minutes.with_suffix(".check.md").read_text(encoding="utf-8")
    assert "重要な決定の発言" in report and "会議前の雑音の文" not in report
    check_evidence.run(stem.with_suffix(".json"), minutes)
    assert "会議前の雑音の文" not in minutes.with_suffix(".evidence.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("shortest, expected", [(None, [(20, 23)]), (1.0, [(0, 2), (20, 23)])])
def test_T_N10_shortest_gap_follows_setting(shortest, expected, monkeypatch):
    values = {"gap_min_span_sec": shortest or setting.DEFAULTS["gap_min_span_sec"]}  # 空欄なら既定値（T-V02）
    monkeypatch.setattr(fill_gaps, "MIN_SPAN", setting.number("gap_min_span_sec", values))
    turns = [{"start": 0, "end": 2}, {"start": 10, "end": 10.4}, {"start": 20, "end": 23}]
    assert fill_gaps.speech_spans(turns) == expected


def test_T_N08_pipeline_checks_meeting_range_before_transcribing(tmp_path, monkeypatch):
    """会議の位置の書き方の誤りは、①文字起こしを始める前に止める。"""
    import run_pipeline

    audio = tmp_path / "会議.m4a"
    audio.write_bytes(b"")
    audio.with_name("会議.会議情報.txt").write_text("話者分離: しない\n会議の開始位置: 16時30分\n", encoding="utf-8")
    monkeypatch.setattr(run_pipeline, "transcript_stem", lambda name: tmp_path / name)
    monkeypatch.setattr(run_pipeline, "print_estimate", lambda *a: None)
    monkeypatch.setattr(run_pipeline.subprocess, "run", lambda *a, **k: pytest.fail("①を始めてしまった"))
    monkeypatch.setattr("sys.argv", ["run_pipeline.py", str(audio)])
    with pytest.raises(SystemExit, match="会議の開始位置"):
        run_pipeline.main()


@pytest.mark.parametrize("limit, done", [(0, ["追加", "追加", "置換"]), (1, ["追加"])])
def test_T_N12_limit_stops_after_longest_spans(limit, done, tmp_path, monkeypatch, capsys):
    """1区間に70秒かかるとき、上限1分なら一番長い区間だけ直す。直さなかった疎な文は元の文が残る。"""
    stem = tmp_path / "x"
    segments = [{"id": 1, "start": 0.0, "end": 12.0, "text": "短い文"}]  # 疎な文（12秒で3文字）
    stem.with_suffix(".json").write_text(json.dumps(segments), encoding="utf-8")
    Path(f"{stem}.meta.json").write_text("{}", encoding="utf-8")
    spans = [(0, 5), (20, 24), (30, 50)]
    Path(f"{stem}.speech.json").write_text(json.dumps([{"start": s, "end": e, "speaker": "S"} for s, e in spans]), encoding="utf-8")
    clock = [0.0]

    class SlowModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            clock[0] += 70
            return iter([SimpleNamespace(start=0.0, end=2.0, text="直した文", no_speech_prob=0.1, avg_logprob=-0.2,
                                         compression_ratio=1.0)]), None

    monkeypatch.setattr(fill_gaps, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(fill_gaps, "WhisperModel", SlowModel)
    monkeypatch.setattr(fill_gaps, "load_audio", lambda path: np.zeros(16000 * 60, dtype=np.float32))
    monkeypatch.setattr(fill_gaps, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(fill_gaps, "LIMIT_MIN", setting.number("gap_limit_min", {"gap_limit_min": limit}))
    monkeypatch.setattr("sys.argv", ["fill_gaps.py", str(tmp_path / "x.m4a"), "--no-diarize"])
    fill_gaps.main()

    texts = [s["text"] for s in json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))]
    gap = json.loads(Path(f"{stem}.meta.json").read_text(encoding="utf-8"))["gap_fill"]
    assert sorted(kind for _, _, kind in gap["spans"]) == sorted(done)
    assert gap["settings"]["gap_limit_min"] == limit
    out = capsys.readouterr().out
    if limit:
        assert texts == ["短い文", "直した文"]
        assert gap["spans"][0][0] == "00:00:30"  # 一番長い区間
        assert gap["skipped_by_limit"] == [["00:00:00", "00:00:05"], ["00:00:20", "00:00:24"]]
        assert "00:00:20-00:00:24" in out and "直していません" in out
    else:
        assert texts == ["直した文"] * 3 and gap["skipped_by_limit"] == [] and "直していません" not in out
