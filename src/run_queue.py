"""順番待ちの列と、PC の空き（GitHub Issue #118・#95。要件 REQ-U12・U31・U34、仕様書「統合アプリケーション」の「並行と順番待ち」）。

列は transcripts/.queue.json に置く。画面・コマンド・見張りのプログラムが同時に変えないよう、必ず locked の中で読み書きする。
列に入れる・次を始める判断は new_meeting.py にある（start・begin_next・watch_queue）。
"""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from errors import ToolError
from paths import LOGS, OLD, ROOT, move_into, patiently
from run_status import QUEUE_FILE, alive, process_id, queue_items, write_json

LOCK_FILE = ".queue.lock"
JUST_STARTED_SEC = 30  # 始めた処理が、処理の記録に「処理中」と出るまでの時間の余裕
CPU_SAMPLE_SEC = 1.0  # CPU の使用率を測る長さ


@contextmanager
def locked(transcripts: Path):
    """列を変える間の鍵。プログラムが止まれば OS が外す。取れなければ R103 で止める。"""
    transcripts.mkdir(parents=True, exist_ok=True)
    with (transcripts / LOCK_FILE).open("a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # 1秒おきに10回試す
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX)
        except OSError as e:
            raise ToolError("R103", "ほかの操作が順番待ちの列を使っています。少し待ってから、もう一度始めてください") from e
        try:
            yield
        except PermissionError as e:  # 同期やウイルス対策のアプリが、列・記録・ログを使っている
            raise ToolError("R103", f"ほかのアプリがファイルを使っています（{Path(e.filename or '').name}）。少し待ってから、もう一度始めてください") from e
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)  # flock は、ファイルを閉じると外れる


def read_queue(transcripts: Path) -> dict:
    """列の中身（locked の中で使う）。読めない形なら old/ へ移して空から始める。開けないだけなら、列を消さないよう例外のまま上げる。"""
    path = transcripts / QUEUE_FILE
    if not path.exists():
        return {"items": []}
    try:
        data = json.loads(patiently(lambda: path.read_text(encoding="utf-8")))
        queue_items(data)  # 形を確かめる
        return data
    except (ValueError, KeyError, TypeError):
        moved = move_into(path, transcripts / OLD)
        print(f"順番待ちの列を読めなかったので、{moved.parent.name}/{moved.name} に移しました", flush=True)
        return {"items": []}


def write_queue(transcripts: Path, data: dict) -> None:
    write_json(transcripts / QUEUE_FILE, data)


def launch(command: list[str], log: Path) -> subprocess.Popen:
    """終わるのを待たずに裏で動かす。出力はログに足す。画面を閉じても処理は続く。"""
    log.parent.mkdir(parents=True, exist_ok=True)
    if not log.exists() or not log.stat().st_size:  # Windows の PowerShell の Get-Content でも文字化けしないよう、先頭に BOM を付ける
        log.write_bytes(b"\xef\xbb\xbf")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log.open("a", encoding="utf-8") as out:
        return subprocess.Popen(command, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=os.environ | {"PYTHONUTF8": "1"}, creationflags=flags, start_new_session=os.name != "nt")


def ensure_waiter(data: dict, logs: Path) -> bool:
    """見張りのプログラムが動いていなければ起動し、data に書く（locked の中で使う。保存は呼ぶ側）。起動したら True。"""
    if alive(data.get("waiter")):
        return False
    waiter = launch([sys.executable, str(ROOT / "src" / "new_meeting.py"), "run-queue"], logs / "queue.log")
    data["waiter"] = process_id(waiter.pid)
    return True


def wake(transcripts: Path, logs: Path | None = None) -> None:
    """列に録音があるのに見張りが止まっていれば、動かし直す（PC の再起動のあとなど。REQ-U34）。できなくても、呼んだ処理は止めない。"""
    if not (transcripts / QUEUE_FILE).exists():
        return
    try:
        with locked(transcripts):
            data = read_queue(transcripts)
            if data["items"] and ensure_waiter(data, logs or LOGS):
                write_queue(transcripts, data)
                print(f"順番待ちの録音が {len(data['items'])} 本あるので、続きから順に始めます", flush=True)
    except (OSError, ToolError) as e:
        print(f"順番待ちの列を動かせませんでした（次に始めるときに、もう一度試します）：{e}", flush=True)


def mark_start(names: set[str], logs: Path | None = None) -> None:
    """どの録音の処理を、いつ始めたかを残す（names は、その録音を見分ける名前。1行に1つ）。"""
    logs = logs or LOGS
    logs.mkdir(parents=True, exist_ok=True)
    (logs / ".last_start").write_text("\n".join(sorted(names)), encoding="utf-8")


def last_start(logs: Path) -> tuple[set[str], float]:
    """最後に処理を始めた録音の名前と、それから何秒たったか。"""
    stamp = logs / ".last_start"
    try:
        return set(stamp.read_text(encoding="utf-8").splitlines()), time.time() - stamp.stat().st_mtime
    except OSError:
        return set(), float("inf")


def just_started(logs: Path | None = None, other_than: str | None = None) -> bool:
    """始めたばかりで、まだ処理の記録に出ていないかもしれない録音があるか（other_than の録音は除く）。"""
    names, ago = last_start(logs or LOGS)
    return ago < JUST_STARTED_SEC and other_than not in names


def pc_load() -> tuple[float, float] | None:
    """今の空きメモリ（GB）と CPU の使用率（%）。調べられなければ None（Windows 以外を含む）。"""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class Memory(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD),
                    *((name, ctypes.c_ulonglong) for name in ("total", "free", "total_page", "free_page", "total_virtual", "free_virtual", "extended"))]

    def cpu_times() -> list[int] | None:
        times = [wintypes.FILETIME() for _ in range(3)]  # 休み・カーネル（休みを含む）・ユーザー
        ok = ctypes.windll.kernel32.GetSystemTimes(*map(ctypes.byref, times))
        return [t.dwHighDateTime << 32 | t.dwLowDateTime for t in times] if ok else None

    memory = Memory(length=ctypes.sizeof(Memory))
    before = cpu_times()
    time.sleep(CPU_SAMPLE_SEC)
    after = cpu_times()
    if not (before and after and ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))):
        return None
    idle, kernel, user = (b - a for a, b in zip(before, after))
    return memory.free / 1024**3, 100 * (1 - idle / (kernel + user)) if kernel + user else 100.0
