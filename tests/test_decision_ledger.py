"""決定台帳の中心の処理と、約束の確かめのテスト（テスト指示書 T-M73〜T-M79。GitHub Issue #30・#76）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python -m pip install pytest hypothesis   # 初回だけ
    .venv/Scripts/python -m pytest tests/test_decision_ledger.py
約束を守ったかは、Lean で書いた採点役（docs/verification/LedgerJudge.lean）が判定する。
Lean（elan）がなければ、採点役を使うテストだけを飛ばす（REQUIRE_LEAN=1 を付けると不合格にする。CI で使う）。Lean は重い処理（文字起こしなど）と同時に流さない。
"""

import itertools
import json
import operator
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import decision_ledger as dl
from decision_ledger import ACTIVE, DONE, PENDING, SUPERSEDED, WITHDRAWN, Row

pytest.importorskip("hypothesis")
from hypothesis import Phase, given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
JUDGE = Path(os.environ.get("LEDGER_JUDGE") or ROOT / "docs" / "verification" / "LedgerJudge.lean")
LEAN = shutil.which("lean") or shutil.which("lean", path=str(Path.home() / ".elan" / "bin"))
SKIP_REASON = "Lean がないため、決定台帳の約束の確かめを飛ばした（入れ方は仕様書「決定台帳」）"

DATE = "2026-12-14"
R1 = Row(1, "決定事項", "A案で進める", "2026-12-01")
R2 = Row(2, "決定事項", "B案で進める", "2026-12-10")
R1_OLD = replace(R1, status=SUPERSEDED, superseded_by=2)


# ---- 処理ごとの例（T-M73〜T-M75） ----

def test_T_M73_add_appends_active_row_with_next_number():
    assert dl.add([], "決定事項", "A案で進める", "2026-12-01") == [R1]
    ledger = [replace(R1, id=5), R2]  # 番号が飛んでいても、最大の番号の次になる
    before = list(ledger)
    assert dl.add(ledger, "TODO", "資料を送る", DATE) == [*before, Row(6, "TODO", "資料を送る", DATE)]
    assert ledger == before  # 元の台帳は変わらない


def test_T_M74_supersede_links_old_row_and_keeps_content():
    assert dl.supersede([R1, R2], 1, 2, confirmed=True) == [R1_OLD, R2]


def test_T_M74_supersede_accepts_pending_old_row_and_same_day():
    old, new = replace(R1, status=PENDING), replace(R2, date=R1.date)
    assert dl.supersede([old, new], 1, 2, confirmed=True) == [R1_OLD, new]


@pytest.mark.parametrize("old, new, ids, confirmed", [
    ({}, {}, (1, 2), False),  # 人の確定がない
    ({}, {}, (9, 2), True),  # 古い行が台帳にない
    ({}, {}, (1, 9), True),  # 新しい行が台帳にない
    ({}, {}, (1, 1), True),  # 同じ番号
    ({"status": SUPERSEDED, "superseded_by": 3}, {}, (1, 2), True),  # 古い行が置き換え済み
    ({"kind": "TODO", "status": DONE}, {"kind": "TODO"}, (1, 2), True),  # 古い行が完了
    ({"status": WITHDRAWN}, {}, (1, 2), True),  # 古い行が取り下げ
    ({}, {"status": SUPERSEDED, "superseded_by": 3}, (1, 2), True),  # 置き換え先が置き換え済み
    ({}, {"status": PENDING}, (1, 2), True),  # 置き換え先が保留
    ({}, {"status": WITHDRAWN}, (1, 2), True),  # 置き換え先が取り下げ
    ({"kind": "TODO"}, {"kind": "TODO", "status": DONE}, (1, 2), True),  # 置き換え先が完了
    ({}, {"kind": "TODO"}, (1, 2), True),  # 種類が違う
    ({}, {"date": "2026-11-30"}, (1, 2), True),  # 置き換え先が前に決まった行
])
def test_T_M74_supersede_is_refused(old, new, ids, confirmed):
    ledger = [replace(R1, **old), replace(R2, **new), replace(R2, id=3)]
    assert dl.supersede(ledger, *ids, confirmed) is ledger


def test_T_M74_rows_cannot_supersede_each_other():
    ledger = [R1, replace(R2, date=R1.date)]  # 同じ日なので、どちら向きの置き換えもできる
    after = dl.supersede(ledger, 1, 2, confirmed=True)
    assert after != ledger and dl.supersede(after, 2, 1, confirmed=True) is after


@pytest.mark.parametrize("kind, statuses", [
    ("決定事項", [ACTIVE, PENDING, WITHDRAWN]),
    ("TODO", [ACTIVE, PENDING, DONE, WITHDRAWN]),
    ("残論点", [ACTIVE, PENDING, DONE, WITHDRAWN]),
])
def test_T_M75_set_status_moves_freely(kind, statuses):
    for before, after in itertools.permutations(statuses, 2):
        row = replace(R1, kind=kind, status=before)
        assert dl.set_status([row, R2], 1, after, confirmed=True) == [replace(row, status=after), R2]


@pytest.mark.parametrize("row_id, status, confirmed", [
    (2, PENDING, False),  # 人の確定がない
    (2, SUPERSEDED, True),  # 「置き換え済み」は置き換えでだけ付く
    (1, ACTIVE, True),  # 置き換え済みの行は変えない
    (2, DONE, True),  # 決定事項は完了にしない
    (9, PENDING, True),  # 台帳にない番号
])
def test_T_M75_set_status_is_refused(row_id, status, confirmed):
    ledger = [R1_OLD, R2]
    assert dl.set_status(ledger, row_id, status, confirmed) is ledger


# ---- Lean がないとき（T-M79。採点役を起動する前に流し、メモリの重なりを避ける） ----

@pytest.mark.parametrize("required", ["", "1"])
def test_T_M79_without_lean(tmp_path, required):
    """採点役を使うテストは、Lean がなければ理由を表示して飛ばす。REQUIRE_LEAN を付けると不合格になる。"""
    env = {**os.environ, "PATH": "", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "PYTHONUTF8": "1",
           "REQUIRE_LEAN": required}
    done = subprocess.run([sys.executable, "-m", "pytest", "-rs", "-p", "no:cacheprovider", __file__,
                           "-k", "T_M76 or random_operations or deliberate_bug"],
                          check=False, cwd=ROOT, env=env, capture_output=True, encoding="utf-8")
    assert done.returncode == (1 if required else 0), done.stdout + done.stderr
    assert (SKIP_REASON in done.stdout) == (not required)
    assert "passed" not in done.stdout


# ---- 採点役（T-M76） ----

class Judge:
    """採点役のプロセスを1つだけ起動し、1行に1件ずつ判定させる。"""

    def __init__(self, lean):
        self.proc = subprocess.Popen([lean, "--run", str(JUDGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     encoding="utf-8")

    def __call__(self, before: list[Row], after: list[Row], confirmed: bool) -> bool:
        query = {"before": [asdict(r) for r in before], "after": [asdict(r) for r in after], "confirmed": confirmed}
        self.proc.stdin.write(json.dumps(query, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        answer = self.proc.stdout.readline().strip()
        if answer not in ("0", "1"):  # 約束の破れ（PromiseBroken）と取り違えないように、別の例外にする
            raise RuntimeError(f"採点役が判定できない：{answer!r}")
        return answer == "1"

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=60)
        self.proc.stdout.close()


@pytest.fixture(scope="module")
def lean():
    """Lean の場所。なければ、これを使うテストを飛ばす（REQUIRE_LEAN があれば不合格にする）。"""
    if LEAN is None:
        if os.environ.get("REQUIRE_LEAN"):
            pytest.fail("Lean がない（REQUIRE_LEAN が付いているので飛ばさない）")
        pytest.skip(SKIP_REASON)
    return LEAN


@pytest.fixture(scope="module")
def judge(lean):
    j = Judge(lean)
    yield j
    j.close()


def test_T_M76_judge_type_checks(lean):
    done = subprocess.run([lean, str(JUDGE)], check=False, capture_output=True, encoding="utf-8")
    assert (done.returncode, done.stdout + done.stderr) == (0, "")  # 証明の抜け（sorry）は警告に出る


R3 = Row(3, "決定事項", "C案で進める", "2026-12-12")
TODO = Row(1, "TODO", "資料を送る", "2026-12-01")


def to(row, target):
    return replace(row, status=SUPERSEDED, superseded_by=target)


@pytest.mark.parametrize("before, after, confirmed, ok", [
    ([R1, R2], [R1_OLD, R2], True, True),  # 正しい置き換え
    ([R1], [R1, R2], False, True),  # 行の追加
    ([TODO], [replace(TODO, status=DONE)], True, True),  # TODO の完了
    ([R1_OLD, R2], [R1_OLD, replace(R2, status=WITHDRAWN)], True, True),  # 置き換え先の取り下げ（つながりは残る）
    ([R1_OLD, R2, R3], [R1_OLD, to(R2, 3), R3], True, True),  # 置き換え先を、さらに置き換える
    ([R1, R2], [R2], True, False),  # P6：行が消えた
    ([R1], [replace(R1, kind="TODO")], True, False),  # P11：種類が変わった
    ([R1], [replace(R1, content="C案")], True, False),  # P11：内容が変わった
    ([R1], [replace(R1, date=DATE)], True, False),  # P11：決めた日が変わった
    ([R1, R2], [R1_OLD, R2], False, False),  # P9：確定なしの置き換え
    ([R1], [replace(R1, status=PENDING)], False, False),  # P9：確定なしの状態の変更
    ([R1_OLD, R2], [R1, R2], True, False),  # P5：置き換え済みから戻した
    ([R1_OLD, R2, R3], [to(R1, 3), R2, R3], True, False),  # P5：置き換えた先の番号を変えた
    ([replace(R1, status=WITHDRAWN), R2], [R1_OLD, R2], True, False),  # P12：取り下げの行を置き換えた
    ([R1, replace(R2, status=PENDING)], [R1_OLD, replace(R2, status=PENDING)], True, False),  # P12：置き換え先が保留
    ([], [replace(R1, status=SUPERSEDED)], True, False),  # P2：置き換え先がない
    ([], [R1_OLD], True, False),  # P2：置き換え先が台帳にない
    ([], [replace(R1, superseded_by=2), R2], True, False),  # P2：置き換え済みでないのに、置き換え先がある
    ([], [to(R1, 1)], True, False),  # P1・P3：自分とつながる
    ([], [to(R1, 2), to(replace(R2, date=R1.date), 1)], True, False),  # P1・P3：2行が互いに置き換えている
    ([], [to(R1, 2), replace(R2, kind="TODO")], True, False),  # P4：種類が違う
    ([], [to(R2, 1), R1], True, False),  # P4：置き換え先が前に決まった行
    ([], [replace(R1, status=DONE)], True, False),  # P7：決定事項の完了
])
def test_T_M76_judge_decides_each_promise(judge, before, after, confirmed, ok):
    assert judge(before, after, confirmed) is ok


# ---- ランダムな操作の並び（T-M77・T-M78） ----

# 行の指し方。"idx" は台帳にある行、"replaced" は置き換え済みの行、"same" は置き換える行と同じ種類の別の行を指す。
# 当てはまる行がないときと "raw" は、数をそのまま番号にする（台帳にない番号も指す）。
# 完全にランダムにすると、ほとんどの操作が受け付けられず、誤りを見落とす。そこで、受け付けられやすい指し方と
# 「人の確定あり」を多くする（ISSUE-052）
row_ref = st.tuples(st.sampled_from(["idx", "idx", "idx", "replaced", "raw"]), st.integers(0, 40))
new_ref = st.tuples(st.sampled_from(["same", "same", "same", "idx", "replaced", "raw"]), st.integers(0, 40))
confirmation = st.sampled_from([True, True, True, False])
# 決めた日は3日だけにして、同じ日・前の日・後の日の組がどれも出るようにする
DATES = ["2026-12-01", "2026-12-02", "2026-12-03"]
add_op = st.tuples(st.just("add"), st.sampled_from(["決定事項", "決定事項", "TODO", "残論点"]), st.text(max_size=5),
                   st.sampled_from(DATES))
supersede_op = st.tuples(st.just("supersede"), row_ref, new_ref, confirmation)
status_op = st.tuples(st.just("status"), row_ref, st.sampled_from([ACTIVE, PENDING, SUPERSEDED, DONE, WITHDRAWN]),
                      confirmation)
# 行をいくつか足してから操作を始める。操作が少ないと、行が増えてからだけ現れる誤りや、
# 決まった順に操作が続いたときだけ現れる誤りを見落とす
# （1手ごとに判定するので、短い並びも含まれる）
ops = st.builds(operator.add, st.lists(add_op, max_size=6),
                st.lists(st.one_of(add_op, supersede_op, status_op), min_size=20, max_size=50))
RUN = {"max_examples": 300, "deadline": None, "database": None}


class PromiseBroken(AssertionError):
    """採点役が、約束を破ったと判定した。"""


def resolve(ledger, ref, old_id=None):
    """行の指し方を番号にする。old_id は置き換える行の番号（"same" のときに使う）。"""
    how, i = ref
    old_kind = next((r.kind for r in ledger if r.id == old_id), None)
    rows = {"idx": ledger,
            "replaced": [r for r in ledger if r.status == SUPERSEDED],
            "same": [r for r in ledger if r.kind == old_kind and r.id != old_id],
            "raw": []}[how]
    return rows[i % len(rows)].id if rows else i


def steps(impl, sequence):
    """操作を順に行い、1手ごとに（操作の名前, 指した番号, 前の台帳, 後の台帳, 人の確定）を返す。"""
    ledger = []
    for name, *args in sequence:
        ids, confirmed = [], False
        if name == "add":
            after = impl.add(ledger, *args)
        elif name == "supersede":
            old_id, confirmed = resolve(ledger, args[0]), args[2]
            ids = [old_id, resolve(ledger, args[1], old_id)]
            after = impl.supersede(ledger, *ids, confirmed)
        else:
            ids, confirmed = [resolve(ledger, args[0])], args[2]
            after = impl.set_status(ledger, *ids, args[1], confirmed)
        yield name, ids, ledger, after, confirmed
        ledger = after


def check_promises(impl, judge, **options):
    """ランダムな操作の並びを impl に通し、1手ごとに採点役に判定させる。"""
    @settings(**RUN, **options)
    @given(ops)
    def run(sequence):
        for name, ids, before, after, confirmed in steps(impl, sequence):
            if not judge(before, after, confirmed):
                raise PromiseBroken(f"{name} {ids} 確定={confirmed}\n  前：{before}\n  後：{after}")
    run()


def test_T_M77_random_operations_keep_promises(judge):
    check_promises(dl, judge)


def test_T_M77_generator_gets_operations_accepted():
    """操作がほとんど受け付けられないと、約束を破りようがなく、確かめにならない。"""
    accepted = {"supersede": [], "status": []}

    @settings(**RUN, derandomize=True, phases=[Phase.generate])
    @given(ops)
    def run(sequence):
        for name, _, before, after, _ in steps(dl, sequence):
            if name in accepted:
                accepted[name].append(after is not before)  # 受け付けない操作は、元の台帳をそのまま返す
    run()
    rates = {name: sum(a) / len(a) for name, a in accepted.items()}
    print(rates)
    assert rates["supersede"] > 0.05 and rates["status"] > 0.2, rates


# わざと入れる誤り
def ignore_confirmation(process):
    return lambda ledger, target, value, confirmed: process(ledger, target, value, True)


def rewrite_old_content(ledger, old_id, new_id, confirmed):
    after = dl.supersede(ledger, old_id, new_id, confirmed)
    return [replace(a, content=a.content + "（旧）") if a != b else a for a, b in zip(after, ledger)]


def delete_old_row(ledger, old_id, new_id, confirmed):
    after = dl.supersede(ledger, old_id, new_id, confirmed)
    return [a for a, b in zip(after, ledger) if a == b]


def drop_first_at_seven(ledger, *row):
    after = dl.add(ledger, *row)
    return after[1:] if len(after) == 7 else after


# 置き換えの条件。1つずつ外すと、それぞれが別の誤りになる
SUPERSEDE_RULES = {
    "古い行が置き換え済みでない": lambda old, new: old.status != SUPERSEDED,
    "古い行が完了・取り下げでない": lambda old, new: old.status not in (DONE, WITHDRAWN),
    "置き換え先が置き換え済みでない": lambda old, new: new.status != SUPERSEDED,
    "置き換え先が保留・完了・取り下げでない": lambda old, new: new.status in (ACTIVE, SUPERSEDED),
    "種類が同じ": lambda old, new: new.kind == old.kind,
    "同じ日か後に決まった": lambda old, new: new.date >= old.date,
}
IN_LEDGER = "置き換え先が台帳にある"


def supersede_without(rule):
    """置き換えの条件を1つだけ見ない処理。"""
    def wrong(ledger, old_id, new_id, confirmed):
        rows = {r.id: r for r in ledger}
        old = rows.get(old_id)
        if not confirmed or old is None or old_id == new_id or (new_id not in rows and rule != IN_LEDGER):
            return ledger
        new = rows.get(new_id, replace(old, status=ACTIVE))  # 台帳にない行は、ほかの条件には合うものとする
        if not all(check(old, new) for name, check in SUPERSEDE_RULES.items() if name != rule):
            return ledger
        return [to(r, new_id) if r is old else r for r in ledger]
    return wrong


def set_status_without(refusal):
    """refusal が真になる変更（今の行, 選んだ状態）を止めない処理。"""
    def wrong(ledger, row_id, status, confirmed):
        row = next((r for r in ledger if r.id == row_id), None)
        if confirmed and row is not None and refusal(row, status):
            return [replace(r, status=status) if r is row else r for r in ledger]
        return dl.set_status(ledger, row_id, status, confirmed)
    return wrong


MUTANTS = {  # 名前: (差し替える処理, 誤った処理)
    "M1_置き換えで人の確定を見ない": ("supersede", ignore_confirmation(dl.supersede)),
    "M2_置き換えで古い行の内容を書き換える": ("supersede", rewrite_old_content),
    "M3_置き換えで古い行を消す": ("supersede", delete_old_row),
    "M4_状態の変更で人の確定を見ない": ("set_status", ignore_confirmation(dl.set_status)),
    "M5_7行目を足すときだけ1行目を落とす": ("add", drop_first_at_seven),
    "M6_置き換え済みの行を戻せる": ("set_status", set_status_without(lambda row, s: row.status == SUPERSEDED)),
    "M7_状態の変更で置き換え済みを選べる": ("set_status", set_status_without(lambda row, s: s == SUPERSEDED)),
    "M8_決定事項を完了にできる": ("set_status", set_status_without(
        lambda row, s: row.kind == dl.DECISION and row.status != SUPERSEDED and s == DONE)),
    **{f"M{i}_置き換えの条件を見ない：{rule}": ("supersede", supersede_without(rule))
       for i, rule in enumerate([IN_LEDGER, *SUPERSEDE_RULES], 9)},
}


def test_T_M78_supersede_rules_match_the_process():
    """条件を1つも外さなければ、本物の処理と同じ結果になる（外した条件だけが誤りになっている）。"""
    @settings(**RUN, derandomize=True, phases=[Phase.generate])
    @given(ops)
    def run(sequence):
        for name, ids, before, after, confirmed in steps(dl, sequence):
            if name == "supersede":
                assert supersede_without(None)(before, *ids, confirmed) == after
    run()


@pytest.mark.parametrize("name", MUTANTS)
def test_T_M78_deliberate_bug_is_caught(judge, name):
    target, wrong = MUTANTS[name]
    impl = SimpleNamespace(**{**vars(dl), target: wrong})
    with pytest.raises(PromiseBroken):
        check_promises(impl, judge, phases=[Phase.generate])  # 見つかれば足りるので、短い例への絞り込みはしない
