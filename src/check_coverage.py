"""議事録の自己点検（docs/issue/issue_md/ISSUE-014・015）。

1. 抜けの点検：文字起こしの各セグメントの「内容語」（漢字・カタカナ・英数字の語、数字）が
   議事録にどれだけ含まれるかを調べ、含まれる割合が低いセグメントを一覧にする。
2. 根拠のない語の点検：議事録にあるカタカナ・英数字の語のうち、文字起こしにも用語集にもないものを一覧にする
   （印を付けずに別の語へ言い換えた可能性がある箇所）。

   数値（2桁以上）も対象にする（会議パターン対応 REQ-K01）。
3. 書式の点検（会議パターン対応 REQ-K01）：見出しの形（話題名/区分：内容）、1ページ目の欄
   （依頼→【TODO】・論点→【残論点】・コメント→【参考】の対応、TODO の担当と期限、1項目の字数、発言者の付け方、
   欄に残った【推定】）、1ページ目の行数の目安。「指摘」は直す、「警告」「目安」は見て判断する。
4. 推測の言い方の点検（REQ-K05、GitHub Issue #7）：文字起こしで「かもしれない」「と思う」「多分」などと話された発言が、
   議事録の本文で言い切りになっていないか、本文が推測の言い方なのに1ページ目の欄で言い切りになっていないかを調べる。

文字起こしの誤変換は、用語集の「文字起こしでの誤変換例」→「正式表記」で置き換えてから照合する。
一覧は機械的な候補なので、最後は Claude または人が文字起こしと議事録を見て判断する。

使い方:
    .venv/Scripts/python src/check_coverage.py transcripts/<名前>/<名前>.json output_MeetingMinutes/<名前>/evidence_log/<名前>_議事録.md
    .venv/Scripts/python src/check_coverage.py --format-only <議事録.md>   # 3. の書式の点検だけ（結果は画面に出す）
出力（議事録 md と同じフォルダ＝evidence_log/）:
    <名前>_議事録.check.md    候補の一覧（Claude・人が読む）
    <名前>_議事録.check.json  件数（テスト結果の記録に使う）
"""

import argparse
import json
import math
import re
import unicodedata
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
GLOSSARY = ROOT / "docs" / "design" / "議事録作成用の用語集.xlsx"

COVERAGE_THRESHOLD = 0.5  # 内容語のうち議事録に含まれる割合がこれ未満なら「抜けの候補」
MIN_TOKENS = 2  # 内容語がこれより少ないセグメント（相づちなど）は対象外

TOKEN = re.compile(
    r"[一-鿿々]{2,}"  # 漢字2字以上
    r"|[ァ-ヺー]{2,}"  # カタカナ2字以上（中黒「・」は語の区切りとして扱う）
    r"|[A-Za-z][A-Za-z0-9.\-]*"  # 英字で始まる語
    r"|\d[\d,.]*"  # 数字
)
PROPER = re.compile(r"[ァ-ヺー]{3,}|[A-Za-z][A-Za-z0-9.\-]{1,}|\d[\d,.]*\d")  # 言い換えの点検対象（固有名詞になりやすい語と、2桁以上の数値）
STOP = {"です", "ます", "ちょっと", "ところ", "ような", "みたい", "という", "って", "ので", "けど", "でも", "あと", "はい"}


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).casefold()


def load_glossary() -> tuple[list[tuple[str, str]], set[str]]:
    """(誤変換例, 正式表記) の置換表と、正式表記の集合。"""
    pairs, official = [], set()
    if not GLOSSARY.exists():
        return pairs, official
    wb = load_workbook(GLOSSARY, read_only=True)
    for sheet in ("用語", "人名"):
        for row in wb[sheet].iter_rows(min_row=2, values_only=True):
            if not row[1]:
                continue
            names = [n.strip() for n in re.split(r"[/、]", re.sub(r"（.*?）|\(.*?\)", "", str(row[1]))) if n.strip()]
            official.update(norm(n) for n in names)
            for mis in re.split(r"[、,]", re.sub(r"（.*?）|\(.*?\)", "", str(row[3] or ""))):
                mis = mis.strip()
                if mis and mis not in ("—", "-") and names and norm(mis) != norm(names[0]):
                    pairs.append((mis, names[0]))
    pairs.sort(key=lambda p: -len(p[0]))  # 長い誤変換例から置き換える
    return pairs, official


def correct(text: str, pairs: list[tuple[str, str]]) -> str:
    for mis, right in pairs:
        text = text.replace(mis, right)
    return text


def tokens(text: str) -> list[str]:
    return [t for t in TOKEN.findall(norm(text)) if t not in STOP]


def contained(token: str, body: str) -> bool:
    if token in body:
        return True
    if re.fullmatch(r"[一-鿿々]{3,}", token):  # 長い漢字語は2字ずつの半分以上が含まれればよしとする
        grams = [token[i : i + 2] for i in range(len(token) - 1)]
        return sum(g in body for g in grams) >= len(grams) / 2
    return False


KINDS = ("説明", "確認", "コメント", "論点", "依頼")  # 見出しの区分（REQ-H02）
HEADING = re.compile(rf"^(?P<topic>[^/／]+)[/／](?P<kind>{'|'.join(KINDS)})[：:](?P<content>.+)$")
FIELDS = ("【会議要旨】", "【決定事項】", "【TODO】", "【残論点】", "【参考】")  # 1ページ目の欄（REQ-F01）
CONTENT = "【会議内容】"
HEADING_MAX, TOPIC_MAX = 40, 15  # 見出しの字数の目安（REQ-H04・H05）
ITEM_MAX, SUMMARY_MAX = 70, 300  # 欄の1項目（目安 40〜60字。REQ-W06）・会議要旨の全体（目安 200字。REQ-W01）
PAGE_LINES, LINE_CHARS = 38, 42  # 1ページ目の行数の目安（テンプレートの A4 縦・本文の幅）
SPEAKER = re.compile(r"[(（][^()（）]+[)）]$")  # 末尾の (氏名)
WORD = re.compile(r"[一-鿿々]{2,}|[ァ-ヺー]{2,}|[A-Za-z][A-Za-z0-9]+|\d+")


def split_meetings(text: str) -> list[dict]:
    """md を会議ごとに：{"title", "fields": {欄: [項目]}, "headings": [見出し], "content_lines": int}。"""
    meetings, cur, section = [], None, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# ") or cur is None:
            cur = {"title": s[2:].strip() if s.startswith("# ") else "", "fields": {f: [] for f in FIELDS},
                   "headings": [], "seen": set()}
            meetings.append(cur)
            section = None
            if s.startswith("# "):
                continue
        if s in FIELDS or s == CONTENT or re.fullmatch(r"【[^】]{1,10}】", s):
            section = s
            cur["seen"].add(s)
            continue
        if s.startswith("## "):
            cur["headings"].append(s[3:].strip())
        elif section in FIELDS and s.startswith("- "):
            item = s[2:].strip()
            if item and item not in ("なし", "特になし"):
                cur["fields"][section].append(item)
    return [m for m in meetings if m["title"] or m["headings"] or any(m["fields"].values())]


def words(s: str) -> set[str]:
    return {w for w in WORD.findall(norm(s)) if w not in STOP}


def reflected(content: str, items: list[str]) -> bool:
    """見出しの内容が欄のどれかの項目に反映されているか（内容語が1つでも重なるか）。"""
    ws = words(content)
    return any(ws & words(i) for i in items) if ws else True


def check_format(text: str) -> list[tuple[str, str, str, str]]:
    """書式の点検（REQ-K01）：[(重さ, 種類, 内容, 該当), ...]。重さは 指摘 / 警告 / 目安。"""
    found = []
    meetings = split_meetings(text)
    many = len(meetings) > 1
    for n, m in enumerate(meetings, 1):
        where = f"会議{n}：" if many else ""
        missing = [f for f in FIELDS if f not in m["seen"]]
        if missing:
            found.append(("指摘", "欄がない", f"{where}{'・'.join(missing)} がない（なければ「- なし」と書く）", m["title"]))
        if CONTENT not in m["seen"]:
            found.append(("指摘", "欄がない", f"{where}{CONTENT} がない", m["title"]))
        kinds: dict[str, list[str]] = {k: [] for k in KINDS}
        for h in m["headings"]:
            if "？" in h or "?" in h:
                found.append(("指摘", "見出し", "「？」を付けない（REQ-H03）", h))
            hm = HEADING.match(h.replace("？", "").replace("?", ""))
            if not hm:
                found.append(("指摘", "見出し", f"「話題名/区分：内容」の形でない（区分は {'・'.join(KINDS)}）", h))
                continue
            kinds[hm["kind"]].append(hm["content"])
            if len(h) > HEADING_MAX:
                found.append(("警告", "見出し", f"{len(h)}字（目安 {HEADING_MAX}字以内の1行）", h))
            if len(hm["topic"]) > TOPIC_MAX:
                found.append(("警告", "見出し", f"話題名が {len(hm['topic'])}字（目安 {TOPIC_MAX}字以内）", h))
            if re.search(r"さんの(会議|報告|説明)", hm["topic"]):
                found.append(("指摘", "見出し", "話題名に「〇〇さんの会議・報告」を使わない（REQ-H01）", h))
        f = m["fields"]
        for kind, field, level in (("依頼", "【TODO】", "指摘"), ("論点", "【残論点】", "指摘"), ("コメント", "【参考】", "警告")):
            for c in kinds[kind]:
                if not reflected(c, f[field]):
                    found.append((level, "欄の対応", f"{where}{kind}の見出しが {field} にない（REQ-H07）", c))
        for field, items in f.items():
            for i in items:
                if "【推定" in i:
                    found.append(("指摘", "欄の表記", f"{field} に【推定】が残っている（正式表記だけを書く。REQ-W07）", i))
                if field != "【会議要旨】" and len(i) > ITEM_MAX:
                    found.append(("警告", "欄の字数", f"{field} の1項目が {len(i)}字（目安 40〜60字の1文。REQ-W06）", i))
                if field == "【会議要旨】" and SPEAKER.search(i):
                    found.append(("指摘", "発言者", "【会議要旨】には発言者を付けない（REQ-W01）", i))
                if field in ("【決定事項】", "【残論点】", "【参考】") and not SPEAKER.search(i):
                    found.append(("指摘", "発言者", f"{field} の末尾に (氏名) がない（REQ-W02・W04・W05）", i))
                if field == "【TODO】" and not ("担当：" in i and "期限：" in i):
                    found.append(("指摘", "TODO", "（担当：氏名、期限：…）がない（REQ-W03）", i))
        summary = sum(len(i) for i in f["【会議要旨】"])
        if summary > SUMMARY_MAX:
            found.append(("警告", "欄の字数", f"{where}【会議要旨】が {summary}字（目安 200字程度）", m["title"]))
        lines = 8 + sum(2 + max(1, sum(-(-len(i) // LINE_CHARS) for i in items)) for items in f.values())  # 表＋欄
        if lines > PAGE_LINES:
            found.append(("目安", "1ページ目", f"{where}1ページ目は約{lines}行（1ページは約{PAGE_LINES}行）。はみ出す分は2ページ目に続く（削らない。REQ-F02）", m["title"]))
    return found


# 話し手の推測・意見の言い方（REQ-W21）。「〜したいと思います」「〜ればと思います」は意思・丁寧な言い回しなので除く（REQ-W24）
HEDGE = re.compile(
    r"かも(?:しれ|です|ね|[。、\s]|$)|多分|たぶん|おそらく|恐らく|気がし|気がする|はず(?:で|だ|な|[。、\s]|$)|だろう|でしょう(?!か)|らしい|っぽい|可能性"
    r"|(?<!たい)(?<!たいな)(?<!れば)(?<!ればな)と思(?:う|い|っ|わ)|(?<!たい)かな(?:と|って|[ぁあ。、\s]|$)"
)
FILLER = re.compile(r"なん(?:だろう|でしょう|て言うん(?:だろう|でしょう|ですか))(?:な|ね)?")  # 話の間をつなぐだけの言い方
# 議事録の文に、推測・伝聞・問いの言い方が残っているとみなす語（同じ強さの言い換えを含む）
KEPT = re.compile(
    HEDGE.pattern + r"|と思|と考え|考えて|推測|認識|印象|感じ|見込|とのこと|聞いて|ではないか|みたい|よう(?:だ|で|に見|に思)"
    r"|(?<=[ぁ-ん一-鿿])そう(?:だ|で|な)|要確認|聞き取り不明|か(?:[。、]|$)"
)
MATCH_MIN = 2  # 発言と議事録の文が、同じ内容だとみなすのに必要な共通の内容語の数
MATCH_RATIO = 0.5  # 同じく、発言の内容語のうち議事録の文に含まれる割合
ORDER_WEIGHT = 6  # 似た文が複数あるとき、話された順番に近い文を選ぶ重み


def body_sentences(text: str) -> list[str]:
    """【会議内容】の本文を文ごとに（見出し・画像の枠・表・注記と、末尾の (氏名) は除く）。"""
    out, inside = [], False
    for line in text.splitlines():
        s = line.strip()
        if s == CONTENT or s.startswith("# "):
            inside = s == CONTENT
        elif inside and s and s[0] not in "#>|[":
            out += [p for p in re.split(r"(?<=。)", SPEAKER.sub("", s)) if p.strip()]
    return out


def best_match(toks: set[str], sentences: list[str], weight: dict[str, float], at: float | None = None) -> str | None:
    """内容語の重なりが最も大きい文。同じ内容だとみなせる文がなければ None。at は話された位置（0〜1）。"""
    best, best_score = None, -math.inf
    for i, s in enumerate(sentences):
        hit = [t for t in toks if contained(t, s)]
        if len(hit) < MATCH_MIN or len(hit) / len(toks) < MATCH_RATIO:
            continue
        score = sum(weight.get(t, 1.0) for t in hit) - (ORDER_WEIGHT * abs(i / len(sentences) - at) if at is not None else 0)
        if score > best_score:
            best, best_score = s, score
    return best


def check_hedges(segments: list[dict], minutes_text: str, pairs: list[tuple[str, str]]) -> tuple[list[dict], int]:
    """推測の言い方が言い切りになった候補と、突き合わせた発言・項目の数（REQ-K05）。"""
    plain = re.sub(r"【推定[^】]*】", "", minutes_text)
    sentences = [norm(s) for s in body_sentences(plain)]
    counts: dict[str, int] = {}
    for s in sentences:
        for t in set(tokens(s)):
            counts[t] = counts.get(t, 0) + 1
    weight = {t: math.log(1 + len(sentences) / n) for t, n in counts.items()}  # 珍しい語の一致を重くみる
    found, matched = [], 0
    end = max((seg["end"] for seg in segments), default=0) or 1
    for seg in segments:
        for part in re.split(r"(?<=[。？?])|\s+", correct(seg["text"], pairs)):
            said = FILLER.sub("", part)
            if not HEDGE.search(said):
                continue
            toks = {t for t in tokens(said) if not HEDGE.fullmatch(t)}
            s = best_match(toks, sentences, weight, seg["start"] / end) if toks else None
            if s is None:
                continue
            matched += 1
            if not KEPT.search(s):
                found.append({"where": fmt_ts(seg["start"]), "said": part, "written": s})
    for m in split_meetings(plain):
        for field in ("【会議要旨】", "【決定事項】", "【残論点】", "【参考】"):
            for item in m["fields"][field]:
                text = norm(SPEAKER.sub("", item))
                toks = set(tokens(text))
                s = best_match(toks, sentences, weight) if toks else None
                if s is None or not HEDGE.search(s):
                    continue
                matched += 1
                if not KEPT.search(text):
                    found.append({"where": field, "said": s, "written": text})
    return found, matched


def fmt_ts(sec: float) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02}:{m:02}:{s:02}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", type=Path, nargs="+", help="transcripts/<名前>/<名前>.json と 議事録 md（--format-only なら md だけ）")
    parser.add_argument("--format-only", action="store_true", help="書式の点検だけを行い、結果を画面に出す")
    parser.add_argument("--json", action="store_true", help="--format-only の結果を JSON で出す")
    args = parser.parse_args()
    if args.format_only:
        found = check_format(args.paths[-1].read_text(encoding="utf-8"))
        if args.json:
            print(json.dumps([dict(zip(("level", "kind", "message", "target"), f)) for f in found], ensure_ascii=False, indent=1))
        else:
            for f in found:
                print(" | ".join(f))
            print(f"書式の点検：指摘 {sum(f[0] == '指摘' for f in found)} 件 / 警告 {sum(f[0] == '警告' for f in found)} 件 / 目安 {sum(f[0] == '目安' for f in found)} 件")
        return
    if len(args.paths) != 2:
        parser.error("文字起こしの .json と議事録 md の2つを指定してください")
    args.transcript, args.minutes = args.paths

    pairs, official = load_glossary()
    segments = json.loads(args.transcript.read_text(encoding="utf-8"))
    minutes_text = args.minutes.read_text(encoding="utf-8")
    body = norm(re.sub(r"^>.*$", "", minutes_text, flags=re.M))  # 末尾の注記は除く

    # 1. 抜けの点検
    gaps = []
    for seg in segments:
        toks = list(dict.fromkeys(tokens(correct(seg["text"], pairs))))
        if len(toks) < MIN_TOKENS:
            continue
        missing = [t for t in toks if not contained(t, body)]
        ratio = 1 - len(missing) / len(toks)
        if ratio < COVERAGE_THRESHOLD:
            gaps.append((seg, ratio, missing))

    # 2. 根拠のない語の点検
    raw_all = norm(" ".join(s["text"] for s in segments))
    transcript_all = norm(correct(" ".join(s["text"] for s in segments), pairs))
    unsupported = {}
    flagged = re.sub(r"[A-Za-z0-9ァ-ヺー一-鿿々]+【推定[^】]*】", " ", minutes_text)  # 印付きで推定した語は対象外
    flagged = re.sub(r"^(>|※記).*$", "", flagged, flags=re.M)  # 末尾の注記と「※記」（記録者・AI の注記）は対象外
    flagged = re.sub(r"^\|.*$", "", flagged, flags=re.M)  # 冒頭の表（日時など）は対象外
    flagged = re.sub(r"期限：[^、）)]*", "", flagged)  # TODO の期限（日付）は対象外
    digits = re.sub(r"[,.、\s]", "", transcript_all)
    for line in re.sub(r"【[^】]*】", " ", flagged).splitlines():
        for t in PROPER.findall(norm(line)):
            if t[0].isdigit() and re.sub(r"[,.]", "", t) in digits:
                continue
            if t in raw_all or t in transcript_all or t in official or any(t in o or o in t for o in official if len(o) >= 3):
                continue
            unsupported.setdefault(t, line.strip()[:80])

    out = args.minutes.with_suffix(".check.md")
    lines = [
        f"# 自己点検：{args.minutes.name}",
        "",
        f"- 文字起こし：`{args.transcript}`（{len(segments)} セグメント）",
        f"- 抜けの候補：{len(gaps)} 件（内容語の含有率 {COVERAGE_THRESHOLD:.0%} 未満）",
        f"- 根拠のない語の候補：{len(unsupported)} 件",
        "- いずれも機械的な候補。文字起こしと議事録を見て、本当に抜け・言い換えかを判断する。",
        "",
        "## 1. 抜けの候補",
        "",
        "| 時刻 | 話者 | 含有率 | 文字起こし | 議事録にない内容語 |",
        "|---|---|---|---|---|",
    ]
    for seg, ratio, missing in gaps:
        text = seg["text"].replace("|", "｜")
        lines.append(f"| {fmt_ts(seg['start'])} | {seg.get('speaker', '')} | {ratio:.0%} | {text} | {'、'.join(missing)} |")
    lines += ["", "## 2. 根拠のない語の候補", "", "| 語 | 議事録の該当行 |", "|---|---|"]
    lines += [f"| {t} | {ctx.replace('|', '｜')} |" for t, ctx in unsupported.items()]
    found = check_format(minutes_text)
    lines += ["", "## 3. 書式の点検（見出し・1ページ目の欄）", "",
              f"指摘 {sum(f[0] == '指摘' for f in found)} 件 / 警告 {sum(f[0] == '警告' for f in found)} 件 / "
              f"目安 {sum(f[0] == '目安' for f in found)} 件。「指摘」は直す。「警告」「目安」は見て判断する。", "",
              "| 重さ | 種類 | 内容 | 該当 |", "|---|---|---|---|"]
    lines += [f"| {lv} | {kind} | {msg} | {tgt.replace('|', '｜')} |" for lv, kind, msg, tgt in found]
    hedges, hedge_total = check_hedges(segments, minutes_text, pairs)
    lines += ["", "## 4. 推測の言い方の点検", "",
              f"推測の言い方の発言・項目 {hedge_total} 件のうち、議事録で言い切りになっている候補 {len(hedges)} 件。"
              "文字起こしを見て、本当に言い切りに変わっていれば推測の言い方に直す。", "",
              "| 時刻・欄 | 文字起こし（欄は本文の文） | 議事録 |", "|---|---|---|"]
    lines += [f"| {h['where']} | {h['said'].replace('|', '｜')} | {h['written'].replace('|', '｜')} |" for h in hedges]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    args.minutes.with_suffix(".check.json").write_text(json.dumps({
        "segments": len(segments),
        "gap_candidates": len(gaps),
        "unsupported_candidates": len(unsupported),
        "format_errors": sum(f[0] == "指摘" for f in found),
        "format_warnings": sum(f[0] == "警告" for f in found),
        "hedge_candidates": len(hedges),
        "hedge_matched": hedge_total,
        "threshold": COVERAGE_THRESHOLD,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{out}: 抜けの候補 {len(gaps)} 件 / 根拠のない語の候補 {len(unsupported)} 件 / "
          f"書式の指摘 {sum(f[0] == '指摘' for f in found)} 件・警告 {sum(f[0] == '警告' for f in found)} 件 / 言い切りの候補 {len(hedges)} 件")


if __name__ == "__main__":
    main()
