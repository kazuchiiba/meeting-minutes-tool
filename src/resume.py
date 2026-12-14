"""続きからの再開と、工程のやり直し（GitHub Issue #73。要件定義書 9章、仕様書「処理の再開とエラーコード」）。

run_pipeline.py が、どの工程から始めるかを決め、前の結果を片付けるために使う。
④議事録の作成だけをやり直す前の片付けにも使う（プロジェクトルートで）:
    .venv/Scripts/python src/resume.py <名前>
"""

import argparse
import json
from datetime import datetime
from itertools import count
from pathlib import Path

from errors import ToolError, step_main
from meeting_info import info_path, meeting_range
from merge_speakers import CONFIDENCE_KEYS, first_path, first_result, write_first
from paths import MINUTES, OLD, archive_old_docx, evidence_dir, move_into
from run_status import DONE, read_or_empty
from setting import WINDOW_SEC, load, whisper_options

TRANSCRIBE, DIARIZE, DETECT = "① 文字起こし", "② 話者分離", "区間検出（pyannote）"
FILL, VOICE, IMPORT, ALIGN = "③ 抜けの補完", "声の照合", "テキストの取り込み", "話者の対応付け"
STAGE = {TRANSCRIBE: 1, DIARIZE: 2, DETECT: 2}  # 「②から」は話者分離か区間検出から。ほかの工程は③とその後

WHISPER_LABELS = {"model": "Whisper のモデル", "device": "動かす装置", "compute_type": "計算の精度", "beam_size": "探索の幅",
                  "language": "言語", "vad_filter": "無音を飛ばすか", "condition_on_previous_text": "前の文脈を引き継ぐか"}
OPTION_LABELS = {
    DIARIZE: {"--speakers": "参加人数", "--pipeline": "モデル", "--step": "ずらし幅（窓に対する割合）", "--min-cluster-size": "最低特徴量数"},
    DETECT: {"--model": "モデル", "--min-on": "最短の発話", "--min-off": "最短の無音"},
    VOICE: {"--threshold": "一致の基準"},
}
OUTPUTS = {  # その工程だけが書くファイル（<名前> の後ろ）
    TRANSCRIBE: (".whisper.json", ".srt"), DIARIZE: (".diarization.json",), DETECT: (".speech.json",),
    FILL: (), IMPORT: (".text.json", ".text.txt"), ALIGN: (), VOICE: (),
}
WORK = (".json", ".txt", ".speakers.txt", ".meta.json")  # 複数の工程が書き足すファイル
META_KEYS = {DIARIZE: ("diarization",), DETECT: ("speech_detection",), FILL: ("gap_fill", "suspect"), ALIGN: ("text_alignment",)}


def file_id(path: Path) -> list:
    """ファイルが替わったかを見分けるための、名前と大きさ。"""
    return [path.name, path.stat().st_size]


def whisper_settings(audio: Path, options: dict, hotwords: str | None) -> dict:
    return {"録音": file_id(audio), **{WHISPER_LABELS[k]: v for k, v in options.items() if k in WHISPER_LABELS}, "渡した語": hotwords}


def settings_of(step: str, cmd: list[str], source: Path, hotwords: str | None) -> dict:
    """工程の結果を左右する設定。source：録音（テキストの取り込みではテキスト）。前の実行と比べるために記録する。"""
    values = load()
    if step == TRANSCRIBE:
        found = whisper_settings(source, whisper_options(values), hotwords)
    elif step == FILL:
        found = {k: v for k, v in values.items() if k.startswith(("gap_", "suspect_")) and k != "gap_fill_vad"}
        found |= {"発話区間": "Silero" if "silero" in cmd else "pyannote", "会議の開始・終了": meeting_range(info_path(source))}
    elif step == IMPORT:
        found = {"テキスト": file_id(source)}
    else:
        found = {label: cmd[cmd.index(key) + 1] if key in cmd else None for key, label in OPTION_LABELS.get(step, {}).items()}
        if step == VOICE:
            found["混ざった話者を分けるか"] = "--split" in cmd
    return json.loads(json.dumps(found))  # 記録から読み戻した値と同じ形にする


def changes(old: dict, new: dict) -> list[str]:
    """変わった設定。前の記録にない項目は比べない。"""
    return [f"{k}（{old[k]} → {new[k]}）" for k in old if k in new and old[k] != new[k]]


def output(stem: Path, suffix: str) -> Path:
    """結果のファイル。.json・.txt・.srt は、書く側と同じ with_suffix で作る（名前に「.」があるときの形をそろえる）。"""
    return stem.with_suffix(suffix) if suffix in (".json", ".txt", ".srt") else Path(f"{stem}{suffix}")


def broken(step: str, stem: Path, seconds: float | None) -> str | None:
    """工程の結果が、次の工程で使えないときの理由のコード。使えれば None。"""
    if step == TRANSCRIBE and not first_path(stem).exists():  # ①の元の結果を残す前の文字起こし
        return None if stem.with_suffix(".srt").exists() else "A102"
    if step == FILL and not Path(f"{stem}.speakers.txt").exists():
        return "A102"
    needed = [".json"] if step == FILL else [f for f in OUTPUTS[step] if f.endswith(".json")]
    try:
        for name in needed:
            rows = json.loads(output(stem, name).read_text(encoding="utf-8"))
            last = max((r["start"] for r in rows if r["start"] is not None), default=0)
            if seconds and step != IMPORT and last > seconds + WINDOW_SEC:  # 別の録音の結果（テキストの時刻は、時計の時刻のこともある）
                return "A202"
    except (OSError, ValueError, KeyError, TypeError):
        return "A102"
    return None


def first_step(steps: list[tuple], before: dict, stem: Path, seconds: float | None, start: int | None) -> tuple[int, str]:
    """何番目の工程から始めるかと、その理由。

    steps：[(工程, 今の設定)]、before：工程 → 前の記録、start：「②から」なら 2（続きからの再開なら None）。
    """
    names = [name for name, _ in steps]
    wanted = next((i for i, n in enumerate(names) if STAGE.get(n, 3) >= start), 0) if start else len(names)
    for i, (name, now) in enumerate(steps[:wanted]):
        record = before.get(name, {})
        if record.get("state") != DONE and (record or not start):  # 前回うまく終わっていなければ、残っている結果は使わない
            return i, record.get("message") or "前回はここまで進んでいません"
        if not start:
            if found := changes(record.get("settings", {}), now):
                return i, f"設定が変わったため：{'、'.join(found)}"
        if code := broken(name, stem, seconds):
            return i, str(ToolError(code, f"{name} の結果が{'読めません' if code == 'A102' else '録音と合いません'}。{name} からやり直します"))
    return wanted, "指定された工程" if start else ""


def srt_rows(src: Path) -> list[dict]:
    """①の元の結果（.whisper.json）を残す前の文字起こしで、.srt（②・③で書き換えられない）から①の結果を作る。"""
    known = {}  # 元の .json にある Whisper の信頼度を引き継ぐ（③で置き換えられた文と、保存前の過去の文字起こしにはない）
    if src.with_suffix(".json").exists():
        for s in json.loads(src.with_suffix(".json").read_text(encoding="utf-8")):
            if not s.get("filled"):
                known.setdefault(s["text"], []).append((s["start"], {k: s[k] for k in CONFIDENCE_KEYS if k in s}))
    rows = []
    for block in src.with_suffix(".srt").read_text(encoding="utf-8").strip().split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) < 2 or "-->" not in lines[1]:
            continue
        to_sec = lambda t: sum(float(x) * m for x, m in zip(t.replace(",", ".").split(":"), (3600, 60, 1)))
        start, end = (to_sec(t.strip()) for t in lines[1].split("-->"))
        text = " ".join(lines[2:]).strip()
        rows.append({"id": len(rows) + 1, "start": start, "end": end, "text": text,
                     **next((c for t, c in known.get(text, []) if abs(t - start) < 0.01), {})})
    return rows


def original_rows(stem: Path) -> list[dict]:
    """①の元の結果。.whisper.json を残す前の文字起こしでは .srt から作る（③が置き換えた文も戻る）。"""
    return first_result(stem) if first_path(stem).exists() else srt_rows(stem)


def clear(stem: Path, steps: list[str], keep_partial: bool) -> Path | None:
    """やり直す工程（steps）の前の結果を old/<日時>/ へ移し、①の元の結果から作り直せる状態にする。移した先を返す。"""
    base = stem.parent / OLD / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = next(f for n in count() if not (f := base.with_name(base.name + (f"-{n}" if n else ""))).exists())  # 実行ごとに分ける
    redo_text = FILL in steps or steps == [IMPORT]  # 文と話者を書き直す（③の後の工程だけなら、そのまま使う）
    kept, meta = None, read_or_empty(Path(f"{stem}.meta.json"))
    if FILL in steps and TRANSCRIBE not in steps:
        kept = original_rows(stem)
    names = [f for step in steps for f in OUTPUTS[step]] + (list(WORK) if redo_text else []) + [".timing.json"]
    if TRANSCRIBE in steps and not keep_partial:
        names.append(".partial.jsonl")
    moved = [move_into(path, folder) for name in names if (path := output(stem, name)).exists()]
    if kept is not None:
        write_first(stem, kept)
        meta = {k: v for k, v in meta.items() if not any(k in META_KEYS.get(step, ()) for step in steps)}
        Path(f"{stem}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder if moved else None


def clear_minutes(name: str) -> list[Path]:
    """④だけをやり直す前に、前の版の Word を old/ へ、議事録の md を evidence_log/old/ へ移す（REQ-R09）。"""
    if not (MINUTES / name).exists():
        raise ToolError("A102", f"{name} の議事録がありません。名前を確かめるか、④を新しく始めてください")
    evidence = evidence_dir(name)
    md = evidence / f"{name}_議事録.md"
    moved = archive_old_docx(MINUTES / name, MINUTES / name / f"{name}_議事録.*")
    return moved + ([move_into(md, evidence / OLD)] if md.exists() else [])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="録音のファイル名（拡張子なし）")
    for path in clear_minutes(parser.parse_args().name):
        print(f"移しました：{path.relative_to(MINUTES)}")


if __name__ == "__main__":
    step_main(main)
