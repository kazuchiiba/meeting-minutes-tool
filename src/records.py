"""処理の記録と精度の一覧（GitHub Issue #71、要件 REQ-U16。統合アプリの「処理の記録と精度」と同じ関数）。

録音ごとに、処理時間（.timing.json）、作られた文の印と補った文（.meta.json）、議事録の採点（.evidence.json）を集める。
記録は読むだけで、書き換えない。記録がない値は空欄にする。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/records.py     # 一覧をタブ区切りで出す
"""

from pathlib import Path

from paths import EVIDENCE, MINUTES, TRANSCRIPTS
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


def record(folder: Path, minutes: Path = MINUTES) -> dict:
    name = folder.name
    timing, meta = read(folder / f"{name}.timing.json"), read(folder / f"{name}.meta.json")
    score = read(minutes / name / EVIDENCE / f"{name}_議事録.evidence.json")
    times = {step: minutes_of(timing, step) for step in STEPS}
    known = [t for t in times.values() if t is not None]
    suspect, gap = (meta.get(k) if isinstance(meta.get(k), dict) else {} for k in ("suspect", "gap_fill"))
    first = next((s.get("start", "") for s in timing.get("steps", []) if isinstance(s, dict)), "")
    return {"録音": name, "日時": first, **{step: text(t) for step, t in times.items()},
            "合計（分）": text(round(sum(known), 1) if known else None),
            "作られた文の印": text(suspect.get("marked")), "議事録に渡さなかった文": text(suspect.get("omitted")),
            "補った文": text(gap.get("segments_from_refill")),
            "拾えている割合": percent(score.get("coverage")), "根拠のない行の割合": percent(score.get("ungrounded_ratio"))}


def records(transcripts: Path = TRANSCRIPTS, minutes: Path = MINUTES) -> list[dict]:
    """記録のある録音すべて（処理した日時の順）。"""
    if not transcripts.is_dir():
        return []
    folders = [f for f in transcripts.iterdir() if f.is_dir() and any(
        (f / f"{f.name}{suffix}").exists() for suffix in (".timing.json", ".meta.json"))]
    return sorted((record(f, minutes) for f in folders), key=lambda r: (r["日時"], r["録音"]))


def main() -> None:
    from errors import utf8_stdio  # 画面の一覧からも読むので、コマンドとして動くときだけ読む

    utf8_stdio()
    for row in records():
        print("\t".join(row[c] for c in COLUMNS))


if __name__ == "__main__":
    main()
