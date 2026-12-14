"""決定台帳の中心の処理と、約束の確かめのテスト（テスト指示書 T-M73〜T-M79。GitHub Issue #30）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python -m pip install pytest hypothesis   # 初回だけ
    .venv/Scripts/python -m pytest tests/test_decision_ledger.py
約束を守ったかは、Lean で書いた採点役（docs/verification/LedgerJudge.lean）が判定する。
Lean（elan）がなければ、採点役を使うテストだけを飛ばす（REQUIRE_LEAN=1 を付けると不合格にする。CI で使う）。Lean は約1GBのメモリを使うので、重い処理と同時に流さない。
"""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import decision_ledger as dl
from decision_ledger import ACTIVE, PENDING, SUPERSEDED, Row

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


@pytest.mark.parametrize("old_id, new_id, confirmed", [
    (1, 2, False),  # 人の確定がない
    (9, 2, True),  # 古い行が台帳にない
    (1, 9, True),  # 新しい行が台帳にない
    (1, 1, True),  # 同じ番号
])
def test_T_M74_supersede_is_refused(old_id, new_id, confirmed):
    ledger = [R1, R2]
    assert dl.supersede(ledger, old_id, new_id, confirmed) is ledger


def test_T_M75_set_status_switches_active_and_pending():
    held = dl.set_status([R1, R2], 1, PENDING, confirmed=True)
    assert held == [replace(R1, status=PENDING), R2]
    assert dl.set_status(held, 1, ACTIVE, confirmed=True) == [R1, R2]


@pytest.mark.parametrize("row_id, status, confirmed", [
    (2, PENDING, False),  # 人の確定がない
    (2, SUPERSEDED, True),  # 「置き換え済み」は置き換えでだけ付く
    (1, ACTIVE, True),  # 置き換え済みの行は変えない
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
                           "-k", "T_M76 or random_operations or T_M78"],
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


@pytest.mark.parametrize("before, after, confirmed, ok", [
    ([R1, R2], [R1_OLD, R2], True, True),  # 正しい置き換え
    ([R1], [R1, R2], False, True),  # 行の追加
    ([R1, R2], [R2], True, False),  # 約束1：行が消えた
    ([R1], [replace(R1, kind="TODO")], True, False),  # 約束2：種類が変わった
    ([R1], [replace(R1, content="C案")], True, False),  # 約束2：内容が変わった
    ([R1], [replace(R1, date=DATE)], True, False),  # 約束2：決めた日が変わった
    ([R1], [replace(R1, status=SUPERSEDED)], True, False),  # 約束3：つながり先がない
    ([R1], [R1_OLD], True, False),  # 約束3：つながり先が台帳にない
    ([R1], [replace(R1, status=SUPERSEDED, superseded_by=1)], True, False),  # 約束3：自分とつながる
    ([R1, R2], [R1_OLD, R2], False, False),  # 約束4：確定なしの置き換え
    ([R1], [replace(R1, status=PENDING)], False, False),  # 約束4：確定なしの状態の変更
])
def test_T_M76_judge_decides_each_promise(judge, before, after, confirmed, ok):
    assert judge(before, after, confirmed) is ok


# ---- ランダムな操作の並び（T-M77・T-M78） ----

# 行の指し方。"idx" は台帳にある行を必ず指し、"raw" は台帳にない番号も指す。
# 番号を完全にランダムにすると台帳の行をほとんど指さず、誤りを見落とすので、"idx" を多くする（ISSUE-052）
row_ref = st.tuples(st.sampled_from(["idx", "idx", "idx", "raw"]), st.integers(0, 40))
# 並びが短いと、行が増えてからだけ現れる誤りを見落とすので、10個以上にする（1手ごとに判定するので、短い並びも含まれる）
ops = st.lists(st.one_of(
    st.tuples(st.just("add"), st.sampled_from(["決定事項", "TODO", "残論点"]), st.text(max_size=5)),
    st.tuples(st.just("supersede"), row_ref, row_ref, st.booleans()),
    st.tuples(st.just("status"), row_ref, st.sampled_from([ACTIVE, PENDING, SUPERSEDED]), st.booleans()),
), min_size=10, max_size=40)
RUN = {"max_examples": 300, "deadline": None, "database": None}


class PromiseBroken(AssertionError):
    """採点役が、約束を破ったと判定した。"""


def resolve(ledger, ref):
    kind, i = ref
    return ledger[i % len(ledger)].id if kind == "idx" and ledger else i


def steps(impl, sequence):
    """操作を順に行い、1手ごとに（操作の名前, 指した番号, 前の台帳, 後の台帳, 人の確定）を返す。"""
    ledger = []
    for name, *args in sequence:
        ids, confirmed = [], False
        if name == "add":
            after = impl.add(ledger, *args, DATE)
        elif name == "supersede":
            ids, confirmed = [resolve(ledger, ref) for ref in args[:2]], args[2]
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


def test_T_M77_generator_mostly_points_at_existing_rows():
    hits = {"supersede": [], "status": []}

    @settings(**RUN, derandomize=True, phases=[Phase.generate])
    @given(ops)
    def run(sequence):
        for name, ids, before, _, _ in steps(dl, sequence):
            if before and ids:
                hits[name].append(set(ids) <= {r.id for r in before})
    run()
    rates = {name: sum(h) / len(h) for name, h in hits.items()}
    assert min(rates.values()) > 0.5, rates


# わざと入れる誤り
def ignore_confirmation(process):
    return lambda ledger, target, value, confirmed: process(ledger, target, value, True)


def rewrite_old_content(ledger, old_id, new_id, confirmed):
    after = dl.supersede(ledger, old_id, new_id, confirmed)
    return [replace(a, content=a.content + "（旧）") if a != b else a for a, b in zip(after, ledger)]


def delete_old_row(ledger, old_id, new_id, confirmed):
    after = dl.supersede(ledger, old_id, new_id, confirmed)
    return [a for a, b in zip(after, ledger) if a == b]


def skip_new_id_check(ledger, old_id, new_id, confirmed):
    if not confirmed or old_id == new_id:
        return ledger
    return [replace(r, status=SUPERSEDED, superseded_by=new_id) if r.id == old_id else r for r in ledger]


def drop_first_at_seven(ledger, kind, content, date):
    after = dl.add(ledger, kind, content, date)
    return after[1:] if len(after) == 7 else after


MUTANTS = {  # 名前: (差し替える処理, 誤った処理)
    "M1_置き換えで人の確定を見ない": ("supersede", ignore_confirmation(dl.supersede)),
    "M2_置き換えで古い行の内容を書き換える": ("supersede", rewrite_old_content),
    "M3_置き換えで古い行を消す": ("supersede", delete_old_row),
    "M4_つながり先が台帳にあるかを見ない": ("supersede", skip_new_id_check),
    "M5_状態の変更で人の確定を見ない": ("set_status", ignore_confirmation(dl.set_status)),
    "M6_7行目を足すときだけ1行目を落とす": ("add", drop_first_at_seven),
}


@pytest.mark.parametrize("name", MUTANTS)
def test_T_M78_deliberate_bug_is_caught(judge, name):
    target, wrong = MUTANTS[name]
    impl = SimpleNamespace(**{**vars(dl), target: wrong})
    with pytest.raises(PromiseBroken):
        check_promises(impl, judge, phases=[Phase.generate])  # 見つかれば足りるので、短い例への絞り込みはしない
