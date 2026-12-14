"""統合アプリケーションの画面（GitHub Issue #71、要件 REQ-U01〜U08・U15〜U18）。

画面は、今の確認画面と同じく、この PC の中だけで動き、起動のたびに作る合言葉の付いた URL でしか開けない。
画面とコマンドは、同じ機能の本体（archive.py などの関数）を呼ぶ入口で、ここに処理は書かない。
保存する画面（ACTIONS にある画面）は、合言葉をフォームに入れて POST で送る。
メニューは app_screens.py の画面の一覧から作る。中身を作る関数が PAGES にない画面は「作成中」の画面になる。

使い方（プロジェクトルートで。Ctrl+C で終わる）:
    .venv/Scripts/python src/app.py                 # 画面を開く
    .venv/Scripts/python src/app.py --no-browser    # URL を表示するだけ
    .venv/Scripts/python src/app.py list            # ホームと同じ会議の一覧を、タブ区切りで出す
    .venv/Scripts/python src/app.py screens         # 画面の一覧（作成中かどうか）を出す
"""

import argparse
import secrets
import webbrowser
from dataclasses import dataclass
from html import escape as esc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from app_screens import ROLES, SCREENS, USER, find, menu
from archive import ARCHIVE, INDEX_COLUMNS, meeting_list
from errors import ToolError
from paths import MINUTES, TRANSCRIPTS
from records import COLUMNS as RECORD_COLUMNS
from records import records
from run_status import OVERVIEW_COLUMNS, OVERVIEW_STATES, overview
from setting import CHOICES, DEFAULTS, PRIVATE, SETTING, items, load, save

HOME_COLUMNS = [c for c in INDEX_COLUMNS if c != "会議情報"]


@dataclass(frozen=True)
class Places:
    """画面が読む場所。テストでは一時フォルダに差し替える。"""
    archive: Path = ARCHIVE
    transcripts: Path = TRANSCRIPTS
    minutes: Path = MINUTES
    setting: Path = SETTING


@dataclass(frozen=True)
class View:
    """1枚の画面を作るときの、フォームに入れる値と、保存した結果の知らせ。"""
    token: str = ""
    role: str = USER
    screen_id: str = ""
    notice: str = ""
    error: str = ""

    def form(self, body: str, button: str = "保存") -> str:
        hidden = "".join(f"<input type=hidden name={k} value='{esc(v)}'>" for k, v in (("t", self.token), ("r", self.role), ("p", self.screen_id)))
        return f"<form method=post>{hidden}{body}<p><button>{esc(button)}</button></p></form>"

    def message(self) -> str:
        return "".join(f"<div class='msg {kind}' role=alert>{esc(text)}</div>" for kind, text in (("ok", self.notice), ("ng", self.error)) if text)

STYLE = """:root{--ink:#1f2937;--sub:#6b7280;--line:#e5e7eb;--bg:#f5f7fb;--side:#14213d;--side2:#1d2d50;--accent:#3b82f6;--ok:#059669}
*{box-sizing:border-box}body{font:15px/1.7 "Yu Gothic UI","Segoe UI",Meiryo,sans-serif;margin:0;color:var(--ink);background:var(--bg);display:flex;min-height:100vh}
nav{width:250px;flex:none;background:var(--side);color:#cbd5e1;padding:20px 14px}nav .brand{color:#fff;font-weight:700;font-size:17px;padding:0 8px 14px}
.roles{display:flex;background:var(--side2);border-radius:8px;padding:3px;margin-bottom:8px}.roles a,.roles span{flex:1;text-align:center;font-size:12px;padding:5px 4px;border-radius:6px;color:#cbd5e1;text-decoration:none}
.roles span{background:var(--accent);color:#fff;font-weight:600}nav h3{font-size:11px;letter-spacing:.08em;color:#8b9bb8;margin:18px 8px 4px;font-weight:600}
nav a.m{display:flex;justify-content:space-between;align-items:center;color:#e2e8f0;text-decoration:none;padding:6px 10px;border-radius:6px;font-size:14px}
nav a.m:hover{background:var(--side2)}nav a.m.wip{color:#94a3b8}nav a.m.on{background:var(--accent);color:#fff}
nav a.m.on .badge{background:rgba(255,255,255,.22);color:#fff}
.badge{font-size:10px;padding:1px 7px;border-radius:999px;background:#334366;color:#cbd5e1;white-space:nowrap}
main{flex:1;padding:28px 36px;max-width:1180px}header{margin-bottom:20px}header .g{font-size:12px;color:var(--sub)}h1{font-size:24px;margin:2px 0 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:14px;margin-bottom:18px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:16px 18px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card .n{font-size:26px;font-weight:700}.card .l{font-size:12px;color:var(--sub)}
.panel{background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden;box-shadow:0 1px 2px rgba(16,24,40,.04)}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:10px 14px;text-align:left;border-bottom:1px solid var(--line)}
th{background:#f9fafb;color:var(--sub);font-size:12px;font-weight:600}tr:last-child td{border-bottom:0}tbody tr:hover{background:#f8fbff}
.empty{color:var(--sub);padding:28px;text-align:center}
.wipcard{max-width:640px;background:#fff;border:1px dashed #cbd5e1;border-radius:12px;padding:24px 28px}
.wipcard .t{font-weight:700;font-size:16px;margin-bottom:8px}.wipcard dl{display:grid;grid-template-columns:140px 1fr;gap:6px 12px;margin:14px 0 0;font-size:14px}
.wipcard dt{color:var(--sub)}.wipcard dd{margin:0}.st{font-size:12px;padding:2px 9px;border-radius:999px;background:#eef2f7;white-space:nowrap}
.st-処理中{background:#dbeafe;color:#1d4ed8}.st-止まった{background:#fef3c7;color:#92400e}.st-エラー{background:#fee2e2;color:#b91c1c}
.st-済{background:#d1fae5;color:#065f46}.lead{color:var(--sub);font-size:13px;margin:-8px 0 14px}
h2{font-size:16px;margin:22px 0 8px}input,select{font:inherit;padding:5px 8px;border:1px solid #cbd5e1;border-radius:6px;min-width:150px}
input.wide{width:100%;max-width:560px}button{font:inherit;font-weight:600;background:var(--accent);color:#fff;border:0;border-radius:8px;padding:8px 22px;cursor:pointer}
.msg{border-radius:10px;padding:10px 14px;margin-bottom:14px;font-size:14px}.msg.ok{background:#d1fae5;color:#065f46}.msg.ng{background:#fee2e2;color:#b91c1c}"""


def cell(r: dict, c: str) -> str:
    """ホームとコマンドの list で同じ見せ方にする（議事録は、あるかないか）。"""
    return ("あり" if r[c] else "なし") if c == "議事録" else r[c]


def cards(items: list[tuple[str, int]]) -> str:
    return "<div class=cards>" + "".join(
        f"<div class=card><div class=n>{n}</div><div class=l>{esc(label)}</div></div>" for label, n in items) + "</div>"


def table(rows: list[dict], columns: list[str], show=None) -> str:
    show = show or (lambda r, c: esc(r[c]))
    head = "".join(f"<th>{esc(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{show(r, c)}</td>" for c in columns) + "</tr>" for r in rows)
    return f"<div class=panel><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def empty(message: str) -> str:
    return f"<div class='panel empty'>{esc(message)}</div>"


def home(places: Places, view: View) -> str:
    rows = meeting_list(places.archive)
    if not rows:
        return empty("保管されている会議はありません。")
    return (cards([("保管されている会議", len(rows)), ("議事録がある会議", sum(bool(r["議事録"]) for r in rows)),
                   ("会議体", len({r["会議体"] for r in rows}))])
            + table(rows, HOME_COLUMNS, lambda r, c: esc(cell(r, c))))


NO_RECORDS = "処理の記録がある録音はありません。"


def run_status_page(places: Places, view: View) -> str:
    """録音ステータス確認（REQ-U15）。記録は読むだけ。"""
    rows = overview(places.transcripts)
    if not rows:
        return empty(NO_RECORDS)

    def show(r: dict, c: str) -> str:
        return f"<span class='st st-{esc(r[c])}'>{esc(r[c])}</span>" if c == "状態" else esc(r[c])

    return (cards([(state, sum(r["状態"] == state for r in rows)) for state in OVERVIEW_STATES])
            + "<p class=lead>止まった録音は、同じ録音をもう一度始めると続きから行います。残り時間と順番待ちは、これから足します。</p>"
            + table(rows, OVERVIEW_COLUMNS, show))


def records_page(places: Places, view: View) -> str:
    """処理の記録と精度（REQ-U16）。記録は読むだけ。"""
    rows = records(places.transcripts, places.minutes)
    if not rows:
        return empty(NO_RECORDS)
    return ("<p class=lead>処理時間は分。記録がない値は空欄です。設定を変えた前と後の比べ方は、これから足します。</p>"
            + table(rows, RECORD_COLUMNS))


def field(row: dict) -> str:
    """設定の1項目の入力欄。選ぶ項目は選べる値から、ほかは文字で入れる。空欄は既定値。"""
    key, value = row["キー"], "" if row["設定値"] is None else str(row["設定値"])
    if key in CHOICES:
        options = [("", f"（既定値：{row['既定値']}）"), *((c, c) for c in CHOICES[key])]
        return (f"<select name='{esc(key)}'>" + "".join(
            f"<option value='{esc(v)}'{' selected' if v == value else ''}>{esc(label)}</option>" for v, label in options) + "</select>")
    return f"<input name='{esc(key)}' value='{esc(value)}' placeholder='既定値：{esc(str(row['既定値'] or ''))}'>"


def settings_page(places: Places, view: View) -> str:
    """設定（REQ-U17）。通知先は、それぞれの通知先の画面で変える。"""
    rows = [r for r in items(places.setting) if r["キー"] not in PRIVATE]
    body = "".join(
        f"<h2>{esc(sheet)}</h2>" + table(list(group), ["項目", "設定値", "入力できる値", "説明"],
                                         lambda r, c: field(r) if c == "設定値" else esc("" if r[c] is None else str(r[c])))
        for sheet, group in groupby(rows, key=itemgetter("シート")))
    return (view.message() + "<p class=lead>空欄にすると既定値で動きます。保存の前に全部の値を確かめ、1つでも外れていれば何も書きません。"
            "保存すると、前の設定は setting/old/ に残ります。</p>" + view.form(body))


def settings_changes(form: dict, _screen_id: str) -> dict:
    return {k: v for k, v in form.items() if k in DEFAULTS and k not in PRIVATE}


# 画面の ID → (宛先の項目, 知らせる内容)（REQ-U18）
NOTICES = {"user_notice": ("notify_user_mail", "ユーザーが直すエラー（U で始まるコード）"),
           "admin_notice": ("notify_admin_mail", "システム管理者が直すエラー（S で始まるコード）")}


def notice_page(places: Places, view: View) -> str:
    """ユーザーの通知先・管理者の通知先（REQ-U18）。宛先を登録するだけで、今はメールを送らない。"""
    key, what = NOTICES[view.screen_id]
    value = str(load(places.setting)[key] or "")
    return (view.message() + f"<p class=lead>{esc(what)}の知らせを送る宛先です。複数あるときは「,」で区切ります。"
            "今は登録だけで、メールは送りません（送り方は別に決めます）。GitHub に上げるときは、自動で空欄になります。</p>"
            + view.form(f"<div class=panel style='padding:18px'><label>メールアドレス<br><input class=wide name=mail value='{esc(value)}'></label></div>"))


def notice_changes(form: dict, screen_id: str) -> dict:
    return {NOTICES[screen_id][0]: form.get("mail", "")}


PAGES = {"home": home, "status": run_status_page, "records": records_page, "settings": settings_page,
         "user_notice": notice_page, "admin_notice": notice_page}  # 画面の ID → 中身を作る関数。ここにない画面は作成中の画面になる（REQ-U04）
# 画面の ID → フォームから変える値を作る関数（POST で呼び、保存は setting.save だけで行う）
ACTIONS = {"settings": settings_changes, "user_notice": notice_changes, "admin_notice": notice_changes}


def submit(places: Places, screen_id: str, form: dict) -> tuple[str, str]:
    """保存する画面の POST を本体に渡し、(知らせ, エラー) を返す。外れた値は理由を出して、何も書かない。"""
    try:
        backup = save(ACTIONS[screen_id](form, screen_id), places.setting)
    except ToolError as e:
        return "", f"保存しませんでした：{e.message}（{e.error_code}）"
    return (f"保存しました。前の設定は {backup.parent.parent.name}/{backup.parent.name}/{backup.name} に残しました。"
            if backup else "変わる値はありませんでした。"), ""  


def status(screen: dict) -> str:
    return "実装済み" if screen["id"] in PAGES else "作成中"


def wip(screen: dict) -> str:
    return (f"<div class=wipcard><div class=t>この画面は作成中です</div>できるまでは、今までどおりコマンドで使ってください。"
            f"<dl><dt>機能群</dt><dd>{esc(screen['機能群'])}</dd><dt>予定している中身</dt><dd>{esc(screen['説明'])}</dd>"
            f"<dt>関係する Issue</dt><dd>{esc(screen['Issue'])}</dd></dl></div>")


def render(places: Places, token: str, role: str, screen_id: str, screens=SCREENS, notice: str = "", error: str = "") -> str:
    """1枚の画面（メニュー・役割の切り替え・中身）を作る。screens はテストで画面の一覧を差し替えるときに使う。"""
    role = role if role in ROLES else USER
    screen = find(role, screen_id, screens)

    def link(r: str, p: str = "") -> str:
        return "?" + urlencode({"t": token, "r": r, **({"p": p} if p else {})})

    def item(s: dict) -> str:
        wip_mark = status(s) == "作成中"
        return (f"<a href='{esc(link(role, s['id']))}' class='m{' on' if s is screen else ''}{' wip' if wip_mark else ''}'>"
                f"{esc(s['名前'])}{'<span class=badge>作成中</span>' if wip_mark else ''}</a>")

    nav = "".join(f"<h3>{esc(group)}</h3>" + "".join(item(s) for s in items) for group, items in menu(role, screens))
    switch = "<div class=roles>" + "".join(
        f"<span>{esc(name)}</span>" if r == role else f"<a href='{esc(link(r))}'>{esc(name)}</a>" for r, name in ROLES.items()
    ) + "</div>"
    view = View(token, role, screen["id"], notice, error)
    content = PAGES[screen["id"]](places, view) if screen["id"] in PAGES else wip(screen)
    return (f"<!DOCTYPE html><html lang='ja'><meta charset='utf-8'><title>{esc(screen['名前'])}｜議事録作成ツール</title>"
            f"<style>{STYLE}</style><nav><div class=brand>議事録作成ツール</div>{switch}{nav}</nav>"
            f"<main><header><div class=g>{esc(ROLES[role])} ／ {esc(screen['機能群'])}</div><h1>{esc(screen['名前'])}</h1></header>"
            f"{content}</main></html>")


def make_server(places: Places) -> tuple[ThreadingHTTPServer, str]:
    """この PC の中だけで動く画面のサーバーと、開く URL を返す。URL の合言葉を知らない要求には答えない（REQ-U01）。"""
    token = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path, _, query = self.path.partition("?")
            q = parse_qs(query)
            given = q.get("t", [""])[0]
            if path != "/" or not secrets.compare_digest(given, token):
                return self.reply(404)
            role, screen_id = q.get("r", [USER])[0], q.get("p", [""])[0]
            self.reply(200, render(places, token, role, screen_id).encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            """保存する画面のフォーム。合言葉はフォームの中で確かめる。その役割の、保存する画面でなければ答えない。"""
            size = int(self.headers.get("Content-Length") or 0)
            if self.path.partition("?")[0] != "/" or not 0 < size <= 1_000_000:
                return self.reply(404)
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True).items()}
            role, screen_id = form.get("r", USER), form.get("p", "")
            if not secrets.compare_digest(form.get("t", ""), token) or screen_id not in ACTIONS or find(role, screen_id)["id"] != screen_id:
                return self.reply(404)
            notice, error = submit(places, screen_id, form)
            self.reply(200, render(places, token, role, screen_id, notice=notice, error=error).encode(), "text/html; charset=utf-8")

        def log_message(self, *args) -> None:
            """アクセスの記録は出さない。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return server, f"http://127.0.0.1:{server.server_port}/?t={token}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", choices=["list", "screens"], help="画面を開かずに一覧を出す")
    parser.add_argument("--no-browser", action="store_true", help="ブラウザを開かず、URL を表示するだけ")
    args = parser.parse_args()
    if args.command == "list":
        for r in meeting_list(ARCHIVE):
            print("\t".join(cell(r, c) for c in HOME_COLUMNS))
        return
    if args.command == "screens":
        for s in SCREENS:
            print("\t".join([ROLES[s["役割"]], s["機能群"], s["名前"], status(s)]))
        return
    server, url = make_server(Places())
    print(f"議事録作成ツールの画面：{url}", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    main()
