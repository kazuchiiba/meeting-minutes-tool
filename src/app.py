"""統合アプリケーションの画面（GitHub Issue #71、要件 REQ-U01〜U08）。

画面は、今の確認画面と同じく、この PC の中だけで動き、起動のたびに作る合言葉の付いた URL でしか開けない。
画面とコマンドは、同じ機能の本体（archive.py などの関数）を呼ぶ入口で、ここに処理は書かない。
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
from html import escape as esc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from app_screens import ROLES, SCREENS, USER, find, menu
from archive import ARCHIVE, INDEX_COLUMNS, meeting_list

HOME_COLUMNS = [c for c in INDEX_COLUMNS if c != "会議情報"]

STYLE = """body{font:16px/1.7 "Yu Gothic UI",Meiryo,sans-serif;margin:0;color:#222;display:flex;min-height:100vh}
nav{width:240px;background:#eef2f6;border-right:1px solid #abc;padding:12px 16px}nav h3{font-size:14px;color:#456;margin:16px 0 4px}
nav a{display:block;color:#123;text-decoration:none;padding:2px 6px;border-radius:4px}nav a.on{background:#2b5797;color:#fff}
nav .wip{color:#889}main{flex:1;padding:16px 28px;max-width:1100px}.role{font-size:14px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border:1px solid #bbb;padding:4px 8px;text-align:left}th{background:#e8eef7}
.note{background:#fff8e1;border:1px solid #f0d58c;padding:12px;border-radius:6px}"""


def cell(r: dict, c: str) -> str:
    """ホームとコマンドの list で同じ見せ方にする（議事録は、あるかないか）。"""
    return ("あり" if r[c] else "なし") if c == "議事録" else r[c]


def home(root: Path) -> str:
    rows = meeting_list(root)
    if not rows:
        return "<p>保管されている会議はありません。</p>"
    head = "".join(f"<th>{esc(c)}</th>" for c in HOME_COLUMNS)
    body = "".join("<tr>" + "".join(f"<td>{esc(cell(r, c))}</td>" for c in HOME_COLUMNS) + "</tr>" for r in rows)
    return f"<p>保管されている会議：{len(rows)}件</p><table><tr>{head}</tr>{body}</table>"


PAGES = {"home": home}  # 画面の ID → 中身を作る関数。ここにない画面は作成中の画面になる（REQ-U04）


def status(screen: dict) -> str:
    return "実装済み" if screen["id"] in PAGES else "作成中"


def wip(screen: dict) -> str:
    return (f"<div class=note><p><b>この画面は作成中です。</b>できるまでは、今までどおりコマンドで使ってください。</p>"
            f"<p>機能群：{esc(screen['機能群'])}<br>予定している中身：{esc(screen['説明'])}<br>"
            f"関係する Issue：{esc(screen['Issue'])}</p></div>")


def render(root: Path, token: str, role: str, screen_id: str, screens=SCREENS) -> str:
    """1枚の画面（メニュー・役割の切り替え・中身）を作る。screens はテストで画面の一覧を差し替えるときに使う。"""
    role = role if role in ROLES else USER
    screen = find(role, screen_id, screens)

    def link(r: str, p: str = "") -> str:
        return "?" + urlencode({"t": token, "r": r, **({"p": p} if p else {})})

    def item(s: dict) -> str:
        wip_mark = status(s) == "作成中"
        return (f"<a href='{esc(link(role, s['id']))}' class='{'on' if s is screen else ''}{' wip' if wip_mark else ''}'>"
                f"{esc(s['名前'])}{'（作成中）' if wip_mark else ''}</a>")

    nav = "".join(f"<h3>{esc(group)}</h3>" + "".join(item(s) for s in items) for group, items in menu(role, screens))
    others = " ｜ ".join(f"<a href='{esc(link(r))}'>{esc(name)}の画面へ</a>" for r, name in ROLES.items() if r != role)
    switch = f"<p class=role>{esc(ROLES[role])}の画面 ｜ {others}</p>"
    content = PAGES[screen["id"]](root) if screen["id"] in PAGES else wip(screen)
    return (f"<!DOCTYPE html><html lang='ja'><meta charset='utf-8'><title>{esc(screen['名前'])}｜議事録作成ツール</title>"
            f"<style>{STYLE}</style><nav>{switch}{nav}</nav><main><h1>{esc(screen['名前'])}</h1>{content}</main></html>")


def make_server(root: Path) -> tuple[ThreadingHTTPServer, str]:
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
            self.reply(200, render(root, token, role, screen_id).encode(), "text/html; charset=utf-8")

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
    server, url = make_server(ARCHIVE)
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
