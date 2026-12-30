"""統合アプリケーションの画面のテスト（GitHub Issue #71。テスト指示書 10章 T-U01〜T-U08・T-U11〜T-U18・T-U20〜T-U23・T-U25〜T-U29・T-U31〜T-U35・T-U37〜T-U44・T-U46〜T-U51・T-U53・T-U55・T-U56〜T-U61・T-U64・T-U65・T-U67・T-U68・T-U70・T-U72・T-U75）。"""

import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import types
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from zlib import crc32

import pytest
from openpyxl import load_workbook

import app
import app_screens
import archive
import forecast
import meeting_info
import minutes_check
import new_meeting
import notice_mail
import patterns
import records
import run_pipeline
import run_queue
import run_status
import setting
import word_templates
from app_screens import ADMIN, ROLES, SCREENS, USER
from archive import INFO_FILE, write_json
from errors import ToolError
from test_code_cleanup import write_wav

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "docs" / "design" / "要件定義書.md"
ODD = "d&b録音" if os.name == "nt" else "d<b>&録音"  # HTML の記号の入った録音の名前（Windows では < > を名前に使えない）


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


@pytest.mark.parametrize("screen", [s for s in SCREENS if s["id"] not in app.PAGES] or [SCREENS[-1]], ids=lambda s: s["id"])
def test_T_U05_wip_screens_show_plan_and_change_nothing(served, monkeypatch, screen):
    _, url = served
    monkeypatch.delitem(app.PAGES, screen["id"], raising=False)  # 作成中の画面がないときは、できている画面を作成中とみなす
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
    assert "保管されている会議はありません" in app.home(app.Places(archive=tmp_path / "ない"), app.View())
    empty = tmp_path / "空"
    empty.mkdir()
    assert "保管されている会議はありません" in app.home(app.Places(archive=empty), app.View())
    sample = tmp_path / "サンプルだけ"
    add_meeting(sample, "_sample_会議体", "20260105_サンプルの週次定例")
    assert "保管されている会議はありません" in app.home(app.Places(archive=sample), app.View())
    before = snapshot(archive_root)
    app.home(app.Places(archive=archive_root), app.View())
    assert snapshot(archive_root) == before


def test_T_U08_text_is_escaped(tmp_path):
    root = tmp_path / "MeetingMinutesFiles"
    add_meeting(root, "A&B", "20261201_x", 会議名="<script>alert(1)</script>")
    page = app.home(app.Places(archive=root), app.View())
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
    write_json(t / ODD / f"{ODD}.status.json", {"runs": [run([step("① 文字起こし", "済"), step("③ 抜けの補完", "済")])] * 2})
    write_json(t / "i録音" / "i録音.status.json", {"runs": [run([step("① 文字起こし", "済", reused=True), step("④ 議事録の作成", "済")])]})
    return t


def states(rows) -> dict:
    return {r["録音"]: r for r in rows}


def test_T_U11_status_screen_and_command(transcripts, tmp_path, monkeypatch, capsys):
    minutes = tmp_path / "minutes"  # 本物の output_MeetingMinutes/ を見ない
    rows = states(run_status.overview(transcripts, minutes))
    assert {k: v["状態"] for k, v in rows.items()} == {"a録音": "処理中", "b録音": "止まった", "c録音": "エラー", ODD: "④待ち",
                                                     "i録音": "済"}  # ①〜③だけでは済にならない（REQ-U15）
    assert rows["a録音"]["工程"] == "② 話者分離" and rows["a録音"]["済んだ工程"] == "1 / 3"  # ④も数える
    assert "U202" in rows["c録音"]["理由"] and rows["c録音"]["知らせる相手"] == "ユーザー"
    assert rows[ODD]["実行の回数"] == "2"
    assert rows[ODD]["工程"] == "④ 議事録の作成" and rows[ODD]["済んだ工程"] == "2 / 3"
    assert rows["i録音"]["済んだ工程"] == "2 / 2"
    page = app.run_status_page(app.Places(transcripts=transcripts, minutes=minutes), app.View())
    for name, row in rows.items():
        assert app.esc(name) in page and f"st-{row['状態']}" in page
    assert "<div class=n>1</div><div class=l>④待ち</div>" in page  # 上の件数
    orig = run_status.overview
    monkeypatch.setattr(run_status, "overview", lambda: orig(transcripts, minutes))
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
    assert app.run_status_page(app.Places(transcripts=transcripts), app.View())
    assert snapshot(transcripts) == before
    assert "ありません" in app.run_status_page(app.Places(transcripts=transcripts / "ない"), app.View())


def test_T_U13_records_screen_and_command(tmp_path, monkeypatch, capsys):
    t, m = tmp_path / "transcripts", tmp_path / "minutes"
    write_json(t / "x" / "x.timing.json", {"steps": [{"step": "① 文字起こし", "start": "2026-12-01T10:00:00", "elapsed_min": 40.0},
                                                 {"step": "② 話者分離", "start": "2026-12-01T10:40:00", "elapsed_min": 80.5},
                                                 {"step": "③ 抜けの補完", "start": "2026-12-01T12:00:00", "elapsed_min": 3.2}]})
    write_json(t / "x" / "x.meta.json", {"suspect": {"marked": 4, "omitted": 1}, "gap_fill": {"segments_from_refill": 7}})
    write_json(m / "x" / "evidence_log" / "x_議事録.evidence.json", {"coverage": 0.812, "ungrounded_ratio": 0.05})
    write_json(t / "y" / "y.meta.json", {"suspect": {"marked": 0, "omitted": 0}})
    write_json(t / "w" / "w.meta.json", {"suspect": None, "gap_fill": None})
    write_json(t / "z" / "z.timing.json", {"steps": [{"step": "① 文字起こし", "start": "2026-12-02T10:00:00", "elapsed_min": None}, "壊れた行"]})
    before = snapshot(tmp_path)
    rows = states(records.records(t, m))
    x, y = rows["x"], rows["y"]
    assert (x["① 文字起こし"], x["② 話者分離"], x["合計（分）"]) == ("40.0", "80.5", "123.7")
    assert (x["作られた文の印"], x["議事録に渡さなかった文"], x["補った文"]) == ("4", "1", "7")
    assert (x["拾えている割合"], x["根拠のない行の割合"]) == ("81%", "5%")
    assert rows["z"]["① 文字起こし"] == "" and rows["z"]["日時"] == "2026-12-02T10:00:00"
    assert rows["w"]["作られた文の印"] == rows["w"]["補った文"] == ""
    assert y["① 文字起こし"] == "" and y["合計（分）"] == "" and y["拾えている割合"] == "" and y["作られた文の印"] == "0"
    page = app.records_page(app.Places(transcripts=t, minutes=m), app.View())
    assert "123.7" in page and "81%" in page
    orig = records.records
    monkeypatch.setattr(records, "records", lambda: orig(t, m))
    monkeypatch.setattr(sys, "argv", ["records.py"])
    records.main()
    out = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert out == [[r[c] for c in records.COLUMNS] for r in rows.values()]
    assert snapshot(tmp_path) == before


def test_T_U14_status_and_records_escape_text(transcripts, tmp_path):
    page = app.run_status_page(app.Places(transcripts=transcripts), app.View())
    assert ODD not in page and html.escape(ODD) in page
    write_json(tmp_path / "t2" / ODD / f"{ODD}.meta.json", {})
    assert html.escape(ODD) in app.records_page(app.Places(transcripts=tmp_path / "t2", minutes=tmp_path / "m2"), app.View())


@pytest.fixture
def run_records(tmp_path):
    """①〜③が済んだ録音（あとに④の実行もある）、③で止まった録音、壊れた記録の録音（REQ-U29）。"""
    t, logs = tmp_path / "transcripts", tmp_path / "logs"
    done = [step("① 文字起こし", "済", reused=True, end="2026-12-14T09:30:00", settings={"model": "large-v3"}),
            step("② 話者分離", "済", end="2026-12-14T10:15:00"), step("③ 抜けの補完", "済", end="2026-12-14T10:18:00")]
    minutes_run = run([*done, step("④ 議事録の作成", "済")]) | {"how": run_status.MINUTES_RUN}
    write_json(t / "s録音" / "s録音.status.json", {"runs": [run(done), minutes_run]})
    write_json(t / "s録音" / "s録音.meta.json", {"suspect": {"marked": 4, "omitted": 1}, "gap_fill": {"segments_from_refill": 7}})
    (t / "s録音" / "s録音.speakers.txt").write_text("[00:00:01] A：はじめます\n", encoding="utf-8")
    logs.mkdir()
    (logs / "s録音.pipeline.log").write_text("\ufeff① 文字起こし 開始\n③ 抜けの補完 完了\n", encoding="utf-8")
    write_json(t / "r録音" / "r録音.status.json", {"runs": [run([done[0], step("③ 抜けの補完", "処理中")], end=None)]})
    err = {"code": "U201", "message": "会議情報がありません", "notify": "ユーザー"}
    write_json(t / "q録音" / "q録音.status.json", {"runs": [run(done), run([], error=err)]})  # 工程を始める前に止まった
    (t / "e録音").mkdir()
    (t / "e録音" / "e録音.status.json").write_text("{壊れている", encoding="utf-8")
    return app.Places(transcripts=t, logs=logs, minutes=tmp_path / "minutes")


def test_T_U43_status_screen_opens_records_of_steps_1_to_3(run_records, tmp_path, monkeypatch, capsys):
    before = snapshot(tmp_path)
    view = app.View(token="tok", screen_id="status")
    page = app.run_status_page(run_records, view)
    assert f"<th>{app.RUN_RECORD}</th>" in page
    rows = re.findall(r"<tr>(.*?)</tr>", page)
    link = {name: ">開く</a>" in next(r for r in rows if f"<td>{name}</td>" in r) for name in ("s録音", "r録音", "e録音")}
    assert link == {"s録音": True, "r録音": True, "e録音": False}  # 読めない記録には出さない
    assert app.esc(view.href(m="s録音")) in page
    opened = app.run_status_page(run_records, app.View(token="tok", screen_id="status", query={"m": "s録音"}))
    detail = opened.split("<h2>一覧</h2>")[0]
    assert "s録音 の①〜③の記録" in detail and "④" not in detail
    assert "<td>① 文字起こし</td><td>済</td><td>2026-12-14T09:00:00</td><td>2026-12-14T09:30:00</td>" in detail
    for text in ("① 文字起こし", "② 話者分離", "③ 抜けの補完", "30.0", "75.0", "使う", "model=large-v3",
                 "<div class=n>7</div><div class=l>補った文</div>", "<div class=n>4</div><div class=l>作られた文の印</div>",
                 "<div class=n>1</div><div class=l>議事録に渡さなかった文</div>", "③ 抜けの補完 完了", "[00:00:01] A：はじめます"):
        assert text in detail, text
    assert "<th>処理時間（分）</th>" in detail and "<details" in detail  # ログと文字起こしは開いて見る
    stopped = app.run_status_page(run_records, app.View(query={"m": "r録音"})).split("<h2>一覧</h2>")[0]
    assert "R101" in stopped and "③ 抜けの補完" in stopped  # 止まった理由
    before_steps = app.run_status_page(run_records, app.View(query={"m": "q録音"})).split("<h2>一覧</h2>")[0]
    assert "止まった理由：会議情報がありません（U201）" in before_steps and "知らせる相手：ユーザー" in before_steps
    assert "③ 抜けの補完" in before_steps  # 工程は、工程を始めた最後の実行のもの
    monkeypatch.setattr(records, "run_detail", lambda name, f=records.run_detail: f(name, run_records.transcripts, run_records.logs))
    monkeypatch.setattr(sys, "argv", ["records.py", "s録音"])
    records.main()
    out = capsys.readouterr().out
    assert out.splitlines()[0].split("\t") == records.STEP_COLUMNS
    for text in ("① 文字起こし\t済\t2026-12-14T09:00:00\t2026-12-14T09:30:00\t30.0\t使う", "② 話者分離\t済", "③ 抜けの補完\t済",
                 "model=large-v3", "補った文：7", "作られた文の印：4", "議事録に渡さなかった文：1", "③ 抜けの補完 完了",
                 "[00:00:01] A：はじめます"):
        assert text in out, text
    assert "④ 議事録の作成" not in out
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("name", ["ない録音", "../s録音", "s録音/../s録音", "空のフォルダ", "e録音"])
def test_T_U44_unknown_names_open_nothing_and_text_is_escaped(run_records, name):
    (run_records.transcripts / "空のフォルダ").mkdir()
    (run_records.transcripts / "空のフォルダ" / "空のフォルダ.speakers.txt").write_text("見せない", encoding="utf-8")
    assert records.run_detail(name, run_records.transcripts, run_records.logs) is None
    page = app.run_status_page(run_records, app.View(query={"m": name}))
    assert "処理の記録がありません" in page and "はじめます" not in page and "見せない" not in page
    write_json(run_records.transcripts / "x" / "x.status.json", {"runs": [run([step("① 文字起こし", "済", end="壊れた時刻")])]})
    bare = app.run_status_page(run_records, app.View(query={"m": "x"})).split("<h2>一覧</h2>")[0]
    for title in ("補った文", "作られた文の印", "議事録に渡さなかった文"):
        assert f"<div class=n>ありません</div><div class=l>{title}</div>" in bare
    assert "実行ログ：ありません" in bare and "話者付き文字起こし：ありません" in bare
    (run_records.logs / "x.pipeline.log").write_text("<script>alert(1)</script> & 終わり", encoding="utf-8")
    (run_records.transcripts / "x" / "x.speakers.txt").write_text("<b>A</b>：はい & いいえ", encoding="utf-8")
    shown = app.run_status_page(run_records, app.View(query={"m": "x"}))
    assert "<script>" not in shown and "&lt;script&gt;alert(1)&lt;/script&gt; &amp; 終わり" in shown
    assert "<b>A</b>" not in shown and "&lt;b&gt;A&lt;/b&gt;：はい &amp; いいえ" in shown


@pytest.fixture
def setting_copy(tmp_path):
    """リポジトリの setting.xlsx を一時フォルダに写したもの（リポジトリの方は変えない）。"""
    path = tmp_path / "setting" / "setting.xlsx"
    path.parent.mkdir()
    shutil.copy2(setting.SETTING, path)
    return path


def settings_form(path: Path, **changes) -> dict:
    """設定の画面が送るフォーム（今の値のまま、changes だけ変える）。"""
    form = {r["キー"]: "" if r["設定値"] is None else str(r["設定値"]) for r in setting.items(path) if r["キー"] not in setting.PRIVATE}
    return form | changes


def cells(path: Path) -> dict:
    wb = load_workbook(path)
    out = {(ws.title, c.coordinate): c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row}
    wb.close()
    return out


def test_T_U15_settings_screen_and_command_save(setting_copy, monkeypatch, capsys):
    places = app.Places(setting=setting_copy)
    page = app.settings_page(places, app.View("tok", ADMIN, "settings"))
    assert "name='gap_merge_sec'" in page and "<select name='diar_enabled'>" in page and "<h2>抜けの補完</h2>" in page
    assert not any(f"name='{k}'" in page for k in setting.PRIVATE)
    notice, error = app.submit(places, "settings", settings_form(setting_copy, gap_merge_sec="2", diar_enabled="する", gap_pad_sec=""))
    assert not error and "保存しました" in notice
    values = setting.load(setting_copy)
    assert (values["gap_merge_sec"], values["diar_enabled"], values["gap_pad_sec"]) == (2, "する", setting.DEFAULTS["gap_pad_sec"])
    backups = list((setting_copy.parent / "old").glob("setting_*.xlsx"))
    assert len(backups) == 1 and setting.load(backups[0])["diar_enabled"] == "しない"
    monkeypatch.setattr(setting, "SETTING", setting_copy)
    setting.cli(["set", "gap_min_span_sec", "4", "diar_enabled", ""])
    assert "保存しました" in capsys.readouterr().out
    values = setting.load(setting_copy)
    assert values["gap_min_span_sec"] == 4 and values["diar_enabled"] == setting.DEFAULTS["diar_enabled"]
    assert len(list((setting_copy.parent / "old").glob("setting_*.xlsx"))) == 2
    setting.cli(["show"])
    shown = {line.split("\t")[1]: line.split("\t")[3] for line in capsys.readouterr().out.splitlines()}
    assert shown["gap_min_span_sec"] == "4" and shown["diar_enabled"] == ""


@pytest.mark.parametrize("changes, code", [
    ({"gap_merge_sec": "99"}, "S101"), ({"diar_enabled": "たぶん"}, "S101"), ({"whisper_beam_size": "2.5"}, "S101"),
    ({"diar_min_cluster_size": "1"}, "S101"), ({"diar_model": "9.9"}, "S102"), ({"review_model": "ないモデル"}, "S103"),
    ({"gap_merge_sec": "2", "gap_pad_sec": "9"}, "S101")])
def test_T_U16_wrong_values_change_nothing(setting_copy, monkeypatch, changes, code):
    places = app.Places(setting=setting_copy)
    before = snapshot(setting_copy.parent)
    notice, error = app.submit(places, "settings", settings_form(setting_copy, **changes))
    assert not notice and "保存しませんでした" in error and f"（{code}）" in error
    monkeypatch.setattr(setting, "SETTING", setting_copy)
    with pytest.raises(setting.ToolError) as e:
        setting.cli(["set", *[x for kv in changes.items() for x in kv]])
    assert e.value.error_code == code
    with pytest.raises(setting.ToolError):
        setting.save({"ない項目": "1"}, setting_copy)
    with pytest.raises(setting.ToolError):
        setting.save({"gap_merge_sec": "2"}, setting_copy.parent / "ない.xlsx")
    assert snapshot(setting_copy.parent) == before


def test_T_U17_only_changed_cells_are_written(setting_copy):
    before = cells(setting_copy)
    setting.save({"coverage_threshold": "0.6"}, setting_copy)
    after = cells(setting_copy)
    changed = {k for k in before if before[k] != after.get(k)}
    assert len(changed) == 1 and after[changed.pop()] == 0.6 and set(after) == set(before)
    kept = snapshot(setting_copy.parent)
    assert setting.save({"coverage_threshold": "0.6", "gap_pad_sec": str(setting.load(setting_copy)["gap_pad_sec"])}, setting_copy) is None
    assert app.submit(app.Places(setting=setting_copy), "settings", settings_form(setting_copy)) == ("変わる値はありませんでした。", "")
    assert snapshot(setting_copy.parent) == kept


def post(url: str, form: dict) -> tuple[int, str]:
    data = urllib.parse.urlencode(form).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url.partition("?")[0], data=data)) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_T_U18_notice_screens_save_only_their_own_address(setting_copy, tmp_path):
    server, url = app.make_server(app.Places(archive=tmp_path / "なし", setting=setting_copy))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        token = url.partition("t=")[2]
        code, page = get(f"{url}&r={USER}&p=user_notice")
        assert code == 200 and "name=mail" in page and "議事録の中身は入れません" in page
        code, page = post(url, {"t": token, "r": USER, "p": "user_notice", "mail": "a@example.com, b@example.com"})
        assert code == 200 and "保存しました" in page
        values = setting.load(setting_copy)
        assert values["notify_user_mail"] == "a@example.com, b@example.com" and values["notify_admin_mail"] == ""
        assert setting.mails("notify_user_mail", values) == ["a@example.com", "b@example.com"]
        code, page = post(url, {"t": token, "r": ADMIN, "p": "admin_notice", "mail": "管理者"})
        assert code == 200 and "保存しませんでした" in page and setting.load(setting_copy)["notify_admin_mail"] == ""
        assert "保存しました" in post(url, {"t": token, "r": ADMIN, "p": "admin_notice", "mail": "admin@example.com"})[1]
        values = setting.load(setting_copy)
        assert values["notify_admin_mail"] == "admin@example.com" and values["notify_user_mail"] == "a@example.com, b@example.com"
        before = snapshot(setting_copy.parent)
        for form in ({"t": "wrong", "r": ADMIN, "p": "admin_notice", "mail": "x@example.com"},
                     {"t": token, "r": USER, "p": "admin_notice", "mail": "x@example.com"},
                     {"t": token, "r": USER, "p": "home", "mail": "x@example.com"}):
            assert post(url, form)[0] == 404
        assert snapshot(setting_copy.parent) == before
    finally:
        server.shutdown()
        server.server_close()


def test_T_U70_alerts_only_for_the_role(tmp_path):
    t, dead = tmp_path / "transcripts", "2026-12-14T10:00:00"
    for name, code, who in ((ODD, "U202", "ユーザー"), ("b録音", "S302", "システム管理者"), ("c録音", "A101", None), ("d録音", "S301", "システム管理者")):
        error = {"code": code, "message": f"{code}の理由", **({"notify": who} if who else {})}
        write_json(t / name / f"{name}.status.json", {"runs": [run([step("① 文字起こし", "失敗", **error)], error=error)]})
    write_json(t / "e録音" / "e録音.status.json", {"runs": [run([step("① 文字起こし", "処理中")], end=None)]})  # R101
    write_json(t / "f録音" / "f録音.status.json", {"runs": [run([step("① 文字起こし", "処理中")], end=None)]})  # 一括実行が止まったあとに、工程が U101 で失敗
    write_json(t / "f録音" / "f録音.step.json", {"end": dead, "code": "U101", "message": "ない", "notify": "ユーザー"})
    write_json(t / run_status.QUEUE_FILE, {"items": [{"path": "input/d録音.m4a", "model": "", "only4": False, "added": dead}]})
    server, url = app.make_server(app.Places(archive=tmp_path / "なし", transcripts=t, minutes=tmp_path / "なし"))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        before, at = snapshot(tmp_path), url.replace("/?", "/alerts?")
        for role, name, code, again in ((USER, ODD, "U202", "直してから再開"), (ADMIN, "b録音", "S302", "直してから再開")):
            item, *others = json.loads(get(f"{at}&r={role}")[1])
            assert [i["録音"] for i in others] == (["f録音"] if role == USER else [])
            assert item == {"id": f"{name} 2026-12-14T09:00:00", "録音": name, "理由": f"{code}の理由（{code}）", "再開のしかた": again}
        assert get(f"{at}&r=x")[1] == get(f"{at}&r={USER}")[1]  # 知らない役割は、画面と同じくユーザーとして扱う
        base = at.partition("?")[0]
        assert get(base)[0] == 404 and get(base + "?t=wrong&r=user")[0] == 404
        for s in SCREENS:
            page = get(f"{url}&r={s['役割']}&p={s['id']}")[1]
            assert page.count("<dialog id=alerts") == 1 and f"&amp;r={s['役割']}'" in page and f"{app.ALERT_TO[s['役割']]}が直すエラー" in page
        assert snapshot(tmp_path) == before
        broken = tmp_path / "broken.xlsx"
        broken.write_bytes(b"PK")
        assert app.alert_every(app.Places(setting=broken)) == 30  # 設定の Excel が壊れていても、画面は開ける
    finally:
        server.shutdown()
        server.server_close()


def test_T_U72_notice_screen_explains_and_sends_a_test(setting_copy, tmp_path, monkeypatch):
    word, sent = "secret-word-in-this-pc", []
    monkeypatch.setattr(setting, "ROOT", tmp_path)
    for key in notice_mail.GMAIL_KEYS:
        monkeypatch.delenv(key, raising=False)
    server, url = app.make_server(app.Places(archive=tmp_path / "なし", setting=setting_copy, logs=tmp_path / "logs"))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        form = {"t": url.partition("t=")[2], "r": ADMIN, "p": "admin_notice"}
        test = form | {"op": "test"}
        page = post(url, test)[1]
        assert "まだ登録されていません" in page and "GMAIL_APP_PASSWORD" in page and "送れませんでした：宛先がありません" in page and "（S501）" in page
        post(url, form | {"mail": "admin@example.com"})
        before = setting_copy.read_bytes()
        assert "送れませんでした：送る側の Gmail が登録されていません" in post(url, test)[1]
        (tmp_path / ".env").write_text(f"GMAIL_ADDRESS=a\nGMAIL_APP_PASSWORD={word}\n", encoding="utf-8")
        monkeypatch.setitem(notice_mail.SENDERS, "Gmail", lambda m, timeout: sent.append(m["To"]))
        page = post(url, test)[1]
        assert "テストのメールを送りました" in page and sent == ["admin@example.com"] and word not in page
        assert "登録されています" in page and "最後に送った結果" in page and setting_copy.read_bytes() == before
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def stored(tmp_path):
    """会議体2つ（会議あり・なし）と「その他」の会議、決定台帳のある保管場所。"""
    root = tmp_path / "MeetingMinutesFiles"
    shutil.copytree(ROOT / "MeetingMinutesFiles" / archive.TEMPLATE, root / archive.TEMPLATE)
    archive.create_body(root, "週次&定例", "テスト", 目的="<i>進み具合</i>の共有", 頻度="週次")
    archive.create_body(root, "月次の報告会", "テスト", 頻度="月次")
    a = add_meeting(root, "週次&定例", "20261201_定例")
    b = add_meeting(root, "週次&定例", "20261208_定例")
    add_meeting(root, archive.OTHER, "20261205_打ち合わせ")
    line = dict.fromkeys(archive.DECISION_COLUMNS, "")
    archive.write_csv(a / archive.DECISIONS_FILE, archive.DECISION_COLUMNS, [
        line | {"番号": "D-0001", "種類": "決定事項", "内容": "資料は<b>前日</b>に共有", "状態": "置き換え済み", "置き換えた先の番号": "D-0002"},
        line | {"番号": "T-0001", "種類": "TODO", "内容": "進捗表を作る", "状態": "有効", "担当": "P003"}])
    archive.write_csv(b / archive.DECISIONS_FILE, archive.DECISION_COLUMNS, [
        line | {"番号": "D-0002", "種類": "決定事項", "内容": "資料は2日前に共有", "状態": "有効"},
        line | {"番号": "R-0001", "種類": "残論点", "内容": "会場をどうするか", "状態": "保留"}])
    archive.rebuild(root)
    return root


def test_T_U75_template_screen(stored, tmp_path, inbox, monkeypatch, capsys):
    from make_docx import TEMPLATE

    name = "取引先&用"
    private = tmp_path / "private"
    server, url = app.make_server(app.Places(archive=stored, private=private, input=inbox, transcripts=tmp_path / "t", minutes=tmp_path / "m"))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    base, token = url.partition("?")[0], url.partition("t=")[2]
    screen = f"{url}&r={ADMIN}&p=templates"

    def send(body: bytes = TEMPLATE.read_bytes(), **q) -> tuple[int, str]:
        query = urllib.parse.urlencode({"t": token, "r": ADMIN, "name": name} | q)
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{base}template?{query}", data=body)) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def form(**kw) -> str:
        return post(url, {"t": token, "r": ADMIN, "p": "templates", **kw})[1]

    try:
        assert "登録したテンプレートはありません" in get(screen)[1]
        assert send(b"x", t="wrong")[0] == send(b"x", r=USER)[0] == 404 and not private.exists()
        code, text = send(b"not a word file")
        assert code == 400 and "登録しませんでした" in text and "U307" in text and not private.exists()
        assert send()[0] == 200 and send()[0] == 400 and send(replace="1")[0] == 200
        page = get(f"{screen}&done={urllib.parse.quote(name)}")[1]
        assert "取引先&amp;用" in page and "取引先&用" not in page and "を登録しました" in page and "差し替える" in page
        file = f"{base}template?" + urllib.parse.urlencode({"t": token, "r": ADMIN, "name": name})
        with urllib.request.urlopen(file) as r:
            assert r.read() == word_templates.file_of(name, private).read_bytes()
        assert [get(file.replace(*w))[0] for w in (("name=", "name=x"), ("r=admin", "r=user"), (token, "x"))] == [404] * 3
        with urllib.request.urlopen(f"{base}template?t={token}&r=admin&name=") as r:
            assert r.read() == TEMPLATE.read_bytes()
        assert "で作ります" in form(op="choose", group="週次&定例", name=name)
        assert "が使っています" in form(op="stop", name=name)
        monkeypatch.setattr(word_templates, "ARCHIVE", stored)
        monkeypatch.setattr(word_templates, "PRIVATE", private)
        monkeypatch.setattr(sys, "argv", ["word_templates.py", "list"])
        word_templates.main()
        row = capsys.readouterr().out.strip("\n").split("\t")
        assert row[:3] == [name, "使用中", "週次&定例"] and all(html.escape(c) in get(screen)[1] for c in row)
        form(op="choose", group="週次&定例", name="")
        assert "使わないにしました" in form(op="stop", name=name) and "使わない状態です" in form(op="choose", group="週次&定例", name=name)
        assert post(url, {"t": token, "r": USER, "p": "templates", "op": "resume", "name": name})[0] == 404
        page = get(f"{url}&p=new_meeting&f=" + urllib.parse.quote("20261210_定例.m4a"))[1]
        assert "<option value='週次&amp;定例'>" in page and "<option value='その他'>" not in page
        post(url, {"t": token, "r": USER, "p": "new_meeting", "op": "info", "f": "20261210_定例.m4a", "会議体": "勉強会（任意参加）"})
        assert new_meeting.read_info(inbox / "20261210_定例.m4a")["会議体"] == "勉強会（任意参加）"
    finally:
        server.shutdown()
        server.server_close()


def test_T_U20_bodies_screen_and_command(stored, monkeypatch, capsys):
    before = snapshot(stored)
    rows = {r["会議体"]: r for r in archive.body_list(stored)}
    assert (rows["週次&定例"]["目的"], rows["週次&定例"]["会議の数"], rows["週次&定例"]["最後の会議"]) == ("<i>進み具合</i>の共有", "2", "20261208")
    assert rows["月次の報告会"]["会議の数"] == "0" and rows[archive.OTHER]["会議の数"] == "1"
    view = app.View("tok", USER, "bodies")
    page = app.bodies_page(app.Places(archive=stored), view)
    assert all(app.esc(name) in page for name in rows) and "name=body" in page and "name='meeting'" in page
    picked = app.bodies_page(app.Places(archive=stored), app.View("tok", USER, "bodies", query={"b": "週次&定例"}))
    assert "20261208_定例" in picked and "20261205_打ち合わせ" not in picked.split("の会議</h2>")[1].split("<h2>")[0]
    monkeypatch.setattr(archive, "ARCHIVE", stored)
    monkeypatch.setattr(sys, "argv", ["archive.py", "bodies"])
    archive.main()
    out = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert out == [[r[c] for c in archive.BODY_COLUMNS] for r in archive.body_list(stored)]
    assert snapshot(stored) == before
    assert "保管場所がありません" in app.bodies_page(app.Places(archive=stored.parent / "ない"), view)


def test_T_U21_create_body_and_move_meeting_from_screen(stored, monkeypatch):
    server, url = app.make_server(app.Places(archive=stored))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        token = url.partition("t=")[2]
        base = {"t": token, "r": USER, "p": "bodies"}
        code, page = post(url, base | {"op": "create", "body": "新しい会議体", "purpose": "試し", "frequency": "隔週"})
        assert code == 200 and "作りました" in page
        assert archive.body_definition(stored, "新しい会議体")["目的"] == "試し"
        assert (stored / "新しい会議体" / archive.BODY_FILE).exists()
        meeting = "週次&定例/20261201_定例"
        files = archive.count_files(stored / meeting)
        code, page = post(url, base | {"op": "move", "meeting": meeting, "to": "新しい会議体"})
        assert code == 200 and "移しました" in page
        moved = stored / "新しい会議体" / "20261201_定例"
        assert not (stored / meeting).exists() and archive.count_files(moved) == files
        assert archive.read_json(moved / archive.INFO_FILE)["会議体"] == "新しい会議体"
        assert any(r["会議体"] == "新しい会議体" for r in archive.read_csv(stored / archive.INDEX_CSV))
        before = snapshot(stored)
        for form, code_ in ((base | {"op": "create", "body": "新しい会議体"}, "U303"), (base | {"op": "create", "body": "a/b"}, "U303"),
                            (base | {"op": "create", "body": archive.OTHER}, "U303"), (base | {"op": "move", "meeting": "../x", "to": "月次の報告会"}, "U303")):
            code, page = post(url, form)
            assert code == 200 and "保存しませんでした" in page and f"（{code_}）" in page
        monkeypatch.setattr(archive, "synced", lambda _: True)
        code, page = post(url, base | {"op": "move", "meeting": "週次&定例/20261208_定例", "to": "月次の報告会"})
        assert "（S401）" in page
        assert post(url, base | {"t": "wrong", "op": "create", "body": "x"})[0] == 404
        assert snapshot(stored) == before
    finally:
        server.shutdown()
        server.server_close()


def test_T_U22_decisions_screen_and_command(stored, monkeypatch, capsys):
    before = snapshot(stored)
    places = app.Places(archive=stored)

    def shown(**query) -> str:
        return app.decisions_page(places, app.View("tok", USER, "decisions", query=query))

    page = shown()
    assert "進捗表を作る" in page and "資料は2日前に共有" in page and "会場をどうするか" not in page and "前日" not in page
    assert "有効なTODO" in page and "有効な決定事項" in page
    assert "会場をどうするか" in shown(status="") and "前日" in shown(status="")
    assert "進捗表を作る" not in shown(kind="決定事項") and "資料は2日前に共有" in shown(kind="決定事項")
    assert "進捗表" not in shown(body="月次の報告会")
    server, url = app.make_server(places)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        assert "会場をどうするか" in get(f"{url}&r={USER}&p=decisions&status=")[1]  # 画面の「すべて」は空の値で送られる
        assert "会場をどうするか" not in get(f"{url}&r={USER}&p=decisions")[1]
    finally:
        server.shutdown()
        server.server_close()
    every = archive.decision_list(stored)
    assert [r["番号"] for r in every] == [r["番号"] for r in archive.read_csv(stored / archive.ALL_DECISIONS)]
    monkeypatch.setattr(archive, "ARCHIVE", stored)
    monkeypatch.setattr(sys, "argv", ["archive.py", "decisions", "--status", "有効"])
    archive.main()
    out = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert [line[1] for line in out] == ["T-0001", "D-0002"]
    assert out == [[r.get(c, "") for c in archive.DECISION_VIEW_COLUMNS] for r in archive.decision_list(stored, status="有効")]
    assert snapshot(stored) == before
    assert "当てはまる行はありません" in app.decisions_page(app.Places(archive=stored.parent / "ない"), app.View(screen_id="decisions"))


def test_T_U23_bodies_and_decisions_escape_text(stored):
    places = app.Places(archive=stored)
    for page in (app.bodies_page(places, app.View("tok", USER, "bodies", query={"b": "週次&定例"})),
                 app.decisions_page(places, app.View("tok", USER, "decisions", query={"status": ""}))):
        assert "<b>前日" not in page and "<i>進み" not in page
    page = app.bodies_page(places, app.View("tok", USER, "bodies"))
    assert "週次&amp;定例" in page and "&lt;i&gt;進み具合&lt;/i&gt;" in page


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    """input/ に録音（中身は偽物）とテキストと会議情報を置いた一時フォルダ。録音の長さは10分とみなす。"""
    folder = tmp_path / "input"
    folder.mkdir()
    (folder / "20261210_定例.m4a").write_bytes(bytes(range(256)) * 40)
    (folder / "20261211_打合せ.vtt").write_text("WEBVTT\n", encoding="utf-8")
    (folder / "メモ.pdf").write_bytes(b"x")
    info = meeting_info.template(folder / "20261210_定例.m4a", ["P001", "P002"], "A", meeting_info.parse("[話者対応表]\nSPEAKER_00: P001\n"))
    meeting_info.info_path(folder / "20261210_定例.m4a").write_text(info, encoding="utf-8")
    monkeypatch.setattr(new_meeting, "audio_seconds", lambda p: 600.0 if p.suffix == ".m4a" else None)
    return folder


def put(url: str, name: str, data: bytes, token: str) -> tuple[int, str]:
    req = urllib.request.Request(f"{url.partition('?')[0]}upload?{urllib.parse.urlencode({'t': token, 'name': name})}", data=data)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


@pytest.fixture
def inbox_server(inbox, tmp_path):
    places = app.Places(archive=tmp_path / "なし", transcripts=tmp_path / "transcripts", minutes=tmp_path / "minutes", input=inbox, logs=tmp_path / "logs")
    server, url = app.make_server(places)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield url, url.partition("t=")[2], places
    server.shutdown()
    server.server_close()


def test_T_U25_new_meeting_list_and_upload(inbox_server, inbox, monkeypatch, capsys):
    url, token, places = inbox_server
    names = [r["ファイル"] for r in new_meeting.inputs(inbox, places.transcripts)]
    assert names == ["20261210_定例.m4a", "20261211_打合せ.vtt"]
    page = get(f"{url}&p=new_meeting")[1]
    assert all(n in page for n in names) and "会議情報.txt" not in page and "メモ.pdf" not in page
    monkeypatch.setattr(new_meeting, "INPUT", inbox)
    monkeypatch.setattr(sys, "argv", ["new_meeting.py", "list"])
    monkeypatch.setattr(new_meeting, "TRANSCRIPTS", places.transcripts)
    new_meeting.main()
    assert [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()] == names
    data = bytes(range(256)) * 9000
    assert put(url, "20261212_新しい会議.m4a", data, token) == (200, "20261212_新しい会議.m4a")
    assert (inbox / "20261212_新しい会議.m4a").read_bytes() == data
    before = snapshot(inbox)
    code, text = put(url, "20261212_新しい会議.m4a", b"other", token)
    assert code == 400 and "同じ名前" in text
    assert put(url, "資料.pdf", b"x", token)[0] == 400 and put(url, "../外.m4a", b"x", token)[0] == 400
    assert put(url, "x.m4a", b"x", "wrong")[0] == 404
    assert snapshot(inbox) == before and not list(inbox.glob(".*.part"))


def test_T_U26_new_meeting_saves_meeting_info(inbox_server, inbox):
    url, token, _ = inbox_server
    f = "20261210_定例.m4a"
    page = get(f"{url}&p=new_meeting&f={urllib.parse.quote(f)}")[1]
    assert "id=kinddesc" in page and "種類ごとの説明" in page
    assert all(app.esc(patterns.DEFINITIONS[c]) in page and patterns.DEFINITIONS[c] in page.split("<script>(()=>{const d=")[1] for c in patterns.PATTERNS)
    base = {"t": token, "r": USER, "p": "new_meeting", "op": "info", "f": f}
    code, page = post(url, base | {"会議名": "週次の定例", "参加者": "P001、P003", "会議の種類": "A 定例会型", "話者分離": "しない"})
    assert code == 200 and "会議情報を保存しました" in page
    info = new_meeting.read_info(inbox / f)
    assert (info["会議名"], info["参加者"], info["会議の種類"], info["話者分離"]) == ("週次の定例", ["P001", "P003"], "A 定例会型", "しない")
    assert info["記録者"] == "A" and info["話者対応表"] == {"SPEAKER_00": "P001"}
    before = snapshot(inbox)
    for wrong, code_ in (({"会議の種類": "Z 不明型"}, "U205"), ({"会議の開始位置": "4分"}, "U202")):
        page = post(url, base | wrong)[1]
        assert "保存しませんでした" in page and f"（{code_}）" in page
    assert snapshot(inbox) == before


def test_T_U27_new_meeting_starts_one_pipeline(inbox_server, inbox, monkeypatch):
    url, token, places = inbox_server
    started = []
    monkeypatch.setattr(new_meeting.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or types.SimpleNamespace(pid=4321))
    monkeypatch.setattr(new_meeting, "pc_load", lambda: (0.5, 99.0))
    page = get(f"{url}&p=new_meeting&f={urllib.parse.quote('20261210_定例.m4a')}")[1]
    assert "見込み" in page and "① 文字起こし 約" in page and "name='model'" in page
    base = {"t": token, "r": USER, "p": "new_meeting", "op": "run", "scope": "until3"}
    page = post(url, base | {"f": "20261211_打合せ.vtt"})[1]
    assert "（U201）" in page and not started
    page = post(url, base | {"f": "20261210_定例.m4a"})[1]
    assert "始めました" in page and "pipeline.log" in page
    assert (places.logs / "20261210_定例.pipeline.log").read_bytes().startswith(b"\xef\xbb\xbf")  # PowerShell で読める
    assert len(started) == 1 and started[0][-2:] == [str(ROOT / "src" / "run_pipeline.py"), str(inbox / "20261210_定例.m4a")]
    assert "いま始めたところです" in post(url, base | {"f": "20261210_定例.m4a"})[1] and len(started) == 1  # 二度押し
    write_json(places.transcripts / "b" / "b.status.json", {"runs": [run([step("① 文字起こし", "処理中")], run_status.process_id(), end=None)]})
    (places.logs / ".last_start").unlink()  # 二度押しの30秒の待ちを飛ばす
    page = post(url, base | {"f": "20261210_定例.m4a"})[1]
    assert "①〜③を順番待ちの1番目に入れました" in page and "R103" not in page
    assert started[1:] == [[sys.executable, str(ROOT / "src" / "new_meeting.py"), "run-queue"]]  # 起動したのは見張りだけ


def test_T_U28_audio_range_screen_and_media(inbox_server, inbox):
    url, token, _ = inbox_server
    f = "20261210_定例.m4a"
    page = get(f"{url}&p=audio_range&f={urllib.parse.quote(f)}")[1]
    assert "<audio id=au" in page and "<canvas id=wave" in page and "name=start" in page
    base = {"t": token, "r": USER, "p": "audio_range", "op": "range", "f": f}
    assert "保存しました" in post(url, base | {"start": "1:30", "end": "9:00"})[1]
    info = new_meeting.read_info(inbox / f)
    assert (info["会議の開始位置"], info["会議の終了位置"], info["話者対応表"]) == ("1:30", "9:00", {"SPEAKER_00": "P001"})
    before = snapshot(inbox)
    for wrong, code_ in (({"start": "5:00", "end": "2:00"}, "U203"), ({"start": "0:00", "end": "20:00"}, "U203"), ({"start": "1分"}, "U202")):
        assert f"（{code_}）" in post(url, base | {"start": "", "end": ""} | wrong)[1]
    assert snapshot(inbox) == before
    media = f"{url.partition('?')[0]}media?{urllib.parse.urlencode({'t': token, 'f': f})}"
    whole = (inbox / f).read_bytes()
    with urllib.request.urlopen(media) as r:
        assert r.status == 200 and r.read() == whole
    with urllib.request.urlopen(urllib.request.Request(media, headers={"Range": "bytes=100-199"})) as r:
        assert r.status == 206 and r.read() == whole[100:200] and r.headers["Content-Range"] == f"bytes 100-199/{len(whole)}"
    with urllib.request.urlopen(urllib.request.Request(media, headers={"Range": "bytes=-50"})) as r:  # 最後の50バイト
        assert r.status == 206 and r.read() == whole[-50:]
    try:
        urllib.request.urlopen(urllib.request.Request(media, headers={"Range": f"bytes={len(whole)}-"}))
        raise AssertionError("範囲外の指定に答えた")
    except urllib.error.HTTPError as e:
        assert e.code == 416
    for bad in ({"t": token, "f": "20261211_打合せ.vtt"}, {"t": token, "f": "../x.m4a"}, {"t": "wrong", "f": f}, {"f": f}):
        assert get(f"{url.partition('?')[0]}media?{urllib.parse.urlencode(bad)}")[0] == 404


def test_T_U29_home_explains_and_links_every_screen(archive_root):
    for role in ROLES:
        page = app.home(app.Places(archive=archive_root), app.View("tok", role, "home"))
        assert all(w in page for w in ("目的", "位置づけ", "使い方", "議事録の叩き"))
        whole = app.render(app.Places(archive=archive_root), "tok", role, "home")
        assert "<div class=brand>議事録叩き作成ツール</div>" in whole and "｜議事録叩き作成ツール</title>" in whole
        own = [s for s in SCREENS if s["役割"] == role and s["id"] != "home"]
        assert all(f"p={s['id']}" in page and app.esc(s["名前"]) in page for s in own)
        assert not any(f"p={s['id']}&" in page or f"p={s['id']}'" in page for s in SCREENS if s["役割"] != role)


def test_T_U31_minutes_button_runs_claude_code_with_chosen_model(inbox_server, inbox, monkeypatch):
    url, token, places = inbox_server
    started = []

    class Proc:
        pid = 4321

    monkeypatch.setattr(new_meeting.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or Proc())
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    base = {"t": token, "r": USER, "p": "new_meeting", "op": "run", "scope": "only4", "f": "20261210_定例.m4a", "model": "sonnet"}
    record = places.transcripts / "20261210_定例" / "20261210_定例.status.json"
    assert "（A102）" in post(url, base)[1] and not started  # ①〜③がまだ
    write_json(record, {"runs": [run([step("① 文字起こし", "済"), step("③ 抜けの補完", "失敗")], error={"code": "A101", "message": "x"})]})
    assert "（A102）" in post(url, base)[1] and not started  # ③が失敗している
    write_json(record, {"runs": [run([step("① 文字起こし", "済")], error={"code": "A101", "message": "仕上げで失敗"})]})
    assert "（A102）" in post(url, base)[1] and not started  # 工程は済でも、①〜③の実行がエラー
    write_json(record, {"runs": [run([step("① 文字起こし", "済")]), run([], error={"code": "U202", "message": "x"})]})
    assert "（A102）" in post(url, base)[1] and not started  # そのあと、工程を始める前に失敗した
    record.write_text("{壊れている", encoding="utf-8")
    assert "処理の記録を読めません" in post(url, base)[1] and not started
    write_json(record, {"runs": [run([step("① 文字起こし", "済")])]})  # ④待ち
    assert "（S103）" in post(url, base | {"model": "ないモデル"})[1] and not started
    page = post(url, base)[1]
    assert "④を始めました" in page and len(started) == 1
    assert started[0] == [sys.executable, str(ROOT / "src" / "new_meeting.py"), "run-minutes", "20261210_定例.m4a", "sonnet"]  # ④の入口（REQ-R22）
    cmd = new_meeting.claude_command(inbox / "20261210_定例.m4a", "sonnet")  # 入口が起動する Claude Code
    assert cmd[0] == "/usr/local/bin/claude" and cmd[cmd.index("--model") + 1] == "sonnet" and "20261210_定例 の議事録を作って（議事録作成スキル）" in cmd[2]  # REQ-U14：スキルで作る
    assert "--allowedTools" in cmd and "--permission-mode" in cmd
    write_json(new_meeting.job_path(inbox / "20261210_定例.m4a", places.transcripts), {"model": "sonnet", "start": "x", "log": "x", "process": {"pid": 1, "started": 1}})
    monkeypatch.setattr(new_meeting, "alive", lambda *a: True)  # ④の入口が動いている
    assert "（R103）" in post(url, base)[1] and len(started) == 1
    monkeypatch.setattr(new_meeting, "alive", lambda *a: False)
    for minutes_state, error in (("済", None), ("失敗", {"code": "A101", "message": "x"})):  # ④が済んだ・失敗したものも、④だけ作り直せる
        write_json(record, {"runs": [run([step("① 文字起こし", "済")]), run([step("① 文字起こし", "済", reused=True), step("④ 議事録の作成", minutes_state)],
                                                                            error=error) | {"how": "④議事録の作成"}]})
        (places.logs / ".last_start").unlink()  # 二度押しの30秒の待ちを飛ばす
        assert "④を始めました" in post(url, base)[1]
    assert len(started) == 3
    (places.logs / ".last_start").unlink()
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: None)
    assert "（S103）" in post(url, base)[1] and len(started) == 3
    models = [n for n, _ in new_meeting.claude_models()]
    assert "sonnet" in models and all(m in get(f"{url}&p=new_meeting&f={urllib.parse.quote('20261210_定例.m4a')}")[1] for m in models)


DRAFT = "# 週次の定例\n\n【決定事項】\n- 次回は対面で行う(P001)\n- 雑談の行\n"


@pytest.fixture
def drafted(inbox_server):
    """議事録の叩き・Word・根拠の結び付け・文字起こしのある会議（20261210_定例）。"""
    url, token, places = inbox_server
    folder = places.minutes / "20261210_定例"
    (folder / "evidence_log").mkdir(parents=True)
    md = folder / "evidence_log" / "20261210_定例_議事録.md"
    md.write_text(DRAFT, encoding="utf-8")
    (folder / "20261210_定例_議事録.docx").write_bytes(b"PK-word")
    md.with_suffix(".evidence.json").write_text(json.dumps({"links": [{"line": 4, "segments": [2]}]}), encoding="utf-8")
    (places.transcripts / "20261210_定例").mkdir(parents=True)
    (places.transcripts / "20261210_定例" / "20261210_定例.json").write_text(json.dumps([
        {"id": 1, "start": 1.0, "end": 2.0, "text": "おはようございます", "speaker": "P002"},
        {"id": 2, "start": 75.5, "end": 80.0, "text": "次回は対面にしましょう", "speaker": "P001"}], ensure_ascii=False), encoding="utf-8")
    return url, token, places, folder


def test_T_U32_minutes_check_lists_drafts_with_evidence_and_audio(drafted):
    url, token, places, _ = drafted
    page = get(f"{url}&p=minutes")[1]
    assert "20261210_定例" in page and "20261210_定例_議事録.docx" in page and "作成中" not in page.split("<main")[-1][:400]
    page = get(f"{url}&p=minutes&m={urllib.parse.quote('20261210_定例')}")[1]
    assert "<th>会議名</th><td>20261210_定例</td>" in page and "<th>参加者</th><td>P001、P002</td>" in page and "file?" in page
    assert "<details class=mline><summary>- 次回は対面で行う(P001)</summary>" in page
    assert "data-t='75.5'" in page and "00:01:15" in page and "P001：次回は対面にしましょう" in page
    assert "<div class=mline>- 雑談の行</div>" in page and "media?" in page and urllib.parse.quote("20261210_定例.m4a") in page
    with urllib.request.urlopen(f"{url.partition('?')[0]}file?{urllib.parse.urlencode({'t': token, 'm': '20261210_定例'})}") as r:
        assert r.read() == b"PK-word" and "attachment" in r.headers["Content-Disposition"]
    before = snapshot(places.minutes)
    for bad in ("ない会議", "../minutes", ".."):
        assert "（U101）" in get(f"{url}&p=minutes&m={urllib.parse.quote(bad)}")[1]
        assert get(f"{url.partition('?')[0]}file?{urllib.parse.urlencode({'t': token, 'm': bad})}")[0] == 404
    assert get(f"{url.partition('?')[0]}file?{urllib.parse.urlencode({'m': '20261210_定例'})}")[0] == 404
    assert snapshot(places.minutes) == before


def test_T_U33_minutes_check_saves_draft_and_keeps_old(drafted):
    url, token, _, folder = drafted
    base = {"t": token, "r": USER, "p": "minutes", "op": "save", "m": "20261210_定例", "k": "m"}
    page = post(url, base | {"text": DRAFT + "- 足した行\r\n"})[1]
    assert "叩きを保存しました" in page and "足した行" in page  # 保存の後も同じ叩きを開いている
    md = folder / "evidence_log" / "20261210_定例_議事録.md"
    assert md.read_text(encoding="utf-8") == DRAFT + "- 足した行\n"
    assert [p.read_text(encoding="utf-8") for p in (folder / "evidence_log" / "old").iterdir()] == [DRAFT]
    before = snapshot(folder)
    assert "（U101）" in post(url, base | {"text": "  "})[1] and snapshot(folder) == before


def test_T_U67_typed_text_is_kept_apart_from_the_draft(drafted, monkeypatch):
    url, token, places, folder = drafted
    name, evidence = "20261210_定例", folder / "evidence_log"
    page_url, typed = f"{url}&p=minutes&m={urllib.parse.quote(name)}", minutes_check.typed_of(folder)
    def opened() -> str:
        return re.search(r"data-stamp=(\w+)", get(page_url)[1])[1]

    stamp = opened()
    before = snapshot(folder)

    def send(text: str, **changes) -> tuple[int, str]:
        nonlocal stamp
        data = urllib.parse.urlencode({"t": token, "m": name, "stamp": stamp, "text": text} | changes).encode()
        try:
            with urllib.request.urlopen(url.partition("?")[0] + "draft", data=data) as r:
                answer = json.loads(r.read())
                stamp = answer["stamp"]
                return r.status, answer["message"]
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    assert send("x", t="wrong")[0] == 404 and send("x", m="../minutes")[0] == 409
    assert send("x", stamp="古い印")[0] == 409 and snapshot(folder) == before
    code, message = send(DRAFT + "- 途中\r\n")
    assert code == 200 and message.startswith("下書きを自動で保存しました")
    assert typed.read_text(encoding="utf-8") == DRAFT + "- 途中\n"
    typed_only = {k: v for k, v in snapshot(folder).items() if not str(k).endswith(typed.name)}
    assert typed_only == before  # 叩きと Word は変わらない
    page = get(page_url)[1]
    assert "まだ叩きに保存していない下書き" in page and "- 途中\n</textarea>" in page
    assert "<div class=mline>- 途中</div>" not in page  # 根拠の欄は、保存した叩きのまま
    base = {"t": token, "r": USER, "p": "minutes", "m": name, "k": "m"}
    page = post(url, base | {"op": "save", "text": DRAFT + "- 途中\n"})[1]
    assert not typed.exists() and "保存していない下書き" not in page
    assert send(DRAFT + "- 遅れて届いた文")[0] == 409 and not typed.exists()
    stamp = opened()
    send("やめる文")
    page = post(url, base | {"op": "discard"})[1]
    assert "下書きをやめました" in page and "やめる文</textarea>" not in page and not typed.exists()
    assert [p.read_text(encoding="utf-8") for p in (evidence / "old").glob("*.txt")] == ["やめる文"]
    assert send("遅れて届いた文")[0] == 409 and not typed.exists()
    stamp = opened()
    send("古くなる下書き")
    draft = evidence / f"{name}_議事録.md"
    os.utime(typed, (1, 1))  # ④の作り直しで、叩きの方が新しくなった
    page = get(page_url)[1]
    assert "保存していない下書き" not in page and "古くなる下書き</textarea>" not in page and f">{typed.name}</a>" in page
    stamp = opened()
    send("新しい下書き")
    assert typed.read_text(encoding="utf-8") == "新しい下書き" and draft.read_text(encoding="utf-8") == DRAFT + "- 途中\n"
    assert "古くなる下書き" in [p.read_text(encoding="utf-8") for p in (evidence / "old").iterdir()]
    other = stamp  # 2つ目の画面を、同じ時に開いた
    send("先の画面で続けた文")
    assert send("後の画面の文", stamp=other)[0] == 409 and typed.read_text(encoding="utf-8") == "先の画面で続けた文"

    def locked(*_):
        raise PermissionError("使用中")

    with monkeypatch.context() as m:
        m.setattr(minutes_check, "replace_text", locked)
        assert send("書けない")[0] == 503
    with monkeypatch.context() as m:
        m.setattr(minutes_check, "patiently", locked)
        assert "（U305）" in post(url, base | {"op": "discard"})[1]
        assert "叩きを保存しました" in post(url, base | {"op": "save", "text": "保存する文"})[1]
    assert draft.read_text(encoding="utf-8") == "保存する文"


def test_T_U68_earlier_versions_can_be_compared_and_restored(drafted, monkeypatch, capsys):
    url, token, places, folder = drafted
    name, old = "20261210_定例", folder / "evidence_log" / "old"
    draft, first = folder / "evidence_log" / f"{name}_議事録.md", f"{name}_議事録.md"
    base = {"t": token, "r": USER, "p": "minutes", "m": name, "k": "m"}
    page_url = f"{url}&p=minutes&m={urllib.parse.quote(name)}"
    assert "前の版はまだありません" in get(page_url)[1]
    post(url, base | {"op": "save", "text": DRAFT.replace("雑談の行", "<b>直した行")})
    (old / f"{name}_議事録.check.md").write_text("点検の結果", encoding="utf-8")
    (old / "ほかの会議_議事録.md").write_text("ほか", encoding="utf-8")
    assert [v["版"] for v in minutes_check.versions(folder)] == [first]
    page = get(f"{page_url}&v={urllib.parse.quote(first)}")[1]
    assert "- - &lt;b&gt;直した行</div>" in page and "+ - 雑談の行</div>" in page and "この版に戻す" in page
    before = snapshot(folder)
    for bad in ("ほかの会議_議事録.md", f"../{first}", ""):
        assert "（U101）" in post(url, base | {"op": "restore", "v": bad})[1]
        assert "この版に戻す" not in get(f"{page_url}&v={urllib.parse.quote(bad)}")[1]
    assert snapshot(folder) == before
    word = (folder / f"{name}_議事録.docx").read_bytes()
    page = post(url, base | {"op": "restore", "v": first, "k": "m,v"})[1]
    assert "前の版に戻しました" in page and "今の叩きと同じです" in page
    assert draft.read_text(encoding="utf-8") == DRAFT and (folder / f"{name}_議事録.docx").read_bytes() == word
    texts = {p.name: p.read_text(encoding="utf-8") for p in old.iterdir()}
    assert texts[first] == DRAFT and DRAFT.replace("雑談の行", "<b>直した行") in texts.values()  # 戻す前の叩きも残る
    second = next(v["版"] for v in minutes_check.versions(folder) if v["版"] != first)
    monkeypatch.setattr(minutes_check, "MINUTES", places.minutes)
    monkeypatch.setattr(sys, "argv", ["minutes_check.py", "versions", name])
    minutes_check.main()
    assert {line.split("\t")[0] for line in capsys.readouterr().out.splitlines()} == {first, second}
    monkeypatch.setattr(sys, "argv", ["minutes_check.py", "restore", name, second])
    minutes_check.main()
    assert "<b>直した行" in draft.read_text(encoding="utf-8")


def test_T_U34_minutes_check_remakes_and_opens_word(drafted, monkeypatch):
    url, token, places, folder = drafted
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        (folder / "20261210_定例_議事録_Ver2.0.docx").write_bytes(b"PK-new")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(minutes_check.subprocess, "run", fake_run)
    base = {"t": token, "r": USER, "p": "minutes", "m": "20261210_定例", "k": "m"}
    info = meeting_info.info_path(places.input / "20261210_定例.m4a")
    info.write_text(info.read_text(encoding="utf-8").replace("会議の種類: ", "会議の種類: F、A"), encoding="utf-8")
    page = post(url, base | {"op": "docx"})[1]
    assert "Word を出し直しました" in page and len(calls) == 1
    assert calls[0][-3:] == [str(folder / "evidence_log" / "20261210_定例_議事録.md"), "--type", "F、A"]
    opened = []
    monkeypatch.setattr(minutes_check.os, "startfile", opened.append, raising=False)
    assert "Word で開きました" in post(url, base | {"op": "open"})[1] and len(opened) == 1 and opened[0].endswith(".docx")
    for word in folder.glob("*.docx"):
        word.rename(folder / f"{word.name}.bak")
    assert "（A102）" in post(url, base | {"op": "open"})[1] and len(opened) == 1


def test_T_U35_audio_range_comes_before_new_meeting_and_takes_uploads(inbox_server, inbox):
    url, token, places = inbox_server
    ids = [s["id"] for s in SCREENS if s["役割"] == USER]
    assert ids.index("audio_range") < ids.index("new_meeting")
    home = app.home(places, app.View(token, USER, "home"))
    assert home.index("p=audio_range") < home.index("p=new_meeting") and home.index("「録音の範囲の編集」で録音を置き") < home.index("「新しい会議」でその録音を選び")
    page = get(f"{url}&p=audio_range")[1]
    assert "<input type=file id=up>" in page and "upload?" in page
    assert put(url, "20261212_朝会.m4a", bytes(range(256)) * 8, token)[0] == 200
    assert "20261212_朝会.m4a" in get(f"{url}&p=audio_range")[1]
    base = {"t": token, "r": USER, "p": "audio_range", "op": "range", "f": "20261212_朝会.m4a"}
    page = post(url, base | {"k": "f", "start": "0:30", "end": "8:00"})[1]
    assert "保存しました" in page and "新しい会議</a>で会議情報を入れて" in page  # 保存の後も同じ録音を開いていて、次の画面へ進める
    page = get(f"{url}&p=new_meeting&f={urllib.parse.quote('20261212_朝会.m4a')}")[1]
    assert "会議の開始位置：0:30" in page and "終了位置：8:00" in page


@pytest.fixture
def ready(tmp_path, inbox, monkeypatch):
    """①〜③が済んだ記録のある録音（20261210_定例）と、偽の Claude Code の置き場所。"""
    t, m = tmp_path / "transcripts", tmp_path / "minutes"
    first = run([step("① 文字起こし", "済", end="2026-12-14T09:30:00", settings={"model": "large-v3"}),
                 step("③ 抜けの補完", "済", end="2026-12-14T09:50:00")])
    write_json(t / "20261210_定例" / "20261210_定例.status.json", {"runs": [first]})
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    return inbox / "20261210_定例.m4a", t, m, first


def test_T_U37_minutes_step_is_recorded(ready, monkeypatch):
    path, t, m, first = ready
    seen = []

    def claude(returncode: int, word: bool):
        class Proc:
            pid = 2**22 + 54321  # 動いていない番号

            def __init__(self, cmd, **kw):
                self.cmd = cmd

            def wait(self):
                seen.append((self.cmd, states(run_status.overview(t, m))["20261210_定例"]["状態"]))
                if word:
                    (m / "20261210_定例").mkdir(parents=True, exist_ok=True)
                    (m / "20261210_定例" / "20261210_定例_議事録.docx").write_bytes(b"PK")
                return returncode
        monkeypatch.setattr(new_meeting.subprocess, "Popen", Proc)

    def last_run() -> dict:
        return json.loads((t / "20261210_定例" / "20261210_定例.status.json").read_text(encoding="utf-8"))["runs"]

    claude(0, True)
    assert new_meeting.run_minutes(path, "sonnet", t, m) is None
    runs = last_run()
    assert len(runs) == 2 and runs[0] == first  # 前の実行は変わらない
    one, three, four = runs[1]["steps"]
    assert one == {**first["steps"][0], "reused": True} and three["reused"] and three["state"] == "済"
    assert four["step"] == "④ 議事録の作成" and four["state"] == "済" and four["settings"] == {"モデル": "sonnet"} and four["start"] and four["end"]
    assert runs[1]["command"] == [] and "error" not in runs[1]
    job = new_meeting.minutes_job(path, t)  # 実行の記録は④の入口が書く
    assert job["model"] == "sonnet" and job["process"] == run_status.process_id() and job["log"] == "20261210_定例.minutes.log"
    assert seen[0][1] == "処理中" and seen[0][0][0] == "/usr/local/bin/claude" and "sonnet" in seen[0][0]
    row = states(run_status.overview(t, m))["20261210_定例"]
    assert row["状態"] == "済" and row["済んだ工程"] == "3 / 3"
    for returncode, word in ((1, False), (0, False)):
        (m / "20261210_定例" / "20261210_定例_議事録.docx").unlink(missing_ok=True)
        claude(returncode, word)
        assert new_meeting.run_minutes(path, "sonnet", t, m)["code"] == "A101"
        last = last_run()[-1]
        assert last["steps"][-1]["state"] == "失敗" and last["steps"][-1]["code"] == last["error"]["code"] == "A101"
        assert [s["step"] for s in last["steps"]] == ["① 文字起こし", "③ 抜けの補完", "④ 議事録の作成"]  # ④は1つだけ
        row = states(run_status.overview(t, m))["20261210_定例"]
        assert row["状態"] == "エラー" and row["工程"] == "④ 議事録の作成"
    claude(0, True)
    assert new_meeting.run_minutes(path, "ないモデル", t, m)["code"] == "S103"  # 始めてから分かった誤りも記録に残す
    assert last_run()[-1]["steps"][-1]["code"] == "S103" and states(run_status.overview(t, m))["20261210_定例"]["状態"] == "エラー"
    stopped = run([step("① 文字起こし", "済", reused=True), step("④ 議事録の作成", "処理中")], end=None) | {"how": "④議事録の作成"}
    write_json(t / "20261210_定例" / "20261210_定例.status.json", {"runs": [first, stopped]})
    row = states(run_status.overview(t, m))["20261210_定例"]
    assert row["状態"] == "止まった" and "R101" in row["理由"]
    monkeypatch.setattr(run_pipeline, "TRANSCRIPTS", t)
    assert run_pipeline.stopped_recordings(setting.load()) == []  # ④は自動の再開の対象にしない
    assert run_status.RunStatus(t / "20261210_定例" / "20261210_定例").interrupted() is None  # ①〜③を始め直しても、続きからにしない
    me = run_status.process_id()
    write_json(t / "20261210_定例" / "20261210_定例.status.json", {"runs": [first, stopped | {"process": me}]})
    assert new_meeting.busy(t) == []  # ④の実行中も、ほかの録音の①〜③は始められる
    assert "（R103）" in str(pytest.raises(ToolError, new_meeting.run_minutes, path, "sonnet", t, m).value)  # 同じ録音の④が動いている
    assert "（R103）" in str(pytest.raises(ToolError, new_meeting.start, path, t).value)  # 同じ録音の①〜③も始めない
    orphan = stopped | {"child": {"pid": 2**22 + 1, "started": 1}}  # 入口だけが止まり、Claude Code は最後まで動いた
    orphan["steps"][-1]["start"] = "2026-12-14T09:55:00"
    write_json(t / "20261210_定例" / "20261210_定例.status.json", {"runs": [first, orphan]})
    word = m / "20261210_定例" / "20261210_定例_議事録.docx"
    word.write_bytes(b"PK")
    assert states(run_status.overview(t, m))["20261210_定例"]["状態"] == "済"  # Word ができていれば済
    os.utime(word, (1, 1))
    assert states(run_status.overview(t, m))["20261210_定例"]["状態"] == "止まった"  # Word が前のものなら止まった
    assert run_status.RunStatus(t / "20261210_定例" / "20261210_定例").pipeline_run() == first  # ①〜③の判断は④の実行を見ない
    write_json(t / "20261210_定例" / "20261210_定例.status.json", {"runs": [first, stopped]})
    assert new_meeting.ready_for_minutes(new_meeting.status_of(path, t))  # 止まった④は、もう一度始められる


def test_T_U38_word_without_minutes_record(ready, tmp_path):
    _, t, m, _ = ready
    text = run([step("テキストの取り込み", "済", end="2026-12-14T09:50:00")])
    write_json(t / "20261211_打合せ" / "20261211_打合せ.status.json", {"runs": [text]})
    after = run_status.datetime.fromisoformat("2026-12-14T09:50:00").timestamp()
    for name in ("20261210_定例", "20261211_打合せ"):
        folder = m / name
        assert states(run_status.overview(t, m))[name]["状態"] == "④待ち"  # Word がない
        folder.mkdir(parents=True)
        (folder / f"~${name}.docx").write_bytes(b"x")
        assert states(run_status.overview(t, m))[name]["状態"] == "④待ち"  # 開いている間のファイルだけ
        old = folder / f"{name}_議事録.docx"
        old.write_bytes(b"PK")
        os.utime(old, (after - 60, after - 60))
        assert states(run_status.overview(t, m))[name]["状態"] == "④待ち"  # ①〜③より前の Word
        os.utime(old, (after + 60, after + 60))
        before = snapshot(tmp_path)
        row = states(run_status.overview(t, m))[name]
        assert row["状態"] == "済" and row["済んだ工程"] == {"20261210_定例": "3 / 3", "20261211_打合せ": "2 / 2"}[name]  # ④も済に数える
        assert snapshot(tmp_path) == before  # ファイルは変わらない


def test_T_U39_one_to_four_runs_pipeline_then_minutes(ready, inbox_server, monkeypatch):
    url, token, places = inbox_server
    started = []

    class Proc:
        pid = 4321

    monkeypatch.setattr(new_meeting.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or Proc())
    base = {"t": token, "r": USER, "p": "new_meeting", "op": "run", "scope": "all", "f": "20261210_定例.m4a", "model": "sonnet"}
    assert "（S103）" in post(url, base | {"model": "ないモデル"})[1] and not started
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: None)
    assert "（S103）" in post(url, base)[1] and not started  # Claude Code がない：①〜③も始めない
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    page = post(url, base)[1]
    assert "①〜④を始めました" in page and "pipeline.log" in page
    assert started == [[sys.executable, str(ROOT / "src" / "new_meeting.py"), "run-all", "20261210_定例.m4a", "sonnet"]]

    path, t, m, _ = ready
    calls = []

    def pipeline(state: str, returncode: int, name: str = "20261210_定例"):
        def fake(cmd, **kw):  # 偽の一括実行：記録を書いて終わる
            calls.append(cmd)
            error = {"code": "A202", "message": "③が合わない"} if state == "失敗" else None
            write_json(t / name / f"{name}.status.json", {"runs": [run([step("① 文字起こし", "済"), step("③ 抜けの補完", state)], error=error)]})
            return subprocess.CompletedProcess(cmd, returncode)
        monkeypatch.setattr(new_meeting.subprocess, "run", fake)

    claude = []

    class Claude:
        pid = 2**22 + 54321

        def __init__(self, cmd, **kw):
            claude.append(cmd)

        def wait(self):
            for name in ("20261210_定例", "20261211_打合せ"):
                (m / name).mkdir(parents=True, exist_ok=True)
                (m / name / f"{name}_議事録.docx").write_bytes(b"PK")
            return 0

    monkeypatch.setattr(new_meeting.subprocess, "Popen", Claude)
    pipeline("済", 0)
    assert new_meeting.run_all(path, "sonnet", t, m, places.logs) is None
    assert calls[-1] == [sys.executable, str(ROOT / "src" / "run_pipeline.py"), str(path), "--then-minutes"]
    assert len(claude) == 2 and claude.pop() == [sys.executable, str(ROOT / "src" / "run_pipeline.py"), "--resume"]  # ④のあとに、止まった録音の再開
    steps = json.loads((t / "20261210_定例" / "20261210_定例.status.json").read_text(encoding="utf-8"))["runs"][-1]["steps"]
    assert [s["step"] for s in steps] == ["① 文字起こし", "③ 抜けの補完", "④ 議事録の作成"] and states(run_status.overview(t, m))["20261210_定例"]["状態"] == "済"
    for state, returncode, code in (("失敗", 1, "A202"), ("処理中", 0, "A101")):
        pipeline(state, returncode)
        with pytest.raises(ToolError) as e:
            new_meeting.run_all(path, "sonnet", t, m, places.logs)
        assert e.value.error_code == code and "④は始めません" in e.value.message and len(claude) == 1  # ④を始めない
    text = path.with_name("20261211_打合せ.vtt")
    pipeline("済", 0, "20261211_打合せ")
    assert new_meeting.run_all(text, "sonnet", t, m, places.logs) is None and len(claude) == 3
    values = setting.DEFAULTS | {"auto_resume": "しない"}
    monkeypatch.setattr(setting, "load", lambda *a: values)
    assert new_meeting.run_all(text, "sonnet", t, m, places.logs) is None and len(claude) == 4  # ④だけ


def test_T_U40_new_meeting_has_one_start_with_scope(ready, inbox_server, archive_root):
    url, _, _ = inbox_server
    path, t, *_ = ready  # 画面も同じ一時フォルダの記録を見る
    record = t / "20261210_定例" / "20261210_定例.status.json"
    kept = record.read_bytes()
    write_json(record, {"runs": [run([step("① 文字起こし", "処理中")], end=None)]})  # ①〜③がまだ
    page = get(f"{url}&p=new_meeting&f={urllib.parse.quote(path.name)}")[1]
    assert page.count("<button>始める</button>") == 1 and "①〜③を始める" not in page and "④議事録を作る" not in page
    assert "value=all checked" in page and "value=until3" in page and "value=only4 disabled" in page
    assert all(n in page for n, _ in new_meeting.claude_models())
    record.write_bytes(kept)  # ④待ち
    page = get(f"{url}&p=new_meeting&f={urllib.parse.quote(path.name)}")[1]
    assert "value=only4>" in page and "value=only4 disabled" not in page
    page = get(f"{url}&p=new_meeting&f={urllib.parse.quote('20261211_打合せ.vtt')}")[1]
    assert "value=only4>" in page  # テキストはいつも選べる
    home = app.home(app.Places(archive=archive_root), app.View())
    assert "「①〜④」のまま「始める」" in home and "①〜③で止める" in home


def test_T_U41_status_screen_starts_minutes_for_waiting(inbox_server, monkeypatch):
    url, token, places = inbox_server
    started = []

    class Proc:
        pid = 4321

    monkeypatch.setattr(new_meeting.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or Proc())
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    tr = places.transcripts
    write_json(tr / "20261210_定例" / "20261210_定例.status.json", {"runs": [run([step("① 文字起こし", "済")])]})  # ④待ち
    write_json(tr / "録音なし" / "録音なし.status.json", {"runs": [run([step("① 文字起こし", "済")])]})  # ④待ちだが元の録音がない
    write_json(tr / "20261211_打合せ" / "20261211_打合せ.status.json",
               {"runs": [run([step("テキストの取り込み", "済", reused=True), step("④ 議事録の作成", "済")])]})  # 済
    write_json(tr / "失敗" / "失敗.status.json", {"runs": [run([step("① 文字起こし", "失敗")], error={"code": "A101", "message": "x"})]})  # エラー
    page = get(f"{url}&p=status")[1]
    assert page.count("<button>④を始める</button>") == 2 and "name=f value='20261210_定例.m4a'" in page and "name=f value='録音なし.m4a'" in page
    assert page.count("<select name='model'>") == 2
    base = {"t": token, "r": USER, "p": "status", "op": "minutes", "f": "20261210_定例.m4a"}
    assert "（S103）" in post(url, base | {"model": "ないモデル"})[1] and not started
    write_json(tr / "b" / "b.status.json", {"runs": [run([step("① 文字起こし", "処理中")], run_status.process_id(), end=None)]})
    page = post(url, base | {"model": "sonnet"})[1]  # ほかの録音の①〜③が処理中でも始まる
    assert "④を始めました" in page and started == [[sys.executable, str(ROOT / "src" / "new_meeting.py"), "run-minutes", "20261210_定例.m4a", "sonnet"]]
    (places.logs / ".last_start").unlink()  # 二度押しの30秒の待ちを飛ばす
    assert "④を始めました" in post(url, base | {"f": "録音なし.m4a", "model": "sonnet"})[1]  # input/ に録音がない行からも始められる
    assert len(started) == 2 and started[1][-2:] == ["録音なし.m4a", "sonnet"]


def test_T_U42_minutes_start_without_the_recording(ready, inbox, monkeypatch):
    path, t, m, first = ready
    name = "定例_確認2.5"  # 別の名前を付けて処理したもの（点を含む）
    record = t / name / f"{name}.status.json"
    write_json(record, {"runs": [first | {"command": [str(path), "--name", name]}]})
    started = []

    class Proc:
        pid = 2**22 + 54321  # 動いていない番号

        def __init__(self, cmd, **kw):
            started.append(cmd)

        def wait(self):
            (m / name).mkdir(parents=True, exist_ok=True)
            (m / name / f"{name}_議事録.docx").write_bytes(b"PK")
            os.utime(m / name / f"{name}_議事録.docx", (new_meeting.time.time() + 5,) * 2)
            return 0

    monkeypatch.setattr(new_meeting.subprocess, "Popen", Proc)
    monkeypatch.setattr(new_meeting, "INPUT", inbox)
    monkeypatch.setattr(new_meeting, "TRANSCRIPTS", t)
    monkeypatch.setattr(new_meeting, "MINUTES", m)
    monkeypatch.setattr(new_meeting, "LOGS", t.parent / "logs")

    for verb in ("minutes", "run-minutes"):  # コマンドと④の入口
        monkeypatch.setattr(sys, "argv", ["new_meeting.py", verb, f"{name}.m4a", "sonnet"])
        new_meeting.main()
    assert started[0][-3:] == ["run-minutes", f"{name}.m4a", "sonnet"]
    prompt = started[1][2]
    assert all(s in prompt for s in (f"{name} の議事録を作って（議事録作成スキル）", f"transcripts/{name}/", "同じ名前の録音はない",
                                     "元のファイルは 20261210_定例.m4a", "input/20261210_定例.会議情報.txt を使う", "【推定】"))
    assert f"input/{name}" not in prompt and states(run_status.overview(t, m))[name]["状態"] == "済"

    missing = new_meeting.find_for_minutes(f"{name}.m4a", inbox, t)
    meeting_info.info_path(path).rename(meeting_info.info_path(missing))  # 同じ名前の会議情報があれば、それを使う
    assert f"input/{name}.会議情報.txt を使う" in new_meeting.minutes_prompt(missing, t)
    meeting_info.info_path(missing).rename(inbox / "別.txt")
    other = t.parent / "別の場所" / "元.m4a"  # input/ の外の録音から処理したもの：隣の会議情報を使う
    other.parent.mkdir()
    meeting_info.info_path(other).write_text("", encoding="utf-8")
    write_json(record, {"runs": [first | {"command": [str(other)]}]})
    assert f"{meeting_info.info_path(other)} を使う" in new_meeting.minutes_prompt(missing, t)
    meeting_info.info_path(other).rename(other)
    assert "会議情報はないので、作らずに" in new_meeting.minutes_prompt(missing, t)
    assert "録音は input/20261210_定例.m4a で" in new_meeting.minutes_prompt(path, t)  # 録音があれば、今までと同じ文

    write_json(record, {"runs": [run([step("① 文字起こし", "失敗")], error={"code": "A101", "message": "x"})]})
    with pytest.raises(ToolError) as e:
        new_meeting.write_minutes(missing, "sonnet", t)
    assert e.value.error_code == "A102" and len(started) == 2
    for bad in ("記録なし.m4a", f"../{name}.m4a", f"{name}.txt", ""):
        with pytest.raises(ToolError) as e:
            new_meeting.find_for_minutes(bad, inbox, t)
        assert e.value.error_code == "U101"


def test_T_U46_status_links_to_minutes_check(tmp_path, monkeypatch, capsys):
    t, m = tmp_path / "transcripts", tmp_path / "minutes"
    me, done3 = run_status.process_id(), [step("① 文字起こし", "済"), step("③ 抜けの補完", "済")]
    records_ = {"済の録音": [run([*done3, step("④ 議事録の作成", "済")])],
                "作り直し中の録音": [run([*done3, step("④ 議事録の作成", "処理中")], me, end=None)],
                "④待ちの録音": [run(done3)], "Wordだけの録音": [run(done3)], ODD: [run([*done3, step("④ 議事録の作成", "済")])]}
    for name, runs in records_.items():
        write_json(t / name / f"{name}.status.json", {"runs": runs})
    for name in ("済の録音", "作り直し中の録音", ODD):
        md = minutes_check.draft_of(m / name)
        md.parent.mkdir(parents=True)
        md.write_text(f"# {name}\n- 決まったこと\n", encoding="utf-8")
    (m / "Wordだけの録音").mkdir()
    (m / "Wordだけの録音" / "Wordだけの録音_議事録.docx").write_bytes(b"PK")
    places, view = app.Places(transcripts=t, minutes=m, input=tmp_path / "input"), app.View("tok", USER, "status")
    before = snapshot(tmp_path)
    page = app.run_status_page(places, view)
    assert "<th>議事録</th>" in page
    rows = re.findall(r"<tr>(.*?)</tr>", page)
    linked = {re.search(r"<td>(.*?)</td>", r).group(1) for r in rows if "議事録の確認で見る" in r}
    assert linked == {"済の録音", "作り直し中の録音", html.escape(ODD)}  # 状態によらず、叩きがあるものだけ
    for name in ("済の録音", html.escape(ODD)):
        row = next(r for r in rows if f"<td>{name}</td>" in r)
        href = html.unescape(re.search(r"<a href='([^']*)'>議事録の確認で見る", row).group(1))
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).items()}
        assert query["t"] == "tok" and query["p"] == "minutes"
        picked = app.minutes_page(places, app.View("tok", USER, "minutes", query={"m": query["m"]}))  # リンクの先
        real = html.unescape(name)
        assert query["m"] == real and f"<h2 id=picked>{app.esc(real)}</h2>" in picked and app.esc(f"# {real}") in picked
    assert ODD not in page
    orig = run_status.overview
    monkeypatch.setattr(run_status, "overview", lambda: orig(t, m))
    monkeypatch.setattr(sys, "argv", ["run_status.py", "--all"])
    run_status.main()
    out = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert {len(line) for line in out} == {len(run_status.OVERVIEW_COLUMNS)}  # コマンドの列は変わらない
    assert snapshot(tmp_path) == before


def test_T_U51_menu_stays_while_page_scrolls(tmp_path):
    empty = app.Places(**{f: tmp_path / f for f in app.Places.__dataclass_fields__ if f != "setting"})
    for role in ROLES:
        for screen in app_screens.screens_of(role):
            page = app.render(empty, "tok", role, screen["id"])
            assert f"<h1>{screen['名前']}</h1>" in page
            rules = re.findall(r"([^{}]+)\{([^{}]*)\}", page[page.index("<style>") + len("<style>"):page.index("</style>")])
            menu = dict(d.split(":", 1) for sel, body in rules if sel.strip() == "nav" for d in body.split(";") if d)
            assert (menu["position"], menu["top"], menu["height"], menu["overflow-y"]) == ("sticky", "0", "100vh", "auto")
            # body・html に overflow があると、貼り付けが効かなくなることがある
            assert not [body for sel, body in rules if {"body", "html"} & set(sel.strip().split(",")) and "overflow" in body]


def test_T_U56_every_screen_reacts_when_pressed(tmp_path):
    empty = app.Places(**{f: tmp_path / f for f in app.Places.__dataclass_fields__ if f != "setting"})
    for role in ROLES:
        for screen in app_screens.screens_of(role):
            page = app.render(empty, "tok", role, screen["id"])
            assert f"<h1>{screen['名前']}</h1>" in page
            style = page[page.index("<style>"):page.index("</style>")]
            for rule in ("button:hover{", "button:active{", "main a:hover{", "main a:active{", "nav a.m:hover{", "nav a.m:active,", "button:disabled",
                         "@view-transition{navigation:auto}", "@media(prefers-reduced-motion:reduce){@view-transition{navigation:none}}"):
                assert rule in style, rule
            assert page.count("処理中…") == 1 and page.endswith(app.BUSY_JS + "</html>")
    for word in ("'submit'", "b.disabled=true", "'pageshow'", "'navigateerror'", "b.disabled=false", "location.replace("):
        assert word in app.BUSY_JS


def opened_from_list(url: str, page: str, value: str) -> str:
    """一覧で value を選ぶリンクの先の画面。リンクが #picked で終わることも確かめる。"""
    hrefs = {html.unescape(h) for h in re.findall(r"<a href='([^']*)'", page)}
    query, _, place = next(h for h in hrefs if urllib.parse.quote_plus(value) in h).partition("#")
    assert place == "picked"
    return get(url.partition("?")[0] + query)[1]


@pytest.mark.parametrize(("screen", "value", "missing"), [
    ("new_meeting", "20261210_定例.m4a", {"f": "ない.m4a"}), ("audio_range", "20261210_定例.m4a", {"f": "ない.m4a"}),
    ("minutes", "20261210_定例", {"m": "ない"}), ("status", "20261210_定例", {"m": "ない"}), ("bodies", "週次の定例", {})])
def test_T_U57_picked_content_is_marked(drafted, screen, value, missing):
    url, _, places, _ = drafted
    write_json(places.transcripts / "20261210_定例" / "20261210_定例.status.json", {"runs": [run([step("① 文字起こし", "済")])]})
    if screen == "bodies":
        shutil.copytree(ROOT / "MeetingMinutesFiles" / archive.TEMPLATE, places.archive / archive.TEMPLATE)
        archive.create_body(places.archive, "週次の定例", "テスト")
    page = get(f"{url}&p={screen}")[1]
    assert "id=picked" not in page
    assert opened_from_list(url, page, value).count("id=picked") == 1
    if missing:
        assert "id=picked" not in get(f"{url}&p={screen}&{urllib.parse.urlencode(missing)}")[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def post_only(url: str, form: dict) -> tuple[int, str]:
    """POST の答え（番号と行き先）。行き先には移らない。"""
    try:
        with urllib.request.build_opener(NoRedirect).open(url.partition("?")[0], urllib.parse.urlencode(form).encode()) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location", "")


def form_part(page: str, place: str) -> str:
    """id が place のフォームの中身。"""
    return page.split(f"<form method=post id={place}>")[1].split("</form>")[0]


def test_T_U58_saving_moves_back_to_the_form(setting_copy, tmp_path):
    root = tmp_path / "MeetingMinutesFiles"
    shutil.copytree(ROOT / "MeetingMinutesFiles" / archive.TEMPLATE, root / archive.TEMPLATE)
    server, url = app.make_server(app.Places(archive=root, setting=setting_copy))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        token, base = url.partition("t=")[2], url.partition("/?")[0]
        assert "<input type=hidden name=a value='form-save'>" in get(f"{url}&p=user_notice")[1]
        form = {"t": token, "r": USER, "p": "user_notice", "a": "form-save"}
        for mail, message in (("a@example.com", "保存しました"), ("違う形", "保存しませんでした")):
            code, to = post_only(url, form | {"mail": mail})
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(to).query)
            assert code == 303 and to.endswith("#form-save") and set(query) == {"t", "r", "p", "n"} and query["p"] == ["user_notice"]
            page = get(base + to)[1]
            assert page.count(message) == 1 and message in form_part(page, "form-save")
            before = snapshot(setting_copy.parent)
            assert message not in get(base + to)[1] and snapshot(setting_copy.parent) == before  # 再読み込み
        code, to = post_only(url, {"t": token, "r": USER, "p": "bodies", "op": "create", "a": "form-create", "body": "定例&会議"})
        assert "定例&amp;会議" in form_part(get(base + to)[1], "form-create")
        code, to = post_only(url, {"t": token, "r": USER, "p": "bodies", "op": "create", "a": "form-create", "body": "<b>&"})
        page = get(base + to)[1]
        assert "msg ng" in form_part(page, "form-create") and "<b>&" not in page
        places_ = [post_only(url, form | {"mail": ""})[1] for _ in range(app.FLASH_MAX + 1)]
        assert "class='msg" not in get(base + places_[0])[1] and "変わる値はありませんでした" in get(base + places_[1])[1]
    finally:
        server.shutdown()
        server.server_close()


def test_T_U59_saving_keeps_the_choice_and_rejects_the_rest(inbox_server, inbox, ready, monkeypatch):
    url, token, _ = inbox_server
    base = url.partition("/?")[0]
    form = {"t": token, "r": USER, "p": "new_meeting", "op": "info", "f": "20261210_定例.m4a", "k": "f", "会議名": "週次", "a": "form-info"}
    page = get(base + post_only(url, form)[1])[1]
    assert "3. 会議情報（20261210_定例.m4a）" in page and "会議情報を保存しました" in form_part(page, "form-info")
    to = post_only(url, form | {"a": "\"><script>"})[1]
    assert "#" not in to
    page = get(base + to)[1]
    assert "\"><script>" not in page and page.index("会議情報を保存しました") < page.index("<h2>1.")  # 位置が使えなければ一番上

    monkeypatch.setattr(new_meeting.subprocess, "Popen", lambda cmd, **kw: types.SimpleNamespace(pid=4321))
    status = get(f"{url}&p=status")[1]
    place = re.search(r"<form method=post id=(minutes-[0-9a-f]+)>", status).group(1)
    minutes = {"t": token, "r": USER, "p": "status", "op": "minutes", "f": "20261210_定例.m4a", "a": place}
    assert "（S103）" in form_part(get(base + post_only(url, minutes | {"model": "ないモデル"})[1])[1], place)
    to = post_only(url, minutes | {"model": "sonnet"})[1]
    shutil.rmtree(ready[1])  # ④待ちでなくなり、フォームが消えた
    page = get(base + to)[1]
    assert f"id={place}" not in page and page.count("④を始めました") == 1

    before = snapshot(inbox)
    for wrong in ({"t": "wrong"}, {"p": "home"}, {"r": ADMIN}):
        assert post_only(url, form | {"会議名": "別の名前"} | wrong) == (404, "")
    assert snapshot(inbox) == before


def test_T_U60_recording_is_opened_only_when_changed(tmp_path, monkeypatch, av):
    opened, real = [], av.open
    monkeypatch.setattr(av, "open", lambda path, *a, **k: opened.append(Path(path).name) or real(path, *a, **k))
    path = write_wav(tmp_path / "input.wav", 2.0)
    assert [meeting_info.audio_seconds(path) for _ in range(2)] == [pytest.approx(2.0, abs=0.05)] * 2 and len(opened) == 1
    write_wav(path, 3.0)
    assert meeting_info.audio_seconds(path) == pytest.approx(3.0, abs=0.05) and len(opened) == 2
    os.utime(path, (1, 1))
    assert meeting_info.audio_seconds(path) == pytest.approx(3.0, abs=0.05) and len(opened) == 3
    broken = tmp_path / "broken.m4a"
    broken.write_bytes(b"not audio" * 100)
    assert [meeting_info.audio_seconds(broken) for _ in range(2)] == [None, None] and opened.count("broken.m4a") == 2
    folder = tmp_path / "input"
    folder.mkdir()
    for n in (1, 2):
        write_wav(folder / f"r{n}.wav", 60.0 * n)
    first = new_meeting.inputs(folder, tmp_path / "t", tmp_path / "m")
    seen = len(opened)
    assert [r["長さ（分）"] for r in first] == ["1", "2"]
    assert new_meeting.inputs(folder, tmp_path / "t", tmp_path / "m") == first and len(opened) == seen


def test_T_U61_setting_is_opened_only_when_changed(setting_copy, inbox, ready, monkeypatch):
    opened = []
    monkeypatch.setattr(setting, "load_workbook", lambda path, **k: opened.append(Path(path)) or load_workbook(path, **k))
    _, transcripts, minutes, _ = ready
    places = app.Places(archive=inbox / "なし", transcripts=transcripts, minutes=minutes, input=inbox, logs=inbox / "logs", setting=setting_copy)
    for role, screen, query in ((ADMIN, "settings", {}), (USER, "user_notice", {}), (USER, "new_meeting", {"f": "20261210_定例.m4a"}), (USER, "status", {})):
        setting._read_book.cache_clear()
        opened.clear()
        for _ in range(2):
            app.render(places, "tok", role, screen, query=query)
        assert opened and len(opened) == len(set(opened)), screen  # どの Excel も1回だけ（画面の写しと、既定の設定は別のファイル）
    setting.save({"coverage_threshold": "0.61"}, setting_copy)
    assert setting.load(setting_copy)["coverage_threshold"] == 0.61
    wb = load_workbook(setting_copy)  # 別のプログラムで書き換える
    row = next(r for r in wb["抜けの補完"].iter_rows() if r[0].value == "gap_merge_sec")
    header = [c.value for c in next(wb["抜けの補完"].iter_rows())]
    row[header.index("設定値")].value = 1.25
    wb.save(setting_copy)
    assert setting.load(setting_copy)["gap_merge_sec"] == 1.25
    rows = setting.items(setting_copy)
    rows[0]["設定値"] = "書き換え"
    assert setting.items(setting_copy)[0]["設定値"] != "書き換え"


BUSY = {"runs": [run([step("① 文字起こし", "処理中")], run_status.process_id(), end=None)]}


@pytest.fixture
def queue(tmp_path, inbox, monkeypatch):
    """順番待ちのテスト：録音4本、起動したコマンドの記録、偽の PC の空き（pc[0]）。"""
    t, logs, started, pc = tmp_path / "transcripts", tmp_path / "logs", [], [(16.0, 5.0)]
    for name in ("a", "b", "c"):
        path = inbox / f"{name}.m4a"
        path.write_bytes(b"x")
        meeting_info.info_path(path).write_text(meeting_info.template(path, [], "A"), encoding="utf-8")
    monkeypatch.setattr(new_meeting.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or types.SimpleNamespace(pid=4321))
    monkeypatch.setattr(new_meeting.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    monkeypatch.setattr(new_meeting, "pc_load", lambda: pc[0])
    monkeypatch.setattr(run_queue, "process_id", lambda pid: {"pid": pid, "started": 1})
    monkeypatch.setattr(run_queue, "alive", lambda process: bool(process))  # 起動した見張りは動いているとみなす
    return types.SimpleNamespace(t=t, logs=logs, started=started, pc=pc, inbox=inbox,
                                 start=lambda name, model=None: new_meeting.start(inbox / f"{name}.m4a", t, logs, model)[1],
                                 record=lambda name, data: write_json(t / name / f"{name}.status.json", data),
                                 waiting=lambda: [Path(i["path"]).stem for i in run_status.waiting_items(t)],
                                 later=lambda sec=999: os.utime(logs / ".last_start", (run_queue.time.time() - sec,) * 2))


def what(command: list[str]) -> list[str]:
    """起動したコマンドの、プログラムの名前と引数。"""
    return [Path(command[1]).stem, *(Path(a).stem if a.endswith(".m4a") else a for a in command[2:])]


def test_T_U47_start_is_always_accepted(queue):
    q = queue
    q.record("x", BUSY)
    q.logs.mkdir()
    (q.logs / ".last_start").touch()
    q.later()
    assert q.start("a", "sonnet") == 0 and what(q.started[-1]) == ["new_meeting", "run-all", "a", "sonnet"]  # 余裕があれば並行
    assert "いま始めたところ" in str(pytest.raises(ToolError, q.start, "a").value)  # 二度押し
    q.later()
    q.pc[0] = (0.5, 99.0)
    assert q.start("b", "sonnet") == 1 and what(q.started.pop()) == ["new_meeting", "run-queue"]  # PC に余裕がなければ列へ
    run_queue.write_queue(q.t, {"items": []})
    q.pc[0] = (16.0, 5.0)
    assert q.start("c") == 0 and what(q.started.pop()) == ["run_pipeline", "c"]  # ①〜③だけも並行で始まる
    assert q.start("b", "sonnet") == 1 and what(q.started[-1]) == ["new_meeting", "run-queue"]  # 始めた直後の別の録音は列へ
    q.later()
    assert q.start("c") == 2 and q.waiting() == ["b", "c"] and len(q.started) == 2  # 余裕があっても追い越さない。見張りは1つ
    assert "順番待ちに入っています（1番目）" in str(pytest.raises(ToolError, q.start, "b").value)
    q.record("a", {"runs": []})
    q.record("a_話者分離なし", {"runs": [BUSY["runs"][0] | {"command": [str(q.inbox / "a.m4a")]}]})
    assert "今も処理中" in str(pytest.raises(ToolError, q.start, "a").value)  # 出力の名前が録音と違っても見分ける
    q.record("a_話者分離なし", {"runs": []})
    q.record("x", {"runs": []})
    q.record("b", {"runs": [run([step("① 文字起こし", "済")])]})
    assert "順番待ちに入っています" in str(pytest.raises(ToolError, new_meeting.write_minutes, q.inbox / "b.m4a", "sonnet", q.t, q.logs).value)
    q.record("20261210_定例", BUSY)
    assert pytest.raises(ToolError, q.start, "20261210_定例").value.error_code == "R103"
    assert q.waiting() == ["b", "c"] and len(q.started) == 2


@pytest.mark.parametrize("running, ago, pc, values, expected", [
    (0, 999, (0.1, 100.0), {}, True),  # 1本も動いていなければ空きを見ない
    (0, 10, (16.0, 0.0), {}, False),  # 始めた直後
    (1, 999, (4.0, 60.0), {}, True),  # しきい値ちょうど
    (1, 999, (3.9, 10.0), {}, False), (1, 999, (16.0, 60.1), {}, False), (1, 999, None, {}, False),
    (1, 45, (16.0, 5.0), {}, False),  # 前の処理を始めてから間がない
    (1, 45, (16.0, 5.0), {"queue_check_sec": 40}, True),
    (2, 999, (16.0, 5.0), {}, False), (2, 999, (16.0, 5.0), {"parallel_max": 3}, True), (1, 999, (16.0, 5.0), {"parallel_max": 1}, False),
])
def test_T_U48_room(queue, monkeypatch, running, ago, pc, values, expected):
    q = queue
    q.pc[0] = pc
    for i in range(running):
        q.record(f"x{i}", BUSY)
    q.record("④だけ", {"runs": [run([step("① 文字起こし", "済", reused=True), step("④ 議事録の作成", "処理中")], run_status.process_id(), end=None)]})
    run_queue.mark_start({"x0"}, q.logs)
    q.later(ago)
    monkeypatch.setattr(setting, "load", lambda *a: setting.DEFAULTS | values)
    assert new_meeting.room(q.t, q.logs) is expected


@pytest.mark.parametrize("running, ago, values, expected", [
    (1, 999, {}, True), (2, 999, {}, False), (2, 999, {"parallel_minutes_max": 3}, True), (1, 999, {"parallel_minutes_max": 1}, False), (0, 10, {}, False),
])
def test_T_U48_room_for_minutes(queue, monkeypatch, running, ago, values, expected):
    q = queue
    q.pc[0] = None  # 空きメモリ・CPU・①〜③は見ない
    q.record("x", BUSY)
    for i in range(running):
        q.record(f"m{i}", DOING_MINUTES)
    run_queue.mark_start({"m0"}, q.logs)
    q.later(ago)
    monkeypatch.setattr(setting, "load", lambda *a: setting.DEFAULTS | values)
    assert new_meeting.room(q.t, q.logs, only4=True) is expected


DOING_MINUTES = {"runs": [run([step("① 文字起こし", "済", reused=True), step("④ 議事録の作成", "処理中")], run_status.process_id(), end=None)]}


def test_T_U53_minutes_run_beside_other_work_and_wait_for_a_free_place(queue, inbox_server, monkeypatch):
    q, (url, token, places) = queue, inbox_server
    q.pc[0] = (0.5, 99.0)  # ④は空きメモリと CPU を見ない
    q.record("x", BUSY)
    for name in "abc":
        q.record(name, {"runs": [run([step("① 文字起こし", "済")])]})

    def minutes(name):
        return new_meeting.write_minutes(q.inbox / f"{name}.m4a", "sonnet", q.t, q.logs)

    assert minutes("a") == (q.logs / "a.minutes.log", 0) and what(q.started[-1]) == ["new_meeting", "run-minutes", "a", "sonnet"]
    assert "いま始めたところ" in str(pytest.raises(ToolError, minutes, "a").value)  # 二度押し
    q.record("a", DOING_MINUTES)
    q.later()
    q.record("y", DOING_MINUTES)  # ④が上限の2本
    base = {"t": token, "r": USER, "p": "status", "op": "minutes", "model": "sonnet"}
    assert "④を順番待ちの1番目に入れました" in post(url, base | {"f": "b.m4a"})[1] and what(q.started[-1]) == ["new_meeting", "run-queue"]
    assert minutes("c") == (q.logs / "c.minutes.log", 2) and "順番待ちに入っています" in str(pytest.raises(ToolError, minutes, "c").value)
    assert "順番待ちに入っています（1番目）" in str(pytest.raises(ToolError, q.start, "b").value)
    (q.t / "20261210_定例").mkdir(exist_ok=True)
    assert q.start("20261210_定例") == 1  # ①〜③は、④だけの録音とは別に並ぶ
    rows = states(run_status.overview(q.t, places.minutes))
    assert [(rows[n]["状態"], rows[n]["工程"]) for n in ("b", "c", "20261210_定例")] == [
        ("順番待ち", "1番目（④だけ）"), ("順番待ち", "2番目（④だけ）"), ("順番待ち", "1番目（①〜③）")]
    page = get(f"{url}&p=status")[1]
    assert "1番目（④だけ）" in page and re.search(r"m=b\b", page)
    assert urllib.parse.quote("20261210_定例") not in page  # 記録のない録音には「開く」を出さない
    q.started.clear()
    with monkeypatch.context() as m:  # ほかのアプリが列のファイルを使っている：理由を出して、列は変えない
        m.setattr(new_meeting, "read_queue", lambda t: (_ for _ in ()).throw(PermissionError(13, "x", str(q.t / ".queue.json"))))
        q.record("d", {"runs": [run([step("① 文字起こし", "済")])]})
        assert "ほかのアプリがファイルを使っています（.queue.json）" in post(url, base | {"f": "d.m4a"})[1] and q.waiting() == ["b", "c", "20261210_定例"]
    assert new_meeting.begin_next(q.t, q.logs) and not q.started  # どちらも余裕がない
    q.record("y", {"runs": []})  # ④が1本空いた。①〜③はまだ余裕がない
    assert new_meeting.begin_next(q.t, q.logs) and [what(c) for c in q.started] == [["new_meeting", "run-minutes", "b", "sonnet"]]
    q.record("b", DOING_MINUTES)
    q.later()
    q.pc[0] = (16.0, 5.0)  # ①〜③に余裕ができた。④だけの c は待ったまま、①〜③が始まる
    assert new_meeting.begin_next(q.t, q.logs) and what(q.started[-1]) == ["run_pipeline", "20261210_定例"] and q.waiting() == ["c"]
    monkeypatch.setattr(run_pipeline, "TRANSCRIPTS", q.t)
    monkeypatch.setattr(run_pipeline, "just_started", lambda other_than: False)
    assert not run_pipeline.queue_comes_first("x")  # 待っているのが④だけなら、止まった録音の再開は妨げない


def test_T_U48_settings_table_and_real_pc():
    rows = re.findall(r"^\| `(parallel_\w+|queue_\w+)` \| [^|]+ \| (\S+) \|", REQUIREMENTS.read_text(encoding="utf-8"), re.MULTILINE)
    assert {k: float(v) for k, v in rows} == {k: v for k, v in setting.DEFAULTS.items() if k.startswith(("parallel_", "queue_"))} and len(rows) == 5
    load = run_queue.pc_load()
    if os.name == "nt":
        assert load[0] > 0 and 0 <= load[1] <= 100
    else:
        assert load is None


def test_T_U49_queue_runs_in_order(queue, monkeypatch, capsys):
    q = queue
    q.record("x", BUSY)
    q.pc[0] = (0.5, 99.0)
    assert [q.start("a", "sonnet"), q.start("b"), q.start("c")] == [1, 2, 3]
    q.started.clear()
    assert new_meeting.begin_next(q.t, q.logs) and not q.started  # 余裕がない
    q.pc[0] = (16.0, 5.0)
    q.record("a", BUSY)
    assert new_meeting.begin_next(q.t, q.logs) and not q.started  # 先頭の録音が処理中
    q.record("a", {"runs": []})
    popen = new_meeting.subprocess.Popen

    def broken(*a, **k):
        raise OSError("起動できない")

    monkeypatch.setattr(new_meeting.subprocess, "Popen", broken)
    pytest.raises(OSError, new_meeting.begin_next, q.t, q.logs)
    assert q.waiting() == ["a", "b", "c"]  # 同じ順番のまま残る
    monkeypatch.setattr(new_meeting.subprocess, "Popen", popen)
    q.later()
    # 見張り全体：待つたびに時間が進む。1回目は列を開けず、2回目は設定が誤っている
    waits, read, awake = [], new_meeting.read_queue, []

    def sleep(sec):
        waits.append(sec)
        assert len(waits) < 20
        q.later()

    def read_queue(transcripts):
        if not waits:
            raise PermissionError("ほかのアプリが使用中")
        if len(waits) == 2:
            raise zipfile.BadZipFile("書きかけの設定")
        return read(transcripts)

    monkeypatch.setattr(new_meeting, "read_queue", read_queue)
    monkeypatch.setattr(setting, "load", lambda *a: setting.DEFAULTS | ({"queue_check_sec": 1} if len(waits) == 1 else {}))
    monkeypatch.setattr(new_meeting, "time", types.SimpleNamespace(sleep=sleep, time=run_queue.time.time))
    monkeypatch.setattr(run_pipeline, "keep_awake", lambda on, values=None: awake.append(on))
    new_meeting.watch_queue(q.t, q.logs)
    assert [what(c) for c in q.started] == [["new_meeting", "run-all", "a", "sonnet"], ["run_pipeline", "b"], ["run_pipeline", "c"]]
    out = capsys.readouterr().out
    assert "ほかのアプリがファイルを使っています" in out and "queue_check_sec" in out and awake == [True, False] and set(waits) == {60}
    assert json.loads((q.t / run_status.QUEUE_FILE).read_text(encoding="utf-8")) == {"items": []}


ADD = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run_queue
t = Path(sys.argv[2])
for i in range(10):
    with run_queue.locked(t):
        data = run_queue.read_queue(t)
        data["items"].append({"path": f"{sys.argv[3]}-{i}.m4a", "model": None, "only4": False, "added": ""})
        run_queue.write_queue(t, data)
"""


def test_T_U50_queue_survives_restart_and_many_writers(queue, tmp_path, monkeypatch):
    q = queue
    run_queue.wake(q.t, q.logs)
    assert not q.started and not q.t.exists()  # 列がなければ何も作らない
    q.record("x", BUSY)
    q.pc[0] = (0.5, 99.0)
    q.start("a")
    run_queue.wake(q.t, q.logs)
    assert len(q.started) == 1  # 見張りは動いている
    monkeypatch.setattr(run_queue, "alive", lambda process: False)  # PC の再起動のあと
    run_queue.wake(q.t, q.logs)
    assert len(q.started) == 2 and what(q.started[-1]) == ["new_meeting", "run-queue"] and q.waiting() == ["a"]
    assert "1番目" in str(pytest.raises(ToolError, q.start, "a").value) and len(q.started) == 3  # 押し直しても動かし直す
    q.started.pop()
    run_queue.write_queue(q.t, {"items": []})
    run_queue.wake(q.t, q.logs)
    assert len(q.started) == 2
    (q.t / run_status.QUEUE_FILE).write_text("[壊れている", encoding="utf-8")
    assert q.waiting() == [] and q.start("b") == 1 and q.waiting() == ["b"]
    assert [p.read_text(encoding="utf-8") for p in (q.t / "old").iterdir()] == ["[壊れている"]
    many = tmp_path / "many"
    writers = [REAL_POPEN([sys.executable, "-c", ADD, str(ROOT / "src"), str(many), str(n)]) for n in range(4)]
    assert [w.wait(timeout=90) for w in writers] == [0] * 4
    assert len({i["path"] for i in run_status.waiting_items(many)}) == 40


REAL_POPEN = subprocess.Popen


def test_T_U50_waiting_recordings_on_screens(queue, inbox_server, monkeypatch, capsys):
    q, (url, _, places) = queue, inbox_server
    q.pc[0] = (0.5, 99.0)
    q.record("a", {"runs": [run([step("① 文字起こし", "済")])]})  # 前の記録がある録音（④待ち）
    q.record("x", BUSY)
    q.start("a", "sonnet")
    q.start("b")
    q.start("c")
    q.record("c", BUSY)  # 直接動かした録音
    before = snapshot(q.t)
    rows = states(run_status.overview(q.t, places.minutes))
    assert [(rows[n]["状態"], rows[n]["工程"]) for n in "abc"] == [("順番待ち", "1番目（①〜④）"), ("順番待ち", "2番目（①〜③）"), ("処理中", "① 文字起こし")]
    assert rows["b"]["始め"] and not rows["a"]["済んだ工程"]
    page = get(f"{url}&p=status")[1]
    assert "2番目（①〜③）" in page and "④を始める</button>" not in page and "<div class=n>2</div><div class=l>順番待ち</div>" in page
    assert "順番待ち" in get(f"{url}&p=new_meeting")[1]
    monkeypatch.setattr(run_status.overview, "__defaults__", (q.t, places.minutes))
    monkeypatch.setattr(sys, "argv", ["run_status.py", "--all"])
    run_status.main()
    assert "順番待ち\t1番目（①〜④）" in capsys.readouterr().out
    assert snapshot(q.t) == before


def test_T_U55_finish_time(queue, inbox_server, monkeypatch, capsys):
    q, (url, _, places) = queue, inbox_server
    now = forecast.datetime(2026, 12, 21, 21, 0)
    ratios = {"① 文字起こし": 0.8, "② 話者分離": 1.0, "区間検出（pyannote）": 0.1, "③ 抜けの補完": 0.2, "④ 議事録の作成": 0.1, "⑤ 自己点検": 0.1}
    lengths = {}
    monkeypatch.setattr(forecast, "time_ratios", lambda values: (ratios, {}))
    monkeypatch.setattr(forecast, "audio_seconds", lambda path: lengths.get(path.stem, 6000.0))  # 100分
    me = run_status.process_id()

    def record(name, steps, **more):
        q.record(name, {"runs": [run(steps, me, end=None) | {"command": [str(q.inbox / f"{name}.m4a")]} | more]})

    def finish(rows=None) -> dict:
        rows = forecast.add_finish(rows or run_status.overview(q.t, places.minutes), q.t, now)
        return {r["録音"]: r["完了予定"] for r in rows}

    at = "2026-12-21T{}:00".format
    one, two, three = "① 文字起こし", "② 話者分離", "③ 抜けの補完"
    waiting = [step(two, "未着手"), step(three, "未着手")]
    record("a", [step(one, "処理中", start=at("20:30")), *waiting])
    assert finish() == {"a": "23:50ごろ（①〜③まで）"}  # 20:30 + 80 + 100 + 20分
    record("a", [step(one, "処理中", start=at("20:30")), *waiting], then="④ 議事録の作成")
    assert finish() == {"a": "12/22 00:10ごろ（④まで）"}  # ④と⑤の 20分を足す
    record("a", [step(one, "済"), step(two, "処理中", start=at("20:00")), step(three, "未着手"), step("声の照合", "未着手")])
    assert finish() == {"a": "22:00ごろ（①〜③まで）"}
    record("a", [step(one, "処理中", start=at("19:00")), *waiting])
    assert finish() == {"a": "23:00ごろ（①〜③まで。見込みを過ぎています）"}  # 今から残りの 120分
    record("a", [step(one, "済"), step(three, "処理中", start=at("20:00"))])
    assert finish() == {"a": "見込みを過ぎています"}
    record("a", [step(one, "済"), step(three, "処理中", start=at("20:00"))], then="④ 議事録の作成")
    assert finish() == {"a": "21:20ごろ（④まで。見込みを過ぎています）"}
    q.record("a", {"runs": [run([step(one, "済")]) | {"command": [str(q.inbox / "a.m4a")]},
                            run([step(one, "済", reused=True), step("④ 議事録の作成", "処理中", start=at("20:50"))], me, end=None) | {"how": "④議事録の作成", "command": []}]})
    assert finish() == {"a": "21:10ごろ（④まで）"}
    # 順番待ち：④だけの録音は待たず、動いている①〜③のいちばん遅い予定（22:00）から、列の順につなぐ
    for name in ("x", "y"):
        (q.inbox / f"{name}.m4a").write_bytes(b"x")
    record("x", [step(one, "済"), step(three, "処理中", start=at("20:55"))])
    record("y", [step(one, "済"), step(two, "処理中", start=at("20:00")), step(three, "未着手")], then="④ 議事録の作成")
    for name in ("b", "c"):
        info = meeting_info.info_path(q.inbox / f"{name}.m4a")
        info.write_text(info.read_text(encoding="utf-8").replace("話者分離: ", f"話者分離: {'する' if name == 'b' else 'しない'}"), encoding="utf-8")
    run_queue.write_queue(q.t, {"items": [{"path": str(q.inbox / f"{n}.m4a"), "model": m, "only4": False, "added": "x"} for n, m in (("b", "sonnet"), ("c", None))]})
    before = snapshot(q.t)
    got = finish()
    assert got["x"] == "21:15ごろ（①〜③まで）" and got["y"] == "22:20ごろ（④まで）"
    assert got["b"] == "12/22 01:40ごろ（④まで）"  # 22:00 + ①〜③ 200分 = 01:20、④まで +20分
    assert got["c"] == "12/22 03:10ごろ（①〜③まで）"  # b の④を待たず 01:20 + 110分
    # 画面とコマンドは同じ値
    monkeypatch.setattr(forecast, "datetime", type("Fixed", (forecast.datetime,), {"now": classmethod(lambda cls: now)}))
    page = get(f"{url}&p=status")[1]
    assert "<th>完了予定</th>" in page and all(v in page for v in got.values())
    monkeypatch.setattr(run_status.overview, "__defaults__", (q.t, places.minutes))
    monkeypatch.setattr(run_status, "TRANSCRIPTS", q.t)
    monkeypatch.setattr(sys, "argv", ["run_status.py", "--all"])
    run_status.main()
    out = capsys.readouterr().out
    assert all(v in out for v in got.values()) and snapshot(q.t) == before
    # テキストだけの会議は、後ろの録音の予定を変えない
    items = run_queue.read_queue(q.t)["items"]
    run_queue.write_queue(q.t, {"items": [{"path": str(q.inbox / "t.vtt"), "model": "sonnet", "only4": False, "added": "x"}, *items]})
    record("z", [step("テキストの取り込み", "処理中", start=at("20:59"))], command=[str(q.inbox / "z.vtt")])
    assert finish() == got | {"t": "", "z": ""}
    # ④だけ：いちばん早く空く④（21:10）から、1本ずつつなぐ。①〜③を行う録音の予定は変えない
    for n in "de":
        q.record(n, {"runs": [run([step(one, "済")])]})
    run_queue.write_queue(q.t, {"items": [*({"path": str(q.inbox / f"{n}.m4a"), "model": "sonnet", "only4": True, "added": "x"} for n in "de"), *items]})
    for n in "de":
        write_json(q.t / n / f"{n}.meta.json", {"audio_duration_sec": 6000.0})
    assert finish() == got | {"d": "21:30ごろ（④まで）", "e": "21:50ごろ（④まで）", "z": ""}
    record("z", [step("テキストの取り込み", "済"), step("④ 議事録の作成", "処理中", start=at("20:59"))], command=[str(q.inbox / "z.vtt")])
    assert finish() == got | {"d": "", "e": "", "z": ""}  # テキストの④がいつ終わるかは分からない
    # 見込みを出せないもの
    lengths["b"] = None
    assert (finish()["b"], finish()["c"]) == ("", "")
    lengths["y"] = None
    assert finish()["y"] == "" and finish()["c"] == "" and finish()["x"]
    monkeypatch.setattr(forecast, "load", lambda: (_ for _ in ()).throw(ToolError("S101")))
    assert set(finish().values()) == {""}
    idle = [dict.fromkeys(run_status.OVERVIEW_COLUMNS, "")]
    assert forecast.add_finish(idle, q.t) == idle


def test_T_U55_pipeline_records_what_comes_next():
    assert run_pipeline.next_step(types.SimpleNamespace(then_minutes=True)) == "④ 議事録の作成"
    assert run_pipeline.next_step(types.SimpleNamespace(then_minutes=False)) == ""


NO_MEMORY = {"code": "S301", "message": "② 話者分離：メモリが足りずに止まりました", "notify": "システム管理者"}


def stopped(q, name: str, source: str | None = None, options=(), error=NO_MEMORY, **more) -> dict:
    """①が済み、②で止まった録音の記録。source は元のファイルの名前（なければ name と同じ）。"""
    steps = [step("① 文字起こし", "済"), step("② 話者分離", "失敗", **error), step("③ 抜けの補完", "未着手")]
    data = {"runs": [run(steps, error=error) | {"command": [str(q.inbox / f"{source or name}.m4a"), *options]} | more]}
    q.record(name, data)
    return data


def test_T_U64_rerun_from_status_screen_and_command(queue, inbox_server, monkeypatch, capsys):
    q, (url, token, places) = queue, inbox_server
    minutes_run = run([step("① 文字起こし", "済", reused=True), step("④ 議事録の作成", "失敗")], error={"code": "A101", "message": "Word がない"}) | {"how": "④議事録の作成"}
    stopped(q, "a", then="④ 議事録の作成")
    stopped(q, "b", then="", error={"code": "R101", "message": "止まりました"})
    stopped(q, "c")  # 元の始め方が記録にない
    stopped(q, "別の名前", "c", ["--name", "別の名前", "--speakers", "4"], then="")
    stopped(q, "直してから", "c", then="", error={"code": "U204", "message": "欄の値が違う"})  # 先に直すことがあるエラーでも、ボタンを出す
    stopped(q, "録音なし", "ない録音")
    stopped(q, "引数なし", command=[])
    q.record("④の失敗", {"runs": [run([step("① 文字起こし", "済")]), minutes_run]})  # 元の録音がなくても、④だけはやり直せる
    q.record("④待ち", {"runs": [run([step("① 文字起こし", "済")])]})
    q.record("済み", {"runs": [run([step("① 文字起こし", "済"), step("④ 議事録の作成", "済")])]})
    before = snapshot(q.t)
    page = get(f"{url}&p=status")[1]
    cells_ = {re.sub("<[^>]*>", "", row.split("</td>")[0]): row.split("</td>")[-2] for row in page.split("<tbody>")[1].split("<tr>")[1:]}
    assert {name for name, cell in cells_.items() if "<button>再処理</button>" in cell} == {"a", "b", "c", "直してから", "別の名前", "④の失敗"}
    assert {name for name, cell in cells_.items() if "name='model'" in cell} == {"a", "④の失敗", "④待ち"}
    for name, text in (("a", "①〜④を続きから"), ("b", "①〜③を続きから"), ("c", "①〜③を続きから"), ("④の失敗", "④だけをやり直す"),
                       ("録音なし", "元のファイル（ない録音.m4a）が元の場所にない"), ("引数なし", "記録に残っていない")):
        assert text in cells_[name]
    assert re.fullmatch("<td>", cells_["済み"]) and "「エラー」の録音は、終わった工程もやり直すことがあります" in page and snapshot(q.t) == before

    base = {"t": token, "r": USER, "p": "status", "op": "rerun", "model": "sonnet"}
    for name, code in (("ない録音", "U101"), ("../transcripts/a", "U101"), ("", "U101"), ("済み", "U101"), ("④待ち", "U101"), ("録音なし", "U101"), ("引数なし", "U101")):
        assert f"（{code}）" in post(url, base | {"f": name})[1]
    for name in ("a", "④の失敗"):
        assert "（S103）" in post(url, base | {"f": name, "model": "ないモデル"})[1]
    assert not q.started
    for name, notice, command in (
            ("a", "①〜④を続きから：始めました", ["new_meeting", "run-all", "a", "sonnet", "a", "--name=a", "--resume"]),
            ("b", "①〜③を続きから：始めました", ["run_pipeline", "b", "--name=b", "--resume"]),
            ("c", "①〜③を続きから：始めました", ["run_pipeline", "c", "--name=c", "--resume"]),
            ("別の名前", "①〜③を続きから：始めました", ["run_pipeline", "c", "--name", "別の名前", "--speakers", "4", "--resume"]),
            ("④の失敗", "④だけをやり直す：始めました", ["new_meeting", "run-minutes", "④の失敗", "sonnet"])):
        page = post(url, base | {"f": name})[1]
        assert notice in page and [what(c) for c in q.started] == [command]
        assert (places.logs / f"{name}.{'minutes' if name == '④の失敗' else 'pipeline'}.log").exists()
        q.started.clear()
        q.later()
    # コマンドも同じ関数
    for module, name, value in ((new_meeting, "TRANSCRIPTS", q.t), (new_meeting, "LOGS", q.logs), (new_meeting, "INPUT", q.inbox), (new_meeting, "MINUTES", places.minutes)):
        monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(sys, "argv", ["new_meeting.py", "rerun", "a", "sonnet"])
    new_meeting.main()
    assert "①〜④を続きから：始めました" in capsys.readouterr().out and what(q.started[0])[-1] == "--resume"


def test_T_U59_rows_of_the_status_screen_keep_their_place(queue, inbox_server):
    """再処理と④のボタン（PR 132・136 で足したもの）も、行ごとの位置に戻り、知らせがその行に出る。"""
    q, (url, token, _) = queue, inbox_server
    base = url.partition("/?")[0]
    stopped(q, "a", then="④ 議事録の作成")
    stopped(q, "b", then="")
    q.record("c", {"runs": [run([step("① 文字起こし", "済")])]})
    page = get(f"{url}&p=status")[1]
    places_ = re.findall(r"<form method=post id=((?:rerun|minutes)-[0-9a-f]+)>", page)
    assert sorted(places_) == sorted([f"rerun-{crc32(b'a'):x}", f"rerun-{crc32(b'b'):x}", f"minutes-{crc32('c.m4a'.encode()):x}"])
    place = f"rerun-{crc32(b'b'):x}"
    code, to = post_only(url, {"t": token, "r": USER, "p": "status", "op": "rerun", "f": "b", "a": place})
    assert code == 303 and to.endswith(f"#{place}")
    page = get(base + to)[1]
    assert page.count("①〜③を続きから：始めました") == 1 and "始めました" in form_part(page, place) and len(q.started) == 1


def test_T_U64_rerun_plan_in_unusual_cases(queue, tmp_path):
    q = queue

    def plan(name: str) -> tuple[str, list[str]]:
        return new_meeting.rerun_plan(new_meeting.stopped_status(name, q.t, tmp_path / "minutes"))

    before_steps = run([], error={"code": "U204", "message": "欄の値が違う"}) | {"how": "工程を始める前", "command": [str(q.inbox / "a.m4a")]}
    done = run([step("① 文字起こし", "済"), step("② 話者分離", "済")]) | {"command": [str(q.inbox / "a.m4a")]}
    q.record("a", {"runs": [done, before_steps]})  # 済んだ結果があり、出力の名前が決まる前に止まった：済んだ結果に上書きしないよう、名前は一括実行が決める
    assert plan("a") == ("①〜③", [str(q.inbox / "a.m4a"), "--resume"])
    q.record("a", {"runs": [*stopped(q, "a")["runs"], before_steps]})  # 途中までの結果がある：それに続ける
    assert plan("a")[1][-2:] == ["--name=a", "--resume"]
    # 引数にない、同じ名前のテキスト・録音と組み合わせていた
    q.record("b", {"runs": [run([step("① 文字起こし", "失敗"), step("テキストの取り込み", "未着手")], error=NO_MEMORY) | {"command": [str(q.inbox / "b.m4a")]}]})
    assert "b と同じ名前のテキスト" in str(pytest.raises(ToolError, plan, "b").value)
    (q.inbox / "b.vtt").write_text("WEBVTT", encoding="utf-8")
    assert plan("b")[0] == "①〜③"
    # ①〜③が済んだ録音の④が失敗した：録音を渡す
    minutes_run = run([step("④ 議事録の作成", "失敗")], error={"code": "A101", "message": "x"}) | {"how": "④議事録の作成"}
    q.record("a", {"runs": [done, minutes_run]})
    assert new_meeting.rerun("a", "sonnet", q.inbox, q.t, tmp_path / "minutes", q.logs)[0] == "④だけ" and q.started.pop()[-2:] == ["a.m4a", "sonnet"]
    q.later()
    # テキストから④だけを始めて失敗した。同じ名前の録音もある
    q.record("b", {"runs": [minutes_run]})
    assert new_meeting.rerun("b", "sonnet", q.inbox, q.t, tmp_path / "minutes", q.logs)[0] == "④だけ" and q.started[0][-2:] == ["b.vtt", "sonnet"]


def test_T_U65_rerun_waits_and_is_not_doubled(queue, inbox_server, monkeypatch):
    q, (_, _, places) = queue, inbox_server

    def rerun(name: str) -> int:
        return new_meeting.rerun(name, "sonnet", q.inbox, q.t, places.minutes, q.logs)[2]

    def refused(name: str) -> bool:
        return pytest.raises(ToolError, rerun, name).value.error_code == "R103"

    stopped(q, "a", then="④ 議事録の作成")
    stopped(q, "b", then="")
    stopped(q, "別の名前", "b", ["--name", "別の名前"], then="")
    q.record("x", BUSY)
    q.pc[0] = (0.5, 99.0)
    assert [rerun("a"), rerun("別の名前")] == [1, 2] and [what(c) for c in q.started] == [["new_meeting", "run-queue"]]
    assert refused("a") and refused("別の名前") and refused("b")  # b は、順番待ちの「別の名前」と元のファイルが同じ
    assert pytest.raises(ToolError, q.start, "b").value.error_code == "R103"
    assert states(run_status.overview(q.t, places.minutes))["a"]["状態"] == "順番待ち"
    old = {"path": str(q.inbox / "c.m4a"), "model": None, "only4": False, "added": "x"}  # 続きから行う仕組みの前の項目
    data = run_queue.read_queue(q.t)
    run_queue.write_queue(q.t, data | {"items": [*data["items"], old]})
    q.pc[0] = (16.0, 5.0)
    q.started.clear()
    for _ in range(3):
        if q.logs.joinpath(".last_start").exists():
            q.later()
        if len(q.started) == 1:  # 元のファイルが同じ録音が処理中の間は待つ
            q.record("b", {"runs": [BUSY["runs"][0] | {"command": [str(q.inbox / "b.m4a")]}]})
            q.record("x", {"runs": []})
            assert new_meeting.begin_next(q.t, q.logs) and len(q.started) == 1
            stopped(q, "b", then="")
        assert new_meeting.begin_next(q.t, q.logs)
    assert [what(c) for c in q.started] == [["new_meeting", "run-all", "a", "sonnet", "a", "--name=a", "--resume"],
                                           ["run_pipeline", "b", "--name", "別の名前", "--resume"], ["run_pipeline", "c"]]
    q.later()
    assert rerun("b") == 0 and refused("b")  # 二度押し
    q.later()
    q.record("b", {"runs": [BUSY["runs"][0] | {"command": [str(q.inbox / "b.m4a")]}]})
    assert refused("別の名前")  # 元のファイルが同じ録音が処理中
    stopped(q, "b", then="")
    assert rerun("別の名前") == 0 and pytest.raises(ToolError, q.start, "b").value.error_code == "R103"  # 元のファイルが同じ録音を始めた直後


def test_T_U64_recording_comes_before_text_of_the_same_name(queue):
    (queue.inbox / "a.txt").write_text("x", encoding="utf-8")
    assert [new_meeting.input_of(n, queue.inbox).name for n in ("a", "ない録音")] == ["a.m4a", "ない録音.m4a"]


def test_T_U65_entry_continues_then_makes_minutes(queue, inbox_server, monkeypatch):
    q, (_, _, places) = queue, inbox_server
    args = [str(q.inbox / "c.m4a"), "--name", "別の名前", "--resume"]
    calls = []
    q.logs.mkdir()

    def pipeline(cmd, **kw):
        calls.append(cmd)
        q.record("別の名前", {"runs": [run([step("① 文字起こし", "済")]) | {"command": args[:-1]}]})
        return subprocess.CompletedProcess(cmd, 0)

    class Claude:
        pid = 2**22 + 54321

        def __init__(self, cmd, **kw):
            calls.append(cmd)

        def wait(self):
            (places.minutes / "別の名前").mkdir(parents=True, exist_ok=True)
            (places.minutes / "別の名前" / "議事録.docx").write_bytes(b"PK")
            return 0

    stopped(q, "別の名前", "c", ["--name", "別の名前"], then="④ 議事録の作成")
    monkeypatch.setattr(new_meeting.subprocess, "run", pipeline)
    monkeypatch.setattr(new_meeting.subprocess, "Popen", Claude)
    for name, value in (("TRANSCRIPTS", q.t), ("LOGS", q.logs), ("INPUT", q.inbox), ("MINUTES", places.minutes)):
        monkeypatch.setattr(new_meeting, name, value)
    monkeypatch.setattr(sys, "argv", ["new_meeting.py", "run-all", "別の名前.m4a", "sonnet", *args])  # input/ に「別の名前」の録音はない
    new_meeting.main()
    assert calls[0][2:] == [*args, "--then-minutes"] and calls[1][1] == "-p"
    assert states(run_status.overview(q.t, places.minutes))["別の名前"]["状態"] == "済"


def test_T_U65_finish_time_skips_finished_steps(queue, inbox_server, monkeypatch):
    q, (_, _, places) = queue, inbox_server
    now = forecast.datetime(2026, 12, 21, 21, 0)
    ratios = {"① 文字起こし": 0.8, "② 話者分離": 1.0, "③ 抜けの補完": 0.2, "④ 議事録の作成": 0.1, "⑤ 自己点検": 0.1}
    monkeypatch.setattr(forecast, "time_ratios", lambda values: (ratios, {}))
    monkeypatch.setattr(forecast, "audio_seconds", lambda path: 6000.0)  # 100分
    monkeypatch.setattr(forecast, "diarize_enabled", lambda info, values: (info.name.startswith("c."), ""))  # 元のファイルの会議情報を見る
    stopped(q, "別の名前", "c", ["--name", "別の名前"], then="④ 議事録の作成")
    item = {"path": str(q.inbox / "別の名前.m4a"), "model": "sonnet", "only4": False, "added": "x"}

    def finish(item: dict) -> str:
        run_queue.write_queue(q.t, {"items": [item]})
        return states(forecast.add_finish(run_status.overview(q.t, places.minutes), q.t, now))["別の名前"]["完了予定"]

    assert finish(item | {"args": [str(q.inbox / "c.m4a"), "--resume"]}) == "23:20ごろ（④まで）"  # ② 100 + ③ 20 + ④⑤ 20分
