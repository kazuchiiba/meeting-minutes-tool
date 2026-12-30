"""議事録のテンプレートの登録と選び方のテスト（テスト指示書 10章 T-U73・T-U74。GitHub Issue #100）。"""

import shutil
import sys
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn

import archive
import make_docx
import word_templates as wt
from errors import ToolError
from ledger_review import read_history

ROOT = Path(__file__).resolve().parents[1]
ATTACHED = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate"
LOGO = "見本商事の議事録"


@pytest.fixture
def places(tmp_path, monkeypatch):
    """架空の保管場所（会議体「週次」）・input・private。"""
    root = tmp_path / "MeetingMinutesFiles"
    shutil.copytree(ROOT / "MeetingMinutesFiles" / archive.TEMPLATE, root / archive.TEMPLATE)
    archive.new_body(root, "週次")
    (tmp_path / "input").mkdir()
    for name, value in (("ARCHIVE", root), ("PRIVATE", tmp_path / "private"), ("INPUT", tmp_path / "input")):
        monkeypatch.setattr(wt, name, value)
    monkeypatch.setattr(wt.template_for, "__defaults__", (tmp_path / "input", root, tmp_path / "private", tmp_path / "transcripts"))
    return tmp_path


def word(path: Path, change=lambda doc: None) -> Path:
    doc = Document(str(make_docx.TEMPLATE))
    doc.sections[0].header.paragraphs[0].text = LOGO
    change(doc)
    doc.save(str(path))
    return path


def files(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()) if folder.exists() else []


def drop(find):
    """条件に合う段落・表の行を除く。"""
    def change(doc):
        for el in find(doc):
            el.getparent().remove(el)
    return change


def swap_rows(doc):
    rows = doc.tables[0]._tbl.findall(qn("w:tr"))
    rows[1].addprevious(rows[2])


def tracked(doc):
    p = doc.sections[0].header.paragraphs[0]._p
    p.append(p.makeelement(qn("w:del"), {qn("w:id"): "1"}))


def merged(doc):
    row = doc.tables[0].rows[1]
    row.cells[0].merge(row.cells[1])


def block_control(doc):
    """右の欄に、段落の外の入力欄（前の会議の値が残っている）を置く。"""
    tc = doc.tables[0].rows[1].cells[1]._tc
    sdt, content = tc.makeelement(qn("w:sdt"), {}), tc.makeelement(qn("w:sdtContent"), {})
    p = Document().add_paragraph("前の日時")._p
    content.append(p)
    sdt.append(content)
    tc.insert(1, sdt)


@pytest.mark.parametrize(("change", "shown"), [
    (drop(lambda d: [d.tables[0]._tbl]), "冒頭の表"),
    (drop(lambda d: d.tables[0]._tbl.findall(qn("w:tr"))[4:]), "冒頭の表"),
    (swap_rows, "「日時」の行"),
    (drop(lambda d: [p._p for p in d.paragraphs if p.text == "【会議内容】"]), "【会議内容】"),
    (drop(lambda d: [p._p for p in d.paragraphs if p.text == "（見出し）"]), "箇条書きの1段目"),
    (drop(lambda d: [p._p for p in d.paragraphs if "発言の内容" in p.text]), "箇条書きの2段目"),
    (lambda d: d.add_comment(d.paragraphs[0].add_run("x"), text="社内用"), "コメント"),
    (tracked, "変更履歴"), (merged, "「日時」の行"), (lambda d: d.add_section(), "セクション")])
def test_T_U73_word_without_needed_parts_is_refused(places, change, shown):
    with pytest.raises(ToolError) as e:
        wt.save_word("取引先用", word(places / "a.docx", change), places / "private", "テスト")
    assert e.value.error_code == "U307" and shown in e.value.message
    assert files(places / "private") == []


def test_T_U73_old_value_is_removed_or_shown(places):
    """右の欄の文字は、リンクなどの中でも消える。消せない入力欄の文字は、残る文字として見せる。"""
    def link(doc):
        p = doc.tables[0].rows[1].cells[1].paragraphs[0]
        p.add_run("前の日時")
        h = p._p.makeelement(qn("w:hyperlink"), {})
        h.append(p.runs[-1]._r)
        p._p.append(h)

    assert wt.save_word("リンク", word(places / "a.docx", link), places / "private", "テスト") == [LOGO]
    assert "前の日時" in wt.save_word("入力欄", word(places / "b.docx", block_control), places / "private", "テスト")


def test_T_U73_failed_replace_keeps_the_old_one(places, monkeypatch):
    private = places / "private"
    wt.save_word("取引先用", word(places / "a.docx"), private, "テスト")
    before = wt.file_of("取引先用", private).read_bytes()

    def locked(*a):
        raise PermissionError("使用中")

    monkeypatch.setattr(wt, "write_json", locked)
    with pytest.raises(ToolError, match="U305"):
        wt.save_word("取引先用", make_docx.TEMPLATE, private, "テスト", replace=True)
    assert wt.file_of("取引先用", private).read_bytes() == before and not list(private.rglob("*.part.docx"))
    with pytest.raises(ToolError, match="U305"):
        wt.save_word("新しい", make_docx.TEMPLATE, private, "テスト")
    monkeypatch.undo()
    wt.save_word("新しい", make_docx.TEMPLATE, private, "テスト")  # 途中で止まった名前も、登録し直せる


def test_T_U73_register_replace_and_stop(places):
    private, root = places / "private", places / "MeetingMinutesFiles"

    def named(doc):
        doc.core_properties.author = doc.core_properties.last_modified_by = "作った人"
        next(r.target_part for r in doc.part.rels.values() if r.reltype.endswith("/settings")).relate_to("file:///C:/Users/作った人/会社.dotx", ATTACHED, is_external=True)

    source = word(places / "a.docx", named)
    company = places / "b.docx"  # 会社名と縮小版の画像も入れる
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(company, "w") as new:
        for item in old.infolist():
            data = old.read(item)
            if item.filename == "docProps/app.xml":
                data = data.split(b"<Company>")[0].replace(b"</Properties>", b"") + "<Company>作った会社</Company></Properties>".encode()
            new.writestr(item, data)
    assert wt.save_word("取引先用", company, private, "テスト") == [LOGO]
    with zipfile.ZipFile(wt.file_of("取引先用", private)) as z:
        inside = "".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.startswith("docProps/") or n.endswith(".rels"))
        assert "作った" not in inside and not any("thumbnail" in n for n in z.namelist())
    assert files(private) == ["templates/一覧.json", "templates/取引先用.docx", "台帳の履歴.jsonl"]
    for name, code in (("取引先用", "U306"), (wt.COMMON, "U306"), ("a/b", "U303")):
        with pytest.raises(ToolError) as e:
            wt.save_word(name, source, private, "テスト")
        assert e.value.error_code == code
    with pytest.raises(ToolError):
        wt.save_word("ない名前", source, private, "テスト", replace=True)
    (places / "c.docx").write_text("Word ではない", encoding="utf-8")
    with pytest.raises(ToolError, match="U307"):
        wt.save_word("取引先用", places / "c.docx", private, "テスト", replace=True)
    before = wt.file_of("取引先用", private).read_bytes()
    wt.save_word("取引先用", make_docx.TEMPLATE, private, "テスト", replace=True)
    assert (private / "templates" / "old" / "取引先用.docx").read_bytes() == before
    assert wt.listing(root, private)[0]["そのまま残る文字"] == ""
    wt.choose("週次", "取引先用", root, private, "テスト")
    with pytest.raises(ToolError, match="週次"):
        wt.set_state("取引先用", wt.STOPPED, root, private, "テスト")
    wt.choose("週次", "", root, private, "テスト")
    wt.set_state("取引先用", wt.STOPPED, root, private, "テスト")
    with pytest.raises(ToolError, match="使わない状態"):
        wt.choose("週次", "取引先用", root, private, "テスト")
    with pytest.raises(ToolError, match="U303"):
        wt.choose("ない会議体", "", root, private, "テスト")
    wt.set_state("取引先用", wt.ACTIVE, root, private, "テスト")
    assert [r["操作"] for r in read_history(private, wt.LEDGER)][::-1] == ["登録する", "差し替える", "会議体で選ぶ", "会議体で選ぶ", "状態を変える", "状態を変える"]
    assert archive.load_history(root)["history"][-1]["action"] == "テンプレートを変える"


def test_T_U74_word_is_made_with_the_template_of_the_body(places, monkeypatch, capsys):
    private, root = places / "private", places / "MeetingMinutesFiles"
    wt.save_word("取引先用", word(places / "a.docx"), private, "テスト")
    wt.choose("週次", "取引先用", root, private, "テスト")

    def make(name: str) -> tuple[str, bool]:
        md = places / "out" / name / "evidence_log" / f"{name}_議事録.md"
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(wt.sample_md(), encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["make_docx.py", str(md)])
        make_docx.main()
        out = capsys.readouterr().out
        return out, LOGO in wt.texts(Document(out.strip().splitlines()[-1]))

    out, used = make("20261201_会議")
    assert not used and "テンプレート：共通のひな形（会議体が決まっていない）" in out
    (places / "input" / "20261201_会議.会議情報.txt").write_text("会議名: x\n会議体: 週次\n", encoding="utf-8")
    out, used = make("20261201_会議")
    assert used and "テンプレート：取引先用（会議体「週次」）" in out
    record = places / "transcripts" / "20261201_会議_話者分離なし" / "20261201_会議_話者分離なし.status.json"
    archive.write_json(record, {"runs": [{"command": ["input/20261201_会議.m4a", "--no-diarize"], "steps": [], "end": "x"}]})
    assert make("20261201_会議_話者分離なし")[1]
    broken = root / "その他" / "20261130_壊れた会議情報"
    broken.mkdir(parents=True)
    (broken / archive.INFO_FILE).write_text("{", encoding="utf-8")
    kept = root / "週次" / "20261202_別の名前"
    kept.mkdir()
    archive.write_json(kept / archive.INFO_FILE, {"会議名": "x", "日付": "20261202", "元": "output_MeetingMinutes/20261202_録音"})
    assert make("20261202_録音")[1] and make("20261202_別の名前")[1]
    wt.file_of("取引先用", private).rename(places / "移した.docx")
    out, used = make("20261201_会議")
    assert not used and "注意：会議体「週次」のテンプレート「取引先用」" in out
    (places / "移した.docx").rename(wt.file_of("取引先用", private))
    data = wt.registered(private)
    archive.write_json(wt.store_of(private) / wt.LIST_FILE, {"取引先用": {**data["取引先用"], "状態": wt.STOPPED}})
    assert not make("20261201_会議")[1]
