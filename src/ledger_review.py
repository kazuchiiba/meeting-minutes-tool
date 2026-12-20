"""会議のたびに候補を確かめて台帳を育てる、共通の仕組み（GitHub Issue #36、要件 REQ-G01〜G03・REQ-U09）。

流れは、どの台帳（用語集・人と声の台帳）でも同じにする：
    1. 会議を処理するたびに、ツールが候補を出す（用語集の追加候補、声の照合の候補）
    2. 記録者が画面で候補ごとに決める。決めなかった候補は「未確認のまま」残る
    3. 決めたものだけを台帳に反映する
    4. 変えたことを、いつ・どの台帳の・何を・どの会議から・だれが・前と後、の1件1行で履歴に残す

履歴は private/台帳の履歴.jsonl に書き足す（GitHub に上げない）。画面の部品は app.py の review_box・history_box。
"""

import json
from datetime import datetime
from pathlib import Path

from paths import ROOT

PRIVATE = ROOT / "private"
HISTORY = "台帳の履歴.jsonl"
UNDECIDED = ""  # 「未確認のまま」の値
HISTORY_COLUMNS = ["日時", "台帳", "操作", "対象", "会議", "確定した人", "前", "後"]
DEFAULT_BY = "記録者"


def decisions(form: dict, ids: list[str], fields: tuple[str, ...] = ()) -> dict[str, dict]:
    """画面から送られた候補ごとの決め方を読む。「未確認のまま」の候補は入れない（REQ-G02）。

    フォームの名前は、決め方が c:<候補の ID>、欄が <欄>:<候補の ID>。返すのは {候補の ID: {"choice": 値, 欄: 値}}。
    """
    picked = {}
    for i in ids:
        choice = form.get(f"c:{i}", UNDECIDED).strip()
        if choice != UNDECIDED:
            picked[i] = {"choice": choice, **{f: form.get(f"{f}:{i}", "").strip() for f in fields}}
    return picked


def by_of(form: dict) -> str:
    return form.get("by", "").strip() or DEFAULT_BY


def append_history(private: Path, ledger: str, action: str, target: str, by: str, meeting: str = "",
                   before: str = "", after: str = "") -> None:
    """履歴を1件1行で書き足す（REQ-G03）。前の行は書き換えない。"""
    private.mkdir(parents=True, exist_ok=True)
    row = {"日時": datetime.now().isoformat(timespec="seconds"), "台帳": ledger, "操作": action, "対象": target,
           "会議": meeting, "確定した人": by, "前": before, "後": after}
    with (private / HISTORY).open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_history(private: Path, ledger: str = "", limit: int | None = 50) -> list[dict]:
    """履歴を新しい順に返す。読めない行は飛ばす（履歴の画面で止めない）。"""
    path = private / HISTORY
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and (not ledger or row.get("台帳") == ledger):
            rows.append({c: str(row.get(c, "")) for c in HISTORY_COLUMNS})
    rows.reverse()
    return rows[:limit] if limit else rows


def print_rows(rows: list[dict], columns: list[str]) -> None:
    """コマンドで、画面と同じ一覧をタブ区切りで出す（REQ-U02・G10）。"""
    print("\t".join(columns))
    for r in rows:
        print("\t".join(str(r[c]).replace("\n", " ") for c in columns))
