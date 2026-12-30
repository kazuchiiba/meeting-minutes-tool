"""議事録の Word のテンプレートの登録と、会議体ごとの選び方（GitHub Issue #100。要件定義書 10章 REQ-U19・U41）。

画面（議事録のテンプレート）とコマンドの両方から使う。登録したものは private/templates/ に置き、GitHub に上げない。

使い方:
    .venv/Scripts/python src/word_templates.py list
    .venv/Scripts/python src/word_templates.py add <名前> <Word>       # 登録する（ツールが書き込む表・見出しなどがなければ登録しない）
    .venv/Scripts/python src/word_templates.py replace <名前> <Word>   # 差し替える（前のものは private/templates/old/ へ）
    .venv/Scripts/python src/word_templates.py stop <名前>             # 使わない状態にする（消さない）。戻すのは resume
    .venv/Scripts/python src/word_templates.py choose <会議体> [<名前>] # 会議体で使うテンプレートを決める（名前がなければ共通のひな形）
"""

import re
import sys
import tempfile
from datetime import date
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from archive import (
    ARCHIVE,
    INFO_FILE,
    OTHER,
    bodies,
    body_definition,
    meetings,
    read_json,
    safe_name,
    set_body_template,
    write_json,
)
from errors import ToolError, step_main
from ledger_review import DEFAULT_BY, PRIVATE, append_history
from make_docx import CONTENT, TABLE_ROWS, TEMPLATE, build
from meeting_info import parse
from paths import (
    INPUT,
    OLD,
    TRANSCRIPTS,
    meeting_folder_of,
    move_into,
    patiently,
)
from run_status import peek_recorded

FOLDER = "templates"  # private/ の下の置き場所
LIST_FILE = "一覧.json"
KEEP = ("/officeDocument", "/core-properties", "/extended-properties")  # Word のファイルに残す部分。ほかは縮小版の画像や、会社で付けた印
LEDGER = "議事録のテンプレート"  # 変更の履歴の、台帳の名前
COMMON = "共通のひな形"  # 会議体で選んでいないときに使う、リポジトリに入っているもの
ACTIVE, STOPPED = "使用中", "使わない"
COLUMNS = ["名前", "状態", "使う会議体", "登録した日", "変えた日", "そのまま残る文字"]
SAMPLE = "見本の文"
LEFT = (("コメント", re.compile(rb"<w:comment ")),
        ("変更履歴", re.compile(rb"<w:(ins|del|moveFrom|moveTo|\w+PrChange|cellIns|cellDel|cellMerge)[ />]")))


def sample_md() -> str:
    """登録の前に試しに書き込む、見本の議事録。"""
    table = [f"| {key} | {SAMPLE}{n} |" for n, key in enumerate(TABLE_ROWS, 2)]
    return "\n".join([f"# {SAMPLE}1", *table, "【決定事項】", f"- {SAMPLE}6", CONTENT, f"## {SAMPLE}7", f"{SAMPLE}8", f"  {SAMPLE}9"]) + "\n"


def missing_parts(doc) -> list[str]:
    """ツールが書き込む表・見出し・段落の書式のうち、足りないもの。"""
    missing = []
    rows = doc.tables[0].rows if doc.tables else []
    if len(rows) <= len(TABLE_ROWS):
        missing.append(f"冒頭の表（1行目が会議名、続けて{'・'.join(TABLE_ROWS)}の行）")
    else:
        for row, key in zip(rows[1:], TABLE_ROWS, strict=False):
            if len(row.cells) < 2 or row.cells[0]._tc is row.cells[1]._tc or not row.cells[0].text.strip().startswith(key):
                missing.append(f"冒頭の表の「{key}」の行（左の欄に「{key}」。右の欄とはつなげず、空ける）")
    if not any(p.text.strip() == CONTENT for p in doc.paragraphs):
        missing.append(f"「{CONTENT}」だけの段落")
    levels = {lv.get(qn("w:val")) for p in doc.paragraphs for lv in p._p.iter(qn("w:ilvl"))}
    missing += [f"箇条書きの{n}段目（{what}の書式）" for level, n, what in (("0", 1, "見出し"), ("1", 2, "本文")) if level not in levels]
    if len(doc.sections) > 1:
        missing.append("1つだけのセクション（セクション区切りがあると、議事録にするときに用紙やヘッダーの設定が消えるので、なくしてください）")
    return missing


def leftovers(doc) -> list[str]:
    """コメントと変更履歴（議事録の Word に残って、ほかの人に渡ってしまうもの）。"""
    xml = b"".join(part.blob for part in doc.part.package.iter_parts() if part.partname.endswith(".xml"))  # ヘッダー・フッターなども見る
    return [what for what, mark in LEFT if mark.search(xml)]


def texts(doc) -> list[str]:
    """本文・ヘッダー・フッターの段落の文字（表・図形の中も含む）。"""
    parts = [doc.element.body]
    for s in doc.sections:
        parts += [p._element for p in (s.header, s.footer, s.first_page_header, s.first_page_footer, s.even_page_header, s.even_page_footer)]
    found = ("".join(t.text or "" for t in p.iter(qn("w:t"))).strip() for part in parts for p in part.iter(qn("w:p")))
    return [t for t in dict.fromkeys(found) if t]


def try_out(template: Path) -> list[str]:
    """見本の議事録を実際に書き込み、できた Word に、テンプレートから残った文字を返す。書き込めなければ例外。"""
    with tempfile.TemporaryDirectory() as folder:
        md = Path(folder) / "見本.md"
        md.write_text(sample_md(), encoding="utf-8")
        found = texts(Document(str(build(md, template, Path(folder) / "見本.docx"))))
    lost = [f"{SAMPLE}{n}" for n in range(1, 10) if not any(f"{SAMPLE}{n}" in t for t in found)]
    lost += [key for key in TABLE_ROWS if not any(t.startswith(key) for t in found)]
    if lost:
        raise ValueError(f"「{lost[0]}」が、できた Word に出てきません")
    if mixed := [t for t in found if SAMPLE in t and not re.fullmatch(rf"{SAMPLE}\d", t)]:
        raise ValueError(f"書き込む所に、前の文字が残ります：「{mixed[0]}」")
    return [t for t in found if SAMPLE not in t]


def clean(doc) -> None:
    """作成者・会社名・もとにしたひな形の場所などの情報と、縮小版の画像を除く（できた議事録の Word に残るため）。"""
    p = doc.core_properties
    p.author = p.last_modified_by = p.title = p.subject = p.keywords = p.comments = p.category = ""
    rels = doc.part.package.rels
    for key, rel in list(rels.items()):
        if not rel.reltype.endswith(KEEP):
            del rels[key]
        elif rel.reltype.endswith("/extended-properties"):
            part = rel.target_part
            part._blob = re.sub(rb"<(Company|Manager|HyperlinkBase|Template)>.*?</\1>", rb"<\1></\1>", part.blob, flags=re.DOTALL)
    for settings in [r.target_part for r in doc.part.rels.values() if r.reltype.endswith("/settings")]:
        for key in [k for k, r in settings.rels.items() if r.reltype.endswith("/attachedTemplate")]:
            del settings.rels[key]
        for el in settings.element.findall(qn("w:attachedTemplate")):
            settings.element.remove(el)


def store_of(private: Path) -> Path:
    return private / FOLDER


def registered(private: Path) -> dict[str, dict]:
    return read_json(store_of(private) / LIST_FILE, {})


def file_of(name: str, private: Path) -> Path:
    return store_of(private) / f"{name}.docx"


def chosen(archive: Path) -> dict[str, str]:
    """会議体 → 選んだテンプレートの名前（選んでいなければ空）。"""
    return {b: body_definition(archive, b).get("テンプレート", "") for b in bodies(archive) if b != OTHER} if archive.is_dir() else {}


def listing(archive: Path | None = None, private: Path | None = None) -> list[dict]:
    """登録したテンプレートの一覧（画面とコマンドで同じ。COLUMNS の順）。"""
    use = chosen(archive or ARCHIVE)
    return [{"名前": name, "使う会議体": "、".join(b for b, t in use.items() if t == name), **{c: r[c] for c in ("状態", "登録した日", "変えた日")},
             "そのまま残る文字": " ／ ".join(r["残る文字"])} for name, r in registered(private or PRIVATE).items()]


def find(name: str, private: Path) -> dict:
    data = registered(private)
    if name not in data:
        raise ToolError("U306", f"テンプレート「{name}」は登録されていません")
    return data


def save_word(name: str, source: Path, private: Path, by: str, replace: bool = False) -> list[str]:
    """Word を確かめてから登録・差し替えする。足りないものがあれば、何も変えずに止める。返すのは、そのまま残る文字。"""
    name = safe_name(name, "テンプレートの名前")
    data = find(name, private) if replace else registered(private)
    if not replace and (name in data or name == COMMON):
        raise ToolError("U306", f"テンプレート「{name}」はもうあります。変えるときは差し替えてください")
    try:
        doc = Document(str(source))
    except Exception as e:
        raise ToolError("U307", "Word（.docx）として読めません。Word で開いて「名前を付けて保存」で .docx にしてください") from e
    if found := leftovers(doc):
        raise ToolError("U307", f"{'と'.join(found)}が残っています。できた議事録に入ってしまうので、Word で消してから登録してください")
    if missing := missing_parts(doc):
        raise ToolError("U307", "足りないものがあります：" + "、".join(missing) + "。共通のひな形をもとに作ると確実です")
    clean(doc)
    store = store_of(private)
    store.mkdir(parents=True, exist_ok=True)
    path = file_of(name, private)
    part = path.with_name(f".{name}.part.docx")
    try:
        doc.save(str(part))
        try:
            common = try_out(TEMPLATE)
            kept = [t for t in try_out(part) if t not in common]
        except Exception as e:
            raise ToolError("U307", f"見本の議事録を書き込めませんでした（{type(e).__name__}：{e}）。共通のひな形をもとに作ってください") from e
        today = date.today().isoformat()
        old = data.get(name, {"状態": ACTIVE, "登録した日": today})
        before = move_into(path, store / OLD) if path.exists() else None  # 一覧にないファイル（前の登録が途中で止まったもの）も片付ける
        try:
            patiently(lambda: part.replace(path))
            patiently(lambda: write_json(store / LIST_FILE, data | {name: {**old, "変えた日": today, "残る文字": kept}}))
        except OSError:  # 途中で書けなければ、前のものに戻す
            if before:
                patiently(lambda: before.replace(path))
            raise
    except OSError as e:
        raise ToolError("U305", f"テンプレートを書けませんでした。Word やほかのアプリで開いていれば閉じてから、もう一度登録してください（{type(e).__name__}）") from e
    finally:
        part.unlink(missing_ok=True)
    append_history(private, LEDGER, "差し替える" if replace else "登録する", name, by)
    return kept


def set_state(name: str, state: str, archive: Path, private: Path, by: str) -> None:
    """使わない状態にする・戻す（ファイルは消さない）。会議体が使っている間は、使わない状態にできない。"""
    data = find(name, private)
    users = [b for b, t in chosen(archive).items() if t == name]
    if state == STOPPED and users:
        raise ToolError("U306", f"会議体「{'」「'.join(users)}」が使っています。先に、会議体のテンプレートを変えてください")
    before = data[name]["状態"]
    if before == state:
        return
    write_json(store_of(private) / LIST_FILE, data | {name: {**data[name], "状態": state}})
    append_history(private, LEDGER, "状態を変える", name, by, before=before, after=state)


def choose(body: str, name: str, archive: Path, private: Path, by: str) -> None:
    """会議体で使うテンプレートを決める。名前が空なら、共通のひな形。"""
    if name and find(name, private)[name]["状態"] != ACTIVE:
        raise ToolError("U306", f"テンプレート「{name}」は使わない状態です")
    before = set_body_template(archive, body, name, by)
    if before != name:
        append_history(private, LEDGER, "会議体で選ぶ", body, by, before=before or COMMON, after=name or COMMON)


def body_of(name: str, input_dir: Path, archive: Path, transcripts: Path) -> str:
    """その会議の会議体。会議情報に書いてあればそれ、なければ保管してある所。分からなければ空。"""
    record = peek_recorded(name, transcripts)  # 出力の名前が録音と違うとき（<名前>_話者分離なし など）は、記録の引数から録音の名前を知る
    command = record.origin().get("command") if record else None
    for stem in dict.fromkeys([name, *([Path(command[0]).stem] if command else [])]):
        info = input_dir / f"{stem}.会議情報.txt"
        if info.exists() and (body := parse(info.read_text(encoding="utf-8"))["会議体"]):
            return body
    for folder in meetings(archive) if archive.is_dir() else []:
        try:
            origin = read_json(folder / INFO_FILE).get("元", "")
        except (OSError, ValueError):  # 読めない会議情報があっても、ほかの会議の Word は作る
            origin = ""
        if name in (folder.name, Path(origin).name):
            return folder.parent.name
    return ""


def template_for(md: Path, input_dir: Path = INPUT, archive: Path = ARCHIVE, private: Path = PRIVATE,
                 transcripts: Path = TRANSCRIPTS) -> tuple[Path, str]:
    """議事録 md から Word を作るときのテンプレートと、その説明（REQ-U41）。選んだものが使えなければ、共通のひな形にして知らせる。"""
    body = body_of(meeting_folder_of(md).name, input_dir, archive, transcripts)
    try:
        name = body_definition(archive, body).get("テンプレート", "") if body else ""
        active = bool(name) and registered(private).get(name, {}).get("状態") == ACTIVE
    except (OSError, ValueError) as e:
        return TEMPLATE, f"注意：会議体「{body}」の定義かテンプレートの一覧を読めないので、{COMMON}で作ります（{type(e).__name__}）"
    if not name:
        return TEMPLATE, f"{COMMON}（{f'会議体「{body}」では選んでいない' if body else '会議体が決まっていない'}）"
    if not active or not file_of(name, private).exists():
        return TEMPLATE, f"注意：会議体「{body}」のテンプレート「{name}」が見つからないか、使わない状態なので、{COMMON}で作ります"
    return file_of(name, private), f"{name}（会議体「{body}」）"


def main() -> None:
    args = sys.argv[1:]
    if args == ["list"]:
        for r in listing():
            print("\t".join(r[c] for c in COLUMNS))
    elif args[:1] in (["add"], ["replace"]) and len(args) == 3:
        kept = save_word(args[1], Path(args[2]), PRIVATE, DEFAULT_BY, replace=args[0] == "replace")
        print("登録しました。そのまま残る文字：" + (" ／ ".join(kept) or "なし"))
    elif args[:1] in (["stop"], ["resume"]) and len(args) == 2:
        set_state(args[1], STOPPED if args[0] == "stop" else ACTIVE, ARCHIVE, PRIVATE, DEFAULT_BY)
        print("変えました")
    elif args[:1] == ["choose"] and len(args) in (2, 3):
        choose(args[1], args[2] if args[2:] else "", ARCHIVE, PRIVATE, DEFAULT_BY)
        print("変えました")
    else:
        raise ToolError("U101", "使い方：word_templates.py list | add <名前> <Word> | replace <名前> <Word> | stop <名前> | resume <名前> | choose <会議体> [<名前>]")


if __name__ == "__main__":
    step_main(main)
