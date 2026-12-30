"""議事録の保管場所と会議体の候補のテスト（テスト指示書 2章 T-M01〜T-M88。GitHub Issue #4・#35）。

テストのたびに一時フォルダに作業フォルダの見立て（input/・output_MeetingMinutes/・transcripts/・MeetingMinutesFiles/）を作る。
使うのは架空の会議と、リポジトリの外枠（ひな形・サンプル）だけ。リポジトリの MeetingMinutesFiles/ は変えない。
"""

import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import docx
import pytest

import archive
import body_candidates as bc
import body_review as br
import setting

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import export_public as ep  # noqa: E402

PEOPLE = ["P001", "P002", "P003"]


@pytest.fixture
def work(tmp_path, monkeypatch):
    """作業フォルダの見立てと、外枠だけが入った保管場所を作る。"""
    for f in archive.FRAME:
        dst = tmp_path / archive.ARCHIVE.name / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / archive.ARCHIVE.name / f, dst)
    monkeypatch.setattr(archive, "ROOT", tmp_path)
    monkeypatch.setattr(archive, "TRANSCRIPTS", tmp_path / "transcripts")
    return tmp_path


def meeting(work: Path, name: str, *, title: str = "", day: str = "2026年12月01日(火) 10:00-11:00", people=None,
            pattern: str = "A", text: str = "決定事項：資料を共有する") -> Path:
    """作業の置き場に、架空の会議（Word・原稿の md・文字起こし・会議情報・音声）を作る。"""
    out = work / "output_MeetingMinutes" / name
    (out / "evidence_log").mkdir(parents=True, exist_ok=True)
    d = docx.Document()
    d.add_paragraph(text)
    d.save(out / f"{name}_議事録.docx")
    (out / "evidence_log" / f"{name}_議事録.md").write_text(f"# {title or name}\n{text}\n", encoding="utf-8")
    (work / "transcripts" / name).mkdir(parents=True, exist_ok=True)
    (work / "transcripts" / name / f"{name}.txt").write_text("文字起こし\n", encoding="utf-8")
    (work / "input").mkdir(exist_ok=True)
    (work / "input" / f"{name}.m4a").write_bytes(b"\x00\x00\x00\x18ftypM4A ")
    info = f"会議名: {title or name}\n日時: {day}\n会議の種類: {pattern}\n記録者: P002\n参加者: {'、'.join(people or PEOPLE)}\n"
    (work / "input" / f"{name}.会議情報.txt").write_text(info, encoding="utf-8")
    return out


def store(work: Path, source: str, **kw) -> Path:
    return archive.store(work / archive.ARCHIVE.name, work / "output_MeetingMinutes" / source, confirmed=True, **kw)


def root_of(work: Path) -> Path:
    return work / archive.ARCHIVE.name


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


# --- 2.1 保管場所と会議体 ---

def test_T_M01_archive_is_its_own_folder(work):
    assert archive.ARCHIVE.name == "MeetingMinutesFiles" and archive.ARCHIVE != archive.MINUTES
    meeting(work, "m1")
    for wrong in ("output_MeetingMinutes", "docs"):
        with pytest.raises(SystemExit, match="MeetingMinutesFiles"):
            archive.store(work / wrong, work / "output_MeetingMinutes" / "m1", confirmed=True)


def test_T_M02_only_frame_is_in_git():
    def run(*a: str) -> list[str]:
        return subprocess.run(["git", "-C", str(ROOT), "-c", "core.quotepath=false", *a], capture_output=True, text=True, check=True).stdout.split("\n")

    listed = {p for p in run("ls-files", "MeetingMinutesFiles") + run("ls-files", "--others", "--exclude-standard", "MeetingMinutesFiles") if p}
    assert listed == {f"MeetingMinutesFiles/{f}" for f in archive.FRAME}


def test_T_M03_meetings_go_under_their_body(work):
    for i, body in enumerate(["チーム定例", "チーム定例", "顧客定例", "顧客定例"]):
        meeting(work, f"m{i}", day=f"2026年12月0{i + 1}日(火) 10:00-11:00")
        store(work, f"m{i}", body=body, kind="社内定例")
    root = root_of(work)
    assert archive.bodies(root) == ["チーム定例", "顧客定例"]
    for folder in archive.meetings(root):
        assert folder.parent.parent == root  # 種類のフォルダは挟まない
        assert {f"{folder.name}_議事録.docx", "会議情報.json", "決定台帳.csv"} <= {p.name for p in folder.iterdir()}
        assert any((folder / "evidence_log").glob("*.md"))


def test_T_M04_body_definition_has_all_items(work):
    meeting(work, "m1")
    store(work, "m1", body="チーム定例")
    definition = archive.body_definition(root_of(work), "チーム定例")
    assert set(definition) == {"名前", "目的", "メンバー", "頻度", "テンプレート", "作った日", "終えた日", "変更日"}
    assert definition["メンバー"] == []  # 人の ID だけを入れる欄（氏名は持たない）


def test_T_M05_meeting_without_body_goes_to_other(work):
    meeting(work, "m1")
    folder = store(work, "m1")
    assert folder.parent.name == "その他" and not (folder.parent / archive.BODY_FILE).exists()


def test_T_M06_body_and_pattern_are_both_recorded(work):
    meeting(work, "a", pattern="A", day="2026年12月01日(火) 10:00-11:00")
    meeting(work, "f", pattern="F", day="2026年12月08日(火) 10:00-11:00")
    infos = [archive.read_json(store(work, n, body="チーム定例") / "会議情報.json") for n in ("a", "f")]
    assert [(i["会議体"], i["会議パターン"]) for i in infos] == [("チーム定例", "A"), ("チーム定例", "F")]


def test_T_M07_tags_do_not_split_folders(work):
    meeting(work, "m1")
    folder = store(work, "m1", body="チーム定例", tags=["案件A", "案件B"])
    assert len(archive.meetings(root_of(work))) == 1
    assert archive.read_json(folder / "会議情報.json")["テーマのタグ"] == ["案件A", "案件B"]


def test_T_M08_audio_is_not_copied(work):
    meeting(work, "m1")
    before = snapshot(work / "input")
    folder = store(work, "m1", body="チーム定例")
    assert not any(ep.is_media(f) for f in root_of(work).rglob("*") if f.is_file())
    assert archive.read_json(folder / "会議情報.json")["音声"] == "input/m1.m4a"
    assert snapshot(work / "input") == before


# --- 2.4 管理台帳 ---

def test_T_M31_index_points_to_existing_files(work):
    for i in range(3):
        meeting(work, f"m{i}", day=f"2026年12月0{i + 1}日(火) 10:00-11:00")
        store(work, f"m{i}", body="チーム定例" if i else "")
    root = root_of(work)
    rows = archive.read_csv(root / archive.INDEX_CSV)
    assert len(rows) == len(archive.meetings(root)) == 3
    assert all((root / r["議事録"]).exists() and (root / r["会議情報"]).exists() for r in rows)
    assert "管理台帳" in (root / archive.INDEX_HTML).read_text(encoding="utf-8")


def test_T_M32_moved_meeting_has_no_broken_link(work):
    meeting(work, "m1")
    meeting(work, "m2", day="2026年12月02日(水) 10:00-11:00")
    store(work, "m2", body="チーム定例")
    folder = store(work, "m1")
    moved = archive.move(root_of(work), folder, "チーム定例", sync_paused=True)
    rows = archive.read_csv(root_of(work) / archive.INDEX_CSV)
    row = next(r for r in rows if r["会議名"] == "m1")
    assert row["会議体"] == "チーム定例" and (root_of(work) / row["議事録"]).exists()
    assert archive.read_json(moved / "会議情報.json")["会議体"] == "チーム定例"


# --- 2.6 会議の種類と置き方の決まり ---

def test_T_M41_kind_table_comes_from_template(work):
    root = root_of(work)
    data = archive.read_json(root / "_template" / archive.KINDS_FILE)
    assert [k["種類"] for k in data["種類"]] == ["社内定例", "社外定例", "1on1", "ヒアリング", "社内打ち合わせ", "その他"]
    assert "変更日" in data
    meeting(work, "m1")
    with pytest.raises(SystemExit, match="会議の種類「定例会」"):
        store(work, "m1", kind="定例会")
    assert (root / archive.KINDS_FILE).exists()  # 初めて使うときに実物ができる


def test_T_M43_kind_is_per_meeting(work):
    meeting(work, "a", day="2026年12月01日(火) 10:00-11:00")
    meeting(work, "b", day="2026年12月08日(火) 10:00-11:00")
    store(work, "a", body="チーム定例", kind="社内定例")
    store(work, "b", body="チーム定例", kind="ヒアリング")
    rows = archive.read_csv(root_of(work) / archive.INDEX_CSV)
    assert {r["会議体"] for r in rows} == {"チーム定例"}
    assert [r["会議名"] for r in rows if r["会議の区分"] == "ヒアリング"] == ["b"]
    assert "data-kind='ヒアリング'" in (root_of(work) / archive.INDEX_HTML).read_text(encoding="utf-8")


def test_T_M44_bad_names_stop_and_same_day_gets_number(work):
    meeting(work, "m1")
    with pytest.raises(SystemExit, match="フォルダ名に使えません"):
        store(work, "m1", name="定例:第2回")
    meeting(work, "m2")  # 同じ日・同じ会議名で、別の録音
    first = store(work, "m1", body="チーム定例", name="定例")
    second = store(work, "m2", body="チーム定例", name="定例")
    assert (first.name, second.name) == ("20261201_定例", "20261201_定例_2")
    assert (first / "20261201_定例_議事録.docx").exists()


def test_T_M44_review_folder_name_and_bad_date_stop(work):
    meeting(work, "m1")
    with pytest.raises(SystemExit, match="フォルダ名に使えません"):
        store(work, "m1", body="確認")
    for bad in ("2026/01/05", "2026-01-05", "20261301"):
        with pytest.raises(SystemExit, match="YYYYMMDD"):
            store(work, "m1", day=bad)
    assert store(work, "m1", day="20260105").name.startswith("20260105_")


def test_T_M45_blank_kind_and_body_become_other(work):
    meeting(work, "a")
    meeting(work, "b", day="2026年12月02日(水) 10:00-11:00")
    one = archive.read_json(store(work, "a") / "会議情報.json")
    two = archive.read_json(store(work, "b", kind="ヒアリング") / "会議情報.json")
    assert (one["会議の区分"], one["会議体"]) == ("その他", "その他")
    assert (two["会議の区分"], two["会議体"]) == ("ヒアリング", "その他")


def test_T_M46_one_official_docx(work):
    meeting(work, "m1")
    folder = store(work, "m1", body="チーム定例")
    assert [p.name for p in folder.glob("*.docx")] == [f"{folder.name}_議事録.docx"]


def test_T_M47_folder_layout(work):
    meeting(work, "m1")
    folder = store(work, "m1", body="チーム定例")
    assert {p.name for p in folder.iterdir() if p.is_file()} == {f"{folder.name}_議事録.docx", "会議情報.json", "決定台帳.csv"}
    assert {p.name for p in (folder / "evidence_log").iterdir()} == {"m1_議事録.md", "m1.txt"}


def test_T_M48_reconfirm_moves_old_versions(work):
    meeting(work, "m1", text="1回目")
    store(work, "m1", body="チーム定例")
    meeting(work, "m1", text="2回目")
    store(work, "m1", body="チーム定例")
    meeting(work, "m1", text="3回目")
    folder = store(work, "m1", body="チーム定例")
    assert len(list(folder.glob("*.docx"))) == 1
    assert docx.Document(folder / f"{folder.name}_議事録.docx").paragraphs[0].text == "3回目"
    assert len(list((folder / "old").glob("*.docx"))) == 2


def test_T_M48_reconfirm_keeps_old_evidence_and_follows_moved_meeting(work):
    meeting(work, "m1", text="1回目")
    folder = store(work, "m1")
    archive.create_body(root_of(work), "チーム定例", "記録者")
    moved = archive.move(root_of(work), folder, "チーム定例", sync_paused=True)
    meeting(work, "m1", text="2回目")
    again = store(work, "m1")  # 会議体を書かずに確定し直しても、移した先の会議を直す
    assert again == moved and not (root_of(work) / "その他" / folder.name).exists()
    assert "1回目" in next((again / "evidence_log" / "old").glob("m1_議事録*.md")).read_text(encoding="utf-8")
    assert "2回目" in (again / "evidence_log" / "m1_議事録.md").read_text(encoding="utf-8")


def test_T_M49_only_confirmed_minutes_are_stored(work):
    meeting(work, "m1")
    before = snapshot(work / "output_MeetingMinutes")
    with pytest.raises(SystemExit, match="確認した議事録だけ"):
        archive.store(root_of(work), work / "output_MeetingMinutes" / "m1", confirmed=False)
    assert archive.meetings(root_of(work)) == []
    store(work, "m1")
    assert snapshot(work / "output_MeetingMinutes") == before


def test_T_M50_only_adopted_version_is_stored(work):
    for n in ("m1", "m1_話者分離あり", "m1_パターンB"):
        meeting(work, n, title="定例")
    store(work, "m1_パターンB", body="チーム定例")
    assert len(archive.meetings(root_of(work))) == 1
    assert all((work / "output_MeetingMinutes" / n).exists() for n in ("m1", "m1_話者分離あり", "m1_パターンB"))


def test_T_M51_two_meetings_in_one_recording(work):
    meeting(work, "rec")
    a = store(work, "rec", body="1on1の会", name="面談", span="0:00-30:00")
    b = store(work, "rec", body="チーム定例", name="定例", span="30:00-1:10:00")
    ia, ib = (archive.read_json(f / "会議情報.json") for f in (a, b))
    assert a != b and ia["音声"] == ib["音声"] == "input/rec.m4a"
    assert (ia["時間の範囲"], ib["時間の範囲"]) == ("0:00-30:00", "30:00-1:10:00")


def test_T_M52_only_specified_meetings_are_copied(work):
    for n in ("m1", "m2", "m3"):
        meeting(work, n, title=n)
    before = snapshot(work / "output_MeetingMinutes")
    store(work, "m2", body="チーム定例")
    assert [archive.read_json(f / "会議情報.json")["会議名"] for f in archive.meetings(root_of(work))] == ["m2"]
    assert snapshot(work / "output_MeetingMinutes") == before


def test_T_M53_move_keeps_file_count_and_stops_when_synced(work, monkeypatch):
    meeting(work, "m1")
    meeting(work, "m2", day="2026年12月02日(水) 10:00-11:00")
    store(work, "m2", body="チーム定例")
    folder = store(work, "m1")
    count = archive.count_files(folder)
    monkeypatch.setattr(archive, "synced", lambda _: True)
    with pytest.raises(SystemExit, match="同期を止めて"):
        archive.move(root_of(work), folder, "チーム定例", sync_paused=False)
    assert folder.exists()
    moved = archive.move(root_of(work), folder, "チーム定例", sync_paused=True)
    assert not folder.exists() and archive.count_files(moved) == count


def test_T_M53_move_refuses_same_body_and_outside_folder(work):
    meeting(work, "m1")
    folder = store(work, "m1", body="チーム定例")
    with pytest.raises(SystemExit, match="もう会議体"):
        archive.move(root_of(work), folder, "チーム定例", sync_paused=True)
    with pytest.raises(SystemExit, match="保管場所の会議のフォルダではありません"):
        archive.move(root_of(work), work / "output_MeetingMinutes" / "m1", "チーム定例", sync_paused=True)
    assert folder.exists() and (work / "output_MeetingMinutes" / "m1").exists()


def test_T_M88_samples_are_not_meetings(work):
    meeting(work, "m1")
    store(work, "m1", body="チーム定例")
    root = root_of(work)
    assert "_sample_会議体" not in archive.bodies(root)
    rows = archive.read_csv(root / archive.INDEX_CSV)
    assert [r["会議体"] for r in rows] == ["チーム定例"]
    assert archive.read_csv(root / archive.ALL_DECISIONS) == []  # サンプルの決定台帳は入らない
    found = bc.candidates(root, archive.meetings(root)[0], setting.DEFAULTS)
    assert all("_sample" not in json.dumps(c, ensure_ascii=False) for c in found["候補"])


# --- 2.8 会議体の候補 ---

def three_bodies(work: Path) -> Path:
    """3つの会議体（メンバーの違うもの）を作り、保管場所を返す。"""
    root = root_of(work)
    for body, people in (("チーム定例", ["P001", "P002", "P003"]), ("顧客定例", ["P001", "P007", "P008"]), ("部の会議", ["P010", "P011"])):
        archive.create_body(root, body, "記録者", メンバー=people, 頻度="週次")
    return root


def test_T_M61_candidates_ignore_minutes_text(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1")
    first = bc.candidates(root, folder, setting.DEFAULTS, date(2026, 12, 1))
    (folder / "evidence_log" / "m1_議事録.md").write_text("まったく別の中身", encoding="utf-8")
    d = docx.Document()
    d.add_paragraph("まったく別の中身")
    d.save(folder / f"{folder.name}_議事録.docx")
    assert bc.candidates(root, folder, setting.DEFAULTS, date(2026, 12, 1)) == first
    assert first["候補"]


def test_T_M62_best_body_comes_first_with_reasons(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    found = bc.candidates(root, store(work, "m1"), setting.DEFAULTS, date(2026, 12, 1))
    ranked = [c for c in found["候補"] if c["種類"] == "入る会議体"]
    assert ranked[0]["会議体"] == "チーム定例" and len(ranked) == 3
    assert all("重なった人" in c["理由"] and isinstance(c["点数"], float) for c in ranked)
    html = br.page(found, {})
    assert "value='その他'" in html and f"value='{bc.NEW_BODY}'" in html


def test_T_M63_different_body_is_flagged(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1", body="部の会議")
    found = bc.candidates(root, folder, setting.DEFAULTS, date(2026, 12, 1))
    assert found["1位"] == "チーム定例" and found["1位と違う"]
    assert archive.read_json(folder / "会議情報.json")["会議体"] == "部の会議"


def test_T_M64_new_body_after_three_similar_meetings(work):
    root = root_of(work)
    for i, day in enumerate(["01", "08", "15"]):
        meeting(work, f"m{i}", title=f"企画の打ち合わせ{i + 1}", day=f"2026年12月{day}日(火) 10:00-11:00", people=["P004", "P005", "P006"])
        folder = store(work, f"m{i}")
        news = [c for c in bc.candidates(root, folder, setting.DEFAULTS)["候補"] if c["種類"] == "新しい会議体"]
        assert bool(news) == (i == 2)
    assert news[0]["名前"] == "企画の打ち合わせ" and news[0]["メンバー"] == ["P004", "P005", "P006"] and news[0]["頻度"] == "週次"


def test_T_M65_definition_fixes(work):
    root = root_of(work)
    archive.create_body(root, "足す", "記録者", メンバー=["P001"], 頻度="週次")
    archive.create_body(root, "外す", "記録者", メンバー=["P001", "P009"], 頻度="週次")
    archive.create_body(root, "頻度", "記録者", メンバー=["P001"], 頻度="週次")
    archive.create_body(root, "終わり", "記録者", メンバー=["P001"], 頻度="週次")
    plans = {"足す": (["01", "08", "15"], [["P001", "P002"], ["P001", "P002"], ["P001"]]),
             "外す": (["01", "08", "15"], [["P001"]] * 3),
             "頻度": (["01", "15", "29"], [["P001"]] * 3),
             "終わり": (["01", "08", "15"], [["P001"]] * 3)}
    for body, (days, people) in plans.items():
        for d, p in zip(days, people, strict=True):
            name = f"{body}{d}"
            meeting(work, name, day=f"2026年12月{d}日(火) 10:00-11:00", people=p)
            store(work, name, body=body)
    fixes = bc.definition_fixes(root, bc.infos(root), setting.DEFAULTS, date(2027, 1, 20))
    got = {(f["会議体"], f["項目"], f["値"]) for f in fixes}
    assert ("足す", "メンバーに足す", "P002") in got
    assert ("外す", "メンバーから外す", "P009") in got
    assert ("頻度", "頻度を直す", "隔週") in got
    assert any(f[0] == "終わり" and f[1] == "終えた日を付ける" for f in got)
    assert not any(f[0] == "終わり" and f[1] != "終えた日を付ける" for f in got)
    assert all(f["項目"] != "終えた日を付ける" for f in bc.definition_fixes(root, bc.infos(root), setting.DEFAULTS, date(2026, 12, 20)))


def open_review(work: Path, folder: Path):
    root = root_of(work)
    bc.save_candidates(root, folder)
    server, url = br.make_server(root, folder, sync_paused=True)
    import threading

    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, url


def post(url: str, path: str, data) -> tuple[int, str]:
    base, _, query = url.partition("?")
    req = urllib.request.Request(f"{base.rstrip('/')}{path}?{query}", data=json.dumps(data).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_T_M66_review_screen_keeps_draft_and_needs_token(work):
    three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1")
    server, url = open_review(work, folder)
    try:
        assert server.server_address[0] == "127.0.0.1"
        draft = {"body": {"choice": "チーム定例", "value": ""}, "items": []}
        assert post(url, "/draft", draft)[0] == 200
        with urllib.request.urlopen(url) as r:
            assert "value='チーム定例' checked" in r.read().decode()
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(url.split("?")[0])
    finally:
        server.shutdown()


def test_T_M55_T_M68_only_confirmed_candidates_are_applied(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1")
    before = {k: v for k, v in snapshot(root).items() if not k.startswith("確認/")}
    bc.save_candidates(root, folder)
    data = archive.read_json(root / "確認" / folder.name / bc.CANDIDATES)
    assert {k: v for k, v in snapshot(root).items() if not k.startswith("確認/")} == before  # 候補を出しただけでは何も変わらない（T-M55）
    archive.create_body(root, "直す先", "記録者", メンバー=["P001"], 頻度="週次")
    data["候補"].append({"種類": "定義の直し", "会議体": "直す先", "項目": "頻度を直す", "値": "月次", "理由": "テスト",
                       "id": "定義の直し|直す先|頻度を直す|月次"})
    data["候補"].append({"種類": "定義の直し", "会議体": "直す先", "項目": "メンバーに足す", "値": "P002", "理由": "テスト",
                       "id": "定義の直し|直す先|メンバーに足す|P002"})
    answers = {"body": {"choice": "チーム定例", "value": ""},
               "items": [{"id": "定義の直し|直す先|頻度を直す|月次", "choice": br.CHOOSE, "value": ""},
                         {"id": "定義の直し|直す先|メンバーに足す|P002", "choice": br.HOLD, "value": ""}]}
    count = archive.count_files(folder)
    message = br.confirm(root, folder, data, answers, sync_paused=True)
    assert message.startswith("確定しました")
    moved = root / "チーム定例" / folder.name
    assert archive.count_files(moved) == count and not folder.exists()
    definition = archive.body_definition(root, "直す先")
    assert definition["頻度"] == "月次" and definition["メンバー"] == ["P001"]  # 保留は反映しない
    assert definition["変更日"] == date.today().isoformat()
    assert any(r["会議体"] == "チーム定例" for r in archive.read_csv(root / archive.INDEX_CSV))


def test_T_M55_bad_new_name_changes_nothing(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1")
    data = bc.candidates(root, folder, setting.DEFAULTS)
    data["候補"].append({"種類": "新しい会議体", "名前": "新しい会", "メンバー": ["P001"], "頻度": "週次", "会議": [folder.name],
                       "id": "新しい会議体|x"})
    before = {k: v for k, v in snapshot(root).items() if not k.startswith("確認/")}
    answers = {"body": {"choice": "チーム定例", "value": ""}, "items": [{"id": "新しい会議体|x", "choice": br.EDIT, "value": "a/b"}]}
    assert "フォルダ名に使えません" in br.confirm(root, folder, data, answers, sync_paused=True)
    assert {k: v for k, v in snapshot(root).items() if not k.startswith("確認/")} == before and folder.exists()


def test_T_M69_history_is_appended(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1")
    first = list(archive.load_history(root)["history"])
    data = bc.candidates(root, folder, setting.DEFAULTS)
    br.confirm(root, folder, data, {"body": {"choice": "チーム定例", "value": ""}, "items": []}, sync_paused=True)
    history = archive.load_history(root)["history"]
    assert history[:len(first)] == first and len(history) > len(first)
    assert all({"at", "by", "meeting", "action", "before", "after"} <= set(h) for h in history)
    assert history[-1]["action"] == "会議を移す" and (history[-1]["before"], history[-1]["after"]) == ("その他", "チーム定例")


def test_T_M70_rejected_never_comes_back_but_held_does(work):
    root = root_of(work)
    archive.create_body(root, "足す", "記録者", メンバー=["P001"], 頻度="週次")
    for d in ("01", "08"):
        meeting(work, f"a{d}", day=f"2026年12月{d}日(火) 10:00-11:00", people=["P001", "P002", "P003"])
        folder = store(work, f"a{d}", body="足す")
    data = bc.candidates(root, folder, setting.DEFAULTS, date(2026, 12, 9))
    fixes = {c["値"]: c for c in data["候補"] if c["種類"] == "定義の直し" and c["項目"] == "メンバーに足す"}
    answers = {"body": {"choice": br.HOLD, "value": ""},
               "items": [{"id": fixes["P002"]["id"], "choice": br.REJECT, "value": ""},
                         {"id": fixes["P003"]["id"], "choice": br.HOLD, "value": ""}]}
    br.confirm(root, folder, data, answers, sync_paused=True)
    meeting(work, "a15", day="2026年12月15日(火) 10:00-11:00", people=["P001", "P002", "P003", "P004"])
    meeting(work, "a22", day="2026年12月22日(火) 10:00-11:00", people=["P001", "P004"])
    store(work, "a15", body="足す")
    folder = store(work, "a22", body="足す")
    again = {c["値"] for c in bc.candidates(root, folder, setting.DEFAULTS, date(2026, 12, 23))["候補"]
             if c["種類"] == "定義の直し" and c["項目"] == "メンバーに足す"}
    assert "P002" not in again and "P003" in again and "P004" in again


def test_T_M70_rejected_end_date_stays_rejected_next_day(work):
    root = root_of(work)
    archive.create_body(root, "終わり", "記録者", メンバー=["P001"], 頻度="週次")
    meeting(work, "e1", people=["P001"])
    folder = store(work, "e1", body="終わり")
    data = bc.candidates(root, folder, setting.DEFAULTS, date(2027, 1, 20))
    end = next(c for c in data["候補"] if c.get("項目") == "終えた日を付ける")
    br.confirm(root, folder, data, {"body": {"choice": br.HOLD, "value": ""}, "items": [{"id": end["id"], "choice": br.REJECT, "value": ""}]},
               sync_paused=True)
    later = bc.candidates(root, folder, setting.DEFAULTS, date(2027, 1, 21))["候補"]
    assert not any(c.get("項目") == "終えた日を付ける" for c in later)


def test_T_M71_settings_change_candidates(work):
    root = three_bodies(work)
    meeting(work, "m1", people=["P001", "P002", "P003"])
    folder = store(work, "m1")
    values = {**setting.DEFAULTS, "body_top_n": 1}
    assert len([c for c in bc.candidates(root, folder, values)["候補"] if c["種類"] == "入る会議体"]) == 1
    with pytest.raises(SystemExit, match="body_top_n"):
        bc.candidates(root, folder, {**setting.DEFAULTS, "body_top_n": 0})


def test_T_M72_hit_rate_is_recorded(work):
    root = three_bodies(work)
    for i in range(5):
        meeting(work, f"m{i}", day=f"2026年12月0{i + 1}日(火) 10:00-11:00", people=["P001", "P002", "P003"])
        folder = store(work, f"m{i}")
        data = bc.candidates(root, folder, setting.DEFAULTS)
        target = "チーム定例" if i < 4 else "部の会議"
        br.confirm(root, folder, data, {"body": {"choice": target, "value": ""}, "items": []}, sync_paused=True)
    assert archive.hit_rate(root) == (4, 5)
    assert "4/5（80%）" in (root / archive.INDEX_HTML).read_text(encoding="utf-8")


# --- 中身を GitHub に上げない守り（REQ-M09・M10） ---

def content_files(root: Path) -> list[str]:
    """記録者が足したことにした中身（外枠以外）を置く。"""
    added = ["チーム定例/会議体の定義.json", "チーム定例/20261201_定例/20261201_定例_議事録.docx",
             "チーム定例/20261201_定例/会議情報.json", "チーム定例/20261201_定例/evidence_log/a.md",
             "管理台帳.csv", "管理台帳.html", "会議の種類.json", "確認/a/候補.json",
             "_sample_会議体/20261201_足した会議/会議情報.json", "_sample_会議体/20260105_サンプルの週次定例/evidence_log/足した.md",
             "_sample_2.csv", "_template/足した.json", "名前だけの会議体/README.md"]
    for a in added:
        (root / a).parent.mkdir(parents=True, exist_ok=True)
        (root / a).write_text("架空の中身\n", encoding="utf-8")
    return added


def test_T_M81_gitignore_keeps_only_frame(tmp_path):
    repo = tmp_path / "repo"
    (repo / "MeetingMinutesFiles").mkdir(parents=True)
    shutil.copy2(ROOT / ".gitignore", repo / ".gitignore")
    for f in archive.FRAME:
        (repo / "MeetingMinutesFiles" / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "MeetingMinutesFiles" / f, repo / "MeetingMinutesFiles" / f)
    added = content_files(repo / "MeetingMinutesFiles")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    out = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=false", "ls-files", "MeetingMinutesFiles"],
                         capture_output=True, text=True, check=True).stdout.split()
    assert set(out) == {f"MeetingMinutesFiles/{f}" for f in archive.FRAME}
    assert not any(f"MeetingMinutesFiles/{a}" in out for a in added)


def test_T_M82_export_writes_only_frame(tmp_path):
    root, dest = tmp_path / "work", tmp_path / "public"
    for f in archive.FRAME:
        (root / "MeetingMinutesFiles" / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "MeetingMinutesFiles" / f, root / "MeetingMinutesFiles" / f)
    content_files(root / "MeetingMinutesFiles")
    ep.export(root, dest, [])
    got = {p.relative_to(dest).as_posix() for p in ep.tree_files(dest)}
    assert got == {f"MeetingMinutesFiles/{f}" for f in archive.FRAME}


def test_T_M83_check_stops_on_content(tmp_path):
    dest = tmp_path / "public"
    for f in archive.FRAME:
        (dest / "MeetingMinutesFiles" / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "MeetingMinutesFiles" / f, dest / "MeetingMinutesFiles" / f)
    assert ep.check(dest, []) == []
    added = content_files(dest / "MeetingMinutesFiles")
    problems = ep.check(dest, [])
    for a in added:
        assert any(p.startswith(f"MeetingMinutesFiles/{a}：保管場所の中身") for p in problems), a


def test_T_M85_frame_has_no_real_names():
    table = ep.load_table(ep.TABLE) if ep.TABLE.exists() else []
    for f in archive.FRAME:
        text = ep.read_text(ROOT / "MeetingMinutesFiles" / f) or (ROOT / "MeetingMinutesFiles" / f).read_text(encoding="utf-8")
        assert not [w for p, _, w in table if p.search(text)], f
        assert "@" not in text, f
    people = {p for f in archive.FRAME if f.endswith(".json")
              for p in json.dumps(archive.read_json(ROOT / "MeetingMinutesFiles" / f), ensure_ascii=False).split('"') if p.startswith("P0")}
    assert people <= {"P001", "P002", "P003", "P004"}  # 架空の人の ID だけ
