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
    server, url = app.make_server(archive_root)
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
    page = app.render(archive_root, "tok", USER, "extra", screens)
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
    page = app.render(archive_root, "tok", USER, "settings")
    assert "<h1>ホーム</h1>" in page
    assert "r=admin" in page
    admin_page = app.render(archive_root, "tok", ADMIN, "")
    assert f"<h1>{app_screens.screens_of(ADMIN)[0]['名前']}</h1>" in admin_page and "r=user" in admin_page
    assert app.render(archive_root, "tok", "unknown", "") == app.render(archive_root, "tok", USER, "")


def snapshot(root: Path) -> dict:
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


def test_T_U07_home_with_nothing_or_samples_and_reads_only(tmp_path, archive_root):
    assert "保管されている会議はありません" in app.home(tmp_path / "ない")
    empty = tmp_path / "空"
    empty.mkdir()
    assert "保管されている会議はありません" in app.home(empty)
    sample = tmp_path / "サンプルだけ"
    add_meeting(sample, "_sample_会議体", "20260105_サンプルの週次定例")
    assert "保管されている会議はありません" in app.home(sample)
    before = snapshot(archive_root)
    app.home(archive_root)
    assert snapshot(archive_root) == before


def test_T_U08_text_is_escaped(tmp_path):
    root = tmp_path / "MeetingMinutesFiles"
    add_meeting(root, "A&B", "20261201_x", 会議名="<script>alert(1)</script>")
    page = app.home(root)
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "A&amp;B" in page
