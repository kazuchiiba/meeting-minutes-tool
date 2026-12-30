"""議事録 md（人手版の書式）から、人手版と同じ書式の Word を作る。

人手版の Word をテンプレートとして複製し、冒頭の表・見出し・本文の段落書式（番号付きリストを含む）を引き継ぐ。
【推定】【聞き取り不明】【要確認】などの印は黄色の蛍光ペンで示す。

使い方:
    .venv/Scripts/python src/make_docx.py output_MeetingMinutes/<名前>/evidence_log/<名前>_議事録.md --type A
    （--type：会議パターン（A〜G・汎用。複数の会議なら「F、A」。旧名のチェックイン・ヒアリング・その他も可）。表示と確認に使う。
      テンプレートは、会議体で選んだもの（word_templates.py。REQ-U41）か、共通の .claude/skills/minutes/assets/template_hearing.docx（REQ-F07）。
      Word は会議フォルダ output_MeetingMinutes/<名前>/ の直下に保存する。
      既存の Word は消さず上書きもしない。同じ名前があれば _Ver2.0、_Ver3.0 … と版を上げて保存し、
      それより古い Word は old/ へ移す（会議フォルダの直下には常に最新の Word だけが残る）。版番号は old/ の中も見て決める）
      --template で任意の Word を指定することもできる）

md の書式:
    # 会議名
    | 日時 | 2026年11月20日(金) 10:00-10:30 |   ← 冒頭の表（日時・場所・参加者・資料）。参加者の改行は " / "
    【会議要旨】                        ← 区切りの行（【…】だけの行）。そのまま段落になる
    - 要旨
    【決定事項】
    - 決定事項(氏名)                    ← 箇条書き（リスト2段目）
    【TODO】
    - 内容（担当：氏名、期限：…）
    【残論点】 【参考】
    【会議内容】                        ← この前で改ページする（1ページ目の欄と本文を分ける。REQ-F01）
    ## 話題名/区分：内容                ← 太字・下線の見出し（リスト1段目 ■）
    本文。(発言者)                      ← 会話のやり取りの最初の発言（リスト2段目 ➢）
      応答。(発言者)                    ← 行頭に半角スペース2つ：やり取りが一段落するまでの続き（リスト3段目 ✧）
    [画像内容名(仮)]                    ← 画面共有資料の差し込み枠（旧形式 [(画像内容名)] も可）。その見出しの会話の最後に置く
    > 注記                              ← 末尾の【AI作成メモ】にまとめる（任意）

1本の録音に会議が複数あるとき（REQ-F06）は、「# 会議名」から次の「# 会議名」までを1つの会議とし、
会議ごとに冒頭の表を作って、会議の間で改ページする。【AI作成メモ】は最後にまとめる。
"""

import argparse
import copy
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_BREAK, WD_COLOR_INDEX
from docx.text.paragraph import Paragraph

from errors import ToolError, step_main
from paths import OLD, archive_old_docx, meeting_folder_of
from patterns import for_meeting, label, parse_list

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / ".claude" / "skills" / "minutes" / "assets"
# 人手版の書式を固定仕様として持つ（docs/issue/issue_md/ISSUE-003）。全パターン共通の1つ（REQ-F07）。
# template_checkin.docx はフッターの総ページ数が「2」で固定されているため使わない（削除はしない）
TEMPLATE = TEMPLATES / "template_hearing.docx"
CONTENT = "【会議内容】"
TABLE_ROWS = ["日時", "場所", "参加者", "資料"]
SECTION = re.compile(r"【[^】]{1,10}】")
MARK = re.compile(r"(【(?:推定|聞き取り不明|要確認|話者不明)[^】]*】)")


IMAGE = re.compile(r"\[\(.+\)\]|\[[^\[\]]+[(（]仮[)）]\]")  # [(画像内容名)]（旧形式）・[画像内容名(仮)]（REQ-C05）


def parse(md: str) -> dict:
    """md を会議ごとに分ける：{"meetings": [{"title", "table", "blocks"}, ...], "notes": [...]}。"""
    doc = {"meetings": [], "notes": []}
    cur = None

    def meeting() -> dict:
        nonlocal cur
        if cur is None:  # 「# 会議名」より前に本文がある md
            cur = {"title": "", "table": {}, "blocks": []}
            doc["meetings"].append(cur)
        return cur

    for line in md.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("# "):
            cur = {"title": s[2:].strip(), "table": {}, "blocks": []}
            doc["meetings"].append(cur)
        elif s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) >= 2 and cells[0] in TABLE_ROWS:
                meeting()["table"][cells[0]] = cells[1]
        elif s.startswith(">"):
            doc["notes"].append(s.lstrip("> ").strip())
        elif s.startswith("## "):
            meeting()["blocks"].append(("heading", s[3:].strip()))
        elif SECTION.fullmatch(s):
            meeting()["blocks"].append(("plain", s))
        elif IMAGE.fullmatch(s):
            meeting()["blocks"].append(("image", s))
        elif s.startswith("- "):
            meeting()["blocks"].append(("body", s[2:].strip()))
        elif line.startswith(("  ", "　")):  # 行頭の字下げ＝やり取りの続き
            meeting()["blocks"].append(("reply", s))
        else:
            meeting()["blocks"].append(("body", s))
    if not doc["meetings"]:
        doc["meetings"].append({"title": "", "table": {}, "blocks": []})
    return doc


def images_last(blocks: list) -> list:
    """画像の枠を、それぞれの見出しの会話の最後に移す（docs/issue/issue_md/ISSUE-013）。"""
    out, pending = [], []
    for kind, text in blocks:
        if kind == "image":
            pending.append((kind, text))
            continue
        if kind in ("heading", "plain"):
            out += pending
            pending = []
        out.append((kind, text))
    return out + pending


def bare(p):
    """段落の書式だけを残し、文字の入るもの（文字・リンク・入力欄など）をすべて除く。"""
    for el in list(p):
        if not el.tag.endswith("}pPr"):
            p.remove(el)
    return p


def set_cell(cell, text: str) -> None:
    """セルの書式を残したまま文字を差し替える。" / " で段落を分ける。"""
    first = cell.paragraphs[0]
    for p in cell.paragraphs[1:]:
        p._p.getparent().remove(p._p)
    bare(first._p)
    lines = text.split(" / ") if text else [""]
    first.add_run(lines[0])
    for line in lines[1:]:
        new = bare(copy.deepcopy(first._p))
        first._p.addnext(new)
        para = Paragraph(new, cell)
        para.add_run(line)
        first = para


def add_text(paragraph, text: str, bold=False, underline=False) -> None:
    for part in MARK.split(text):
        if not part:
            continue
        run = paragraph.add_run(part)
        run.bold = bold or None
        run.underline = underline or None
        if MARK.fullmatch(part):
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW


def next_version(path: Path) -> Path:
    """既存の Word は消さず・上書きせず、版を上げた名前を返す（2026/11/23 Aさんの指示）。

    <名前>_議事録.docx がなければそのまま（Ver1.0 扱い）。あれば <名前>_議事録_VerN.0.docx の N を、
    既存の版の最大＋1にする。
    """
    base = re.sub(r"_Ver\d+(\.\d+)?$", "", path.stem)
    versions = []
    for folder in (path.parent, path.parent / OLD):  # old/ に移した版も数える（版番号を戻さない）
        if (folder / f"{base}.docx").exists():
            versions.append(1.0)
        for p in folder.glob(f"{glob_escape(base)}_Ver*.docx"):
            m = re.fullmatch(rf"{re.escape(base)}_Ver(\d+(?:\.\d+)?)(?:_\d{{8}}-\d{{6}})?", p.stem)
            if m:
                versions.append(float(m.group(1)))
    if not versions:
        return path.parent / f"{base}.docx"
    return path.parent / f"{base}_Ver{int(max(versions)) + 1}.0.docx"


def glob_escape(s: str) -> str:
    import glob

    return glob.escape(s)


def fill_table(table, meeting: dict) -> None:
    set_cell(table.rows[0].cells[0], meeting["title"])
    for i, key in enumerate(TABLE_ROWS, start=1):
        set_cell(table.rows[i].cells[1], meeting["table"].get(key, ""))


def build(md_path: Path, template: Path = TEMPLATE, out: Path | None = None) -> Path:
    data = parse(md_path.read_text(encoding="utf-8"))
    doc = Document(str(template))

    table = doc.tables[0]
    table_proto = copy.deepcopy(table._tbl)  # 2つ目以降の会議の冒頭の表に使う（記入前の写し）

    # テンプレートから段落の書式見本を取る
    def ilvl(p):
        lv = p._p.find(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}ilvl")
        return None if lv is None else lv.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val")

    paras = doc.paragraphs
    marker = next(p for p in paras if p.text.strip() == CONTENT)
    heading_proto = next(p for p in paras if ilvl(p) == "0")
    body_proto = next(p for p in paras if ilvl(p) == "1")
    plain_proto = marker

    protos = {k: bare(copy.deepcopy(p._p)) for k, p in
              {"heading": heading_proto, "body": body_proto, "plain": plain_proto}.items()}
    # やり取りの続き：本文と同じリストの3段目（テンプレートでは ✧）
    protos["reply"] = copy.deepcopy(protos["body"])
    protos["reply"].find(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}ilvl").set(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "2")

    # 表より後ろの段落をすべて消す（sectPr は残す）
    body = doc.element.body
    after_table = False
    for el in list(body):
        if el is table._tbl:
            after_table = True
            continue
        if after_table and el.tag.endswith("}p"):
            body.remove(el)

    sect = body.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}sectPr")

    def place(el) -> None:
        if sect is not None:
            sect.addprevious(el)
        else:
            body.append(el)

    last = []  # 最後に足した段落

    def append(kind: str, text: str, **fmt) -> Paragraph:
        el = copy.deepcopy(protos[kind])
        place(el)
        para = Paragraph(el, doc._body)
        add_text(para, text, **fmt)
        last[:] = [para]
        return para

    def page_break() -> None:
        """次の会議の表の前で改ページする：直前の段落の末尾に改ページを入れる（空の行を新しいページに作らない）。"""
        (last[0] if last else append("plain", "")).add_run().add_break(WD_BREAK.PAGE)

    for n, meeting in enumerate(data["meetings"]):
        if n == 0:
            fill_table(table, meeting)
        else:  # 2つ目以降の会議：改ページして冒頭の表から作る（REQ-F06）
            page_break()
            tbl = copy.deepcopy(table_proto)
            place(tbl)
            fill_table(type(table)(tbl, doc._body), meeting)
        blocks = images_last(meeting["blocks"])
        if ("plain", CONTENT) not in blocks:  # 旧書式の md は見出しの前に【会議内容】を補う
            first = next((i for i, (k, _) in enumerate(blocks) if k == "heading"), 0)
            blocks = blocks[:first] + [("plain", CONTENT)] + blocks[first:]
        append("plain", "")
        for i, (kind, text) in enumerate(blocks):
            if kind == "heading":
                append("heading", text, bold=True, underline=True)
            elif kind == "plain":
                if text == CONTENT and i > 0:  # 1ページ目の欄と【会議内容】を分ける（REQ-F01）：段落の前で改ページ
                    append("plain", text).paragraph_format.page_break_before = True
                    continue
                if i > 0:
                    append("plain", "")  # 区切りの前に1行空ける
                append("plain", text)
            elif kind == "image":
                append("plain", text)  # 箇条書きにしない
            elif kind == "reply":
                append("reply", text)
            else:
                append("body", text)
    if data["notes"]:
        append("plain", "")
        append("plain", "【AI作成メモ】")
        for note in data["notes"]:
            append("body", note)

    doc.core_properties.title = data["meetings"][0]["title"]
    doc.core_properties.author = "Claude（自動作成）"
    out = next_version(out or meeting_folder_of(md_path) / f"{md_path.stem}.docx")
    doc.save(str(out))
    for moved in archive_old_docx(out.parent, out):
        print(f"古い Word を移動：{moved.relative_to(out.parent)}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("md", type=Path)
    parser.add_argument("--type", default="", help="会議パターン（A〜G・汎用。複数の会議なら「F、A」。空欄は汎用）")
    parser.add_argument("--template", type=Path, default=None, help="テンプレートの Word を直接指定する場合")
    parser.add_argument("--out", type=Path, default=None, help="出力する Word のパス（既定：会議フォルダ直下に md と同じ名前の .docx）")
    args = parser.parse_args()
    try:
        codes = parse_list(args.type)
    except ValueError as e:
        raise ToolError("U205", str(e))
    meetings = parse(args.md.read_text(encoding="utf-8"))["meetings"]
    for i, m in enumerate(meetings):
        print(f"会議{i + 1}：{label(for_meeting(codes, i))}　{m['title']}")
    if len(codes) > 1 and len(codes) != len(meetings):
        print(f"注意：会議の種類は {len(codes)} つ、md の会議は {len(meetings)} つ（足りない会議は汎用として扱う）")
    template = args.template
    if not template:
        from word_templates import template_for  # 向こうがこのファイルを読むので、ここで読む

        template, note = template_for(args.md)
        print(f"テンプレート：{note}")
    print(build(args.md, template, args.out))


if __name__ == "__main__":
    step_main(main)
