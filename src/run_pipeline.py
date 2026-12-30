"""音声から話者付き文字起こしまでを一括で実行し、工程ごとの処理時間を記録する。

工程：① 文字起こし（.venv）→ ② 話者分離（.venv-diar4 か .venv-diar）→ ③ 抜けの補完（.venv）→ 声の照合（.venv-diar）
声の照合は、②を行い、登録済みの声があるときだけ行う（REQ-A10）。
実行中は Windows のスリープを抑止する（検証時、スリープで約7.5時間止まったため）。
②を行うかは、会議情報ファイルの「話者分離」欄 ＞ setting/setting.xlsx の順で決める（既定は「しない」。ISSUE-024）。
②のモデル（4.x / 3.1）・窓のずらし幅などは setting/setting.xlsx で変えられる（src/setting.py）。
②を行わない場合、③の前に pyannote の区間検出だけ（detect_speech.py。約2分）を行い、③の発話区間に使う
（setting.xlsx の gap_fill_vad。既定は pyannote。Silero VAD より抜けが少ない。ISSUE-026）。
pyannote が使えない（.venv-diar がない・失敗した）場合は、Silero VAD で③を続ける。

入力は3通り（docs/issue/issue_md/ISSUE-002）。音声とテキストは同じ名前（拡張子だけ違う）で input/ に置けば自動で組み合わせる。
    音声のみ         ① 文字起こし → ② 話者分離 → ③ 抜けの補完（②を行わない設定なら ① → 区間検出 → ③）
    テキストのみ     テキストの取り込み（Teams .vtt / .docx、Notion .txt / .md など）
    テキスト＋音声   ① 文字起こし → 区間検出 → ③ 抜けの補完 → テキストの取り込み → 話者の対応付け（話者名はテキストから。②は不要）

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.m4a --speakers <参加人数>
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.m4a --no-diarize   # ②を飛ばす検証用（<名前>_話者分離なし に出力）
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.vtt                # テキストのみ（同名の音声があれば テキスト＋音声）
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.m4a --text INPUT/<別名>.docx   # テキストを明示する
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.m4a --resume       # 止まった所の続きから（終わった工程は飛ばす）
    .venv/Scripts/python src/run_pipeline.py --resume                        # 止まったままの録音を、1本ずつ全部続きから
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.m4a --from 3       # ③からやり直す（1・2・3。前の結果は old/ に残る）
    .venv/Scripts/python src/run_pipeline.py INPUT/<名前>.m4a --estimate     # 見込みの処理時間だけを表示する（処理はしない）

①を始める前に、全パターンの見込みの処理時間を表示する（REQ-P09）。見込みは過去の処理時間の記録
（transcripts/*/*.timing.json）の「処理時間 ÷ 録音の長さ」の中央値から求める（src/setting.py の estimate）。

出力:
    transcripts/<名前>/<名前>.*            各工程の出力
    transcripts/<名前>/<名前>.timing.json  工程ごとの開始・終了時刻と処理時間
    transcripts/<名前>/<名前>.status.json  工程ごとの状態・使った設定・止まった理由（前の実行の分も残る。src/run_status.py）
    （--no-diarize の場合、または②を行わない設定で、話者分離済みの結果が既にある場合は、
      <名前>_話者分離なし という名前で出力し、通常の結果を上書きしない）
"""

import argparse
import ctypes
import json
import os
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

from errors import (
    STEP_FILE,
    ToolError,
    as_tool_error,
    code_of,
    code_of_exit,
    failure,
    popup,
    step_main,
)
from meeting_info import audio_seconds, check_meeting_range, info_path
from merge_speakers import write_first
from notice_mail import mail_done, mail_failure
from paths import AUDIO_EXT, OLD, TEXT_EXT, TRANSCRIPTS, move_into, transcript_stem
from resume import (
    ALIGN,
    DETECT,
    DIARIZE,
    FILL,
    IMPORT,
    TRANSCRIBE,
    VOICE,
    broken,
    clear,
    first_step,
    original_rows,
    settings_of,
    whisper_settings,
)
from run_queue import just_started, locked, mark_start, wake
from run_status import (
    AUTO,
    DONE,
    FAILED,
    MINUTES_STEP,
    RUNNING,
    STOPPED,
    WAITING,
    RunStatus,
    lane,
    now,
    read_or_empty,
    waiting_items,
)
from setting import (
    DO,
    choice,
    detect_args,
    diar_model,
    diar_models,
    diarize_args,
    diarize_enabled,
    estimate,
    gap_fill_vad,
    load,
    number,
    time_ratios,
    venv_for_version,
    voice_match_command,
    voice_match_enabled,
    whisper_hotwords,
)
from suspect import options as suspect_options
from voice_store import VOICES, in_use, load_ledger

ROOT = Path(__file__).resolve().parent.parent


def venv_python(venv: str) -> Path:
    """作業フォルダの中の環境（.venv など）の Python。"""
    return ROOT / venv / "Scripts" / "python.exe"


PY = venv_python(".venv")

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def keep_awake(on: bool, values: dict | None = None) -> None:
    """Windows のスリープ（アイドル時）を抑止 / 解除する。蓋を閉じた時の動作は電源設定に従う。

    setting.xlsx の keep_awake が「しない」なら何もしない（REQ-V14）。
    """
    if os.name == "nt" and choice("keep_awake", values) == DO:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def reuse_srt(src: Path, dst: Path) -> int:
    """既存の文字起こし（③の補完で書き換えられない、Whisper の元の出力）から、①の出力を作る。"""
    rows = original_rows(src)
    srt = src.with_suffix(".srt").read_text(encoding="utf-8")
    write_first(dst, rows)
    dst.with_suffix(".srt").write_text(srt, encoding="utf-8")
    meta = {k: v for k, v in read_or_empty(Path(f"{src}.meta.json")).items() if k not in ("diarization", "gap_fill", "suspect")}
    meta["note"] = f"文字起こしは {src.name}.srt（Whisper の元の出力）を再利用。話者分離なし。"
    Path(f"{dst}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(rows)


def find_pair(path: Path, exts: list[str]) -> Path | None:
    """同じ名前で拡張子だけ違うファイルを探す（会議情報ファイル <名前>.会議情報.txt は対象外）。"""
    for ext in exts:
        p = path.with_suffix(ext)
        if p.exists() and p != path:
            return p
    return None


def fill_participants(info: Path, speakers: list[str]) -> None:
    """テキストの話者名を、会議情報ファイルの参加者欄に入れる（空欄のときだけ。なければひな形を作る）。"""
    if not speakers:
        return
    if not info.exists():
        from meeting_info import template

        info.write_text(template(info.with_name(info.name.replace(".会議情報.txt", ".txt")), speakers, "A"),
                        encoding="utf-8")
        print(f"会議情報ファイルを作りました（参加者はテキストの話者名）：{info.name}")
        return
    text = info.read_text(encoding="utf-8")
    if "\n参加者: \n" in text or text.rstrip().endswith("参加者:"):
        info.write_text(text.replace("参加者: \n", f"参加者: {'、'.join(speakers)}\n", 1), encoding="utf-8")
        print(f"会議情報ファイルの参加者欄に、テキストの話者名を入れました：{'、'.join(speakers)}")


def print_estimate(audio: Path | None, info: Path, mode: str, current: bool) -> None:
    """全パターンの見込みの処理時間を表示する（REQ-P09）。current：今回の設定で話者分離をするか。"""
    from meeting_info import parse
    from patterns import DIARIZE_BY_DEFAULT, PATTERNS, label, parse_list

    seconds = audio_seconds(audio) if audio else None
    if not seconds:
        print("見込みの処理時間：テキストのみのため①〜③はなし（④議事録の作成・⑤自己点検だけ）", flush=True)
        return
    values = load()
    values_info = parse(info.read_text(encoding="utf-8")) if info.exists() else {}
    field = (values_info.get("話者分離") or "").strip()
    try:
        chosen = parse_list(values_info.get("会議の種類"))
    except ValueError:
        chosen = []
    ratios, counts, left_out = time_ratios(values)
    print(f"見込みの処理時間（録音 {seconds / 60:.0f}分。過去の記録：①{counts['① 文字起こし']}件・②{counts['② 話者分離']}件・"
          f"③{counts['③ 抜けの補完']}件の中央値。記録がない工程は既定の倍率）", flush=True)
    print_left_out(left_out)
    for code in PATTERNS:
        if mode != "音声のみ":
            diar = False  # テキストの話者名を使うので②は不要
        elif field:
            diar = field == DO
        else:
            diar = code in DIARIZE_BY_DEFAULT or str(values["diar_enabled"]).strip() == DO
        steps = estimate(seconds, diar, ratios)
        detail = "・".join(f"{s.split(' ')[0].replace('区間検出（pyannote）', '区間検出')} {m:.0f}分" for s, m in steps)
        mark = "  ← 今回" if code in chosen and len(chosen) == 1 else ""
        print(f"  {label(code):<12} 話者分離{'する ' if diar else 'しない'}  合計 約{sum(m for _, m in steps):.0f}分（{detail}）{mark}",
              flush=True)
    if field and mode == "音声のみ":
        print(f"  （会議情報ファイルの「話者分離」欄が「{field}」のため、どのパターンでも話者分離は{field}）", flush=True)
    if len(chosen) > 1:
        print(f"  今回：{'、'.join(label(c) for c in chosen)}（話者分離{'する' if current else 'しない'}）", flush=True)


def print_left_out(left_out: dict[str, int]) -> None:
    """見込みから除いた記録があれば、工程ごとの件数を表示する（REQ-V17）。"""
    if any(left_out.values()):
        print("  いつもより大きく時間がかかった記録は、見込みに使っていません："
              + "・".join(f"{s} {n}件" for s, n in left_out.items() if n), flush=True)


def print_slow(steps: list[dict], seconds: float, resumed: float, ratios: dict, values: dict) -> None:
    """今回動かした工程のうち、見込みより大きく時間がかかったものを知らせる（REQ-V18）。resumed：①を続きから始めた位置（秒）。"""
    factor, least = number("estimate_outlier_factor", values), number("estimate_notice_min", values)
    slow = []
    for s in steps:
        length = seconds - resumed if s["step"] == TRANSCRIBE else seconds
        expected, took = ratios.get(s["step"], 0) * length / 60, s["elapsed_min"]
        if expected and took > expected * factor and took - expected > least:
            slow.append(f"{s['step']}：{took:.1f}分（見込み {expected:.1f}分）")
    if slow:
        print("見込みより大きく時間がかかった工程があります。PC のスリープや、ほかの重い処理と重なっていなかったかを確かめてください："
              + "、".join(slow), flush=True)


def detect_steps(audio: Path, name: str, timing: dict) -> list[tuple[str, list[str]]]:
    """話者分離なしの③抜けの補完と、その前の区間検出（setting.xlsx の gap_fill_vad が pyannote の場合）。ISSUE-026"""
    fill = [str(PY), "src/fill_gaps.py", str(audio), "--name", name, "--no-diarize"]
    values = load()
    vad = gap_fill_vad(values)
    if vad == "pyannote":
        venv, args = detect_args(values)
        py_detect = venv_python(venv)  # 区間検出は pyannote 3 の環境で行う
        if not py_detect.exists():
            vad = f"Silero（{venv} がないため）"
    timing["gap_fill_vad"] = vad
    print(f"③ 抜けの補完の発話区間：{vad}", flush=True)
    if vad != "pyannote":
        return [(FILL, fill + ["--vad", "silero"])]
    detect = [str(py_detect), "src/detect_speech.py", str(audio), "--name", name, *args]
    return [(DETECT, detect), (FILL, fill)]


def diar_python(model: str, models: dict) -> Path:
    """選んだ話者分離のモデルの実行環境の Python。なければ、①を始める前に止める（REQ-D04）。"""
    venv = models[model][1]
    python = venv_python(venv)
    if not python.exists():
        others = " / ".join(m for m in models if m != model)
        raise ToolError("S201", f"話者分離のモデル {model} の環境（{venv}）がありません。README の「環境の作り方」の手順で作るか、"
                                f"setting.xlsx の「話者分離のモデル」を {others} に変えてください")
    return python


def carry_out(steps: list[tuple], records: list[dict], status: RunStatus, stem: Path, timing: dict) -> None:
    """工程を順に動かす。steps は [(工程, コマンド, 設定を調べる関数)]、records は status に入っている同じ順の記録。"""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", HF_HUB_DISABLE_SYMLINKS_WARNING="1",
               **{STEP_FILE: str(status.step_file)})
    for (step_name, cmd, settings), record in zip(steps, records):
        record.update(state=RUNNING, start=now(), settings=settings())  # 設定は、動かす直前の値を残す
        status.save()
        if step_name == DETECT:
            set_aside(Path(f"{stem}.speech.json"))  # 前の実行の結果を使わない
        remove(status.step_file)
        started = datetime.now()
        t0 = time.time()
        print(f"[{started:%H:%M:%S}] {step_name} 開始", flush=True)
        result = subprocess.run(cmd, cwd=ROOT, env=env, check=False)
        elapsed = time.time() - t0
        report = read_or_empty(status.step_file)
        remove(status.step_file)
        timing["steps"].append({
            "step": step_name,
            "start": started.isoformat(timespec="seconds"),
            "end": datetime.now().isoformat(timespec="seconds"),
            "elapsed_min": round(elapsed / 60, 1),
            "returncode": result.returncode,
        })
        write_timing(stem, timing)
        print(f"[{datetime.now():%H:%M:%S}] {step_name} 終了（{elapsed / 60:.1f}分）", flush=True)
        if result.returncode == 0:
            record.update(state=DONE, end=now())
            status.save()
            continue
        error = ToolError(report.get("code") or code_of_exit(result.returncode), report.get("message"))
        record.update(state=FAILED, end=now(), **failure(error.error_code, error.message), returncode=result.returncode,
                      **({"detail": report["detail"]} if "detail" in report else {}))
        status.save()
        if error.error_code == "R102" or step_name not in (DETECT, VOICE):
            raise ToolError(error.error_code, f"{step_name}：{error.message}")
        if step_name == DETECT:
            print(f"{DETECT} が失敗したので、③は Silero VAD で発話区間を求めます（{error.error_code}）", flush=True)
            timing["gap_fill_vad"] += "（区間検出が失敗したため Silero）"
            set_aside(Path(f"{stem}.speech.json"))
        else:  # 文字起こしの結果は使えるので止めない（REQ-A10）
            print(f"{VOICE}が失敗しました。文字起こしの結果はそのまま使えます（{error.error_code}）", flush=True)


def set_aside(path: Path) -> None:
    if path.exists():
        move_into(path, path.parent / OLD)


def remove(step_file: Path) -> None:
    """工程との受け渡しのファイルを消す。ほかのアプリが使っていて消せなくても、工程が書き直すので続ける。"""
    try:
        step_file.unlink(missing_ok=True)
    except OSError:
        pass


def write_timing(stem: Path, timing: dict) -> None:
    Path(f"{stem}.timing.json").write_text(json.dumps(timing, ensure_ascii=False, indent=1), encoding="utf-8")


def record_failure(status: RunStatus, error: BaseException, command: list[str] | None = None, then: str = "") -> None:
    """止まった理由を記録に残す。工程を始める前に止まったときは、工程のない実行として残す（command・then は、画面の「再処理」が使う）。"""
    if status.running() and not status.mine():  # 別の一括実行が動いている記録には書かない
        return
    coded = as_tool_error(error)
    reason = failure(coded.error_code, coded.message)
    if coded is not error and coded.error_code == "A101":
        reason["detail"] = f"{type(error).__name__}: {error}"
    if not status.mine():
        status.close_stopped()
        status.start("工程を始める前", [], command=command, then=then)
    for step in status.runs[-1]["steps"]:
        if step["state"] == RUNNING:
            step.update(state=FAILED, end=now(), **reason)
    status.finish(reason)
    mail_failure(reason)


@dataclass
class Job:
    """何を、どの名前で処理するか。"""

    src: Path
    audio: Path | None
    text: Path | None
    mode: str
    diarize: bool
    reason: str
    name: str

    @property
    def info(self) -> Path:
        return info_path(self.src)


def choose_job(args: argparse.Namespace, src: Path) -> Job:
    """入力の組み合わせ・話者分離をするか・出力先の名前を決める。"""
    if src.suffix.lower() in TEXT_EXT:
        text, audio = src, find_pair(src, AUDIO_EXT)
    else:
        audio, text = src, (args.text.resolve() if args.text else find_pair(src, TEXT_EXT))
    mode = "テキスト＋音声" if audio and text else ("テキストのみ" if text else "音声のみ")
    base = src.stem
    diarize, reason = False, "テキストの話者名を使う（②は不要）"
    if mode == "音声のみ":
        if args.no_diarize:
            diarize, reason = False, "コマンドの --no-diarize（検証用）"
        else:
            diarize, reason = diarize_enabled(info_path(src))
    no_diar_name = args.no_diarize or (not diarize and Path(f"{transcript_stem(base)}.diarization.json").exists())
    name = args.name or (f"{base}_話者分離なし" if mode == "音声のみ" and no_diar_name else base)
    if mode == "テキスト＋音声" and not args.name and Path(f"{transcript_stem(base)}.diarization.json").exists():
        name = f"{base}_テキスト併用"  # 「音声のみ」で処理済みの会議は、その結果を上書きしない
    return Job(src, audio, text, mode, diarize, reason, name)


def build_steps(job: Job, speakers: int | None, timing: dict) -> list[tuple[str, list[str]]]:
    """行う工程を、①から順に並べる：[(工程, コマンド), ...]。"""
    audio, text, name = str(job.audio), str(job.text), job.name
    if job.mode == "テキストのみ":
        return [(IMPORT, [str(PY), "src/import_text.py", "import", name, text, "--text-only"])]
    if not job.diarize:
        steps = [(TRANSCRIBE, [str(PY), "src/transcribe.py", audio, "--name", name]), *detect_steps(job.audio, name, timing)]
        if job.text:
            steps += [(IMPORT, [str(PY), "src/import_text.py", "import", name, text]),
                      (ALIGN, [str(PY), "src/import_text.py", "align", name])]
        return steps
    if name != job.audio.stem:
        raise ToolError("U204", f"話者分離をするときは、出力の名前を録音と同じにします。「{name}」の続きを行うときは、会議情報の「話者分離」を「しない」にしてください")
    values, models = load(), diar_models()
    timing["diar_model"] = model = diar_model(values, models)
    print(f"② 話者分離のモデル：{model}", flush=True)
    count = ["--speakers", str(speakers)] if speakers else []
    steps = [
        (TRANSCRIBE, [str(PY), "src/transcribe.py", audio]),
        (DIARIZE, [str(diar_python(model, models)), "src/diarize.py", audio, *count, *diarize_args(values, models)]),
        (FILL, [str(PY), "src/fill_gaps.py", audio]),
    ]
    if voice_match_enabled(values):
        try:
            people = [p for p in load_ledger(VOICES)["people"] if in_use(p) and p["samples"]]  # 比べられる声がある人（REQ-A10・G07）
        except (OSError, ValueError) as e:
            people = []
            print(f"{VOICE}：人の台帳を読めないので行いません（{e}）", flush=True)
        voice_venv = venv_for_version(3, models)  # 声の照合は pyannote 3 の環境で行う
        if people and not venv_python(voice_venv).exists():
            print(f"{VOICE}：{voice_venv} がないので行いません", flush=True)
        elif people:  # 登録済みの声がなければ今までどおり（REQ-A10）
            steps.append((VOICE, voice_match_command(job.audio, values)))
    return steps


REUSED = f"{TRANSCRIBE}（既存を再利用）"


def run(args: argparse.Namespace, job: Job, status: RunStatus, how: str) -> None:
    stem = transcript_stem(job.name)
    if status.running():
        raise ToolError("R103")
    if status.interrupted() and not args.start and not args.resume and choice("auto_resume") == DO:
        print("前回は途中で止まっているので、続きから行います（最初からやり直すときは --from 1）", flush=True)
        args.resume = True
    status.close_stopped()
    timing = new_timing(job, args.speakers)
    steps = build_steps(job, args.speakers, timing)
    values = load()
    hotwords, seconds = prepare_before_start(job, values, timing, steps)
    ratios = time_ratios(values)[0] if seconds else {}  # 今回の記録が入る前の見込みと、最後に比べる
    steps = [(step_name, cmd, partial(settings_of, step_name, cmd, job.text if step_name == IMPORT else job.audio, hotwords))
             for step_name, cmd in steps]

    records, begin = start_point(args, job, stem, steps, status, timing, seconds, how)
    if begin == len(steps):
        print("すべての工程が済んでいて、設定も変わっていません。やり直すときは --from 1（2・3）を付けてください", flush=True)
        if not status.pipeline_run().get("error"):  # ④の失敗は、①〜③をやり直しても直らないので見ない
            return
        status.start(how, records, "工程はすべて済んでいたので、仕上げだけを行った", command_of(args), next_step(args))
    inherited = len(timing["steps"])  # ここまでは、飛ばした工程の前の記録
    keep_awake(True, values)
    try:
        carry_out(steps[begin:], records[begin:], status, stem, timing)
    finally:
        keep_awake(False, values)  # 始めと同じ設定で戻す
    if job.text:
        apply_text_speakers(job, stem, status)
    status.finish()
    total = sum(s["elapsed_min"] for s in timing["steps"])
    print(f"完了：合計 {total:.1f}分 → {stem}.speakers.txt")
    if seconds:
        print_slow(timing["steps"][inherited:], seconds, read_or_empty(Path(f"{stem}.meta.json")).get("resumed_from_sec") or 0, ratios, values)


def new_timing(job: Job, speakers: int | None) -> dict:
    """処理時間の記録（.timing.json）の始めの形。"""
    return {"input": job.src.name, "mode": job.mode, "text": job.text.name if job.text else None,
            "audio": job.audio.name if job.audio else None, "diarize": job.diarize, "diarize_reason": job.reason,
            "speakers": speakers, "steps": []}


def prepare_before_start(job: Job, values: dict, timing: dict, steps: list[tuple]) -> tuple[str | None, float | None]:
    """時間のかかる①の前の準備。処理が終わってから誤りに気づくことがないように、設定と会議情報の書き方を確かめる。
    音声があれば、Whisper に渡す語（会議情報ファイル ＞ setting.xlsx。docs/issue/issue_md/ISSUE-025）を決め、
    timing に記録し、①③のコマンド（steps）に足す。(渡す語, 録音の長さ（秒）) を返す。"""
    choice("auto_resume", values)
    number("auto_resume_limit", values)
    if not job.audio:
        return None, None
    seconds = audio_seconds(job.audio)
    check_meeting_range(job.info, seconds)
    suspect_options(values)
    number("gap_limit_min", values)
    hotwords, reason = whisper_hotwords(job.info)
    timing["hotwords"] = {"words": hotwords, "reason": reason}
    print(f"Whisper に渡す語：{reason}{'：' + hotwords if hotwords else ''}", flush=True)
    if hotwords:
        for step_name, cmd in steps:
            if step_name in (TRANSCRIBE, FILL):
                cmd += ["--hotwords", hotwords]
    return hotwords, seconds


def apply_text_speakers(job: Job, stem: Path, status: RunStatus) -> None:
    """テキストの話者名を、会議情報ファイルの参加者欄に入れる。"""
    rows = json.loads(Path(f"{stem}.text.json").read_text(encoding="utf-8"))
    names = list(dict.fromkeys(r["speaker"] for r in rows if r["speaker"]))
    fill_participants(job.info, names)
    if job.audio:  # 参加者欄が変わると渡す語も変わる。次の「続きから」で、設定が変わったことにしない
        accept(status.steps()[0], "渡した語", whisper_hotwords(job.info)[0])


def accept(record: dict, key: str, value) -> None:
    """次に比べる設定だけを今の値にし、実際に使った設定は made_with に残す。"""
    if "settings" in record and record["settings"].get(key) != value:  # 記録を残す前の①を使ったときは、比べる設定がない
        record.setdefault("made_with", record["settings"])
        record["settings"] = {**record["settings"], key: value}


def reuse_transcript(args: argparse.Namespace, job: Job, stem: Path, now_settings, before: dict, again: bool,
                     seconds: float | None, timing: dict) -> int:
    """話者分離をしないとき、同じ音声の文字起こしがあれば、やり直さずに再利用する。再利用したら 1（次の工程から始める）。
    再利用したときは、before の①の記録を今の設定（now_settings()）で作り直し、timing に再利用の行を足す。"""
    if job.diarize or not job.audio or args.start == 1:
        return 0
    source = transcript_stem(job.audio.stem)
    if not source.with_suffix(".srt").exists() or (again and (args.resume or broken(TRANSCRIBE, stem, seconds) is None)):
        return 0
    n = reuse_srt(source, stem)
    print(f"{TRANSCRIBE}：既存の {source.name}.srt を再利用（{n} セグメント）", flush=True)
    timing["steps"].append({"step": REUSED, "elapsed_min": 0.0, "returncode": 0})
    meta = read_or_empty(Path(f"{source}.meta.json"))
    before[TRANSCRIBE] = {  # 設定が違っても再利用するので、次の「続きから」では今の設定と比べる
        "step": TRANSCRIBE, "state": DONE, "settings": now_settings(),
        "made_with": whisper_settings(job.audio, meta.get("settings", {}), meta.get("hotwords"))}
    return 1


def rerun_point(start: int | None, steps: list[tuple], before: dict, stem: Path, seconds: float | None) -> tuple[int, str]:
    """やり直し・続きからのとき、始める工程と理由を決めて知らせる。(始める番号, 理由) を返す。"""
    begin, reason = first_step([(step_name, settings()) for step_name, _, settings in steps], before, stem, seconds, start)
    if begin < len(steps):
        print(f"{steps[begin][0]} から始めます（{reason}）", flush=True)
    return begin, reason


def note_fresh_start(resume: bool, status: RunStatus, before: dict, begin: int) -> None:
    """やり直し・続きからでないときに、①から始める理由を知らせる。"""
    if resume and begin == 0:
        print("この録音には処理の記録がないので、①から始めます", flush=True)
    elif status.steps() and (error := status.pipeline_run().get("error")):  # before には、再利用した①が入っていることがある
        print(f"前回：{error['message']}（{error['code']}）"
              "。今回は①から始めます。続きから始めるには、止めてから --resume を付けて実行してください", flush=True)


def step_records(before: dict, names: list[str], begin: int) -> list[dict]:
    """工程ごとの記録の始めの形。飛ばす工程は前の記録の時刻と設定を引き継いで「済」、ほかは「未着手」。"""
    kept = ("start", "end", "settings", "made_with")
    return ([{**{k: v for k, v in before.get(n, {}).items() if k in kept}, "step": n, "state": DONE, "reused": True}
             for n in names[:begin]] + [{"step": n, "state": WAITING} for n in names[begin:]])


def clear_for_rerun(stem: Path, names: list[str], begin: int, timing: dict, keep_partial: bool) -> None:
    """やり直し・続きからのとき：飛ばす工程の処理時間を前の記録から引き継ぎ、やり直す工程の前の結果を片付ける。"""
    if not timing["steps"]:
        done = {*names[:begin], *([REUSED] if begin else [])}
        timing["steps"] = [s for s in read_or_empty(Path(f"{stem}.timing.json")).get("steps", []) if s["step"] in done]
    if moved := clear(stem, names[begin:], keep_partial=keep_partial):
        print(f"前の結果を {moved.relative_to(stem.parent).as_posix()}/ に移しました", flush=True)
    write_timing(stem, timing)


def start_point(args: argparse.Namespace, job: Job, stem: Path, steps: list[tuple], status: RunStatus, timing: dict,
                seconds: float | None, how: str) -> tuple[list[dict], int]:
    """どの工程から始めるかを決め、やり直す工程の前の結果を片付けて、実行の記録を始める。(工程ごとの記録, 始める番号) を返す。"""
    names = [step_name for step_name, _, _ in steps]
    before = {r["step"]: r for r in status.steps()}
    again = bool(args.start or (args.resume and before))
    begin, reason = reuse_transcript(args, job, stem, steps[0][2], before, again, seconds, timing), ""
    if again:
        begin, reason = rerun_point(args.start, steps, before, stem, seconds)
    else:
        note_fresh_start(args.resume, status, before, begin)
    records = step_records(before, names, begin)
    if begin == len(steps):
        return records, begin
    how = f"{'①②③'[args.start - 1]}から" if args.start else how if again else "最初から"
    status.start(how, records, reason, command_of(args), next_step(args))
    if args.start or args.resume:
        clear_for_rerun(stem, names, begin, timing, keep_partial=args.resume)
    if args.resume and begin == 0 and TRANSCRIBE in names:
        steps[0][1].append("--resume")
    return records, begin


def next_step(args: argparse.Namespace) -> str:
    """①〜③のあと、続けて行う工程（完了予定時刻と「再処理」のために記録に残す。自動の再開は①〜③だけなので空）。"""
    return MINUTES_STEP if args.then_minutes else ""


def command_of(args: argparse.Namespace) -> list[str]:
    """あとから続きを行う（自動の再開・画面の「再処理」）ための、同じ処理の引数。"""
    options = [("--text", args.text and args.text.resolve()), ("--speakers", args.speakers)]
    return [str(args.input.resolve()), *(str(x) for key, value in options if value for x in (key, value)),
            *([f"--name={args.name}"] if args.name else []),  # 「-」で始まる名前が、オプションと読まれないように、1つの引数にする
            *(["--no-diarize"] if args.no_diarize else [])]


def stopped_recordings(values: dict) -> list[list[str]]:
    """PC の停止などで止まったままの録音を、続きから行うための引数。ほかの処理が動いているとき・順番待ちがあるときは、重ねないように何も返さない。"""
    found, limit = [], number("auto_resume_limit", values)
    for path in sorted(TRANSCRIPTS.glob("*/*.status.json")):
        status = RunStatus(path.with_name(path.name.removesuffix(".status.json")))
        if status.running():
            print(f"{path.parent.name} を処理中なので、止まったままの録音は再開しません", flush=True)
            return []
        # 記録者が止めたもの（R102）と、そのあと直すエラーが見つかったものは、勝手に始めない
        command = status.runs[-1]["command"] if status.interrupted() == STOPPED and status.runs[-1]["steps"] else None
        if not command:
            continue
        if not Path(command[0]).exists():
            print(f"{path.parent.name} は途中で止まっていますが、元のファイルがないので再開しません", flush=True)
        elif status.auto_tries() >= limit:
            print(f"{path.parent.name} は自動で{limit}回再開しても止まったので、再開しません。--resume を付けて実行してください", flush=True)
        else:
            found.append(command)
    return found


def queue_comes_first(name: str) -> bool:
    """①〜③を行う順番待ちの録音か、始めたばかりのほかの録音があるか。頼まれたものを先にするため、止まったままの録音は再開しない（REQ-R17）。"""
    if not lane(waiting_items(TRANSCRIPTS), only4=False) and not just_started(other_than=name):
        return False
    print("順番待ちか、始めたばかりの録音があるので、止まったままの録音は再開しません", flush=True)
    return True


def restart_stopped(parser: argparse.ArgumentParser, name: str = "") -> None:
    """止まったままの録音を、1本ずつ続きから行う（REQ-R17）。頼まれた処理は終わっているので、失敗しても知らせるだけにする。
    name は、今終わった録音の名前。"""
    done = []
    while True:
        try:
            with locked(TRANSCRIPTS):  # 並行で動く処理や見張りと、同時に始めない。1本終わるごとに、今の状態を見直す
                command = next((c for c in stopped_recordings(load()) if c not in done), None)
                if not command or queue_comes_first(name):
                    return
                name = Path(command[0]).stem
                mark_start({name})
            done.append(command)
            print(f"\n止まったままの録音を、続きから行います：{Path(command[0]).name}", flush=True)
            process(parser.parse_args([*command, "--resume"]), AUTO)
        except (Exception, SystemExit) as e:  # noqa: BLE001  何で失敗しても、知らせてやめる（頼まれた録音は終わっている）
            error = as_tool_error(e)
            print(error, flush=True)
            popup(error)
            return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path, nargs="?", help="音声ファイル、またはテキストファイル（Teams・Notion）。--resume だけなら、止まったままの録音を全部")
    parser.add_argument("--text", type=Path, default=None, help="組み合わせるテキストファイル（既定：同じ名前のもの）")
    parser.add_argument("--name", default=None, help="出力先の名前（既定：入力ファイル名）")
    parser.add_argument("--speakers", type=int, default=None, help="参加人数")
    parser.add_argument("--no-diarize", action="store_true", help="②話者分離（pyannote）を飛ばす")
    again = parser.add_mutually_exclusive_group()
    again.add_argument("--resume", action="store_true", help="続きから（終わっていて、設定も変わっていない工程は飛ばす）")
    again.add_argument("--from", type=int, choices=(1, 2, 3), default=None, dest="start", help="①②③のどれからやり直すか")
    parser.add_argument("--then-minutes", action="store_true", help="続けて④を行う印を記録に残し、止まったままの録音は再開しない（new_meeting.py が①〜④を続けて行うときに付ける。再開は④のあとに行う）")
    parser.add_argument("--estimate", action="store_true", help="見込みの処理時間だけを表示して終わる")
    args = parser.parse_args()
    if not args.input and not args.resume:
        parser.error("音声ファイルかテキストファイルを指定してください")
    try:
        if args.input:
            process(args)
    finally:
        if not args.estimate:
            wake(TRANSCRIPTS)  # 見張りが止まっていても、順番待ちの録音が残らないようにする（REQ-U34）
    if not args.estimate and not args.then_minutes and (not args.input or choice("auto_resume") == DO):
        restart_stopped(parser, args.input.stem if args.input else "")


def process(args: argparse.Namespace, how: str = "続きから") -> None:
    """1つの録音（テキスト）を処理する。how：続きから行うときに、記録に残す呼び名。"""
    src = args.input.resolve()
    for path in filter(None, (src, args.text)):
        if not path.exists():
            raise ToolError("U101", f"{path} が見つかりません。置き場所と名前を確かめてください")
    status = None if args.estimate else RunStatus(transcript_stem(args.name or src.stem))
    try:
        job = choose_job(args, src)
        print(f"入力：{job.mode}（音声：{job.audio.name if job.audio else 'なし'}、テキスト：{job.text.name if job.text else 'なし'}）→ {job.name}",
              flush=True)
        if job.mode == "音声のみ":
            print(f"② 話者分離（pyannote）：{'する' if job.diarize else 'しない'}（{job.reason}）", flush=True)
        print_estimate(job.audio, job.info, job.mode, job.diarize)
        if status:
            status = RunStatus(transcript_stem(job.name))
            run(args, job, status, how)
    except (Exception, KeyboardInterrupt, ToolError) as e:
        if status and code_of(e) != "R103":
            if how == AUTO:  # 頼まれた始め方ではないので、引数を残さない
                record_failure(status, e)
            else:
                record_failure(status, e, command_of(args), next_step(args))
        if isinstance(e, KeyboardInterrupt):
            raise ToolError("R102") from None
        raise
    if status and not args.then_minutes:  # ④まで続けるときは、④が終わってから知らせる
        mail_done("①〜③")


if __name__ == "__main__":
    step_main(main)
