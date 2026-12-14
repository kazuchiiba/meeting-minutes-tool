"""決定台帳の中心の処理（行の追加・置き換え・状態の変更）（GitHub Issue #30。仕様書「決定台帳」）。

台帳は行（Row）のリスト。どの処理も元の台帳を変えず、新しい台帳を返す。
受け付けない操作では、元の台帳をそのまま返す。
行を消す処理と、行の中身（種類・内容・決めた日）を変える処理は作らない。
台帳のファイルの読み書きと、議事録からの書き出しは、ここでは扱わない（GitHub Issue #5）。
"""

from dataclasses import dataclass, replace

ACTIVE, SUPERSEDED, PENDING = "有効", "置き換え済み", "保留"


@dataclass(frozen=True)
class Row:
    id: int
    kind: str  # 決定事項・TODO・残論点
    content: str
    date: str  # 決めた日
    status: str = ACTIVE
    superseded_by: int | None = None  # 置き換えた先の番号


def add(ledger: list[Row], kind: str, content: str, date: str) -> list[Row]:
    """行を最後に足す。番号は今の最大の番号の次、状態は「有効」。"""
    new_id = max((r.id for r in ledger), default=0) + 1
    return [*ledger, Row(new_id, kind, content, date)]


def supersede(ledger: list[Row], old_id: int, new_id: int, confirmed: bool) -> list[Row]:
    """古い行を「置き換え済み」にし、新しい行の番号とつなぐ。人の確定がない・番号が台帳にない・同じ番号なら受け付けない。"""
    ids = {r.id for r in ledger}
    if not confirmed or old_id == new_id or old_id not in ids or new_id not in ids:
        return ledger
    return [replace(r, status=SUPERSEDED, superseded_by=new_id) if r.id == old_id else r for r in ledger]


def set_status(ledger: list[Row], row_id: int, status: str, confirmed: bool) -> list[Row]:
    """「有効」と「保留」を切り替える。人の確定がない・ほかの状態を指定した・番号が台帳にない・「置き換え済み」の行なら受け付けない。"""
    changeable = {r.id for r in ledger if r.status != SUPERSEDED}
    if not confirmed or status not in (ACTIVE, PENDING) or row_id not in changeable:
        return ledger
    return [replace(r, status=status) if r.id == row_id else r for r in ledger]
