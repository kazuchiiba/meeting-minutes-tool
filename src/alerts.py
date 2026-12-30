"""画面に出すエラーのお知らせ（GitHub Issue #96。要件定義書 10章 REQ-U39）。画面のどのページにも付ける。"""

from pathlib import Path

from errors import CODES
from run_status import ERROR_STATE, STOPPED_STATE, overview


def alerts(who: str, transcripts: Path, minutes: Path) -> list[dict]:
    """今エラーで止まっている録音のうち、who（知らせる相手）が直すもの。再処理が始まれば出なくなる。"""
    found = []
    for row in overview(transcripts, minutes):
        if row["知らせる相手"] == who and row["状態"] in (ERROR_STATE, STOPPED_STATE):
            code = row["理由"].rpartition("（")[2].rstrip("）")
            again = CODES[code][2] if code in CODES else ""
            found.append({"id": f"{row['録音']} {row['始め']}", "録音": row["録音"], "理由": row["理由"], "再開のしかた": again})
    return found


# 画面を開いたときと、決めた間隔で聞き直して新しいエラーがあったときに出す。閉じたものは、同じ画面を開いている間はもう出さない
ALERT_JS = """<script>
(()=>{const box=document.getElementById('alerts'),list=box.querySelector('ul'),close=document.createElement('button'),{url,every}=box.dataset,KEY='seen '+url;
close.textContent='閉じる';close.onclick=()=>box.close();box.append(close);
let shown=[];const seen=()=>JSON.parse(localStorage.getItem(KEY)||'[]');
box.addEventListener('close',()=>localStorage.setItem(KEY,JSON.stringify([...new Set([...seen(),...shown])])));
const line=(tag,text)=>{const e=document.createElement(tag);e.textContent=text;return e};
const look=async()=>{let items;try{const r=await fetch(url);if(!r.ok)return;items=await r.json()}catch{return}
const old=seen(),fresh=items.filter(i=>!old.includes(i.id));if(!fresh.some(i=>!shown.includes(i.id))&&box.open)return;
if(!fresh.length)return;shown=fresh.map(i=>i.id);
list.replaceChildren(...fresh.map(i=>{const li=document.createElement('li');li.append(line('b',i['録音']),line('div',i['理由']),line('div','再開のしかた：'+i['再開のしかた']));return li}));
if(!box.open)box.showModal()};
look();setInterval(look,every*1000)})();</script>"""


def alert_box(who: str, url: str, status_link: str, every: int) -> str:
    """お知らせの枠。url は今のエラーを返す所、status_link は録音ステータス確認へのリンク（HTML に入れる形にしたもの）。"""
    return (f"<dialog id=alerts data-url='{url}' data-every='{every}'><h2>{who}が直すエラーで止まっている録音があります</h2><ul></ul>"
            f"<p class=lead>直してから、<a href='{status_link}'>録音ステータス確認</a>の「再処理」で続きから行えます。</p></dialog>{ALERT_JS}")
