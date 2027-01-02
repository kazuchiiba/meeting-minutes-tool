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
import json
import re
import secrets
import shutil
import tempfile
import webbrowser
from dataclasses import dataclass, field, replace
from html import escape as esc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode
from zlib import crc32

import glossary_book as glossary
import notice_mail
import people_ledger as people_book
import word_templates
from alerts import alert_box, alerts
from app_screens import ADMIN, ROLES, SCREENS, USER, find, menu
from archive import (
    ALL_DECISIONS,
    ARCHIVE,
    BODY_COLUMNS,
    DECISION_VIEW_COLUMNS,
    INDEX_COLUMNS,
    OTHER,
    bodies,
    body_list,
    decision_list,
    meeting_list,
    move,
    new_body,
    pick_rows,
)
from decision_ledger import ACTIVE, PENDING, SUPERSEDED
from errors import PEOPLE, ToolError
from forecast import add_finish
from ledger_review import HISTORY_COLUMNS, PRIVATE, by_of, decisions, read_history
from make_docx import TEMPLATE as COMMON_TEMPLATE
from meeting_info import FIELDS as INFO_FIELDS
from merge_speakers import fmt_ts
from minutes_check import (
    DRAFT_COLUMNS,
    VERSION_COLUMNS,
    autosave,
    differences,
    discard,
    drafts,
    evidence_rows,
    latest_word,
    open_word,
    remake,
    source_of,
    stamp_of,
    unsaved,
    version_text,
    versions,
)
from minutes_check import draft_of as draft_md
from minutes_check import find as find_draft
from minutes_check import restore as restore_draft
from minutes_check import save as save_draft
from new_meeting import (
    INPUT_COLUMNS,
    UNTIL3,
    claude_models,
    estimate_of,
    find_for_minutes,
    input_of,
    inputs,
    kind_of,
    minutes_job,
    minutes_ready,
    read_info,
    rerun,
    rerun_notice,
    rerun_plan,
    rerun_text,
    save_upload,
    set_range,
    start,
    status_of,
    stopped_status,
    write_info,
    write_minutes,
)
from new_meeting import find as find_input
from paths import GLOSSARY, INPUT, LOGS, MINUTES, TRANSCRIPTS
from patterns import DEFINITIONS, GENERIC, PATTERNS, label
from records import COLUMNS as RECORD_COLUMNS
from records import STEP_COLUMNS, records, run_detail
from run_queue import wake
from run_status import (
    ERROR_STATE,
    MINUTES_WAITING,
    OVERVIEW_COLUMNS,
    OVERVIEW_STATES,
    STOPPED_STATE,
    UNREADABLE,
    alive,
    overview,
    record_files,
)
from setting import CHOICES, DEFAULTS, ROOT, SETTING, items, load, number, save
from setting import PRIVATE as PRIVATE_KEYS
from setting import number as setting_number
from voice_store import LIVE, MIC, VOICES

HOME_COLUMNS = [c for c in INDEX_COLUMNS if c != "会議情報"]


@dataclass(frozen=True)
class Places:
    """画面が読む場所。テストでは一時フォルダに差し替える。"""
    archive: Path = ARCHIVE
    transcripts: Path = TRANSCRIPTS
    minutes: Path = MINUTES
    setting: Path = SETTING
    input: Path = INPUT
    logs: Path = LOGS
    glossary: Path = GLOSSARY
    voices: Path = VOICES
    private: Path = PRIVATE  # 台帳の履歴と、書く前の用語集の写し


@dataclass(frozen=True)
class View:
    """1枚の画面を作るときの、フォームに入れる値と、保存した結果の知らせ。"""
    token: str = ""
    role: str = USER
    screen_id: str = ""
    notice: str = ""
    error: str = ""
    query: dict = field(default_factory=dict)  # URL の t・r・p 以外の値（絞り込みなど）
    keep: dict = field(default_factory=dict)  # この画面のリンクとフォームの先にも残す値（絞り込みなど）

    def form(self, body: str, button: str = "保存", method: str = "post", op: str = "", anchor: str = "", **keep: str) -> str:
        """合言葉・役割・画面の ID を入れたフォーム。op は、1つの画面に保存のフォームが複数あるときの見分け。keep は送り返す値。

        保存のフォームは id を持ち、保存した後はそこに戻る（REQ-U36）。anchor は、id を op と別にするとき。
        """
        keep = {**self.keep, **keep}
        fields = [("t", self.token), ("r", self.role), ("p", self.screen_id)] + ([("op", op)] if op else []) + list(keep.items())
        fields += [("k", ",".join(keep))] if keep else []  # 保存の後の画面にも残す値の名前
        place = anchor or f"form-{op or 'save'}" if method == "post" else ""
        fields += [("a", place)] if place else []
        hidden = "".join(f"<input type=hidden name={k} value='{esc(v)}'>" for k, v in fields)
        return f"<form method={method}{f' id={place}' if place else ''}>{hidden}{body}<p><button>{esc(button)}</button></p></form>"

    def href(self, **extra) -> str:
        """この画面へのリンク（extra は絞り込みなどの値）。"""
        return "?" + urlencode({"t": self.token, "r": self.role, "p": self.screen_id, **self.keep, **extra})

    def pick(self, **extra) -> str:
        """一覧の行を選ぶリンク。選んだ中身（id=picked）の位置まで進めた状態で開く（REQ-U36）。"""
        return self.href(**extra) + "#picked"

    def message(self) -> str:
        return "".join(f"<div class='msg {kind}' role=alert>{esc(text)}</div>" for kind, text in (("ok", self.notice), ("ng", self.error)) if text)


STYLE = """:root{--ink:#1f2937;--sub:#6b7280;--line:#e5e7eb;--bg:#f5f7fb;--side:#14213d;--side2:#1d2d50;--accent:#3b82f6;--ok:#059669}
*{box-sizing:border-box}body{font:15px/1.7 "Yu Gothic UI","Segoe UI",Meiryo,sans-serif;margin:0;color:var(--ink);background:var(--bg);display:flex;min-height:100vh}
nav{width:250px;flex:none;position:sticky;top:0;height:100vh;overflow-y:auto;background:var(--side);color:#cbd5e1;padding:20px 14px}nav .brand{color:#fff;font-weight:700;font-size:17px;padding:0 8px 14px}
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
a.card{color:inherit;text-decoration:none}a.card:hover{border-color:var(--accent)}a.card[aria-current]{border-color:var(--accent);background:#dbeafe;box-shadow:inset 0 0 0 1px var(--accent)}
.panel{background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden;box-shadow:0 1px 2px rgba(16,24,40,.04)}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:10px 14px;text-align:left;border-bottom:1px solid var(--line)}
th{background:#f9fafb;color:var(--sub);font-size:12px;font-weight:600}tr:last-child td{border-bottom:0}tbody tr:hover{background:#f8fbff}
.empty{color:var(--sub);padding:28px;text-align:center}
.wipcard{max-width:640px;background:#fff;border:1px dashed #cbd5e1;border-radius:12px;padding:24px 28px}
.wipcard .t{font-weight:700;font-size:16px;margin-bottom:8px}.wipcard dl{display:grid;grid-template-columns:140px 1fr;gap:6px 12px;margin:14px 0 0;font-size:14px}
.wipcard dt{color:var(--sub)}.wipcard dd{margin:0}.st{font-size:12px;padding:2px 9px;border-radius:999px;background:#eef2f7;white-space:nowrap}
.st-処理中{background:#dbeafe;color:#1d4ed8}.st-順番待ち{background:#e0f2fe;color:#075985}.st-止まった{background:#fef3c7;color:#92400e}.st-エラー{background:#fee2e2;color:#b91c1c}
.st-済{background:#d1fae5;color:#065f46}.st-④待ち{background:#ede9fe;color:#5b21b6}.lead{color:var(--sub);font-size:13px;margin:-8px 0 14px}
h2{font-size:16px;margin:22px 0 8px}input,select{font:inherit;padding:5px 8px;border:1px solid #cbd5e1;border-radius:6px;min-width:150px}
input.wide{width:100%;max-width:560px}button{font:inherit;font-weight:600;background:var(--accent);color:#fff;border:0;border-radius:8px;padding:8px 22px;cursor:pointer}
.panel.pad{padding:16px 18px;overflow:visible}.about p,.about li{font-size:14px}.about h2{margin-top:0}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px;margin-bottom:8px}
.tile{display:block;background:#fff;border:1px solid var(--line);border-radius:12px;padding:12px 14px;color:var(--ink);text-decoration:none}
.tile:hover{border-color:var(--accent)}.tile .t{font-weight:600;display:flex;justify-content:space-between;gap:6px}.tile .d{font-size:12px;color:var(--sub)}
.tile.wip{opacity:.65}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:10px 18px}.grid .wide{width:100%}.grid .span2{grid-column:span 2}.mline{padding:3px 0;font-size:14px;border-bottom:1px dashed var(--line)}details.mline summary{cursor:pointer}details.mline summary::marker{color:var(--accent)}
button[type=button]{background:#eef2f7;color:var(--ink);font-weight:500;padding:5px 12px}.msg{border-radius:10px;padding:10px 14px;margin-bottom:14px;font-size:14px}.msg.ok{background:#d1fae5;color:#065f46}.msg.ng{background:#fee2e2;color:#b91c1c}
dialog{border:0;border-radius:14px;padding:22px 26px;max-width:620px;max-height:80vh;overflow:auto;box-shadow:0 12px 40px rgba(16,24,40,.3)}dialog::backdrop{background:rgba(20,33,61,.45)}dialog h2{margin-top:0;color:#b91c1c}dialog li{margin-bottom:12px;overflow-wrap:anywhere}dialog .lead{margin:0}
pre.log{white-space:pre-wrap;max-height:420px;overflow:auto;background:#f9fafb;border:1px solid var(--line);border-radius:8px;padding:10px;font-size:12px}
button,main a,nav a{transition:background .1s}button:hover{background:#2563eb}button:active{background:#1d4ed8;transform:translateY(1px)}
button[type=button]:hover{background:#dbe3ee}button[type=button]:active{background:#c3cfdf}button:disabled,button:disabled:hover{background:#94a3b8;cursor:progress;transform:none}
main a{border-radius:4px}main a:hover{background:#e8f0fe}main a:active{background:#c7dbfd}main a.tile{border-radius:12px}nav a.m:active,.roles a:hover{background:#2b4170}.roles a:active{background:#3b5590}
#picked{scroll-margin-top:16px}form{scroll-margin-top:56px}
@view-transition{navigation:auto}::view-transition-old(root),::view-transition-new(root){animation-duration:.12s}
@media(prefers-reduced-motion:reduce){@view-transition{navigation:none}}"""

# 送ったフォームのボタンを「処理中…」にして、二度押しを止める。「戻る」で戻ったときと、送信を途中で止めたときは元に戻す（REQ-U35）。
# 今と同じ画面を選ぶリンクは、位置が動くだけで読み直されないので、読み直す（REQ-U36）
BUSY_JS = """<script>(()=>{
const back=()=>document.querySelectorAll('button[data-label]').forEach(b=>{b.textContent=b.dataset.label;b.disabled=false});
document.addEventListener('submit',e=>{const b=e.submitter;if(e.defaultPrevented||!b)return;b.dataset.label=b.textContent;b.textContent='処理中…';b.disabled=true});
addEventListener('pageshow',e=>{if(e.persisted)back()});window.navigation?.addEventListener('navigateerror',back);
document.addEventListener('click',e=>{const a=e.target.closest('a[href*="#"]');if(!a||e.button||e.ctrlKey||e.shiftKey||e.metaKey||a.href.split('#')[0]!==location.href.split('#')[0])return;
e.preventDefault();location.replace(a.href.replace('#','&n=0#'))})})();</script>"""


def show_cell(r: dict, c: str) -> str:
    return esc(cell(r, c))


def cell(r: dict, c: str) -> str:
    """ホームとコマンドの list で同じ見せ方にする（議事録は、あるかないか）。"""
    return ("あり" if r[c] else "なし") if c == "議事録" else r[c]


def cards(items: list[tuple]) -> str:
    """件数のカード。(見せる文字, 件数) か、押せるカードなら (見せる文字, 件数, リンク, 今押しているか) の並び（REQ-G13）。"""
    def card(label: str, n: int, href: str = "", on: bool = False) -> str:
        body = f"<div class=n>{esc(str(n))}</div><div class=l>{esc(label)}</div>"
        if not href:
            return f"<div class=card>{body}</div>"
        return f"<a class=card href='{esc(href)}'{' aria-current=true' if on else ''}>{body}</a>"

    return "<div class=cards>" + "".join(card(*item) for item in items) + "</div>"


def table(rows: list[dict], columns: list[str], show=None) -> str:
    show = show or (lambda r, c: esc(r[c]))
    head = "".join(f"<th>{esc(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{show(r, c)}</td>" for c in columns) + "</tr>" for r in rows)
    return f"<div class=panel><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def empty(message: str) -> str:
    return f"<div class='panel empty'>{esc(message)}</div>"


ABOUT = """<div class='panel pad about'><h2>このツールについて</h2>
<p><b>目的</b>：会議の録音から、議事録の叩き（記録者が確かめて直す前の下書き）を、人が書いたものと同じ書式の Word で作ります。あわせて、決まったこと・課題・TODO を会議をまたいで追えるようにします。</p>
<p><b>位置づけ</b>：録音を外のサービスに送らず、この PC の中だけで文字起こし・話者分離・抜けの補完を行います。
叩きは Claude Code が書き、記録者が確かめて直して議事録にします。このツールが作るのは、あくまで議事録の叩きです。画面とコマンドは同じ仕組みを呼ぶので、どちらから使っても同じ結果になります。</p>
<p><b>使い方</b>（議事録の叩きを作るまで）</p><ol>
<li>「録音の範囲の編集」で録音を置き、前後に別の話や雑談があれば、会議の開始と終了の位置を決める</li>
<li>「新しい会議」でその録音を選び、会議情報（会議名・参加者・会議の種類など）を入れて保存する</li>
<li>「新しい会議」で使うモデルを選び、「①〜④」のまま「始める」を押す（①〜③を行い、続けて Claude Code が議事録作成スキルで叩きを Word まで作る。ほかの録音を処理中でも始められ、PC に余裕がなければ順番待ちになって自動で始まる）。「録音ステータス確認」で「済」になるのを待つ</li>
<li>声を確かめてから④をしたいときは「①〜③で止める」で始め、「④待ち」になったら「録音ステータス確認」か「新しい会議」の「④だけ」で④を始める</li>
<li>「議事録の確認」で、できた叩きを根拠の発言の音声と見比べて直し、Word を出し直す。保管して、「会議体と保管」「決定・課題・TODO」で見る</li></ol></div>"""


def home(places: Places, view: View) -> str:
    """ホーム（REQ-U06・U24）。目的・位置づけ・使い方、各画面への入口、保管されている会議の一覧。"""
    own = [s for _, group in menu(view.role) for s in group if s["id"] != "home"]
    links = "<div class=tiles>" + "".join(
        f"<a class='tile{' wip' if status(s) == '作成中' else ''}' href='{esc(View(view.token, view.role, s['id']).href())}'>"
        f"<div class=t>{esc(s['名前'])}{'<span class=badge>作成中</span>' if status(s) == '作成中' else ''}</div>"
        f"<div class=d>{esc(s['説明'])}</div></a>" for s in own) + "</div>"
    rows = meeting_list(places.archive)
    meetings_ = (cards([("保管されている会議", len(rows)), ("議事録がある会議", sum(bool(r["議事録"]) for r in rows)),
                        ("会議体", len({r["会議体"] for r in rows}))]) + table(rows, HOME_COLUMNS, show_cell)
                 if rows else empty("保管されている会議はありません。"))
    return ABOUT + "<h2>画面</h2>" + links + "<h2>保管されている会議</h2>" + meetings_


NO_RECORDS = "処理の記録がある録音はありません。"
MINUTES_COLUMN = "議事録"  # 録音ステータス確認の画面だけの列（コマンドの一覧には出さない）


RUN_RECORD = "①〜③の記録"
OPERATION = "操作"  # ④待ちの行の「④を始める」と、止まった行の「再処理」


def run_detail_box(places: Places, view: View, name: str) -> str:
    """1つの録音の①〜③の処理の記録（REQ-U29）。記録のある録音の名前でなければ、何も開かない。"""
    detail = run_detail(name, places.transcripts, places.logs)
    if detail is None:
        return f"<div class='msg ng' role=alert>{esc(name)} の処理の記録がありません。</div>"

    def text_box(title: str) -> str:
        body = detail[title]
        return (f"<details class=mline><summary>{esc(title)}</summary><pre class=log>{esc(body)}</pre></details>"
                if body is not None else f"<p class=lead>{esc(title)}：ありません</p>")

    steps = table(detail["工程"], STEP_COLUMNS) if detail["工程"] else empty("①〜③の工程の記録はありません。")
    reason = (f"<div class='msg ng'>止まった理由：{esc(detail['止まった理由'])}"
              f"{'　知らせる相手：' + esc(detail['知らせる相手']) if detail['知らせる相手'] else ''}</div>" if detail["止まった理由"] else "")
    return (f"<div class='panel pad'><h2 id=picked>{esc(name)} の①〜③の記録</h2><p><a href='{esc(view.href())}'>閉じる</a></p>" + reason + steps
            + cards([(c, v or "ありません") for c, v in detail["数"].items()])
            + "<p class=lead>実行ログには、前の実行の分も続けて残っています（最後の実行は下の方）。</p>"
            + text_box("実行ログ") + text_box("話者付き文字起こし") + "</div><h2>一覧</h2>")


def rerun_cell(places: Places, view: View, name: str, models: str) -> str:
    """止まった録音の「再処理」のボタン。行えない録音は、その理由（REQ-U38）。"""
    try:
        scope, _ = rerun_plan(stopped_status(name, places.transcripts, places.minutes))
    except ToolError as e:
        return esc(e.message)
    return view.form(f"{esc(rerun_text(scope))}{'' if scope == UNTIL3 else f'<br>{models}'}", "再処理", op="rerun", anchor=f"rerun-{crc32(name.encode()):x}", f=name)


def run_status_page(places: Places, view: View) -> str:
    """録音ステータス確認（REQ-U15・U29）。記録は読むだけ。"""
    rows = add_finish(overview(places.transcripts, places.minutes), places.transcripts)
    if not rows:
        return empty(NO_RECORDS)

    models = model_select()  # 設定を開くのは1回だけ
    recorded = {path.parent.name for path in record_files(places.transcripts)}  # 順番待ちの録音は、記録がまだないことがある

    def show(r: dict, c: str) -> str:
        if c == RUN_RECORD:
            return "" if r["状態"] == UNREADABLE or r["録音"] not in recorded else f"<a href='{esc(view.pick(m=r['録音']))}'>開く</a>"
        if c == MINUTES_COLUMN:  # 叩きがあれば、状態によらず議事録の確認で開く（REQ-U30）
            return minutes_link(view, r["録音"]) if has_draft(r["録音"], places.minutes) else ""
        if c == OPERATION:
            if r["状態"] in (STOPPED_STATE, ERROR_STATE):
                return rerun_cell(places, view, r["録音"], models)
            name = input_of(r["録音"], places.input).name  # ④待ちなら、その場で④だけを始める。input/ に録音がなくてもよい（REQ-U15・U25）
            return view.form(models, "④を始める", op="minutes", anchor=f"minutes-{crc32(name.encode()):x}", f=name) if r["状態"] == MINUTES_WAITING else ""
        return f"<span class='st st-{esc(r[c])}'>{esc(r[c])}</span>" if c == "状態" else esc(r[c])

    picked = view.query.get("m")
    return (view.message() + (run_detail_box(places, view, picked) if picked else "") + cards([(state, sum(r["状態"] == state for r in rows)) for state in OVERVIEW_STATES])
            + "<p class=lead>「止まった」「エラー」の録音は、「再処理」を押すと、終わった工程を飛ばして続きから行います。理由に直すことが書いてあれば、先に直してから押してください。"
            "どこまで行うかは始めたときと同じです（記録に残っていない古い録音は①〜③で止めます）。"
            "「新しい会議」でもう一度始めると、「エラー」の録音は、終わった工程もやり直すことがあります。"
            "「④待ち」の録音は、モデルを選んでその場で④を始められます。"
            "議事録の叩きができた録音は、「議事録の確認で見る」から開けます。"
            "「①〜③の記録」の「開く」で、工程ごとの記録・実行ログ・話者付き文字起こしを見られます。"
            "「④を始める」と「再処理」は、ほかの録音の処理中でも押せます。「順番待ち」の録音は、余裕ができると、受け付けた順に自動で始まります。完了予定は録音の長さからの見込みで、"
            "並行で動いているときや、PC でほかのことをしているときは遅れることがあります。</p>"
            + table(rows, [*OVERVIEW_COLUMNS, RUN_RECORD, MINUTES_COLUMN, OPERATION], show))


def model_select() -> str:
    """④に使うモデルを選ぶ欄（設定の「モデル一覧」の Claude のモデル）。"""
    return f"<label>使うモデル {select('model', [(n, f'{n}（{c}）') for n, c in claude_models()])}</label>"


def run_status_action(places: Places, form: dict, _screen_id: str) -> str:
    """録音ステータス確認の、「④待ち」の行から④を始める（新しい会議の「④だけ」と同じ関数）・止まった行の続きを行う。"""
    if form.get("op") == "rerun":
        scope, log, number = rerun(form.get("f", ""), form.get("model", ""), places.input, places.transcripts, places.minutes, places.logs)
        return f"{rerun_notice(scope, number)}（ログ：{log.parent.name}/{log.name}）。"
    if form.get("op") != "minutes":
        raise ToolError("U101", "何をするかが分かりません")
    return started_minutes(find_for_minutes(form.get("f", ""), places.input, places.transcripts), form.get("model", ""), places)


def started_minutes(path: Path, model: str, places: Places) -> str:
    """④だけを始める（新しい会議の「④だけ」と録音ステータス確認のボタン。REQ-U25）。"""
    log, number = write_minutes(path, model, places.transcripts, places.logs)
    did = f"④を順番待ちの{number}番目に入れました。順番が来ると自動で始まります。" if number else "④を始めました。"
    return f"{did}終わると {places.minutes.name}/{path.stem}/ に Word ができます（ログ：{log.parent.name}/{log.name}）。"


def has_draft(name: str, minutes: Path) -> bool:
    """議事録の確認の画面で開ける叩きがあるか。"""
    try:
        find_draft(name, minutes)
    except ToolError:
        return False
    return True


def minutes_link(view: View, name: str) -> str:
    """議事録の確認の画面で、その会議を選んだ状態で開くリンク（録音ステータス確認と新しい会議）。"""
    return f"<a href='{esc(View(view.token, view.role, 'minutes').pick(m=name))}'>議事録の確認で見る</a>"


def records_page(places: Places, view: View) -> str:
    """処理の記録と精度（REQ-U16）。記録は読むだけ。"""
    rows = records(places.transcripts, places.minutes)
    if not rows:
        return empty(NO_RECORDS)
    return ("<p class=lead>処理時間は分。記録がない値は空欄です。設定を変えた前と後の比べ方は、これから足します。</p>"
            + table(rows, RECORD_COLUMNS))


def select(name: str, options, picked: str = "") -> str:
    """選ぶ欄。options は (値, 見せる文字) の並び。"""
    return (f"<select name='{esc(name)}'>" + "".join(
        f"<option value='{esc(v)}'{' selected' if v == picked else ''}>{esc(label)}</option>" for v, label in options) + "</select>")


def setting_input(row: dict) -> str:
    """設定の1項目の入力欄。選ぶ項目は選べる値から、ほかは文字で入れる。空欄は既定値。"""
    key, value = row["キー"], "" if row["設定値"] is None else str(row["設定値"])
    default = "" if row["既定値"] is None else str(row["既定値"])
    if key in CHOICES:
        return select(key, [("", f"（既定値：{default}）"), *((c, c) for c in CHOICES[key])], value)
    return f"<input name='{esc(key)}' value='{esc(value)}' placeholder='既定値：{esc(default)}'>"


def settings_page(places: Places, view: View) -> str:
    """設定（REQ-U17）。通知先は、それぞれの通知先の画面で変える。"""
    rows = [r for r in items(places.setting) if r["キー"] not in PRIVATE_KEYS]
    body = "".join(
        f"<h2>{esc(sheet)}</h2>" + table(list(group), ["項目", "設定値", "入力できる値", "説明"],
                                         lambda r, c: setting_input(r) if c == "設定値" else esc("" if r[c] is None else str(r[c])))
        for sheet, group in groupby(rows, key=itemgetter("シート")))
    return (view.message() + "<p class=lead>空欄にすると既定値で動きます。保存の前に全部の値を確かめ、1つでも外れていれば何も書きません。"
            "保存すると、前の設定は setting/old/ に残ります。</p>" + view.form(body))


def settings_changes(form: dict, _screen_id: str) -> dict:
    return {k: v for k, v in form.items() if k in DEFAULTS and k not in PRIVATE_KEYS}


ALERT_TO = {USER: PEOPLE["U"], ADMIN: PEOPLE["S"]}  # 画面の役割 → エラーの記録の「知らせる相手」（REQ-U39）
# 画面の ID → (宛先の項目, 知らせる内容)（REQ-U18）
NOTICES = {"user_notice": ("notify_user_mail", "ユーザーが直すエラー（U で始まるコード）"),
           "admin_notice": ("notify_admin_mail", "システム管理者が直すエラー（S で始まるコード）")}


def notice_page(places: Places, view: View) -> str:
    """ユーザーの通知先・管理者の通知先（REQ-U18）と、テスト送信・Gmail の用意のしかた（REQ-U40）。"""
    key, what = NOTICES[view.screen_id]
    value = str(load(places.setting)[key] or "")
    return (view.message() + f"<p class=lead>{esc(what)}の知らせを送る宛先です。複数あるときは「,」で区切ります。"
            "メールに入れるのは、エラーコードと対応の案内だけです（会議や録音の名前、議事録の中身は入れません）。"
            "GitHub に上げるときは、自動で空欄になります。</p>"
            + view.form(f"<div class='panel pad'><label>メールアドレス<br><input class=wide name=mail value='{esc(value)}'></label></div>")
            + mail_help(places) + view.form("保存してある宛先に、テストのメールを1通送ります。", "テスト送信", op="test"))


def mail_help(places: Places) -> str:
    """送る側の Gmail の用意ができているかと、用意のしかた、最後に送った結果。合言葉そのものは出さない。"""
    ready, last = notice_mail.gmail_ready(), notice_mail.last_result(places.logs)
    address, password = notice_mail.GMAIL_KEYS
    return (f"<h2>送る側の Gmail</h2><p>{'登録されています。' if ready else 'まだ登録されていません。登録するまで、メールは送れません。'}</p>"
            f"<details{'' if ready else ' open'}><summary>用意のしかた</summary><ol>"
            "<li>送る側にする Google アカウントで、2段階認証を有効にします。</li>"
            "<li><a href='https://myaccount.google.com/apppasswords' target=_blank rel=noreferrer>アプリ パスワードの画面</a>で、このツール用のパスワード（16文字）を作ります。"
            "会社や学校のアカウントでは、作れないことがあります。</li>"
            f"<li>この PC の <code>{esc(str(ROOT / '.env'))}</code> をメモ帳で開き（なければ作り）、次の2行を書いて保存します。このファイルは GitHub に上がりません。"
            f"<pre class=log>{address}=送る側のアドレス\n{password}=16文字のパスワード</pre></li>"
            "<li>この画面に戻り、宛先を保存してから「テスト送信」を押します。</li></ol></details>"
            + (f"<p>最後に送った結果：{esc(last)}</p>" if last else ""))


def notice_changes(form: dict, screen_id: str) -> dict:
    return {NOTICES[screen_id][0]: form.get("mail", "")}


def notice_action(places: Places, form: dict, screen_id: str) -> str:
    """宛先の保存と、保存してある宛先へのテスト送信（REQ-U40）。"""
    if form.get("op") == "test":
        return notice_mail.send_test(NOTICES[screen_id][0], load(places.setting), places.logs)
    return save_setting_form(places, form, screen_id)


def bodies_page(places: Places, view: View) -> str:
    """会議体と保管（REQ-U20）。会議体の一覧、選んだ会議体の会議、会議体を作る・会議を移すフォーム。"""
    if not places.archive.is_dir():
        return view.message() + empty("保管場所がありません。")
    listed = meeting_list(places.archive)
    rows = body_list(places.archive, listed)
    picked = view.query.get("b", "")

    page = (view.message() + cards([("会議体", sum(r["会議体"] != OTHER for r in rows)), ("保管されている会議", len(listed))])
            + (table(rows, BODY_COLUMNS, file_cell(view, "会議体", "b")) if rows else empty("会議体はまだありません。")))
    if picked:
        mine = [r for r in listed if r["会議体"] == picked]
        page += f"<h2 id=picked>{esc(picked)} の会議</h2>" + (table(mine, [c for c in HOME_COLUMNS if c != "会議体"], show_cell)
                                                    if mine else empty("この会議体に会議はありません。"))
    targets = select("to", [(r["会議体"], r["会議体"]) for r in rows if r["会議体"] != OTHER] + [(OTHER, OTHER)])
    chosen = select("meeting", [(Path(r["会議情報"]).parent.as_posix(), f"{r['会議体']} ／ {r['日付']} {r['会議名']}") for r in listed])
    page += ("<h2>会議体を作る</h2>" + view.form(
        "<div class='panel pad'><label>名前 <input name=body></label> <label>目的 <input class=wide name=purpose></label> "
        "<label>頻度 <input name=frequency placeholder='週次など'></label></div>", "作る", op="create"))
    if listed:
        page += ("<h2>会議を別の会議体へ移す</h2>" + view.form(
            f"<div class='panel pad'><label>会議 {chosen}</label> <label>移す先 {targets}</label><br>"
            "<label><input type=checkbox name=sync_paused value=1> 保管場所の同期（OneDrive など）を止めた</label></div>", "移す", op="move"))
    return page + "<p class=lead>会議体の候補の確定と、フォルダ・会議の名前の変更は、これから足します。</p>"


def bodies_action(places: Places, form: dict, _screen_id: str) -> str:
    if form.get("op") == "create":
        folder = new_body(places.archive, form.get("body", ""), form.get("purpose", ""), form.get("frequency", ""))
        return f"会議体「{folder.name}」を作りました。"
    if form.get("op") == "move":
        moved = move(places.archive, places.archive / form.get("meeting", ""), form.get("to", ""), sync_paused=bool(form.get("sync_paused")))
        return f"「{moved.name}」を会議体「{moved.parent.name}」へ移しました。"
    raise ToolError("U303", "何をするかが分かりません")


def decisions_page(places: Places, view: View) -> str:
    """決定・課題・TODO（REQ-U21）。会議ごとの決定台帳を集めて見る。既定は「有効」（今、正しいもの）だけ。"""
    q = view.query
    state = q.get("status", ACTIVE)
    every = decision_list(places.archive)
    rows = pick_rows(every, 会議体=q.get("body", ""), 種類=q.get("kind", ""), 状態=state)

    def choose(name: str, values, picked: str) -> str:
        return select(name, [("", "すべて"), *((v, v) for v in values)], picked)

    filters = view.form(
        "<div class='panel pad'>"
        f"<label>会議体 {choose('body', sorted({r['会議体'] for r in every}), q.get('body', ''))}</label> "
        f"<label>種類 {choose('kind', sorted({r['種類'] for r in every}), q.get('kind', ''))}</label> "
        f"<label>状態 {choose('status', (ACTIVE, PENDING, SUPERSEDED), state)}</label></div>", "絞り込む", method="get")
    active = [r for r in every if r["状態"] == ACTIVE]
    return (cards([(f"有効な{k}", sum(r["種類"] == k for r in active)) for k in sorted({r["種類"] for r in every})] or [("決定・課題・TODO", 0)])
            + filters + (table(rows, DECISION_VIEW_COLUMNS) if rows else empty("当てはまる行はありません。"))
            + f"<p class=lead>Excel で開くときは、保管場所の {esc(ALL_DECISIONS)} を使ってください（同じ行が入っています）。"
              "画面で直す・置き換えの候補を確定するのは、決定台帳の読み書きができてから足します。</p>")


UPLOAD_JS = """<script>
document.getElementById('up').onchange=async e=>{const f=e.target.files[0];if(!f)return;const m=document.getElementById('upmsg');
m.textContent='置いています…（'+Math.round(f.size/1048576)+'MB）';
const r=await fetch('upload?'+new URLSearchParams({t:TOKEN,name:f.name}),{method:'POST',body:f});const x=await r.text();
if(r.ok){location.href=NEXT+'&f='+encodeURIComponent(f.name)+'#picked'}else{m.textContent=x}}</script>"""


def upload_box(view: View) -> str:
    """録音・テキストを input/ に置く欄。置いたら、その画面でそのファイルを選ぶ（REQ-U22・U27）。"""
    return ("<div class='panel pad'><input type=file id=up> <span id=upmsg class=lead></span>"
            "<p class=lead>input フォルダに直接置いたファイルも、下の一覧から選べます。</p></div>"
            + UPLOAD_JS.replace("TOKEN", repr(view.token)).replace("NEXT", repr(view.href())))


def file_cell(view: View, column: str = "ファイル", key: str = "f"):
    """一覧の欄。column の欄は、その行を選ぶリンク（?key=値）にする。"""
    return lambda r, c: f"<a href='{esc(view.pick(**{key: r[c]}))}'>{esc(r[c])}</a>" if c == column else esc(r[c])


def kind_help() -> str:
    """会議の種類の選ぶ欄の横に、選んだ種類がどういう会議かを出す。全部の種類の説明も開いて見られる（REQ-U22）。"""
    defs = {("" if c == GENERIC else label(c)): DEFINITIONS[c] for c in PATTERNS}
    rows = "".join(f"<li><b>{esc(label(c))}</b>：{esc(DEFINITIONS[c])}</li>" for c in PATTERNS)
    return (f" <span id=kinddesc class=lead></span><details><summary class=lead>種類ごとの説明</summary><ul class=lead>{rows}</ul></details>"
            "<script>(()=>{const d=" + json.dumps(defs, ensure_ascii=False).replace("<", "\\u003c") + ";"
            "const s=document.querySelector(\"select[name='会議の種類']\"),o=document.getElementById('kinddesc');"
            "const f=()=>{o.textContent=d[s.value]||'';};s.addEventListener('change',f);f();})();</script>")


def body_field(places: Places, picked: str) -> str:
    """会議体を選ぶ欄。議事録の Word のひな形が、選んだ会議体で決まる（REQ-U41）。"""
    names = [b for b in bodies(places.archive) if b != OTHER] if places.archive.is_dir() else []
    options = [("", "決めていない"), *((b, b) for b in dict.fromkeys([*names, *([picked] if picked else [])]))]
    return f"<label>会議体（議事録の Word のひな形が決まります）<br>{select('会議体', options, picked)}</label>"


def new_meeting_page(places: Places, view: View) -> str:
    """新しい会議（REQ-U22）。録音・テキストを置き、会議情報を入れ、見込みを見て ①〜③ を始める。"""
    rows, picked = inputs(places.input, places.transcripts, places.minutes), view.query.get("f", "")
    upload = "<h2>1. 録音・テキストを置く</h2>" + upload_box(view)
    listing = "<h2>2. 録音・テキストを選ぶ</h2>" + (table(rows, INPUT_COLUMNS, file_cell(view)) if rows else empty("input フォルダに録音・テキストがありません。"))
    page = view.message() + upload + listing
    if not picked:
        return page
    path = find_input(picked, places.input)
    info = read_info(path)

    def text_field(name: str, wide: bool = False) -> str:
        value = info[name] if not isinstance(info[name], list) else "、".join(info[name])
        return f"<label>{esc(name)}<br><input{' class=wide' if wide else ''} name='{esc(name)}' value='{esc(value)}'></label>"

    kinds = select("会議の種類", [("", "汎用（空欄）"), *((label(c), label(c)) for c in PATTERNS if c != "汎用")], info["会議の種類"])
    kinds += kind_help()
    def choose(name: str, values) -> str:
        return select(name, [("", "設定どおり"), *((v, v) for v in values)], info[name])

    form = ("<div class='panel pad grid'>" + text_field("会議名", True) + text_field("日時", True) + text_field("場所")
            + f"<label class=span2>会議の種類<br>{kinds}</label>" + body_field(places, info["会議体"]) + text_field("記録者") + text_field("参加者", True) + text_field("資料", True)
            + f"<label>話者分離<br>{choose('話者分離', ('する', 'しない'))}</label>"
            + f"<label>Whisperに用語集を渡す<br>{choose('Whisperに用語集を渡す', ('渡す', '渡さない'))}</label>"
            + text_field("Whisperに渡す追加の語", True) + "</div>")
    range_note = (f"会議の開始位置：{info['会議の開始位置'] or '（録音の最初）'}　終了位置：{info['会議の終了位置'] or '（録音の最後）'}"
                  f"　<a href='{esc(View(view.token, view.role, 'audio_range').pick(f=picked))}'>録音の範囲の編集で決める</a>")
    page += f"<h2 id=picked>3. 会議情報（{esc(picked)}）</h2>" + view.form(form, "会議情報を保存", op="info", f=picked) + f"<p class=lead>{range_note}</p>"
    try:
        diarize, reason, steps = estimate_of(path)
        plan = (f"話者分離：{'する' if diarize else 'しない'}（{esc(reason)}）。見込み：" + "、".join(f"{esc(s)} 約{m:.0f}分" for s, m in steps)
                if steps else esc(reason))
    except ToolError as e:
        plan = f"見込みを出せません：{esc(e.message)}（{esc(e.error_code)}）"
    job, state, done = minutes_job(path, places.transcripts), "", ""
    if alive(job.get("process")):
        state = f"④を実行中です（{esc(job['model'])}、{esc(job['start'])} から。ログ：logs/{esc(job['log'])}）。"
    elif job:
        state = f"前回の④：{esc(job['model'])}、{esc(job['start'])} に開始（ログ：logs/{esc(job['log'])}）。"
    word = latest_word(places.minutes / path.stem) if (places.minutes / path.stem).is_dir() else None
    if word:
        done = f"できた叩き：{esc(places.minutes.name)}/{esc(path.stem)}/{esc(word.name)}（{minutes_link(view, path.stem)}）"
    only4 = minutes_ready(path, status_of(path, places.transcripts))
    scopes = ""
    for v, text in SCOPES.items():
        checked = " checked" if v == "all" else ""
        off = " disabled" if v == "only4" and not only4 else ""
        scopes += f"<label><input type=radio name=scope value={v}{checked}{off}> {esc(text)}</label><br>"
    page += (f"<h2>4. 処理を始める</h2><p class=lead>{plan}</p>" + (f"<p class=lead>{state} {done}</p>" if state or done else "") + view.form(
        f"<div class='panel pad'>{model_select()}<p>どこまで行うか<br>{scopes}</p>"
        "<p class=lead>①文字起こし〜③抜けの補完は、この PC で行います。ほかの録音を処理中でも始められます。PC に余裕があれば並行で動き、なければ順番待ちになって、前の処理が終わると自動で始まります。"
        "④議事録の作成〜Word の出力は、この PC の Claude Code を裏で起動し、議事録作成スキルで行います（ほかの録音の①〜③の処理中でも始まり、④が上限の本数まで動いていれば順番待ちになります）。裏で動くので、確認が要ることは推定で進め【推定】を付けます。"
        "使う量は、Claude Code で頼むときと同じです。声を確かめてから④をしたいときは「①〜③で止める」で始め、あとで「④だけ」を選びます。"
        "「④だけ」は①〜③が済んでから選べます（④が済んだものも、④だけ作り直せます）。</p></div>", "始める", op="run", f=picked))
    return page


SCOPES = {"all": "①〜④（①〜③のあと、続けて④議事録の作成まで）", "until3": "①〜③で止める", "only4": "④だけ（①〜③が済んでいるとき）"}


def new_meeting_action(places: Places, form: dict, _screen_id: str) -> str:
    path = find_input(form.get("f", ""), places.input)
    if form.get("op") == "info":
        write_info(path, {k: form.get(k, "") for k in INFO_FIELDS if k in form})
        return "会議情報を保存しました。"
    scope = form.get("scope", "all")
    if form.get("op") != "run" or scope not in SCOPES:
        raise ToolError("U101", "何をするかが分かりません")
    model = form.get("model", "")
    if scope == "only4":
        return started_minutes(path, model, places)
    if scope == "all":
        steps, then = "①〜④", "①〜③が済むと、続けて④を始めます。"
    else:
        steps, then, model = "①〜③", "", None
    log, number = start(path, places.transcripts, places.logs, model)
    did = f"{steps}を順番待ちの{number}番目に入れました。PC に余裕ができると自動で始まります。" if number else f"{steps}を始めました。"
    return f"{did}{then}状態は録音ステータス確認で見られます（ログ：{log.parent.name}/{log.name}）。"


RANGE_JS = """<script>
const a=document.getElementById('au'),c=document.getElementById('wave'),g=c.getContext('2d');let peaks=null;
const fmt=s=>{s=Math.max(0,Math.round(s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return(h?h+':'+String(m).padStart(2,'0'):m)+':'+String(x).padStart(2,'0')};
const sec=v=>{if(!v)return null;const p=v.replace('：',':').split(':').map(Number);return p.reduce((t,n)=>t*60+n,0)};
function draw(){const w=c.width=c.clientWidth*2,h=c.height=240;g.clearRect(0,0,w,h);const d=a.duration||1;
const s=sec(st.value),e=sec(en.value);g.fillStyle='#e5e7eb';if(s)g.fillRect(0,0,w*s/d,h);if(e)g.fillRect(w*e/d,0,w,h);
if(peaks){g.fillStyle='#3b82f6';peaks.forEach((p,i)=>{const y=p*h/2;g.fillRect(i*w/peaks.length,h/2-y,Math.max(1,w/peaks.length),y*2)})}
g.fillStyle='#ef4444';g.fillRect(w*a.currentTime/d-1,0,3,h);now.textContent=fmt(a.currentTime)+' / '+fmt(a.duration||0)}
const st=document.querySelector('[name=start]'),en=document.querySelector('[name=end]'),now=document.getElementById('now');
c.onclick=e=>{a.currentTime=(e.offsetX/c.clientWidth)*(a.duration||0);draw()};a.ontimeupdate=draw;a.onloadedmetadata=draw;st.oninput=en.oninput=draw;
document.getElementById('setS').onclick=()=>{st.value=fmt(a.currentTime);draw()};document.getElementById('setE').onclick=()=>{en.value=fmt(a.currentTime);draw()};
document.getElementById('goS').onclick=()=>{a.currentTime=sec(st.value)||0};document.getElementById('goE').onclick=()=>{a.currentTime=Math.max(0,(sec(en.value)||a.duration)-10)};
fetch(a.src).then(r=>r.arrayBuffer()).then(b=>new OfflineAudioContext(1,1,3000).decodeAudioData(b)).then(buf=>{wavemsg.textContent='波形をクリックすると、その位置から再生します';const ch=buf.getChannelData(0),n=1200,step=Math.floor(ch.length/n);
peaks=Array.from({length:n},(_,i)=>{let m=0;for(let j=i*step;j<(i+1)*step;j+=64)m=Math.max(m,Math.abs(ch[j]||0));return m});draw()}).catch(()=>{wavemsg.textContent='この形式の波形は出せません（再生と位置の指定はできます）'});
</script>"""


def audio_range_page(places: Places, view: View) -> str:
    """録音の範囲の編集（REQ-U23・U27）。録音を置き、聞きながら波形を見て、会議の開始と終了の位置を決め、会議情報に書く。"""
    rows = [r for r in inputs(places.input, places.transcripts, places.minutes) if r["種類"] == "録音"]
    picked = view.query.get("f", "")
    page = (view.message() + "<h2>録音を置く・選ぶ</h2>" + upload_box(view)
            + (table(rows, ["ファイル", "長さ（分）", "会議の開始位置", "会議の終了位置", "処理の状態"], file_cell(view)) if rows else empty("input フォルダに録音がありません。")))
    if not picked:
        return page
    path = find_input(picked, places.input)
    if kind_of(path) != "録音":
        return page + empty("テキストには範囲がありません。")
    info = read_info(path)
    media = "media?" + urlencode({"t": view.token, "f": picked})
    body = (f"<div class='panel pad'><audio id=au controls preload=metadata src='{esc(media)}' style='width:100%'></audio>"
            "<canvas id=wave style='width:100%;height:120px;cursor:pointer;border-radius:8px;background:#f9fafb'></canvas>"
            "<div class=lead><span id=now></span>　<span id=wavemsg>波形を読み込んでいます…</span></div>"
            f"<p><label>会議の開始位置 <input name=start value='{esc(info['会議の開始位置'])}' placeholder='4:40'></label>"
            " <button type=button id=setS>今の位置を開始に</button> <button type=button id=goS>開始から聞く</button></p>"
            f"<p><label>会議の終了位置 <input name=end value='{esc(info['会議の終了位置'])}' placeholder='1:02:30'></label>"
            " <button type=button id=setE>今の位置を終了に</button> <button type=button id=goE>終了の前から聞く</button></p>"
            "<p class=lead>空欄なら録音の最初・最後まで会議とみなします。範囲の外の雑音から作られたらしい文は、議事録に渡しません。"
            "処理しない区間と、1本に複数の会議があるときの区切りは、これから足します。</p></div>")
    next_ = f"<p class=lead>範囲を保存したら、<a href='{esc(View(view.token, view.role, 'new_meeting').pick(f=picked))}'>新しい会議</a>で会議情報を入れて処理を始めます。</p>"
    return page + f"<h2 id=picked>{esc(picked)}</h2>" + view.form(body, "範囲を会議情報に保存", op="range", f=picked) + next_ + RANGE_JS


def audio_range_action(places: Places, form: dict, _screen_id: str) -> str:
    set_range(find_input(form.get("f", ""), places.input), form.get("start", ""), form.get("end", ""))
    return "会議の範囲を会議情報に保存しました。"


MINUTES_JS = """<script>
const au=document.getElementById('au');document.querySelectorAll('button.play').forEach(b=>b.onclick=()=>{
if(!au)return;au.currentTime=+b.dataset.t;au.play();});</script>"""

# 打つ手が1秒止まったら、下書きを送る。送っている間に打った分は、返事が来てから送る。つながらない・書けないときは5秒後にやり直す。残せていない間に画面を離れようとしたら、ブラウザが確かめる（REQ-U11）
AUTOSAVE_JS = """<script>(()=>{
const x=document.getElementById('draft'),m=document.getElementById('draftmsg'),f=x.form;let timer=0,busy=false,dirty=false,leaving=false;
const send=async()=>{clearTimeout(timer);if(busy||!dirty)return;busy=true;dirty=false;let again=1000;m.textContent='下書きを保存しています…';
try{const r=await fetch('draft',{method:'POST',body:new URLSearchParams({t:f.t.value,m:f.m.value,stamp:x.dataset.stamp,text:x.value})});
const d=await r.json();m.textContent=d.message;if(r.ok)x.dataset.stamp=d.stamp;else{dirty=true;again=r.status===503?5000:0}}catch{m.textContent='下書きを保存できませんでした（アプリが動いているか確かめてください）';dirty=true;again=5000}
busy=false;if(dirty&&again)timer=setTimeout(send,again)};
x.addEventListener('input',()=>{dirty=true;clearTimeout(timer);timer=setTimeout(send,1000)});
document.addEventListener('visibilitychange',()=>{if(document.hidden)send()});
f.addEventListener('submit',()=>{clearTimeout(timer);leaving=true});
addEventListener('pageshow',()=>{leaving=false});addEventListener('beforeunload',e=>{if((dirty||busy)&&!leaving)e.preventDefault()})})();</script>"""


def minutes_page(places: Places, view: View) -> str:
    """議事録の確認（REQ-U26）。叩きの一覧、行ごとの根拠の発言と音声、叩きの直し、Word の出し直し。"""
    rows, picked = drafts(places.minutes), view.query.get("m", "")
    listing = (table(rows, DRAFT_COLUMNS, file_cell(view, "名前", "m"))
               if rows else empty("議事録の叩きがまだありません。「新しい会議」で④を終えると、ここに出ます。"))
    page = view.message() + listing
    if not picked:
        return page
    folder = find_draft(picked, places.minutes)
    (source, info), word = source_of(picked, places.input), latest_word(folder)
    audio = source if source.exists() else None
    facts = "".join(f"<tr><th>{esc(k)}</th><td>{esc('、'.join(info[k]) if isinstance(info[k], list) else info[k])}</td></tr>"
                    for k in ("会議名", "日時", "場所", "会議の種類", "参加者"))
    file_link = "file?" + urlencode({"t": view.token, "m": picked})
    word_part = (f"最新の Word：<a href='{esc(file_link)}'>{esc(word.name)}</a>（ダウンロード）" if word else "Word はまだありません。")
    page += (f"<h2 id=picked>{esc(picked)}</h2><div class='panel pad'><table>{facts}</table><p>{word_part}</p></div>"
             + view.form("", "Word で開く（この PC の Word）", op="open", m=picked)
             + view.form("<p class=lead>下で直した叩きから、Word を作り直します。前の Word は old フォルダに残ります。</p>",
                         "叩きから Word を出し直す", op="docx", m=picked))
    player = (f"<audio id=au controls preload=metadata src='{esc('media?' + urlencode({'t': view.token, 'f': audio.name}))}' "
              "style='width:100%;position:sticky;top:0'></audio>" if audio else "<p class=lead>input フォルダに録音がないので、音声は聞けません。</p>")

    def line(r: dict) -> str:
        if not r["evidence"]:
            return f"<div class=mline>{esc(r['text'])}</div>"
        said = "".join(f"<li><button type=button class=play data-t='{float(e.get('start', 0)):.1f}'>▶ {fmt_ts(float(e.get('start', 0)))}</button> "
                       f"{esc(e.get('speaker', ''))}：{esc(e.get('text', ''))}</li>" for e in r["evidence"])
        return f"<details class=mline><summary>{esc(r['text'])}</summary><ul class=lead>{said}</ul></details>"

    text, typed = draft_md(folder).read_text(encoding="utf-8"), unsaved(folder)
    lines = evidence_rows(folder, text, places.transcripts)
    has = any(r["evidence"] for r in lines)
    page += ("<h2>叩きと根拠の発言</h2><p class=lead>" + ("行を開くと、根拠の発言が出ます。▶ でその位置から録音を聞けます。" if has
             else "根拠の結び付け（自己点検）がまだないので、行だけを出します。") + "</p>"
             + player + "<div class='panel pad'>" + "".join(line(r) for r in lines) + "</div>" + MINUTES_JS)
    page += "<h2>叩きを直す</h2>"
    if typed is not None:
        page += ("<div class=msg style='background:#fef3c7'>まだ叩きに保存していない下書きを出しています。「叩きを保存」を押すまで、叩きと Word には入りません。</div>"
                 + view.form("", "下書きをやめて、保存した叩きに戻す", op="discard", m=picked))
    page += view.form(
        f"<textarea id=draft data-stamp={stamp_of(folder)} name=text rows=24 style='width:100%;font:13px/1.6 monospace'>{esc(text if typed is None else typed)}</textarea>"
        "<p class=lead><span id=draftmsg role=status>打った文は、下書きとして自動で保存します。</span></p>"
        "<p class=lead>「叩きを保存」を押すと叩きに入り、前の叩きは evidence_log/old に残ります。直したら、上の「叩きから Word を出し直す」を押してください。</p>",
        "叩きを保存", op="save", m=picked) + AUTOSAVE_JS
    return page + versions_box(view, folder, text)


def versions_box(view: View, folder: Path, text: str) -> str:
    """前の版の一覧と、選んだ版の今の叩きとの違い、その版に戻すボタン（REQ-U11）。"""
    rows, picked = versions(folder), view.query.get("v", "")

    def link(r: dict, c: str) -> str:
        return f"<a href='{esc(view.href(m=folder.name, v=r[c]))}#version'>{esc(r[c])}</a>" if c == "版" else esc(r[c])

    page = "<h2 id=version>前の版に戻す</h2>" + (
        "<p class=lead>版を選ぶと、今の叩きとの違いを見てから戻せます。戻しても、今の叩きは前の版として残ります。</p>" + table(rows, VERSION_COLUMNS, link)
        if rows else empty("前の版はまだありません。叩きを保存すると、保存する前の叩きがここに出ます。"))
    if picked not in [r["版"] for r in rows]:
        return page
    changes = differences(text, version_text(folder, picked))
    colors = {"-": "#fee2e2", "+": "#d1fae5"}
    shown = "".join(f"<div style='background:{colors.get(d[0], 'none')}'>{esc('…' if d[0] == '@' else f'{d[0]} {d[1:]}')}</div>" for d in changes)
    return page + f"<h3>{esc(picked)}</h3>" + (
        f"<p class=lead>赤い行（-）は今の叩きだけにある行、緑の行（+）はこの版だけにある行です。</p><div class='panel pad'>{shown}</div>"
        + view.form("", "この版に戻す", op="restore", m=folder.name, v=picked)
        if changes else "<p class=lead>今の叩きと同じです。</p>")


def minutes_action(places: Places, form: dict, _screen_id: str) -> str:
    folder, op = find_draft(form.get("m", ""), places.minutes), form.get("op")
    if op == "save":
        kept = save_draft(folder, form.get("text", ""))
        return f"叩きを保存しました。前の叩きは {kept.parent.name}/{kept.name} に残しました。"
    if op == "restore":
        kept = restore_draft(folder, form.get("v", ""))
        return f"前の版に戻しました。戻す前の叩きは {kept.parent.name}/{kept.name} に残しました。Word は変わっていません。"
    if op == "discard":
        kept = discard(folder)
        return f"下書きをやめました。{kept.parent.name}/{kept.name} に残っています。" if kept else "下書きはありません。"
    if op == "docx":
        word, note = remake(folder, places.input)
        return f"Word を出し直しました：{word.name}" + (f"。{note}" if note else "")
    if op == "open":
        return f"Word で開きました：{open_word(folder).name}"
    raise ToolError("U101", "画面の操作が分かりません")


REVIEW_JS = """<script>document.querySelectorAll('button.fill').forEach(b=>b.onclick=()=>{
b.closest('form').querySelectorAll('select[data-advice]').forEach(s=>{if(s.dataset.advice)s.value=s.dataset.advice})});</script>"""


def field_input(name: str, value: str, options=None) -> str:
    """候補の行の欄。options があれば選ぶ欄、なければ文字の欄。"""
    if options:
        return select(name, [(o, o) for o in options], value)
    return f"<input name='{esc(name)}' value='{esc(value)}'>"


def review_box(view: View, items: list[dict], op: str, choices: list[tuple[str, str]], fields: list[tuple[str, str, tuple | None]] = (),
               required: bool = False, button: str = "選んだものだけ確定", **keep: str) -> str:
    """候補を確定する、画面に共通の部品（REQ-U09・G02）。どの台帳の候補も、この形で並べて確定する。

    items：[{"id", "見出し", "詳しく"（文の並び）, "おすすめ", "おすすめの値", "html"（呼ぶ側で作った音声などの HTML）, "値"（欄の初めの値）, "選択"}]
    choices：(値, 見せる文字) の並び。required でなければ先頭に「未確認のまま」を足し、それを初めの値にする（選ばなければ何も変えない）。
    fields：(欄の名前, 見出し, 選べる値 か None)。フォームの名前は c:<ID> と <欄>:<ID>（ledger_review.decisions で読む）。
    """
    options = [("", "選んでください" if required else "未確認のまま")] + list(choices)  # 全部決める台帳でも、初めから選んだ状態にしない
    head = "<th>候補</th><th>AI のおすすめ</th><th>決める</th>" + "".join(f"<th>{esc(label)}</th>" for _, label, _ in fields)
    rows = []
    for it in items:
        detail = "".join(f"<div class=lead>{esc(d)}</div>" for d in it.get("詳しく", []) if d)
        choice = select(f"c:{it['id']}", options, it.get("選択", ""))
        if it.get("おすすめの値"):
            choice = choice.replace("<select ", f"<select data-advice='{esc(it['おすすめの値'])}' ", 1)
        cells = "".join(f"<td>{field_input(f'{name}:{it['id']}', it.get('値', {}).get(name, ''), opts)}</td>" for name, _, opts in fields)
        rows.append(f"<tr><td><b>{esc(it['見出し'])}</b>{detail}{it.get('html', '')}</td><td>{esc(it.get('おすすめ', ''))}</td>"
                    f"<td>{choice}</td>{cells}</tr>")
    fill = "<button type=button class=fill>AI のおすすめを選ぶ</button> " if any(it.get("おすすめの値") for it in items) else ""
    note = ("全部の候補を決めてから確定します（「選んでください」が残っていれば確定しません）。" if required else
            "「未確認のまま」の候補は変えずに残り、次の会議で同じ候補が出ると1つにまとまります。")
    body = (f"<div class=panel><table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
            f"<p class=lead>{fill}{note}決めたものだけを台帳に反映し、変更の履歴に残します。</p>"
            "<p><label>確定する人 <input name=by placeholder='記録者'></label></p>")
    return view.form(body, button, op=op, **keep) + REVIEW_JS


def history_box(rows: list[dict]) -> str:
    """台帳の変更の履歴（REQ-G03）。新しい順。"""
    return "<h2>変更の履歴</h2>" + (table(rows, HISTORY_COLUMNS) if rows else empty("まだ変更はありません。"))


def edit_link(view: View, key: str = "e", column: str = "操作"):
    """一覧の「直す」の欄。"""
    return lambda r, c: f"<a href='{esc(view.pick(**{key: r['_key']}))}'>直す</a>" if c == column else esc(r[c])


def entry_fields(names: tuple[str, ...], values: dict | None = None, who: str = "直す人", extra: str = "") -> str:
    """台帳の1行を足す・直す欄と、操作する人の欄。"""
    values = values or {}
    return ("<div class='panel pad grid'>" + extra + "".join(
        f"<label>{esc(n)}<br><input class=wide name='{esc(n)}' value='{esc(values.get(n, ''))}'></label>" for n in names)
        + f"<label>{esc(who)}<br><input name=by placeholder='記録者'></label></div>")


def entry_forms(view: View, title: str, key: str, names: tuple[str, ...], values: dict, used: bool, unuse_note: str) -> str:
    """選んだ台帳の行を直すフォームと、使わないにする（消す）・戻すフォーム（REQ-U10）。"""
    state = (view.form(f"<p class=lead>{esc(unuse_note)}</p>", "使わないにする（消す）", op="unuse", anchor="form-state", e=key) if used
             else view.form("", "使うに戻す", op="restore", anchor="form-state", e=key))
    return f"<h2>直す：{esc(title)}</h2>" + view.form(entry_fields(names, values), "直す", op="edit", e=key) + state


def ledger_action(book, form: dict, names: tuple[str, ...], where: dict) -> str:
    """台帳の足す・直す・使わないにする・戻す（用語集と人と声の台帳で共通。book は glossary_book か people_ledger）。

    用語集の「足す」は、足すシートも選ぶので glossary_action で扱う。
    """
    op, by, values = form.get("op"), by_of(form), [form.get(n, "") for n in names]
    if op == "add":
        return f"{book.add(*values, by=by, **where)} を足しました。"
    if op == "edit":
        book.edit(form.get("e", ""), *values, by=by, **where)
        return "直しました。"
    if op in ("unuse", "restore"):
        name = book.set_state(form.get("e", ""), book.UNUSED if op == "unuse" else book.ACTIVE, by, **where)
        return f"「{name}」を{'使わないにしました' if op == 'unuse' else '使うに戻しました'}。"
    raise ToolError("U306", "画面の操作が分かりません")


TERM_FIELDS = ("正式表記", "意味", "誤変換例", "説明")
PERSON_FIELDS = ("氏名", "所属", "役割")


REVISED_FIELDS = ("正式表記", "誤変換例", "意味")
REVISED_JS = """<script>
document.getElementById('rev').onchange=async e=>{const f=e.target.files[0],m=document.getElementById('revmsg');if(!f)return;
m.textContent='比べています…';const r=await fetch('revised?'+new URLSearchParams({t:TOKEN,m:document.querySelector('[name=revm]').value,name:f.name}),{method:'POST',body:f});
m.textContent=await r.text()+' ';e.target.value='';if(r.ok){const a=document.createElement('a');a.href=NEXT;a.textContent='候補を見る';m.append(a)}}</script>"""


def revised_box(view: View, waiting: list[dict], meetings: list[str]) -> str:
    """見直した議事録から出た候補（REQ-G14・G17）。Word を置く欄と、1件ずつ OK か不要を押す欄。

    候補ごとに別のフォームにするので、欄で Enter を押しても、その候補の OK になる。
    """
    upload = empty("比べられる下書きがまだありません。")
    if meetings:
        upload = ("<div class='panel pad'><label>会議 " + select("revm", [(m, m) for m in meetings]) + "</label> <input type=file id=rev accept='.docx'>"
                  "<p class=lead style='margin:6px 0 0'>記録者が見直した議事録（Word）を置くと、AI の下書きと比べて、直した語を下の候補に出します。"
                  "Word は比べるためだけに読み、残しません。確定版を保管したときも、同じ候補が出ます。</p><p id=revmsg role=status></p></div>"
                  + REVISED_JS.replace("TOKEN", json.dumps(view.token)).replace("NEXT", json.dumps(view.href() + "#revised")))

    def card(g: dict) -> str:
        heard, official = g["文字起こしでの表記"], g["推定した表記"]
        new = glossary.norm(heard) == glossary.norm(official)
        values = {"正式表記": official, "誤変換例": "" if new else heard}
        hidden = f"<input type=hidden name=c value='{esc(g['ID'])}'>"
        title = f"新しい語：{official}" if new else f"{heard} → {official}"
        fields = entry_fields(REVISED_FIELDS, values, "確定する人",
                              f"<label>登録先<br>{select('sheet', [(s, s) for s in glossary.SHEETS], g['登録先'])}</label>")
        return (f"<div class='panel pad' style='margin-bottom:10px'><b>{esc(title)}</b> <span class=st>見直した議事録から</span>"
                f"<div class=lead style='margin:2px 0 6px'>登録先：{esc(g['登録先'])}　誤変換例：{esc(values['誤変換例'] or 'なし')}"
                f"<br>{esc(g['議事録の該当箇所'])}<br>出た会議（{esc(g['出た会議の数'])}）：{esc(g['出た会議'])}</div>"
                "<div style='display:flex;flex-wrap:wrap;gap:0 12px;align-items:end'>"
                + view.form(f"{hidden}<details><summary class=lead style='margin:0'>直してから OK にする</summary>{fields}</details>", "OK", op="revised", anchor=f"revised-{g['ID'].lower()}")
                + view.form(hidden, "不要", op="unneeded", anchor=f"unneeded-{g['ID'].lower()}") + "</div></div>")

    return ("<h2 id=revised>見直した議事録から出た候補</h2>" + upload
            + ("<p class=lead style='margin:10px 0'>合っていれば OK を押すだけで、用語集に入ります。違うところは直してから OK を押してください。押すまで用語集は変わりません。</p>"
               + "".join(card(g) for g in waiting) if waiting else empty("見直した議事録から出た候補はありません。")))


def glossary_page(places: Places, view: View) -> str:
    """用語集（REQ-G04・G05・G13・G17・G18）。見直した議事録から出た候補と追加の候補の確定、語の検索と一覧、直す・消す（使わない）・戻す・足す、変更の履歴。

    上の件数を押すと（f=<件数の種類>）、その件数の行だけを出す。件数と出る行は、同じ groups から作る。
    候補は cs 件目から決まった件数ずつ出し、語の一覧は件数を押すか探したとき（q=<文字>）だけ出す（REQ-G18）。
    """
    if not places.glossary.exists():
        return view.message() + empty(f"用語集（{places.glossary.name}）がありません。配布された用語集を置いてください。")
    rows = glossary.entries(places.glossary)
    used = [r for r in rows if r["状態"] != glossary.UNUSED]
    groups = {**{s: (f"使っている{s}", [r for r in used if r["シート"] == s]) for s in glossary.SHEETS},
              glossary.UNUSED: ("使わない語", [r for r in rows if r["状態"] == glossary.UNUSED]),
              glossary.CANDIDATE_SHEET: ("未確認の候補", glossary.pending(places.glossary))}  # f の値 → (件数の名前, その行)
    shown = f if (f := view.query.get("f", "")) in groups else ""
    words = "" if shown else view.query.get("q", "").strip()
    label, listed = groups.get(shown, ("", []))
    page = view.message() + cards([(name, len(group), view.href(**({} if f == shown else {"f": f})), f == shown)
                                   for f, (name, group) in groups.items()])
    page += (f"<p class=lead>「{esc(label)}」の {len(listed)} 件だけを出しています。<a href='{esc(view.href())}'>全部を出す</a></p>" if shown
             else "<p class=lead>件数を押すと、その分だけを出します。</p>")
    waiting = groups[glossary.CANDIDATE_SHEET][1]
    size = setting_number("glossary_page_size", load(places.setting))
    others = [g for g in waiting if g["種類"] != glossary.REVISED]  # 区切って出すのは、見直しの直し以外の候補（見直しの候補は全部出す）
    start = candidate_start(view.query.get("cs", ""), len(others))
    view = replace(view, keep={k: v for k, v in (("f", shown), ("q", words), ("cs", str(start) if start else "")) if v})  # 下のリンクとフォームに残す
    if shown in ("", glossary.CANDIDATE_SHEET):
        page += revised_box(view, [g for g in waiting if g["種類"] == glossary.REVISED], [r["名前"] for r in drafts(places.minutes)])
        page += candidate_pager(view, start, size, len(others)) + candidate_box(view, others[start:start + size])
    if shown != glossary.CANDIDATE_SHEET:
        if not shown:
            listed = [r for r in rows if any(glossary.norm(words) in glossary.norm(r[c]) for c in TERM_FIELDS)] if words else []
            page += "<h2>用語・人名を探す</h2>" + search_box(view, words, len(listed))
        if shown or words:
            listed = [{**r, "_key": glossary.key_of(r), "操作": ""} for r in listed]
            page += "<h2>用語・人名の一覧</h2>" + (table(listed, [*glossary.ENTRY_COLUMNS, "操作"], edit_link(view)) if listed
                                           else empty(f"{label or '当てはまる語'}はありません。"))
        if picked := next((r for r in rows if glossary.key_of(r) == view.query.get("e")), None):
            page += "<div id=picked></div>" + entry_forms(view, f"{picked['シート']} の {picked['正式表記']}", glossary.key_of(picked), TERM_FIELDS, picked,
                                picked["状態"] != glossary.UNUSED,
                                "使わないにすると、議事録の作成・誤変換の補正・Whisper に渡す語で使わなくなります。行は残り、戻せます。")
    if not shown:
        page += "<h2>語を足す</h2>" + view.form(entry_fields(
            TERM_FIELDS, who="足す人", extra=f"<label>シート<br>{select('sheet', [(s, s) for s in glossary.SHEETS])}</label>"), "足す", op="add")
    page += "<p class=lead>書く前に、今の用語集を private/old/ に写します。Excel で開いていると書けないので、閉じてから操作してください。</p>"
    return page if shown else page + history_box(read_history(places.private, glossary.LEDGER))


def candidate_start(value: str, total: int) -> int:
    """候補の区切りの始め（cs の値）。数でない・範囲の外なら 0（REQ-G18）。"""
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 9 and int(value) < total else 0


def candidate_pager(view: View, start: int, size: int, total: int) -> str:
    """追加の候補（見直しの直し以外）の、全部で何件のうち何件目から何件目を出しているかと、前と次の区切りへのリンク（REQ-G18）。区切りが1つなら出さない。"""
    if total <= size:
        return ""
    links = ([(max(start - size, 0), "前の候補")] if start else []) + ([(start + size, "次の候補")] if start + size < total else [])
    return (f"<p class=lead>追加の候補 {total} 件のうち、{start + 1}〜{min(start + size, total)} 件目を出しています。"
            + "　".join(f"<a href='{esc(view.href(cs=str(c)))}'>{label}</a>" for c, label in links) + "</p>")


def search_box(view: View, words: str, found: int) -> str:
    """用語・人名を探す欄（GET のフォーム）。正式表記・意味・誤変換例・説明に、入れた文字を含む語を出す（REQ-G18）。"""
    note = f"「{esc(words)}」を含む語は {found} 件です。" if words else "件数を押すか、探すと一覧を出します。"
    return (replace(view, keep={}).form(f"<label>探す文字<br><input class=wide name=q value='{esc(words)}'></label>", "探す", method="get")
            + f"<p class=lead>{note}</p>")


def candidate_box(view: View, waiting: list[dict]) -> str:
    """用語集の未確認の候補（glossary_book.pending）を確定する欄（REQ-G05）。見直した議事録から出た候補は revised_box に出す（REQ-G17）。"""
    items = [{"id": g["ID"], "見出し": f"{g['文字起こしでの表記']}（{g['種類']}）",
              "詳しく": [f"推定した表記：{g['推定した表記']}" if g["推定した表記"] else "", g["議事録の該当箇所"],
                       f"出た会議（{g['出た会議の数']}）：{g['出た会議']}"],
              "おすすめ": g["AIのおすすめ"], "おすすめの値": glossary.suggested_target(g["AIのおすすめ"]),
              "値": {"正式表記": g["推定した表記"] or g["文字起こしでの表記"]}} for g in waiting if g["種類"] != glossary.REVISED]
    return "<h2>追加の候補を確定する</h2>" + (review_box(
        view, items, "confirm", [(s, s) for s in glossary.SHEETS] + [(glossary.NOT_NEEDED, glossary.NOT_NEEDED)],
        [("正式表記", "正式表記", None), ("意味", "意味・所属", None)]) if items else empty("ほかに未確認の候補はありません。"))


def glossary_action(places: Places, form: dict, _screen_id: str) -> str:
    where = {"path": places.glossary, "private": places.private}
    if form.get("op") == "confirm":
        picked = decisions(form, [g["ID"] for g in glossary.pending(places.glossary)], ("正式表記", "意味"))
        if not picked:
            return "決めた候補がないので、何も変えませんでした。"
        count = glossary.confirm(picked, by_of(form), **where)
        return "確定しました（" + "、".join(f"{k} {n}" for k, n in count.items() if n) + "）。決めなかった候補は未確認のまま残っています。"
    if form.get("op") == "revised":  # 見直した議事録から出た候補を1件だけ確定する（REQ-G17）
        glossary.confirm({form.get("c", ""): {"choice": form.get("sheet", ""), **{n: form.get(n, "") for n in REVISED_FIELDS}}}, by_of(form), **where)
        return f"「{form.get('正式表記', '').strip()}」を用語集に入れました。"
    if form.get("op") == "unneeded":
        glossary.confirm({form.get("c", ""): {"choice": glossary.NOT_NEEDED}}, by_of(form), **where)
        return "不要にしました。用語集は変えていません。"
    if form.get("op") == "add":  # 用語集は足すシートも選ぶ
        glossary.add(form.get("sheet", ""), *(form.get(n, "") for n in TERM_FIELDS), by=by_of(form), **where)
        return f"「{form.get('正式表記', '').strip()}」を足しました。"
    return ledger_action(glossary, form, TERM_FIELDS, where)


def voice_items(view: View, meeting: str, data: dict) -> list[dict]:
    """声の候補を、共通の部品の行にする。音声はその場で聞ける（REQ-G08）。"""
    items = []
    for g in data["groups"]:
        clips = "".join(
            f"<div class=lead>{fmt_ts(float(c['start']))}〜{fmt_ts(float(c['end']))}{'（別の人の声に近い区間。この人の声にはしません）' if c.get('suspect') else ''}"
            f"<audio controls preload=none style='width:100%' src='{esc('clip?' + urlencode({'t': view.token, 'm': meeting, 'f': c['file']}))}'></audio>"
            f"{esc(c.get('text', '')[:120])}</div>" for c in g["clips"])
        near = "、".join(f"{n}さん {s:.2f}" for n, s in g.get("nearest", []))
        items.append({"id": g["id"], "見出し": f"{g['candidate'] + 'さん？' if g['candidate'] else '名前の分からない声'}（{g['id']}・{g['status']}）",
                      "詳しく": [f"似ている度合い：{near}" if near else "", *g.get("warnings", [])], "html": clips,
                      "値": {"氏名": g["candidate"], "音の種類": g.get("type", LIVE)}})
    return items


def registered_voices(view: View, person_id: str, voices: Path) -> str:
    """選んだ人の登録した声を、会議・区間・音の種類と並べ、その場で聞けるようにする（REQ-G12）。"""
    rows = people_book.samples_of(person_id, voices)
    if not rows:
        return f"<h2 id=picked>{esc(person_id)} の登録した声</h2>" + empty("登録した声はまだありません。会議の声の候補を確定すると登録されます。")

    def show(r: dict, c: str) -> str:
        if c == "声":
            src = "voice?" + urlencode({"t": view.token, "p": person_id, "f": r["file"]})
            return f"<audio controls preload=none src='{esc(src)}'></audio>"
        return esc(f"{fmt_ts(r['開始'])}〜{fmt_ts(r['終了'])}" if c == "区間" else r[c])

    return (f"<h2 id=picked>{esc(person_id)} の登録した声（{len(rows)}）</h2><p class=lead>照合で比べる相手に使っている声です。"
            "違う人の声が入っていたら、その会議の声を声の確認画面で確定し直すと外せます。</p>"
            + table(rows, ["会議", "区間", "音の種類", "声"], show))


def people_page(places: Places, view: View) -> str:
    """人と声の台帳（REQ-G07〜G09）。声の候補の確定、人の一覧、直す・消す（使わない）・戻す・声の録音を消す・足す、変更の履歴。"""
    rows, waiting = people_book.people(places.voices), people_book.reviews(places.voices)
    page = view.message() + cards([("使っている人", sum(r["状態"] == people_book.ACTIVE for r in rows)),
                                   ("使わない人", sum(r["状態"] != people_book.ACTIVE for r in rows)),
                                   ("声の候補が未確認の会議", sum(r["状態"] == people_book.WAITING for r in waiting))])
    page += "<h2>声の候補を確定する</h2>" + (table(waiting, people_book.PENDING_COLUMNS, file_cell(view, "会議", "v"))
                                         if waiting else empty("声の候補がある会議はありません（話者分離をした会議で、照合が終わると出ます）。"))
    if meeting := view.query.get("v", ""):
        _, data = people_book.review_of(meeting, places.voices)
        page += (f"<h3 id=picked>{esc(meeting)} の声</h3><p class=lead>音声を聞いて、その名前の人の声なら「この人の声」、違う人の声や雑音なら「使わない」を選びます。"
                 "音声を1つずつ分けて選びたいときは、声の確認画面（コマンドの voice_review.py）を使ってください。</p>"
                 + review_box(view, voice_items(view, meeting, data), "voices", [("use", "この人の声"), ("skip", "使わない")],
                              [("氏名", "氏名", None), ("音の種類", "音の種類", (LIVE, MIC))], required=True, button="この会議の声を確定", v=meeting))
    listed = [{**r, "_key": r["ID"], "操作": ""} for r in rows]
    page += "<h2>人の一覧</h2>" + (table(listed, [*people_book.PEOPLE_COLUMNS, "操作"], edit_link(view)) if listed else empty("まだ人がいません。"))
    if picked := next((r for r in rows if r["ID"] == view.query.get("e")), None):
        pid = picked["ID"]
        page += registered_voices(view, pid, places.voices)
        page += (entry_forms(view, pid, pid, PERSON_FIELDS, picked, picked["状態"] == people_book.ACTIVE,
                             "使わないにすると、声の照合で比べる相手にせず、名前の候補にも出しません。声と履歴は残り、戻せます。")
                 + "<h3>本人の求めで声の録音を消す</h3>" + view.form(
                     f"<div class='panel pad'><label>だれの求めか {select('asked', [(a, a) for a in people_book.ASKERS])}</label> "
                     "<label><input type=checkbox name=sure value=1> 元に戻せないことを確かめた</label>"
                     "<p class=lead>この人の声の録音（生の声・マイク越し）を本当に消し、消した記録（日時・人の ID・録音の名前・求め・消した人）だけを残します。"
                     "氏名は残るので、要らなければ続けて直すか、使わないにしてください。</p></div>", "声の録音を消す", op="erase", e=pid))
    page += "<h2>人を足す</h2>" + view.form(entry_fields(PERSON_FIELDS, who="足す人")
                                          + "<p class=lead>所属・役割は任意です。声は、会議の声の候補を確定すると登録されます。</p>", "足す", op="add")
    return page + history_box(read_history(places.private, people_book.LEDGER))


def people_action(places: Places, form: dict, _screen_id: str) -> str:
    where = {"voices": places.voices, "private": places.private}
    if form.get("op") == "voices":
        meeting = form.get("v", "")
        _, data = people_book.review_of(meeting, places.voices)
        picked = decisions(form, [g["id"] for g in data["groups"]], ("氏名", "音の種類"))
        return people_book.confirm_voices(meeting, picked, by_of(form), input_dir=places.input, **where)
    if form.get("op") == "erase":
        n = people_book.erase_voices(form.get("e", ""), form.get("asked", ""), bool(form.get("sure")), by_of(form), **where)
        return f"声の録音を {n} 件消し、消した記録を残しました。"
    return ledger_action(people_book, form, PERSON_FIELDS, where)


TEMPLATE_JS = """<script>
document.getElementById('tpup').onclick=async()=>{const f=document.getElementById('tpfile').files[0],m=document.getElementById('tpmsg'),
old=document.getElementById('tpold').value,name=old||document.getElementById('tpname').value.trim();
if(!f||!name){m.textContent='名前（か差し替えるもの）と Word を選んでください';return}
m.textContent='確かめています…';let r;try{r=await fetch('template?'+new URLSearchParams({t:TOKEN,r:ROLE,name,replace:old?'1':''}),{method:'POST',body:f})}
catch{m.textContent='送れませんでした。画面を開き直して、登録されたかを確かめてください';return}
if(r.ok){location.href=NEXT+'&done='+encodeURIComponent(name)}else{m.textContent=await r.text()}}</script>"""


def templates_page(places: Places, view: View) -> str:
    """議事録のテンプレート（REQ-U19）。登録・差し替え・使わないにする・会議体ごとの選択。"""
    rows = word_templates.listing(places.archive, places.private)
    done = next((r for r in rows if r["名前"] == view.query.get("done")), None)
    note = (f"<div class='msg ok' role=alert>「{esc(done['名前'])}」を登録しました。"
            + (f"この文字は、どの議事録にもそのまま入ります：{esc(done['そのまま残る文字'])}" if done["そのまま残る文字"] else "") + "</div>" if done else "")

    def download(name: str, label: str) -> str:
        return f"<a href='{esc('/template?' + urlencode({'t': view.token, 'r': view.role, 'name': name}))}'>{esc(label)}</a>"

    def show(r: dict, c: str) -> str:
        if c == "名前":
            return download(r[c], r[c])
        if c != OPERATION:
            return esc(r[c])
        active = r["状態"] == word_templates.ACTIVE
        return view.form("", "使わないにする" if active else "使うに戻す", op="stop" if active else "resume", anchor=f"template-{crc32(r['名前'].encode()):x}", name=r["名前"])

    page = (view.message() + note + "<p class=lead>議事録の Word の見た目（会社名・ロゴ・表の色・フォントなど）を、会議体ごとに変えられます。"
            "登録したものはこの PC の中だけに置き、GitHub には上げません。作成者や会社名の情報（Word のプロパティ）は、登録するときに消します。</p>"
            + (table(rows, [*word_templates.COLUMNS, OPERATION], show) if rows else empty("登録したテンプレートはありません。今は、どの議事録も共通のひな形で作ります。")))
    olds = select("", [("", "新しく登録する"), *((r["名前"], f"「{r['名前']}」を差し替える") for r in rows)]).replace("<select name=''", "<select id=tpold")
    page += ("<h2>登録・差し替え</h2><div class='panel pad'><ol>"
             f"<li>{download('', '共通のひな形をダウンロード')}し、Word で見た目を直します。冒頭の表、「【会議内容】」の行、その下の見出しと本文の行は残します。</li>"
             "<li>直した Word を選んで登録します。ツールが書き込む表や見出しがそろっているかを、登録の前に確かめます。</li></ol>"
             f"<label>すること {olds}</label> <label>名前 <input id=tpname placeholder='新しく登録するとき'></label> "
             "<input type=file id=tpfile accept='.docx'> <button type=button id=tpup>登録する</button> <p id=tpmsg class=lead role=status></p></div>"
             + TEMPLATE_JS.replace("TOKEN", js(view.token)).replace("ROLE", js(view.role)).replace("NEXT", js(view.href())))
    use = word_templates.chosen(places.archive)
    names = [r["名前"] for r in rows if r["状態"] == word_templates.ACTIVE]

    def pick(r: dict, c: str) -> str:
        options = [("", word_templates.COMMON), *((n, n) for n in dict.fromkeys([*names, *([r["今"]] if r["今"] else [])]))]
        return esc(r[c]) if c == "会議体" else view.form(select("name", options, r["今"]), "決める", op="choose", anchor=f"choose-{crc32(r['会議体'].encode()):x}", group=r["会議体"])

    page += "<h2>会議体ごとのテンプレート</h2>" + (table([{"会議体": b, "今": t} for b, t in use.items()], ["会議体", "使うテンプレート"], pick)
                                                     if use else empty("会議体はまだありません。「会議体と保管」で作れます。"))
    return (page + "<p>「新しい会議」の会議情報で会議体を選ぶと、その会議体のテンプレートで Word を作ります。"
            "決めた後に作る Word から変わり、できている Word は変わりません（議事録の確認で出し直せます）。</p>"
            + history_box(read_history(places.private, word_templates.LEDGER)))


def js(text: str) -> str:
    """JavaScript の中に入れる文字。"""
    return json.dumps(text).replace("<", "\\u003c")


def templates_action(places: Places, form: dict, _screen_id: str) -> str:
    op, name = form.get("op"), form.get("name", "")
    if op == "choose":
        word_templates.choose(form.get("group", ""), name, places.archive, places.private, by_of(form))
        return f"会議体「{form.get('group', '')}」は「{name or word_templates.COMMON}」で作ります。"
    if op in ("stop", "resume"):
        word_templates.set_state(name, word_templates.STOPPED if op == "stop" else word_templates.ACTIVE, places.archive, places.private, by_of(form))
        return f"「{name}」を{'使わないにしました' if op == 'stop' else '使うに戻しました'}。"
    raise ToolError("U306", "画面の操作が分かりません")


PAGES = {"home": home, "status": run_status_page, "records": records_page, "settings": settings_page,
         "user_notice": notice_page, "admin_notice": notice_page, "bodies": bodies_page, "decisions": decisions_page,
         "new_meeting": new_meeting_page, "audio_range": audio_range_page, "minutes": minutes_page,
         "glossary": glossary_page, "people": people_page, "templates": templates_page}  # 画面の ID → 中身を作る関数。ここにない画面は作成中の画面になる（REQ-U04）
def save_setting_form(places: Places, form: dict, screen_id: str) -> str:
    """設定と通知先の画面の保存。保存は setting.save だけで行う。"""
    backup = save(SETTING_FORMS[screen_id](form, screen_id), places.setting)
    return (f"保存しました。前の設定は {backup.parent.parent.name}/{backup.parent.name}/{backup.name} に残しました。"
            if backup else "変わる値はありませんでした。")


SETTING_FORMS = {"settings": settings_changes, "user_notice": notice_changes, "admin_notice": notice_changes}  # 画面の ID → 変える値を作る関数
ACTIONS = {"settings": save_setting_form, **dict.fromkeys(NOTICES, notice_action), "bodies": bodies_action,
           "new_meeting": new_meeting_action, "status": run_status_action, "audio_range": audio_range_action, "minutes": minutes_action,
           "glossary": glossary_action, "people": people_action, "templates": templates_action}  # 画面の ID → POST で呼ぶ保存の関数（知らせの文を返す）


def submit(places: Places, screen_id: str, form: dict) -> tuple[str, str]:
    """保存する画面の POST を本体に渡し、(知らせ, エラー) を返す。外れた値は理由を出して、何も書かない。"""
    try:
        return ACTIONS[screen_id](places, form, screen_id), ""
    except ToolError as e:
        did = "送れませんでした" if e.error_code == "S501" else "保存しませんでした"
        return "", f"{did}：{e.message}（{e.error_code}）"


def status(screen: dict) -> str:
    return "実装済み" if screen["id"] in PAGES else "作成中"


def wip(screen: dict) -> str:
    return (f"<div class=wipcard><div class=t>この画面は作成中です</div>できるまでは、今までどおりコマンドで使ってください。"
            f"<dl><dt>機能群</dt><dd>{esc(screen['機能群'])}</dd><dt>予定している中身</dt><dd>{esc(screen['説明'])}</dd>"
            f"<dt>関係する Issue</dt><dd>{esc(screen['Issue'])}</dd></dl></div>")


def render(places: Places, token: str, role: str, screen_id: str, screens=SCREENS, notice: str = "", error: str = "",
           query: dict | None = None, at: str = "") -> str:
    """1枚の画面（メニュー・役割の切り替え・中身）を作る。screens はテストで画面の一覧を差し替えるときに使う。at は知らせを出すフォームの id で、空か、そのフォームがなければ画面の一番上に出す（REQ-U36）。"""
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
    view = View(token, role, screen["id"], *(("", "") if at else (notice, error)), query or {})
    try:
        content = PAGES[screen["id"]](places, view) if screen["id"] in PAGES else wip(screen)
    except ToolError as e:  # 選んだものが開けないときは、選ぶ前の画面に理由を出す
        at = ""
        view = View(token, role, screen["id"], notice, f"開けませんでした：{e.message}（{e.error_code}）", {})
        content = PAGES[screen["id"]](places, view)
    if at:
        box, form = View(notice=notice, error=error).message(), f"<form method=post id={at}>"
        content = content.replace(form, form + box, 1) if form in content else box + content
    return (f"<!DOCTYPE html><html lang='ja'><meta charset='utf-8'><title>{esc(screen['名前'])}｜議事録叩き作成ツール</title>"
            f"<style>{STYLE}</style><nav><div class=brand>議事録叩き作成ツール</div>{switch}{nav}</nav>"
            f"<main><header><div class=g>{esc(ROLES[role])} ／ {esc(screen['機能群'])}</div><h1>{esc(screen['名前'])}</h1></header>"
            f"{content}</main>{alert_box(ALERT_TO[role], esc('/alerts?' + urlencode({'t': token, 'r': role})), esc(View(token, USER, 'status').href()), alert_every(places))}{BUSY_JS}</html>")


def alert_every(places: Places) -> int:
    """新しいエラーがないかを確かめる間隔（秒）。設定を読めないときも、画面は開けるように既定値にする。"""
    try:
        return number("alert_check_sec", load(places.setting))
    except (Exception, ToolError):  # noqa: BLE001  Excel が壊れているときの例外は種類が多い
        return DEFAULTS["alert_check_sec"]


FLASH_MAX = 100  # 取り出されないまま置いておく知らせの数の上限


def make_server(places: Places) -> tuple[ThreadingHTTPServer, str]:
    """この PC の中だけで動く画面のサーバーと、開く URL を返す。URL の合言葉を知らない要求には答えない（REQ-U01）。"""
    token = secrets.token_urlsafe(16)
    flashes: dict[str, tuple[str, str, str]] = {}  # 保存した後に移る画面で1回だけ出す (知らせ, エラー, フォームの id)（REQ-U36）

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8", location: str = "") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path, _, query = self.path.partition("?")
            q = parse_qs(query, keep_blank_values=True)
            given = q.get("t", [""])[0]
            if path not in ("/", "/template", "/alerts", "/media", "/file", "/clip", "/voice") or not secrets.compare_digest(given, token):
                return self.reply(404)
            if path == "/media":
                return self.media(q)
            if path == "/template":
                return self.template(q)
            if path == "/clip":
                return self.clip(q)
            if path == "/voice":
                return self.voice(q)
            if path == "/file":
                return self.word(q)
            role, screen_id = q.get("r", [USER])[0], q.get("p", [""])[0]
            if path == "/alerts":
                found = alerts(ALERT_TO.get(role, ALERT_TO[USER]), places.transcripts, places.minutes)
                return self.reply(200, json.dumps(found, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            extra = {k: v[0] for k, v in q.items() if k not in ("t", "r", "p", "n")}
            notice, error, at = flashes.pop(q.get("n", [""])[0], ("", "", ""))
            self.reply(200, render(places, token, role, screen_id, notice=notice, error=error, query=extra, at=at).encode(), "text/html; charset=utf-8")

        def template(self, q: dict) -> None:
            """登録したテンプレートか、共通のひな形（name が空）のダウンロード（管理者だけ）。"""
            name = q.get("name", [""])[0]
            path = word_templates.file_of(name, places.private) if name in word_templates.registered(places.private) else COMMON_TEMPLATE
            if q.get("r") != [ADMIN] or (name and path == COMMON_TEMPLATE) or not path.is_file():
                return self.reply(404)
            self.send_word(path, f"{name or word_templates.COMMON}.docx")

        def receive(self, keep, failed: str = "置けませんでした", role: str = "") -> None:
            """送られたファイルを keep(URL の値, 中身の並び) に渡し、その答えを返す。合言葉は URL で確かめる。断ったときは failed と理由を返す。role を渡すと、その役割の画面からだけ受け取る。"""
            q = parse_qs(self.path.partition("?")[2])
            size = int(self.headers.get("Content-Length") or 0)
            if not secrets.compare_digest(q.get("t", [""])[0], token) or size <= 0 or role and q.get("r") != [role]:
                return self.reply(404)

            def chunks():
                left = size
                while left > 0:
                    data = self.rfile.read(min(left, 1 << 20))
                    if not data:
                        raise ToolError("U101", "送っている途中で切れました。もう一度置いてください")
                    left -= len(data)
                    yield data

            try:
                answer = keep({k: v[0] for k, v in q.items()}, chunks())
            except ToolError as e:
                return self.reply(400, f"{failed}：{e.message}（{e.error_code}）".encode())
            self.reply(200, answer.encode())

        def upload(self, q: dict, chunks) -> str:
            """新しい会議の録音・テキストを input/ に置く（REQ-U22）。"""
            return save_upload(q.get("name", ""), chunks, places.input).name

        def revised(self, q: dict, chunks) -> str:
            """見直した議事録の Word を下書きと比べ、用語集の候補を出す（REQ-G14）。Word は一時フォルダで読み、残さない。"""
            import glossary_revise  # Word を読む部品を、画面を開くたびに読み込まない

            with tempfile.TemporaryDirectory() as tmp:
                word = Path(tmp) / (Path(q.get("name", "")).name or "見直した議事録.docx")
                with word.open("wb") as f:  # 断るときも、送られた中身は最後まで受け取る（途中で切ると、画面に理由が出ない）
                    f.writelines(chunks)
                folder = find_draft(q.get("m", ""), places.minutes)
                return glossary_revise.message(glossary_revise.from_folder(folder, word, places.glossary, places.private))

        def new_template(self, q: dict, chunks) -> str:
            """議事録のテンプレートの登録・差し替え（管理者だけ。REQ-U19）。"""
            with tempfile.TemporaryDirectory() as tmp:
                word = Path(tmp) / "upload.docx"
                with word.open("wb") as f:
                    f.writelines(chunks)
                word_templates.save_word(q.get("name", ""), word, places.private, by_of({}), replace="replace" in q)
            return ""

        def media(self, q: dict) -> None:
            """録音の範囲の編集で聞く録音（input/ の録音だけ）。途中から聞けるように Range に答える（REQ-U23）。"""
            try:
                path = find_input(q.get("f", [""])[0], places.input)
            except ToolError:
                return self.reply(404)
            if kind_of(path) != "録音":
                return self.reply(404)
            total = path.stat().st_size
            start_, end_ = 0, total - 1
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                try:
                    start_, end_ = (int(a), min(int(b) if b else total - 1, total - 1)) if a else (max(0, total - int(b)), total - 1)
                except ValueError:
                    start_ = total  # 読めない指定は、範囲外として答える
                if start_ >= total or start_ > end_:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", "audio/mp4" if path.suffix.lower() in (".m4a", ".mp4", ".aac", ".mov") else "audio/" + path.suffix[1:].lower())
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end_ - start_ + 1))
            if rng:
                self.send_header("Content-Range", f"bytes {start_}-{end_}/{total}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with path.open("rb") as f:  # 長い録音を丸ごとメモリに載せないよう、1MB ずつ送る
                f.seek(start_)
                left = end_ - start_ + 1
                while left > 0 and (chunk := f.read(min(left, 1 << 20))):
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def wav(self, path: Path | None) -> None:
            """人と声の台帳で聞く短い声。呼ぶ側が、聞かせてよいファイルだけを渡す（なければ 404）。"""
            if not path or not path.is_file():
                return self.reply(404)
            self.reply(200, path.read_bytes(), "audio/wav")

        def clip(self, q: dict) -> None:
            """声の候補の音声（その会議の候補にある音声だけ。REQ-G08）。"""
            self.wav(people_book.clip_path(q.get("m", [""])[0], q.get("f", [""])[0], places.voices))

        def voice(self, q: dict) -> None:
            """登録した声（その人の台帳にある声だけ。REQ-G12）。"""
            self.wav(people_book.sample_path(q.get("p", [""])[0], q.get("f", [""])[0], places.voices))

        def word(self, q: dict) -> None:
            """議事録の確認の、最新の Word のダウンロード（output_MeetingMinutes/<名前>/ の直下の Word だけ。REQ-U26）。"""
            try:
                path = latest_word(find_draft(q.get("m", [""])[0], places.minutes))
            except ToolError:
                path = None
            if not path:
                return self.reply(404)
            self.send_word(path, path.name)

        def send_word(self, path: Path, name: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with path.open("rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)

        def draft(self, form: dict) -> None:
            """議事録の確認で打っている途中の文を、下書きに残す（REQ-U11）。"""
            try:
                message, stamp = autosave(find_draft(form.get("m", ""), places.minutes), form.get("text", ""), form.get("stamp", ""))
                code = 200
            except ToolError as e:  # 書けないだけ（U305）なら、画面がやり直す
                code, message, stamp = 503 if e.error_code == "U305" else 409, f"{e.message}（{e.error_code}）", ""
            self.reply(code, json.dumps({"message": message, "stamp": stamp}).encode(), "application/json")

        def do_POST(self) -> None:
            """保存する画面のフォーム。合言葉はフォームの中で確かめる。その役割の、保存する画面でなければ答えない。

            保存した後は、送ったフォームの位置に GET で移す（再読み込みで二重に送らない。REQ-U36）。
            """
            files = {"/upload": (self.upload,), "/revised": (self.revised,), "/template": (self.new_template, "登録しませんでした", ADMIN)}
            if route := files.get(self.path.partition("?")[0]):
                return self.receive(*route)
            size = int(self.headers.get("Content-Length") or 0)
            path = self.path.partition("?")[0]
            if path not in ("/", "/draft") or not 0 < size <= 1_000_000:
                return self.reply(404)
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True).items()}
            if not secrets.compare_digest(form.get("t", ""), token):
                return self.reply(404)
            if path == "/draft":
                return self.draft(form)
            role, screen_id = form.get("r", USER), form.get("p", "")
            if screen_id not in ACTIONS or find(role, screen_id)["id"] != screen_id:
                return self.reply(404)
            notice, error = submit(places, screen_id, form)
            keep = {k: form[k] for k in form.get("k", "").split(",") if k in form}
            at = form.get("a", "") if re.fullmatch(r"[a-z0-9-]+", form.get("a", "")) else ""
            number = secrets.token_hex(8)
            flashes[number] = (notice, error, at)
            for old in list(flashes)[:-FLASH_MAX]:
                flashes.pop(old, None)
            url = "/?" + urlencode({**keep, "t": token, "r": role, "p": screen_id, "n": number})
            self.reply(303, location=url + (f"#{at}" if at else ""))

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
    wake(TRANSCRIPTS)  # PC を再起動したあとなど、順番待ちの録音が残っていれば続きから始める（REQ-U34）
    server, url = make_server(Places())
    print(f"議事録叩き作成ツールの画面：{url}", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    main()
