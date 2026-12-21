"""処理の記録と精度の一覧（GitHub Issue #71、要件 REQ-U16。統合アプリの「処理の記録と精度」と同じ関数）と、
1つの録音の①〜③の処理の記録（GitHub Issue #123、要件 REQ-U29。録音ステータス確認の「①〜③の記録」と同じ関数）。

録音ごとに、処理時間（.timing.json）、作られた文の印と補った文（.meta.json）、議事録の採点（.evidence.json）を集める。
記録は読むだけで、書き換えない。記録がない値は空欄にする。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/records.py            # 一覧をタブ区切りで出す
    .venv/Scripts/python src/records.py <名前>     # その録音の①〜③の処理の記録（工程・数・実行ログ・話者付き文字起こし）
"""

import argparse
from datetime import datetime
from pathlib import Path

from paths import EVIDENCE, LOGS, MINUTES, TRANSCRIPTS, pipeline_log
from run_status import MINUTES_RUN, MINUTES_STEP, RunStatus, record_files
from run_status import read_or_empty as read

STEPS = ["① 文字起こし", "② 話者分離", "③ 抜けの補完", "④ 議事録の作成"]
COLUMNS = ["録音", "日時", *STEPS, "合計（分）", "作られた文の印", "議事録に渡さなかった文", "補った文", "拾えている割合", "根拠のない行の割合"]


def percent(value) -> str:
    return f"{value:.0%}" if isinstance(value, (int, float)) else ""


def text(value) -> str:
    return "" if value is None else str(value)


def minutes_of(timing: dict, step: str) -> float | None:
    """その工程の処理時間（分）。何回か行っていれば足す。"""
    found = [s["elapsed_min"] for s in timing.get("steps", []) if isinstance(s, dict)
             and str(s.get("step", ""))[:1] == step[:1] and isinstance(s.get("elapsed_min"), (int, float))]
    return round(sum(found), 1) if found else None


def counts(meta: dict) -> dict:
    """.meta.json の、作られた文の印・議事録に渡さなかった文・補った文の数。"""
    suspect, gap = (meta.get(k) if isinstance(meta.get(k), dict) else {} for k in ("suspect", "gap_fill"))
    return {"作られた文の印": text(suspect.get("marked")), "議事録に渡さなかった文": text(suspect.get("omitted")),
            "補った文": text(gap.get("segments_from_refill"))}


def record(folder: Path, minutes: Path = MINUTES) -> dict:
    name = folder.name
    timing, meta = read(folder / f"{name}.timing.json"), read(folder / f"{name}.meta.json")
    score = read(minutes / name / EVIDENCE / f"{name}_議事録.evidence.json")
    times = {step: minutes_of(timing, step) for step in STEPS}
    known = [t for t in times.values() if t is not None]
    first = next((s.get("start", "") for s in timing.get("steps", []) if isinstance(s, dict)), "")
    return {"録音": name, "日時": first, **{step: text(t) for step, t in times.items()},
            "合計（分）": text(round(sum(known), 1) if known else None),
            **counts(meta), "拾えている割合": percent(score.get("coverage")), "根拠のない行の割合": percent(score.get("ungrounded_ratio"))}


def records(transcripts: Path = TRANSCRIPTS, minutes: Path = MINUTES) -> list[dict]:
    """記録のある録音すべて（処理した日時の順）。"""
    if not transcripts.is_dir():
        return []
    folders = [f for f in transcripts.iterdir() if f.is_dir() and any(
        (f / f"{f.name}{suffix}").exists() for suffix in (".timing.json", ".meta.json"))]
    return sorted((record(f, minutes) for f in folders), key=lambda r: (r["日時"], r["録音"]))


STEP_COLUMNS = ["工程", "状態", "始め", "終わり", "処理時間（分）", "前の結果", "止まった理由", "使った設定"]
COUNT_COLUMNS = ["補った文", "作られた文の印", "議事録に渡さなかった文"]


def elapsed(step: dict) -> str:
    """工程の始めと終わりの差（分）。どちらかがない・読めないときは空欄。"""
    try:
        seconds = (datetime.fromisoformat(step["end"]) - datetime.fromisoformat(step["start"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return ""
    return f"{seconds / 60:.1f}"


def step_row(step: dict) -> dict:
    settings = step.get("settings") if isinstance(step.get("settings"), dict) else {}
    return {"工程": text(step.get("step")), "状態": text(step.get("state")), "始め": text(step.get("start")),
            "終わり": text(step.get("end")), "処理時間（分）": elapsed(step), "前の結果": "使う" if step.get("reused") else "",
            "止まった理由": f"{step.get('message', '')}（{step['code']}）" if step.get("code") else "",
            "使った設定": "、".join(f"{k}={v}" for k, v in settings.items())}


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def run_detail(name: str, transcripts: Path = TRANSCRIPTS, logs: Path = LOGS) -> dict | None:
    """その録音の①〜③の最後の実行の記録（REQ-U29）。工程は工程を始めた最後の実行のもの、止まった理由は最後の実行のもの。処理の記録がある録音の名前でなければ None。記録は読むだけ。"""
    found = transcripts / name / f"{name}.status.json"
    if found not in record_files(transcripts):  # 記録のある録音の名前とだけ比べるので、ほかの場所のファイルは開かない
        return None
    folder = found.parent
    status = RunStatus.peek(folder / name)
    if status is None:
        return None
    status.close_stopped()  # 見るだけで、ファイルは書き換えない（録音ステータス確認と同じ判断。動いていれば何もしない）
    runs = [run for run in status.runs if run.get("how") != MINUTES_RUN]  # ④の実行は除く
    last = next((run for run in reversed(runs) if run.get("steps")), {})  # 工程を始める前に止まった実行は、工程を持たない
    error = (runs[-1].get("error") or {}) if runs else {}
    found_counts = counts(read(folder / f"{name}.meta.json"))
    return {"録音": name, "工程": [step_row(s) for s in last.get("steps", []) if s.get("step") != MINUTES_STEP],
            "止まった理由": f"{error.get('message', '')}（{error['code']}）" if error.get("code") else "",
            "知らせる相手": error.get("notify", ""), "数": {c: found_counts[c] for c in COUNT_COLUMNS},
            "実行ログ": read_text(pipeline_log(name, logs)),
            "話者付き文字起こし": read_text(folder / f"{name}.speakers.txt")}


def main() -> None:
    # 画面の一覧からも読むので、コマンドとして動くときだけ読む
    from errors import utf8_stdio

    utf8_stdio()
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", help="録音のファイル名（拡張子なし）。指定すると、その録音の①〜③の処理の記録を出す")
    args = parser.parse_args()
    if not args.name:
        for row in records():
            print("\t".join(row[c] for c in COLUMNS))
        return
    detail = run_detail(args.name)
    if detail is None:
        parser.error(f"{args.name} の処理の記録がありません（録音ステータス確認の一覧にある名前を指定してください）")
    print("\t".join(STEP_COLUMNS))
    for row in detail["工程"]:
        print("\t".join(row[c] for c in STEP_COLUMNS))
    if detail["止まった理由"]:
        print(f"止まった理由：{detail['止まった理由']}{'　知らせる相手：' + detail['知らせる相手'] if detail['知らせる相手'] else ''}")
    print("\t".join(f"{c}：{v}" for c, v in detail["数"].items()))
    for title in ("実行ログ", "話者付き文字起こし"):
        print(f"--- {title} ---")
        print(detail[title] if detail[title] is not None else "ありません")


if __name__ == "__main__":
    main()
