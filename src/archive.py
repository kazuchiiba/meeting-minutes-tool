"""議事録の保管場所（MeetingMinutesFiles/）への保管・会議の移動・台帳の作り直し（GitHub Issue #4・#35、要件 REQ-M）。

保管場所は作業フォルダの中の MeetingMinutesFiles/。GitHub で管理するのは外枠（FRAME）だけで、
中身（記録者が足した会議体・会議・議事録・台帳など）は一切上げない（REQ-M02・M09。.gitignore と tools/export_public.py）。

使い方（プロジェクトルートで）:
    # 記録者が確認した議事録を保管する（会議体を書かなければ「その他」）
    .venv/Scripts/python src/archive.py store output_MeetingMinutes/<名前> --confirmed --body <会議体> --kind 社内定例
    # 会議を別の会議体へ移す（OneDrive の中なら、同期を止めてから --sync-paused を付ける）
    .venv/Scripts/python src/archive.py move MeetingMinutesFiles/<会議体>/<日付>_<会議名> --body <移す先の会議体>
    # 管理台帳を作り直す
    .venv/Scripts/python src/archive.py rebuild
    # 会議体を作る・会議体の一覧・決定と課題と TODO の一覧（統合アプリの画面と同じ関数）
    .venv/Scripts/python src/archive.py create-body <会議体> --purpose <目的> --frequency 週次
    .venv/Scripts/python src/archive.py bodies
    .venv/Scripts/python src/archive.py decisions --status 有効

ファイルは消さない・上書きしない。前の正規版は old/ へ移す（paths.move_into）。
"""

import argparse
import csv
import html
import json
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from errors import ToolError, step_main
from meeting_info import parse
from paths import EVIDENCE, MINUTES, OLD, ROOT, TRANSCRIPTS, move_into

ARCHIVE = ROOT / "MeetingMinutesFiles"
OTHER = "その他"
TEMPLATE = "_template"
KINDS_FILE = "会議の種類.json"
BODY_FILE = "会議体の定義.json"
INFO_FILE = "会議情報.json"
DECISIONS_FILE = "決定台帳.csv"
INDEX_CSV = "管理台帳.csv"
INDEX_HTML = "管理台帳.html"
ALL_DECISIONS = "全体の決定一覧.csv"
HISTORY_FILE = "会議体の台帳.json"
REVIEW = "確認"
HITS = "当たった割合.json"
# 外枠（表 M-6）。GitHub に上げてよいのはこのファイルだけ（.gitignore と tools/export_public.py が使う。REQ-M09）
SAMPLE_BODY = "_sample_会議体"
SAMPLE_MEETING = f"{SAMPLE_BODY}/20260105_サンプルの週次定例"
FRAME = (
    "README.md",
    f"{TEMPLATE}/{KINDS_FILE}",
    f"{TEMPLATE}/{BODY_FILE}",
    f"{TEMPLATE}/{INFO_FILE}",
    "_sample_管理台帳.csv",
    f"{SAMPLE_BODY}/{BODY_FILE}",
    f"{SAMPLE_BODY}/{DECISIONS_FILE}",
    f"{SAMPLE_MEETING}/{INFO_FILE}",
    f"{SAMPLE_MEETING}/{DECISIONS_FILE}",
    f"{SAMPLE_MEETING}/20260105_サンプルの週次定例_議事録.docx",
    f"{SAMPLE_MEETING}/{EVIDENCE}/20260105_サンプルの週次定例_議事録.md",
)
DECISION_COLUMNS = ["番号", "種類", "内容", "状態", "決めた日", "出典の会議", "テーマのタグ", "置き換えた先の番号", "担当", "期限"]
INDEX_COLUMNS = ["会議体", "日付", "会議名", "会議の区分", "会議パターン", "参加者", "議事録", "会議情報"]
BAD_CHARS = re.compile(r'[\\/:*?"<>|]')
SYNCED = ("OneDrive", "Dropbox", "Google Drive", "iCloud")


def is_frame(name: str) -> bool:
    """外枠・サンプルの名前か（「_」で始まるものは会議体・会議として扱わない。REQ-M59）。"""
    return name.startswith("_")


def read_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def check_root(root: Path) -> Path:
    """保管場所は作業フォルダの中の MeetingMinutesFiles/ だけ（REQ-M01・M02。テストは一時フォルダの同じ名前）。"""
    if root.name != ARCHIVE.name:
        raise ToolError("S101", f"保管場所は {ARCHIVE.name}/ にしてください（今の指定：{root}）")
    return root


def safe_name(name: str, what: str) -> str:
    """フォルダ名に使えるか確かめる（REQ-M43）。使えない文字があれば、理由を出して止める。"""
    name = name.strip()
    if not name or BAD_CHARS.search(name) or is_frame(name) or name in (".", "..", REVIEW):
        raise ToolError("U303", f"{what}「{name}」はフォルダ名に使えません（使えない文字：\\ / : * ? \" < > |、先頭の _、「{REVIEW}」）")
    return name


def kinds(root: Path) -> list[str]:
    """会議の種類の定義表（実物がなければひな形から作る。REQ-M41）。"""
    path = root / KINDS_FILE
    if not path.exists():
        shutil.copy2(root / TEMPLATE / KINDS_FILE, path)
    return [k["種類"] for k in read_json(path)["種類"]]


def bodies(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not is_frame(p.name) and p.name != REVIEW)


def meetings(root: Path) -> list[Path]:
    """保管されている会議のフォルダ（サンプル・ひな形は入れない。REQ-M59）。"""
    found = []
    for body in bodies(root):
        found += [p for p in sorted((root / body).iterdir()) if p.is_dir() and (p / INFO_FILE).exists()]
    return found


def load_history(root: Path) -> dict:
    return read_json(root / HISTORY_FILE, {"history": []})


def log(root: Path, by: str, meeting: str, action: str, before, after) -> None:
    """会議体の変更の履歴に1行足す。前の行は変えない（REQ-M67）。"""
    data = load_history(root)
    data["history"].append({"at": datetime.now().isoformat(timespec="seconds"), "by": by, "meeting": meeting,
                            "action": action, "before": before, "after": after})
    write_json(root / HISTORY_FILE, data)


def set_body_template(root: Path, body: str, name: str, by: str) -> str:
    """会議体の定義の「テンプレート」（議事録の Word のひな形の名前。空なら共通のひな形）を変える。返すのは前の名前（REQ-U19）。"""
    check_root(root)
    definition = body_definition(root, safe_name(body, "会議体の名前"))
    if not definition:
        raise ToolError("U303", f"会議体「{body}」がありません")
    before = definition.get("テンプレート", "")
    if before != name:
        save_definition(root, body, {**definition, "テンプレート": name})
        log(root, by, "", "テンプレートを変える", before, name)
    return before


def body_definition(root: Path, body: str) -> dict:
    return read_json(root / body / BODY_FILE, {})


def save_definition(root: Path, body: str, definition: dict) -> None:
    write_json(root / body / BODY_FILE, {**definition, "変更日": date.today().isoformat()})


def create_body(root: Path, body: str, by: str, meeting: str = "", **fields) -> Path:
    """会議体を作る（記録者が決めたときだけ呼ぶ。REQ-M45）。定義はひな形の項目から作る（表 M-3）。"""
    folder = root / safe_name(body, "会議体の名前")
    if (folder / BODY_FILE).exists():
        return folder
    definition = {**read_json(root / TEMPLATE / BODY_FILE), **fields, "名前": body, "作った日": date.today().isoformat()}
    folder.mkdir(parents=True, exist_ok=True)
    save_definition(root, body, definition)
    log(root, by, meeting, "会議体を作る", None, definition)
    return folder


def new_body(root: Path, body: str, purpose: str = "", frequency: str = "", by: str = "記録者") -> Path:
    """記録者が画面やコマンドで会議体を作る。同じ名前があれば止める。作ったら台帳を作り直す（REQ-U20）。"""
    check_root(root)
    name = safe_name(body, "会議体の名前")
    if name == OTHER or (root / name / BODY_FILE).exists():
        raise ToolError("U303", f"会議体「{name}」はもうあります")
    folder = create_body(root, name, by, 目的=purpose, 頻度=frequency)
    rebuild(root)
    return folder


def meeting_date(info: dict, name: str) -> str:
    """会議の日付（YYYYMMDD）。会議情報の日時、なければフォルダ名の先頭の8桁。"""
    if m := re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", info.get("日時", "")):
        return f"{int(m[1]):04}{int(m[2]):02}{int(m[3]):02}"
    if m := re.match(r"(\d{8})", name):
        return m[1]
    raise ToolError("U302", "会議の日付が分かりません。--date YYYYMMDD で指定してください")


def latest_docx(source: Path) -> Path:
    found = [f for f in sorted(source.glob("*.docx")) if not f.name.startswith("~$")]
    if not found:
        raise ToolError("A102", f"{source} に議事録の Word がありません")
    return max(found, key=lambda f: f.stat().st_mtime)


def audio_of(name: str) -> str:
    found = [f for f in sorted((ROOT / "input").glob(f"{name}.*")) if not f.name.endswith(".txt")]
    return found[0].relative_to(ROOT).as_posix() if found else ""


def check_day(day: str) -> str:
    """--date の値が YYYYMMDD の実在する日付か確かめる。"""
    try:
        datetime.strptime(day, "%Y%m%d")
    except ValueError:
        raise ToolError("U302", f"日付「{day}」は YYYYMMDD（例：20260105）で指定してください") from None
    return day


def target_folder(root: Path, body: str, stem: str, source: str, span: str) -> tuple[Path, bool]:
    """置き先と、同じ会議の確定し直しかを返す。同じ名前で別の録音なら _2・_3 を付ける（REQ-M43）。

    同じ会議（同じ名前・元・時間の範囲）が別の会議体へ移されていても、その会議を確定し直す（二重に保管しない）。
    """
    for folder in meetings(root):
        old = read_json(folder / INFO_FILE)
        if re.fullmatch(rf"{re.escape(stem)}(_\d+)?", folder.name) and (old.get("元"), old.get("時間の範囲")) == (source, span):
            return folder, True
    parent = root / body
    for n in range(1, 100):
        folder = parent / (stem if n == 1 else f"{stem}_{n}")
        old = read_json(folder / INFO_FILE)
        if old is None and not folder.exists():
            return folder, False
    raise ToolError("U303", f"{parent} に同じ名前の会議が多すぎます")


def store(root: Path, source: Path, *, confirmed: bool, body: str = "", kind: str = "", name: str = "",
          day: str = "", span: str = "", tags: list[str] | None = None, by: str = "記録者") -> Path:
    """作業の置き場の会議（output_MeetingMinutes/<名前>/）の確定版を、保管場所に写す（REQ-M51〜M57）。

    作業の置き場のファイルは動かさない。音声は写さず、会議情報に場所を書く（REQ-M08）。
    """
    check_root(root)
    if not confirmed:
        raise ToolError("U301", "記録者が確認した議事録だけを保管します。確認したら --confirmed を付けてください（REQ-M54）")
    source = source.resolve()
    key = source.name
    info_txt = ROOT / "input" / f"{key}.会議情報.txt"
    found = parse(info_txt.read_text(encoding="utf-8")) if info_txt.exists() else {}
    kind = kind or OTHER
    known = kinds(root)
    if kind not in known:
        raise ToolError("U205", f"会議の種類「{kind}」は {KINDS_FILE} にありません（{' / '.join(known)}）")
    body = safe_name(body or OTHER, "会議体の名前")
    title = safe_name(name or found.get("会議名") or key, "会議名")
    stem = f"{check_day(day) if day else meeting_date(found, key)}_{title}"
    if body == OTHER:
        (root / OTHER).mkdir(parents=True, exist_ok=True)
    elif not (root / body / BODY_FILE).exists():
        create_body(root, body, by, stem)
    origin = str(source.relative_to(ROOT)) if source.is_relative_to(ROOT) else str(source)
    folder, again = target_folder(root, body, stem, origin, span)
    body = folder.parent.name
    folder.mkdir(parents=True, exist_ok=True)
    official = folder / f"{folder.name}_議事録.docx"
    if again and official.exists():
        move_into(official, folder / OLD)  # 前の正規版は消さずに old/ へ（REQ-M53）
    shutil.copy2(latest_docx(source), official)
    evidence = folder / EVIDENCE
    evidence.mkdir(exist_ok=True)
    transcript = TRANSCRIPTS / key / f"{key}.txt"
    copies = sorted((source / EVIDENCE).glob("*.md")) if (source / EVIDENCE).exists() else []
    for f in copies + ([transcript] if transcript.exists() else []):
        if (evidence / f.name).exists():
            move_into(evidence / f.name, evidence / OLD)  # 前の版は上書きせず old/ へ
        shutil.copy2(f, evidence / f.name)
    info = {**read_json(root / TEMPLATE / INFO_FILE), "会議名": title, "日付": stem[:8], "会議体": body,
            "会議の区分": kind, "会議パターン": found.get("会議の種類", ""), "参加者": found.get("参加者", []),
            "記録者": found.get("記録者", ""), "テーマのタグ": tags or [], "音声": audio_of(key), "時間の範囲": span,
            "元": origin,
            "確認済み": True, "保管した日時": datetime.now().isoformat(timespec="seconds")}
    write_json(folder / INFO_FILE, info)
    if not (folder / DECISIONS_FILE).exists():
        write_csv(folder / DECISIONS_FILE, DECISION_COLUMNS, [])
    log(root, by, folder.name, "会議を入れる", None, f"{body}/{folder.name}")
    rebuild(root)
    return folder


def glossary_candidates(source: Path) -> str:
    """保管した確定版と下書きを比べて、用語集の候補を出す（REQ-G14）。出せなくても保管は終わっているので、止めずに理由を返す。"""
    from glossary_revise import from_folder, message

    try:
        return message(from_folder(source.resolve()))
    except ToolError as e:
        return (f"用語集の候補は出せませんでした：{e.message}（{e.error_code}）。"
                f"直してから出すとき：.venv/Scripts/python src/glossary_revise.py {source.name}")


def count_files(folder: Path) -> int:
    return sum(1 for f in folder.rglob("*") if f.is_file())


def synced(path: Path) -> bool:
    return any(part in SYNCED or part.startswith("OneDrive") for part in path.resolve().parts)


def move(root: Path, meeting: Path, body: str, *, sync_paused: bool, by: str = "記録者") -> Path:
    """会議のフォルダを別の会議体へ移す（REQ-M58・M33）。消さずに移動し、前後でファイルの数を確かめる。"""
    check_root(root)
    if synced(root) and not sync_paused:
        raise ToolError("S401", "保管場所はクラウドに同期されるフォルダにあります。移す間は同期を止めてください"
                                "（OneDrive ならタスクバーの雲のアイコン → 設定 → 同期の一時停止）。止めたら --sync-paused を付けて、もう一度実行してください")
    body = safe_name(body, "会議体の名前")
    if not (meeting.resolve().parent.parent == root.resolve() and (meeting / INFO_FILE).exists()):
        raise ToolError("U303", f"{meeting} は保管場所の会議のフォルダではありません")
    if body != OTHER and not (root / body / BODY_FILE).exists():
        raise ToolError("U303", f"会議体「{body}」がありません。先に会議体を作ってください")
    if meeting.parent.name == body:
        raise ToolError("U303", f"この会議は、もう会議体「{body}」に入っています")
    if (root / body / meeting.name).exists():
        raise ToolError("U303", f"会議体「{body}」に同じ名前の会議「{meeting.name}」があります。名前を確かめてください")
    before = count_files(meeting)
    origin = meeting.parent.name
    dest_parent = root / body
    dest_parent.mkdir(parents=True, exist_ok=True)
    moved = move_into(meeting, dest_parent)
    if count_files(moved) != before:
        raise ToolError("A201", f"移したあとのファイルの数が合いません（前 {before}・後 {count_files(moved)}）。{moved} を確かめてください")
    info = read_json(moved / INFO_FILE)
    info["会議体"] = body
    write_json(moved / INFO_FILE, info)
    log(root, by, moved.name, "会議を移す", origin, body)
    rebuild(root)
    return moved


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    """Excel で開ける CSV（UTF-8 BOM 付き）。"""
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def index_rows(found: list[Path], root: Path) -> list[dict]:
    rows = []
    for folder in found:
        info = read_json(folder / INFO_FILE)
        docx = folder / f"{folder.name}_議事録.docx"
        rows.append({"会議体": folder.parent.name, "日付": info.get("日付", ""), "会議名": info.get("会議名", ""),
                     "会議の区分": info.get("会議の区分", ""), "会議パターン": info.get("会議パターン", ""),
                     "参加者": "、".join(info.get("参加者", [])),
                     "議事録": docx.relative_to(root).as_posix() if docx.exists() else "",
                     "会議情報": (folder / INFO_FILE).relative_to(root).as_posix()})
    return sorted(rows, key=lambda r: (r["日付"], r["会議体"]))


def meeting_list(root: Path) -> list[dict]:
    """管理台帳と同じ会議の一覧を、ファイルを書かずに返す。保管場所がなければ空（統合アプリケーションのホームなど。REQ-U06）。"""
    return index_rows(meetings(root), root) if root.is_dir() else []


BODY_COLUMNS = ["会議体", "目的", "頻度", "メンバー", "会議の数", "最後の会議", "作った日", "終えた日"]
DECISION_VIEW_COLUMNS = ["会議体", *DECISION_COLUMNS]


def body_list(root: Path, listed: list[dict] | None = None) -> list[dict]:
    """会議体ごとの定義と会議の数を、ファイルを書かずに返す（統合アプリの会議体と保管。REQ-U20）。「その他」は定義なし。

    listed は meeting_list の結果（もう読んであれば渡すと、会議を読み直さない）。
    """
    if not root.is_dir():
        return []
    listed = meeting_list(root) if listed is None else listed
    rows = []
    for body in bodies(root):
        d = body_definition(root, body)
        days = sorted(r["日付"] for r in listed if r["会議体"] == body)
        rows.append({"会議体": body, "目的": d.get("目的", ""), "頻度": d.get("頻度", ""), "メンバー": "、".join(d.get("メンバー", [])),
                     "会議の数": str(len(days)), "最後の会議": days[-1] if days else "",
                     "作った日": d.get("作った日", ""), "終えた日": d.get("終えた日", "")})
    return rows


def decision_rows(found: list[Path]) -> list[dict]:
    """会議ごとの決定台帳の行に、会議体を付けて並べる（会議の順）。"""
    return [{"会議体": f.parent.name, **r} for f in found for r in read_csv(f / DECISIONS_FILE)]


def decision_list(root: Path, body: str = "", kind: str = "", status: str = "") -> list[dict]:
    """全体の決定一覧と同じ行（会議体の列付き）を、ファイルを書かずに返す。空でない条件で絞る（統合アプリの決定・課題・TODO。REQ-U21）。"""
    return pick_rows(decision_rows(meetings(root)) if root.is_dir() else [], 会議体=body, 種類=kind, 状態=status)


def pick_rows(rows: list[dict], **want: str) -> list[dict]:
    """列の値が want と同じ行だけを返す。空の条件は見ない。"""
    return [r for r in rows if all(not v or r.get(k) == v for k, v in want.items())]


def rebuild(root: Path) -> None:
    """管理台帳（CSV と HTML）・会議体の決定台帳・全体の決定一覧を、会議情報から作り直す（REQ-M12・M31〜M33）。手で編集しない。"""
    found = meetings(root)
    rows = index_rows(found, root)
    write_csv(root / INDEX_CSV, INDEX_COLUMNS, rows)
    every = decision_rows(found)
    for body in bodies(root):
        if body != OTHER:
            write_csv(root / body / DECISIONS_FILE, DECISION_COLUMNS, [r for r in every if r["会議体"] == body])
    write_csv(root / ALL_DECISIONS, DECISION_COLUMNS, every)
    (root / INDEX_HTML).write_text(index_html(rows, hit_rate(root)), encoding="utf-8")


def hit_rate(root: Path) -> tuple[int, int]:
    """入る会議体の候補で、確定した会議体が1位と同じだった数と、確定した数（REQ-M70）。"""
    results = read_json(root / REVIEW / HITS, [])
    return sum(1 for r in results if r["1位"] == r["確定"]), len(results)


def index_html(rows: list[dict], rate: tuple[int, int]) -> str:
    """人が読む管理台帳。会議の区分で絞り込める（REQ-M17・M42）。"""
    esc = html.escape
    options = "".join(f"<option>{esc(k)}</option>" for k in sorted({r["会議の区分"] for r in rows}))
    head = "".join(f"<th>{esc(c)}</th>" for c in INDEX_COLUMNS)
    body = "".join("<tr data-kind='{}'>{}</tr>".format(esc(r["会議の区分"]), "".join(
        f"<td><a href='{esc(quote(r[c]))}'>{esc(r[c])}</a></td>" if c in ("議事録", "会議情報") and r[c] else f"<td>{esc(r[c])}</td>"
        for c in INDEX_COLUMNS)) for r in rows)
    hit, total = rate
    note = f"入る会議体の候補が当たった割合：{hit}/{total}（{hit / total:.0%}）" if total else "入る会議体の候補は、まだ確定されていません"
    return f"""<!DOCTYPE html><html lang="ja"><meta charset="utf-8"><title>管理台帳</title>
<style>body{{font:15px/1.6 "Yu Gothic UI",Meiryo,sans-serif;margin:24px}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccd;padding:4px 8px}}</style>
<h1>管理台帳</h1><p>このファイルは自動で作り直されます。手で編集しないでください。</p><p>{esc(note)}</p>
<label>会議の区分で絞り込む：<select id="k"><option value="">すべて</option>{options}</select></label>
<table><tr>{head}</tr>{body}</table>
<script>document.getElementById('k').onchange=e=>document.querySelectorAll('tr[data-kind]').forEach(t=>t.hidden=e.target.value&&t.dataset.kind!==e.target.value)</script></html>"""


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("store", help="記録者が確認した議事録を保管する")
    s.add_argument("source", type=Path, help=f"{MINUTES.name}/<名前>")
    s.add_argument("--confirmed", action="store_true", help="記録者が議事録を確認した")
    s.add_argument("--body", default="", help="会議体（空なら「その他」）")
    s.add_argument("--kind", default="", help="会議の区分（会議の種類の定義表の名前。空なら「その他」）")
    s.add_argument("--name", default="", help="会議名（空なら会議情報の会議名）")
    s.add_argument("--date", default="", help="日付 YYYYMMDD（空なら会議情報の日時）")
    s.add_argument("--range", default="", help="1つの録音に複数の会議があるときの、この会議の時間の範囲（例：0:00-32:10）")
    s.add_argument("--tags", default="", help="テーマのタグ（「、」区切り）")
    m = sub.add_parser("move", help="会議を別の会議体へ移す")
    m.add_argument("meeting", type=Path)
    m.add_argument("--body", required=True)
    m.add_argument("--sync-paused", action="store_true", help="クラウドの同期を止めた")
    sub.add_parser("rebuild", help="管理台帳を作り直す")
    c = sub.add_parser("create-body", help="会議体を作る")
    c.add_argument("body")
    c.add_argument("--purpose", default="", help="目的")
    c.add_argument("--frequency", default="", help="頻度（例：週次）")
    sub.add_parser("bodies", help="会議体の一覧を、タブ区切りで出す（統合アプリの会議体と保管と同じ）")
    d = sub.add_parser("decisions", help="決定・課題・TODO の一覧を、タブ区切りで出す（統合アプリと同じ）")
    d.add_argument("--body", default="")
    d.add_argument("--kind", default="", help="決定事項・TODO・残論点")
    d.add_argument("--status", default="", help="有効・置き換え済み・保留（空ならすべて）")
    args = parser.parse_args()
    if args.command == "store":
        tags = [t.strip() for t in re.split(r"[、,]", args.tags) if t.strip()]
        folder = store(ARCHIVE, args.source, confirmed=args.confirmed, body=args.body, kind=args.kind,
                       name=args.name, day=args.date, span=args.range, tags=tags)
        print(f"保管しました：{folder.relative_to(ROOT)}")
        from body_candidates import save_candidates

        if save_candidates(ARCHIVE, folder):
            print(f"会議体の候補があります。確認画面：.venv/Scripts/python src/body_review.py {folder.relative_to(ROOT)}")
        print(glossary_candidates(args.source))
    elif args.command == "create-body":
        print(f"作りました：{new_body(ARCHIVE, args.body, args.purpose, args.frequency).relative_to(ROOT)}")
    elif args.command in ("bodies", "decisions"):
        columns, rows = ((BODY_COLUMNS, body_list(ARCHIVE)) if args.command == "bodies" else
                         (DECISION_VIEW_COLUMNS, decision_list(ARCHIVE, args.body, args.kind, args.status)))
        for r in rows:
            print("\t".join(r.get(c, "") for c in columns))
    elif args.command == "move":
        folder = move(ARCHIVE, args.meeting.resolve(), args.body, sync_paused=args.sync_paused)
        print(f"移しました：{folder.relative_to(ROOT)}")
    else:
        rebuild(ARCHIVE)
        print(f"作り直しました：{ARCHIVE.name}/{INDEX_CSV}・{INDEX_HTML}")


if __name__ == "__main__":
    step_main(main)
