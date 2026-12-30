"""処理中・順番待ちの録音の完了予定時刻（GitHub Issue #120。要件 REQ-U33、仕様書「統合アプリケーション」の「録音ステータス確認」）。

録音ステータス確認の画面と run_status.py --all が、run_status.overview の行に足すために使う。何も書き換えない。
"""

from datetime import datetime, timedelta
from pathlib import Path

from errors import ToolError
from meeting_info import audio_seconds, info_path
from paths import AUDIO_EXT, TEXT_EXT
from run_status import (
    DONE,
    FINISH,
    MINUTES_STEP,
    QUEUED,
    RUNNING,
    WAITING,
    RunStatus,
    lane,
    read_or_empty,
    source_of,
    waiting_items,
)
from setting import diarize_enabled, estimate, load, time_ratios

CHECK_STEP = "⑤ 自己点検"  # ④のスキルが続けて行う（setting.RATIO_KEYS と同じ名前）
LATE = "見込みを過ぎています"


def length_of(path: Path | None, stem: Path) -> float | None:
    """録音の長さ（秒）。①の記録になければ、録音のファイルから読む。"""
    seconds = read_or_empty(Path(f"{stem}.meta.json")).get("audio_duration_sec")
    return seconds or (audio_seconds(path) if path and path.suffix.lower() in AUDIO_EXT and path.exists() else None)


def text_only(path: Path | None) -> bool:
    """テキストだけの会議か。①〜③は取り込みだけですぐ終わるので、待ち時間に数えない（長さがないので、④の見込みは出せない）。"""
    return bool(path) and path.suffix.lower() in TEXT_EXT and not any(path.with_suffix(e).exists() for e in AUDIO_EXT)


def step_time(step: str, seconds: float, ratios: dict) -> timedelta:
    """工程の見込みの時間。倍率のない短い工程は 0。④は、続けて行う⑤も足す。"""
    names = (MINUTES_STEP, CHECK_STEP) if step == MINUTES_STEP else (step,)
    return timedelta(seconds=sum(ratios.get(name, 0) for name in names) * seconds)


def shown(finish: datetime, now: datetime, to_minutes: bool, note: str = "") -> str:
    day = "" if finish.date() == now.date() else f"{finish:%m/%d} "
    return f"{day}{finish:%H:%M}ごろ（{'④まで' if to_minutes else '①〜③まで'}{note}）"


def running_finish(status: RunStatus, seconds: float, ratios: dict, now: datetime) -> tuple[datetime, str]:
    """処理中の録音の、今の実行（④なら④）が終わる予定と、一覧に出す文。"""
    last = status.runs[-1]
    current = next((s for s in last["steps"] if s["state"] == RUNNING), None)
    expected = datetime.fromisoformat(current["start"]) + step_time(current["step"], seconds, ratios) if current else now
    rest = sum((step_time(s["step"], seconds, ratios) for s in last["steps"] if s["state"] == WAITING), timedelta())
    end = max(expected, now) + rest
    then = last.get("then") == MINUTES_STEP
    late = expected < now
    if late and not rest and not then:
        return end, LATE
    finish = end + step_time(MINUTES_STEP, seconds, ratios) if then else end
    to_minutes = then or bool(current and current["step"] == MINUTES_STEP)
    return end, shown(finish, now, to_minutes, f"。{LATE}" if late else "")


def finish_of(name: str, transcripts: Path, ratios: dict, now: datetime) -> tuple[datetime | None, str]:
    """処理中の録音 name の running_finish。長さが分からない・記録が読めない・時刻の形が違うときは、予定なし。"""
    stem = transcripts / name / name
    try:
        status = RunStatus.peek(stem)
        command = status.pipeline_run().get("command")
        source = Path(command[0]) if command else None
        if text_only(source):
            return None if status.current().get("step") == MINUTES_STEP else now, ""  # ④が終わる時刻は分からない
        seconds = length_of(source, stem)
        return running_finish(status, seconds, ratios, now) if seconds else (None, "")
    except (AttributeError, KeyError, ValueError, TypeError, IndexError):
        return None, ""


def finished_steps(item: dict, stem: Path) -> set[str]:
    """続きから行う順番待ちの録音の、済んでいて飛ばす工程。最初から行うものは空。"""
    status = RunStatus.peek(stem) if item.get("args") else None
    return {s["step"] for s in status.steps() if s["state"] == DONE} if status else set()


def add_finish(rows: list[dict], transcripts: Path, now: datetime | None = None) -> list[dict]:
    """処理中と順番待ちの行に、完了予定を足す。見込みを出せない行は空欄のままにする（一覧は止めない）。"""
    if not any(r["状態"] in (RUNNING, QUEUED) for r in rows):
        return rows
    now = now or datetime.now()
    try:
        values = load()
        ratios = time_ratios(values)[0]
    except ToolError:
        return rows
    ends, minutes_ends = [now], []  # 動いている①〜③と、動いている④が終わる予定
    for row in rows:
        if row["状態"] == RUNNING:
            end, row[FINISH] = finish_of(row["録音"], transcripts, ratios, now)
            (minutes_ends if row["工程"] == MINUTES_STEP else ends).append(end)
    by_name, items = {r["録音"]: r for r in rows}, waiting_items(transcripts)
    free = None if None in minutes_ends else min(minutes_ends, default=now)
    for item in lane(items, only4=True):  # ④だけ：いちばん早く空くところから、1本ずつ続くとする
        path = Path(item["path"])
        row, seconds = by_name.get(path.stem), length_of(path, transcripts / path.stem / path.stem)
        if not free or not seconds:
            break
        if row and row["状態"] == QUEUED:
            free += step_time(MINUTES_STEP, seconds, ratios)
            row[FINISH] = shown(free, now, True)
    if None in ends:
        return rows  # 前の処理の予定が分からないので、順番待ちの予定も出せない
    free = max(ends)
    for item in lane(items, only4=False):
        name, source = Path(item["path"]).stem, source_of(item)
        row, stem = by_name.get(name), transcripts / name / name
        if not row or row["状態"] != QUEUED or text_only(source):
            continue
        seconds, finished = length_of(source, stem), finished_steps(item, stem)
        try:
            steps = estimate(seconds, diarize_enabled(info_path(source), values)[0], ratios) if seconds else []
        except ToolError:
            steps = []
        if not steps:
            break  # この録音が終わる予定が分からないので、後ろの録音の予定も出せない
        free += timedelta(minutes=sum(m for step, m in steps if step not in (MINUTES_STEP, CHECK_STEP, *finished)))
        finish = free + step_time(MINUTES_STEP, seconds, ratios) if item["model"] else free
        row[FINISH] = shown(finish, now, bool(item["model"]))
    return rows
