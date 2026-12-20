"""人と声の台帳を画面とコマンドから見て直し、会議ごとの声の候補を確定する（GitHub Issue #101・#36、要件 REQ-G07〜G10・REQ-U10）。

人の台帳（voice_store の private/voices/人の台帳.json）の人に、所属・役割（任意）と状態を持たせる。
状態が「使わない」の人は、声の照合で比べる相手にせず、名前の候補にも出さない（論理削除。戻せる）。
声の候補の確定は、声の確認画面（voice_review.py）と同じ関数 confirm で行い、台帳・話者対応表・話者の分け方を同じに直す。
本人の求めで声の録音を本当に消すときだけ、録音を消し、消した記録を 声を消した記録.jsonl に1件1行で残す（声と氏名は残さない）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python src/people_ledger.py list       # 人の一覧
    .venv/Scripts/python src/people_ledger.py pending    # 声の候補がある会議の一覧
    .venv/Scripts/python src/people_ledger.py history    # 人と声の台帳の変更の履歴
"""

import argparse
import json
import threading
from datetime import datetime
from pathlib import Path

from errors import ToolError
from ledger_review import (
    DEFAULT_BY,
    HISTORY_COLUMNS,
    PRIVATE,
    append_history,
    print_rows,
    read_history,
)
from paths import AUDIO_EXT, INPUT
from voice_store import IN_USE as ACTIVE
from voice_store import (
    LIVE,
    MATCH,
    MIC,
    NEW,
    UNSURE,
    UNUSED,
    VOICES,
    clean_name,
    features_path,
    in_use,
    ledger_path,
    load_ledger,
    read_json,
    review_dir,
    same_part,
    write_json,
)

LEDGER = "人と声の台帳"
PEOPLE_COLUMNS = ["ID", "氏名", "所属", "役割", "生の声", "マイク越し", "登録した会議の数", "最後に登録した会議", "状態"]
PENDING_COLUMNS = ["会議", "声の数", UNSURE, NEW, MATCH, "状態"]
WAITING, DONE = "未確認", "確定済"
ERASED = "声を消した記録.jsonl"
ASKERS = ("本人", "本人の代理")  # だれの求めで消したか。氏名は残さない
_lock = threading.Lock()


def state_of(person: dict) -> str:
    return ACTIVE if in_use(person) else UNUSED


def people(voices: Path = VOICES) -> list[dict]:
    rows = []
    for p in load_ledger(voices)["people"]:
        meetings = list(dict.fromkeys(s["meeting"] for s in p["samples"]))
        rows.append({"ID": p["id"], "氏名": p["name"], "所属": p.get("org", ""), "役割": p.get("role", ""),
                     "生の声": str(sum(s["type"] == LIVE for s in p["samples"])), "マイク越し": str(sum(s["type"] == MIC for s in p["samples"])),
                     "登録した会議の数": str(len(meetings)), "最後に登録した会議": max(meetings, default=""), "状態": state_of(p)})
    return rows


def samples_of(person_id: str, voices: Path = VOICES) -> list[dict]:
    """その人の登録した声の一覧（会議・区間・音の種類）。画面で聞いて確かめるため（REQ-G12）。新しい会議から並べる。"""
    person = _person(load_ledger(voices), person_id)
    rows = [{"会議": s["meeting"], "開始": float(s.get("start", 0)), "終了": float(s.get("end", 0)), "音の種類": s["type"], "file": s["file"]}
            for s in person["samples"]]
    return sorted(rows, key=lambda r: (r["会議"], r["開始"]), reverse=True)


def sample_path(person_id: str, file: str, voices: Path = VOICES) -> Path | None:
    """画面で聞く、登録した声のファイル。その人の台帳にある声だけを返す（ほかのファイルは読ませない）。"""
    try:
        files = {r["file"] for r in samples_of(person_id, voices)}
    except ToolError:
        return None
    return voices / file if file in files else None


def _person(ledger: dict, person_id: str) -> dict:
    found = next((p for p in ledger["people"] if p["id"] == person_id), None)
    if not found:
        raise ToolError("U306", f"人が見つかりません（{person_id}）。画面を開き直してください")
    return found


def _name(ledger: dict, name: str, skip: str = "") -> str:
    name = clean_name(name)
    if not name:
        raise ToolError("U306", "氏名を入れてください")
    if same := next((p for p in ledger["people"] if p["id"] != skip and clean_name(p["name"]) == name), None):
        raise ToolError("U306", f"「{name}」は、もう {same['id']} にいます（状態：{state_of(same)}）。そちらを直してください")
    return name


def add(name: str, org: str = "", role: str = "", by: str = DEFAULT_BY, voices: Path = VOICES, private: Path = PRIVATE) -> str:
    """人を足す（声はまだない）。同じ氏名の人がいれば足さない。返すのは人の ID。"""
    with _lock:
        ledger = load_ledger(voices)
        name = _name(ledger, name)
        numbers = [int(p["id"][1:]) for p in ledger["people"] if p["id"][1:].isdigit()]
        person = {"id": f"P{max(numbers, default=0) + 1:03}", "name": name, "samples": [], "org": org.strip(), "role": role.strip()}
        ledger["people"].append(person)
        write_json(ledger_path(voices), ledger)
    append_history(private, LEDGER, "足す", person["id"], by, after=" ／ ".join([name, person["org"], person["role"]]))
    return person["id"]


def edit(person_id: str, name: str, org: str, role: str, by: str = DEFAULT_BY, voices: Path = VOICES, private: Path = PRIVATE) -> None:
    """氏名・所属・役割を直す。氏名を直すと、次の照合からその名前で候補に出る（登録した声はそのまま）。"""
    with _lock:
        ledger = load_ledger(voices)
        person = _person(ledger, person_id)
        before = " ／ ".join([person["name"], person.get("org", ""), person.get("role", "")])
        person.update(name=_name(ledger, name, skip=person_id), org=org.strip(), role=role.strip())
        after = " ／ ".join([person["name"], person["org"], person["role"]])
        if before == after:
            return
        write_json(ledger_path(voices), ledger)
    append_history(private, LEDGER, "直す", person_id, by, before=before, after=after)


def set_state(person_id: str, state: str, by: str = DEFAULT_BY, voices: Path = VOICES, private: Path = PRIVATE) -> str:
    """人を「使わない」にする（消す）か「使う」に戻す。声と履歴は消さない（REQ-U10）。返すのは氏名。"""
    if state not in (ACTIVE, UNUSED):
        raise ToolError("U306", f"状態は {ACTIVE}・{UNUSED} から選んでください")
    with _lock:
        ledger = load_ledger(voices)
        person = _person(ledger, person_id)
        before = state_of(person)
        if before == state:
            return person["name"]
        if state == ACTIVE:
            _name(ledger, person["name"], skip=person_id)
        person["state"] = state
        write_json(ledger_path(voices), ledger)
    append_history(private, LEDGER, "消す（使わない）" if state == UNUSED else "戻す", person_id, by, before=before, after=state)
    return person["name"]


def erase_voices(person_id: str, asked_by: str, sure: bool, by: str = DEFAULT_BY, voices: Path = VOICES, private: Path = PRIVATE) -> int:
    """本人の求めで、その人の声の録音を本当に消す（REQ-U10・G09）。元に戻せない。返すのは消した録音の数。

    消した記録（日時・人の ID・録音のファイル名・だれの求めで・だれが消したか）を、声を消した記録.jsonl に1件1行で書き足す。
    氏名と声は記録に残さない。人の行（ID・氏名）は残すので、氏名も要らなければ、続けて直すか使わないにする。
    """
    if not sure:
        raise ToolError("U306", "声の録音を消すときは、元に戻せないことを確かめた印を付けてください")
    if asked_by not in ASKERS:
        raise ToolError("U306", f"だれの求めかを {'・'.join(ASKERS)} から選んでください")
    with _lock:
        ledger = load_ledger(voices)
        person = _person(ledger, person_id)
        files = [s["file"] for s in person["samples"]]
        files += _drop_clips(voices, person["samples"])  # 声の候補に残る、同じ発言の音声も消す
        if not files:
            raise ToolError("U306", f"{person_id} には、消す声の録音がありません")
        cache_path = features_path(voices)
        cache = read_json(cache_path, {})
        for model in cache.values():
            for f in files:
                model.pop(f, None)
        if cache:
            write_json(cache_path, cache)
        person["samples"] = []
        write_json(ledger_path(voices), ledger)
        now = datetime.now().isoformat(timespec="seconds")
        with (voices / ERASED).open("a", encoding="utf-8") as out:
            for f in files:
                (voices / f).unlink(missing_ok=True)  # 本人の求めで消すときだけは、移さずに消す（REQ-U10）
                out.write(json.dumps({"日時": now, "人のID": person_id, "録音": Path(f).name, "求め": asked_by, "消した人": by},
                                     ensure_ascii=False) + "\n")
    append_history(private, LEDGER, "声の録音を消す", person_id, by, before=f"{len(files)} 件", after="0 件")
    return len(files)


def _drop_clips(voices: Path, samples: list[dict]) -> list[str]:
    """登録した声と同じ発言の、声の候補の音声を候補から外し、消すファイルの一覧（voices からの相対）を返す。

    候補に残ると、画面で聞けるうえ、その会議を確定し直すと同じ声がまた登録されるため（REQ-G09）。
    """
    files = []
    for meeting in dict.fromkeys(s["meeting"] for s in samples):
        found = review_dir(voices, meeting) / "候補.json"
        data = read_json(found, None) if found.is_file() else None
        if not isinstance(data, dict):
            continue
        mine, dropped = [s for s in samples if s["meeting"] == meeting], []
        for g in data.get("groups", []):
            drop = [c for c in g.get("clips", []) if any(same_part(s, c) for s in mine)]
            g["clips"] = [c for c in g["clips"] if c not in drop]
            dropped += [(found.parent / "clips" / c["file"]).relative_to(voices).as_posix() for c in drop]
        if dropped:
            write_json(found, data)
            files += dropped
    return files


def reviews(voices: Path = VOICES) -> list[dict]:
    """声の候補（照合の結果）がある会議の一覧。候補より後に確定した結果がなければ「未確認」（REQ-G08）。未確認を先に並べる。"""
    root = review_dir(voices, "")
    rows = []
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        found = folder / "候補.json"
        data = read_json(found, None) if found.is_file() else None
        if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
            continue
        made = found.stat().st_mtime
        done = any(r.stat().st_mtime >= made for r in folder.glob("結果_*.json"))
        statuses = [g.get("status") for g in data["groups"]]
        rows.append({"会議": folder.name, "声の数": str(len(statuses)), UNSURE: str(statuses.count(UNSURE)),
                     NEW: str(statuses.count(NEW)), MATCH: str(statuses.count(MATCH)), "状態": DONE if done else WAITING})
    return sorted(rows, key=lambda r: (r["状態"] != WAITING, r["会議"]))


def review_of(meeting: str, voices: Path = VOICES) -> tuple[Path, dict]:
    """会議の名前から、声の候補のフォルダと候補を返す。候補のある会議の名前でなければ U101（フォルダの外を読まない）。"""
    folder = review_dir(voices, meeting)
    data = read_json(folder / "候補.json", None) if meeting and Path(meeting).name == meeting and meeting not in (".", "..") \
        and (folder / "候補.json").is_file() else None
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        raise ToolError("U101", f"声の候補がない会議です（{meeting}）")
    return folder, data


def clip_path(meeting: str, file: str, voices: Path = VOICES) -> Path | None:
    """画面で聞く声の音声。その会議の候補にある音声だけを返す。"""
    try:
        folder, data = review_of(meeting, voices)
    except ToolError:
        return None
    files = {c["file"] for g in data["groups"] for c in g.get("clips", [])}
    return folder / "clips" / file if file in files else None


def confirm_voices(meeting: str, picked: dict[str, dict], by: str = DEFAULT_BY, voices: Path = VOICES,
                   input_dir: Path = INPUT, private: Path = PRIVATE) -> str:
    """画面で決めた声を確定する（REQ-G08）。声の確認画面と同じ voice_review.confirm を呼ぶ。返すのは結果の文。

    picked：{声の ID: {"choice": use / skip, "氏名", "音の種類"}}。use はその声の音声を全部その人の声に、skip は全部使わないにする。
    声の確認画面と同じく、1つでも決めていない声があれば確定しない（REQ-A04。U304）。迷う発言は「分からない」として扱う。
    """
    from voice_review import (
        confirm,  # 話者の書き直しなどを読み込むので、確定するときだけ読む
    )

    _, data = review_of(meeting, voices)
    left = [g["id"] for g in data["groups"] if g["id"] not in picked]
    if left:
        raise ToolError("U304", f"まだ決めていない声があります（{'・'.join(left)}）。全部の声を決めてから確定してください")
    answers = []
    for g in data["groups"]:
        d = picked[g["id"]]
        if d["choice"] not in ("use", "skip"):
            raise ToolError("U304", f"{g['id']}：この人の声か、使わないかを選んでください")
        # 別の人の声に近い区間は、この人の声にしない（1つずつ選ぶときは声の確認画面で）
        answers.append({"id": g["id"], "name": d.get("氏名", ""), "type": d.get("音の種類") or g.get("type", LIVE),
                        "clips": {c["file"]: "skip" if c.get("suspect") else d["choice"] for c in g["clips"]}})
    audio = next((p for p in sorted(input_dir.glob(f"{meeting}.*")) if p.suffix.lower() in AUDIO_EXT), input_dir / f"{meeting}.m4a")
    try:
        message = confirm(voices, audio, data, answers)
    except ValueError as e:
        raise ToolError("U304", str(e)) from e
    for a in answers:
        use = "use" in a["clips"].values()
        append_history(private, LEDGER, "声を確定" if use else "声を使わない", a["id"], by, meeting, after=clean_name(a["name"]) if use else "")
    return message


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["list", "pending", "history"])
    args = parser.parse_args()
    if args.command == "list":
        print_rows(people(VOICES), PEOPLE_COLUMNS)
    elif args.command == "pending":
        print_rows(reviews(VOICES), PENDING_COLUMNS)
    else:
        print_rows(read_history(PRIVATE, LEDGER, None), HISTORY_COLUMNS)


if __name__ == "__main__":
    main()
