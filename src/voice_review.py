"""声の確認画面を開き、記録者が確定した声を台帳に登録する（GitHub Issue #33、要件 REQ-A）。

使い方（プロジェクトルートで。確定するか Ctrl+C を押すと終わる）:
    .venv/Scripts/python src/voice_review.py input/<名前>.m4a

候補がまだなければ、先に照合（voice_match.py）を行う。画面はこの PC の中だけで動き、ほかの PC からは開けない。
確定すると、声を台帳に登録し、会議情報ファイルの話者対応表に氏名を入れる。途中の選択は自動で保存される。
"""

import argparse
import html
import json
import os
import re
import secrets
import subprocess
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from errors import ToolError, step_main
from meeting_info import info_path, parse, update_table
from merge_speakers import fingerprint, merge, split_path
from paths import ROOT, transcript_stem
from setting import voice_match_command, voice_split_enabled
from timecode import fmt_ts
from voice_store import (
    LIVE,
    MATCH,
    MIC,
    NEW,
    SPLIT_HINT,
    UNSURE,
    VOICES,
    clean_name,
    in_use,
    load_ledger,
    read_json,
    register,
    review_dir,
    same_part,
    speaker_table,
    split_labels,
    write_json,
)

HEADINGS = {UNSURE: "先に確認してほしい声", NEW: "登録されている人と一致しなかった声", MATCH: "一致した声"}
HELD = "迷う発言"  # 2人以上の声が入っている話者の、だれの声か決まらなかった発言（REQ-A14）
MAX_BODY = 1_000_000

STYLE = """body{font:16px/1.7 "Yu Gothic UI",Meiryo,sans-serif;max-width:860px;margin:0 auto;padding:24px 16px 120px;color:#222;background:#fff}
h1{font-size:24px}h2{font-size:20px;margin-top:40px}h3{font-size:18px;margin:0}section{border-top:2px solid #456;padding:16px 0}
.c{border:1px solid #ccd;border-radius:6px;padding:12px;margin-top:12px}audio{width:100%;margin:8px 0}label{margin-right:20px}
.m{font-size:14px;color:#444;margin:6px 0}.w{color:#a30;margin:4px 0}input[type=text],select,button{font:inherit;padding:3px 8px}
footer{position:fixed;left:0;right:0;bottom:0;background:#eef2f6;border-top:1px solid #abc;padding:12px 16px;text-align:center}"""

SCRIPT = """const $=(s,e=document)=>[...e.querySelectorAll(s)];
const val=(q,e)=>($(q,e)[0]||{}).value||'';
const collect=()=>$('section').map(s=>({id:s.dataset.id,name:val('[name=name]',s),type:val('select',s),
 clips:Object.fromEntries($('.c',s).map(c=>[c.dataset.file,val('input:checked',c)]))}));
const send=(path,data)=>fetch(path+location.search,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
const state=t=>document.getElementById('state').textContent=t;
const known=$('#people option').map(o=>o.value),clean=n=>n.trim().replace(/(さん|様)$/,'').trim();
const problems=d=>d.flatMap(g=>{const v=Object.values(g.clips),use=v.includes('use');
 return v.includes('')?[g.id+'：まだ選んでいない音声があります（U304）']:use&&!clean(g.name)?[g.id+'：名前が入っていません（U304）']:[]});
// 迷う発言の選択肢に、上の欄の今の名前を出す
const rename=()=>$('[name=name]').forEach(i=>{const id=i.closest('section').dataset.id,n=clean(i.value);
 $('input[value="'+id+'"]+span').forEach(e=>e.textContent=id+'（'+(n?n+'さん':'名前の分からない声')+'）')});rename();
const LOST='画面のプログラムが止まっています。コマンドで開き直してください';
let timer;document.addEventListener('input',()=>{rename();clearTimeout(timer);timer=setTimeout(async()=>{
 const r=await send('/draft',collect()).catch(()=>null);state(r?(r.ok?'途中の選択を保存しました':await r.text()):LOST)},400)});
$('audio').forEach(a=>a.addEventListener('play',()=>$('audio').forEach(b=>b!==a&&b.pause())));
$('button.all').forEach(b=>b.addEventListener('click',()=>{$('input[value='+b.value+']',b.closest('section')).forEach(i=>i.checked=true);
 b.dispatchEvent(new Event('input',{bubbles:true}))}));
document.getElementById('save').addEventListener('click',async()=>{const d=collect(),p=problems(d);
 if(p.length){alert('確定できません。\\n'+p.join('\\n'));return}
 const fresh=[...new Set(d.filter(g=>Object.values(g.clips).includes('use')).map(g=>clean(g.name)).filter(n=>!known.includes(n)))];
 if(fresh.length&&!confirm('次の人は、まだ登録がありません。新しい人として登録しますか？\\n'+fresh.join('、')))return;
 clearTimeout(timer);document.getElementById('save').disabled=true;const r=await send('/save',d).catch(()=>null);
 state(r?await r.text():LOST);document.getElementById('save').disabled=!!(r&&r.ok)});"""


def clip_card(clip: dict, options: list[tuple[str, str]], choice: str, token: str, note: str = "") -> str:
    """音声1つ分の表示。options：選ぶ（値, 表示）の一覧。"""
    h = html.escape
    radios = "".join(
        f'<label><input type="radio" name="{h(clip["file"])}" value="{h(v)}"{" checked" if v == choice else ""}> <span>{h(t)}</span></label>'
        for v, t in options)
    return (f'<div class="c" data-file="{h(clip["file"])}">{fmt_ts(clip["start"])}〜{fmt_ts(clip["end"])}'
            + (f'<span class="w">　{note}</span>' if note else "")
            + f'<audio controls preload="none" src="/clips/{h(clip["file"])}?t={token}"></audio><div>{radios}</div>'
            f'<p class="m">文字起こし：{h(clip["text"][:200]) or "なし"}</p></div>')


def page(data: dict, names: list[str], draft: list[dict], token: str) -> str:
    """確認画面の HTML。録音の文字起こしや氏名は、必ずエスケープして入れる。"""
    h = html.escape
    saved = {d["id"]: d for d in draft}
    body = [f'<p class="w">{SPLIT_HINT}</p>'] if data["mixed"] and not data["split"] else []
    heading = None
    for g in data["groups"]:
        if g["status"] != heading:
            heading = g["status"]
            body.append(f"<h2>{HEADINGS[heading]}</h2>")
        old = saved.get(g["id"], {})
        name, kind = old.get("name", g["candidate"]), old.get("type", g["type"])
        title = f"{g['candidate']}さん？" if g["candidate"] else "名前の分からない声"
        near = "、".join(f"{n}さん {s:.2f}" for n, s in g["nearest"])
        options = "".join(f"<option{' selected' if k == kind else ''}>{k}</option>" for k in (LIVE, MIC))
        body.append(
            f'<section data-id="{h(g["id"])}"><h3>{h(title)}（{h(g["id"])}）</h3>'
            + (f'<p class="m">似ている度合い：{h(near)}</p>' if near else "")
            + "".join(f'<p class="w">{h(w)}</p>' for w in g["warnings"])
            + f'<p><label>名前 <input type="text" name="name" list="people" value="{h(name)}"></label>'
            f"<label>音の種類 <select>{options}</select></label></p>"
            '<p><button type="button" class="all" value="use">全部この人の声</button> '
            '<button type="button" class="all" value="skip">全部使わない</button></p>')
        for c in g["clips"]:
            body.append(clip_card(c, [("use", "この人の声"), ("skip", "違う人・使わない")], old.get("clips", {}).get(c["file"], ""),
                                  token, "別の人の声に近い区間です" if c["suspect"] else ""))
        body.append("</section>")
    if data["held"]:
        chosen = saved.get(HELD, {}).get("clips", {})
        body.append(f'<h2>だれの声か迷う発言</h2><section data-id="{HELD}"><p>2人以上の声が1人にまとめられていた話者の発言です。'
                    "分かるものだけ選んでください。選ばなければ「分からない」として扱います。ここで選んだ声は登録しません。</p>")
        for c in data["held"]:
            body.append(clip_card(c, [*((v, v) for v in c["voices"]), ("unknown", "分からない・ほかの人")],
                                  chosen.get(c["file"], "unknown"), token))
        body.append("</section>")
    people = "".join(f'<option value="{h(n)}">' for n in names)
    return (f'<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><title>声の確認</title><style>{STYLE}</style></head><body>'
            f'<h1>声の確認：{h(data["meeting"])}</h1><p>音声を聞いて、その名前の人の声かどうかを選んでください。名前が違うときは、'
            "正しい名前に直します。「確定」を押すと登録され、次の録音から照合に使われます。文字起こしには、前後の人の発言が入ることがあります。</p>"
            f'<datalist id="people">{people}</datalist>{"".join(body)}'
            f'<footer><button type="button" id="save">確定</button> <span id="state"></span></footer><script>{SCRIPT}</script></body></html>')


def decided_pieces(data: dict, given: dict[str, dict]) -> list[dict]:
    """発言ごとの声の番号に、記録者の答えを反映する（迷う発言で選んだ声 ＞「この人の声」＞「違う人」＞ 照合の結果）。"""
    answers = given.get(HELD, {}).get("clips", {})
    chosen = {}
    for c in data["held"]:
        voice = answers.get(c["file"], "unknown")
        if voice not in (*c["voices"], "unknown"):
            raise ValueError(f"{c['file']} の答えが違います")
        if voice != "unknown":
            chosen[c["start"], c["end"]] = voice

    def voice(p: dict) -> str:
        if found := chosen.get((p["start"], p["end"])):
            return found
        heard = {g["id"]: given[g["id"]]["clips"][c["file"]] for g in data["groups"] for c in g["clips"] if same_part(p, c)}
        return next((v for v, a in heard.items() if a == "use"), "" if heard.get(p["voice"]) == "skip" else p["voice"])

    return [{**p, "voice": voice(p)} for p in data["pieces"]]


def confirm(voices: Path, audio: Path, data: dict, answers: list[dict]) -> str:
    """確定した内容を台帳と会議情報ファイルに入れ、記録者に見せる結果の文を返す。"""
    folder = review_dir(voices, data["meeting"])
    given = {a["id"]: a for a in answers}
    decided, names = [], {}
    for g in data["groups"]:
        a = given[g["id"]]
        if not all(a["clips"][c["file"]] in ("use", "skip") for c in g["clips"]):
            raise ValueError(f"{g['id']} に、まだ選んでいない音声があります（U304）")
        clips = [{**c, "use": a["clips"][c["file"]] == "use"} for c in g["clips"]]
        name = clean_name(a["name"])
        if any(c["use"] for c in clips):
            if not name:
                raise ValueError(f"{g['id']} に名前がありません（U304）")
            names[g["id"]] = name
        if a["type"] not in (LIVE, MIC):
            raise ValueError("音の種類が違います")
        decided.append({"name": name, "type": a["type"], "clips": clips})
    pieces, split = split_labels(decided_pieces(data, given), names)
    info = info_path(audio)
    text = info.read_text(encoding="utf-8") if info.exists() else ""
    by = parse(text)["記録者"] or "記録者"
    count = register(voices, data["meeting"], by, decided, folder / "clips")
    write_json(folder / f"結果_{datetime.now():%Y%m%d-%H%M%S}.json", {"by": by, "answers": answers, "count": count})
    updated = update_table(text, {**speaker_table(data["speakers"], names), **split})
    if updated != text:
        info.write_text(updated, encoding="utf-8")
    stem = transcript_stem(data["meeting"])
    if pieces or split_path(stem).exists():  # 分けなかったときも、前の確定で分けた記号を元に戻すために書き直す
        write_json(split_path(stem), {"diarization": data["diarization"], "pieces": pieces})
        merge(stem)
    note = "" if "[話者対応表]" in text else f"{info.name} に話者対応表がないので、氏名は会議情報に入れていません。"
    done = "、".join(f"{k} {n}" for k, n in count.items() if n) or "新しく登録した声はありません"
    return f"確定しました（{done}）。{note}この画面は閉じてかまいません。"


def make_server(audio: Path, voices: Path = VOICES) -> tuple[ThreadingHTTPServer, str]:
    """この PC の中だけで動く画面のサーバーと、開く URL を返す。URL の合言葉を知らない要求には答えない。"""
    folder = review_dir(voices, audio.stem)
    data = read_json(folder / "候補.json")
    files = {c["file"] for g in data["groups"] for c in g["clips"]} | {c["file"] for c in data["held"]}
    token = secrets.token_urlsafe(16)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8", headers: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:  # 音声を読み込む途中でブラウザが接続を切ることがある
                pass

        def reply_audio(self, body: bytes) -> None:
            """再生の位置を動かせるよう、求められた範囲だけを返す。"""
            part = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
            if not part or int(part[1]) >= len(body):
                return self.reply(200, body, "audio/wav", {"Accept-Ranges": "bytes"})
            start, end = int(part[1]), min(int(part[2] or len(body)), len(body) - 1)
            self.reply(206, body[start:end + 1], "audio/wav",
                       {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{len(body)}"})

        def route(self) -> str | None:
            path, _, query = self.path.partition("?")
            return unquote(path) if secrets.compare_digest(query, f"t={token}") else None

        def do_GET(self) -> None:
            path = self.route()
            if path == "/":
                names = [p["name"] for p in load_ledger(voices)["people"] if in_use(p)]
                self.reply(200, page(data, names, read_json(folder / "下書き.json", []), token).encode(), "text/html; charset=utf-8")
            elif path and path.startswith("/clips/") and path[7:] in files:
                self.reply_audio((folder / "clips" / path[7:]).read_bytes())
            else:
                self.reply(404)

        def do_POST(self) -> None:
            path = self.route()
            size = int(self.headers.get("Content-Length") or 0)
            if path not in ("/draft", "/save") or size > MAX_BODY:
                return self.reply(404)
            try:
                answers = json.loads(self.rfile.read(size))
                with lock:
                    write_json(folder / "下書き.json", answers)
                    message = confirm(voices, audio, data, answers) if path == "/save" else ""
            except (ValueError, KeyError, TypeError) as e:
                return self.reply(400, f"内容が正しくありません：{e}".encode())
            except OSError as e:  # ほかのアプリや OneDrive がファイルを使っているときなど
                return self.reply(500, f"ファイルに書けませんでした。少し待って、もう一度試してください：{e}".encode())
            self.reply(200, message.encode())
            if path == "/save":
                print(message, flush=True)
                threading.Thread(target=self.server.shutdown).start()

        def log_message(self, *args) -> None:
            """アクセスの記録は出さない。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return server, f"http://127.0.0.1:{server.server_port}/?t={token}"


def ensure_candidates(audio: Path, voices: Path = VOICES) -> None:
    """今の話者分離の結果と、今の「混ざった話者を声で分ける」の設定で作った候補がなければ、先に照合する。"""
    source = Path(f"{transcript_stem(audio.stem)}.diarization.json")
    if not source.exists():
        raise ToolError("A102", "確認する声がありません（話者分離をした会議だけが対象です）")
    found = read_json(review_dir(voices, audio.stem) / "候補.json", {})
    if found.get("diarization") == fingerprint(source) and found.get("split") == voice_split_enabled():
        return
    command = voice_match_command(audio)
    if not Path(command[0]).exists():
        raise ToolError("S201", f"声の照合に使う {Path(command[0]).parents[1].name} がありません。README の「環境の作り方」で作ってください")
    print("今の話者分離の結果と設定に合う候補がないので、先に声の照合をします（数分かかります）", flush=True)
    if subprocess.run(command, cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1"}, check=False).returncode:
        raise ToolError("A101", "声の照合が失敗しました。上の表示を確かめてください")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    args = parser.parse_args()
    audio = args.audio.resolve()
    ensure_candidates(audio)
    server, url = make_server(audio)
    print(f"確認画面：{url}", flush=True)
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    step_main(main)
