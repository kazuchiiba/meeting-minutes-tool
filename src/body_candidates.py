"""会議体の候補を出す（GitHub Issue #35・#36、要件 REQ-M61〜M70）。

使うのは、会議情報の参加者・会議名・日付と、会議体の定義と、保管場所にある過去の会議だけ。議事録の中身は読まない（REQ-M61）。
候補を出すだけで、会議体のフォルダ・定義・会議情報は変えない。変えるのは、記録者が確認画面（body_review.py）で確定したときだけ（REQ-M45）。

使い方（記録者が候補を出し直したいとき）:
    .venv/Scripts/python src/body_candidates.py MeetingMinutesFiles/<会議体>/<日付>_<会議名>
"""

import argparse
import re
import statistics
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path

from archive import (
    ARCHIVE,
    INFO_FILE,
    OTHER,
    REVIEW,
    ROOT,
    bodies,
    body_definition,
    meetings,
    read_json,
    write_json,
)
from errors import ToolError, step_main
from setting import load, number

# 頻度の名前と日数（表 M-3 の頻度の書き方の決まり）。「不定期」は日数を持たない
FREQUENCY_DAYS = {"週次": 7, "隔週": 14, "月次": 30}
IRREGULAR = "不定期"
NEW_BODY = "新しい会議体を作る"
REJECTED = "却下の記録.json"
CANDIDATES = "候補.json"


def overlap(a, b) -> float:
    """参加者の重なり：共通の人数 ÷ どちらかにいる人数。"""
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a | b else 0.0


def bigrams(name: str) -> set[str]:
    core = re.sub(r"[\d\s_()（）#＃・、,.\-]+", "", name)
    return {core[i:i + 2] for i in range(len(core) - 1)} or ({core} if core else set())


def name_similarity(name: str, others: list[str]) -> float:
    """会議名の似ぐあい：日付・数字・記号を除き、2文字ずつに区切った重なりの最大値。"""
    mine = bigrams(name)
    return max((overlap(mine, bigrams(o)) for o in others), default=0.0)


def to_date(day: str) -> date:
    return datetime.strptime(day[:8], "%Y%m%d").date()


def frequency_name(days: float) -> str:
    """間隔の日数に近い頻度の名前。どれとも離れていれば「不定期」。"""
    name, base = min(FREQUENCY_DAYS.items(), key=lambda kv: abs(kv[1] - days))
    return name if abs(base - days) <= base / 2 else IRREGULAR


def interval_fit(days: int | None, frequency: str) -> float:
    """前回からの日数が、定義の頻度にどれだけ合うか（0〜1）。分からなければ中ほど（0.5）。"""
    base = FREQUENCY_DAYS.get(frequency)
    if days is None or base is None:
        return 0.5
    return max(0.0, 1 - abs(days - base) / base)


def infos(root: Path) -> list[tuple[Path, dict]]:
    return [(f, read_json(f / INFO_FILE)) for f in meetings(root)]


def body_scores(root: Path, meeting: Path, info: dict, stored: list[tuple[Path, dict]], values: dict) -> list[dict]:
    """入る会議体の候補（REQ-M62）。上位を、点数と理由を付けて返す。"""
    weights = [number(k, values) for k in ("body_weight_people", "body_weight_name", "body_weight_interval")]
    past = [(f, i) for f, i in stored if f != meeting]
    scored = []
    for body in bodies(root):
        if body == OTHER:
            continue
        definition = body_definition(root, body)
        theirs = [(f, i) for f, i in past if f.parent.name == body]
        people = overlap(info["参加者"], definition.get("メンバー", []))
        names = name_similarity(info["会議名"], [i["会議名"] for _, i in theirs])
        earlier = [to_date(i["日付"]) for _, i in theirs if i["日付"] <= info["日付"]]
        days = (to_date(info["日付"]) - max(earlier)).days if earlier else None
        fit = interval_fit(days, definition.get("頻度", ""))
        score = sum(w * s for w, s in zip(weights, (people, names, fit), strict=True))
        shared = len(set(info["参加者"]) & set(definition.get("メンバー", [])))
        reason = f"メンバーと重なった人 {shared}人、会議名の似ぐあい {names:.2f}、" + (
            f"前回から {days}日（定義の頻度：{definition.get('頻度') or '未記入'}）" if days is not None else "この会議体の過去の会議なし")
        scored.append({"会議体": body, "点数": round(score, 3), "理由": reason})
    scored.sort(key=lambda s: -s["点数"])
    return scored[:number("body_top_n", values)]


def common_part(names: list[str]) -> str:
    """会議名に共通する部分（最初の名前の部分文字列のうち、すべてに含まれる最長のもの）。"""
    first = re.sub(r"^\d{8}_?", "", names[0])
    for size in range(len(first), 1, -1):
        for start in range(len(first) - size + 1):
            part = first[start:start + size]
            if all(part in n for n in names):
                return part.strip("_ ")
    return first


def new_bodies(stored: list[tuple[Path, dict]], values: dict) -> list[dict]:
    """「その他」にたまった、参加者がほぼ同じ会議の組から、新しい会議体の候補（REQ-M63）。"""
    threshold, need = number("body_new_overlap", values), number("body_new_min_meetings", values)
    others = sorted(((f, i) for f, i in stored if f.parent.name == OTHER), key=lambda x: x[1]["日付"])
    groups: list[list[tuple[Path, dict]]] = []
    for item in others:
        home = next((g for g in groups if all(overlap(item[1]["参加者"], i["参加者"]) >= threshold for _, i in g)), None)
        if home:
            home.append(item)
        else:
            groups.append([item])
    found = []
    for g in groups:
        if len(g) < need:
            continue
        people = [p for i in (x[1] for x in g) for p in i["参加者"]]
        members = sorted({p for p in people if people.count(p) * 2 >= len(g)})
        gaps = [(to_date(b[1]["日付"]) - to_date(a[1]["日付"])).days for a, b in pairwise(g)]
        found.append({"名前": common_part([i["会議名"] for _, i in g]), "メンバー": members,
                      "頻度": frequency_name(statistics.median(gaps)) if gaps else IRREGULAR,
                      "会議": [f.name for f, _ in g]})
    return found


def definition_fixes(root: Path, stored: list[tuple[Path, dict]], values: dict, today: date) -> list[dict]:
    """会議体の定義の直しの候補（REQ-M64）。"""
    recent_n, add_min, factor = (number(k, values) for k in ("body_recent_meetings", "body_add_min", "body_end_factor"))
    fixes = []
    for body in bodies(root):
        if body == OTHER:
            continue
        definition = body_definition(root, body)
        members = definition.get("メンバー", [])
        mine = sorted((i for f, i in stored if f.parent.name == body), key=lambda i: i["日付"])
        recent = mine[-recent_n:]
        seen = [p for i in recent for p in i["参加者"]]
        for person in sorted(set(seen) - set(members)):
            if seen.count(person) >= add_min:
                fixes.append({"会議体": body, "項目": "メンバーに足す", "値": person, "理由": f"直近{len(recent)}回のうち{seen.count(person)}回出た"})
        if len(recent) >= recent_n:
            for person in sorted(set(members) - set(seen)):
                fixes.append({"会議体": body, "項目": "メンバーから外す", "値": person, "理由": f"直近{len(recent)}回に一度も出ていない"})
        gaps = [(to_date(b["日付"]) - to_date(a["日付"])).days for a, b in pairwise(recent)]
        if gaps and (guess := frequency_name(statistics.median(gaps))) != definition.get("頻度"):
            fixes.append({"会議体": body, "項目": "頻度を直す", "値": guess, "理由": f"直近の間隔の中央値 {statistics.median(gaps):g}日"})
        base = FREQUENCY_DAYS.get(definition.get("頻度", ""))
        if mine and base and not definition.get("終えた日") and (today - to_date(mine[-1]["日付"])).days >= factor * base:
            fixes.append({"会議体": body, "項目": "終えた日を付ける", "値": today.isoformat(),
                          "理由": f"最後の会議（{mine[-1]['日付']}）から {(today - to_date(mine[-1]['日付'])).days}日あいている"})
    return fixes


def signature(c: dict) -> str:
    """同じ内容の候補かを見分ける印（却下した候補を二度出さないため。REQ-M68）。"""
    if c["種類"] == "入る会議体":
        return f"入る会議体|{c['会議']}|{c['会議体']}"
    if c["種類"] == "新しい会議体":
        return f"新しい会議体|{'、'.join(c['会議'])}|{'、'.join(c['メンバー'])}"
    if c["項目"] == "終えた日を付ける":  # 日付は毎日変わるので印に入れない
        return f"定義の直し|{c['会議体']}|{c['項目']}"
    return f"定義の直し|{c['会議体']}|{c['項目']}|{c['値']}"


def candidates(root: Path, meeting: Path, values: dict | None = None, today: date | None = None) -> dict:
    """1つの会議を保管したときの候補をすべて出す。却下済みのものは除く（REQ-M61〜M64・M68）。"""
    values = values or load()
    info = read_json(meeting / INFO_FILE)
    stored = infos(root)
    ranked = body_scores(root, meeting, info, stored, values)
    items = [{"種類": "入る会議体", "会議": meeting.name, "会議体": s["会議体"], "点数": s["点数"], "理由": s["理由"]} for s in ranked]
    items += [{"種類": "新しい会議体", **c} for c in new_bodies(stored, values)]
    items += [{"種類": "定義の直し", **c} for c in definition_fixes(root, stored, values, today or date.today())]
    rejected = set(read_json(root / REVIEW / REJECTED, []))
    kept = [c for c in items if signature(c) not in rejected]
    for c in kept:
        c["id"] = signature(c)
    top = ranked[0]["会議体"] if ranked else OTHER
    return {"会議": meeting.name, "場所": meeting.relative_to(root).as_posix(), "今の会議体": info["会議体"],
            "1位": top, "1位と違う": bool(ranked) and top != info["会議体"], "候補": kept}


def review_folder(root: Path, meeting_name: str) -> Path:
    return root / REVIEW / meeting_name


def save_candidates(root: Path, meeting: Path) -> bool:
    """候補を 確認/<会議>/候補.json に書く。候補があれば True。"""
    data = candidates(root, meeting)
    write_json(review_folder(root, meeting.name) / CANDIDATES, data)
    return bool(data["候補"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("meeting", type=Path)
    args = parser.parse_args()
    meeting = args.meeting.resolve()
    if not (meeting / INFO_FILE).exists():
        raise ToolError("U303", f"{meeting} は保管された会議のフォルダではありません")
    found = save_candidates(ARCHIVE, meeting)
    where = meeting.relative_to(ROOT) if meeting.is_relative_to(ROOT) else meeting
    print(f"候補を出しました：{where}" if found else "候補はありません")


if __name__ == "__main__":
    step_main(main)
