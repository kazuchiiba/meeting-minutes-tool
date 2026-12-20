"""決定台帳の中心の処理（行の追加・置き換え・状態の変更）（GitHub Issue #30・#76。仕様書「決定台帳」）。

台帳は行（Row）のリスト。どの処理も元の台帳を変えず、新しい台帳を返す。
受け付けない操作では、元の台帳をそのまま返す。
行を消す処理と、行の中身（種類・内容・決めた日）を変える処理は作らない。
台帳のファイルの読み書きと、議事録からの書き出しは、ここでは扱わない（GitHub Issue #5）。
"""

from dataclasses import dataclass, replace

ACTIVE, SUPERSEDED, PENDING, DONE, WITHDRAWN = "有効", "置き換え済み", "保留", "完了", "取り下げ"
DECISION = "決定事項"


@dataclass(frozen=True)
class Row:
    id: int
    kind: str  # 決定事項（DECISION）・TODO・残論点
    content: str
    date: str  # 決めた日（YYYY-MM-DD。文字の順がそのまま日付の順になる）
    status: str = ACTIVE
    superseded_by: int | None = None  # 置き換えた先の番号


def _find(ledger: list[Row], row_id: int) -> Row | None:
    return next((r for r in ledger if r.id == row_id), None)


def add(ledger: list[Row], kind: str, content: str, date: str) -> list[Row]:
    """行を最後に足す。番号は今の最大の番号の次、状態は「有効」。"""
    new_id = max((r.id for r in ledger), default=0) + 1
    return [*ledger, Row(new_id, kind, content, date)]


def supersede(ledger: list[Row], old_id: int, new_id: int, confirmed: bool) -> list[Row]:
    """古い行を「置き換え済み」にし、新しい行の番号とつなぐ。

    人の確定があり、古い行が「有効」か「保留」で、新しい行が、同じ種類で同じ日か後に決まった、
    「有効」な別の行のときだけ受け付ける。
    """
    old, new = _find(ledger, old_id), _find(ledger, new_id)
    if not confirmed or old is None or new is None or old is new:
        return ledger
    if old.status not in (ACTIVE, PENDING) or new.status != ACTIVE or new.kind != old.kind or new.date < old.date:
        return ledger
    return [replace(r, status=SUPERSEDED, superseded_by=new_id) if r is old else r for r in ledger]


def set_status(ledger: list[Row], row_id: int, status: str, confirmed: bool) -> list[Row]:
    """「有効」「保留」「完了」「取り下げ」の間で状態を変える。

    人の確定がない・台帳にない番号・「置き換え済み」の行・「置き換え済み」への変更・決定事項の「完了」は受け付けない。
    """
    row = _find(ledger, row_id)
    if not confirmed or row is None or row.status == SUPERSEDED:
        return ledger
    if status not in (ACTIVE, PENDING, DONE, WITHDRAWN) or (status == DONE and row.kind == DECISION):
        return ledger
    return [replace(r, status=status) if r is row else r for r in ledger]
