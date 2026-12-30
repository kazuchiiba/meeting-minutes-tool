"""処理の再開とエラーコードのテスト（テスト指示書 9章 T-R01〜T-R16。GitHub Issue #73）。

Whisper・話者分離・録音は使わない。工程のプログラムは、出力の形だけをまねた偽物に置き換える。
"""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import errors
import fill_gaps
import merge_speakers
import new_meeting
import resume
import run_pipeline
import run_queue
import run_status
import setting
import suspect
import transcribe
from errors import CODES, ToolError

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
ROWS = [{"id": 1, "start": 0.0, "end": 4.0, "text": "最初の文"}, {"id": 2, "start": 5.0, "end": 9.0, "text": "次の文"}]


def read(path) -> dict | list:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, data) -> None:
    Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class Pipeline:
    """run_pipeline を一時フォルダで動かす。工程は出力の形だけをまね、動いた工程の名前を done に残す。"""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.audio = tmp_path / "input" / "会議.m4a"
        self.audio.parent.mkdir()
        self.audio.write_bytes(b"0123")
        self.info = self.audio.with_name("会議.会議情報.txt")
        self.info.write_text("話者分離: する\n", encoding="utf-8")
        self.folder = tmp_path / "transcripts"
        self.values = dict(setting.DEFAULTS, voice_match="使わない")
        self.fail, self.done, self.commands = {}, [], []
        self.monkeypatch = monkeypatch
        python = tmp_path / "python.exe"
        python.touch()
        for module in (setting, resume, run_pipeline):
            if hasattr(module, "load"):
                monkeypatch.setattr(module, "load", lambda *a: dict(self.values))
            if hasattr(module, "diar_models"):
                monkeypatch.setattr(module, "diar_models", lambda *a: dict(setting.DEFAULT_DIAR_MODELS))
        monkeypatch.setattr(run_pipeline, "venv_python", lambda venv: python)
        monkeypatch.setattr(run_pipeline, "transcript_stem", self.stem)
        monkeypatch.setattr(run_pipeline, "TRANSCRIPTS", self.folder)
        monkeypatch.setattr(run_queue, "LOGS", tmp_path / "logs")
        monkeypatch.setattr(run_pipeline, "print_estimate", lambda *a: None)
        monkeypatch.setattr(run_pipeline, "keep_awake", lambda *a: None)
        monkeypatch.setattr(run_pipeline, "audio_seconds", lambda path: 60.0)
        monkeypatch.setattr(run_pipeline.subprocess, "run", self.step)

    def stem(self, name: str = "会議") -> Path:
        (self.folder / name).mkdir(parents=True, exist_ok=True)
        return self.folder / name / name

    def step(self, cmd, env, **_):
        program = Path(cmd[1]).stem
        self.done.append(program)
        self.commands.append(cmd)
        if program in self.fail:
            failure = self.fail[program]
            if isinstance(failure, BaseException):
                raise failure
            if isinstance(failure, dict):
                write(env[errors.STEP_FILE], failure)
                return SimpleNamespace(returncode=1)
            return SimpleNamespace(returncode=failure)
        named = cmd[cmd.index("--name") + 1] if "--name" in cmd else None  # 本物の工程と同じく、--name の出力先に書く
        stem = self.stem(named or (Path(cmd[2]).stem if cmd[2].endswith(".m4a") else "会議"))
        if program == "transcribe":
            resume.write_first(stem, ROWS)
            stem.with_suffix(".srt").write_text(
                "1\n00:00:00,000 --> 00:00:04,000\n最初の文\n\n2\n00:00:05,000 --> 00:00:09,000\n次の文\n", encoding="utf-8")
            write(f"{stem}.meta.json", {"settings": setting.whisper_options(self.values), "hotwords": None})
        elif program in ("diarize", "detect_speech"):
            key, file = ("diarization", ".diarization.json") if program == "diarize" else ("speech_detection", ".speech.json")
            write(f"{stem}{file}", [{"start": 0.0, "end": 9.0, "speaker": "SPEAKER_00"}])
            write(f"{stem}.meta.json", {**read(f"{stem}.meta.json"), key: {}})
        elif program == "fill_gaps":
            rows = [{**r, "filled": True} if r["id"] == 2 else r for r in resume.first_result(stem)]
            merge_speakers.write_work(stem, rows)
            Path(f"{stem}.speakers.txt").write_text("[00:00:00] SPEAKER_00: 最初の文 次の文\n", encoding="utf-8")
            write(f"{stem}.meta.json", {**read(f"{stem}.meta.json"), "gap_fill": {}, "suspect": {}})
        return SimpleNamespace(returncode=0)

    def run(self, *options: str) -> list[str]:
        """一括実行を1回行い、動いた工程の名前を返す。"""
        self.done.clear()
        self.commands.clear()
        self.main(str(self.audio), *options)
        return list(self.done)

    def main(self, *args: str) -> None:
        self.monkeypatch.setattr(sys, "argv", ["run_pipeline.py", *args])
        run_pipeline.main()

    def stop(self, *options: str) -> ToolError:
        with pytest.raises(ToolError) as e:
            self.run(*options)
        return e.value

    @property
    def runs(self) -> list[dict]:
        return read(f"{self.stem()}.status.json")["runs"]


@pytest.fixture
def pipe(tmp_path, monkeypatch):
    return Pipeline(tmp_path, monkeypatch)


ALL = ["transcribe", "diarize", "fill_gaps"]


# ---------------------------------------------------------------- 状態の記録


def test_T_R01_status_keeps_every_run(pipe):
    pipe.run("--speakers", "3")
    (run,) = pipe.runs
    assert [(s["step"], s["state"]) for s in run["steps"]] == [("① 文字起こし", "済"), ("② 話者分離", "済"), ("③ 抜けの補完", "済")]
    assert all(s["start"] and s["end"] and s["settings"] for s in run["steps"]) and run["end"] and "error" not in run
    assert (pipe.folder / "会議" / "会議.timing.json").exists()
    pipe.run()
    assert len(pipe.runs) == 2 and pipe.runs[0] == run  # 前の実行の分は変わらない


def test_T_R01_waiting_and_failed(pipe):
    pipe.fail = {"diarize": {"code": "S301", "message": "メモリが足りません"}}
    assert pipe.stop().error_code == "S301"
    (run,) = pipe.runs
    assert [s["state"] for s in run["steps"]] == ["済", "失敗", "未着手"]
    assert run["steps"][1]["code"] == "S301" and run["steps"][1]["message"] == "メモリが足りません"


def test_T_R02_record_trouble_does_not_stop_the_work(pipe, monkeypatch, capsys):
    def locked(path, data):
        raise PermissionError("使用中")

    with monkeypatch.context() as m:
        m.setattr(run_status, "write_json", locked)
        assert pipe.run() == ALL
    assert "処理の記録を書けませんでした" in capsys.readouterr().out
    status = Path(f"{pipe.stem()}.status.json")
    status.write_text('{"runs": [', encoding="utf-8")  # 壊れた記録は、消さずに移す
    assert pipe.run() == ALL
    assert len(pipe.runs) == 1 and list((status.parent / "old").rglob("*.status*"))


def test_T_R03_alive_and_stopped():
    code = "import json,sys;sys.path.insert(0,sys.argv[1]);import run_status as r;print(json.dumps(r.process_id()),flush=True);sys.stdin.read()"
    child = subprocess.Popen([sys.executable, "-c", code, str(SRC)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    process = json.loads(child.stdout.readline())
    assert run_status.alive(process)
    assert not run_status.alive({**process, "started": (process["started"] or 0) + 1}) or os.name != "nt"  # 番号の使い回し
    child.communicate("")
    assert not run_status.alive(process)


def stopped_run(pipe, process: dict) -> None:
    """②の途中でプログラムごと止まった記録を作る。"""
    pipe.fail = {"diarize": 1}
    pipe.stop()
    pipe.fail = {}
    runs = pipe.runs
    runs[-1]["process"] = process
    del runs[-1]["end"], runs[-1]["error"]
    step = runs[-1]["steps"][1]
    runs[-1]["steps"][1] = {"step": step["step"], "state": "処理中", "start": "2026-12-14T10:00:00"}
    write(f"{pipe.stem()}.status.json", {"runs": runs})


def test_T_R03_stopped_step_becomes_R101(pipe):
    stopped_run(pipe, {"pid": 999999, "started": 1})
    assert pipe.run("--resume") == ALL[1:]
    before, after = pipe.runs
    assert before["error"]["code"] == before["steps"][1]["code"] == "R101"
    assert [s["state"] for s in after["steps"]] == ["済"] * 3


@pytest.mark.parametrize("where", ["一括実行", "工程"])
def test_T_R03_same_recording_is_not_started_twice(pipe, where):
    me, dead = run_status.process_id(), {"pid": 999999, "started": 1}
    stopped_run(pipe, me if where == "一括実行" else dead)
    if where == "工程":  # 一括実行だけが止まり、工程のプログラムが残っているとき
        write(f"{pipe.stem()}.step.json", {"process": me})
    before = pipe.runs
    for options in ([], ["--resume"], ["--from", "2"]):
        assert pipe.stop(*options).error_code == "R103"
        assert pipe.done == []
    assert pipe.runs == before


def test_T_R03_step_finished_after_pipeline_stopped(pipe):
    """一括実行だけが止まり、工程は最後まで終わったとき。終わった工程はやり直さない。"""
    pipe.run()
    dead = {"pid": 999999, "started": 1}
    runs = pipe.runs
    runs[-1]["process"] = dead
    del runs[-1]["end"]
    del runs[-1]["steps"][1]["end"]
    runs[-1]["steps"][1]["state"], runs[-1]["steps"][2] = "処理中", {"step": "③ 抜けの補完", "state": "未着手"}
    write(f"{pipe.stem()}.status.json", {"runs": runs})
    write(f"{pipe.stem()}.step.json", {"process": dead, "end": "2026-12-14T12:00:00"})
    assert pipe.run("--resume") == ["fill_gaps"]
    assert pipe.runs[0]["steps"][1]["state"] == "済" and pipe.runs[0]["error"]["code"] == "R101"


# ---------------------------------------------------------------- 続きからの再開とやり直し


@pytest.mark.parametrize("failed, rest", [("transcribe", ALL), ("diarize", ALL[1:]), ("fill_gaps", ALL[2:])])
def test_T_R04_resume_skips_finished_steps(pipe, failed, rest):
    pipe.fail = {failed: 1}
    pipe.stop()
    pipe.fail = {}
    assert pipe.run("--resume") == rest
    assert ("--resume" in pipe.commands[0]) == (failed == "transcribe")  # ①は途中の結果から続ける
    assert read(f"{pipe.stem()}.json")[1]["filled"]
    assert pipe.run("--resume") == []  # 全部済んでいる


@pytest.mark.parametrize("key, value, rest, shown", [
    ("whisper_beam_size", 3, ALL, "5 → 3"),
    ("diar_shift_sec", 1.0, ALL[1:], "→"),
    ("gap_min_span_sec", 2.0, ALL[2:], "3.0 → 2.0"),
    ("review_agent", "使わない", [], ""),  # ①〜③に関係のない設定
])
def test_T_R04_changed_setting_restarts_from_that_step(pipe, capsys, key, value, rest, shown):
    pipe.run()
    assert pipe.values[key] != value
    pipe.values[key] = value
    capsys.readouterr()
    assert pipe.run("--resume") == rest
    assert shown in capsys.readouterr().out


def test_T_R04_speakers_recording_and_meeting_range(pipe, capsys):
    pipe.run("--speakers", "2")
    assert pipe.run("--speakers", "3", "--resume") == ALL[1:]
    assert "参加人数（2 → 3）" in capsys.readouterr().out
    pipe.info.write_text("話者分離: する\n会議の開始位置: 0:10\n", encoding="utf-8")
    assert pipe.run("--speakers", "3", "--resume") == ALL[2:]
    assert re.search(r"会議の開始・終了（.+ → .*10\.0.*）", capsys.readouterr().out)
    pipe.audio.write_bytes(b"another recording")
    assert pipe.run("--speakers", "3", "--resume") == ALL
    assert re.search(r"録音（.+ → .+）", capsys.readouterr().out)


@pytest.mark.parametrize("option", [["--resume"], ["--from", "3"]])
@pytest.mark.parametrize("content, code", [(None, "A102"), ('[{"start"', "A102"), ('[{"start": 500, "end": 501}]', "A202")])
def test_T_R05_unusable_result_goes_back(pipe, capsys, option, content, code):
    pipe.fail = {"fill_gaps": 1}
    pipe.stop()
    pipe.fail = {}
    result = Path(f"{pipe.stem()}.diarization.json")
    if content is None:
        result.rename(result.with_suffix(".bak"))
    else:
        result.write_text(content, encoding="utf-8")
    assert pipe.run(*option) == ALL[1:]
    assert code in capsys.readouterr().out
    assert code in pipe.runs[-1]["reason"]


@pytest.mark.parametrize("start, rest", [("1", ALL), ("2", ALL[1:]), ("3", ALL[2:])])
def test_T_R06_redo_from_step_keeps_previous_results(pipe, start, rest):
    pipe.run()
    stem = pipe.stem()
    files = {f.name: f.read_bytes() for f in stem.parent.iterdir() if f.is_file()}
    assert pipe.run("--from", start) == rest
    (old,) = (stem.parent / "old").iterdir()
    moved = {f.name: f.read_bytes() for f in old.iterdir()}
    assert moved and all(files[name] == data for name, data in moved.items())
    expected = {"会議.json", "会議.txt", "会議.speakers.txt", "会議.meta.json", "会議.timing.json"}
    expected |= {"会議.diarization.json"} if start != "3" else set()
    expected |= {"会議.whisper.json", "会議.srt"} if start == "1" else set()
    assert set(moved) == expected
    assert read(f"{stem}.whisper.json") == ROWS
    assert set(read(f"{stem}.meta.json")) == {"settings", "hotwords", "diarization", "gap_fill", "suspect"}


def test_T_R06_without_diarization(pipe):
    """話者分離をしない会議では、②は区間検出のこと。"""
    pipe.info.write_text("話者分離: しない\n", encoding="utf-8")
    steps = ["transcribe", "detect_speech", "fill_gaps"]
    assert pipe.run() == steps
    assert pipe.run("--from", "2") == steps[1:]
    assert pipe.run("--from", "3") == steps[2:]
    assert pipe.run("--from", "1") == steps
    pipe.fail = {"fill_gaps": 1}
    pipe.stop("--from", "1")
    pipe.fail = {}
    assert pipe.run("--resume") == steps[2:]
    pipe.values["whisper_beam_size"] = 3
    assert pipe.run("--resume") == steps


def test_T_R06_resume_without_record_moves_old_results(pipe):
    """記録を残す前の会議で「続きから」を指定すると、①から始め、前の結果は移して残す。"""
    pipe.run()
    Path(f"{pipe.stem()}.status.json").rename(pipe.folder / "前の記録")
    assert pipe.run("--resume") == ALL
    assert list((pipe.folder / "会議" / "old").glob("*/会議.whisper.json"))


def test_T_R05_failed_rerun_is_not_mixed_with_older_result(pipe):
    """やり直しの②が失敗したら、残っている前の②の結果は③に使わない。"""
    pipe.run("--speakers", "2")
    pipe.fail = {"diarize": 1}
    pipe.stop("--speakers", "4")
    pipe.fail = {}
    assert pipe.run("--speakers", "4", "--from", "3") == ALL[1:]


def test_T_R04_reused_transcription_is_kept(pipe):
    """前の文字起こしを再利用した会議では、再利用の前から違っていた設定で①をやり直さない。"""
    pipe.info.write_text("話者分離: しない\n", encoding="utf-8")
    pipe.run()
    pipe.values["whisper_beam_size"] = 3
    pipe.fail = {"fill_gaps": 1}
    pipe.stop()
    pipe.fail = {}
    first = pipe.runs[-1]["steps"][0]
    assert first["made_with"]["探索の幅"] == 5 and first["settings"]["探索の幅"] == 3
    assert pipe.run("--resume") == ["fill_gaps"]


def test_T_R24_reused_transcription_without_record(pipe, monkeypatch):
    """前の文字起こしがある録音を、記録のない別の名前で処理する（GitHub Issue #89）。"""
    pipe.info.write_text("話者分離: しない\n", encoding="utf-8")
    source = pipe.stem()
    resume.write_first(source, ROWS)
    source.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:04,000\n最初の文\n", encoding="utf-8")
    monkeypatch.setattr(run_pipeline, "transcript_stem", lambda name: pipe.stem(name))
    for _ in range(2):
        pipe.run("--name", "別の名前")
        assert "transcribe" not in pipe.done
        run = read(pipe.stem("別の名前").with_suffix(".status.json"))["runs"][-1]
        assert "error" not in run and run["end"] and [s["state"] for s in run["steps"]] == ["済"] * len(run["steps"])
        assert run["steps"][0]["reused"]


def test_T_R04_participants_filled_by_tool_are_not_a_change(pipe, monkeypatch):
    """テキストの話者名を参加者欄に入れたことで渡す語が変わっても、①をやり直さない。"""
    pipe.audio.with_suffix(".vtt").write_text("WEBVTT\n", encoding="utf-8")
    monkeypatch.setattr(run_pipeline, "whisper_hotwords", lambda info: (info.read_text(encoding="utf-8"), "渡す"))
    monkeypatch.setattr(run_pipeline, "fill_participants", lambda info, names: info.write_text("参加者: 山田\n", encoding="utf-8"))
    step = pipe.step

    def with_text(cmd, **kwargs):
        if cmd[1].endswith("import_text.py"):
            write(f"{pipe.stem()}.text.json", [{"start": 0.0, "speaker": "山田"}])
        return step(cmd, **kwargs)

    monkeypatch.setattr(run_pipeline.subprocess, "run", with_text)
    assert pipe.run()[0] == "transcribe"
    pipe.values["gap_min_span_sec"] = 2.0
    assert "transcribe" not in pipe.run("--resume")
    Path(f"{pipe.stem()}.status.json").rename(pipe.folder / "前の記録")  # 記録を残す前の会議
    assert "transcribe" not in pipe.run("--from", "3")


def test_T_R05_clock_times_in_text_are_not_a_mismatch(tmp_path):
    """テキストの時刻が時計の時刻（16:30:05 など）でも、録音と合わないとはみなさない。"""
    write(tmp_path / "x.text.json", [{"start": 59405.0, "speaker": "A", "text": "x"}])
    assert resume.broken("テキストの取り込み", tmp_path / "x", 60) is None


def test_T_R02_waits_for_a_file_in_use(monkeypatch):
    import paths

    tries = []

    def busy():
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError("使用中")
        return "済"

    monkeypatch.setattr(paths.time, "sleep", lambda sec: None)
    assert paths.patiently(busy) == "済" and len(tries) == 3


def test_T_R07_names_with_dots(tmp_path):
    """名前に「.」があっても、前の結果を残し、読める。"""
    stem = tmp_path / "2026.01.05_定例"
    resume.write_first(stem, ROWS)
    assert resume.broken("① 文字起こし", stem, 60) is None
    Path(f"{stem}.speakers.txt").write_text("x", encoding="utf-8")
    assert resume.broken("③ 抜けの補完", stem, 60) is None
    text = stem.with_suffix(".json").read_text(encoding="utf-8")
    folder = resume.clear(stem, ["① 文字起こし", "② 話者分離", "③ 抜けの補完"], keep_partial=False)
    assert (folder / stem.with_suffix(".json").name).read_text(encoding="utf-8") == text


class OneLineModel:
    def __init__(self, *args, **kwargs):
        pass

    def transcribe(self, audio, **kwargs):
        seg = SimpleNamespace(start=0.0, end=2.0, text="直した文", no_speech_prob=0.1, avg_logprob=-0.2, compression_ratio=1.0)
        return iter([seg]), SimpleNamespace(duration=1.0)


@pytest.mark.parametrize("legacy", [False, True])
def test_T_R07_fill_gaps_always_starts_from_first_result(tmp_path, monkeypatch, legacy):
    """③が置き換えた文があっても、やり直すと1回目と同じ結果になる。元の結果を残す前の会議では .srt から作る。"""
    stem = tmp_path / "x"
    rows = [{"id": 1, "start": 0.0, "end": 12.0, "text": "短い文"}, {"id": 2, "start": 20.0, "end": 22.0, "text": "そのままの文です"}]
    resume.write_first(stem, rows)
    stem.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:12,000\n短い文\n\n2\n00:00:20,000 --> 00:00:22,000\nそのままの文です\n",
                                        encoding="utf-8")
    write(f"{stem}.meta.json", {"settings": {}})
    write(f"{stem}.diarization.json", [{"start": 0, "end": 12, "speaker": "SPEAKER_00"}, {"start": 20, "end": 22, "speaker": "SPEAKER_01"}])
    monkeypatch.setattr(fill_gaps, "WhisperModel", OneLineModel)
    monkeypatch.setattr(fill_gaps, "load_audio", lambda path: np.zeros(16000 * 30, dtype=np.float32))
    monkeypatch.setattr(fill_gaps, "transcript_stem", lambda name: stem)
    monkeypatch.setattr(fill_gaps, "SUSPECT", suspect.options(setting.DEFAULTS))
    monkeypatch.setattr(sys, "argv", ["fill_gaps.py", str(tmp_path / "x.m4a")])
    fill_gaps.main()
    first = read(f"{stem}.json")
    assert [s["text"] for s in first] == ["直した文", "そのままの文です"]
    assert read(f"{stem}.whisper.json") == rows
    if legacy:
        Path(f"{stem}.whisper.json").rename(tmp_path / "前の形")
    before = stem.with_suffix(".json").read_bytes()
    old = resume.clear(stem, ["③ 抜けの補完"], keep_partial=False)
    assert (old / "x.json").read_bytes() == before  # 移したのは、作り直す前の結果
    assert [s["text"] for s in read(f"{stem}.json")] == ["短い文", "そのままの文です"]
    fill_gaps.main()
    assert read(f"{stem}.json") == first


def test_T_R08_redo_minutes_only(tmp_path, monkeypatch):
    import make_docx
    import paths

    for module in (paths, resume):
        monkeypatch.setattr(module, "MINUTES", tmp_path)
    folder = tmp_path / "会議"
    (folder / "evidence_log").mkdir(parents=True)
    (folder / "会議_議事録_Ver2.0.docx").write_bytes(b"2")
    (folder / "人手版.docx").write_bytes(b"x")
    (folder / "evidence_log" / "会議_議事録.md").write_text("前の版", encoding="utf-8")
    assert len(resume.clear_minutes("会議")) == 2
    assert [f.name for f in folder.glob("*.docx")] == ["人手版.docx"]
    assert (folder / "old" / "会議_議事録_Ver2.0.docx").exists()
    assert (folder / "evidence_log" / "old" / "会議_議事録.md").read_text(encoding="utf-8") == "前の版"
    assert make_docx.next_version(folder / "会議_議事録.docx").name == "会議_議事録_Ver3.0.docx"
    with pytest.raises(ToolError, match="A102"):
        resume.clear_minutes("ない会議")


def test_T_R08_skill_explains_redo():
    skill = (ROOT / ".claude" / "skills" / "minutes" / "SKILL.md").read_text(encoding="utf-8")
    assert "src\\resume.py <名前>" in skill and "--resume" in skill and "--from 3" in skill


# ---------------------------------------------------------------- ①の途中保存


class SlowWhisper:
    """20秒の窓ごとに2文を返す。指定された位置の窓から始める。stop 文で止まる。"""

    frames_per_second = 100

    def __init__(self, total: int, stop: int | None = None):
        self.total, self.stop, self.began = total, stop, []

    def transcribe(self, audio, vad_filter, clip_timestamps=(0,), **kwargs):
        assert len(audio) == 16000 * 60  # 音声は、続きからでも全体を渡す
        assert vad_filter == (clip_timestamps == (0,))
        self.began.append(clip_timestamps[0])

        def segments():
            for n, i in enumerate(range(round(clip_timestamps[0] / 10), self.total)):
                if n == self.stop:
                    raise KeyboardInterrupt
                yield SimpleNamespace(start=i * 10.0, end=i * 10.0 + 10, text=f" {i}番目の文", words=None, seek=i // 2 * 2000,
                                      no_speech_prob=0.1, avg_logprob=-0.2, compression_ratio=1.0)

        return segments(), SimpleNamespace(duration=60.0)


@pytest.fixture
def whisper(tmp_path, monkeypatch):
    monkeypatch.setattr(transcribe, "load_audio", lambda path: np.zeros(16000 * 60, dtype=np.float32))
    monkeypatch.setattr(transcribe, "transcript_stem", lambda name: tmp_path / name)
    monkeypatch.setattr(transcribe, "speech_chunks", lambda sound: [{"start": 0, "end": len(sound)}])
    monkeypatch.setattr(transcribe, "original_times", lambda segments, chunks: segments)
    return tmp_path


OUTPUTS = (".json", ".whisper.json", ".txt", ".srt")


def test_T_R09_interrupted_transcription_continues(whisper):
    transcribe.transcribe(SlowWhisper(6), Path("通し.m4a"))
    model = SlowWhisper(6, stop=4)
    with pytest.raises(KeyboardInterrupt):
        transcribe.transcribe(model, Path("途中.m4a"))
    partial = whisper / "途中.partial.jsonl"
    assert len(partial.read_text(encoding="utf-8").splitlines()) == 1 + 4  # 1行目は音声と設定
    with partial.open("a", encoding="utf-8") as f:
        f.write('{"id": 5, "start": 40.0, "te')  # 書いている途中で電源が切れた行
    model.stop = 3  # もう一度止まっても、足した分が残る
    with pytest.raises(KeyboardInterrupt):
        transcribe.transcribe(model, Path("途中.m4a"), resume=True)
    model.stop = None
    transcribe.transcribe(model, Path("途中.m4a"), resume=True)
    assert model.began == [0, 20, 40]  # 最後に保存した文の窓の始まりから
    for suffix in OUTPUTS:
        assert Path(f"{whisper / '途中'}{suffix}").read_bytes() == Path(f"{whisper / '通し'}{suffix}").read_bytes()
    meta = read(whisper / "途中.meta.json")
    assert (meta["resumed_from_sec"], meta["audio_duration_sec"], meta["segments"]) == (40.0, 60.0, 6)
    assert not partial.exists() and list((whisper / "old").rglob("途中.partial*"))


@pytest.mark.parametrize("skip_silence", [True, False])
def test_T_R09_silence_is_judged_on_the_whole_recording(monkeypatch, skip_silence):
    """続きの音声だけで無音を調べると、話しているところまで抜けることがある。録音全体で調べる。"""
    sound = np.arange(60 * 16000, dtype=np.float32)
    speech = [{"start": s * 16000, "end": e * 16000} for s, e in ((0, 5), (8, 20), (30, 50))]
    monkeypatch.setattr(transcribe, "speech_chunks", lambda x: speech if len(x) == len(sound) else [])
    monkeypatch.setattr(transcribe, "SETTINGS", {**transcribe.SETTINGS, "vad_filter": skip_silence})
    audio, chunks = transcribe.spoken(sound)
    if not skip_silence:
        assert audio is sound and chunks is None
        return
    assert len(audio) == 37 * 16000 and audio[5 * 16000] == 8 * 16000
    pytest.importorskip("faster_whisper.transcribe")  # CI には入れていない
    (back,) = transcribe.original_times([SimpleNamespace(start=6.0, end=20.0, words=None)], chunks)
    assert (back.start, back.end) == (9.0, 33.0)


def test_T_R09_same_silence_as_whisper():
    """無音の飛ばし方が、Whisper の vad_filter と同じであること（違うと窓がずれる）。"""
    import inspect

    pytest.importorskip("faster_whisper.transcribe")  # CI には入れていない
    from faster_whisper import WhisperModel

    code = inspect.getsource(WhisperModel.transcribe)
    assert "vad_parameters = VadOptions()" in code and "get_speech_timestamps(audio, vad_parameters)" in code


def test_T_R09_finished_text_only_needs_output(whisper):
    """全部の文を保存したあと、出力を書く前に止まったとき。最後の窓だけをやり直す。"""
    model = SlowWhisper(6)
    transcribe.transcribe(model, Path("a.m4a"))
    next((whisper / "old").rglob("a.partial*")).rename(whisper / "a.partial.jsonl")
    (whisper / "a.json").rename(whisper / "前.json")
    transcribe.transcribe(model, Path("a.m4a"), resume=True)
    assert model.began == [0, 40] and read(whisper / "a.json") == read(whisper / "前.json")


@pytest.mark.parametrize("change", ["指定なし", "設定", "渡した語"])
def test_T_R09_partial_is_not_mixed_with_other_settings(whisper, monkeypatch, change):
    with pytest.raises(KeyboardInterrupt):
        transcribe.transcribe(SlowWhisper(6, stop=3), Path("a.m4a"))
    if change == "設定":
        monkeypatch.setattr(transcribe, "SETTINGS", {**transcribe.SETTINGS, "beam_size": 1})
    model = SlowWhisper(6)
    transcribe.transcribe(model, Path("a.m4a"), hotwords="山田" if change == "渡した語" else None, resume=change != "指定なし")
    assert model.began == [0]
    assert len(list((whisper / "old").rglob("a.partial*"))) == 2  # 使わなかった途中の結果も残る


def test_T_R10_default_still_starts_from_the_beginning(pipe, capsys):
    pipe.fail = {"fill_gaps": 1}
    pipe.stop()
    pipe.fail = {}
    capsys.readouterr()
    assert pipe.run() == ALL
    assert "--resume" in capsys.readouterr().out and "--resume" not in pipe.commands[0]


# ---------------------------------------------------------------- 止まった処理の自動の再開


@pytest.fixture
def other(pipe):
    """「会議」を②の途中で止めておき、次に頼む録音「別の会議」を用意する。"""
    stopped_run(pipe, {"pid": 999999, "started": 1})
    pipe.done.clear()
    audio = pipe.audio.with_name("別の会議.m4a")
    audio.write_bytes(b"9")
    audio.with_name("別の会議.会議情報.txt").write_text("話者分離: する\n", encoding="utf-8")
    return str(audio)


def test_T_R17_stopped_recording_resumes_after_the_asked_one(pipe, other):
    pipe.main(other)
    names = [Path(c[2]).stem for c in pipe.commands]
    assert pipe.done[-5:] == [*ALL, *ALL[1:]] and names[-5:] == ["別の会議"] * 3 + ["会議"] * 2
    assert [r["how"] for r in pipe.runs] == ["最初から", "自動で再開"] and "error" not in pipe.runs[-1]
    pipe.done.clear()
    pipe.main(other, "--estimate")
    assert pipe.done == []


def test_T_R17_resume_without_input(pipe, other):
    pipe.values["auto_resume"] = "しない"  # 自分で --resume を付けたときは、設定によらず行う
    pipe.main("--resume")
    assert pipe.done == ALL[1:]
    with pytest.raises(SystemExit):
        pipe.main()


@pytest.mark.parametrize("why", ["設定", "記録者が止めた", "直すエラー", "処理中", "回数", "ファイルがない"])
def test_T_R17_not_resumed(pipe, other, why, capsys):
    runs = pipe.runs
    if why == "設定":
        pipe.values["auto_resume"] = "しない"
    elif why in ("記録者が止めた", "直すエラー"):
        runs[-1].update(end="x", error={"code": "R102" if why == "記録者が止めた" else "S302", "message": "x"})
    elif why == "処理中":
        stem = pipe.stem("三つ目")
        write(f"{stem}.status.json", {"runs": [{**runs[0], "process": run_status.process_id()}]})
    elif why == "回数":
        runs = [{**runs[0], "how": "自動で再開", "end": "x", "error": {"code": "R101", "message": "x"}}] * 3
    else:
        pipe.audio.rename(pipe.audio.with_name("移した.m4a"))
    write(f"{pipe.stem()}.status.json", {"runs": runs})
    pipe.main(other)
    assert pipe.done == ALL
    told = {"処理中": "処理中なので", "回数": "自動で3回再開しても", "ファイルがない": "元のファイルがないので"}
    assert told.get(why, "") in capsys.readouterr().out  # 再開しない理由を知らせる


def test_T_R17_failure_of_auto_resume_does_not_fail_the_asked_one(pipe, other, monkeypatch):
    shown, step = [], pipe.step
    monkeypatch.setattr(run_pipeline, "popup", shown.append)
    monkeypatch.setattr(run_pipeline.subprocess, "run",
                        lambda cmd, **k: SimpleNamespace(returncode=0xC0000017) if "会議.m4a" == Path(cmd[2]).name else step(cmd, **k))
    pipe.main(other)
    assert [e.error_code for e in shown] == ["S301"] and pipe.runs[-1]["error"]["notify"] == "システム管理者"


def test_T_R17_unexpected_trouble_of_auto_resume(pipe, other, monkeypatch):
    """想定外の失敗でも、頼んだ録音の失敗にしない。"""
    monkeypatch.setattr(run_pipeline, "clear", lambda *a, **k: 1 / 0)
    pipe.main(other)
    assert pipe.runs[-1]["error"]["code"] == "A101"


def add_to_queue(pipe, name: str) -> None:
    write(pipe.folder / run_status.QUEUE_FILE, {"items": [{"path": f"{name}.m4a", "model": None, "only4": False, "added": "x"}]})


def test_T_R25_queue_comes_before_stopped_recordings(pipe, other, monkeypatch, capsys):
    woken = []
    monkeypatch.setattr(run_pipeline, "wake", woken.append)
    add_to_queue(pipe, "待っている会議")
    pipe.main(other)
    assert pipe.done == ALL and "止まったままの録音は再開しません" in capsys.readouterr().out and woken == [pipe.folder]
    assert run_queue.last_start(run_queue.LOGS)[0] == set()
    (pipe.folder / run_status.QUEUE_FILE).unlink()
    monkeypatch.setattr(run_pipeline, "just_started", lambda other_than: other_than != "別の会議")
    pipe.done.clear()
    pipe.main("--resume")  # 始めたばかりのほかの録音がある
    assert pipe.done == [] and len(woken) == 2
    pipe.main(other, "--estimate")
    assert len(woken) == 2
    pipe.fail = {"transcribe": {"code": "S301", "message": "x"}}
    with pytest.raises(ToolError):
        pipe.main(other, "--from", "1")
    assert len(woken) == 3  # 失敗しても、見張りを動かし直す


def test_T_R25_queue_filled_during_auto_resume(pipe, other, monkeypatch):
    commands = [c for c in run_pipeline.stopped_recordings(pipe.values) for c in (c, [*c, "--name", "2本目"])]
    monkeypatch.setattr(run_pipeline, "wake", lambda *a: None)
    monkeypatch.setattr(run_pipeline, "stopped_recordings", lambda values: commands)
    resumed = []

    def process(args, how="続きから"):
        resumed.append(how)
        if how == run_status.AUTO:
            assert run_queue.last_start(run_queue.LOGS)[0] == {"会議"}  # 始めたことを残す（ほかの処理が重ねて始めない）
            add_to_queue(pipe, "あとから入った会議")

    monkeypatch.setattr(run_pipeline, "process", process)
    pipe.main(other)
    assert resumed == ["続きから", run_status.AUTO]  # 2本目は再開しない


def test_T_R25_other_work_started_during_auto_resume(pipe, other, monkeypatch, capsys):
    """1本目を再開している間に、ほかの録音が並行で始まっていたら、2本目は再開しない。"""
    stopped = read(f"{pipe.stem()}.status.json")
    write(f"{pipe.stem('会議2')}.status.json", stopped)
    resumed = []

    def process(args, how="続きから"):
        resumed.append(how)
        if how == run_status.AUTO:
            write(f"{pipe.stem('会議')}.status.json", {"runs": []})
            write(f"{pipe.stem('並行')}.status.json", {"runs": [stopped["runs"][-1] | {"process": run_status.process_id()}]})

    monkeypatch.setattr(run_pipeline, "process", process)
    pipe.main(other)
    assert resumed == ["続きから", run_status.AUTO] and "並行 を処理中" in capsys.readouterr().out


def test_T_R25_then_minutes_is_recorded_only_for_the_asked_one(pipe, other):
    pipe.main(other, "--then-minutes")
    assert read(f"{pipe.stem('別の会議')}.status.json")["runs"][-1]["then"] == run_status.MINUTES_STEP
    assert pipe.runs[-1]["how"] != run_status.AUTO  # 止まった録音の再開は、④のあとに new_meeting.py が行う
    pipe.main("--resume")
    assert pipe.runs[-1]["how"] == run_status.AUTO and "then" not in pipe.runs[-1]


def test_T_R30_how_it_was_started_is_kept_for_rerun(pipe):
    def origin() -> dict:
        return {"then": "", **run_status.RunStatus(pipe.stem()).origin()}

    asked = [str(pipe.audio.resolve()), "--speakers", "3"]
    for option, then in (("--then-minutes", run_status.MINUTES_STEP), (None, "")):
        extra = [option] if option else []
        pipe.fail = {"diarize": 0xC0000017}  # 工程の途中
        assert pipe.stop("--from", "1", "--speakers", "3", *extra).error_code == "S301"
        assert (origin()["command"], origin()["then"]) == (asked, then)
        pipe.fail = {}
        pipe.values["diar_shift_sec"] = 99  # 工程を始める前
        assert pipe.stop("--speakers", "3", *extra).error_code == "S101"
        assert not pipe.runs[-1]["steps"] and (pipe.runs[-1]["command"], pipe.runs[-1].get("then", "")) == (asked, then)
        pipe.values["diar_shift_sec"] = 2.0
    # ①〜④で始めた録音が PC の停止で止まり、自動の再開が、工程の途中でも、工程を始める前でも、また止まる
    pipe.fail = {"diarize": 0xC0000017}
    assert pipe.stop("--from", "1", "--speakers", "3", "--then-minutes").error_code == "S301"
    for trouble in ({"diarize": 0xC0000017}, {}):
        runs = pipe.runs
        runs[-1]["error"]["code"] = "R101"
        write(f"{pipe.stem()}.status.json", {"runs": runs})
        pipe.fail = trouble
        pipe.values["diar_shift_sec"] = 2.0 if trouble else 99
        (run_queue.LOGS / ".last_start").unlink(missing_ok=True)  # 始めた直後の待ちを飛ばす
        pipe.main("--resume")
        assert len(pipe.runs) == len(runs) + 1 and pipe.runs[-1]["error"]["code"] == ("S301" if trouble else "S101")
        assert (origin()["command"], origin()["then"]) == (asked, run_status.MINUTES_STEP)


def test_T_R30_wrong_meeting_info_is_kept_and_stops_again(pipe):
    right = pipe.info.read_text(encoding="utf-8")
    pipe.info.write_text("話者分離: どちらでもない\n", encoding="utf-8")
    assert pipe.stop("--speakers", "3", "--then-minutes").error_code == "U204"
    scope, args = new_meeting.rerun_plan(run_status.RunStatus(pipe.stem()))
    assert scope == "①〜④" and args == [str(pipe.audio.resolve()), "--speakers", "3", "--resume"]
    assert pipe.stop(*args[1:]).error_code == "U204"  # 直さずに再処理すると、同じ理由でまた止まる
    pipe.info.write_text(right, encoding="utf-8")
    pipe.main(*args)
    assert "error" not in pipe.runs[-1]


def test_T_R30_rerun_keeps_the_output_name(pipe):
    pipe.fail = {"fill_gaps": 0xC0000017}
    pipe.stop()
    pipe.fail = {}
    pipe.info.write_text("話者分離: しない\n", encoding="utf-8")  # 直してから再処理する
    pipe.main(*new_meeting.rerun_plan(run_status.RunStatus(pipe.stem()))[1])
    assert "error" not in pipe.runs[-1] and [p.name for p in pipe.folder.iterdir() if p.is_dir()] == ["会議"]
    pipe.info.write_text("話者分離: する\n", encoding="utf-8")
    assert pipe.stop("--name", "別の名前", "--resume").error_code == "U204"


def test_T_R30_name_starting_with_a_hyphen(pipe):
    audio = pipe.audio.with_name("-会議.m4a")
    audio.write_bytes(b"1")
    audio.with_name("-会議.会議情報.txt").write_text("話者分離: する\n", encoding="utf-8")
    for _ in range(2):  # 再処理したあとの記録からも、もう一度再処理できる
        pipe.fail = {"diarize": 0xC0000017}
        status = run_status.RunStatus(pipe.stem("-会議"))
        args = new_meeting.rerun_plan(status)[1] if status.runs else [str(audio)]
        with pytest.raises(ToolError) as e:
            pipe.main(*args)
        assert e.value.error_code == "S301"
    pipe.fail = {}
    pipe.main(*new_meeting.rerun_plan(run_status.RunStatus(pipe.stem("-会議")))[1])
    assert "error" not in run_status.RunStatus(pipe.stem("-会議")).runs[-1]


def test_T_R17_wrong_setting_stops_before_the_work(pipe):
    pipe.values["auto_resume_limit"] = 0
    assert pipe.stop().error_code == "S101" and pipe.done == []


def test_T_R17_input_mistake_after_a_stop_keeps_progress(pipe):
    """止まったあと、会議情報の誤りで始められなくても、直せば続きから行う。"""
    stopped_run(pipe, {"pid": 999999, "started": 1})
    pipe.info.write_text("話者分離: はい\n", encoding="utf-8")
    assert pipe.stop().error_code == "U204"
    pipe.info.write_text("話者分離: する\n", encoding="utf-8")
    assert pipe.run() == ALL[1:]


def test_T_R17_finished_steps_are_closed(pipe):
    """最後の工程が終わったのに、一括実行が先に止まっていたとき。仕上げだけを行い、止まったままにしない。"""
    pipe.run()
    runs, dead = pipe.runs, {"pid": 999999, "started": 1}
    runs[-1]["process"], runs[-1]["steps"][-1]["state"] = dead, "処理中"
    del runs[-1]["end"]
    write(f"{pipe.stem()}.status.json", {"runs": runs})
    write(f"{pipe.stem()}.step.json", {"process": dead, "end": "x"})
    pipe.main("--resume")
    assert len(pipe.done) == 3 and "error" not in pipe.runs[-1] and pipe.runs[-1]["end"]
    assert run_status.RunStatus(pipe.stem()).interrupted() is None


@pytest.mark.parametrize("code", ["R101", "R102"])
def test_T_R17_same_recording_continues_without_option(pipe, code):
    pipe.fail = {"diarize": {"code": code, "message": "x"}}
    pipe.stop()
    pipe.fail = {}
    assert pipe.run("--from", "1") == ALL
    pipe.fail = {"diarize": {"code": code, "message": "x"}}
    pipe.stop()
    pipe.fail = {}
    assert pipe.run() == ALL[1:]


# ---------------------------------------------------------------- エラーコード


def test_T_R18_fix_by_ai_needs_approval():
    rules = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "OK なしにマージしない" in rules
    assert errors.failure("A101", "x") == {"code": "A101", "message": "x"}  # 人には知らせず、AI が調べる


@pytest.mark.parametrize("code, who", [("U202", "ユーザー"), ("S301", "システム管理者"), ("A102", None), ("R101", None)])
def test_T_R19_record_tells_who_to_notify(pipe, code, who):
    pipe.fail = {"diarize": {"code": code, "message": "x"}}
    pipe.stop()
    assert pipe.runs[-1]["error"].get("notify") == pipe.runs[-1]["steps"][1].get("notify") == who


@pytest.mark.parametrize("code, choice, shown", [("U202", "出す", True), ("S101", "出す", True), ("A101", "出す", False), ("R102", "出す", False),
                                                 ("U202", "出さない", False)])
def test_T_R20_popup(monkeypatch, code, choice, shown):
    """窓は出さずに、出すためのプログラムを呼んだかと、その中身だけを確かめる。"""
    calls = []
    monkeypatch.delenv(errors.NO_POPUP)
    monkeypatch.setattr(errors.subprocess, "Popen", lambda cmd, **k: calls.append(cmd))
    monkeypatch.setattr(setting, "load", lambda *a: {**setting.DEFAULTS, "error_popup": choice})

    def stop():
        raise ToolError(code)

    with pytest.raises(ToolError):
        errors.step_main(stop)
    assert bool(calls) == (shown and os.name == "nt")
    if calls:
        title, text = calls[0][2:]
        assert code in title and code in text and CODES[code][1] in text and errors.PEOPLE[code[0]] in text
        assert f"再開のしかた：{CODES[code][2]}" in text
    calls.clear()
    monkeypatch.setenv(errors.STEP_FILE, os.devnull)  # 一括実行の中の工程では、工程は出さない（一括実行が1回だけ出す）
    monkeypatch.setattr(errors, "write_json", lambda *a: None)
    with pytest.raises(ToolError):
        errors.step_main(stop)
    assert calls == []


def test_T_R20_popup_once_in_pipeline(pipe, monkeypatch):
    """工程が止まっても、窓を出すのは一括実行の入り口の1回だけ。"""
    shown = []
    for module in (errors, run_pipeline):
        monkeypatch.setattr(module, "popup", shown.append)
    pipe.fail = {"diarize": {"code": "S302", "message": "x"}}
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", str(pipe.audio)])
    with pytest.raises(ToolError):
        errors.step_main(run_pipeline.main)
    assert [e.error_code for e in shown] == ["S302"]


def load_export_public():
    import importlib.util

    spec = importlib.util.spec_from_file_location("export_public", ROOT / "tools" / "export_public.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_T_R21_mail_addresses_are_blank_and_not_published(tmp_path):
    from openpyxl import Workbook, load_workbook

    assert all(setting.DEFAULTS[k] == "" for k in setting.PRIVATE)
    export_public = load_export_public()
    wb = Workbook()
    for row in (["キー", "項目", "設定値"], ["notify_user_mail", "宛先", "user" + "@" + "example.com"], ["error_popup", "窓", "出す"]):
        wb.active.append(row)
    wb.save(tmp_path / "setting.xlsx")
    export_public.write_xlsx(tmp_path / "setting.xlsx", tmp_path / "out.xlsx", [])
    rows = list(load_workbook(tmp_path / "out.xlsx").active.iter_rows(values_only=True))
    assert rows[1][2] is None and rows[2][2] == "出す"


def test_T_R21_distributed_setting_has_no_address(tmp_path):
    """配布する（公開用コピーに書き出す）setting.xlsx に、メールアドレスがない。"""
    from openpyxl import load_workbook

    export_public = load_export_public()
    export_public.write_xlsx(ROOT / "setting" / "setting.xlsx", tmp_path / "out.xlsx", [])
    cells = [str(c) for ws in load_workbook(tmp_path / "out.xlsx") for row in ws.iter_rows(values_only=True) for c in row if c]
    assert "notify_user_mail" in cells and not [c for c in cells if re.search(r"[\w.+-]+@[\w-]+\.\w+", c)]


def test_T_R11_codes_match_requirements():
    text = (ROOT / "docs" / "design" / "要件定義書.md").read_text(encoding="utf-8")
    table = text[text.index("表 R-2"):]
    rows = re.findall(r"^\| ([USAR]\d{3}) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|", table, re.MULTILINE)
    assert {code: tuple(c.strip() for c in rest) for code, *rest in rows} == CODES
    assert str(ToolError("S302")) == f"{CODES['S302'][1]}（S302）"


# コマンドの使い方の誤り。処理が止まったわけではないので、コードを付けない
NO_CODE = {("run_pipeline.py", "sys.exit"), ("openai_review.py", "sys.exit")}


def test_T_R12_every_stop_has_a_code():
    plain, used = set(), set()
    for f in SRC.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name in ("SystemExit", "sys.exit") and f.name != "errors.py":
                    plain.add((f.name, name))
                if name == "ToolError" and isinstance(node.args[0], ast.Constant):
                    used.add(node.args[0].value)
    assert plain <= NO_CODE, plain - NO_CODE
    assert used <= set(CODES)


def error(name: str, text: str = "", **attrs) -> Exception:
    e = type(name, (Exception,), {})(text)
    for k, v in attrs.items():
        setattr(e, k, v)
    return e


@pytest.mark.parametrize("e, code", [
    (MemoryError(), "S301"), (OSError(12, "x"), "S301"), (RuntimeError("DefaultCPUAllocator: not enough memory"), "S301"),
    (OSError(28, "x"), "S302"), (error("GatedRepoError"), "S202"), (error("HfHubHTTPError", response=SimpleNamespace(status_code=401)), "S202"),
    (error("LocalEntryNotFoundError"), "S203"), (ValueError("Invalid model size 'x'"), "S103"), (KeyboardInterrupt(), "R102"),
    (ToolError("U202"), "U202"), (KeyError("x"), "A101")])
def test_T_R13_code_of(e, code):
    assert errors.code_of(e) == code


@pytest.mark.parametrize("returncode, code", [(1, "A101"), (0xC0000017, "S301"), (0xC000013A, "R102"), (0xC0000005, "A101")])
def test_T_R13_code_of_exit(returncode, code):
    assert errors.code_of_exit(returncode) == code


@pytest.mark.parametrize("body, code, shown", [
    ("raise MemoryError()", "S301", "（S301）"), ("raise ToolError('U102')", "U102", "（U102）"),
    ("raise KeyError('x')", "A101", "Traceback"), ("pass", None, "")])
def test_T_R14_step_reports_why_it_stopped(tmp_path, body, code, shown):
    note = tmp_path / "step.json"
    program = f"import sys; sys.path.insert(0, {str(SRC)!r}); from errors import *\ndef main():\n    {body}\nstep_main(main)"
    done = subprocess.run([sys.executable, "-X", "utf8", "-c", program], env={**os.environ, errors.STEP_FILE: str(note)},
                          capture_output=True, text=True, encoding="utf-8", check=False)
    assert done.returncode == (0 if body == "pass" else 1) and shown in done.stderr
    assert read(note).get("code") == code and read(note)["process"]["pid"]


def test_T_R14_report_trouble_does_not_stop_the_step(tmp_path, monkeypatch):
    monkeypatch.setenv(errors.STEP_FILE, str(tmp_path / "ないフォルダ" / "step.json"))
    done = []
    errors.step_main(lambda: done.append(1))
    assert done == [1]

    def full():
        raise OSError(28, "空きがない")

    with pytest.raises(ToolError, match="S302"):
        errors.step_main(full)


def test_T_R15_failures_are_recorded(pipe):
    pipe.fail = {"transcribe": 0xC0000017}
    assert pipe.stop().error_code == "S301"
    pipe.fail = {"transcribe": KeyboardInterrupt()}
    assert pipe.stop("--resume").error_code == "R102"
    pipe.fail = {}
    pipe.values["diar_shift_sec"] = 99
    assert pipe.stop("--resume").error_code == "S101"  # 工程を始める前の誤り
    pipe.values["diar_shift_sec"] = 2.0
    pipe.info.write_text("話者分離: はい\n", encoding="utf-8")
    assert pipe.stop().error_code == "U204"
    assert [r["error"]["code"] for r in pipe.runs] == ["S301", "R102", "S101", "U204"]
    assert all(r["error"]["message"] and r["end"] for r in pipe.runs)
    pipe.info.write_text("話者分離: する\n", encoding="utf-8")
    assert pipe.run("--resume") == ALL


def test_T_R15_not_recorded(pipe):
    pipe.run("--estimate")
    pipe.audio.rename(pipe.audio.with_name("別名.m4a"))
    assert pipe.stop().error_code == "U101"
    assert not list(pipe.folder.rglob("*.status.json"))


def test_T_R15_detection_failure_continues(pipe):
    """区間検出が失敗しても止めない。記録には失敗とコードが残り、続きからの再開で区間検出からやり直す。"""
    pipe.info.write_text("話者分離: しない\n", encoding="utf-8")
    pipe.fail = {"detect_speech": {"code": "S202", "message": "許可がありません"}}
    assert pipe.run() == ["transcribe", "detect_speech", "fill_gaps"]
    assert [(s["state"], s.get("code")) for s in pipe.runs[-1]["steps"]] == [("済", None), ("失敗", "S202"), ("済", None)]
    pipe.fail = {}
    assert pipe.run("--resume") == ["detect_speech", "fill_gaps"]


def test_T_R15_unreadable_audio(tmp_path):
    from audio_io import load_audio

    broken = tmp_path / "x.m4a"
    broken.write_bytes(b"not audio" * 100)
    for path, code in ((broken, "U102"), (tmp_path / "ない.m4a", "U101")):
        with pytest.raises(ToolError) as e:
            load_audio(path)
        assert e.value.error_code == code


def test_T_R16_resumed_transcription_is_not_used_for_estimate(tmp_path, monkeypatch):
    monkeypatch.setattr(setting, "ROOT", tmp_path)
    for name, minutes, resumed in (("a", 60.0, 0.0), ("b", 1.0, 3000.0)):
        folder = tmp_path / "transcripts" / name
        folder.mkdir(parents=True)
        write(folder / f"{name}.meta.json", {"audio_duration_sec": 3600.0, "resumed_from_sec": resumed})
        write(folder / f"{name}.timing.json", {"steps": [{"step": "① 文字起こし", "elapsed_min": minutes, "returncode": 0}]})
    ratios, counts, _ = setting.time_ratios(dict(setting.DEFAULTS))
    assert (ratios["① 文字起こし"], counts["① 文字起こし"]) == (1.0, 1)


def test_T_V20_slow_steps_are_reported(pipe, monkeypatch, capsys):
    """60秒の録音で、見込みは①0.8分・②1.0分・③0.25分。①だけ15分かかったことにする。"""
    clock = {"now": 0.0}
    real_step = pipe.step

    def step(cmd, **options):
        clock["now"] += {"transcribe": 900.0, "diarize": 60.0, "fill_gaps": 60.0}[Path(cmd[1]).stem]  # ③は倍数だけ超える
        return real_step(cmd, **options)

    monkeypatch.setattr(setting, "ROOT", pipe.folder.parent / "記録なし")  # ほかの録音の記録を見ない
    monkeypatch.setattr(run_pipeline.subprocess, "run", step)
    monkeypatch.setattr(run_pipeline.time, "time", lambda: clock["now"])
    pipe.run()
    assert "見込みより大きく時間がかかった工程があります" in (shown := capsys.readouterr().out)
    assert shown.rstrip().endswith("：① 文字起こし：15.0分（見込み 0.8分）")
    assert pipe.run("--from", "3") == ["fill_gaps"]
    assert "見込みより大きく" not in capsys.readouterr().out


def test_T_V20_unknown_and_resumed_steps(pipe, capsys):
    ratios = setting.default_ratios(pipe.values)
    run_pipeline.print_slow([{"step": "声の照合", "elapsed_min": 99.0}], 60.0, 0, ratios, pipe.values)
    assert capsys.readouterr().out == ""
    took = [{"step": "① 文字起こし", "elapsed_min": 100.0}]
    run_pipeline.print_slow(took, 3600.0, 0, ratios, pipe.values)
    assert capsys.readouterr().out == ""
    run_pipeline.print_slow(took, 3600.0, 3000.0, ratios, pipe.values)
    assert "① 文字起こし：100.0分（見込み 8.0分）" in capsys.readouterr().out


def test_T_V20_text_only_ignores_estimate_settings(pipe):
    text = pipe.audio.with_name("文字だけ.txt")
    text.write_text("x", encoding="utf-8")
    write(f"{pipe.stem('文字だけ')}.text.json", [])
    text.with_name("文字だけ.会議情報.txt").write_text("会議名: x\n", encoding="utf-8")
    pipe.values["estimate_transcribe"] = 99
    pipe.main(str(text))
    assert pipe.done == ["import_text"]
