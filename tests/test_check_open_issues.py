"""閉じ忘れの Issue の確認のテスト（テスト指示書 T-X02〜T-X07。GitHub Issue #106）。

GitHub には問い合わせない。Issue・動き・コメントの架空のデータと、gh の代わりの関数で確かめる。
"""

import ast
import importlib.util
import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "check_open_issues.py"
spec = importlib.util.spec_from_file_location("check_open_issues", SCRIPT)
coi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coi)

REPO = "owner/repo"


def ref(number, *, merged=False, state="closed", repo=REPO, is_pr=True):
    """ほかの Issue・PR からこの Issue に触れた、という動き。"""
    issue = {"number": number, "state": state, "repository": {"full_name": repo}}
    if is_pr:
        issue["pull_request"] = {"merged_at": "2026-12-20T00:00:00Z" if merged else None}
    return {"event": "cross-referenced", "source": {"issue": issue}}


def issue(number=7, body="", title="題名"):
    return {"number": number, "title": title, "body": body}


def test_T_X02_linked_prs_all_merged():
    only_merged = coi.judge(issue(), [ref(10, merged=True), ref(11, merged=True), {"event": "labeled"}], REPO)
    assert only_merged and only_merged.reasons == ["ひも付く PR 10・11 がマージ済みで、開いたままの PR がない"]
    cases = {
        "開いたままの PR がある": [ref(10, merged=True), ref(12, state="open")],
        "マージせずに閉じた PR だけ": [ref(13)],
        "ほかのリポジトリの PR だけ": [ref(14, merged=True, repo="other/repo")],
        "名前の大文字・小文字だけが違う同じリポジトリの、開いたままの PR がある": [ref(10, merged=True), ref(16, state="open", repo="Owner/Repo")],
        "Issue からの言及だけ": [ref(15, is_pr=False)],
    }
    for name, timeline in cases.items():
        assert coi.judge(issue(), timeline, REPO) is None, name
    # マージせずに閉じた PR は数えない（マージ済みがあれば候補のまま）
    assert coi.judge(issue(), [ref(10, merged=True), ref(13)], REPO).reasons[0].startswith("ひも付く PR 10 が")


def test_T_X03_all_tasks_done():
    assert coi.judge(issue(body="- [x] 一つ目\n- [x] 二つ目\n"), [], REPO).reasons == ["本文のチェック項目が全部済"]
    assert coi.judge(issue(body="* [X] 一つ目\n  + [x] 二つ目"), [], REPO)
    assert coi.judge(issue(body="- [x] 一つ目\n- [ ] 二つ目"), [], REPO) is None
    assert coi.judge(issue(body="【対応案】\n1. 何かする\n- [x]を含む文"), [], REPO) is None
    assert coi.judge(issue(body=None), [], REPO) is None


def comment(body):
    return {"event": "commented", "body": body}


def test_T_X04_moved_to_other_issue():
    moved = coi.judge(issue(), [comment("#12 に移します"), comment("続きは #36 で扱います。")], REPO)
    assert moved.reasons == ["最後のコメントで Issue 36 に移したと書いている"]
    assert coi.judge(issue(), [comment("Issue #12 に移しました")], REPO).reasons == ["最後のコメントで Issue 12 に移したと書いている"]
    for body in ("別で扱う", "#36 を参照", "#7 にまとめる"):
        assert coi.judge(issue(7), [comment(body)], REPO) is None, body
    assert coi.judge(issue(), [comment("#36 で扱う"), comment("やはりここで続ける")], REPO) is None  # 最後のコメントだけを見る


def fake_gh(pages):
    """パスごとのページの一覧を返す gh の代わり。呼ばれた引数を calls に残す。"""
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        path, query = args[2].split("?", 1)
        page = int(parse_qs(query)["page"][0])
        batches = pages.get(path, [[]])
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(batches[page - 1] if page <= len(batches) else []))
    return run, calls


def test_T_X05_report_and_collect(monkeypatch):
    two = [coi.Candidate(73, "途中からの再開", ["ひも付く PR 77・78 がマージ済みで、開いたままの PR がない"]),
           coi.Candidate(34, "用語集", ["最後のコメントで Issue 36 に移したと書いている", "本文のチェック項目が全部済"])]
    assert coi.report(two).splitlines() == [
        "閉じ忘れの候補が 2 件あります（閉じるかは記録者が決める）。",
        "- Issue 73（途中からの再開）：ひも付く PR 77・78 がマージ済みで、開いたままの PR がない",
        "- Issue 34（用語集）：最後のコメントで Issue 36 に移したと書いている。本文のチェック項目が全部済",
    ]
    assert coi.report([]) == "閉じ忘れの候補はありません。"

    filler = [{"number": 1000 + i, "title": "x", "body": ""} for i in range(100)]
    pages = {
        f"repos/{REPO}/issues": [filler, [
            {"number": 5, "title": "PR です", "body": "- [x] a", "pull_request": {}},
            {"number": 6, "title": "101件目", "body": "- [x] a"},
        ]],
        f"repos/{REPO}/issues/6/timeline": [[comment("途中"), comment("#40 に引き継ぎます")]],
    }
    run, calls = fake_gh(pages)
    monkeypatch.setattr(coi.subprocess, "run", run)
    found = coi.find_candidates(REPO)
    assert [(c.number, c.reasons) for c in found] == [
        (6, ["本文のチェック項目が全部済", "最後のコメントで Issue 40 に移したと書いている"])]
    assert ["gh", "api", f"repos/{REPO}/issues?state=open&per_page=100&page=2"] in calls
    assert not any("issues/5/" in c[2] for c in calls)  # PR の動きは読まない


def test_T_X06_read_only():
    src = SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(src)
    gh_calls = [n for n in ast.walk(tree) if isinstance(n, ast.List) and n.elts
                and isinstance(n.elts[0], ast.Constant) and n.elts[0].value == "gh"]
    assert gh_calls, "gh を呼ぶ所が見つからない"
    for call in gh_calls:
        words = [e.value for e in call.elts if isinstance(e, ast.Constant)]
        assert words[:2] == ["gh", "api"]
        assert not {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"} & set(words)
    assert "/workflows/" not in src


@pytest.mark.parametrize("error, expected", [
    (ValueError("Expecting value"), "Expecting value"),
    (RuntimeError("答えが一覧ではない"), "答えが一覧ではない"),
    (subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 401: Bad credentials"), "Bad credentials"),
    (FileNotFoundError("gh が見つからない"), "gh が見つからない"),
])
def test_T_X07_cannot_read(monkeypatch, capsys, error, expected):
    def run(*args, **kwargs):
        raise error
    monkeypatch.setattr(coi.subprocess, "run", run)
    assert coi.main(["--repo", REPO]) == 1
    err = capsys.readouterr().err
    assert err.startswith("確かめられない：")
    assert expected in err
