"""録音の声を登録済みの声と照合し、確認画面に出す候補を作る（GitHub Issue #33、要件 REQ-A）。

使い方（.venv-diar で動かす。話者分離をした会議だけが対象。ふだんは run_pipeline.py か voice_review.py から呼ぶ）:
    .venv-diar/Scripts/python src/voice_match.py input/<名前>.m4a --threshold 0.55

出力：private/voices/確認/<名前>/候補.json と clips/*.wav
その後、src/voice_review.py で確認画面を開き、記録者が聞いて確定する。音声は外に送らない。
"""

import argparse
import wave
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np

from audio_io import SAMPLE_RATE, load_audio, read_windows
from errors import step_main
from meeting_info import info_path, parse, table_name
from merge_speakers import fingerprint, marked
from paths import move_into, transcript_stem
from voice_store import (
    LIVE,
    MARGIN,
    MATCH,
    MIC,
    ORDER,
    SPLIT_HINT,
    VOICES,
    features_path,
    in_use,
    judge,
    load_ledger,
    read_json,
    review_dir,
    sound_type,
    unit,
    write_json,
)

MODEL = "pyannote/wespeaker-voxceleb-resnet34-LM"
MIN_SEC, WINDOW_SEC = 3.0, 6.0  # 照合に使う区間の最短と、長い発言を分ける長さ（秒）
MAX_PER_SPEAKER = 40  # 話者記号ごとに調べる区間の上限。録音全体から等間隔に選ぶ（処理時間を抑えるため）
SAME_VOICE = 0.5  # 区間どうしの距離の平均がこれ以下なら、同じ声にまとめる
MIN_GROUP = 3  # 区間がこれより少ない声は候補にしない
MIN_GROUP_ALL = 5  # 選ばずに全部の区間を調べた話者での、同じ数。区間が増える分、たまたま似た区間がまとまりやすい
CLIPS, CLIPS_MATCH = 5, 2  # 確認画面に出す音声の数と、はっきり一致した声のときの数
PIECE_MIN_SEC = 1.0  # 発言ごとに声を確かめるときの最短（秒）。これより短い声では、だれの声かを決めない
HELD_CLIPS = 10  # だれの声か迷う発言のうち、確認画面に出す数
CLIP_GAP = 12.0  # 同じ発言ばかりにならないよう、音声どうしを離す秒数


def voice_windows(turns: list[dict], min_sec: float = MIN_SEC, limit: int | None = MAX_PER_SPEAKER) -> list[dict]:
    """発言のうちほかの人と重ならない部分（min_sec 以上）を、約6秒ずつの区間に分ける。limit は話者記号ごとの上限。"""
    by_speaker: dict[str, list[dict]] = {}

    def add(speaker: str, start: float, end: float) -> None:
        if end - start < min_sec:
            return
        n = max(1, round((end - start) / WINDOW_SEC))
        step = (end - start) / n
        by_speaker.setdefault(speaker, []).extend(
            {"speaker": speaker, "start": round(start + i * step, 2), "end": round(start + (i + 1) * step, 2)}
            for i in range(n))

    for t in turns:
        if t["end"] - t["start"] < min_sec:
            continue
        others = sorted((o["start"], o["end"]) for o in turns
                        if o["speaker"] != t["speaker"] and o["start"] < t["end"] and o["end"] > t["start"])
        start = t["start"]
        for other_start, other_end in [*others, (t["end"], t["end"])]:  # 重なりのない部分を、前から順に取り出す
            add(t["speaker"], start + 0.1, other_start - 0.1)
            start = max(start, other_end)
    picked = []
    for windows in by_speaker.values():
        if limit and len(windows) > limit:
            windows = [windows[i] for i in np.linspace(0, len(windows) - 1, limit).astype(int)]
        picked += windows
    return sorted(picked, key=lambda w: w["start"])


class Embedder:
    """音声から声の特徴（ベクトル）を出す。"""

    def __init__(self) -> None:
        import torch
        from pyannote.audio.pipelines.speaker_verification import (
            PretrainedSpeakerEmbedding,
        )

        self.torch = torch
        self.model = PretrainedSpeakerEmbedding(MODEL, device=torch.device("cpu"))

    def __call__(self, x: np.ndarray) -> np.ndarray:
        return unit(np.nan_to_num(self.model(self.torch.from_numpy(x.copy())[None, None])[0]))


def reference_vectors(voices: Path, embed, meeting: str) -> dict[tuple[str, str], np.ndarray]:
    """登録済みの声の特徴。人と音の種類（生の声・マイク越し）ごとに1つにまとめる（REQ-A05）。

    照合する会議（meeting）から登録した声は、自分どうしの比較になって誤った登録に気づけないので使わない。
    登録が増えても照合が遅くならないよう、声ごとの特徴は 特徴.json に残し、新しく登録された声の分だけ計算する。
    """
    people = [p for p in load_ledger(voices)["people"] if in_use(p)]
    path = features_path(voices)
    cache = read_json(path, {}).get(MODEL, {})
    files = [s["file"] for p in people for s in p["samples"]]
    vectors = {f: cache.get(f) or embed(load_audio(voices / f)).tolist() for f in files}
    if vectors != cache:
        write_json(path, {MODEL: vectors})
    references = {}
    for person in people:
        for kind in (LIVE, MIC):
            same = [vectors[s["file"]] for s in person["samples"]
                    if s["type"] == kind and s["meeting"] != meeting]
            if same:
                references[person["name"], kind] = unit(np.mean(same, 0))
    return references


def group_voices(vectors: np.ndarray) -> list[np.ndarray]:
    """同じ声の区間をまとめ、区間の番号の組を多い順に返す。"""
    from scipy.cluster.hierarchy import fcluster, linkage

    if len(vectors) < 2:
        return []
    labels = fcluster(linkage(vectors, "average", metric="cosine"), SAME_VOICE, "distance")
    groups = [np.where(labels == k)[0] for k in np.unique(labels)]
    return sorted((g for g in groups if len(g) >= MIN_GROUP), key=len, reverse=True)


def voices_by_speaker(groups: list[np.ndarray], windows: list[dict]) -> tuple[dict[str, dict[str, int]], dict[str, list[str]]]:
    """話者記号ごとの声の番号と区間の数と、そのうち2人以上の声が入っている話者記号の {話者記号: 声の番号} を返す。"""
    speakers: dict[str, dict[str, int]] = {}
    for number, members in enumerate(groups, 1):
        for speaker, n in Counter(windows[i]["speaker"] for i in members).items():
            speakers.setdefault(speaker, {})[f"声{number}"] = n
    return speakers, {s: found for s, n in speakers.items() if len(found := [v for v, c in n.items() if c >= MIN_GROUP]) > 1}


def split_mixed(pieces: list[dict], vectors: np.ndarray, mixed: dict[str, list[str]], models: dict[str, list[np.ndarray]],
                names: dict[str, str], threshold: float) -> list[dict]:
    """2人以上の声が入っている話者記号の発言（pieces。特徴は vectors）を1つずつ確かめ、どの声かを付けて返す（REQ-A13・A14）。

    mixed：{話者記号: その中にある声の番号}。models：{声の番号: 手本の特徴}。1つ目は同じ会議の長い発言、残りは候補の人の登録した声。
    names：{声の番号: 候補の氏名}。同じ人が2つの声に分かれていても、どちらか迷うとはみなさない。
    基準に届かないか、ほかの人の声（別の話者記号の声も含む）と差がない発言は、voice を空にする。
    """
    result = []
    for piece, vector in zip(pieces, vectors):
        near = {v: (max(float(vector @ m) for m in found), float(vector @ found[0])) for v, found in models.items()}
        voice = max(mixed[piece["speaker"]], key=near.get)  # 登録した声で並べば、同じ会議の声で決める
        score = near[voice][0]
        rivals = [s for v, (s, _) in near.items() if v != voice and not (names[v] and names[v] == names[voice])]
        result.append({**piece, "voice": voice if score >= threshold and all(score - s >= MARGIN for s in rivals) else ""})
    return result


def pick_clips(members: np.ndarray, vectors: np.ndarray, windows: list[dict], suspects: list[int], limit: int) -> list[int]:
    """確認画面に出す区間を選ぶ。別の人に近い区間を2つまで先に入れ、残りはその声らしい区間から選ぶ。"""
    center = unit(vectors[members].mean(0))
    typical = sorted(members, key=lambda i: -float(vectors[i] @ center))
    chosen: list[int] = []
    for i in suspects[:2] + [int(i) for i in typical]:
        if len(chosen) < limit and all(abs(windows[i]["start"] - windows[j]["start"]) >= CLIP_GAP for j in chosen):
            chosen.append(i)
    return chosen


def write_clip(path: Path, x: np.ndarray) -> None:
    """聞きやすい音量にそろえて保存する。"""
    x = x - x.mean()
    x = x * min(0.7 / (np.abs(x).max() + 1e-9), 30)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(SAMPLE_RATE)
        f.writeframes((x * 32767).astype("<i2").tobytes())


def match(audio: Path, threshold: float, voices: Path = VOICES, embed=None, split: bool = False) -> Path | None:
    """候補.json を作る。split なら、2人以上の声が入っている話者の発言を1つずつ確かめる（時間がかかる。REQ-A15）。"""
    name = audio.stem
    stem = transcript_stem(name)
    source = Path(f"{stem}.diarization.json")
    turns = read_json(source)
    if not turns:
        print("話者分離の結果がないので、声の照合はしません")
        return None
    embed = embed or Embedder()
    references = reference_vectors(voices, embed, name)
    heard: dict[tuple, tuple[np.ndarray, str]] = {}  # 区間ごとの声の特徴と音の種類

    def listen(windows: list[dict]) -> tuple[np.ndarray, list[str]]:
        """区間の声の特徴と音の種類。同じ区間は計算し直さない。"""
        keys = [(w["speaker"], w["start"], w["end"]) for w in windows]
        new = [(k, w) for k, w in zip(keys, windows) if k not in heard]
        for (k, _), x in zip(new, read_windows(audio, [w for _, w in new])):
            heard[k] = embed(x), sound_type(x)
        return np.array([heard[k][0] for k in keys]), [heard[k][1] for k in keys]

    windows = voice_windows(turns)
    vectors, kinds = listen(windows)
    groups = group_voices(vectors)
    speakers, mixed = voices_by_speaker(groups, windows)

    def mixed_windows(min_sec: float) -> list[dict]:
        """2人以上の声が入っている話者の、min_sec 以上の発言の全部。分けない設定なら空。"""
        return [w for w in voice_windows(turns, min_sec, None) if w["speaker"] in mixed] if split else []

    listen(mixed_windows(PIECE_MIN_SEC))  # 次の every の区間も全部含む。録音を読む回数を減らすため、先にまとめて計算する
    every = mixed_windows(MIN_SEC)
    full = {s for s, n in Counter(w["speaker"] for w in every).items() if n > MAX_PER_SPEAKER}
    if full:  # 発言の少ない人も見つかるよう、区間を選んで調べていた話者は、長い発言を全部使って声をまとめ直す（REQ-A16）
        windows = [w for w in windows if w["speaker"] not in full] + [w for w in every if w["speaker"] in full]
        vectors, kinds = listen(windows)
        groups = [g for g in group_voices(vectors)
                  if len(g) >= MIN_GROUP_ALL or not all(windows[i]["speaker"] in full for i in g)]
        speakers, mixed = voices_by_speaker(groups, windows)
    segments = read_json(Path(f"{stem}.json"), [])
    info = info_path(audio)
    table = parse(info.read_text(encoding="utf-8"))["話者対応表"] if info.exists() else {}

    folder = review_dir(voices, name)
    if folder.exists():  # 前の候補は消さずに移す
        move_into(folder, voices / "確認_old")
    (folder / "clips").mkdir(parents=True)
    voice_members = {f"声{n}": members for n, members in enumerate(groups, 1)}

    def spoken(w: dict) -> str:
        return " ".join(marked(s) for s in segments if min(w["end"], s["end"]) - max(w["start"], s["start"]) > 0.3)

    result, models = [], {}
    for voice, members in voice_members.items():
        own = Counter(windows[i]["speaker"] for i in members).most_common()
        kind = Counter(kinds[i] for i in members).most_common(1)[0][0]
        verdict = judge(vectors[members], kind, table_name(table.get(own[0][0], "")), references, threshold,
                        [s for s, _ in own if s in mixed])
        suspects = [int(members[s]) for s in verdict.pop("suspects")]
        limit = CLIPS_MATCH if verdict["status"] == MATCH else CLIPS
        clips = []
        for number, i in enumerate(pick_clips(members, vectors, windows, suspects, limit), 1):
            w = windows[i]
            file = f"{voice}_{number}.wav"
            clips.append({"file": file, "start": w["start"], "end": w["end"], "text": spoken(w), "suspect": i in suspects})
        models[voice] = [unit(vectors[members].mean(0)), *(v for (person, _), v in references.items() if person == verdict["candidate"])]
        result.append({"id": voice, **verdict, "type": kind, "clips": clips})
    pieces = mixed_windows(PIECE_MIN_SEC)
    pieces = split_mixed(pieces, listen(pieces)[0], mixed, models, {g["id"]: g["candidate"] for g in result}, threshold)
    unsure = sorted((p for p in pieces if not p["voice"]), key=lambda p: p["start"] - p["end"])[:HELD_CLIPS]
    held = [{"file": f"迷う発言_{number}.wav", "start": p["start"], "end": p["end"], "text": spoken(p), "voices": mixed[p["speaker"]]}
            for number, p in enumerate(sorted(unsure, key=lambda p: p["start"]), 1)]
    wanted = sorted([*(c for g in result for c in g["clips"]), *held], key=lambda c: c["start"])
    for clip, x in zip(wanted, read_windows(audio, wanted)):
        write_clip(folder / "clips" / clip["file"], x)
    result.sort(key=lambda g: ORDER.index(g["status"]))
    path = folder / "候補.json"
    write_json(path, {"meeting": name, "created_at": datetime.now().isoformat(timespec="seconds"), "model": MODEL,
                      "diarization": fingerprint(source),
                      "threshold": threshold, "speakers": speakers, "groups": result,
                      "mixed": bool(mixed), "split": split, "pieces": pieces, "held": held,
                      "unused_windows": len(windows) - sum(map(len, groups))})
    print(f"声の照合：{'、'.join(f'{s} {sum(g['status'] == s for g in result)}' for s in ORDER)} → {path}")
    if mixed and not split:
        print(SPLIT_HINT)
    return path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    parser.add_argument("--threshold", type=float, required=True, help="似ている度合いの基準（setting.xlsx の voice_threshold）")
    parser.add_argument("--split", action="store_true", help="2人以上の声が入っている話者の発言を、1つずつ確かめて分ける（setting.xlsx の voice_split）")
    args = parser.parse_args()
    if match(args.audio, args.threshold, split=args.split):
        print(f'確認画面を開く：.venv\\Scripts\\python src\\voice_review.py "{args.audio}"')


if __name__ == "__main__":
    step_main(main)
