"""決定台帳の約束の対応表（要件定義書の表 M-7）の検査（テスト指示書 T-M89・T-M90。GitHub Issue #76）。

約束の要件（REQ-ID）ごとに、Alloy のモデルの検査と、Lean の採点役の約束がそろっているかを見る。
Alloy も Lean も動かさないので、すぐ終わる。
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "docs" / "design" / "要件定義書.md"
ALLOY = ROOT / "docs" / "verification" / "decision_ledger.als"
LEAN = ROOT / "docs" / "verification" / "LedgerJudge.lean"

# 相手がなくてよいもの（表のその欄は「なし（理由）」と書く）。増やすときは、理由を表に書いてからここに足す
NO_ALLOY = {"P11"}  # モデルでは、書き換えられない項目として書いてある
NO_LEAN = {"P8", "P10",  # 候補の処理（GitHub Issue #5）を作るときに足す
           "R1", "R2", "R3", "R4", "R5", "R6"}  # 起こせることの確かめで、守る約束ではない

Table = dict[str, tuple[set[str], str, str]]


def req_ids(text: str) -> set[str]:
    """文の中の REQ-ID。「REQ-M13〜M16・E09」のような続けた書き方も、1つずつに開く。"""
    found = set()
    for listed in re.findall(r"REQ-([A-Z]\d+(?:[・〜][A-Z]\d+)*)", text):
        for part in listed.split("・"):
            first, _, last = part.partition("〜")
            found |= {f"REQ-{first[0]}{n:02d}" for n in range(int(first[1:]), int((last or first)[1:]) + 1)}
    return found


def read_table(text: str) -> Table:
    """表 M-7 を {番号: (REQ-ID, Alloy の検査の名前, Lean の約束の名前)} にする。相手が「なし」の欄は空文字。"""
    section = text.split("**表 M-7")[1].split("\n#")[0]
    table = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if re.fullmatch(r"[PR]\d+", cells[0]):
            names = [m[1] if (m := re.fullmatch(r"`(\w+)`", c)) else "" for c in cells[3:5]]
            assert all(n or c.startswith("なし（") for n, c in zip(names, cells[3:5])), f"{cells[0]}：欄の書き方が違う"
            table[cells[0]] = (req_ids(cells[2]), *names)
    return table


def labels(comment: str) -> set[str]:
    """コメントの先頭にある番号（「P1・P3 …」の P1 と P3）。"""
    m = re.match(r"[\s\-/]*((?:[PR]\d+・?)+)\s", comment)
    return set(m[1].split("・")) if m else set()


def problems(table: Table, alloy: str, lean: str) -> list[str]:
    """対応表と、Alloy のモデル・Lean の採点役との食い違い。"""
    # 使っているもの（動かす検査、採点役の約束の全部に入っている約束）
    commands = set(re.findall(r"^[ \t]*(?:check|run)\s+(\w+)", alloy, re.MULTILINE))
    body = re.search(r"abbrev Promises.*?:=\n(.*?)\n\n", lean, re.DOTALL)[1]
    promises = set(re.findall(r"(\w+)(?: before)? after", body))
    # 番号の付いた定義の、すぐ上のコメント
    asserts = re.findall(r"((?:^--.*\n)+)(?:assert|pred) (\w+)", alloy, re.MULTILINE)
    abbrevs = re.findall(r"/--((?:(?!-/).)*)-/\nabbrev (\w+)", lean, re.DOTALL)

    found = [f"{number}：REQ-ID がない" for number, row in table.items() if not row[0]]
    for side, column, exempt, used, definitions in (("Alloy", 1, NO_ALLOY, commands, asserts),
                                                    ("Lean", 2, NO_LEAN, promises, abbrevs)):
        comments = {name: comment for comment, name in definitions if labels(comment)}
        numbers = {}  # 名前: 表でその名前を書いた行の番号
        for number, row in table.items():
            if bool(row[column]) == (number in exempt):
                found.append(f"{number}：{side} の欄の「なし」が、決めたものと違う")
            elif row[column]:
                numbers.setdefault(row[column], set()).add(number)
        for name in sorted(numbers.keys() | used | comments.keys()):
            if name not in numbers:
                found.append(f"{side} の {name} が表 M-7 にない")
            elif name not in used or name not in comments:
                found.append(f"{side} の {name} がないか、番号のコメントがないか、使われていない")
            else:
                expected = numbers[name] | set().union(*(table[n][0] for n in numbers[name]))
                differ = expected ^ (labels(comments[name]) | req_ids(comments[name]))
                found += [f"{side} の {name} のコメントと表 M-7 で、{item} が食い違う" for item in sorted(differ)]
    return found


@pytest.fixture(scope="module")
def sources() -> tuple[str, str, str]:
    return tuple(p.read_text(encoding="utf-8") for p in (REQUIREMENTS, ALLOY, LEAN))


def test_T_M89_every_promise_has_its_alloy_check_and_lean_promise(sources):
    requirements, alloy, lean = sources
    table = read_table(requirements)
    assert len(table) == 18  # P1〜P12・R1〜R6
    assert problems(table, alloy, lean) == []
    defined = set(re.findall(r"^\| (REQ-\w+) \|", requirements, re.MULTILINE))
    assert set().union(*(row[0] for row in table.values())) <= defined  # 表の REQ-ID が要件定義書にある


def test_T_M90_req_id_ranges_are_expanded():
    assert req_ids("（REQ-M13〜M16・E09、REQ-M18）") == {"REQ-M13", "REQ-M14", "REQ-M15", "REQ-M16", "REQ-E09", "REQ-M18"}


UNUSABLE = "がないか、番号のコメントがないか、使われていない"


@pytest.mark.parametrize("where, old, new, expected", [
    ("要件", "`NoCycle`", "`NoSuchCheck`", f"Alloy の NoSuchCheck {UNUSABLE}"),
    ("要件", "`ForwardSameKind`", "`NoSuchPromise`", f"Lean の NoSuchPromise {UNUSABLE}"),
    ("要件", "変わらない | REQ-M16 |", "変わらない | REQ-M16・M99 |",
     "Lean の UnconfirmedKeepsStatus のコメントと表 M-7 で、REQ-M99 が食い違う"),
    ("要件", "`RowsKept`", "なし（まだ）", "P6：Lean の欄の「なし」が、決めたものと違う"),
    ("Alloy", "完了にならない（REQ-M14・M24）", "完了にならない（REQ-M14）",
     "Alloy の DecisionNeverDone のコメントと表 M-7 で、REQ-M24 が食い違う"),
    ("Alloy", "完了にならない（REQ-M14・M24）", "完了にならない（REQ-M14・M24・M99）",
     "Alloy の DecisionNeverDone のコメントと表 M-7 で、REQ-M99 が食い違う"),
    ("Alloy", "check NoCycle for", "-- check NoCycle for", f"Alloy の NoCycle {UNUSABLE}"),
    ("Alloy", "check NoCycle for", "  check Extra for 4\ncheck NoCycle for", "Alloy の Extra が表 M-7 にない"),
    ("Alloy", "-- P12 ", "-- P13 足しただけの検査\nassert Unused { }\n\n-- P12 ", "Alloy の Unused が表 M-7 にない"),
    ("Lean", "/-- P7 決定事項", "/-- 決定事項", f"Lean の DecisionNotDone {UNUSABLE}"),
    ("Lean", "/-- P1・P3 ", "/-- P1 ", "Lean の ChainEnds のコメントと表 M-7 で、P3 が食い違う"),
    ("Lean", " ∧ DecisionNotDone after", "", f"Lean の DecisionNotDone {UNUSABLE}"),
])
def test_T_M90_missing_counterpart_is_reported(sources, where, old, new, expected):
    texts = dict(zip(("要件", "Alloy", "Lean"), sources))
    assert old in texts[where]
    texts[where] = texts[where].replace(old, new, 1)
    table = read_table(texts["要件"])
    assert expected in problems(table, texts["Alloy"], texts["Lean"])
