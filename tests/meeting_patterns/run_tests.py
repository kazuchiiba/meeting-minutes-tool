"""会議パターン対応の自動テスト（docs/design/会議パターン対応_テスト項目.md の「自動」の項目）。

使い方（プロジェクトルートで）:
    .venv/Scripts/python tests/meeting_patterns/run_tests.py --stage 1     # 第1段
    .venv/Scripts/python tests/meeting_patterns/run_tests.py --stage 2     # 第2段
    .venv/Scripts/python tests/meeting_patterns/run_tests.py               # 全部
出力:
    画面に項目ごとの結果、logs/test_reports/<YYYYMMDD-HHMM>_自動テスト_<段>.json と .md
    （input/ の録音は読むだけで変えない。Word などの生成物は一時フォルダに作る）

テスト用データ（fixtures/）には実名・社名を使わない。input/ の録音は、開始日時の記録の有無で自動で選ぶ（ファイル名をコードに書かない）。
"""

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIX = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT / "src"))

import check_coverage  # noqa: E402
import make_docx  # noqa: E402
import meeting_info  # noqa: E402
import patterns  # noqa: E402
import setting  # noqa: E402
import split_transcript  # noqa: E402
from docx import Document  # noqa: E402

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
RESULTS: list[dict] = []
TMP = Path(tempfile.mkdtemp(prefix="meeting_patterns_"))


def item(tid: str, stage: int):
    def deco(fn):
        fn.tid, fn.stage = tid, stage
        TESTS.append(fn)
        return fn

    return deco


TESTS = []


class Skip(Exception):
    pass


def info_file(text: str, name: str = "x") -> Path:
    p = TMP / f"{name}.会議情報.txt"
    p.write_text(text, encoding="utf-8")
    return p


def build(md: Path | str, name: str = "out") -> Path:
    if isinstance(md, str):
        p = TMP / f"{name}.md"
        p.write_text(md, encoding="utf-8")
        md = p
    out = TMP / f"{name}_{len(list(TMP.glob('*.docx')))}.docx"
    with redirect_stdout(io.StringIO()):
        return make_docx.build(md, make_docx.TEMPLATE, out)


def body_items(docx: Path) -> list[tuple[str, str]]:
    """本文の並び：[("tbl", 表の1行目) / ("p", 文字) / ("break", "") / ("pbb", 文字)（段落の前で改ページ）]。"""
    d = Document(str(docx))
    out = []
    tables = iter(d.tables)
    for el in d.element.body:
        tag = el.tag.split("}")[1]
        if tag == "tbl":
            out.append(("tbl", next(tables).rows[0].cells[0].text))
        elif tag == "p":
            text = "".join(t.text or "" for t in el.iter(f"{W}t"))
            if el.find(f"{W}pPr/{W}pageBreakBefore") is not None:
                out.append(("pbb", text))
            else:
                out.append(("p", text))
            if any(b.get(f"{W}type") == "page" for b in el.iter(f"{W}br")):
                out.append(("break", ""))
    return out


def run_cli(*args: str) -> str:
    r = subprocess.run([sys.executable, "-X", "utf8", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return r.stdout + r.stderr


def recordings() -> tuple[Path | None, Path | None]:
    """input/ の録音から、開始日時が記録されているもの・いないものを1つずつ選ぶ。"""
    with_time = without = None
    for f in sorted((ROOT / "input").glob("*.m4a")):
        r = meeting_info.recording_time(f)
        if r and not with_time:
            with_time = f
        if not r and not without and meeting_info.audio_seconds(f):
            without = f
    return with_time, without


# ---------------------------------------------------------------- 第1段


@item("T-P01", 1)
def t_p01():
    expected = {"A": "定例会型", "B": "議題討議型", "C": "レビュー・壁打ち型", "D": "ヒアリング型", "E": "説明・レクチャー型",
                "F": "1on1・相談型", "G": "報告会議型", "汎用": "汎用"}
    assert patterns.PATTERNS == expected, patterns.PATTERNS
    return "汎用・A〜G の8つ。名前は表 P-1 と一致"


@item("T-P03", 1)
def t_p03():
    raise Skip("指示の解釈と会議情報ファイルへの書き込みは Claude がスキルの手順0で行う（Agent の項目 T-P02・P05 で確認）")


@item("T-P04", 1)
def t_p04():
    p = info_file("会議名: x\n会議の種類: \n話者分離: \n")
    codes = patterns.parse_list(meeting_info.parse(p.read_text(encoding="utf-8"))["会議の種類"])
    assert codes == ["汎用"], codes
    src = (ROOT / "src" / "meeting_info.py").read_text(encoding="utf-8")
    assert "AI が冒頭のやり取りから判断" not in src
    rules = (ROOT / ".claude/skills/minutes/references/writing-rules.md").read_text(encoding="utf-8")
    assert "冒頭のやり取りから判断" not in rules
    return "空欄は汎用。ひな形・書き方のルールから「AI が判断」の記述がなくなっている"


@item("T-P06", 1)
def t_p06():
    raise Skip("欄への書き込みは Claude がスキルの手順0で行う（Agent の項目で確認）。欄の読み取りは T-P04・P07・P08")


@item("T-P07", 1)
def t_p07():
    got = {old: patterns.normalize(old) for old in ("チェックイン", "ヒアリング", "その他")}
    assert got == {"チェックイン": "A", "ヒアリング": "D", "その他": "汎用"}, got
    out = run_cli("src/make_docx.py", str(FIX / "legacy.md"), "--type", "チェックイン", "--out", str(TMP / "legacy.docx"))
    assert "会議1：A 定例会型" in out and "Traceback" not in out, out
    return "旧名は A・D・汎用。旧名の --type と旧形式の md で Word ができる"


@item("T-P08", 1)
def t_p08():
    res = {}
    for value, want in (("F、A", ["F 1on1・相談型", "A 定例会型"]), ("A", ["A 定例会型", "A 定例会型"]), ("", ["汎用", "汎用"])):
        out = run_cli("src/make_docx.py", str(FIX / "ok_multi.md"), "--type", value, "--out", str(TMP / f"multi_{len(res)}.docx"))
        got = re.findall(r"会議\d：(\S+ ?\S*?)　", out)
        got = [g.strip() for g in got]
        assert got == want, (value, got, out)
        res[value or "空欄"] = got
    return f"表示：{res}"


@item("T-P09", 1)
def t_p09():
    rec, _ = recordings()
    if not rec:
        raise Skip("input/ に録音がない")
    with_rec = setting.estimate(1800, True)
    no_rec = setting.estimate(1800, True, dict(setting.DEFAULT_RATIOS))
    for est in (with_rec, no_rec):
        assert [s for s, _ in est][:2] == ["① 文字起こし", "② 話者分離"] and all(m > 0 for _, m in est), est
    without = [s for s, _ in setting.estimate(1800, False)]
    assert "② 話者分離" not in without and "区間検出（pyannote）" in without
    info = info_file("会議名: x\n会議の種類: \n話者分離: \n", "est")
    audio = TMP / "est.m4a"
    shutil.copyfile(rec, audio)
    out = run_cli("src/run_pipeline.py", str(audio), "--estimate")
    rows = [l for l in out.splitlines() if "合計 約" in l]
    assert len(rows) == 8, out
    b = next(l for l in rows if "B 議題討議型" in l)
    a = next(l for l in rows if "A 定例会型" in l)
    assert "②" in b and "②" not in a, (a, b)
    info.unlink()
    return f"全8パターンを表示。B は②を含む。記録あり・なし（既定の倍率）とも工程ごとの見込みが出る：{b.strip()[:60]}…"


@item("T-S01", 1)
def t_s01():
    values = dict(setting.DEFAULTS)
    bad = []
    for field in ("する", "しない", ""):
        for pat in ("B", "D", "A", "F", "汎用", "F、B"):
            p = info_file(f"会議名: x\n会議の種類: {pat}\n話者分離: {field}\n", "s01")
            got, _ = setting.diarize_enabled(p, values)
            want = (field == "する") if field else (pat in ("B", "D", "F、B") or values["diar_enabled"] == "する")
            if got != want:
                bad.append((field, pat, got))
    assert not bad, bad
    return "欄＞パターン（B・D）＞setting.xlsx の順。複数の会議のどれかが B なら「する」"


@item("T-S02", 1)
def t_s02():
    audio, vtt = TMP / "s02.m4a", TMP / "s02.vtt"
    audio.write_bytes(b"")
    vtt.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<v 山田>テスト</v>\n", encoding="utf-8")
    info_file("会議名: x\n会議の種類: D\n話者分離: \n", "s02")
    out = run_cli("src/run_pipeline.py", str(audio), "--estimate")
    assert "テキスト＋音声" in out and "話者分離（pyannote）：する" not in out, out
    return "同じ名前の .vtt があればテキスト＋音声になり、D でも②を行わない"


@item("T-F01", 1)
def t_f01():
    seq = [t for k, t in body_items(build(FIX / "ok_single.md", "f01")) if k in ("tbl", "p", "pbb") and t.startswith(("【", "受付業務"))]
    want = ["受付業務の定例会", "【会議要旨】", "【決定事項】", "【TODO】", "【残論点】", "【参考】", "【会議内容】", "【AI作成メモ】"]
    assert seq == want, seq
    return "表 → 要旨・決定事項・TODO・残論点・参考 → 会議内容 → AI作成メモ"


@item("T-F02", 1)
def t_f02():
    items = body_items(build(FIX / "ok_single.md", "f02"))
    assert ("pbb", "【会議内容】") in items, items
    return "【会議内容】の段落に「段落の前で改ページ」が付いている"


@item("T-F03", 1)
def t_f03():
    found = check_coverage.check_format((FIX / "long_page1.md").read_text(encoding="utf-8"))
    assert any(f[0] == "目安" and f[1] == "1ページ目" for f in found), found
    md = (FIX / "long_page1.md").read_text(encoding="utf-8")
    texts = [t for k, t in body_items(build(FIX / "long_page1.md", "f03")) if k == "p"]
    n_md = len(re.findall(r"^- ", md.split("【会議内容】")[0], flags=re.M))
    n_doc = sum(1 for t in texts if any(t == l[2:] for l in md.splitlines() if l.startswith("- ")))
    assert n_md == n_doc, (n_md, n_doc)
    return f"1ページ目の行数の目安を超えたことが出る。欄の {n_md} 項目は Word に全部ある"


@item("T-F04", 1)
def t_f04():
    audio = TMP / "20261130_受付.m4a"
    p = info_file("会議名: 20261130_受付\n", "20261130_受付")
    out1 = run_cli("src/meeting_info.py", "show", str(audio))
    p.write_text("会議名: 受付業務の定例会\n", encoding="utf-8")
    out2 = run_cli("src/meeting_info.py", "show", str(audio))
    assert "既定のまま（【会議要旨】から付ける）" in out1 and "記録者が付けた会議名を使う" in out2, (out1, out2)
    return "既定のままなら要旨から、書き換えていればその名前（show の表示）"


@item("T-F05", 1)
def t_f05():
    from datetime import date

    got = meeting_info.format_day(date(2026, 11, 30)) + " 10:00-10:30"
    assert got == "2026年11月30日(月) 10:00-10:30", got
    rules = (ROOT / ".claude/skills/minutes/references/writing-rules.md").read_text(encoding="utf-8")
    assert "時刻不明（録音" not in rules
    return f"{got}（曜日は日付から。書き方のルールの例から録音時間がなくなっている）"


@item("T-F06", 1)
def t_f06():
    rec, _ = recordings()
    if not rec:
        raise Skip("開始日時が記録された録音が input/ にない")
    got = meeting_info.default_datetime(rec)
    start, sec = meeting_info.recording_time(rec)
    assert re.fullmatch(r"\d{4}年\d{2}月\d{2}日\(.\) \d{2}:\d{2}-\d{2}:\d{2}\(仮\)", got), got
    assert got.split(" ")[1].startswith(f"{start:%H:%M}") and start.utcoffset().total_seconds() == 9 * 3600
    return f"日本時間の開始＋長さ、末尾 (仮)：{got}"


@item("T-F07", 1)
def t_f07():
    _, rec = recordings()
    if not rec:
        raise Skip("開始日時が記録されていない録音が input/ にない")
    got = meeting_info.default_datetime(rec)
    assert got.endswith("XX:XX-XX:XX"), got
    return f"記録のない録音：{got}"


@item("T-F08", 1)
def t_f08():
    files = sorted((ROOT / "input").glob("*.m4a"))
    if not files:
        raise Skip("input/ に録音がない")
    worst = 0.0
    for f in files:
        t = time.time()
        meeting_info.default_datetime(f)
        worst = max(worst, time.time() - t)
    assert worst < 1.0, worst
    return f"{len(files)} 本で最大 {worst:.3f} 秒"


@item("T-F09", 1)
def t_f09():
    src = (ROOT / "src" / "make_docx.py").read_text(encoding="utf-8")
    assert "template_checkin" not in src.split('TEMPLATE = ')[1].split("\n")[0]
    for t in list(patterns.PATTERNS) + list(patterns.LEGACY):
        out = run_cli("src/make_docx.py", str(FIX / "ok_single.md"), "--type", t, "--out", str(TMP / f"f09_{len(t)}_{abs(hash(t))}.docx"))
        assert "Traceback" not in out, (t, out)
    d = Document(str(build(FIX / "ok_single.md", "f09")))
    footer = "".join(el.text or "" for s in d.sections for el in s.footer._element.iter(f"{W}instrText"))
    assert "NUMPAGES" in footer, footer
    return "全パターン・旧名で同じテンプレート（template_hearing）。フッターの総ページ数は NUMPAGES（自動）"


def fmt_found(md: str) -> list:
    return check_coverage.check_format((FIX / md).read_text(encoding="utf-8"))


@item("T-W03", 1)
def t_w03():
    ng = [f for f in fmt_found("ng_format.md") if f[1] == "TODO"]
    ok = [f for f in fmt_found("ok_single.md") if f[1] == "TODO"]
    assert ng and not ok, (ng, ok)
    return "担当・期限のない TODO を指摘。見本では0件（動詞で終わるかは Agent の項目で確認）"


@item("T-W05", 1)
def t_w05():
    ng = fmt_found("ng_format.md")
    assert any(f[0] == "警告" and "コメント" in f[2] for f in ng), ng
    ok = fmt_found("ok_single.md")
    assert not any("【参考】" in f[2] for f in ok), ok
    return "コメント→【参考】の漏れは「警告」。【参考】の (氏名) 抜けは指摘"


@item("T-W07", 1)
def t_w07():
    ng = fmt_found("ng_format.md")
    assert any("【推定】が残っている" in f[2] for f in ng), ng
    return "欄に残った【推定：「…」】を指摘"


@item("T-H01", 1)
def t_h01():
    ng = fmt_found("ng_format.md")
    kinds = {f[2][:12] for f in ng if f[1] == "見出し"}
    assert any("？" in f[2] for f in ng if f[1] == "見出し"), ng
    assert any("さんの" in f[2] for f in ng if f[1] == "見出し"), ng
    assert any("形でない" in f[2] for f in ng if f[1] == "見出し"), ng
    assert not [f for f in fmt_found("ok_single.md") if f[1] == "見出し"]
    return f"形式違い・「？」・「〇〇さんの報告」を指摘（{len(kinds)}種類）。見本では0件"


@item("T-H04", 1)
def t_h04():
    ng = fmt_found("ng_format.md")
    assert any(f[0] == "指摘" and "依頼" in f[2] for f in ng) and any(f[0] == "指摘" and "論点" in f[2] for f in ng), ng
    return "依頼→【TODO】・論点→【残論点】の漏れを指摘"


@item("T-C03", 1)
def t_c03():
    assert make_docx.IMAGE.fullmatch("[受付フロー図(仮)]") and make_docx.IMAGE.fullmatch("[(旧形式の画像)]")
    rules = (ROOT / ".claude/skills/minutes/references/writing-rules.md").read_text(encoding="utf-8")
    assert "[(画像内容名)]" not in rules and "[画像内容名(仮)]" in rules
    items = body_items(build(FIX / "ok_single.md", "c03"))
    assert ("p", "[受付件数の集計表(仮)]") in items
    return "書き方のルールは [画像内容名(仮)]。Word では箇条書きにしない枠になる（旧形式も読める）"


@item("T-G02", 1)
def t_g02():
    words, reason = setting.whisper_hotwords(None)
    assert words is None and "渡さない" in reason, (words, reason)
    p = info_file("会議名: x\n参加者: 山田\nWhisperに用語集を渡す: 渡す\n", "g02")
    words2, reason2 = setting.whisper_hotwords(p)
    assert words2 and "山田" in words2, (words2, reason2)
    return f"既定は渡さない（{reason}）。欄で「渡す」にすると渡す"


@item("T-K01", 1)
def t_k01():
    ok = [f for f in fmt_found("ok_single.md") if f[0] == "指摘"]
    assert not ok, ok
    ng = fmt_found("ng_format.md")
    need = {"見出し": "見出しの形式", "依頼": "依頼の漏れ", "論点": "論点の漏れ", "TODO": "TODO の担当なし", "【推定】": "欄の推定表記",
            "字": "字数超え"}
    text = " ".join(f"{f[1]} {f[2]}" for f in ng)
    missing = [v for k, v in need.items() if k not in text]
    assert not missing, missing
    # 根拠のない数値：文字起こしにない「350」を見つける（ok では 120・30 は文字起こしにあるので出ない）
    out_dir = TMP / "k01"
    out_dir.mkdir(exist_ok=True)
    for name in ("ok_single", "ng_format"):
        shutil.copyfile(FIX / f"{name}.md", out_dir / f"{name}.md")
        run_cli("src/check_coverage.py", str(FIX / f"{name}.json"), str(out_dir / f"{name}.md"))
    ng_check = (out_dir / "ng_format.check.md").read_text(encoding="utf-8")
    ok_check = (out_dir / "ok_single.check.md").read_text(encoding="utf-8")
    assert "| 350 |" in ng_check, ng_check
    num_rows = re.findall(r"^\| (\d[\d,.]*) \|", ok_check.split("## 2.")[1].split("## 3.")[0], flags=re.M)
    assert not num_rows, num_rows
    assert "## 3. 書式の点検" in ok_check and json.loads((out_dir / "ok_single.check.json").read_text(encoding="utf-8"))["format_errors"] == 0
    return "見本は指摘0件。不合格の md で仕込んだ違反（見出し・依頼・論点・TODO・推定・字数・数値 350）を全部見つけた"


@item("T-W21", 1)
def t_w21():
    skill = ROOT / ".claude" / "skills" / "minutes"
    rules = (skill / "references" / "writing-rules.md").read_text(encoding="utf-8")
    section = rules.split("### 1.1 推測の言い方")[1].split("\n## ")[0]
    for word in ("かもしれない", "と思う", "多分", "足さない", "【決定事項】", "〜したいと思います"):
        assert word in section, word
    writing = (skill / "SKILL.md").read_text(encoding="utf-8").split("### 4. ④")[1].split("### 5. ⑤")[0]
    assert "writing-rules 1.1" in writing
    return "writing-rules 1.1 にルール・例・足さない場合があり、SKILL.md の④から指示している"


HEDGED_TALK = [
    "棚卸しの集計作業は多分来月には終わると思います",
    "配送ルートの変更を優先した方がいいかもしれないです",
    "在庫システムの不具合は設定の問題なのかなって気がしてて",
    "梱包資材の在庫は倉庫の奥に残ってるはずです",
    "送り状の印字ズレは用紙の問題なんだろうね",
    "返品窓口の移転は多分来月だって思います",
    "検品手順の見直しを今週進めたいと思います",  # ここから下は候補に出ないもの（意思・丁寧な言い回し・つなぎ）
    "点検報告書の様式を共有させていただければと思います",
    "なんだろう、返品伝票の枚数が増えました",
    "駐車場の白線は多分もう消えかかってると思います",  # 議事録に対応する文がない
]
KEPT_LINES = [
    "棚卸しの集計作業は、多分来月には終わると思う。(山田)",
    "配送ルートの変更を優先した方がよいかもしれない。(佐藤)",
    "在庫システムの不具合は、設定の問題ではないかという気がする。(鈴木)",
    "梱包資材の在庫は、倉庫の奥に残っているはずである。(鈴木)",
    "送り状の印字ズレは、用紙の問題だろう。(佐藤)",
    "返品窓口の移転は、多分来月だと思う。(山田)",
]
LOST_LINES = [
    "棚卸しの集計作業は来月には終わる。(山田)",
    "配送ルートの変更を優先する。(佐藤)",
    "在庫システムの不具合は設定の問題である。(鈴木)",
    "梱包資材の在庫は倉庫の奥に残っている。(鈴木)",
    "送り状の印字ズレは用紙の問題である。(佐藤)",
    "返品窓口の移転は来月である。(山田)",
]
PLAIN_LINES = ["検品手順の見直しを今週進めたいと思う。(山田)", "点検報告書の様式を共有する。(佐藤)", "返品伝票の枚数が増えた。(佐藤)"]


@item("T-K05", 1)
def t_k05():
    out_dir = TMP / "k05"
    out_dir.mkdir(exist_ok=True)
    talk = out_dir / "talk.json"
    talk.write_text(json.dumps([{"id": i, "start": i * 10.0, "end": i * 10.0 + 8, "text": t} for i, t in enumerate(HEDGED_TALK)],
                               ensure_ascii=False), encoding="utf-8")

    def candidates(name: str, lines: list[str], decision: str) -> list[list[str]]:
        md = out_dir / f"{name}.md"
        md.write_text("\n".join(["# 倉庫の定例会", "【決定事項】", f"- {decision}", "【会議内容】", "## 倉庫/説明：倉庫の状況", *lines, *PLAIN_LINES]) + "\n",
                      encoding="utf-8")
        run_cli("src/check_coverage.py", str(talk), str(md))
        rows = re.findall(r"^\| (.+?) \| (.+?) \| (.+?) \|$", md.with_suffix(".check.md").read_text(encoding="utf-8").split("## 4.")[1], flags=re.M)[1:]
        assert json.loads(md.with_suffix(".check.json").read_text(encoding="utf-8"))["hedge_candidates"] == len(rows), rows
        return rows

    kept = candidates("kept", KEPT_LINES, "検品手順の見直しを今週進める(山田)")
    assert not kept, kept
    lost = candidates("lost", LOST_LINES, "検品手順の見直しを今週進める(山田)")
    assert [r[1] for r in lost] == HEDGED_TALK[:len(LOST_LINES)], lost
    field = candidates("field", KEPT_LINES, "配送ルートの変更を優先する(佐藤)")
    assert [r[0] for r in field] == ["【決定事項】"], field
    # 欄は同じ会議の本文とだけ比べる。「※記」の注記は本文として比べない
    other = candidates("other", [*KEPT_LINES, "※記：配送ルートの変更を優先する。", "# 別の会議", "【決定事項】", "- 配送ルートの変更を優先する(佐藤)", "【会議内容】",
                                 "配送ルートの費用を確認した。(佐藤)"], "検品手順の見直しを今週進める(山田)")
    assert not other, other
    return "言い切りに変えた本文6件・欄1件をすべて候補に出す。残した md と、意思・丁寧・つなぎ・対応する文のない発言は0件"


@item("T-X01", 1)
def t_x01():
    mds = sorted((ROOT / "output_MeetingMinutes").glob("*/evidence_log/*_議事録.md"))
    if not mds:
        raise Skip("output_MeetingMinutes に既存の md がない")
    for i, md in enumerate(mds):
        out = TMP / f"x01_{i}.docx"
        with redirect_stdout(io.StringIO()):
            make_docx.build(md, make_docx.TEMPLATE, out)
        check_coverage.check_format(md.read_text(encoding="utf-8"))
    return f"既存の md {len(mds)} 件で Word の作成と書式の点検がエラーにならない"


# ---------------------------------------------------------------- 第2段


@item("T-F11", 2)
def t_f11():
    items = body_items(build(FIX / "ok_multi.md", "f11"))
    tables = [t for k, t in items if k == "tbl"]
    assert tables == ["新しい受付手順の相談", "月次の定例会"], tables
    assert sum(1 for k, t in items if k == "pbb" and t == "【会議内容】") == 2, items
    i_tbl2 = next(i for i, (k, _) in enumerate(items) if k == "tbl" and _ == "月次の定例会")
    assert items[i_tbl2 - 1][0] == "break", items[i_tbl2 - 2: i_tbl2 + 1]
    notes = [i for i, (k, t) in enumerate(items) if t == "【AI作成メモ】"]
    assert len(notes) == 1 and notes[0] > i_tbl2
    return "表〜【会議内容】が2組。会議の間と各【会議内容】の前で改ページ。【AI作成メモ】は最後に1つ"


@item("T-L01", 2)
def t_l01():
    long = [f"[{h:02}:{m:02}:{s:02}] SPEAKER_00: " + "受付の件数について説明します。" * 10
            for h in range(3) for m in range(60) for s in (0, 30)]
    silent = [f"[{h:02}:{m:02}:00] SPEAKER_00: はい" for h in range(5) for m in range(0, 60, 10)]  # 5時間・文字は少ない
    total = sum(map(len, long))
    cuts = split_transcript.plan(long, 20000)
    assert total > 20000 and cuts and all(sum(map(len, long[a:b])) <= 20000 * 1.2 for a, b in zip([0, *cuts], [*cuts, len(long)]))
    assert split_transcript.plan(silent, 20000) == [] and split_transcript.plan(long[:100], 20000) == []
    # CLI：一時フォルダに出す
    import paths

    saved = paths.TRANSCRIPTS
    paths.TRANSCRIPTS = TMP / "transcripts"
    try:
        stem = paths.transcript_stem("long")
        Path(f"{stem}.speakers.txt").write_text("\n".join(long), encoding="utf-8")
        sys.argv = ["split_transcript.py", "long"]
        buf = io.StringIO()
        with redirect_stdout(buf):
            split_transcript.main()
        parts = sorted((stem.parent / "split").glob("long.part*.txt"))
        assert len(parts) == len(cuts) + 1 and split_transcript.OVERLAP_MARK in parts[1].read_text(encoding="utf-8")
    finally:
        paths.TRANSCRIPTS = saved
    return f"{total:,}字 → {len(cuts) + 1} 区間（重なりの印あり）。無音が長いだけ（5時間・{sum(map(len, silent))}字）は分けない"


@item("T-L03", 2)
def t_l03():
    raise Skip("実際の会議で分割した場合としない場合を処理したときに記録する（会議は記録者と決める）")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", default="全体", help="1 / 2 / 全体（「第1段」なども可）")
    args = parser.parse_args()
    stage = re.sub(r"\D", "", args.stage)
    tests = [t for t in TESTS if not stage or str(t.stage) == stage]
    for t in tests:
        try:
            note, result = t(), "合格"
        except Skip as e:
            note, result = str(e), "対象外"
        except AssertionError as e:
            note, result = f"AssertionError: {str(e)[:400]}", "不合格"
        except Exception as e:  # noqa: BLE001
            note, result = f"{type(e).__name__}: {str(e)[:400]}", "不合格"
        RESULTS.append({"id": t.tid, "stage": t.stage, "result": result, "note": note})
        print(f"{t.tid:6} {result:4} {note}")
    counts = {k: sum(r["result"] == k for r in RESULTS) for k in ("合格", "不合格", "対象外")}
    print(f"合格 {counts['合格']} / 不合格 {counts['不合格']} / 対象外 {counts['対象外']}（一時フォルダ {TMP}）")
    out = ROOT / "logs" / "test_reports"
    out.mkdir(parents=True, exist_ok=True)
    label = f"第{stage}段" if stage else "全体"
    base = out / f"{datetime.now():%Y%m%d-%H%M}_自動テスト_{label}"
    Path(f"{base}.json").write_text(json.dumps({"counts": counts, "results": RESULTS}, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# 自動テスト：会議パターン対応 {label}", "", f"- 日時：{datetime.now():%Y/%m/%d %H:%M}",
          f"- 合格 {counts['合格']} / 不合格 {counts['不合格']} / 対象外 {counts['対象外']}", "", "| ID | 段 | 結果 | 内容 |", "|---|---|---|---|"]
    md += [f"| {r['id']} | {r['stage']} | {r['result']} | {r['note'].replace('|', '｜')} |" for r in RESULTS]
    Path(f"{base}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"結果：{base}.md")
    sys.exit(1 if counts["不合格"] else 0)


if __name__ == "__main__":
    main()
