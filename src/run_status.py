"""処理の状態の記録（GitHub Issue #73。要件定義書 9章、仕様書「処理の再開とエラーコード」）。

transcripts/<名前>/<名前>.status.json に、一括実行のたびに、工程ごとの状態・時刻・使った設定・エラーを足す。
前の実行の分は消さない。最後の実行が、今の状態を表す。

今の状態を見る（プロジェクトルートで）:
    .venv/Scripts/python src/run_status.py <名前>

どの環境でも動くように、標準のライブラリだけを使う。
"""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from paths import OLD, move_into, replace_text, transcript_stem

WAITING, RUNNING, DONE, FAILED = "未着手", "処理中", "済", "失敗"
STOPPED, HALTED = "R101", "R102"  # errors.CODES の「処理が途中で止まった」「記録者が止めた」
AUTO = "自動で再開"  # 止まったままの録音を、ツールが続きから行った実行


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


def process_id() -> dict:
    """このプログラムの番号と始まった時刻。番号は使い回されるので、時刻も合わせて見分ける。"""
    return {"pid": os.getpid(), "started": started_at(os.getpid())}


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

    def __init__(self, stem: Path):
        self.path = Path(f"{stem}.status.json")
        self.step_file = Path(f"{stem}.step.json")  # 動いている工程のプログラムが書く（errors.step_main）
        self.runs = []
        self.readable = True
        if self.path.exists():
            try:
                self.runs = json.loads(self.path.read_text(encoding="utf-8"))["runs"]
            except (ValueError, KeyError, TypeError):
                moved = move_into(self.path, self.path.parent / OLD)
                print(f"処理の記録を読めなかったので、{moved.parent.name}/{moved.name} に移しました", flush=True)
            except OSError as e:
                self.readable = False  # 前の記録を消さないよう、この実行の分は書かない
                print(f"処理の記録を開けませんでした（処理は続けます）：{e}", flush=True)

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

    def mine(self) -> bool:
        """最後の実行が、このプログラムが始めた、まだ終わっていないものか。"""
        return bool(self.runs) and "end" not in self.runs[-1] and self.runs[-1]["process"] == process_id()

    def running(self) -> bool:
        """前の一括実行か、その工程のプログラムが、まだ動いているか。"""
        last = self.runs[-1] if self.runs else {}
        if not last or last.get("end"):
            return False
        return alive(last.get("process")) or alive(read_or_empty(self.step_file).get("process"))

    def close_stopped(self) -> None:
        """「処理中」のまま動いているプログラムがない工程を、止まった（R101）とする。"""
        last = self.runs[-1] if self.runs else {}
        if not last or last.get("end") or self.running():
            return
        found = next((s for s in last["steps"] if s["state"] == RUNNING), None)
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

    def interrupted(self) -> str | None:
        """再開するだけで直る止まり方（R101・R102）をしたままなら、そのコード。そのあとの、工程を始める前の失敗は数えない。"""
        last = next((run for run in reversed(self.runs) if run["steps"]), {})
        if not last or self.running():
            return None
        code = last["error"]["code"] if last.get("error") else None if last.get("end") else STOPPED
        return code if code in (STOPPED, HALTED) else None

    def auto_tries(self) -> int:
        """最後に続けて、自動で再開した回数。"""
        return next((i for i, run in enumerate(reversed(self.runs)) if run["how"] != AUTO), len(self.runs))

    def start(self, how: str, steps: list[dict], reason: str = "", command: list[str] | None = None) -> None:
        """実行を1つ足す。steps は工程ごとの記録（飛ばす工程は、前の記録に reused を付けたもの）、command は自動で再開するための引数。"""
        self.runs.append({"start": now(), "how": how, "reason": reason, "command": command or [], "process": process_id(), "steps": steps})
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


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="録音のファイル名（拡張子なし）")
    show(RunStatus(transcript_stem(parser.parse_args().name)))


if __name__ == "__main__":
    main()
