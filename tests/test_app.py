"""統合アプリケーションの画面のテスト（GitHub Issue #71。テスト指示書 10章 T-U01〜T-U08）。"""

import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import app
import app_screens
import records
import run_status
from app_screens import ADMIN, ROLES, SCREENS, USER
from archive import INFO_FILE, write_json

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "docs" / "design" / "要件定義書.md"


def add_meeting(root: Path, body: str, name: str, **info) -> Path:
    folder = root / body / name
    folder.mkdir(parents=True)
    data = {"会議名": name, "日付": name[:8], "会議の区分": "社内", "会議パターン": "A 定例会型", "参加者": ["P001"],
            "会議体": body, **info}
    write_json(folder / INFO_FILE, data)
    return folder


@pytest.fixture(scope="module")
def archive_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("app") / "MeetingMinutesFiles"
    add_meeting(root, "週次の定例", "20261201_定例")
    add_meeting(root, "月次の報告会", "20261120_報告会")
    return root


@pytest.fixture(scope="module")
def served(archive_root):
    server, url = app.make_server(app.Places(archive=archive_root, transcripts=archive_root / "なし", minutes=archive_root / "なし"))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield server, url
    server.shutdown()
    server.server_close()


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_T_U01_only_this_pc_and_only_with_token(served):
    server, url = served
    assert server.server_address[0] == "127.0.0.1"
    base = url.partition("?")[0]
    assert get(base)[0] == 404
    code, body = get(base + "?t=wrong")
    assert code == 404 and "会議" not in body
    assert get(url)[0] == 200


def test_T_U02_home_and_command_show_same_meetings(served, archive_root, monkeypatch, capsys):
    _, url = served
    _, page = get(url)
    assert page.index("20261120_報告会") < page.index("20261201_定例")
    monkeypatch.setattr(app, "ARCHIVE", archive_root)
    monkeypatch.setattr(sys, "argv", ["app.py", "list"])
    app.main()
    lines = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert [line[2] for line in lines] == ["20261120_報告会", "20261201_定例"]
    for line in lines:
        assert "<td>" + "</td><td>".join(line) + "</td>" in page


def table_u1() -> list[tuple[str, str, str, str]]:
    text = REQUIREMENTS.read_text(encoding="utf-8")
    part = text[text.index("**表 U-1 画面の一覧**"):]
    rows = []
    for line in part.splitlines()[1:]:
        if not line.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells[0] in ("役割", "---"):
            continue
        rows.append(tuple(cells))
    return rows


def test_T_U03_screen_table_matches_requirements():
    expected = table_u1()
    actual = [(ROLES[s["役割"]], s["機能群"], s["名前"], app.status(s)) for s in SCREENS]
    assert actual == expected
    ids = [s["id"] for s in SCREENS]
    assert len(ids) == len(set(ids))
    assert set(app.PAGES) <= set(ids)


def test_T_U04_screens_can_be_added_or_moved_by_editing_the_table(archive_root):
    moved = dict(SCREENS[1], 機能群="新しい機能群")
    extra = {"id": "extra", "名前": "テスト用の画面", "役割": USER, "機能群": app_screens.MAKE, "Issue": "#71", "説明": "テスト"}
    screens = (SCREENS[0], moved, *SCREENS[2:], extra)
    page = app.render(app.Places(archive=archive_root), "tok", USER, "extra", screens)
    assert "<h1>テスト用の画面</h1>" in page and "作成中" in page
    groups = dict(app_screens.menu(USER, screens))
    assert [s["id"] for s in groups["新しい機能群"]] == [moved["id"]]
    assert "extra" in [s["id"] for s in groups[app_screens.MAKE]]
    assert moved["id"] not in [s["id"] for s in groups[app_screens.COMMON]]


@pytest.mark.parametrize("screen", [s for s in SCREENS if s["id"] not in app.PAGES], ids=lambda s: s["id"])
def test_T_U05_wip_screens_show_plan_and_change_nothing(served, screen):
    _, url = served
    code, page = get(f"{url}&r={screen['役割']}&p={screen['id']}")
    main = page[page.index("<main>"):]
    assert code == 200
    for word in ("作成中", screen["名前"], screen["機能群"], screen["Issue"]):
        assert word in main
    assert not re.search(r"<(form|button|input)\b", page)


def test_T_U06_roles_have_separate_menus(archive_root):
    user_ids = {s["id"] for _, items in app_screens.menu(USER) for s in items}
    admin_ids = {s["id"] for _, items in app_screens.menu(ADMIN) for s in items}
    assert user_ids and admin_ids and not user_ids & admin_ids
    page = app.render(app.Places(archive=archive_root), "tok", USER, "settings")
    assert "<h1>ホーム</h1>" in page
    assert "r=admin" in page
    admin_page = app.render(app.Places(archive=archive_root), "tok", ADMIN, "")
    assert f"<h1>{app_screens.screens_of(ADMIN)[0]['名前']}</h1>" in admin_page and "r=user" in admin_page
    assert app.render(app.Places(archive=archive_root), "tok", "unknown", "") == app.render(app.Places(archive=archive_root), "tok", USER, "")


def snapshot(root: Path) -> dict:
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


def test_T_U07_home_with_nothing_or_samples_and_reads_only(tmp_path, archive_root):
    assert "保管されている会議はありません" in app.home(app.Places(archive=tmp_path / "ない"))
    empty = tmp_path / "空"
    empty.mkdir()
    assert "保管されている会議はありません" in app.home(app.Places(archive=empty))
    sample = tmp_path / "サンプルだけ"
    add_meeting(sample, "_sample_会議体", "20260105_サンプルの週次定例")
    assert "保管されている会議はありません" in app.home(app.Places(archive=sample))
    before = snapshot(archive_root)
    app.home(app.Places(archive=archive_root))
    assert snapshot(archive_root) == before


def test_T_U08_text_is_escaped(tmp_path):
    root = tmp_path / "MeetingMinutesFiles"
    add_meeting(root, "A&B", "20261201_x", 会議名="<script>alert(1)</script>")
    page = app.home(app.Places(archive=root))
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "A&amp;B" in page


DEAD = {"pid": 2**22 + 12345, "started": 1}  # 動いていないプログラム


def run(steps, process=DEAD, end="2026-12-14T10:00:00", error=None) -> dict:
    out = {"start": "2026-12-14T09:00:00", "how": "最初から", "reason": "", "command": [], "process": process, "steps": steps}
    if end:
        out["end"] = end
    if error:
        out["error"] = error
    return out


def step(name, state, **kw) -> dict:
    return {"step": name, "state": state, "start": "2026-12-14T09:00:00", **kw}


@pytest.fixture
def transcripts(tmp_path):
    t = tmp_path / "transcripts"
    me = run_status.process_id()
    write_json(t / "a録音" / "a録音.status.json", {"runs": [run([step("① 文字起こし", "済"), step("② 話者分離", "処理中")], me, end=None)]})
    write_json(t / "b録音" / "b録音.status.json", {"runs": [run([step("① 文字起こし", "処理中")], end=None)]})
    err = {"code": "U202", "message": "会議情報の書き方が違います", "notify": "ユーザー"}
    write_json(t / "c録音" / "c録音.status.json", {"runs": [run([step("① 文字起こし", "失敗", **err)], error=err)]})
    write_json(t / "d<b>&録音" / "d<b>&録音.status.json", {"runs": [run([step("① 文字起こし", "済"), step("③ 抜けの補完", "済")])] * 2})
    return t


def states(rows) -> dict:
    return {r["録音"]: r for r in rows}


def test_T_U11_status_screen_and_command(transcripts, monkeypatch, capsys):
    rows = states(run_status.overview(transcripts))
    assert {k: v["状態"] for k, v in rows.items()} == {"a録音": "処理中", "b録音": "止まった", "c録音": "エラー", "d<b>&録音": "済"}
    assert rows["a録音"]["工程"] == "② 話者分離" and rows["a録音"]["済んだ工程"] == "1 / 2"
    assert "U202" in rows["c録音"]["理由"] and rows["c録音"]["知らせる相手"] == "ユーザー"
    assert rows["d<b>&録音"]["実行の回数"] == "2"
    page = app.run_status_page(app.Places(transcripts=transcripts))
    for name, row in rows.items():
        assert app.esc(name) in page and f"st-{row['状態']}" in page
    orig = run_status.overview
    monkeypatch.setattr(run_status, "overview", lambda: orig(transcripts))
    monkeypatch.setattr(sys, "argv", ["run_status.py", "--all"])
    run_status.main()
    out = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert {line[0]: line[1] for line in out} == {k: v["状態"] for k, v in rows.items()}


def test_T_U12_broken_or_missing_records_are_left_alone(transcripts):
    (transcripts / "e録音").mkdir()
    (transcripts / "e録音" / "e録音.status.json").write_text("{壊れている", encoding="utf-8")
    (transcripts / "f録音").mkdir()
    write_json(transcripts / "g録音" / "g録音.status.json", {"runs": "形が違う"})
    write_json(transcripts / "h録音" / "h録音.status.json", {"runs": [run([step("① 文字起こし", "失敗")], error={"code": "S301"})]})
    before = snapshot(transcripts)
    rows = states(run_status.overview(transcripts))
    assert rows["e録音"]["状態"] == rows["g録音"]["状態"] == run_status.UNREADABLE and "f録音" not in rows
    assert rows["h録音"]["状態"] == "エラー" and "S301" in rows["h録音"]["理由"]
    assert app.run_status_page(app.Places(transcripts=transcripts))
    assert snapshot(transcripts) == before
    assert "ありません" in app.run_status_page(app.Places(transcripts=transcripts / "ない"))


def test_T_U13_records_screen_and_command(tmp_path, monkeypatch, capsys):
    t, m = tmp_path / "transcripts", tmp_path / "minutes"
    write_json(t / "x" / "x.timing.json", {"steps": [{"step": "① 文字起こし", "start": "2026-12-01T10:00:00", "elapsed_min": 40.0},
                                                 {"step": "② 話者分離", "start": "2026-12-01T10:40:00", "elapsed_min": 80.5},
                                                 {"step": "③ 抜けの補完", "start": "2026-12-01T12:00:00", "elapsed_min": 3.2}]})
    write_json(t / "x" / "x.meta.json", {"suspect": {"marked": 4, "omitted": 1}, "gap_fill": {"segments_from_refill": 7}})
    write_json(m / "x" / "evidence_log" / "x_議事録.evidence.json", {"coverage": 0.812, "ungrounded_ratio": 0.05})
    write_json(t / "y" / "y.meta.json", {"suspect": {"marked": 0, "omitted": 0}})
    write_json(t / "z" / "z.timing.json", {"steps": [{"step": "① 文字起こし", "start": "2026-12-02T10:00:00", "elapsed_min": None}, "壊れた行"]})
    before = snapshot(tmp_path)
    rows = states(records.records(t, m))
    x, y = rows["x"], rows["y"]
    assert (x["① 文字起こし"], x["② 話者分離"], x["合計（分）"]) == ("40.0", "80.5", "123.7")
    assert (x["作られた文の印"], x["議事録に渡さなかった文"], x["補った文"]) == ("4", "1", "7")
    assert (x["拾えている割合"], x["根拠のない行の割合"]) == ("81%", "5%")
    assert rows["z"]["① 文字起こし"] == "" and rows["z"]["日時"] == "2026-12-02T10:00:00"
    assert y["① 文字起こし"] == "" and y["合計（分）"] == "" and y["拾えている割合"] == "" and y["作られた文の印"] == "0"
    page = app.records_page(app.Places(transcripts=t, minutes=m))
    assert "123.7" in page and "81%" in page
    orig = records.records
    monkeypatch.setattr(records, "records", lambda: orig(t, m))
    records.main()
    out = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert out == [[r[c] for c in records.COLUMNS] for r in rows.values()]
    assert snapshot(tmp_path) == before


def test_T_U14_status_and_records_escape_text(transcripts, tmp_path):
    page = app.run_status_page(app.Places(transcripts=transcripts))
    assert "<b>&" not in page and "d&lt;b&gt;&amp;録音" in page
    write_json(tmp_path / "t2" / "<i>" / "<i>.meta.json", {})
    assert "&lt;i&gt;" in app.records_page(app.Places(transcripts=tmp_path / "t2", minutes=tmp_path / "m2"))
