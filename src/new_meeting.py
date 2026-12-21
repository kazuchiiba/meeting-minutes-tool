"""新しい会議と録音の範囲（GitHub Issue #71、要件 REQ-U22・U23。統合アプリの「新しい会議」「録音の範囲の編集」と同じ関数）。

録音やテキストを input/ に置き、会議情報ファイル（<名前>.会議情報.txt）を書き、①〜③の一括実行（run_pipeline.py）を始める。
重い処理を同時に動かさないよう、ほかの録音を処理している間は始めない（REQ-U12 の順番待ちの列ができるまで）。
④議事録の作成は、画面で選んだモデルで、この PC の Claude Code を裏で起動し、議事録作成スキルで行う（REQ-U25・U14。
API で呼ぶ形にはしない）。裏で動くので、議事録作成に要る操作だけを許可して起動する。
Claude Code は④の入口（run-minutes）から起動し、入口が終わるまで待って、④の始め・終わり・失敗を処理の記録に残す（REQ-R22）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/new_meeting.py list                 # input/ の録音・テキストの一覧
    .venv/Scripts/python src/new_meeting.py estimate <ファイル名>  # 見込みの処理時間
    .venv/Scripts/python src/new_meeting.py range <ファイル名> 4:40 1:02:30   # 会議の開始・終了の位置を会議情報に書く（"" で空欄）
    .venv/Scripts/python src/new_meeting.py start <ファイル名> sonnet     # ①〜④を、選んだモデルで続けて行う（終わるのを待たない）
    .venv/Scripts/python src/new_meeting.py start <ファイル名>     # ①〜③で止める（終わるのを待たない）
    .venv/Scripts/python src/new_meeting.py minutes <ファイル名> sonnet   # ④〜Word だけを、選んだモデルで始める（終わるのを待たない）
    （run-all・run-minutes <ファイル名> <モデル> は、start・minutes が裏で動かす入口。人は打たない）
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path

from errors import ToolError, code_of, code_of_exit, failure
from meeting_info import FIELDS, audio_seconds, info_path, parse, position, template
from paths import (
    AUDIO_EXT,
    INPUT,
    LOGS,
    MINUTES,
    ROOT,
    TEXT_EXT,
    TRANSCRIPTS,
    pipeline_log,
)
from run_status import (
    DONE,
    FAILED,
    MINUTES_RUN,
    MINUTES_STEP,
    RUNNING,
    RunStatus,
    alive,
    newest_word,
    now,
    overview,
    process_id,
    read_or_empty,
    ready_for_minutes,
    started_at,
    write_json,
)

KINDS = (*AUDIO_EXT, *TEXT_EXT)
INPUT_COLUMNS = ["ファイル", "種類", "長さ（分）", "会議情報", "会議の開始位置", "会議の終了位置", "処理の状態"]
BAD_NAME = re.compile(r'[\\/:*?"<>|]|^\.|\.会議情報\.txt$')


def is_input(path: Path) -> bool:
    """input/ に置く録音かテキストか（会議情報ファイルは除く）。"""
    return path.is_file() and path.suffix.lower() in KINDS and not path.name.endswith(".会議情報.txt")


def kind_of(path: Path) -> str:
    return "録音" if path.suffix.lower() in AUDIO_EXT else "テキスト"


def find(name: str, input_dir: Path | None = None) -> Path:
    """input/ の直下のファイルを名前で探す。ほかの場所は指せない。"""
    input_dir = input_dir or INPUT
    path = input_dir / Path(name).name
    if Path(name).name != name or not is_input(path):
        raise ToolError("U101", f"input/ に「{name}」の録音・テキストがありません")
    return path


def find_for_minutes(name: str, input_dir: Path | None = None, transcripts: Path | None = None) -> Path:
    """④を行うファイルを探す。④は文字起こしから作るので、input/ に録音がなくても、処理の記録があればよい（REQ-U25）。"""
    path = (input_dir or INPUT) / name
    if Path(name).name != name or kind_of(path) != "録音" or path.exists():
        return find(name, input_dir)
    if not Path(f"{record_stem(path, transcripts)}.status.json").exists():
        raise ToolError("U101", f"「{name}」の録音が input/ になく、処理の記録もありません")
    return path


def input_files(input_dir: Path | None = None) -> list[Path]:
    """input/ の録音・テキスト（名前の順）。"""
    input_dir = input_dir or INPUT
    return sorted(p for p in input_dir.iterdir() if is_input(p)) if input_dir.is_dir() else []


def inputs(input_dir: Path | None = None, transcripts: Path | None = None, minutes: Path | None = None) -> list[dict]:
    """input/ の録音・テキストの一覧（名前の順）。処理の状態は録音ステータス確認と同じ（REQ-U22）。"""
    files = input_files(input_dir)
    if not files:
        return []
    states = {r["録音"]: r["状態"] for r in overview(transcripts or TRANSCRIPTS, minutes or MINUTES)}
    rows = []
    for path in files:
        info = read_info(path)
        seconds = audio_seconds(path) if kind_of(path) == "録音" else None
        rows.append({"ファイル": path.name, "種類": kind_of(path), "長さ（分）": f"{seconds / 60:.0f}" if seconds else "",
                     "会議情報": "あり" if info_path(path).exists() else "なし", "会議の開始位置": info.get("会議の開始位置", ""),
                     "会議の終了位置": info.get("会議の終了位置", ""), "処理の状態": states.get(path.stem, "")})
    return rows


def save_upload(name: str, chunks, input_dir: Path | None = None) -> Path:
    """画面から送られた録音・テキストを input/ に置く。同じ名前があれば上書きせずに止める（REQ-U22）。"""
    input_dir = input_dir or INPUT
    name = name.strip()
    if not name or BAD_NAME.search(name) or Path(name).suffix.lower() not in KINDS:
        raise ToolError("U101", f"「{name}」は置けません。録音（{' '.join(AUDIO_EXT)}）かテキスト（{' '.join(TEXT_EXT)}）を選んでください")
    path = input_dir / name
    if path.exists():
        raise ToolError("U101", f"input/ に同じ名前の「{name}」があります。名前を変えてから置いてください")
    input_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{name}.part")
    try:
        with tmp.open("wb") as f:
            for chunk in chunks:
                f.write(chunk)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def read_info(path: Path) -> dict:
    """会議情報ファイルの値。なければ空の値。"""
    info = info_path(path)
    return parse(info.read_text(encoding="utf-8")) if info.exists() else parse("")


def write_info(path: Path, values: dict) -> Path:
    """会議情報ファイルを書く。values にない欄と話者対応表は、今の値を残す（会議情報のひな形の形で書く。REQ-U22）。"""
    current = read_info(path)
    merged = current | {k: v for k, v in values.items() if k in FIELDS}
    if isinstance(merged["参加者"], str):
        merged["参加者"] = [p.strip() for p in re.split(r"[、,]", merged["参加者"]) if p.strip()]
    for field in ("会議の開始位置", "会議の終了位置"):  # 書き方が違えば、書く前に止める
        position(merged[field], field)
    from patterns import parse_list

    try:
        parse_list(merged["会議の種類"])
    except ValueError as e:
        raise ToolError("U205", f"会議情報：{e}") from e
    info = info_path(path)
    info.write_text(template(path, merged["参加者"], merged["記録者"] or "", merged), encoding="utf-8")
    return info


def set_range(path: Path, start: str, end: str) -> Path:
    """会議の開始・終了の位置（「4:40」「1:02:30」）を会議情報に書く。録音の長さを超えるか、逆なら止める（REQ-U23）。"""
    start, end = start.strip().replace("：", ":"), end.strip().replace("：", ":")
    a, b = position(start, "会議の開始位置"), position(end, "会議の終了位置")
    if a is not None and b is not None and a >= b:
        raise ToolError("U203", "会議の終了位置は、開始位置より後にしてください")
    seconds = audio_seconds(path)
    if seconds and max(a or 0, b or 0) > seconds:
        raise ToolError("U203", f"位置が録音の長さ（{seconds / 60:.1f}分）を超えています")
    return write_info(path, {"会議の開始位置": start, "会議の終了位置": end})


def estimate_of(path: Path) -> tuple[bool, str, list[tuple[str, float]]]:
    """今の会議情報と設定での、話者分離をするか・その理由・工程ごとの見込みの分（REQ-P09 と同じ求め方）。"""
    from setting import diarize_enabled, estimate

    seconds = audio_seconds(path) if kind_of(path) == "録音" else None
    diarize, reason = diarize_enabled(info_path(path)) if seconds else (False, "テキストのため①〜③はない")
    return diarize, reason, estimate(seconds, diarize) if seconds else []


def busy(transcripts: Path | None = None) -> list[str]:
    """今、①〜③を処理中の録音（④は PC の中の重い処理ではないので数えない）。"""
    return [r["録音"] for r in overview(transcripts or TRANSCRIPTS) if r["状態"] == RUNNING and r["工程"] != MINUTES_STEP]


LAUNCH = threading.Lock()


def spawn(command: list[str], log: Path) -> subprocess.Popen:
    """終わるのを待たずに裏で動かす。出力はログに足す。画面を閉じても処理は続く。

    始めた直後は、まだ状態が書かれず処理中と分からないので、30秒の間は次を始めない（ボタンの二度押しで二重に動かさない）。
    """
    log.parent.mkdir(parents=True, exist_ok=True)
    stamp = log.parent / ".last_start"
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with LAUNCH:
        if stamp.exists() and time.time() - stamp.stat().st_mtime < 30:
            raise ToolError("R103", "いま始めたところです。30秒ほど待ってから、状態を確かめてください")
        stamp.touch()
        if not log.exists() or not log.stat().st_size:  # Windows の PowerShell の Get-Content でも文字化けしないよう、先頭に BOM を付ける
            log.write_bytes(b"\xef\xbb\xbf")
        with log.open("a", encoding="utf-8") as out:
            return subprocess.Popen(command, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    env=os.environ | {"PYTHONUTF8": "1"}, creationflags=flags, start_new_session=os.name != "nt")


def start(path: Path, transcripts: Path | None = None, logs: Path | None = None, model: str | None = None) -> Path:
    """①〜③の一括実行を始める。model があれば、①〜③が済んだら続けて④をそのモデルで行う（REQ-U22）。

    終わるのは待たない。ほかの録音を処理中なら始めない（REQ-U22・U12）。①〜④は、選べないモデル・Claude Code がないときも始めない。返すのはログ。
    """
    running = busy(transcripts)
    if (status := status_of(path, transcripts)) and status.running():
        raise ToolError("R103", "この録音は今も処理中です（④を含む）。終わってから始めてください")
    if running:
        raise ToolError("R103", f"ほかの録音（{'、'.join(running)}）を処理中です。PC の負荷を抑えるため、終わってから始めてください")
    if not info_path(path).exists():
        raise ToolError("U201", "会議情報がありません。先に会議情報を入れて保存してください")
    if model:
        claude_command(path, model_call(model))  # ①〜③の後で止まらないよう、始める前に確かめる
    log = pipeline_log(path.stem, logs or LOGS)
    spawn(entry_command("run-all", path, model) if model else pipeline_command(path), log)
    return log


def pipeline_command(path: Path) -> list[str]:
    return [sys.executable, str(ROOT / "src" / "run_pipeline.py"), str(path)]


def entry_command(verb: str, path: Path, model: str) -> list[str]:
    """裏で動かす④の入口（run-all・run-minutes）のコマンド。"""
    return [sys.executable, str(ROOT / "src" / "new_meeting.py"), verb, path.name, model]


def minutes_log(path: Path, logs: Path | None = None) -> Path:
    """④のログ（logs/<名前>.minutes.log）。"""
    return (logs or LOGS) / f"{path.stem}.minutes.log"


def minutes_ready(path: Path, status: RunStatus | None) -> bool:
    """④を始めてよいか：テキストはいつでも、録音は①〜③が済んで何も処理中でないとき（REQ-U25）。"""
    return kind_of(path) != "録音" or (status is not None and ready_for_minutes(status))


NOT_READY = "①〜③がまだ済んでいません。録音ステータス確認で「④待ち」になってから始めてください"


def run_all(path: Path, model: str, transcripts: Path | None = None, minutes: Path | None = None, logs: Path | None = None) -> dict | None:
    """①〜④の入口：①〜③の一括実行を終わるまで待ち、済んだら続けて④を行う（REQ-U22）。返すのは④の失敗の理由（済なら None）。

    一括実行が失敗した・①〜③が済んでいないときは④を始めず、一括実行の記録のコードで止める。
    """
    returncode = subprocess.run(pipeline_command(path), cwd=ROOT, stdin=subprocess.DEVNULL, check=False).returncode
    status = status_of(path, transcripts)
    if returncode or not minutes_ready(path, status):
        error = (status.pipeline_run().get("error") if status else None) or {}
        raise ToolError(error.get("code", "A101"), f"①〜③が済まなかったので、④は始めません（{error.get('message', f'終了コード {returncode}')}）")
    log = minutes_log(path, logs)
    print(f"①〜③が済んだので、④を始めます（ログ：logs/{log.name}）", flush=True)
    return run_minutes(path, model, transcripts, minutes, log)


# 裏で動く Claude Code に許す操作（議事録作成スキルが使うものだけ。ほかの操作は確認が出せないので止まる）
MINUTES_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Agent", "Skill", "Bash(.venv/Scripts/python:*)", "Bash(.venv\\Scripts\\python:*)",
                 "PowerShell(.venv/Scripts/python:*)", "PowerShell(.venv\\Scripts\\python:*)"]
MINUTES_PROMPT = ("{name} の議事録を作って（議事録作成スキル）。録音は input/{file} で、①〜③はもう終わっているので、②話者対応表の確認から始める。"
                  "記録者はその場にいないので、聞き返すことは推定で進めて【推定】を付け、声の確認画面は開かず、最後の報告にまとめる。")
MINUTES_PROMPT_NO_INPUT = ("{name} の議事録を作って（議事録作成スキル）。①〜③はもう終わっていて、文字起こしは transcripts/{name}/ にある。"
                           "input/ に同じ名前の録音はないので、録音は探さず、文字起こしだけで作る。{source}会議情報は{info}②話者対応表の確認から始める。"
                           "記録者はその場にいないので、聞き返すことは推定で進めて【推定】を付け、声の確認画面は開かず、最後の報告にまとめる。")


def job_path(path: Path, transcripts: Path | None = None) -> Path:
    """④の実行の記録の置き場所（transcripts/<名前>/<名前>.minutes_job.json）。"""
    return (transcripts or TRANSCRIPTS) / path.stem / f"{path.stem}.minutes_job.json"


def minutes_job(path: Path, transcripts: Path | None = None) -> dict:
    """④の実行の記録。なければ空。"""
    return read_or_empty(job_path(path, transcripts))


def claude_models() -> list[tuple[str, str]]:
    """④に選べるモデル：設定の「モデル一覧」で提供元が Claude の、使えるもの（名前, 呼び出し名）。"""
    from setting import model_list

    return [(name, call) for name, (provider, call, usable) in model_list().items() if provider == "Claude" and usable and call]


def record_stem(path: Path, transcripts: Path | None = None) -> Path:
    """その録音の処理の記録の置き場所（transcripts/<名前>/<名前>。拡張子は RunStatus が付ける）。"""
    return (transcripts or TRANSCRIPTS) / path.stem / path.stem


def status_of(path: Path, transcripts: Path | None = None) -> RunStatus | None:
    """その録音の処理の記録（読むだけ）。"""
    return RunStatus.peek(record_stem(path, transcripts))


def write_minutes(path: Path, model: str, transcripts: Path | None = None, logs: Path | None = None) -> Path:
    """④議事録の作成〜Word の出力を、選んだモデルの Claude Code で始める。終わるのは待たない（REQ-U25）。返すのはログ。

    ①〜③が済んでいない・何かを処理中・選べないモデル・Claude Code がないときは始めない。
    Claude Code は④の入口（run_minutes）が起動し、終わり・失敗を処理の記録に残す（REQ-R22）。
    """
    status = status_of(path, transcripts)
    if kind_of(path) == "録音" and status is None:
        raise ToolError("A102", "処理の記録を読めません。録音ステータス確認で「記録を読めない」になっていれば、①〜③を始め直してください")
    if not minutes_ready(path, status):
        raise ToolError("A102", NOT_READY)
    running = busy(transcripts)
    if running or alive(minutes_job(path, transcripts).get("process")):
        raise ToolError("R103", f"処理中のものがあります（{'、'.join(running) or path.stem + ' の④'}）。終わってから始めてください")
    claude_command(path, model_call(model), transcripts)  # 選べないモデル・Claude Code がなければ、ここで止める
    log = minutes_log(path, logs)
    spawn(entry_command("run-minutes", path, model), log)
    return log


def model_call(model: str) -> str:
    """④に選べるモデルの呼び出し名。選べなければ止める。"""
    calls = dict(claude_models())
    if model not in calls:
        raise ToolError("S103", f"モデル「{model}」は選べません（{' / '.join(calls) or 'なし'}）。設定の「モデル一覧」を確かめてください")
    return calls[model]


def minutes_prompt(path: Path, transcripts: Path | None = None) -> str:
    """④で Claude Code に頼む文。input/ に録音がなければ、文字起こしと、元のファイルの会議情報から作るように頼む。"""
    if path.exists():
        return MINUTES_PROMPT.format(name=path.stem, file=path.name)
    status = status_of(path, transcripts)
    command = status.pipeline_run().get("command") if status else None
    source = Path(command[0]) if command else path
    info = next((i for i in (info_path(path), info_path(source)) if i.exists()), None)
    return MINUTES_PROMPT_NO_INPUT.format(
        name=path.stem, source=f"元のファイルは {source.name}。" if command else "",
        info=f" {f'input/{info.name}' if info.parent == path.parent else info} を使う（レビュー担当にも、このファイルを伝える）。" if info else "ないので、作らずに、会議名・日時・参加者は名前と文字起こしから推定する。")


def claude_command(path: Path, call: str, transcripts: Path | None = None) -> list[str]:
    """④を行う Claude Code のコマンド。Claude Code がなければ止める。"""
    claude = shutil.which("claude")
    if not claude:
        raise ToolError("S103", "この PC で Claude Code（claude コマンド）が見つかりません。Claude Code を入れてから始めてください")
    return [claude, "-p", minutes_prompt(path, transcripts), "--model", call,
            "--permission-mode", "acceptEdits", "--allowedTools", *MINUTES_TOOLS]


def run_minutes(path: Path, model: str, transcripts: Path | None = None, minutes: Path | None = None,
                log: Path | None = None) -> dict | None:
    """④の入口：処理の記録に④の工程を足し、Claude Code を起動して終わるまで待ち、終わり・失敗を記録する（REQ-R22）。

    済んでいる①〜③は、前の記録を写して「前の結果を使う」にする。Word ができて 0 で終われば済。返すのは失敗の理由（済なら None）。
    """
    status = RunStatus(record_stem(path, transcripts))
    if status.running():
        raise ToolError("R103")
    if not minutes_ready(path, status):
        raise ToolError("A102", NOT_READY)
    status.path.parent.mkdir(parents=True, exist_ok=True)
    status.close_stopped(minutes or MINUTES)
    record = {"step": MINUTES_STEP, "state": RUNNING, "start": now(), "settings": {"モデル": model}}
    before = [{**s, "reused": True} for s in status.steps() if s["step"] != MINUTES_STEP]
    status.start(MINUTES_RUN, [*before, record])
    write_json(job_path(path, transcripts), {"model": model, "start": record["start"], "log": minutes_log(path).name, "process": process_id()})
    folder = (minutes or MINUTES) / path.stem
    since = time.time()
    try:
        with log.open("a", encoding="utf-8") if log else nullcontext() as out:  # log がなければ、入口の出力のまま
            claude = subprocess.Popen(claude_command(path, model_call(model), transcripts), cwd=ROOT, stdin=subprocess.DEVNULL,
                                      stdout=out, stderr=subprocess.STDOUT if out else None)
        status.runs[-1]["child"] = {"pid": claude.pid, "started": started_at(claude.pid)}  # 入口が止まっても、動いている間は処理中
        status.save()
        returncode = claude.wait()
        error = (failure(code_of_exit(returncode), f"④の Claude Code が終了コード {returncode} で終わりました。"
                         f"ログ（logs/{minutes_log(path).name}）を見てください") if returncode
                 else failure("A101", f"④の Claude Code は終わりましたが、{folder.parent.name}/{path.stem}/ に Word ができていません。"
                              "ログを見てください") if newest_word(folder) <= since else None)
    except ToolError as e:
        error = failure(e.error_code, e.message)
    except KeyboardInterrupt:
        error = failure("R102", "記録者が④を止めました。もう一度④を始めると、④からやり直します")
    except OSError as e:
        error = failure("A101", f"④の Claude Code を起動できませんでした：{e}")
    except Exception as e:  # noqa: BLE001  想定外でも、④を「処理中」のまま残さない
        error = failure(code_of(e), f"④で想定外の誤りが起きました：{type(e).__name__}: {e}")
    record.update(state=FAILED if error else DONE, end=now(), **(error or {}))
    status.finish(error)
    return error


def main() -> None:  # 出力の文字コードは、入り口の step_main がそろえる
    args = sys.argv[1:]
    if args[:1] == ["list"]:
        for row in inputs():
            print("\t".join(row[c] for c in INPUT_COLUMNS))
    elif args[:1] == ["estimate"] and len(args) == 2:
        diarize, reason, steps = estimate_of(find(args[1]))
        print(f"話者分離：{'する' if diarize else 'しない'}（{reason}）")
        for step, minutes in steps:
            print(f"{step}\t約{minutes:.0f}分")
    elif args[:1] == ["range"] and len(args) == 4:
        print(f"書きました：{set_range(find(args[1]), args[2], args[3]).name}")
    elif args[:1] == ["minutes"] and len(args) == 3:
        print(f"④を始めました（ログ：logs/{write_minutes(find_for_minutes(args[1]), args[2]).name}）")
    elif args[:1] == ["run-minutes"] and len(args) == 3:
        if error := run_minutes(find_for_minutes(args[1]), args[2]):
            raise ToolError(error["code"], error["message"])
        print("④が済みました", flush=True)
    elif args[:1] == ["run-all"] and len(args) == 3:
        if error := run_all(find(args[1]), args[2]):
            raise ToolError(error["code"], error["message"])
        print("①〜④が済みました", flush=True)
    elif args[:1] == ["start"] and len(args) in (2, 3):
        log = start(find(args[1]), model=args[2] if len(args) == 3 else None)
        print(f"始めました（ログ：logs/{log.name}）。状態は run_status.py --all で見られます")
    else:
        raise ToolError("U101", "使い方：new_meeting.py list | estimate <ファイル名> | range <ファイル名> <開始> <終了> | start <ファイル名> [<モデル>] | minutes <ファイル名> <モデル>")


if __name__ == "__main__":
    from errors import step_main

    step_main(main)
