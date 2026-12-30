"""新しい会議と録音の範囲（GitHub Issue #71、要件 REQ-U22・U23。統合アプリの「新しい会議」「録音の範囲の編集」と同じ関数）。

録音やテキストを input/ に置き、会議情報ファイル（<名前>.会議情報.txt）を書き、①〜③の一括実行（run_pipeline.py）を始める。
ほかの録音を処理中でも必ず受け付け、PC に余裕があればすぐ並行で始め、なければ順番待ちの列（run_queue.py）に入れる（REQ-U12・U31・U34）。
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
    .venv/Scripts/python src/new_meeting.py rerun <録音の名前> [sonnet]   # 止まった録音の続きを行う（④まで行うものはモデルを付ける。終わるのを待たない）
    （run-all・run-minutes <ファイル名> <モデル> は、start・minutes・rerun が裏で動かす入口、run-queue は順番待ちの列の見張り。人は打たない）
"""

import re
import shutil
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from errors import ToolError, code_of, code_of_exit, failure
from meeting_info import FIELDS, audio_seconds, info_path, parse, position, template
from notice_mail import mail_done, mail_failure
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
from resume import IMPORT, TRANSCRIBE
from run_queue import (
    JUST_STARTED_SEC,
    ensure_waiter,
    just_started,
    last_start,
    launch,
    locked,
    mark_start,
    pc_load,
    read_queue,
    write_queue,
)
from run_status import (
    DONE,
    FAILED,
    MINUTES_RUN,
    MINUTES_STEP,
    RUNNING,
    RunStatus,
    alive,
    lane,
    newest_word,
    names_of,
    now,
    overview,
    peek_recorded,
    process_id,
    read_or_empty,
    ready_for_minutes,
    recorded,
    started_at,
    write_json,
)

STARTED_NOW = "いま始めたところです。30秒ほど待ってから、状態を確かめてください"
BUSY_NOW = "この録音は今も処理中です（④を含む）。終わってから始めてください"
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


def input_of(name: str, input_dir: Path | None = None, kind: str = "録音") -> Path:
    """録音ステータス確認の「録音」と同じ名前の、input/ の録音・テキスト。両方あれば kind の方。どちらもなければ <名前>.m4a（④は文字起こしだけで作れる。REQ-U25）。"""
    same = [p for p in input_files(input_dir) if p.stem == name]
    return min(same, key=lambda p: kind_of(p) != kind, default=(input_dir or INPUT) / f"{name}.m4a")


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


def busy(transcripts: Path | None = None, only4: bool = False) -> list[str]:
    """今、①〜③を処理中の録音。only4 なら④を実行中の録音（④は PC の中の重い処理ではないので、分けて数える）。"""
    return [name for name, status in recorded(transcripts or TRANSCRIPTS)
            if status and status.running() and (status.current().get("step") == MINUTES_STEP) == only4]


def spawn(command: list[str], log: Path, names: set[str]) -> None:
    """録音（names はそれを見分ける名前）の処理を裏で始め、始めたことを残す（locked の中で、直前に始めたものがないことを確かめてから使う）。"""
    mark_start(names, log.parent)
    launch(command, log)


def in_progress(names: set[str], transcripts: Path) -> bool:
    """この録音を処理中か（④を含む）。出力の名前が録音と違う処理（<名前>_話者分離なし など）も、始めたときの引数で見分ける。"""
    return any(names & {name, Path((status.pipeline_run().get("command") or [""])[0]).stem}
               for name, status in recorded(transcripts) if status and status.running())


def refuse_busy(names: set[str], transcripts: Path, logs: Path) -> None:
    """同じ録音が処理中・順番待ち・始めた直後なら止める（locked の中で使う）。"""
    if in_progress(names, transcripts):
        raise ToolError("R103", BUSY_NOW)
    if number := waiting_number(names, transcripts, logs):
        raise ToolError("R103", f"この録音はもう順番待ちに入っています（{number}番目）。順番が来ると自動で始まります")
    started, ago = last_start(logs)
    if ago < JUST_STARTED_SEC and names & started:  # まだ状態が書かれず処理中と分からないので、ボタンの二度押しで二重に動かさない
        raise ToolError("R103", STARTED_NOW)


def room(transcripts: Path, logs: Path, only4: bool = False) -> bool:
    """PC に、①〜③をもう1本始める余裕があるか（REQ-U31）。1本も動いていなければ、空きを見ずに始める。only4 なら、④の本数だけを見る。"""
    from setting import load, number

    if just_started(logs):
        return False
    running = len(busy(transcripts, only4))
    if not running:
        return True
    values = load()
    if only4:
        return running < number("parallel_minutes_max", values)
    if running >= number("parallel_max", values) or last_start(logs)[1] < number("queue_check_sec", values):
        return False
    pc = pc_load()
    return pc is not None and pc[0] >= number("parallel_min_free_gb", values) and pc[1] <= number("parallel_max_cpu", values)


def position_of(names: set[str], items: list[dict]) -> int:
    """順番待ちの何番目か（④だけの録音は、④だけの中で数える）。列になければ 0。"""
    return next((i for only4 in (False, True) for i, item in enumerate(lane(items, only4), 1) if names & names_of(item)), 0)


def waiting_number(names: set[str], transcripts: Path, logs: Path) -> int:
    """position_of と同じ。順番待ちなら、見張りが止まっていれば動かし直す（locked の中で使う。REQ-U34）。"""
    data = read_queue(transcripts)
    number = position_of(names, data["items"])
    if number and ensure_waiter(data, logs):
        write_queue(transcripts, data)
    return number


def start_item(item: dict, logs: Path) -> Path:
    """受け付けた録音の処理を始める（only4 なら④だけ、model があれば①〜④、なければ①〜③。args があれば続きから）。返すのはログ。"""
    path, model, args = Path(item["path"]), item["model"], item.get("args", [])  # args のない項目は、続きから行う仕組みの前のものと、最初から行うもの
    if item["only4"]:
        command, log = entry_command("run-minutes", path, model), minutes_log(path, logs)
    else:
        command = [*entry_command("run-all", path, model), *args] if model else pipeline_command(path, args)
        log = pipeline_log(path.stem, logs)
    spawn(command, log, names_of(item))
    return log


def accept(path: Path, model: str | None, only4: bool, transcripts: Path, logs: Path, args: list[str] | None = None) -> tuple[Path, int]:
    """PC に余裕があればすぐ始め、なければ列の最後に入れる（locked の中で使う）。④だけの録音と、①〜③を行う録音は、別々に並ぶ。
    args は、続きから行うときに一括実行へ渡す引数。返すのは、ログと、順番待ちの何番目か（すぐ始めたら 0）。"""
    data = read_queue(transcripts)
    item = {"path": str(path.resolve()), "model": model, "only4": only4, "added": now()} | ({"args": args} if args else {})
    if not lane(data["items"], only4) and room(transcripts, logs, only4):
        return start_item(item, logs), 0
    data["items"].append(item)
    ensure_waiter(data, logs)
    write_queue(transcripts, data)
    return minutes_log(path, logs) if only4 else pipeline_log(path.stem, logs), len(lane(data["items"], only4))


def start(path: Path, transcripts: Path | None = None, logs: Path | None = None, model: str | None = None) -> tuple[Path, int]:
    """①〜③を受け付ける。model があれば、①〜③が済んだら続けて④をそのモデルで行う（REQ-U22）。

    PC に余裕があればすぐ始め、なければ順番待ちの列に入れる（REQ-U12）。終わるのは待たない。同じ録音が処理中・順番待ちのとき、
    会議情報がないとき、①〜④で選べないモデル・Claude Code がないときは受け付けない。返すのは、ログと順番待ちの何番目か（すぐ始めたら 0）。
    """
    transcripts, logs = transcripts or TRANSCRIPTS, logs or LOGS
    with locked(transcripts):
        refuse_busy({path.stem}, transcripts, logs)
        if not info_path(path).exists():
            raise ToolError("U201", "会議情報がありません。先に会議情報を入れて保存してください")
        if model:
            claude_command(path, model_call(model))  # ①〜③の後で止まらないよう、受け付ける前に確かめる
        return accept(path, model, False, transcripts, logs)


ONLY4, ALL, UNTIL3 = "④だけ", "①〜④", "①〜③"  # 再処理で行う範囲


def missing_files(args: list[str], steps: set[str]) -> list[str]:
    """一括実行の引数 args と、前に行った工程から分かる、要るのに今はないファイル。"""
    files = [Path(args[0]), *(Path(value) for key, value in zip(args, args[1:]) if key == "--text")]
    missing = [f.name for f in files if not f.exists()]
    for step, kind, extensions in ((TRANSCRIBE, "録音", AUDIO_EXT), (IMPORT, "テキスト", TEXT_EXT)):  # 引数になくても、同じ名前のものを組み合わせる
        if step in steps and kind not in map(kind_of, files) and not any(files[0].with_suffix(e).exists() for e in extensions):
            missing.append(f"{files[0].stem} と同じ名前の{kind}")
    return missing


def rerun_plan(status: RunStatus) -> tuple[str, list[str]]:
    """止まった録音の「再処理」で行う範囲と、一括実行に渡す引数（REQ-U38）。行えなければ、理由を付けて U101 で止める。"""
    if status.runs[-1].get("how") == MINUTES_RUN:
        return ONLY4, []
    origin = status.origin()
    if not origin:
        raise ToolError("U101", "元のファイルが記録に残っていないので、再処理できません。「新しい会議」から始めてください")
    args = origin["command"]
    worked = next((run for run in reversed(status.runs) if run["steps"] and run.get("command")), {})  # 工程を始めた、最後の一括実行
    if worked.get("error") and not any(a == "--name" or a.startswith("--name=") for a in args):
        args = [*args, f"--name={status.name}"]  # 途中までの結果に続ける（設定を直すと、出力の名前が変わることがあるため）
    if missing := missing_files(args, {s["step"] for s in worked.get("steps", [])}):
        raise ToolError("U101", f"元のファイル（{'、'.join(missing)}）が元の場所にないので、再処理できません")
    return ALL if origin.get("then") == MINUTES_STEP else UNTIL3, [*args, "--resume"]


def rerun_text(scope: str) -> str:
    return "④だけをやり直す" if scope == ONLY4 else f"{scope}を続きから"


def rerun_notice(scope: str, number: int) -> str:
    """再処理を受け付けたことの知らせ。"""
    return f"{rerun_text(scope)}：" + (f"順番待ちの{number}番目に入れました。順番が来ると自動で始まります" if number else "始めました")


def stopped_status(name: str, transcripts: Path, minutes: Path) -> RunStatus:
    """エラーで止まったままの録音の記録（読むだけ）。記録のない名前・止まっていない録音なら止める。"""
    status = peek_recorded(name, transcripts)
    if status:
        status.close_stopped(minutes)  # メモリの中だけ
    if not status or not status.runs or not status.runs[-1].get("error"):
        raise ToolError("U101", f"「{name}」は、止まっていないか、処理の記録を読めないので、再処理できません。録音ステータス確認を開き直して、状態を確かめてください")
    return status


def rerun(name: str, model: str = "", input_dir: Path | None = None, transcripts: Path | None = None, minutes: Path | None = None,
          logs: Path | None = None) -> tuple[str, Path, int]:
    """エラーなどで止まった録音を、止まった工程の続きから行う（REQ-U38）。name は録音ステータス確認の「録音」。

    範囲は rerun_plan。④を行うときだけ model を使う。受け付け方は start・write_minutes と同じ。返すのは、行う範囲・ログ・順番待ちの何番目か。
    """
    transcripts, logs, minutes = transcripts or TRANSCRIPTS, logs or LOGS, minutes or MINUTES
    with locked(transcripts):
        if peek_recorded(name, transcripts):
            refuse_busy({name}, transcripts, logs)  # 処理中の録音は「止まっていない」でなく、処理中と知らせる
        status = stopped_status(name, transcripts, minutes)
        scope, args = rerun_plan(status)
        path = input_of(name, input_dir, "録音" if status.pipeline_run() else "テキスト")  # ①〜③の記録がないのは、テキストから④だけを始めたとき
        if scope == ONLY4:
            return scope, *accept_minutes(path, model, transcripts, logs)
        refuse_busy({name, Path(args[0]).stem}, transcripts, logs)
        if scope == ALL:
            claude_command(path, model_call(model), transcripts)  # ①〜③の後で止まらないよう、受け付ける前に確かめる
        return scope, *accept(path, model if scope == ALL else None, False, transcripts, logs, args)


def begin_next(transcripts: Path, logs: Path) -> bool:
    """見張りの1回分：余裕があれば、④だけの先頭か、①〜③を行う先頭の録音を1本始める。列が空なら、見張りの記録を消して False（見張りを終える）。"""
    with locked(transcripts):
        data = read_queue(transcripts)
        if not data["items"]:
            data.pop("waiter", None)  # 鍵の中で消すので、このあと列に入れる側が新しい見張りを起動する
            write_queue(transcripts, data)
            return False
        heads = [(items[0], only4) for only4 in (True, False) if (items := lane(data["items"], only4))]
        item = next((i for i, only4 in heads if not in_progress(names_of(i), transcripts) and room(transcripts, logs, only4)), None)
        if not item:
            return True
        rest = [i for i in data["items"] if i is not item]
        write_queue(transcripts, data | {"items": rest})  # 先に外す（始めたあとに外せないと、同じ録音をもう一度始めてしまう）
        try:
            start_item(item, logs)
        except BaseException:
            write_queue(transcripts, data)
            raise
        print(f"{now()} 順番待ちの録音を始めました：{Path(item['path']).name}（残り {len(rest)} 本）", flush=True)
        return True


def watch_queue(transcripts: Path | None = None, logs: Path | None = None) -> None:
    """順番待ちの列の見張り：列が空になるまで、一定の間隔で begin_next を行う（REQ-U12）。待つ間も PC のスリープを止める。"""
    from run_pipeline import keep_awake
    from setting import DEFAULTS, load, number

    wait, awake = DEFAULTS["queue_check_sec"], None
    try:
        while True:
            try:
                values = load()
                wait = number("queue_check_sec", values)
                if awake is None:
                    keep_awake(True, values)
                    awake = values  # 始めと同じ設定で戻す
                if not begin_next(transcripts or TRANSCRIPTS, logs or LOGS):
                    return
            except (Exception, ToolError) as e:  # noqa: BLE001  何の誤りでも終わらず、次の間隔で見直す（書きかけの設定や記録など）
                print(f"{now()} 順番待ちの列を進められませんでした（{wait}秒後にもう一度見ます）：{e}", flush=True)
            time.sleep(wait)
    finally:
        if awake is not None:
            keep_awake(False, awake)


def pipeline_command(path: Path, args: list[str] | None = None) -> list[str]:
    """一括実行のコマンド。続きから行うときは、記録に残した引数 args（元のファイルから始まる）を渡す。"""
    return [sys.executable, str(ROOT / "src" / "run_pipeline.py"), *(args or [str(path)])]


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


def run_all(path: Path, model: str, transcripts: Path | None = None, minutes: Path | None = None, logs: Path | None = None,
            args: list[str] | None = None) -> dict | None:
    """①〜④の入口：①〜③の一括実行を終わるまで待ち、済んだら続けて④を行う（REQ-U22）。返すのは④の失敗の理由（済なら None）。

    一括実行が失敗した・①〜③が済んでいないときは④を始めず、一括実行の記録のコードで止める。args は、続きから行うときに一括実行へ渡す引数。
    """
    from setting import DO, choice

    returncode = subprocess.run([*pipeline_command(path, args), "--then-minutes"], cwd=ROOT, stdin=subprocess.DEVNULL, check=False).returncode
    status = status_of(path, transcripts)
    if returncode or not minutes_ready(path, status):
        error = (status.pipeline_run().get("error") if status else None) or {}
        raise ToolError(error.get("code", "A101"), f"①〜③が済まなかったので、④は始めません（{error.get('message', f'終了コード {returncode}')}）", told=bool(returncode))
    log = minutes_log(path, logs)
    print(f"①〜③が済んだので、④を始めます（ログ：logs/{log.name}）", flush=True)
    try:
        return run_minutes(path, model, transcripts, minutes, log)
    finally:  # 止まったままのほかの録音の再開（REQ-R17）。④の前に行うと、待つ間に同じ録音の④を二重に始められる
        if choice("auto_resume") == DO:
            launch([sys.executable, str(ROOT / "src" / "run_pipeline.py"), "--resume"], (logs or LOGS) / "resume.log")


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


def write_minutes(path: Path, model: str, transcripts: Path | None = None, logs: Path | None = None) -> tuple[Path, int]:
    """④議事録の作成〜Word の出力を、選んだモデルの Claude Code で行う（REQ-U25）。ほかの録音の処理中でも受け付ける。

    ④の本数が上限なら順番待ちの列に入れる（REQ-U12・U31）。終わるのは待たない。返すのは、ログと順番待ちの何番目か（すぐ始めたら 0）。
    ①〜③が済んでいない・同じ録音を処理中か順番待ち・選べないモデル・Claude Code がないときは受け付けない。
    Claude Code は④の入口（run_minutes）が起動し、終わり・失敗を処理の記録に残す（REQ-R22）。
    """
    transcripts, logs = transcripts or TRANSCRIPTS, logs or LOGS
    with locked(transcripts):
        return accept_minutes(path, model, transcripts, logs)


def accept_minutes(path: Path, model: str, transcripts: Path, logs: Path) -> tuple[Path, int]:
    """write_minutes の中身（locked の中で使う）。"""
    status = status_of(path, transcripts)
    if kind_of(path) == "録音" and status is None:
        raise ToolError("A102", "処理の記録を読めません。録音ステータス確認で「記録を読めない」になっていれば、①〜③を始め直してください")
    if not minutes_ready(path, status):
        raise ToolError("A102", NOT_READY)
    refuse_busy({path.stem}, transcripts, logs)
    if alive(minutes_job(path, transcripts).get("process")):
        raise ToolError("R103", BUSY_NOW)
    claude_command(path, model_call(model), transcripts)  # 選べないモデル・Claude Code がなければ、ここで止める
    return accept(path, model, True, transcripts, logs)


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
    if error:
        mail_failure(error)
    else:
        mail_done("④議事録の作成")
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
        log, number = write_minutes(find_for_minutes(args[1]), args[2])
        print(f"{f'④を順番待ちの{number}番目に入れました。順番が来ると自動で始まります' if number else '④を始めました'}（ログ：logs/{log.name}）")
    elif args[:1] == ["run-minutes"] and len(args) == 3:
        if error := run_minutes(find_for_minutes(args[1]), args[2]):
            raise ToolError(error["code"], error["message"])
        print("④が済みました", flush=True)
    elif args[:1] == ["rerun"] and len(args) in (2, 3):
        scope, log, number = rerun(*args[1:])
        print(f"{rerun_notice(scope, number)}（ログ：logs/{log.name}）。状態は run_status.py --all で見られます")
    elif args[:1] == ["run-all"] and len(args) >= 3:
        path = find_for_minutes(args[1]) if args[3:] else find(args[1])  # 続きからなら、出力の名前と同じ録音は input/ にないことがある
        if error := run_all(path, args[2], args=args[3:]):
            raise ToolError(error["code"], error["message"])
        print("①〜④が済みました", flush=True)
    elif args[:1] == ["start"] and len(args) in (2, 3):
        log, number = start(find(args[1]), model=args[2] if len(args) == 3 else None)
        did = f"順番待ちの{number}番目に入れました。PC に余裕ができると自動で始まります" if number else "始めました"
        print(f"{did}（ログ：logs/{log.name}）。状態は run_status.py --all で見られます")
    elif args == ["run-queue"]:
        watch_queue()
    else:
        raise ToolError("U101", "使い方：new_meeting.py list | estimate <ファイル名> | range <ファイル名> <開始> <終了> | start <ファイル名> [<モデル>] | minutes <ファイル名> <モデル> | rerun <録音の名前> [<モデル>]")


if __name__ == "__main__":
    from errors import step_main

    step_main(main)
