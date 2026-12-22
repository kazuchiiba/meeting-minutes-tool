"""処理の状態の記録（GitHub Issue #73。要件定義書 9章、仕様書「処理の再開とエラーコード」）。

transcripts/<名前>/<名前>.status.json に、一括実行のたびに、工程ごとの状態・時刻・使った設定・エラーを足す。
④議事録の作成も、始めるたびに工程「④ 議事録の作成」として足す（GitHub Issue #109。new_meeting.run_minutes）。
前の実行の分は消さない。最後の実行が、今の状態を表す。

今の状態を見る（プロジェクトルートで）:
    .venv/Scripts/python src/run_status.py <名前>
    .venv/Scripts/python src/run_status.py --all   # 記録のある録音すべての一覧（統合アプリの録音ステータス確認と同じ。GitHub Issue #71）

どの環境でも動くように、標準のライブラリだけを使う。
"""

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from paths import MINUTES, OLD, TRANSCRIPTS, move_into, replace_text, transcript_stem

WAITING, RUNNING, DONE, FAILED = "未着手", "処理中", "済", "失敗"
STOPPED, HALTED = "R101", "R102"  # errors.CODES の「処理が途中で止まった」「記録者が止めた」
AUTO = "自動で再開"  # 止まったままの録音を、ツールが続きから行った実行
MINUTES_STEP, MINUTES_RUN = "④ 議事録の作成", "④議事録の作成"  # ④の工程の名前（records.STEPS と同じ）と、④の実行の呼び名（how）


QUEUE_FILE = ".queue.json"  # 順番待ちの列（transcripts/ の直下。書くのは run_queue.py）


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def write_json(path: Path, data) -> None:
    replace_text(path, json.dumps(data, ensure_ascii=False, indent=1))


def started_at(pid: int) -> int | None:
    """動いているプログラムが始まった時刻を表す値。動いていなければ None。"""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
        return 0
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    created, ended, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
    ok = kernel.GetProcessTimes(handle, created, ended, kernel_time, user_time)
    kernel.CloseHandle(handle)
    if not ok or ended.dwLowDateTime or ended.dwHighDateTime:  # 終わったプログラムが、まだ残っているとき
        return None
    return created.dwHighDateTime << 32 | created.dwLowDateTime


def process_id(pid: int | None = None) -> dict:
    """プログラム（なければ、このプログラム）の番号と始まった時刻。番号は使い回されるので、時刻も合わせて見分ける。"""
    pid = pid or os.getpid()
    return {"pid": pid, "started": started_at(pid)}


def alive(process: dict | None) -> bool:
    return bool(process) and process["started"] is not None and started_at(process["pid"]) == process["started"]


def read_or_empty(path: Path) -> dict:
    """JSON を読む。ない・壊れているときは空（工程のプログラムが、始まる前に止まったときなど）。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class RunStatus:
    """1つの録音の処理の記録。記録を書けなくても、文字起こしなどの処理は止めない。"""

    def __init__(self, stem: Path, read_only: bool = False):
        """read_only なら記録を読むだけで、読めない記録も動かさず、例外をそのまま上げる（一覧を見るとき）。"""
        self.name = Path(stem).name
        self.path = Path(f"{stem}.status.json")
        self.step_file = Path(f"{stem}.step.json")  # 動いている工程のプログラムが書く（errors.step_main）
        self.runs = []
        self.readable = not read_only  # 見るだけのときは書かない
        if not self.path.exists():
            return
        if read_only:
            self.runs = json.loads(self.path.read_text(encoding="utf-8"))["runs"]
            if not (isinstance(self.runs, list) and all(isinstance(r, dict) and isinstance(r.get("steps", []), list) for r in self.runs)):
                raise ValueError("処理の記録の形が違います")
            return
        try:
            self.runs = json.loads(self.path.read_text(encoding="utf-8"))["runs"]
        except (ValueError, KeyError, TypeError):
            moved = move_into(self.path, self.path.parent / OLD)
            print(f"処理の記録を読めなかったので、{moved.parent.name}/{moved.name} に移しました", flush=True)
        except OSError as e:
            self.readable = False  # 前の記録を消さないよう、この実行の分は書かない
            print(f"処理の記録を開けませんでした（処理は続けます）：{e}", flush=True)

    @classmethod
    def peek(cls, stem: Path) -> "RunStatus | None":
        """記録を読むだけ（読めない記録も動かさない）。読めなければ None。"""
        try:
            return cls(stem, read_only=True)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self) -> None:
        if not self.readable:
            return
        try:
            write_json(self.path, {"runs": self.runs})
        except OSError as e:
            print(f"処理の記録を書けませんでした（処理は続けます）：{e}", flush=True)

    def steps(self) -> list[dict]:
        """今の状態（工程を始めた最後の実行の、工程ごとの記録）。"""
        return next((run["steps"] for run in reversed(self.runs) if run["steps"]), [])

    def current(self) -> dict:
        """今の工程の記録（処理中か失敗した工程。なければ最後の工程）。"""
        steps = self.steps()
        return next((s for s in steps if s["state"] in (RUNNING, FAILED)), steps[-1] if steps else {})

    def mine(self) -> bool:
        """最後の実行が、このプログラムが始めた、まだ終わっていないものか。"""
        return bool(self.runs) and "end" not in self.runs[-1] and self.runs[-1]["process"] == process_id()

    def running(self) -> bool:
        """前の一括実行か、その工程のプログラムが、まだ動いているか。"""
        last = self.runs[-1] if self.runs else {}
        if not last or last.get("end"):
            return False
        return (alive(last.get("process")) or alive(last.get("child"))  # child：④の入口が起動した Claude Code
                or alive(read_or_empty(self.step_file).get("process")))

    def close_stopped(self, minutes: Path = MINUTES) -> None:
        """「処理中」のまま動いているプログラムがない工程を、止まった（R101）とする。

        ④の入口だけが止まり、Claude Code が最後まで動いて Word を作っていれば、④は済とする（minutes は議事録のフォルダ）。
        """
        last = self.runs[-1] if self.runs else {}
        if not last or last.get("end") or self.running():
            return
        found = next((s for s in last["steps"] if s["state"] == RUNNING), None)
        if found and found["step"] == MINUTES_STEP and "child" in last and word_since(minutes / self.name, found.get("start")):
            found.update(state=DONE, end=now())
            last["end"] = found["end"]
            return
        where = f"{found['step']} の途中で" if found else ""
        last["error"] = {"code": STOPPED, "message": f"前回、{where}処理が止まりました。続きから再開できます"}
        last["end"] = now()
        note = read_or_empty(self.step_file)
        if found and "end" in note and "code" not in note:  # 一括実行が止まったあとに、工程は最後まで終わった
            found.update(state=DONE, end=note["end"])
        elif found:
            if "code" in note:  # 一括実行が止まったあとに、工程が別の理由で失敗した
                last["error"] = {k: note[k] for k in ("code", "message", "notify") if k in note}
            found.update(state=FAILED, **last["error"])

    def pipeline_run(self) -> dict:
        """①〜③の一括実行の、最後の実行（④の実行を除く）。なければ空。"""
        return next((run for run in reversed(self.runs) if run.get("how") != MINUTES_RUN), {})

    def origin(self) -> dict:
        """続きから行うときに引き継ぐ、元の始め方（引数 command と、続けて行う工程 then）が残る、最後の実行。なければ空。
        自動の再開は、頼まれた範囲によらず①〜③だけを行うので見ない。④の実行は引数を持たない。"""
        return next((run for run in reversed(self.runs) if run.get("command") and run.get("how") != AUTO), {})

    def interrupted(self) -> str | None:
        """再開するだけで直る止まり方（R101・R102）をしたままなら、そのコード。そのあとの、工程を始める前の失敗は数えない。"""
        last = next((run for run in reversed(self.runs) if run["steps"] and run["command"]), {})  # 続きからの引数のない実行（④）は見ない
        if not last or self.running():
            return None
        code = last["error"]["code"] if last.get("error") else None if last.get("end") else STOPPED
        return code if code in (STOPPED, HALTED) else None

    def auto_tries(self) -> int:
        """最後に続けて、自動で再開した回数。"""
        return next((i for i, run in enumerate(reversed(self.runs)) if run["how"] != AUTO), len(self.runs))

    def start(self, how: str, steps: list[dict], reason: str = "", command: list[str] | None = None, then: str = "") -> None:
        """実行を1つ足す。steps は工程ごとの記録（飛ばす工程は、前の記録に reused を付けたもの）、command は続きから行うための引数、
        then は続けて行う工程（①〜④を続けて行うときの④。なければ残さない）。"""
        self.runs.append({"start": now(), "how": how, "reason": reason, "command": command or [], "process": process_id(), "steps": steps,
                          **({"then": then} if then else {})})
        self.save()

    def finish(self, error: dict | None = None) -> None:
        self.runs[-1].update(end=now(), **({"error": error} if error else {}))
        self.save()


def show(status: RunStatus) -> None:
    if not status.runs:
        print("処理の記録はありません")
        return
    if status.running():
        print("今、処理中です")
    else:
        status.close_stopped()  # 見るだけで、ファイルは書き換えない
    for s in status.steps():
        note = f"  {s['message']}（{s['code']}）" if s.get("code") else "  前の結果を使う" if s.get("reused") else ""
        print(f"{s['step']:<14} {s['state']}  {s.get('start', '')} 〜 {s.get('end', '')}{note}")
    if error := status.runs[-1].get("error"):
        print(f"止まった理由：{error['message']}（{error['code']}）{'　知らせる相手：' + error['notify'] if 'notify' in error else ''}")
    print(f"これまでの実行：{len(status.runs)} 回")


def ready_for_minutes(status: RunStatus) -> bool:
    """①〜③の最後の実行が、エラーなく全工程済んでいて、何も動いていないか。④が済んだ・失敗した・止まったものも、④だけをやり直せる。"""
    last = status.pipeline_run()
    return (bool(last.get("steps")) and not last.get("error") and all(s["state"] == DONE for s in last["steps"])
            and not status.running())


def newest_word(folder: Path) -> float:
    """会議のフォルダの直下の Word の、いちばん新しい更新時刻（なければ 0）。Word が開いている間にできる ~$ のファイルは除く。"""
    return max((w.stat().st_mtime for w in folder.glob("*.docx") if not w.name.startswith("~$")), default=0.0) if folder.is_dir() else 0.0


def word_since(folder: Path, when: str | None) -> bool:
    """会議のフォルダの直下に、その時刻（ISO の文字）よりあとにできた Word があるか。時刻がない・読めなければ False。"""
    try:
        return bool(when) and newest_word(folder) > datetime.fromisoformat(when).timestamp()
    except ValueError:
        return False


def word_after(folder: Path, steps: list[dict]) -> bool:
    """最後の工程が終わったあとにできた Word があるか（④の記録がない会議のため。REQ-U15）。"""
    return word_since(folder, max((s["end"] for s in steps if s.get("end")), default=None))


UNREADABLE = "記録を読めない"
STOPPED_STATE, ERROR_STATE, MINUTES_WAITING, QUEUED = "止まった", "エラー", "④待ち", "順番待ち"
FINISH = "完了予定"  # forecast.add_finish が入れる
OVERVIEW_STATES = (RUNNING, QUEUED, MINUTES_WAITING, STOPPED_STATE, ERROR_STATE, DONE)  # 一覧の「状態」（記録なし・読めないを除く）
OVERVIEW_COLUMNS = ["録音", "状態", "工程", "済んだ工程", "始め", FINISH, "終わり", "理由", "知らせる相手", "実行の回数"]


def summary(name: str, status: RunStatus | None, minutes: Path = MINUTES) -> dict:
    """1つの録音の今の状態を、一覧の1行にする（記録は書き換えない。REQ-U15）。済は④まで終わったものだけ。"""
    row = dict.fromkeys(OVERVIEW_COLUMNS, "") | {"録音": name}
    if status is None:
        return row | {"状態": UNREADABLE}
    if not status.runs:
        return row | {"状態": "記録なし"}
    running = status.running()
    if not running:
        status.close_stopped(minutes)  # 見るだけで、ファイルは書き換えない
    steps, last = status.steps(), status.runs[-1]
    error = last.get("error") or {}
    current = status.current()
    done, has_minutes = sum(s["state"] == DONE for s in steps), any(s["step"] == MINUTES_STEP for s in steps)
    state = (RUNNING if running else STOPPED_STATE if error.get("code") in (STOPPED, HALTED)
             else ERROR_STATE if error else DONE if steps and done == len(steps) else WAITING)
    if not has_minutes:  # ④はまだ始めていなくても数える。①〜③だけ済んだものは、あとからできた Word があれば済（REQ-U15）
        word = state == DONE and word_after(minutes / name, steps)
        done += word
        if state == DONE and not word:
            state, current = MINUTES_WAITING, {"step": MINUTES_STEP}
    total = len(steps) + (not has_minutes)
    return row | {"状態": state, "工程": current.get("step", ""), "済んだ工程": f"{done} / {total}",
                  "始め": last.get("start", ""), "終わり": last.get("end", ""),
                  "理由": f"{error.get('message', '')}（{error.get('code', '')}）" if error else "",
                  "知らせる相手": error.get("notify", ""), "実行の回数": str(len(status.runs))}


def record_files(transcripts: Path = TRANSCRIPTS) -> list[Path]:
    """処理の記録（transcripts/*/*.status.json）のファイル（名前の順）。"""
    return sorted(transcripts.glob("*/*.status.json")) if transcripts.is_dir() else []


def peek_recorded(name: str, transcripts: Path) -> RunStatus | None:
    """画面などから渡された名前の録音の記録（読むだけ）。記録がない・読めない・ほかの場所を指す名前なら None。"""
    path = transcripts / name / f"{name}.status.json"
    return RunStatus.peek(path.with_name(name)) if name and Path(name).name == name and path.exists() else None


def recorded(transcripts: Path) -> list[tuple[str, RunStatus | None]]:
    """記録のある録音すべての、名前と記録（読むだけ。読めなければ None）。"""
    found = record_files(transcripts)
    names = [path.name.removesuffix(".status.json") for path in found]
    return [(name, RunStatus.peek(path.with_name(name))) for name, path in zip(names, found, strict=True)]


def overview(transcripts: Path = TRANSCRIPTS, minutes: Path = MINUTES) -> list[dict]:
    """記録のある録音すべての今の状態（統合アプリの録音ステータス確認と、--all が使う）。"""
    return with_queue([summary(name, status, minutes) for name, status in recorded(transcripts)], transcripts)


def queue_items(data: dict) -> list[dict]:
    """列のファイルの中の、順番待ちの録音。形が違えば例外（KeyError・TypeError・ValueError）。"""
    if not all(isinstance(i["path"], str) and {"model", "only4", "added"} <= i.keys() and isinstance(i.get("args", []), list) for i in data["items"]):
        raise ValueError("順番待ちの列の形が違います")
    return data["items"]


def waiting_items(transcripts: Path) -> list[dict]:
    """順番待ちの列（受け付けた順）を、見るだけのために読む。読めなければ空。"""
    try:
        return queue_items(read_or_empty(transcripts / QUEUE_FILE) or {"items": []})
    except (KeyError, TypeError, ValueError):
        return []


def source_of(item: dict) -> Path:
    """列の録音の、元のファイル。続きから行うもの（args がある）は、出力の名前が元のファイルと違うことがある。"""
    return Path((item.get("args") or [item["path"]])[0])


def names_of(item: dict) -> set[str]:
    """列の録音を見分ける名前：出力の名前と、元のファイルの名前。"""
    return {Path(item["path"]).stem, source_of(item).stem}


def lane(items: list[dict], only4: bool) -> list[dict]:
    """列のうち、④だけの録音か、①〜③を行う録音。④は重い処理ではないので、別々に並ぶ（REQ-U12）。"""
    return [i for i in items if i["only4"] == only4]


def with_queue(rows: list[dict], transcripts: Path) -> list[dict]:
    """順番待ちの録音の行を「順番待ち」にする。処理の記録がまだない録音は行を足す（処理中のものは変えない）。"""
    by_name = {r["録音"]: r for r in rows}
    items = waiting_items(transcripts)
    for item in items:
        name = Path(item["path"]).stem
        number = lane(items, item["only4"]).index(item) + 1
        steps = "④だけ" if item["only4"] else "①〜④" if item["model"] else "①〜③"
        if by_name.get(name, {}).get("状態") == RUNNING:
            continue
        by_name[name] = dict.fromkeys(OVERVIEW_COLUMNS, "") | {
            "録音": name, "状態": QUEUED, "工程": f"{number}番目（{steps}）", "始め": item["added"]}
    return list(by_name.values())


def main() -> None:
    from errors import utf8_stdio  # errors はこのファイルを読むので、ここで読む

    utf8_stdio()
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", help="録音のファイル名（拡張子なし）")
    parser.add_argument("--all", action="store_true", help="記録のある録音すべての一覧を、タブ区切りで出す")
    args = parser.parse_args()
    if args.all:
        # 設定を読むのに openpyxl が要るので、使うときだけ読む
        from forecast import add_finish

        for row in add_finish(overview(), TRANSCRIPTS):
            print("\t".join(row[c] for c in OVERVIEW_COLUMNS))
        return
    if not args.name:
        parser.error("録音の名前か --all を指定してください")
    show(RunStatus(transcript_stem(args.name)))


if __name__ == "__main__":
    main()
