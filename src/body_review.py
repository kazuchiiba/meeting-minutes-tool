"""会議体の候補の確認画面を開き、記録者が確定した候補だけを反映する（GitHub Issue #35・#36、要件 REQ-M45・M65〜M68・M70）。

使い方（プロジェクトルートで。確定するか Ctrl+C を押すと終わる）:
    .venv/Scripts/python src/body_review.py MeetingMinutesFiles/<会議体>/<日付>_<会議名> [--sync-paused]

画面はこの PC の中だけで動き、起動のたびに作る合言葉の付いた URL でしか開けない（声の確認画面と同じ作り）。
選ぶたびに下書きを保存し、閉じても続きから再開できる。保管場所がクラウドに同期されるフォルダにあり、
会議を移す候補を確定するときは、同期を止めてから --sync-paused を付けて開く（REQ-M58）。
"""

import argparse
import html
import json
import secrets
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from archive import (
    ARCHIVE,
    HITS,
    INFO_FILE,
    OTHER,
    REVIEW,
    body_definition,
    create_body,
    log,
    move,
    read_json,
    rebuild,
    safe_name,
    save_definition,
    synced,
    write_json,
)
from body_candidates import (
    CANDIDATES,
    NEW_BODY,
    REJECTED,
    review_folder,
    save_candidates,
)
from errors import step_main

MAX_BODY = 1_000_000
CHOOSE, EDIT, REJECT, HOLD = "選ぶ", "直して選ぶ", "却下", "保留"

STYLE = """body{font:16px/1.7 "Yu Gothic UI",Meiryo,sans-serif;max-width:860px;margin:0 auto;padding:24px 16px 120px;color:#222}
h2{font-size:20px;margin-top:32px}section{border:1px solid #ccd;border-radius:6px;padding:12px;margin-top:12px}
.m{font-size:14px;color:#444}label{margin-right:16px}input[type=text]{font:inherit;width:60%}
footer{position:fixed;left:0;right:0;bottom:0;background:#eef2f6;border-top:1px solid #abc;padding:12px 16px;text-align:center}"""

SCRIPT = """const $=(s,e=document)=>[...e.querySelectorAll(s)];
const collect=()=>({body:{choice:($('input[name=body]:checked')[0]||{}).value||'',value:$('#newname')[0].value},
 items:$('section.i').map(s=>({id:s.dataset.id,choice:($('input[type=radio]:checked',s)[0]||{}).value||'',value:$('input[type=text]',s)[0].value}))});
const send=(p,d)=>fetch(p+location.search,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});
const state=t=>document.getElementById('state').textContent=t;let timer;
document.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(async()=>{const r=await send('/draft',collect()).catch(()=>null);
 state(r?(r.ok?'途中の選択を保存しました':await r.text()):'画面のプログラムが止まっています')},400)});
document.getElementById('save').addEventListener('click',async()=>{clearTimeout(timer);const r=await send('/save',collect()).catch(()=>null);
 state(r?await r.text():'画面のプログラムが止まっています');document.getElementById('save').disabled=!!(r&&r.ok)});"""


def radio(name: str, value: str, label: str, checked: bool) -> str:
    return f"<label><input type=radio name='{html.escape(name)}' value='{html.escape(value)}'{' checked' if checked else ''}>{html.escape(label)}</label>"


def describe(c: dict) -> str:
    if c["種類"] == "新しい会議体":
        return f"新しい会議体「{c['名前']}」を作る（メンバー：{'、'.join(c['メンバー'])}、頻度：{c['頻度']}、入れる会議：{'、'.join(c['会議'])}）"
    return f"会議体「{c['会議体']}」の定義：{c['項目']}「{c['値']}」（{c['理由']}）"


def page(data: dict, draft: dict) -> str:
    esc = html.escape
    ranked = [c for c in data["候補"] if c["種類"] == "入る会議体"]
    others = [c for c in data["候補"] if c["種類"] != "入る会議体"]
    picked = (draft.get("body") or {}).get("choice", "")
    choices = "".join("<p>{}<br><span class=m>{}</span></p>".format(
        radio("body", c["会議体"], f"{c['会議体']}（点数 {c['点数']}）", picked == c["会議体"]), esc(c["理由"])) for c in ranked)
    choices += "".join(f"<p>{radio('body', v, v, picked == v)}</p>" for v in (OTHER, HOLD))
    choices += f"<p>{radio('body', NEW_BODY, NEW_BODY, picked == NEW_BODY)} 名前：<input type=text id=newname value='{esc((draft.get('body') or {}).get('value', ''))}'></p>"
    warn = f"<p class=m>今の会議体「{esc(data['今の会議体'])}」は、1位の候補と違います</p>" if data["1位と違う"] else ""
    saved = {d["id"]: d for d in draft.get("items", [])}
    items = ""
    for c in others:
        d = saved.get(c["id"], {})
        buttons = "".join(radio(c["id"], v, v, d.get("choice") == v) for v in (CHOOSE, EDIT, REJECT, HOLD))
        items += (f"<section class=i data-id='{esc(c['id'])}'><p>{esc(describe(c))}</p>{buttons}"
                  f"<p>直すときの値：<input type=text value='{esc(d.get('value', ''))}'></p></section>")
    return f"""<!DOCTYPE html><html lang="ja"><meta charset="utf-8"><title>会議体の確認</title><style>{STYLE}</style>
<h1>会議体の確認：{esc(data['会議'])}</h1><p>AI が出した候補です。決めるのは記録者です。確定したものだけが反映されます。</p>
<h2>この会議を入れる会議体</h2>{warn}<section>{choices}</section>
<h2>新しい会議体と、会議体の定義の直し</h2>{items or '<p>ありません</p>'}
<footer><button id=save>確定する</button> <span id=state></span></footer><script>{SCRIPT}</script></html>"""


def needs_move(data: dict, answers: dict) -> bool:
    choice = answers["body"]["choice"]
    chosen = {a["id"] for a in answers["items"] if a["choice"] in (CHOOSE, EDIT)}
    return (choice not in ("", HOLD) and choice != data["今の会議体"]) or any(
        c["種類"] == "新しい会議体" and c["id"] in chosen for c in data["候補"])


def apply_fix(root: Path, c: dict, value: str, by: str, meeting: str) -> None:
    """会議体の定義の直しを1つ反映し、履歴に残す（REQ-M66・M67）。"""
    before = body_definition(root, c["会議体"])
    after = dict(before)
    members = list(before.get("メンバー", []))
    if c["項目"] == "メンバーに足す":
        after["メンバー"] = members + [value] if value not in members else members
    elif c["項目"] == "メンバーから外す":
        after["メンバー"] = [m for m in members if m != value]
    elif c["項目"] == "頻度を直す":
        after["頻度"] = value
    else:
        after["終えた日"] = value
    save_definition(root, c["会議体"], after)
    log(root, by, meeting, "定義を変える", before, body_definition(root, c["会議体"]))


def check_answers(data: dict, answers: dict) -> str:
    """反映を始める前に、名前などの入力を全部確かめる（途中で止まって一部だけ反映されるのを防ぐ）。問題がなければ空。"""
    by_id = {c["id"]: c for c in data["候補"]}
    names = []
    if answers["body"]["choice"] == NEW_BODY:
        names.append(answers["body"]["value"].strip())
    for a in answers["items"]:
        c = by_id.get(a["id"])
        if c and c["種類"] == "新しい会議体" and a["choice"] in (CHOOSE, EDIT):
            names.append(a["value"].strip() if a["choice"] == EDIT and a["value"].strip() else c["名前"])
    for name in names:
        if not name:
            return "新しい会議体の名前が入っていません"
        try:
            safe_name(name, "会議体の名前")
        except SystemExit as e:
            return str(e)
    return ""


def confirm(root: Path, meeting: Path, data: dict, answers: dict, *, sync_paused: bool, by: str = "記録者") -> str:
    """記録者が選んだ候補だけを反映する。保留と未確認は残し、却下は記録する（REQ-M45・M66〜M68・M70）。"""
    if needs_move(data, answers) and synced(root) and not sync_paused:
        return ("会議を移す候補を選んでいますが、保管場所はクラウドに同期されるフォルダにあります。同期を止めてから、"
                "--sync-paused を付けて画面を開き直してください（選んだ内容は保存されています）（S401）")
    problem = check_answers(data, answers)
    if problem:
        return problem
    rejected = set(read_json(root / REVIEW / REJECTED, []))
    ranked = [c for c in data["候補"] if c["種類"] == "入る会議体"]
    by_id = {c["id"]: c for c in data["候補"]}
    done = []
    choice, new_name = answers["body"]["choice"], answers["body"]["value"].strip()
    if choice not in ("", HOLD):
        info = read_json(meeting / INFO_FILE)
        target = new_name if choice == NEW_BODY else choice
        if choice == NEW_BODY:
            create_body(root, target, by, meeting.name, メンバー=info["参加者"])
        if target != info["会議体"]:
            meeting = move(root, meeting, target, sync_paused=True, by=by)
        hit = {"会議": meeting.name, "1位": data["1位"], "確定": target}
        rejected |= {c["id"] for c in ranked if c["会議体"] != target}
        done.append(f"会議体：{target}")
    for a in answers["items"]:
        c = by_id.get(a["id"])
        if not c or a["choice"] in ("", HOLD):
            continue
        if a["choice"] == REJECT:
            rejected.add(c["id"])
            continue
        value = a["value"].strip() if a["choice"] == EDIT and a["value"].strip() else None
        if c["種類"] == "新しい会議体":
            name = value or c["名前"]
            create_body(root, name, by, meeting.name, メンバー=c["メンバー"], 頻度=c["頻度"])
            for m in c["会議"]:
                if (root / OTHER / m).exists():
                    moved = move(root, root / OTHER / m, name, sync_paused=True, by=by)
                    meeting = moved if m == meeting.name else meeting
            done.append(f"新しい会議体：{name}")
        else:
            apply_fix(root, c, value or c["値"], by, meeting.name)
            done.append(f"{c['会議体']}の{c['項目']}")
    if choice not in ("", HOLD):  # 当たった割合は、全部を反映できてから記録する（REQ-M70）
        write_json(root / REVIEW / HITS, read_json(root / REVIEW / HITS, []) + [hit])
    write_json(root / REVIEW / REJECTED, sorted(rejected))
    write_json(review_folder(root, data["会議"]) / f"結果_{datetime.now():%Y%m%d-%H%M%S}.json", answers)
    rebuild(root)
    save_candidates(root, meeting)  # 残った候補（保留・未確認）を出し直す
    return f"確定しました（{'、'.join(done) or '反映したものはありません'}）。この画面は閉じてかまいません。"


def make_server(root: Path, meeting: Path, *, sync_paused: bool) -> tuple[ThreadingHTTPServer, str]:
    """この PC の中だけで動く画面のサーバーと、開く URL を返す。URL の合言葉を知らない要求には答えない。"""
    folder = review_folder(root, meeting.name)
    data = read_json(folder / CANDIDATES)
    token = secrets.token_urlsafe(16)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def route(self) -> str | None:
            path, _, query = self.path.partition("?")
            return path if secrets.compare_digest(query, f"t={token}") else None

        def do_GET(self) -> None:
            if self.route() == "/":
                self.reply(200, page(data, read_json(folder / "下書き.json", {})).encode(), "text/html; charset=utf-8")
            else:
                self.reply(404)

        def do_POST(self) -> None:
            path = self.route()
            size = int(self.headers.get("Content-Length") or 0)
            if path not in ("/draft", "/save") or size > MAX_BODY:
                return self.reply(404)
            try:
                answers = json.loads(self.rfile.read(size))
                if not (isinstance(answers, dict) and isinstance(answers.get("body"), dict)
                        and isinstance(answers.get("items"), list)):
                    raise ValueError("選んだ内容の形が違います")
                with lock:
                    write_json(folder / "下書き.json", answers)
                    message = confirm(root, meeting, data, answers, sync_paused=sync_paused) if path == "/save" else ""
            except (ValueError, KeyError, TypeError) as e:
                return self.reply(400, f"内容が正しくありません：{e}".encode())
            except SystemExit as e:
                return self.reply(400, str(e).encode())
            except OSError as e:  # ほかのアプリや OneDrive がファイルを使っているときなど
                return self.reply(500, f"ファイルに書けませんでした。少し待って、もう一度試してください：{e}".encode())
            self.reply(200, message.encode())
            if path == "/save" and message.startswith("確定しました"):
                print(message, flush=True)
                threading.Thread(target=self.server.shutdown).start()

        def log_message(self, *args) -> None:
            """アクセスの記録は出さない。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return server, f"http://127.0.0.1:{server.server_port}/?t={token}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("meeting", type=Path)
    parser.add_argument("--sync-paused", action="store_true", help="クラウドの同期を止めた")
    args = parser.parse_args()
    meeting = args.meeting.resolve()
    if not (review_folder(ARCHIVE, meeting.name) / CANDIDATES).exists():
        save_candidates(ARCHIVE, meeting)
    server, url = make_server(ARCHIVE, meeting, sync_paused=args.sync_paused)
    print(f"確認画面：{url}", flush=True)
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    step_main(main)
