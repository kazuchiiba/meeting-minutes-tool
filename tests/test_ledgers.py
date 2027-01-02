"""会議のたびに確認して育てる仕組み（GitHub Issue #36・#34・#101。テスト指示書 17章 T-G01〜T-G09・T-G12・T-G13）。

用語集・人の台帳・声の候補は、一時フォルダに架空のものを作って確かめる（実際の用語集・声は使わない）。
"""

import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html import unescape
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

import app
import check_coverage
import glossary_book
import glossary_tool
import ledger_review
import people_ledger
import setting
import voice_review
from voice_store import LIVE, MATCH, MIC, NEW, UNSURE, load_ledger, read_json, write_json

MEETING = "20261201_架空の定例"
HEADER = ["No.", "正式表記", "意味", "文字起こしでの誤変換例", "説明", "状態"]


def make_glossary(path: Path) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "用語"
    ws.append(HEADER)
    ws.append([1, "サポートデスク", "問い合わせ窓口", "サポデス", "", "確認済"])
    ws.append([2, "古い語", "", "ふるいご", "", "使わない"])
    people = wb.create_sheet("人名")
    people.append(HEADER)
    people.append([1, "山田", "営業", "やまだ", "", "確認済"])
    cand = wb.create_sheet("候補")
    cand.append([*glossary_tool.CANDIDATE_HEADER, glossary_tool.RECOMMEND_HEADER])
    src1 = f"output_MeetingMinutes/{MEETING}/evidence_log/{MEETING}_議事録.md\ntranscripts/x.json"
    src2 = "output_MeetingMinutes/20261208_架空の定例/evidence_log/20261208_架空の定例_議事録.md\ntranscripts/y.json"
    rows = [
        (1, "推定", "クラウドワン", "CloudOne", "<b>行</b>", src1, "用語：製品名"),
        (2, "推定", "クラウドワン", "CloudOne", "行2", src2, ""),  # 次の会議でも出た同じ語
        (3, "人名", "やまだ", "", "行3", src1, "人名：参加者"),
        (4, "頻出語", "ノイズ語", "", "文字起こしに 3 回", src1, "不要：一般語"),
        (5, "頻出語", "あとで", "", "文字起こしに 4 回", src1, ""),
    ]
    for no, kind, heard, guess, line, src, advice in rows:
        cand.append([no, kind, heard, guess, line, src, "2026-12-01", "", "", "", "未確認", "", advice])
    wb.create_sheet("メモ").append(["ほかのシートは変えない"])
    wb.save(path)
    return path


@pytest.fixture
def places(tmp_path):
    voices = tmp_path / "voices"
    folder = voices / "確認" / MEETING
    (folder / "clips").mkdir(parents=True)
    for f in ("a1.wav", "a2.wav", "b1.wav"):
        (folder / "clips" / f).write_bytes(b"RIFF" + f.encode())
    groups = [
        {"id": "V1", "status": UNSURE, "candidate": "山田", "nearest": [["山田", 0.7], ["佐藤", 0.68]], "warnings": ["<i>よく似ています</i>"],
         "type": LIVE, "clips": [{"file": "a1.wav", "start": 1.0, "end": 7.0, "text": "<b>発言</b>", "suspect": False},
                                 {"file": "a2.wav", "start": 30.0, "end": 36.0, "text": "発言2", "suspect": True}]},
        {"id": "V2", "status": NEW, "candidate": "", "nearest": [], "warnings": [], "type": MIC,
         "clips": [{"file": "b1.wav", "start": 50.0, "end": 56.0, "text": "発言3", "suspect": False}]},
    ]
    write_json(folder / "候補.json", {"meeting": MEETING, "speakers": {"SPEAKER_00": {"V1": 2}, "SPEAKER_01": {"V2": 1}},
                                     "groups": groups, "held": [], "pieces": [], "mixed": False, "split": False, "diarization": "x"})
    (voices / "samples").mkdir()
    (voices / "samples" / "P001_前の会議_1.00.wav").write_bytes(b"RIFF")
    write_json(voices / "人の台帳.json", {"people": [
        {"id": "P001", "name": "山田", "samples": [{"file": "samples/P001_前の会議_1.00.wav", "type": LIVE, "meeting": "前の会議", "start": 1.0, "end": 7.0}]},
        {"id": "P002", "name": "佐藤", "samples": []}], "history": []})
    write_json(voices / "特徴.json", {"m": {"samples/P001_前の会議_1.00.wav": [1.0, 0.0]}})
    inbox = tmp_path / "input"
    inbox.mkdir()
    (inbox / f"{MEETING}.m4a").write_bytes(b"x")
    (inbox / f"{MEETING}.会議情報.txt").write_text("会議名: 架空\n記録者: 記録者A\n\n[話者対応表]\nSPEAKER_00: \nSPEAKER_01: \n", encoding="utf-8")
    return app.Places(archive=tmp_path / "なし", transcripts=tmp_path / "transcripts", minutes=tmp_path / "minutes", input=inbox,
                      logs=tmp_path / "logs", glossary=make_glossary(tmp_path / "用語集.xlsx"), voices=voices, private=tmp_path / "private")


@pytest.fixture
def served(places, monkeypatch, tmp_path):
    monkeypatch.setattr(voice_review, "transcript_stem", lambda name: tmp_path / "transcripts" / name / name)
    server, url = app.make_server(places)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield url, url.partition("t=")[2]
    server.shutdown()
    server.server_close()


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def post(url: str, token: str, screen: str, **form) -> str:
    data = urllib.parse.urlencode({"t": token, "r": "user", "p": screen, **form}).encode()
    with urllib.request.urlopen(urllib.request.Request(url.partition("?")[0], data=data)) as r:
        return r.read().decode()


def page(url: str, screen: str, **q) -> str:
    return get(f"{url}&r=user&p={screen}&{urllib.parse.urlencode(q)}")[1]


def sheet_rows(path: Path, sheet: str) -> list[list]:
    return [list(r) for r in load_workbook(path)[sheet].iter_rows(min_row=2, values_only=True)]


def history(places) -> list[dict]:
    return ledger_review.read_history(places.private, limit=None)


# --- 共通の部品と履歴 ---

def test_T_G01_common_review_keeps_undecided_and_needs_all_when_required():
    form = {"c:C1": "用語", "正式表記:C1": " 正式 ", "c:C2": "", "正式表記:C2": "x", "by": ""}
    assert ledger_review.decisions(form, ["C1", "C2", "C3"], ("正式表記",)) == {"C1": {"choice": "用語", "正式表記": "正式"}}
    assert ledger_review.by_of(form) == "記録者"
    view = app.View("tok", "user", "glossary")
    items = [{"id": "C1", "見出し": "<b>語</b>", "詳しく": ["<i>行</i>"], "おすすめ": "用語：理由", "おすすめの値": "用語", "値": {"正式表記": "語"}}]
    box = app.review_box(view, items, "confirm", [("用語", "用語")], [("正式表記", "正式表記", None)])
    assert "<option value=''>未確認のまま</option>" in box.replace(" selected", "")
    assert "<b>語" not in box and "&lt;b&gt;語" in box and "&lt;i&gt;行" in box
    assert "name='c:C1'" in box and "name='正式表記:C1'" in box and "data-advice='用語'" in box and "name=by" in box
    assert "AI のおすすめを選ぶ" in box and "<option value='用語' selected>" not in box  # おすすめは押すまで選ばない
    required = app.review_box(view, items, "voices", [("use", "この人の声")], required=True)
    assert "未確認のまま" not in required and "全部の候補を決めてから" in required
    assert "<option value='' selected>選んでください</option>" in required


def test_T_G02_history_is_appended_and_read_newest_first(tmp_path):
    ledger_review.append_history(tmp_path, "用語集", "足す", "用語：A", "記録者", after="A")
    (tmp_path / ledger_review.HISTORY).open("a", encoding="utf-8").write("壊れた行\n")
    ledger_review.append_history(tmp_path, "人と声の台帳", "直す", "P001", "記録者B", "会議1", "前", "後")
    first = (tmp_path / ledger_review.HISTORY).read_text(encoding="utf-8").splitlines()[0]
    rows = ledger_review.read_history(tmp_path)
    assert [r["操作"] for r in rows] == ["直す", "足す"]
    assert rows[0] | {"日時": ""} == {"日時": "", "台帳": "人と声の台帳", "操作": "直す", "対象": "P001", "会議": "会議1", "確定した人": "記録者B", "前": "前", "後": "後"}
    assert [r["台帳"] for r in ledger_review.read_history(tmp_path, "用語集")] == ["用語集"]
    assert (tmp_path / ledger_review.HISTORY).read_text(encoding="utf-8").splitlines()[0] == first
    assert ledger_review.read_history(tmp_path / "ない") == []


# --- 用語集 ---

def test_T_G03_glossary_screen_add_edit_unuse_restore(served, places):
    url, token = served
    top = page(url, "glossary")  # 最初の画面には一覧も使わない語も出ない（REQ-G04・G18）
    assert "古い語" not in top.split("<main>")[1] and "<h2>用語・人名の一覧</h2>" not in top
    body = page(url, "glossary", f="用語")  # 一覧は、件数を押すか探したときに出る
    assert "サポートデスク" in body and "古い語" not in body and "作成中" not in body.split("<main>")[1]
    assert "古い語" in page(url, "glossary", f="使わない")
    memo = sheet_rows(places.glossary, "メモ")

    assert "「新語」を足しました" in post(url, token, "glossary", op="add", sheet="用語", 正式表記="新語", 意味="意味", 誤変換例="しんご", 説明="", by="記録者B")
    assert sheet_rows(places.glossary, "用語")[-1] == [3, "新語", "意味", "しんご", None, "確認済"]
    for dup in ("新語", "ｻﾎﾟｰﾄﾃﾞｽｸ", ""):  # 同じ語・表記の揺れ・空は足さない
        before = places.glossary.read_bytes()
        assert "U306" in post(url, token, "glossary", op="add", sheet="人名", 正式表記=dup)
        assert places.glossary.read_bytes() == before
    assert "直しました" in post(url, token, "glossary", op="edit", e="用語:2:サポートデスク", 正式表記="サポートデスク", 意味="窓口", 誤変換例="サポデス、さぽです", 説明="")
    assert sheet_rows(places.glossary, "用語")[0][:4] == [1, "サポートデスク", "窓口", "サポデス、さぽです"]
    assert "使わないにしました" in post(url, token, "glossary", op="unuse", e="用語:2:サポートデスク")
    assert sheet_rows(places.glossary, "用語")[0][5] == "使わない"
    assert "使うに戻しました" in post(url, token, "glossary", op="restore", e="用語:2:サポートデスク")
    assert sheet_rows(places.glossary, "用語")[0][5] == "確認済"
    assert "U306" in post(url, token, "glossary", op="edit", e="用語:99:x", 正式表記="x")
    before = places.glossary.read_bytes()  # 画面を開いた後に行が動き、同じ行に別の語があるとき
    assert "U306" in post(url, token, "glossary", op="unuse", e="用語:3:サポートデスク")
    assert places.glossary.read_bytes() == before
    assert sheet_rows(places.glossary, "メモ") == memo
    assert len(list((places.private / "old").glob("用語集_*.xlsx"))) == 4  # 書くたびに前の用語集を写す
    assert [h["操作"] for h in history(places)] == ["戻す", "消す（使わない）", "直す", "足す"]
    assert history(places)[-1]["確定した人"] == "記録者B"
    shown = page(url, "glossary")
    assert "変更の履歴" in shown and "記録者B" in shown


def test_T_G04_glossary_candidates_grouped_and_only_decided_applied(served, places):
    url, token = served
    groups = glossary_book.pending(places.glossary)
    assert [(g["文字起こしでの表記"], g["出た会議の数"]) for g in groups] == [("クラウドワン", "2"), ("やまだ", "1"), ("ノイズ語", "1"), ("あとで", "1")]
    body = page(url, "glossary")
    assert "&lt;b&gt;行" in body and "<b>行" not in body and "未確認のまま" in body and "data-advice='用語'" in body
    ids = {g["文字起こしでの表記"]: g["ID"] for g in groups}
    before = places.glossary.read_bytes()
    assert "何も変えませんでした" in post(url, token, "glossary", op="confirm")
    assert places.glossary.read_bytes() == before
    assert "U306" in post(url, token, "glossary", op="confirm", **{f"c:{ids['クラウドワン']}": "用語", f"正式表記:{ids['クラウドワン']}": ""})
    with pytest.raises(glossary_book.ToolError, match="U306"):  # 開き直す前の画面から、もう確定した候補を送ったとき
        glossary_book.confirm({"C999": {"choice": "用語", "正式表記": "x"}}, path=places.glossary, private=places.private)
    assert places.glossary.read_bytes() == before

    message = post(url, token, "glossary", op="confirm", by="記録者B", **{
        f"c:{ids['クラウドワン']}": "用語", f"正式表記:{ids['クラウドワン']}": "CloudOne", f"意味:{ids['クラウドワン']}": "製品",
        f"c:{ids['やまだ']}": "人名", f"正式表記:{ids['やまだ']}": "山田",
        f"c:{ids['ノイズ語']}": "不要"})
    assert "確定しました（新しい行 1、不要 1）" in message or "新しい行 1" in message
    terms, names = sheet_rows(places.glossary, "用語"), sheet_rows(places.glossary, "人名")
    assert terms[-1][:4] == [3, "CloudOne", "製品", "クラウドワン"] and terms[-1][5] == "確認済"
    assert len(names) == 1 and names[0][3] == "やまだ"  # 誤変換例にもうあるので、行も誤変換例も増やさない
    cand = sheet_rows(places.glossary, "候補")
    assert [r[10] for r in cand] == ["確認済", "確認済", "確認済", "確認済", "未確認"]  # 同じ語の2行とも確定。決めなかった語は残る
    assert [r[7] for r in cand[:4]] == ["用語", "用語", "人名", "不要"] and all("記録者B" in r[11] for r in cand[:4])
    with pytest.raises(glossary_book.ToolError, match="U306"):  # 確定した後に、開き直す前の画面から同じ候補をもう一度送ったとき
        glossary_book.confirm({ids["クラウドワン"]: {"choice": "用語", "正式表記": "CloudOne"}}, path=places.glossary, private=places.private)
    assert [g["文字起こしでの表記"] for g in glossary_book.pending(places.glossary)] == ["あとで"]
    assert {h["操作"] for h in history(places)} == {"候補から足す", "誤変換例を足す", "不要にする"}


def test_T_G04_candidate_adds_misread_to_existing_entry(places):
    glossary_book.add("人名", "佐藤", path=places.glossary, private=places.private)
    ids = {g["文字起こしでの表記"]: g["ID"] for g in glossary_book.pending(places.glossary)}
    count = glossary_book.confirm({ids["あとで"]: {"choice": "人名", "正式表記": "ｻﾄｳ".replace("ｻﾄｳ", "佐藤"), "意味": ""}},
                                  path=places.glossary, private=places.private)
    assert count["誤変換例に追加"] == 1
    assert sheet_rows(places.glossary, "人名")[-1][1:4] == ["佐藤", None, "あとで"]
    ids = {g["文字起こしでの表記"]: g["ID"] for g in glossary_book.pending(places.glossary)}  # もう一方のシートにある語
    glossary_book.confirm({ids["ノイズ語"]: {"choice": "人名", "正式表記": "サポートデスク", "意味": ""}}, path=places.glossary, private=places.private)
    assert sheet_rows(places.glossary, "用語")[0][3] == "サポデス、ノイズ語" and len(sheet_rows(places.glossary, "人名")) == 2


def glossary_cards(body: str) -> dict[str, tuple[int, str, bool]]:
    """用語集の画面の件数：{見せる文字: (件数, リンク, 今押しているか)}。"""
    found = re.findall(r"<a class=card href='([^']*)'( aria-current=true)?><div class=n>(\d+)</div><div class=l>([^<]*)</div></a>", body)
    return {label: (int(n), unescape(href), bool(on)) for href, on, n, label in found}


def first_column(body: str) -> list[str]:
    """画面に出ている表の、行ごとの最初のセル（変更の履歴も含む）。"""
    return re.findall(r"<tr><td>(.*?)</td>", body.split("<main>")[1])


def form_values(body: str, op: str) -> dict[str, str]:
    """画面にあるフォーム（op で見分ける）の、隠した値。画面から送るのと同じものを送るために使う。"""
    form = next(f for f in re.findall(r"<form .*?</form>", body, re.S) if f"name=op value='{op}'" in f)
    return {k: unescape(v) for k, v in re.findall(r"<input type=hidden name=(\w+) value='([^']*)'>", form) if k not in ("t", "r", "p")}


SECTIONS = ("追加の候補を確定する", "用語・人名を探す", "語を足す", "変更の履歴")  # 最初の画面には語の一覧を出さない（REQ-G18）


def sections(body: str) -> list[str]:
    return [s for s in (*SECTIONS, "用語・人名の一覧") if f"<h2>{s}</h2>" in body]


def test_T_G13_glossary_counts_open_only_their_rows(served, places):
    url, _ = served
    glossary_book.add("用語", "新語", path=places.glossary, private=places.private)
    base = url.partition("?")[0]
    top = page(url, "glossary")
    assert sections(top) == list(SECTIONS)
    counts = glossary_cards(top)
    assert {k: v[0] for k, v in counts.items()} == {"使っている用語": 2, "使っている人名": 1, "使わない語": 1, "未確認の候補": 4}
    assert not any(on for _, _, on in counts.values())
    words = {"使っている用語": ("サポートデスク", "新語"), "使っている人名": ("山田",), "使わない語": ("古い語",),
             "未確認の候補": ("クラウドワン", "やまだ", "ノイズ語", "あとで")}
    for label, (n, href, _) in counts.items():
        body = get(base + href)[1]
        assert len(first_column(body)) == n  # 件数と、出る行の数が同じ
        assert sections(body) == ["追加の候補を確定する" if label == "未確認の候補" else "用語・人名の一覧"]
        for owner, expected in words.items():
            for w in expected:
                cell = f"<b>{w}（" if owner == "未確認の候補" else f"<td>{w}</td>"
                assert (cell in body) == (owner == label), (label, w)
        assert f"「{label}」の {n} 件だけを出しています" in body
        now = glossary_cards(body)
        assert {k: v[0] for k, v in now.items()} == {k: v[0] for k, v in counts.items()}
        assert [k for k, v in now.items() if v[2]] == [label]
        assert sections(get(base + now[label][1])[1]) == list(SECTIONS)  # もう一度押すと元の画面
        back = unescape(re.search(r"<a href='([^']*)'>全部を出す</a>", body)[1])
        assert sections(get(base + back)[1]) == list(SECTIONS)
    assert sections(page(url, "glossary", f="ない値")) == list(SECTIONS)
    assert glossary_cards(page(url, "people")) == {} and "<div class=card>" in page(url, "people")


def add_candidate_rows(path: Path, rows: list[tuple[str, str, str]]) -> None:
    """「候補」シートに未確認の候補を足す：(種類, 文字起こしでの表記, 推定した表記)。見直しの直しは登録先を「用語」にする。"""
    wb = load_workbook(path)
    ws = wb["候補"]
    src = f"output_MeetingMinutes/{MEETING}/evidence_log/{MEETING}_議事録.md"
    for kind, heard, guess in rows:
        target = "用語" if kind == glossary_book.REVISED else ""
        ws.append([ws.max_row, kind, heard, guess, "行", src, "2026-12-01", target, "", "", "未確認", "", ""])
    wb.save(path)


def shown_candidates(body: str) -> tuple[list[str], list[str]]:
    """画面に出ている候補：(追加の候補の文字起こしでの表記, 見直しの候補の直した先)。"""
    return re.findall(r"<b>([^<（]+)（", body), re.findall(r"<b>[^<]* → ([^<]+)</b> <span class=st>見直した議事録から", body)


def test_T_G22_candidates_are_shown_in_parts(served, places, monkeypatch):
    url, token = served
    monkeypatch.setattr(app, "load", lambda path=None: {**setting.DEFAULTS, "glossary_page_size": 5})
    add_candidate_rows(places.glossary, [(glossary_book.REVISED, "ひのせいさくしょ", "日野製作所")] + [("頻出語", f"語{n:02}", "") for n in range(1, 8)]
                       + [(glossary_book.REVISED, "さぽでく", "サポートデスク"), ("頻出語", "最後の語", "")])
    waiting = glossary_book.pending(places.glossary)
    others = [g["文字起こしでの表記"] for g in waiting if g["種類"] != glossary_book.REVISED]  # 古い順
    revised = [g["推定した表記"] for g in waiting if g["種類"] == glossary_book.REVISED]
    assert len(others) == 12 and revised == ["日野製作所", "サポートデスク"]
    base = url.partition("?")[0]
    for query in ({}, {"f": "候補"}):
        seen, body = [], page(url, "glossary", **query)
        assert glossary_cards(body)["未確認の候補"][0] == len(others) + len(revised)
        while True:
            part, shown_revised = shown_candidates(body)
            start = len(seen)
            assert 0 < len(part) <= 5 and part == others[start:start + len(part)]  # 古い順に区切る
            assert shown_revised == revised  # 見直しの候補は、どの区切りでも全部出る
            assert f"追加の候補 12 件のうち、{start + 1}〜{start + len(part)} 件目を出しています" in body
            assert ("前の候補" in body) == (start > 0)
            seen += part
            if "次の候補" not in body:
                break
            body = get(base + unescape(re.search(r"<a href='([^']*)'>次の候補</a>", body)[1]))[1]
        assert seen == others and len(seen) + len(revised) == glossary_cards(body)["未確認の候補"][0]
        back = get(base + unescape(re.search(r"<a href='([^']*)'>前の候補</a>", body)[1]))[1]
        assert shown_candidates(back)[0] == others[5:10]
    for wrong in ("x", "-1", "999", "5.0", "²", "①", "５", "9" * 5000):
        assert shown_candidates(page(url, "glossary", cs=wrong))[0] == others[:5]
    last = page(url, "glossary", cs="10")
    for form in re.findall(r"<form .*?</form>", last, re.DOTALL):  # 区切りの値が、候補の ID（c）とぶつからない
        names = re.findall(r"<input type=hidden name=(\w+)", form)
        assert len(names) == len(set(names)), names
    form = form_values(last, "confirm")
    assert form["cs"] == "10"
    ids = {g["文字起こしでの表記"]: g["ID"] for g in waiting}
    saved = post(url, token, "glossary", **form, **{f"c:{ids[others[10]]}": glossary_book.NOT_NEEDED})
    assert "確定しました" in saved and "追加の候補 11 件のうち、11〜11 件目を出しています" in saved  # 確定した後も同じ区切り
    unneeded = form_values(saved, "unneeded")
    assert unneeded["cs"] == "10" and unneeded["c"] == ids["ひのせいさくしょ"]
    saved = post(url, token, "glossary", **unneeded)
    assert shown_candidates(saved) == ([others[11]], ["サポートデスク"]) and "11〜11 件目" in saved
    ok = form_values(saved, "revised")
    saved = post(url, token, "glossary", **ok, sheet="用語", 正式表記="サポートデスク", 誤変換例="さぽでく", 意味="", by="記録者B")
    assert "用語集に入れました" in saved and shown_candidates(saved) == ([others[11]], []) and "11〜11 件目" in saved


def test_T_G23_words_are_searched_before_listing(served, places, monkeypatch):
    url, token = served
    glossary_book.add("用語", "CloudOne", "製品", "くらうどわん", "社内の基盤の説明", path=places.glossary, private=places.private)
    top = page(url, "glossary")
    assert "<h2>用語・人名の一覧</h2>" not in top and "<h2>用語・人名を探す</h2>" in top and "name=q" in top
    assert "<td>サポートデスク</td>" not in top and "古い語" not in top.split("<main>")[1]  # 最初の画面には一覧も使わない語も出ない
    for words, expected in (("サポート", {"サポートデスク"}), ("窓口", {"サポートデスク"}), ("さぽです", set()), ("サポデス", {"サポートデスク"}),
                            ("ｻﾎﾟｰﾄ", {"サポートデスク"}), ("営業", {"山田"}), ("ふるいご", {"古い語"}), ("ない文字", set()),
                            ("基盤の説明", {"CloudOne"}), ("cloudone", {"CloudOne"}), ("ＣＬＯＵＤ", {"CloudOne"}), ("S", set())):
        body = page(url, "glossary", q=words)
        listed = set(re.findall(r"<tr><td>(?:用語|人名)</td><td>[^<]*</td><td>([^<]*)</td>", body))
        assert listed == expected, words
        assert f"を含む語は {len(expected)} 件です" in body
        if not expected:
            assert "当てはまる語はありません" in body
    assert "<h2>用語・人名の一覧</h2>" not in page(url, "glossary", q="  ")
    tag = page(url, "glossary", q="<b>")
    assert "<b>" not in tag.split("<main>")[1].split("<h2>用語・人名を探す</h2>")[1].split("<h2>語を足す</h2>")[0] and "&lt;b&gt;" in tag
    body = page(url, "glossary", q="サポート")
    edit = unescape(re.search(r"サポートデスク</td>.*?<a href='([^']*)'>直す</a>", body)[1])
    assert "q=" in edit
    picked = get(url.partition("?")[0] + edit)[1]
    form = form_values(picked, "edit")
    assert form["q"] == "サポート"
    saved = post(url, token, "glossary", **form, 正式表記="サポートデスク", 意味="窓口", 誤変換例="", 説明="")
    assert "直しました" in saved and "<td>サポートデスク</td>" in saved and "を含む語は 1 件です" in saved  # 直した後も同じ検索の一覧
    for op, done in (("unuse", "使わないにしました"), ("restore", "使うに戻しました")):
        saved = post(url, token, "glossary", **{**form_values(picked, "unuse"), "op": op})
        assert done in saved and "<td>サポートデスク</td>" in saved and "を含む語は 1 件です" in saved
    assert len(first_column(page(url, "glossary", f="用語"))) == 2  # 件数を押した画面は今までどおり
    monkeypatch.setattr(app, "load", lambda path=None: {**setting.DEFAULTS, "glossary_page_size": 5})
    add_candidate_rows(places.glossary, [("頻出語", f"語{n:02}", "") for n in range(1, 8)])
    body = page(url, "glossary", cs="5", q="サポート")  # 後ろの区切りを開いたまま探して直す
    assert "6〜" in body
    form = form_values(get(url.partition("?")[0] + unescape(re.search(r"サポートデスク</td>.*?<a href='([^']*)'>直す</a>", body)[1]))[1], "edit")
    assert form["cs"] == "5" and form["q"] == "サポート"
    saved = post(url, token, "glossary", **form, 正式表記="サポートデスク", 意味="問い合わせ窓口", 誤変換例="", 説明="")
    assert "直しました" in saved and "6〜" in saved and "を含む語は 1 件です" in saved


def test_T_G24_glossary_is_read_only_when_changed(served, places, monkeypatch):
    url, token = served
    opened, real = [], glossary_book.load_workbook
    monkeypatch.setattr(glossary_book, "load_workbook", lambda path, **k: opened.append(Path(path)) or real(path, **k))
    glossary_book._read_entries.cache_clear()
    glossary_book._read_pending.cache_clear()
    page(url, "glossary")
    first = len(opened)
    assert first == 2  # 語の一覧と候補のまとめで1回ずつ
    page(url, "glossary")
    page(url, "glossary", f="用語")
    assert len(opened) == first
    post(url, token, "glossary", op="add", sheet="用語", 正式表記="新語", 意味="", 誤変換例="", 説明="")
    assert "新語" in page(url, "glossary", q="新語").split("<h2>用語・人名の一覧</h2>")[1]
    wb = real(places.glossary)  # 別のプログラムで書き換える
    wb["候補"].append([9, "頻出語", "外から足した語", "", "行", "x", "2026-12-01", "", "", "", "未確認", "", ""])
    wb.save(places.glossary)
    assert "外から足した語" in page(url, "glossary")
    rows = glossary_book.entries(places.glossary)
    rows[0]["正式表記"] = "書き換え"
    rows.clear()
    groups = glossary_book.pending(places.glossary)
    groups[0]["rows"].append(999)
    assert glossary_book.entries(places.glossary)[0]["正式表記"] == "サポートデスク" and 999 not in glossary_book.pending(places.glossary)[0]["rows"]


def test_T_G13_filter_stays_after_saving(served, places):
    url, token = served

    def check(body: str, label: str, n: int) -> None:
        assert [(k, v[0]) for k, v in glossary_cards(body).items() if v[2]] == [(label, n)]
        assert len(first_column(body)) == n and len(sections(body)) == 1

    body = page(url, "glossary", f="候補")
    form = form_values(body, "confirm")
    failed = post(url, token, "glossary", **form, **{"c:C2": "用語", "正式表記:C2": ""})  # 受け付けない確定
    assert "U306" in failed
    check(failed, "未確認の候補", 4)
    saved = post(url, token, "glossary", **form, **{"c:C2": "用語", "正式表記:C2": "CloudOne"})
    assert "確定しました" in saved
    check(saved, "未確認の候補", 3)

    body = page(url, "glossary", f="用語")
    edit = unescape(re.search(r"サポートデスク</td>.*?<a href='([^']*)'>直す</a>", body)[1])
    body = get(url.partition("?")[0] + edit)[1]  # 一覧の「直す」を押しても、絞り込みが残る
    check(body, "使っている用語", 2)
    values = {"正式表記": "サポートデスク", "意味": "窓口", "誤変換例": "", "説明": ""}
    saved = post(url, token, "glossary", **form_values(body, "edit"), **values)
    assert "直しました" in saved
    check(saved, "使っている用語", 2)
    saved = post(url, token, "glossary", **form_values(body, "unuse"))
    assert "使わないにしました" in saved
    check(saved, "使っている用語", 1)
    saved = post(url, token, "glossary", **form_values(saved, "restore"))
    assert "使うに戻しました" in saved
    check(saved, "使っている用語", 2)

    post(url, token, "glossary", op="restore", e="用語:3:古い語")
    none = page(url, "glossary", f="使わない")
    check(none, "使わない語", 0)
    assert "使わない語はありません。" in none


def test_T_G05_unused_terms_are_not_used(places, monkeypatch, capsys):
    monkeypatch.setattr(check_coverage, "GLOSSARY", places.glossary)
    pairs, official = check_coverage.load_glossary()
    assert ("サポデス", "サポートデスク") in pairs and all("古い語" not in p for p in pairs) and "古い語" not in official
    monkeypatch.setattr(glossary_tool, "GLOSSARY", places.glossary)
    glossary_tool.dump()
    out = capsys.readouterr().out
    assert "サポートデスク" in out and "古い語" not in out
    monkeypatch.setattr(setting, "GLOSSARY", places.glossary)
    words, _ = setting.whisper_hotwords(None, {**setting.DEFAULTS, "whisper_glossary": setting.GIVE})
    assert "サポートデスク" in words and "古い語" not in words


# --- 人と声の台帳 ---

def test_T_G06_people_screen_add_edit_unuse_restore(served, places):
    url, token = served
    body = page(url, "people")
    assert "山田" in body and "P002" in body and "作成中" not in body.split("<main>")[1]
    assert "P003 を足しました" in post(url, token, "people", op="add", 氏名="高橋さん", 所属="<b>部</b>", 役割="")
    added = load_ledger(places.voices)["people"][-1]
    assert (added["name"], added["org"], added["samples"]) == ("高橋", "<b>部</b>", [])
    assert "&lt;b&gt;部" in page(url, "people") and "<b>部" not in page(url, "people")
    for name in ("高橋", "", "山田様"):
        before = (places.voices / "人の台帳.json").read_bytes()
        assert "U306" in post(url, token, "people", op="add", 氏名=name)
        assert (places.voices / "人の台帳.json").read_bytes() == before
    assert "直しました" in post(url, token, "people", op="edit", e="P002", 氏名="佐藤", 所属="総務", 役割="司会")
    assert load_ledger(places.voices)["people"][1] | {"samples": []} == {"id": "P002", "name": "佐藤", "samples": [], "org": "総務", "role": "司会"}
    assert "使わないにしました" in post(url, token, "people", op="unuse", e="P001")
    assert people_ledger.people(places.voices)[0]["状態"] == "使わない"
    assert len(load_ledger(places.voices)["people"][0]["samples"]) == 1  # 声は消えない
    assert "使うに戻しました" in post(url, token, "people", op="restore", e="P001")
    assert [h["操作"] for h in history(places)] == ["戻す", "消す（使わない）", "直す", "足す"]


def test_T_G06_unused_people_are_not_compared(places):
    voice_match = pytest.importorskip("voice_match")
    people_ledger.set_state("P001", "使わない", voices=places.voices, private=places.private)
    assert voice_match.reference_vectors(places.voices, lambda x: [1.0, 0.0], "別の会議") == {}
    people_ledger.set_state("P001", "使う", voices=places.voices, private=places.private)
    write_json(places.voices / "特徴.json", {voice_match.MODEL: {"samples/P001_前の会議_1.00.wav": [1.0, 0.0]}})
    assert set(voice_match.reference_vectors(places.voices, lambda x: [1.0, 0.0], "別の会議")) == {("山田", LIVE)}


def test_T_G07_voice_candidates_listed_heard_and_confirmed(served, places):
    url, token = served
    assert people_ledger.reviews(places.voices)[0] | {} == {"会議": MEETING, "声の数": "2", UNSURE: "1", NEW: "1", MATCH: "0", "状態": "未確認"}
    body = page(url, "people", v=MEETING)
    voices_part = body.split("の声</h3>")[1].split("人の一覧")[0]
    assert "この会議の声を確定" in body and "未確認のまま" not in voices_part and "選んでください" in voices_part
    assert "&lt;b&gt;発言" in body and "&lt;i&gt;よく似ています" in body and "別の人の声に近い区間" in body
    assert "山田さん？（V1・迷う）" in voices_part and "名前の分からない声（V2・新しい）" in voices_part
    assert voices_part.count("<audio ") == 3 and "value='山田'" in voices_part
    clip = f"{url.partition('?')[0]}clip?{urllib.parse.urlencode({'t': token, 'm': MEETING, 'f': 'a1.wav'})}"
    with urllib.request.urlopen(clip) as r:
        assert r.status == 200 and r.read() == b"RIFFa1.wav"
    for bad in ({"t": token, "m": MEETING, "f": "../候補.json"}, {"t": token, "m": "..", "f": "a1.wav"}, {"t": "x", "m": MEETING, "f": "a1.wav"}):
        assert get(f"{url.partition('?')[0]}clip?{urllib.parse.urlencode(bad)}")[0] == 404
    assert "U101" in page(url, "people", v="ない会議")

    before = (places.voices / "人の台帳.json").read_bytes()
    assert "U304" in post(url, token, "people", op="voices", v=MEETING, **{"c:V1": "use", "氏名:V1": "山田", "音の種類:V1": LIVE})
    assert "U304" in post(url, token, "people", op="voices", v=MEETING, **{"c:V1": "use", "氏名:V1": "", "c:V2": "skip"})
    assert (places.voices / "人の台帳.json").read_bytes() == before
    time.sleep(0.01)
    message = post(url, token, "people", op="voices", v=MEETING, by="記録者B",
                   **{"c:V1": "use", "氏名:V1": "山田", "音の種類:V1": MIC, "c:V2": "skip", "氏名:V2": ""})
    assert "確定しました" in message
    yamada = load_ledger(places.voices)["people"][0]
    assert [(s["meeting"], s["type"], s["start"]) for s in yamada["samples"]][1:] == [(MEETING, MIC, 1.0)]  # 別の人に近い区間は入れない
    assert "SPEAKER_00: 山田（声で確認）" in (places.input / f"{MEETING}.会議情報.txt").read_text(encoding="utf-8")
    assert people_ledger.reviews(places.voices)[0]["状態"] == "確定済"
    assert [(h["操作"], h["会議"]) for h in history(places)] == [("声を使わない", MEETING), ("声を確定", MEETING)]


def test_T_G07_voices_are_not_added_to_unused_people(served, places):
    url, token = served
    people_ledger.set_state("P001", "使わない", voices=places.voices, private=places.private)
    before = (places.voices / "人の台帳.json").read_bytes()
    message = post(url, token, "people", op="voices", v=MEETING, **{"c:V1": "use", "氏名:V1": "山田", "c:V2": "skip"})
    assert "U304" in message and "使わない" in message
    assert (places.voices / "人の台帳.json").read_bytes() == before


def test_T_G12_registered_voices_can_be_heard(served, places):
    url, token = served
    body = page(url, "people", e="P001")
    assert "P001 の登録した声（1）" in body and f"<td>前の会議</td><td>00:00:01〜00:00:07</td><td>{LIVE}</td>" in body
    voice = f"{url.partition('?')[0]}voice?" + urllib.parse.urlencode({"t": token, "p": "P001", "f": "samples/P001_前の会議_1.00.wav"})
    assert "<audio controls preload=none src='" + voice.partition("/voice")[2].join(["voice", ""]) + "'" in body.replace("&amp;", "&")
    with urllib.request.urlopen(voice) as r:
        assert r.status == 200 and r.read() == b"RIFF"
    for bad in ({"t": token, "p": "P002", "f": "samples/P001_前の会議_1.00.wav"},  # ほかの人の声
                {"t": token, "p": "P001", "f": "人の台帳.json"}, {"t": token, "p": "P001", "f": "../voices/人の台帳.json"},
                {"t": token, "p": "P999", "f": "samples/P001_前の会議_1.00.wav"}, {"t": "x", "p": "P001", "f": "samples/P001_前の会議_1.00.wav"}):
        assert get(f"{url.partition('?')[0]}voice?{urllib.parse.urlencode(bad)}")[0] == 404
    assert "登録した声はまだありません" in page(url, "people", e="P002")


def test_T_G08_erase_voice_recordings_on_request(served, places):
    url, token = served
    sample = places.voices / "samples" / "P001_前の会議_1.00.wav"
    assert "U306" in post(url, token, "people", op="erase", e="P001", asked="本人")  # 確かめの印がない
    assert "U306" in post(url, token, "people", op="erase", e="P001", asked="山田", sure="1")  # 求めた人は区分で選ぶ
    assert sample.exists()
    assert "1 件消し" in post(url, token, "people", op="erase", e="P001", asked="本人", sure="1")
    assert not sample.exists() and load_ledger(places.voices)["people"][0]["samples"] == []
    assert read_json(places.voices / "特徴.json") == {"m": {}}
    record = (places.voices / people_ledger.ERASED).read_text(encoding="utf-8")
    line = json.loads(record.splitlines()[0])
    assert set(line) == {"日時", "人のID", "録音", "求め", "消した人"} and line["人のID"] == "P001" and "山田" not in record
    assert "U306" in post(url, token, "people", op="erase", e="P001", asked="本人", sure="1")  # もう声がない


def test_T_G08_erase_also_removes_the_same_clip_in_candidates(served, places):
    url, token = served
    post(url, token, "people", op="voices", v=MEETING, **{"c:V1": "use", "氏名:V1": "山田", "c:V2": "skip"})
    clip = places.voices / "確認" / MEETING / "clips" / "a1.wav"
    assert clip.exists()
    assert "3 件消し" in post(url, token, "people", op="erase", e="P001", asked="本人の代理", sure="1")  # 登録した2つと、候補に残る同じ発言の音声
    data = read_json(places.voices / "確認" / MEETING / "候補.json")
    assert not clip.exists() and "a1.wav" not in json.dumps(data)
    assert not list((places.voices / "samples").glob("P001_*"))
    assert get(f"{url.partition('?')[0]}clip?{urllib.parse.urlencode({'t': token, 'm': MEETING, 'f': 'a1.wav'})}")[0] == 404


def test_T_G09_commands_print_same_rows_as_screens(served, places, monkeypatch, capsys):
    url, _ = served
    monkeypatch.setattr(glossary_book, "GLOSSARY", places.glossary)
    monkeypatch.setattr(people_ledger, "VOICES", places.voices)
    for module, command, columns, screen, key in (
            (glossary_book, "list", glossary_book.ENTRY_COLUMNS, "glossary", "正式表記"),
            (glossary_book, "candidates", glossary_book.CANDIDATE_COLUMNS, "glossary", "文字起こしでの表記"),
            (people_ledger, "list", people_ledger.PEOPLE_COLUMNS, "people", "氏名"),
            (people_ledger, "pending", people_ledger.PENDING_COLUMNS, "people", "会議")):
        monkeypatch.setattr("sys.argv", [module.__name__, command])
        module.main()
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].split("\t") == columns
        if command != "candidates":  # 候補は表ではなく確定の部品に並ぶので、値だけを比べる
            assert all(f"<th>{c}</th>" in page(url, screen, f="用語") for c in columns)
        shown = "".join(page(url, screen, **q) for q in ({}, {"f": "用語"}, {"f": "人名"}, {"f": "使わない"}))  # 語の一覧は、件数を押した画面に出る
        values = [line.split("\t")[columns.index(key)] for line in lines[1:]]
        assert values and all(v in shown for v in values)
    assert len(glossary_book.entries(places.glossary)) == 3


def test_T_G10_files_are_written_only_locally():
    for name in ("ledger_review.py", "glossary_book.py", "people_ledger.py"):
        text = (Path(app.__file__).parent / name).read_text(encoding="utf-8")
        assert not any(word in text for word in ("urllib", "requests", "http", "socket", "smtplib"))


def test_T_U57_picked_row_of_the_ledgers_is_marked(served):
    url, token = served
    for screen, keys in (("glossary", ("e",)), ("people", ("e", "v"))):
        listed = page(url, screen, **({"f": "用語"} if screen == "glossary" else {}))  # 用語集の一覧は、件数を押すと出る
        assert "id=picked" not in listed
        for key in keys:
            query, _, place = html.unescape(re.search(rf"<a href='([^']*&amp;{key}=[^']*)'", listed).group(1)).partition("#")
            assert place == "picked" and get(url.partition("?")[0] + query)[1].count("id=picked") == 1
            assert "id=picked" not in page(url, screen, **{key: "ない"})
