"""音声ファイルを faster-whisper で文字起こしする。

使い方:
    .venv/Scripts/python src/transcribe.py INPUT/xxx.m4a [INPUT/yyy.m4a ...]
    .venv/Scripts/python src/transcribe.py INPUT/xxx.m4a --resume   # 前回の途中から続ける（REQ-R10・R11）

1文できるたびに <name>.partial.jsonl に保存する。止まっても、そこまでの結果が残る。

出力 (transcripts/<名前>/ 配下。<名前> は音声ファイル名):
    <name>.txt       タイムスタンプ付きテキスト (議事録作成の入力に使う)
    <name>.srt       字幕形式 (音声と突き合わせる用)
    <name>.json      セグメント単位の生データ（時刻・文・Whisper の信頼度）
    <name>.whisper.json  <name>.json と同じもの。②・③で書き換えられない、①の元の結果
    <name>.meta.json 文字起こし手段・設定の記録 (検証計画 3.1)
"""

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel
from faster_whisper import __version__ as FW_VERSION

from audio_io import SAMPLE_RATE, load_audio
from errors import step_main
from merge_speakers import CONFIDENCE_KEYS, write_first
from paths import OLD, move_into, replace_text, transcript_stem
from setting import whisper_options

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "transcripts"

# Whisper の設定は setting.xlsx の「文字起こし」シート（GitHub Issue #37・#48）。③抜けの補完も同じ値を使う
SETTINGS = whisper_options()


def fmt_ts(sec: float, srt: bool = False) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    if srt:
        ms = int((sec - int(sec)) * 1000)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"
    return f"{h:02}:{m:02}:{s:02}"


def confidence(seg) -> dict:
    """Whisper が文ごとに出す信頼度（REQ-N01）。無音や雑音から作られた文を見分けるために保存する。"""
    return {k: round(getattr(seg, k), 4) for k in CONFIDENCE_KEYS}


class Partial:
    """①の途中の結果。1行目に音声と設定、2行目からは1行に1文と、その文の窓の始まり（<name>.partial.jsonl）。"""

    def __init__(self, path: Path, source: dict):
        self.path, self.source = path, source

    def load(self) -> list[dict]:
        """前回の途中の結果。音声か設定が前回と違えば使わない。書きかけで切れた最後の行は捨てる。"""
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                break
        if not rows or rows[0] != self.source:
            print("途中までの結果は、音声か設定が前回と違うので使いません。最初から文字起こしします", flush=True)
            return []
        return rows[1:]

    def open(self, rows: list[dict]):
        """続きを書き足せるようにして開く。使わない前回の途中の結果は、消さずに old/ へ移す。"""
        if self.path.exists() and not rows:
            self.close()
        replace_text(self.path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in [self.source, *rows]))
        return self.path.open("a", encoding="utf-8")

    def close(self) -> None:
        try:
            move_into(self.path, self.path.parent / OLD)
        except OSError as e:  # 次に①を始めるときに移すので、ここで止めなくてよい
            print(f"途中の結果を old/ に移せませんでした（処理は続けます）：{e}", flush=True)


def speech_chunks(sound: np.ndarray) -> list[dict]:
    from faster_whisper.vad import VadOptions, get_speech_timestamps  # 続きから行うときだけ使う

    return get_speech_timestamps(sound, VadOptions())


def original_times(segments, chunks: list[dict]):
    """無音を飛ばした音声での時刻を、元の録音の時刻に戻す。"""
    from faster_whisper.transcribe import restore_speech_timestamps

    return restore_speech_timestamps(segments, chunks, SAMPLE_RATE)


def spoken(sound: np.ndarray) -> tuple[np.ndarray, list[dict] | None]:
    """無音を飛ばした音声と、その元の位置（飛ばさない設定なら None）。Whisper の vad_filter と同じことをする。"""
    if not SETTINGS["vad_filter"]:
        return sound, None
    chunks = speech_chunks(sound)
    return np.concatenate([sound[c["start"]:c["end"]] for c in chunks] or [sound[:0]]), chunks


def transcribe(model: WhisperModel, audio: Path, name: str | None = None, hotwords: str | None = None, resume: bool = False) -> None:
    """name：出力先の名前（既定は音声ファイル名。話者分離なしの比較用などで変える）
    hotwords：Whisper に渡す語（参加者名・用語集。docs/issue/issue_md/ISSUE-025）。None なら渡さない
    resume：前回の途中の結果があれば、最後に保存した文のあたり（30秒以内の手前）から続ける
    """
    started = time.time()
    stem = transcript_stem(name or audio.stem)
    sound = load_audio(audio)
    duration = len(sound) / SAMPLE_RATE
    partial = Partial(Path(f"{stem}.partial.jsonl"), {
        "audio": audio.name, "samples": len(sound), "tool": f"faster-whisper {FW_VERSION}", "settings": SETTINGS, "hotwords": hotwords})
    rows = partial.load() if resume else []
    # Whisper は約30秒の窓ごとに聞く。窓の始まりがずれると、文がごっそり抜けることがあるので、
    # 最後に保存した文の窓の始まりに戻り、止めずに通したときと同じ窓で続ける（GitHub Issue #73 の比較で確認）
    window = rows[-1]["seek"] if rows else 0
    rows = [r for r in rows if r["seek"] < window]
    offset = rows[-1]["end"] if rows else 0.0
    options = {"vad_filter": SETTINGS["vad_filter"]}
    source, chunks = sound, None
    if rows:
        print(f"[{audio.stem}] 前回の続きから：{fmt_ts(offset)} / {fmt_ts(duration)}（保存済み {len(rows)} 文）", flush=True)
        source, chunks = spoken(sound)
        options = {"vad_filter": False, "clip_timestamps": [window / model.frames_per_second]}

    with partial.open(rows) as saved:
        segments = model.transcribe(
            source,
            language=SETTINGS["language"],
            beam_size=SETTINGS["beam_size"],
            condition_on_previous_text=SETTINGS["condition_on_previous_text"],
            hotwords=hotwords,
            **options,
        )[0]
        del sound, source  # 文字起こしには取り出した特徴量だけを使う。1時間で約230MB の音声を、終わるまで持ち続けない
        if chunks:
            segments = original_times(segments, chunks)
        for seg in segments:
            row = {"id": len(rows) + 1, "start": seg.start, "end": seg.end, "text": seg.text.strip(), **confidence(seg), "seek": seg.seek}
            rows.append(row)
            saved.write(json.dumps(row, ensure_ascii=False) + "\n")
            saved.flush()
            os.fsync(saved.fileno())  # 電源が切れても残るように、ディスクまで書く
            print(f"[{audio.stem}] {fmt_ts(row['end'])} / {fmt_ts(duration)}  {row['text']}", flush=True)
    rows = [{k: v for k, v in r.items() if k != "seek"} for r in rows]

    elapsed = time.time() - started
    stem.with_suffix(".srt").write_text(
        "\n".join(
            f"{r['id']}\n{fmt_ts(r['start'], True)} --> {fmt_ts(r['end'], True)}\n{r['text']}\n" for r in rows
        ),
        encoding="utf-8",
    )
    write_first(stem, rows)
    Path(f"{stem}.meta.json").write_text(
        json.dumps(
            {
                "audio": audio.name,
                "tool": f"faster-whisper {FW_VERSION}",
                "settings": SETTINGS,
                "hotwords": hotwords,  # Whisper に渡した語（処理時間への影響を見るために記録）
                "audio_duration_sec": round(duration, 1),
                "elapsed_sec": round(elapsed, 1),
                "resumed_from_sec": offset,  # 途中から続けたときの位置。0 でなければ、elapsed_sec は続きの分だけの時間
                "segments": len(rows),
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "note": "話者分離なし。文字起こしは無修正。",
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    partial.close()
    print(f"[{audio.stem}] done: {len(rows)} segments, {elapsed / 60:.1f} min", flush=True)


def main() -> None:
    OUT_DIR.mkdir(exist_ok=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path, nargs="+")
    parser.add_argument("--name", default=None, help="出力先の名前（音声1つのとき。既定は音声ファイル名）")
    parser.add_argument("--hotwords", default=None, help="Whisper に渡す語")
    parser.add_argument("--resume", action="store_true", help="前回の途中の結果があれば、その続きから")
    args = parser.parse_args()
    model = WhisperModel(SETTINGS["model"], device=SETTINGS["device"], compute_type=SETTINGS["compute_type"])
    for audio in args.audio:
        transcribe(model, audio, args.name, args.hotwords, args.resume)


if __name__ == "__main__":
    step_main(main)
