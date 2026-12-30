"""見直した議事録から用語集の候補を出す仕組み（GitHub Issue #125。テスト指示書 17章 T-G15〜T-G19）。

下書き・Word・用語集は、一時フォルダに架空のものを作って確かめる（手元の議事録と用語集は使わない）。
"""

import copy
import io
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from openpyxl import load_workbook
from test_ledgers import (  # noqa: F401  places・served は pytest の fixture
    get,
    history,
    page,
    places,
    post,
    served,
    sheet_rows,
)

import archive
import glossary_book
import glossary_revise
import make_docx
import setting
from errors import ToolError

NAME = "20261215_架空の会議"
DRAFT = """# 架空の会議
| 日時 | 2026年12月15日(火) 10:00-10:30 |
| 参加者 | 記録者A / 記録者B |
【会議要旨】
- クラウドワンの導入を進める。
【TODO】
- 手順書を直す（担当：山田、期限：12/20）
【会議内容】
## 導入/説明：クラウドワンの使い方
クラウドワンを来月から使う。(山田)
  樋野製作所に見積もりを頼む。(佐藤)
マイクロン【推定：「まいころん」】の費用は 120 万円になる。(山田)
さくらい【聞き取り不明：「さくらい」】に連絡する。(山田)
窓口はサポデクに一本化する。(佐藤)
会議室の予約は総務が行う。(山田)
サポートデスクの人数を確認する。(佐藤)
手順を検討してから始める。(山田)
> 音声の後半は聞き取りにくい
"""
VALUES = dict(setting.DEFAULTS)


@pytest.fixture
def meeting(places):  # noqa: F811
    """架空の会議の下書きと、そこから作った Word。返すのは会議フォルダ。"""
    folder = places.minutes / NAME
    md = folder / "evidence_log" / f"{NAME}_議事録.md"
    md.parent.mkdir(parents=True)
    md.write_text(DRAFT, encoding="utf-8")
    make_docx.build(md)
    return folder


def revise(folder: Path, out: Path, *changes: tuple[str, str], add: tuple[str, ...] = (), drop: str = "") -> Path:
    """会議フォルダの Word の文を直して、別の名前で保存する（記録者の見直しの代わり）。"""
    doc = Document(str(folder / f"{NAME}_議事録.docx"))
    done = set()
    for p in list(doc.paragraphs):
        text = p.text
        for old, new in changes:
            if old in text:
                text = text.replace(old, new)
                done.add(old)
        if text != p.text:
            for r in p.runs[1:]:
                r._r.getparent().remove(r._r)
            p.runs[0].text = text
        if drop and drop in text:
            p._p.getparent().remove(p._p)
    assert done == {old for old, _ in changes}
    last = next(p for p in doc.paragraphs if "してから始める" in p.text)
    for line in reversed(add):
        el = copy.deepcopy(last._p)
        last._p.addnext(el)
        next(p for p in doc.paragraphs if p._p is el).runs[0].text = line
    doc.save(str(out))
    return out


def found(folder: Path, word: Path, places, values: dict = VALUES) -> dict[str, tuple[str, str]]:  # noqa: F811
    """比べた結果：{聞こえた表記: (正式表記, 登録先)}。用語集には書かない。"""
    used = [r for r in glossary_book.entries(places.glossary) if r["状態"] != glossary_book.UNUSED]
    draft = glossary_revise.draft_lines((folder / "evidence_log" / f"{NAME}_議事録.md").read_text(encoding="utf-8"))
    known = glossary_revise.known_terms(load_workbook(places.glossary))
    rows = glossary_revise.compare(draft, glossary_revise.word_lines(word), used, known, values)
    assert rows == glossary_revise.compare(draft, glossary_revise.word_lines(word), used, known, values)  # 同じ入力なら同じ結果
    return {r["heard"]: (r["official"], r["sheet"]) for r in rows}


def track_change(word: Path, old: str, new: str) -> None:
    """Word の変更履歴を残した直し：old を w:del、new を w:ins にする。"""
    doc = Document(str(word))
    p = next(p for p in doc.paragraphs if old in p.text)
    before, after = p.text.split(old, 1)
    base = p.runs[0]
    for r in p.runs[1:]:
        r._r.getparent().remove(r._r)

    def run(text: str, tag: str = "w:t"):
        r = OxmlElement("w:r")
        t = OxmlElement(tag)
        t.text = text
        r.append(t)
        return r

    base.text = before
    deleted, inserted = OxmlElement("w:del"), OxmlElement("w:ins")
    deleted.append(run(old, "w:delText"))
    inserted.append(run(new))
    tail = run(after)
    base._r.addnext(deleted)
    deleted.addnext(inserted)
    inserted.addnext(tail)
    doc.save(str(word))


# --- 直しの見分け ---

def test_T_G15_corrected_and_new_words_become_candidates(meeting, places, tmp_path):  # noqa: F811
    word = revise(meeting, tmp_path / "見直し.docx", ("クラウドワン", "Cloud One"), ("樋野製作所", "日野製作所"),
                  ("マイクロン【推定：「まいころん」】", "マイクロソフト"), ("さくらい【聞き取り不明：「さくらい」】", "桜井さん"),
                  ("サポデク", "サポートデスク"), add=("新しくデータブリックも試す。(山田)", "進め方は高橋さんに聞く。(山田)"))
    assert found(meeting, word, places) == {
        "クラウドワン": ("Cloud One", "用語"), "樋野製作所": ("日野製作所", "用語"), "まいころん": ("マイクロソフト", "用語"),
        "サポデク": ("サポートデスク", "用語"), "データブリック": ("データブリック", "用語"), "高橋": ("高橋", "人名"), "桜井": ("桜井", "人名")}
    word = revise(meeting, tmp_path / "見直し2.docx", ("さくらい【聞き取り不明：「さくらい」】", "桜井【聞き取り不明：「さくらい」】"))
    track_change(word, "サポデク", "サポートデスク")
    assert "サポデクに" not in "\n".join(glossary_revise.word_lines(word))
    assert found(meeting, word, places) == {"サポデク": ("サポートデスク", "用語")}


def test_T_G15_names_and_whole_words(meeting, places, tmp_path):  # noqa: F811
    md = meeting / "evidence_log" / f"{NAME}_議事録.md"
    md.write_text(DRAFT.replace("記録者A / 記録者B", "鈴木太郎 / 佐藤花子").replace("窓口は", "窓口の田仲様とオンラインで話す。(山田)\n窓口は"), encoding="utf-8")
    word = make_docx.build(md)
    doc = Document(str(word))
    cell = next(p for t in doc.tables for r in t.rows for p in r.cells[1].paragraphs if p.text == "鈴木太郎")
    cell.runs[0].text = "鈴本太郎"  # 表の見出しのすぐ後ろの行
    line = next(p for p in doc.paragraphs if "田仲様" in p.text)
    line.runs[0].text = "窓口のAB様とオンラインで話す。(山田)"
    for text in ("ラインを使う。", "来週高橋さんに聞く。", "業者さんに頼む。", "要求仕様を書く。"):
        line.insert_paragraph_before(text)
    doc.save(str(tmp_path / "見直し.docx"))
    assert found(meeting, tmp_path / "見直し.docx", places) == {
        "鈴木太郎": ("鈴本太郎", "用語"), "田仲": ("AB", "人名"), "ライン": ("ライン", "用語")}


@pytest.mark.parametrize("changes, add, drop", [
    ((), (), ""),  # 何も直していない
    ((("予約", "手配"),), (), ""),  # 似ていない漢字の語への言い換え
    ((("会議室の予約は総務が行う", "総務が会議室を押さえておくことになった"),), (), ""),  # 文の書き直し
    ((("120", "150"),), (), ""),
    ((("(山田)", "(高橋)"), ("担当：山田", "担当：鈴木")), (), ""),
    ((("サポートデスク", "ヘルプデスク"),), (), ""),  # 用語集の正しい語からの直しは、中身の直し（ヘルプデスクは新しい語として出る）
    ((("樋野製作所", "樋野製作所本社"), ("会議室", "会議")), (), ""),  # 語の一部を足した・削っただけ
    ((("手順を", "スケジュールを"),), (), ""),  # 一般語への直し
    ((("会議室", "会議室予約管理共通基盤利用申請窓口担当者連絡先一覧表"),), (), ""),
    ((("手順を", "手順書を"),), (), ""),  # 下書きのほかの所に出ている語
    ((("音声の後半は聞き取りにくい", "音声の後半はデータブリックの話"),), (), ""),  # 【AI作成メモ】
    ((), ("費用は来週までに確かめる。(山田)",), ""),
    ((), (), "窓口は"),
])
def test_T_G16_rewording_is_not_a_candidate(meeting, places, tmp_path, changes, add, drop):  # noqa: F811
    word = revise(meeting, tmp_path / "見直し.docx", *changes, add=add, drop=drop)
    want = {"ヘルプデスク": ("ヘルプデスク", "用語")} if ("サポートデスク", "ヘルプデスク") in changes else {}
    assert found(meeting, word, places) == want


def test_T_G16_moved_lines_are_not_candidates(meeting, places, tmp_path):  # noqa: F811
    doc = Document(str(meeting / f"{NAME}_議事録.docx"))
    first = next(p for p in doc.paragraphs if "樋野製作所" in p.text)
    last = next(p for p in doc.paragraphs if "してから始める" in p.text)
    last._p.addnext(first._p)
    doc.save(str(tmp_path / "見直し.docx"))
    assert found(meeting, tmp_path / "見直し.docx", places) == {}


def test_T_G16_thresholds_come_from_setting(meeting, places, tmp_path):  # noqa: F811
    word = revise(meeting, tmp_path / "見直し.docx", ("樋野製作所", "日野製作所"), ("予約", "手配"))
    assert set(found(meeting, word, places)) == {"樋野製作所"}
    assert found(meeting, word, places, VALUES | {"revise_min_similarity": 0.9}) == {}
    assert set(found(meeting, word, places, VALUES | {"revise_min_similarity": 0.0})) == {"樋野製作所", "予約"}
    assert found(meeting, word, places, VALUES | {"revise_max_chars": 5}) == {"樋野製作所": ("日野製作所", "用語")}
    longer = revise(meeting, tmp_path / "長い.docx", ("樋野製作所", "日野総合製作所"))
    assert found(meeting, longer, places, VALUES | {"revise_max_chars": 6}) == {}
    assert set(found(meeting, longer, places, VALUES | {"revise_max_chars": 7})) == {"樋野製作所"}


# --- 候補シートに書く ---

def add_candidates(folder: Path, word: Path, places) -> list[dict]:  # noqa: F811
    return glossary_revise.from_folder(folder, word, places.glossary, places.private)


def test_T_G17_candidates_are_written_unconfirmed_and_not_repeated(meeting, places, tmp_path):  # noqa: F811
    others = {s: sheet_rows(places.glossary, s) for s in ("用語", "人名", "メモ")}
    before, old = places.glossary.read_bytes(), sheet_rows(places.glossary, "候補")
    assert add_candidates(meeting, meeting / f"{NAME}_議事録.docx", places) == []  # 直しがなければ何も書かない
    assert places.glossary.read_bytes() == before and not (places.private / "old").exists()

    word = revise(meeting, tmp_path / "見直し.docx", ("樋野製作所", "日野製作所"), ("サポデク", "サポートデスク"))
    assert len(add_candidates(meeting, word, places)) == 2
    rows = sheet_rows(places.glossary, "候補")
    assert rows[: len(old)] == old
    assert [r[1:4] + r[7:11] for r in rows[len(old):]] == [
        ["見直しの直し", "樋野製作所", "日野製作所", "用語", "日野製作所", None, "未確認"],
        ["見直しの直し", "サポデク", "サポートデスク", "用語", "サポートデスク", None, "未確認"]]
    assert {s: sheet_rows(places.glossary, s) for s in others} == others
    assert [f.read_bytes() for f in (places.private / "old").glob("用語集_*.xlsx")] == [before]

    assert add_candidates(meeting, word, places) == []  # 同じ会議でもう一度
    other = places.minutes / "20261222_架空の会議"
    (other / "evidence_log").mkdir(parents=True)
    (other / "evidence_log" / f"{other.name}_議事録.md").write_text(DRAFT, encoding="utf-8")
    assert len(add_candidates(other, word, places)) == 2
    groups = {g["文字起こしでの表記"]: g for g in glossary_book.pending(places.glossary) if g["種類"] == glossary_book.REVISED}
    assert {k: (g["出た会議の数"], g["登録先"], g["推定した表記"]) for k, g in groups.items()} == {
        "樋野製作所": ("2", "用語", "日野製作所"), "サポデク": ("2", "用語", "サポートデスク")}

    glossary_book.confirm({groups["樋野製作所"]["ID"]: {"choice": "不要"},
                           groups["サポデク"]["ID"]: {"choice": "用語", "正式表記": "サポートデスク"}}, path=places.glossary, private=places.private)
    third = other.rename(places.minutes / "20261229_架空の会議")
    (third / "evidence_log" / "20261222_架空の会議_議事録.md").rename(third / "evidence_log" / "20261229_架空の会議_議事録.md")
    assert add_candidates(third, word, places) == []  # 決めた直し（不要・OK）は、もう出さない
    registered = revise(meeting, tmp_path / "登録済み.docx", ("サポデク", "サポートデスク"))
    book = load_workbook(places.glossary)
    del book["候補"]  # 候補の記録がなくても、誤変換例に登録済みなら出さない
    book.save(places.glossary)
    assert add_candidates(meeting, registered, places) == []
    with pytest.raises(ToolError, match="U101"):
        glossary_revise.from_folder(meeting, word, tmp_path / "ない.xlsx", places.private)


def test_T_G17_recorder_fix_wins_over_ai_guess(meeting, places, tmp_path):  # noqa: F811
    """AI の推定の候補（クラウドワン）と同じ聞こえた表記なら、1つにまとめて記録者の直しを使う。"""
    add_candidates(meeting, revise(meeting, tmp_path / "見直し.docx", ("クラウドワン", "CloudTwo")), places)
    group = next(g for g in glossary_book.pending(places.glossary) if g["文字起こしでの表記"] == "クラウドワン")
    assert (group["種類"], group["推定した表記"], group["登録先"], group["出た会議の数"]) == (glossary_book.REVISED, "CloudTwo", "用語", "3")


def test_T_G17_different_fixes_of_one_word_stay_apart(meeting, places, tmp_path):  # noqa: F811
    add_candidates(meeting, revise(meeting, tmp_path / "1.docx", ("樋野製作所", "日野製作所"), add=("=データブリックを試す。",)), places)
    other = places.minutes / "20261222_架空の会議"
    (other / "evidence_log").mkdir(parents=True)
    (other / "evidence_log" / f"{other.name}_議事録.md").write_text(DRAFT, encoding="utf-8")
    add_candidates(other, revise(meeting, tmp_path / "2.docx", ("樋野製作所", "樋口製作所")), places)
    cells = [row[4] for row in load_workbook(places.glossary)["候補"].iter_rows() if str(row[4].value).startswith("=")]
    assert [(c.value, c.data_type) for c in cells] == [("=データブリックを試す。", "s")]
    groups = {g["推定した表記"]: g for g in glossary_book.pending(places.glossary) if g["種類"] == glossary_book.REVISED}
    assert set(groups) == {"日野製作所", "樋口製作所", "データブリック"}
    glossary_book.confirm({groups["樋口製作所"]["ID"]: {"choice": "不要"}}, path=places.glossary, private=places.private)
    assert "日野製作所" in {g["推定した表記"] for g in glossary_book.pending(places.glossary)}


# --- 画面と保管 ---

def test_T_G18_ok_confirms_one_candidate(served, places, meeting, tmp_path):  # noqa: F811
    url, token = served
    assert "見直した議事録から出た候補はありません" in page(url, "glossary")
    word = revise(meeting, tmp_path / "見直し.docx", ("樋野製作所", "日野製作所"), ("サポデク", "サポートデスク"),
                  ("マイクロン【推定：「まいころん」】", "マイクロソフト"), ("に見積もり", "に<b>見積もり"), add=("新しくデータブリックも試す。(山田)", "進め方は高橋さんに聞く。(山田)"))
    add_candidates(meeting, word, places)
    body = page(url, "glossary")
    revised, rest = body.split("見直した議事録から出た候補</h2>")[1].split("追加の候補を確定する</h2>")
    assert "樋野製作所 → 日野製作所" in revised and "新しい語：データブリック" in revised and revised.count("見直した議事録から</span>") == 5
    assert "value='日野製作所'" in revised and "value='樋野製作所'" in revised and "<option value='人名' selected>" in revised
    assert "<b>見積もり" not in body and "&lt;b&gt;見積もり" in revised
    assert "樋野製作所" not in rest.split("用語・人名の一覧")[0] and "ノイズ語" in rest and "ノイズ語" not in revised
    waiting = len(glossary_book.pending(places.glossary))  # 件数の「未確認の候補」には、見直しの候補も入り、押すと両方の欄が出る（REQ-G13）
    only = page(url, "glossary", f=glossary_book.CANDIDATE_SHEET)
    assert f"<div class=n>{waiting}</div><div class=l>未確認の候補</div>" in only and "見直した議事録から出た候補</h2>" in only
    assert "樋野製作所 → 日野製作所" in only and "ノイズ語" in only and "用語・人名の一覧" not in only
    ids = {g["文字起こしでの表記"]: g["ID"] for g in glossary_book.pending(places.glossary)}

    before = places.glossary.read_bytes()
    assert "U306" in post(url, token, "glossary", op="revised", c=ids["樋野製作所"], sheet="用語", 正式表記="", 誤変換例="樋野製作所")
    assert "U306" in post(url, token, "glossary", op="revised", c="C999", sheet="用語", 正式表記="x")
    assert places.glossary.read_bytes() == before

    assert "日野製作所」を用語集に入れました" in post(url, token, "glossary", op="revised", c=ids["樋野製作所"], sheet="用語", by="記録者B",
                                          正式表記="日野製作所", 誤変換例="樋野製作所", 意味="")
    assert sheet_rows(places.glossary, "用語")[-1][1:4] == ["日野製作所", None, "樋野製作所"]
    assert history(places)[0]["確定した人"] == "記録者B"
    left = {g["文字起こしでの表記"] for g in glossary_book.pending(places.glossary)}
    assert left == set(ids) - {"樋野製作所"}  # 押した1件だけが確定する
    post(url, token, "glossary", op="revised", c=ids["サポデク"], sheet="用語", 正式表記="サポートデスク", 誤変換例="サポデク", 意味="")
    assert sheet_rows(places.glossary, "用語")[0][3] == "サポデス、サポデク"  # 既にある語なら誤変換例に足す
    post(url, token, "glossary", op="revised", c=ids["高橋"], sheet="人名", 正式表記="髙橋", 誤変換例="高橋、たかはし", 意味="総務")  # 直してから OK
    assert sheet_rows(places.glossary, "人名")[-1][1:4] == ["髙橋", "総務", "高橋、たかはし"]
    post(url, token, "glossary", op="revised", c=ids["データブリック"], sheet="用語", 正式表記="データブリック", 誤変換例="", 意味="")
    assert sheet_rows(places.glossary, "用語")[-1][1:4] == ["データブリック", None, None]
    terms = sheet_rows(places.glossary, "用語")
    assert "不要にしました" in post(url, token, "glossary", op="unneeded", c=ids["まいころん"])
    assert sheet_rows(places.glossary, "用語") == terms
    before = places.glossary.read_bytes()
    assert "U306" in post(url, token, "glossary", op="revised", c=ids["樋野製作所"], sheet="用語", 正式表記="日野製作所")
    assert places.glossary.read_bytes() == before


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def test_T_U59_glossary_candidates_keep_their_place(served, places, meeting, tmp_path):  # noqa: F811
    """見直した議事録から出た候補の OK・不要（PR 131 で足したもの）も、候補ごとの位置を持ち、送った後は GET の画面へ移る（REQ-U36）。"""
    url, token = served
    add_candidates(meeting, revise(meeting, tmp_path / "見直し.docx", ("樋野製作所", "日野製作所"), ("サポデク", "サポートデスク")), places)
    ids = {g["文字起こしでの表記"]: g["ID"] for g in glossary_book.pending(places.glossary) if g["種類"] == glossary_book.REVISED}
    body = page(url, "glossary")
    places_ = [p for p in re.findall(r"<form method=post id=([a-z0-9-]+)>", body) if p.startswith(("revised-", "unneeded-"))]
    assert sorted(places_) == sorted(f"{kind}-{i.lower()}" for i in ids.values() for kind in ("revised", "unneeded"))
    assert "<h2 id=revised>" in body and "#revised" in body  # Word を置いた後の「候補を見る」は候補の欄へ
    place = f"unneeded-{ids['サポデク'].lower()}"
    data = urllib.parse.urlencode({"t": token, "r": "user", "p": "glossary", "op": "unneeded", "c": ids["サポデク"], "a": place}).encode()
    try:
        urllib.request.build_opener(NoRedirect).open(url.partition("?")[0], data)
        raise AssertionError("303 で移らなかった")
    except urllib.error.HTTPError as e:
        code, to = e.code, e.headers.get("Location", "")
    assert code == 303 and to.endswith(f"#{place}")
    after = get(url.partition("/?")[0] + to)[1]
    assert after.count("不要にしました") == 1 and f"id={place}" not in after  # 候補が消えたので、知らせは一番上に出る
    assert "不要にしました" not in get(url.partition("/?")[0] + to)[1]  # 再読み込みで二重に送らない


def send(url: str, data: bytes, **q) -> tuple[int, str]:
    request = urllib.request.Request(f"{url.partition('?')[0]}revised?{urllib.parse.urlencode(q)}", data=data)
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_T_G19_upload_on_the_glossary_screen(served, places, meeting, tmp_path):  # noqa: F811
    url, token = served
    assert f"<option value='{NAME}'>" in page(url, "glossary")
    data = revise(meeting, tmp_path / "見直し.docx", ("樋野製作所", "日野製作所")).read_bytes()
    before, files = places.glossary.read_bytes(), sorted(meeting.rglob("*"))
    plain, broken = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("a.txt", "x")
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(broken, "w") as z:
        for n in src.namelist():
            z.writestr(n, src.read(n)[:200] if n == "word/document.xml" else src.read(n))
    for body in (b"not a word", plain.getvalue(), broken.getvalue()):
        code, message = send(url, body, t=token, m=NAME, name="a.docx")
        assert code == 400 and "U103" in message
    for name in ("ない会議", "../input"):
        code, message = send(url, data, t=token, m=name, name="a.docx")
        assert code == 400 and "U101" in message
    assert send(url, data, t="x", m=NAME, name="a.docx")[0] == 404
    assert places.glossary.read_bytes() == before
    code, message = send(url, data, t=token, m=NAME, name="../見直し.docx")
    assert code == 200 and "候補を 1 件" in message
    assert "樋野製作所 → 日野製作所" in page(url, "glossary")
    assert sorted(meeting.rglob("*")) == files  # 送った Word は残さず、会議フォルダも変えない


def test_T_G19_no_drafts_to_compare(served):  # noqa: F811
    body = page(served[0], "glossary")
    assert "比べられる下書きがまだありません" in body and "id=rev " not in body


def test_T_G19_storing_the_confirmed_minutes_adds_candidates(places, meeting, tmp_path, monkeypatch, capsys):  # noqa: F811
    root = tmp_path / archive.ARCHIVE.name
    for name in archive.FRAME:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((archive.ARCHIVE / name).read_bytes())
    monkeypatch.setattr(archive, "ARCHIVE", root)
    monkeypatch.setattr(archive, "ROOT", tmp_path)
    monkeypatch.setattr(glossary_revise.from_folder, "__defaults__", (None, places.glossary, places.private))
    revise(meeting, meeting / f"{NAME}_議事録.docx", ("樋野製作所", "日野製作所"))
    monkeypatch.setattr("sys.argv", ["archive.py", "store", str(meeting), "--confirmed"])
    archive.main()
    out = capsys.readouterr().out
    assert "保管しました" in out and "候補を 1 件" in out
    assert [g["文字起こしでの表記"] for g in glossary_book.pending(places.glossary) if g["種類"] == glossary_book.REVISED] == ["樋野製作所"]
    places.glossary.unlink()
    archive.main()
    out = capsys.readouterr().out
    assert "保管しました" in out and "候補は出せませんでした" in out and "U101" in out
