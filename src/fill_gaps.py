"""Whisper が取りこぼした発話を補う。

次の2種類の「抜け」を探し、発話を検出した部分（話者分離なしでは区間検出か Silero VAD の発話区間）だけを
VAD なしで文字起こしし直す。
  1. 疎なセグメント: 長いのに文字数が極端に少ない (デコードが崩れて最後の一言だけ残ったもの)。置き換える。
     例: 11/20 CI の 21:22–22:34 (72秒) が「承知です。」の5文字だけになっていた
  2. 空白区間: pyannote は発話を検出しているのに、Whisper のセグメントがほとんどない。追加する。
最後に、作られた文らしい文に印を付け（suspect.py）、話者を割り当て直す。

使い方 (diarize.py の後に):
    .venv/Scripts/python src/fill_gaps.py INPUT/xxx.m4a
"""

import argparse
import json
import time
from pathlib import Path

from faster_whisper import WhisperModel

from audio_io import SAMPLE_RATE, load_audio
from errors import step_main
from meeting_info import info_path, meeting_range
from merge_speakers import first_result, merge, plain_lines
from paths import transcript_stem
from setting import load, number
from suspect import mark, options
from timecode import fmt_ts
from transcribe import SETTINGS, confidence

# 基準は setting.xlsx の「抜けの補完」シート（GitHub Issue #37。意味は setting.py の DEFAULTS の説明）
_SETTING = load()
MERGE_GAP = number("gap_merge_sec", _SETTING)
MIN_SPAN = number("gap_min_span_sec", _SETTING)
MAX_COVERAGE = number("gap_max_coverage", _SETTING)
PAD = number("gap_pad_sec", _SETTING)
SPARSE_MIN_SEC = number("gap_sparse_min_sec", _SETTING)
SPARSE_MAX_CPS = number("gap_sparse_max_cps", _SETTING)
CHUNK_SEC = number("gap_chunk_sec", _SETTING)
MIN_CHUNK = number("gap_min_chunk_sec", _SETTING)
LIMIT_MIN = number("gap_limit_min", _SETTING)
SUSPECT = options(_SETTING)


def speech_spans(turns: list[dict]) -> list[tuple[float, float]]:
    spans: list[list[float]] = []
    for t in sorted(turns, key=lambda t: t["start"]):
        if spans and t["start"] - spans[-1][1] <= MERGE_GAP:
            spans[-1][1] = max(spans[-1][1], t["end"])
        else:
            spans.append([t["start"], t["end"]])
    return [(s, e) for s, e in spans if e - s >= MIN_SPAN]


def coverage(start: float, end: float, segments: list[dict]) -> float:
    if end <= start:  # 長さ0の区間は補う所がないので「覆われている」とみなす（GitHub Issue #10）
        return 1.0
    covered = sum(max(0.0, min(end, s["end"]) - max(start, s["start"])) for s in segments)
    return covered / (end - start)


def is_sparse(seg: dict) -> bool:
    dur = seg["end"] - seg["start"]
    return dur >= SPARSE_MIN_SEC and len(seg["text"]) / dur < SPARSE_MAX_CPS


def speech_within(start: float, end: float, turns: list[dict]) -> tuple[float, float] | None:
    """区間内で pyannote が発話を検出した最初から最後まで。発話がなければ None。"""
    inside = [t for t in turns if t["end"] > start and t["start"] < end]
    if not inside:
        return None
    return max(start, min(t["start"] for t in inside)), min(end, max(t["end"] for t in inside))


def chunks(start: float, end: float, turns: list[dict]) -> list[tuple[float, float]]:
    """区間内の発話区間を、CHUNK_SEC 以内の区切りにまとめる。発話区間がなければ区間を等分する。"""
    inside = sorted((max(start, t["start"]), min(end, t["end"])) for t in turns if t["end"] > start and t["start"] < end)
    pieces: list[list[float]] = []
    for s, e in inside:
        if pieces:  # 話者区間が重なっている（同時に話している）とき、前の区切りと重なる部分は除く（GitHub Issue #10）
            s = max(s, pieces[-1][1])
            if e <= s:
                continue
        while e - s > CHUNK_SEC:  # 1つの発話区間が長すぎる場合は分割する
            pieces.append([s, s + CHUNK_SEC])
            s += CHUNK_SEC
        if pieces and e - pieces[-1][0] <= CHUNK_SEC and s - pieces[-1][1] <= MERGE_GAP * 2:
            pieces[-1][1] = max(pieces[-1][1], e)
        else:
            pieces.append([s, e])
    if not pieces:
        n = max(1, int((end - start) // CHUNK_SEC) + 1)
        step = (end - start) / n
        pieces = [[start + i * step, start + (i + 1) * step] for i in range(n)]
    return [(s, e) for s, e in pieces if e - s > MIN_CHUNK]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    parser.add_argument("--name", default=None, help="出力先の名前（既定は音声ファイル名）")
    parser.add_argument("--no-diarize", action="store_true",
                        help="話者分離なし：pyannote の話者区間の代わりに、区間検出（--vad）の発話区間を使う")
    parser.add_argument("--hotwords", default=None, help="Whisper に渡す語（docs/issue/issue_md/ISSUE-025）")
    parser.add_argument("--vad", choices=["auto", "silero"], default="auto",
                        help="話者分離なしの発話区間：auto＝detect_speech.py の結果があれば使い、なければ Silero VAD")
    args = parser.parse_args()
    meeting = meeting_range(info_path(args.audio))  # 書き方の誤りを、時間のかかる処理の前に知らせる

    stem = transcript_stem(args.name or args.audio.stem)
    segments = first_result(stem)
    audio = None
    speech_file = Path(f"{stem}.speech.json")
    vad = None
    if args.no_diarize and args.vad == "auto" and speech_file.exists():
        # detect_speech.py（pyannote の区間検出だけ）の発話区間を使う。Silero VAD より抜けが少ない（ISSUE-026。
        # 子会社X定例会で 6,781字 → 8,473字。話者分離ありの 8,442字とほぼ同じ）
        turns = json.loads(speech_file.read_text(encoding="utf-8"))
        vad = "pyannote の区間検出（detect_speech.py）"
    elif args.no_diarize:
        # 話者分離なしでは pyannote の発話区間がないので、Whisper 付属の Silero VAD で発話区間を求めて代わりに使う
        # （これがないと「発話があるのに文字起こしがない区間」を検出できず、抜けが残る。子会社X定例会で2分の抜け）
        from faster_whisper.vad import get_speech_timestamps

        audio = load_audio(args.audio)
        turns = [{"start": t["start"] / SAMPLE_RATE, "end": t["end"] / SAMPLE_RATE, "speaker": "VAD"}
                 for t in get_speech_timestamps(audio)]
        vad = "Silero VAD"
    else:
        turns = json.loads(Path(f"{stem}.diarization.json").read_text(encoding="utf-8"))

    sparse = [s for s in segments if is_sparse(s)]
    segments = [s for s in segments if not is_sparse(s)]
    targets = [(span, seg) for seg in sparse if (span := speech_within(seg["start"], seg["end"], turns))]
    targets += [((s, e), None) for s, e in speech_spans(turns) if coverage(s, e, segments + sparse) < MAX_COVERAGE]
    print(f"sparse segments: {len(sparse)}, targets: {len(targets)}")

    if LIMIT_MIN:  # 途中で打ち切ることがあるので、長い区間から先に直す
        targets.sort(key=lambda t: t[0][0] - t[0][1])

    added, skipped = [], []
    if targets:
        audio = audio if audio is not None else load_audio(args.audio)
        model = WhisperModel(SETTINGS["model"], device=SETTINGS["device"], compute_type=SETTINGS["compute_type"])
        started = time.monotonic()
        for (s, e), original in targets:
            if LIMIT_MIN and time.monotonic() - started >= LIMIT_MIN * 60:
                skipped.append(((s, e), original))
                continue
            new = []
            # 長い区間を一度に渡すと Whisper がまた潰れる（子会社X定例会：125秒が22文字）。
            # 発話区間を CHUNK_SEC 以内の小さな区切りにまとめ、1つずつ文字起こしする
            for cs, ce in chunks(s, e, turns):
                offset = max(0.0, cs - PAD)
                clip = audio[int(offset * SAMPLE_RATE) : int((ce + PAD) * SAMPLE_RATE)]
                result, _ = model.transcribe(
                    clip,
                    language=SETTINGS["language"],
                    beam_size=SETTINGS["beam_size"],
                    vad_filter=False,  # 区切りは発話区間なので VAD は不要（VAD で落ちるのを防ぐ）
                    condition_on_previous_text=SETTINGS["condition_on_previous_text"],
                    hotwords=args.hotwords,
                )
                new += [
                    {"start": offset + r.start, "end": offset + r.end, "text": r.text.strip(), "filled": True,
                     **confidence(r)}
                    for r in result
                    if r.text.strip()
                ]
            print(f"[{fmt_ts(s)}-{fmt_ts(e)}] {'置換: ' + original['text'] if original else '追加'} -> {len(new)} segments")
            if original and not new:
                new = [original]  # 再文字起こしで何も出なければ元に戻す
            added += new
        # 発話のない疎なセグメント (冒頭の待ち時間など) はそのまま残す
        # 上限で直さなかった疎なセグメントも、元の文を残す
        replaced = {id(o) for t in targets if t not in skipped and (o := t[1])}
        added += [s for s in sparse if id(s) not in replaced]
    else:
        added = sparse

    segments = sorted(segments + added, key=lambda x: x["start"])
    for i, seg in enumerate(segments, 1):
        seg["id"] = i
    if SUSPECT["snr_step"] and audio is None:
        audio = load_audio(args.audio)
    mark(segments, meeting, SUSPECT, audio)
    stem.with_suffix(".json").write_text(json.dumps(segments, ensure_ascii=False, indent=1), encoding="utf-8")
    stem.with_suffix(".txt").write_text(plain_lines(segments), encoding="utf-8")
    if args.no_diarize:  # 話者記号なし。議事録作成の入力として同じ名前のファイルを作る
        Path(f"{stem}.speakers.txt").write_text(stem.with_suffix(".txt").read_text(encoding="utf-8"), encoding="utf-8")
    else:
        merge(stem)

    meta_path = Path(f"{stem}.meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["gap_fill"] = {
        "reason": "Whisper が長い区間を数文字に潰す・発話区間を出力しないことがある",
        "rule": (
            f"話者分離なし（発話区間は {vad}）：(1) {SPARSE_MIN_SEC}秒以上で {SPARSE_MAX_CPS}字/秒未満のセグメントを置換、(2) 発話区間({MIN_SPAN}秒以上)で被覆率 {MAX_COVERAGE:.0%} 未満の区間を追加。"
            "いずれも発話区間の部分だけを VAD なしで再文字起こし"
            if args.no_diarize else
            f"(1) {SPARSE_MIN_SEC}秒以上で {SPARSE_MAX_CPS}字/秒未満のセグメントを置換、"
            f"(2) pyannote の発話区間({MIN_SPAN}秒以上)で Whisper の被覆率 {MAX_COVERAGE:.0%} 未満の区間を追加。"
            "いずれも pyannote の発話部分だけを VAD なしで再文字起こし"
        ),
        "spans": [[fmt_ts(s), fmt_ts(e), "置換" if o else "追加"] for (s, e), o in targets if ((s, e), o) not in skipped],
        "skipped_by_limit": [[fmt_ts(s), fmt_ts(e)] for (s, e), _ in skipped],
        "segments_from_refill": sum(1 for s in added if s.get("filled")),
        "settings": {"gap_merge_sec": MERGE_GAP, "gap_min_span_sec": MIN_SPAN, "gap_max_coverage": MAX_COVERAGE,
                     "gap_pad_sec": PAD, "gap_sparse_min_sec": SPARSE_MIN_SEC, "gap_sparse_max_cps": SPARSE_MAX_CPS,
                     "gap_chunk_sec": CHUNK_SEC, "gap_min_chunk_sec": MIN_CHUNK, "gap_limit_min": LIMIT_MIN},  # 使った基準（setting.xlsx の「抜けの補完」シート。REQ-V10）
    }
    meta["suspect"] = {
        "settings": {k: v for k, v in _SETTING.items() if k.startswith("suspect_")},
        "meeting_range": meeting,
        "marked": sum(1 for s in segments if s.get("suspect")),
        "omitted": sum(1 for s in segments if s.get("omitted")),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"done: {sum(1 for s in added if s.get('filled'))} refilled segments")
    if skipped:
        print(f"合計時間の上限（{LIMIT_MIN:g}分）に達したので、次の {len(skipped)} 区間は文字起こしし直していません："
              + "、".join(f"{fmt_ts(s)}-{fmt_ts(e)}" for (s, e), _ in skipped))
    print(f"作られた文の可能性の印：{meta['suspect']['marked']} 文（うち会議の前後で議事録に渡さない文 {meta['suspect']['omitted']}）")


if __name__ == "__main__":
    step_main(main)
