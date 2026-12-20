"""新しい会議と録音の範囲（GitHub Issue #71、要件 REQ-U22・U23。統合アプリの「新しい会議」「録音の範囲の編集」と同じ関数）。

録音やテキストを input/ に置き、会議情報ファイル（<名前>.会議情報.txt）を書き、①〜③の一括実行（run_pipeline.py）を始める。
重い処理を同時に動かさないよう、ほかの録音を処理している間は始めない（REQ-U12 の順番待ちの列ができるまで）。
④議事録の作成は、画面で選んだモデルで、この PC の Claude Code を裏で起動し、議事録作成スキルで行う（REQ-U25。
スキルか API かは REQ-U14 で決めるまで、今のスキルを使う）。裏で動くので、議事録作成に要る操作だけを許可して起動する。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/new_meeting.py list                 # input/ の録音・テキストの一覧
    .venv/Scripts/python src/new_meeting.py estimate <ファイル名>  # 見込みの処理時間
    .venv/Scripts/python src/new_meeting.py range <ファイル名> 4:40 1:02:30   # 会議の開始・終了の位置を会議情報に書く（"" で空欄）
    .venv/Scripts/python src/new_meeting.py start <ファイル名>     # ①〜③を始める（終わるのを待たない）
    .venv/Scripts/python src/new_meeting.py minutes <ファイル名> sonnet   # ④〜Word を、選んだモデルで始める（終わるのを待たない）
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from errors import ToolError
from meeting_info import FIELDS, audio_seconds, info_path, parse, position, template
from paths import AUDIO_EXT, INPUT, LOGS, ROOT, TEXT_EXT, TRANSCRIPTS
from run_status import (
    DONE,
    RUNNING,
    alive,
    now,
    overview,
    read_or_empty,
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


def inputs(input_dir: Path | None = None, transcripts: Path | None = None) -> list[dict]:
    """input/ の録音・テキストの一覧（名前の順）。処理の状態は録音ステータス確認と同じ（REQ-U22）。"""
    input_dir, transcripts = input_dir or INPUT, transcripts or TRANSCRIPTS
    if not input_dir.is_dir():
        return []
    states = states_of(transcripts)
    rows = []
    for path in sorted(p for p in input_dir.iterdir() if is_input(p)):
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


def states_of(transcripts: Path | None = None) -> dict[str, str]:
    """録音ごとの処理の状態（録音ステータス確認と同じ判断）。"""
    return {r["録音"]: r["状態"] for r in overview(transcripts or TRANSCRIPTS)}


def busy(states: dict[str, str]) -> list[str]:
    """今、処理中の録音。"""
    return [stem for stem, state in states.items() if state == RUNNING]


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


def start(path: Path, transcripts: Path | None = None, logs: Path | None = None) -> Path:
    """①〜③の一括実行を始める。終わるのは待たない。ほかの録音を処理中なら始めない（REQ-U22・U12）。返すのはログ。"""
    running = busy(states_of(transcripts))
    if running:
        raise ToolError("R103", f"ほかの録音（{'、'.join(running)}）を処理中です。PC の負荷を抑えるため、終わってから始めてください")
    if not info_path(path).exists():
        raise ToolError("U201", "会議情報がありません。先に会議情報を入れて保存してください")
    log = (logs or LOGS) / f"{path.stem}.pipeline.log"
    spawn([sys.executable, str(ROOT / "src" / "run_pipeline.py"), str(path)], log)
    return log


# 裏で動く Claude Code に許す操作（議事録作成スキルが使うものだけ。ほかの操作は確認が出せないので止まる）
MINUTES_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Agent", "Skill", "Bash(.venv/Scripts/python:*)", "Bash(.venv\\Scripts\\python:*)",
                 "PowerShell(.venv/Scripts/python:*)", "PowerShell(.venv\\Scripts\\python:*)"]
MINUTES_PROMPT = ("{name} の議事録を作って（議事録作成スキル）。録音は input/{file} で、①〜③はもう終わっているので、②話者対応表の確認から始める。"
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


def write_minutes(path: Path, model: str, transcripts: Path | None = None, logs: Path | None = None) -> Path:
    """④議事録の作成〜Word の出力を、選んだモデルの Claude Code で始める。終わるのは待たない（REQ-U25）。返すのはログ。

    ①〜③が済んでいない・何かを処理中・選べないモデル・Claude Code がないときは始めない。
    """
    states = states_of(transcripts)
    if kind_of(path) == "録音" and states.get(path.stem) != DONE:
        raise ToolError("A102", "①〜③がまだ済んでいません。録音ステータス確認で「済」になってから始めてください")
    running = busy(states)
    if running or alive(minutes_job(path, transcripts).get("process")):
        raise ToolError("R103", f"処理中のものがあります（{'、'.join(running) or path.stem + ' の④'}）。終わってから始めてください")
    calls = dict(claude_models())
    if model not in calls:
        raise ToolError("S103", f"モデル「{model}」は選べません（{' / '.join(calls) or 'なし'}）。設定の「モデル一覧」を確かめてください")
    claude = shutil.which("claude")
    if not claude:
        raise ToolError("S103", "この PC で Claude Code（claude コマンド）が見つかりません。Claude Code を入れてから始めてください")
    log = (logs or LOGS) / f"{path.stem}.minutes.log"
    command = [claude, "-p", MINUTES_PROMPT.format(name=path.stem, file=path.name), "--model", calls[model],
               "--permission-mode", "acceptEdits", "--allowedTools", *MINUTES_TOOLS]
    proc = spawn(command, log)
    job = job_path(path, transcripts)
    job.parent.mkdir(parents=True, exist_ok=True)
    write_json(job, {"model": model, "start": now(), "log": log.name, "process": {"pid": proc.pid, "started": started_at(proc.pid)}})
    return log


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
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
        print(f"④を始めました（ログ：logs/{write_minutes(find(args[1]), args[2]).name}）")
    elif args[:1] == ["start"] and len(args) == 2:
        print(f"始めました（ログ：logs/{start(find(args[1])).name}）。状態は run_status.py --all で見られます")
    else:
        raise ToolError("U101", "使い方：new_meeting.py list | estimate <ファイル名> | range <ファイル名> <開始> <終了> | start <ファイル名> | minutes <ファイル名> <モデル>")


if __name__ == "__main__":
    from errors import step_main

    step_main(main)
