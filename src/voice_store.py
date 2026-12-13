"""声の台帳（人ごとの声のサンプル）と、声の照合の計算。torch を使わない部分（GitHub Issue #33、要件 REQ-A）。

private/voices/ に置く（声と氏名は個人の情報なので GitHub に上げない）：
    人の台帳.json                 人の ID・氏名・声のサンプル・登録の履歴
    samples/<人のID>_<会議>_<開始>.wav   登録した声
    確認/<会議>/                  会議ごとの候補（候補.json・clips/）、下書き、確定した結果
"""

import hashlib
import json
import re
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np

from paths import ROOT

VOICES = ROOT / "private" / "voices"
LIVE, MIC = "生の声", "マイク越し"
MATCH, UNSURE, NEW = "一致", "迷う", "新しい"
ORDER = (UNSURE, NEW, MATCH)  # 確認画面に並べる順
MARGIN = 0.05  # 1位と2位の差がこれより小さければ「迷う」


def ledger_path(voices: Path) -> Path:
    return voices / "人の台帳.json"


def review_dir(voices: Path, meeting: str) -> Path:
    return voices / "確認" / meeting


def read_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, data) -> None:
    """書いている途中で止まっても元のファイルが壊れないよう、別名で書いてから入れ替える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def fingerprint(path: Path) -> str:
    """候補が今の話者分離の結果から作られたものかを確かめるための値。"""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def load_ledger(voices: Path) -> dict:
    return read_json(ledger_path(voices), {"people": [], "history": []})


def clean_name(name: str) -> str:
    """「Aさん」と「A」を同じ人にする。"""
    return re.sub(r"(さん|様)$", "", (name or "").strip()).strip()


def same_person(a: str, b: str) -> bool:
    """氏名が同じ人を指すか。片方が姓だけのとき（「山田」と「山田 太郎」）も同じとみなす。"""
    a, b = clean_name(a).split(), clean_name(b).split()
    return a == b or (1 in (len(a), len(b)) and a[:1] == b[:1])


def same_part(a: dict, b: dict) -> bool:
    """2つの区間が同じ発言か（短い方の半分以上が重なる）。話者分離をやり直すと、区間の境目が少し動くため。"""
    shorter = min(a["end"] - a["start"], b["end"] - b["start"])
    return min(a["end"], b["end"]) - max(a["start"], b["start"]) >= shorter / 2


def sound_type(x: np.ndarray) -> str:
    """音の質から、生の声かマイク越し（スピーカーやオンライン経由）の声かを推定する。

    マイク越しの声は、300Hz 以下が減り、4kHz 以上の割合が増える。音は 16kHz。境目は手元の録音で決めた目安なので、確認画面で直せる。
    """
    if len(x) < 512:
        return LIVE
    frames = np.lib.stride_tricks.sliding_window_view(x, 512)[::256] * np.hanning(512)
    power = np.abs(np.fft.rfft(frames)) ** 2
    energy = power.sum(1)
    spectrum = power[energy >= np.percentile(energy, 60)].mean(0) + 1e-12  # 声の出ているところだけ
    freq = np.fft.rfftfreq(512, 1 / 16000)

    def db(lo: float, hi: float) -> float:
        return 10 * np.log10(spectrum[(freq >= lo) & (freq < hi)].sum())

    voice = db(300, 4000)
    return MIC if db(80, 300) - voice < -8 and db(4000, 7500) - voice > -20 else LIVE


def unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def similarities(vector: np.ndarray, references: dict[tuple[str, str], np.ndarray]) -> list[tuple[str, float]]:
    """登録済みの人ごとの似ている度合いを、高い順に返す。生の声とマイク越しの声は平均せず、近いほうを使う（REQ-A05）。"""
    best: dict[str, float] = {}
    for (name, _), reference in references.items():
        best[name] = max(best.get(name, -1.0), float(unit(vector) @ reference))
    return sorted(best.items(), key=lambda x: -x[1])


def judge(vectors: np.ndarray, kind: str, table_name: str, references: dict, threshold: float,
          mixed: list[str]) -> dict:
    """1つの声のまとまりを登録済みの声と比べ、候補の氏名・状態・注意を返す（REQ-A02・A06）。

    vectors：区間ごとの声の特徴。table_name：会議情報の話者対応表にある名前（なければ空）。
    mixed：ほかの声も混ざっている話者記号。
    suspects：このまとまりの中で、候補とは別の人に近い区間の番号。
    """
    ranked = similarities(vectors.mean(0), references)
    result = {"status": NEW, "candidate": "", "nearest": ranked[:2], "suspects": [],
              "warnings": [f"話者分離の {s} には、ほかの声も混ざっています。" for s in mixed]}
    if not ranked or ranked[0][1] < threshold:
        return result
    name, score = ranked[0]
    result["candidate"] = name
    warnings = result["warnings"]
    if len(ranked) > 1 and score - ranked[1][1] < MARGIN:
        warnings.append(f"「{ranked[1][0]}」さんの声ともよく似ています。")
    if (name, kind) not in references:
        warnings.append(f"この人の「{kind}」は、まだ登録されていません。")
    if table_name and not any(same_person(name, n) for n in re.split("[・、,]", table_name)):
        warnings.append(f"会議情報の話者対応表では「{table_name}」になっています。")
    result["suspects"] = [i for i, v in enumerate(vectors) if similarities(v, references)[0][0] != name]
    if result["suspects"]:
        warnings.append(f"別の人の声に近い区間が {len(result['suspects'])} か所あります。")
    result["status"] = UNSURE if warnings else MATCH
    return result


def register(voices: Path, meeting: str, by: str, answers: list[dict], clips: Path) -> dict:
    """確認画面で確定した声を台帳に登録し、件数を返す（REQ-A04・A07・A08）。

    answers：[{"name", "type", "clips": [{"file", "start", "end", "use"}]}]
    同じ会議の同じ区間は1人にしか登録しない。確定し直したときは、付け替え・取り消しとして履歴に残す（声のファイルは消さない）。
    """
    ledger = load_ledger(voices)
    people = {p["name"]: p for p in ledger["people"]}
    now = datetime.now().isoformat(timespec="seconds")
    count = {"登録": 0, "付け替え": 0, "取り消し": 0, "新しい人": 0}

    def log(action: str, person: dict, file: str) -> None:
        count[action] += 1
        ledger["history"].append({"at": now, "by": by, "meeting": meeting, "action": action,
                                  "person": person["id"], "file": file})

    for answer in answers:
        name = clean_name(answer["name"])
        for clip in answer["clips"]:
            found = next(((p, s) for p in ledger["people"] for s in p["samples"]
                          if s["meeting"] == meeting and same_part(s, clip)), None)
            use = bool(name and clip["use"])
            if found:
                person, sample = found
                if use and person["name"] == name:
                    sample["type"] = answer["type"]
                    continue
                person["samples"].remove(sample)
                if not use:
                    log("取り消し", person, sample["file"])
            if not use:
                continue
            if name not in people:
                people[name] = {"id": f"P{len(ledger['people']) + 1:03}", "name": name, "samples": []}
                ledger["people"].append(people[name])
                count["新しい人"] += 1
            person = people[name]
            file = f"samples/{person['id']}_{meeting}_{clip['start']:.2f}.wav"
            (voices / "samples").mkdir(parents=True, exist_ok=True)
            shutil.copy2(clips / clip["file"], voices / file)
            person["samples"].append({"file": file, "type": answer["type"], "meeting": meeting,
                                      "start": clip["start"], "end": clip["end"]})
            log("付け替え" if found else "登録", person, file)
    write_json(ledger_path(voices), ledger)
    return count


def speaker_table(speakers: dict[str, dict[str, int]], names: dict[str, str]) -> dict[str, str]:
    """話者記号ごとの氏名。speakers：{記号: {声の番号: 区間の数}}、names：{声の番号: 確定した氏名}。

    1つの記号に2人以上の声が入っていれば（区間の2割以上）、混在と書く。確定した声がない記号は空にする。
    """
    table = {}
    for speaker, groups in speakers.items():
        share = Counter()
        for group, n in groups.items():
            share[names.get(group, "")] += n
        main = [name for name, n in share.most_common() if n >= share.total() * 0.2]
        found = [name for name in main if name]
        table[speaker] = f"{'・'.join(found)}（声で確認{'。混在' if len(main) > 1 else ''}）" if found else ""
    return table
