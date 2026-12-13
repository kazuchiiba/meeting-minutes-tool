"""議事録の根拠の結び付けと採点のテスト（GitHub Issue #45。テスト指示書 7章 T-B01〜T-B08）。

架空の文字起こし・議事録・用語集を一時フォルダに作って確かめる（実際の会議は使わない）。
"""

import hashlib
import json
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

import check_coverage
import check_evidence as ce
import setting

SEGMENTS = [
    {"id": 1, "start": 5.0, "end": 12.0, "text": "11月の受付件数は120件で前月より増えました", "speaker": "SPEAKER_00"},
    {"id": 2, "start": 13.0, "end": 14.0, "text": "はい"},
    {"id": 3, "start": 17.0, "end": 22.0, "text": "夜間受付は来月から当番制にしたいと思ってます"},
    {"id": 4, "start": 23.0, "end": 30.0, "text": "あとサポデスの体制はもっと強化します"},  # 誤変換例（サポデス → サポートデスク）
    {"id": 5, "start": 31.0, "end": 40.0, "text": "駐車場の利用規則の見直しについても議題に上がっています", "speaker": "SPEAKER_01"},  # 議事録にない発言
]

MINUTES = """# 受付業務の定例会

| 日時 | 2026年11月30日(月) 10:00-10:30 |
| 参加者 | 業務部：A、B(記) |

【会議要旨】
- 受付件数と夜間受付の体制を確認した。
【決定事項】
- 夜間受付は来月から当番制で行う(A)
【TODO】
- なし
【残論点】
- 特になし
【参考】
- 新しい研修制度の導入を検討している(B)
【会議内容】
## 受付件数/説明：11月の受付件数の共有
11月の受付件数は120件で、前月より増えた。(A)
[受付件数の集計表(仮)]
## 窓口/説明：サポートデスクの体制
### 補足
サポートデスクを強化する。(A)
  そうですね。(B)
※記 記録者の注記
> 本議事録は、テスト用に作成した。
"""


@pytest.fixture
def meeting(tmp_path, monkeypatch):
    """架空の会議：用語集・文字起こし・議事録 md。"""
    glossary = tmp_path / "用語集.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "用語"
    ws.append(["No", "正式表記", "読み", "文字起こしでの誤変換例", "説明", "状態"])
    ws.append([1, "サポートデスク", "", "サポデス", "", "確認済"])
    wb.create_sheet("人名").append(["No", "正式表記", "読み", "文字起こしでの誤変換例", "説明", "状態"])
    wb.save(glossary)
    monkeypatch.setattr(check_coverage, "GLOSSARY", glossary)
    monkeypatch.setattr(ce, "load", lambda: dict(setting.DEFAULTS))  # 手元の setting.xlsx の値に左右されない
    folder = tmp_path / "evidence_log"
    folder.mkdir()
    transcript = tmp_path / "会議.json"
    transcript.write_text(json.dumps(SEGMENTS, ensure_ascii=False), encoding="utf-8")
    minutes = folder / "会議_議事録.md"
    minutes.write_text(MINUTES, encoding="utf-8")
    return transcript, minutes


def links_by_line(summary: dict) -> dict[int, list[int]]:
    return {x["line"]: x["segments"] for x in summary["links"]}


def line_no(text: str) -> int:
    return next(n for n, s in enumerate(MINUTES.splitlines(), 1) if text in s)


def test_T_B01_対象の行だけを取り出す():
    rows = ce.minutes_lines(MINUTES)
    assert [r["text"] for r in rows] == [
        "受付件数と夜間受付の体制を確認した。",
        "夜間受付は来月から当番制で行う(A)",
        "新しい研修制度の導入を検討している(B)",
        "11月の受付件数は120件で、前月より増えた。(A)",
        "サポートデスクを強化する。(A)",
        "そうですね。(B)",
    ]
    sections = {r["text"][:6]: r["section"] for r in rows}
    assert sections["受付件数と夜"] == "【会議要旨】"
    assert sections["夜間受付は来"] == "【決定事項】"
    assert sections["11月の受付"] == "受付件数/説明：11月の受付件数の共有"
    assert sections["そうですね。"] == "窓口/説明：サポートデスクの体制"
    for r in rows:
        assert MINUTES.splitlines()[r["line"] - 1].strip().endswith(r["text"])


def test_T_B02_共通の語で結び付け_誤変換も直し_毎回同じ(meeting):
    transcript, minutes = meeting
    first = ce.run(transcript, minutes)
    by_line = links_by_line(first)
    assert by_line[line_no("夜間受付は来月から")] == [3]
    assert by_line[line_no("11月の受付件数は120件で、")] == [1]
    assert by_line[line_no("サポートデスクを強化")] == [4]  # 「サポデス」を直して結び付く
    assert by_line[line_no("新しい研修制度")] == []
    assert all(5 not in ls for ls in by_line.values())  # 関係のない発言は付かない
    assert ce.run(transcript, minutes)["links"] == first["links"]


def test_T_B02_誤変換を直さなければ結び付かない(meeting, monkeypatch):
    """上の発言4は、誤変換を直した語（サポートデスク）がないと共通の語が1つで基準に届かない。"""
    transcript, minutes = meeting
    monkeypatch.setattr(check_coverage, "GLOSSARY", transcript.parent / "ない.xlsx")
    assert links_by_line(ce.run(transcript, minutes))[line_no("サポートデスクを強化")] == []


def test_T_B02_上限の数を超えない(meeting):
    transcript, minutes = meeting
    many = [{"id": i, "start": float(i), "end": i + 1.0, "text": "夜間受付の当番制"} for i in range(1, 11)]
    transcript.write_text(json.dumps(many, ensure_ascii=False), encoding="utf-8")
    values = {**setting.DEFAULTS, "evidence_max_links": 3}
    summary = ce.run(transcript, minutes, values)
    assert links_by_line(summary)[line_no("夜間受付は来月から")] == [1, 2, 3]


def test_T_B03_点数を数える(meeting):
    transcript, minutes = meeting
    s = ce.run(transcript, minutes)
    # 拾うべき発言（内容語3語以上）：1・3・4・5。2「はい」は入らない。1・3・4 が結び付く
    assert s["target_segments"] == 4
    assert s["picked_segments"] == 3
    assert s["coverage"] == pytest.approx(3 / 4)
    assert s["missed_segments"] == [5]
    # 対象の行は内容語のある5行（「そうですね。」は内容語がないので数えない）。
    # 根拠のない行は、文字起こしにない研修制度の行と、2つの発言をまとめた会議要旨の行（どの発言とも共通語が1つだけ）
    assert s["lines"] == 5
    assert s["ungrounded_lines"] == [line_no("受付件数と夜間"), line_no("新しい研修制度")]
    assert s["ungrounded_ratio"] == pytest.approx(2 / 5)


def test_T_B04_議事録を書き換えず_結果を同じフォルダに出す(meeting):
    transcript, minutes = meeting
    before = hashlib.sha256(minutes.read_bytes()).hexdigest()
    ce.run(transcript, minutes)
    assert hashlib.sha256(minutes.read_bytes()).hexdigest() == before
    for suffix in (".evidence.md", ".evidence.json", ".evidence.xlsx"):
        assert minutes.with_suffix(suffix).exists()
    text = minutes.with_suffix(".evidence.md").read_text(encoding="utf-8")
    missed = text.split("## 1. 拾えていない発言")[1].split("## 2.")[0]
    assert "| 5 | 00:00:31 | SPEAKER_01 | 駐車場の利用規則" in missed
    ungrounded = text.split("## 2. 根拠の見つからない行")[1].split("## 3.")[0]
    assert "新しい研修制度" in ungrounded and "夜間受付は" not in ungrounded
    per_line = text.split("## 3. 行ごとの根拠")[1].split("## 4.")[0]
    assert "3（00:00:17）" in per_line and "1（00:00:05）" in per_line
    wb = load_workbook(minutes.with_suffix(".evidence.xlsx"))
    assert [c.value for c in wb[ce.LINK_SHEET][1]] == list(ce.LINK_HEADER)
    assert wb[ce.SEG_SHEET].max_row == len(SEGMENTS) + 1


def write_gold(xlsx: Path, gold: dict[str, object], memo: dict[str, str] | None = None) -> None:
    """「正解の根拠」列（とメモ）に、議事録の行の文で指定して書き込む。"""
    wb = load_workbook(xlsx)
    ws = wb[ce.LINK_SHEET]
    for row in ws.iter_rows(min_row=2):
        text = row[2].value
        for key, value in gold.items():
            if key in text:
                row[ce.GOLD_COL].value = value
        for key, value in (memo or {}).items():
            if key in text:
                row[ce.MEMO_COL].value = value
    wb.save(xlsx)


def test_T_B05_正解の書き込みを読み_問題を知らせる():
    known = set(range(1, 21))
    assert ce.parse_gold(None, known) == (None, [])
    assert ce.parse_gold("  ", known) == (None, [])
    assert ce.parse_gold("なし", known) == ([], [])
    assert ce.parse_gold(3, known) == ([3], [])
    assert ce.parse_gold("12-14、3, 5", known) == ([3, 5, 12, 13, 14], [])
    assert ce.parse_gold("7〜8", known) == ([7, 8], [])
    assert ce.parse_gold("12 - 14", known) == ([12, 13, 14], [])
    assert ce.parse_gold("14-12", known)[0] == [] and "逆" in ce.parse_gold("14-12", known)[1][0]
    nos, problems = ce.parse_gold("3、3、99、abc", known)
    assert nos == [3]
    assert any("重複" in p for p in problems)
    assert any("99" in p and "ない" in p for p in problems)
    assert any("abc" in p for p in problems)


def test_T_B05_正解の列は文字列の書式で_範囲が日付に変わらない(meeting):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    ws = load_workbook(minutes.with_suffix(".evidence.xlsx"))[ce.LINK_SHEET]
    assert all(ws.cell(r, c + 1).number_format == "@" for r in range(2, ws.max_row + 1) for c in (ce.GOLD_COL, ce.MEMO_COL))


def test_T_B05_問題のある書き込みは報告に出て比較に使わない(meeting):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    write_gold(minutes.with_suffix(".evidence.xlsx"), {"夜間受付は来月から": "3、99"})
    s = ce.run(transcript, minutes)
    assert s["gold_problems"] == 1
    assert s["compare"] is None
    text = minutes.with_suffix(".evidence.md").read_text(encoding="utf-8")
    assert f"| {line_no('夜間受付は来月から')} | 3、99 | 発言番号 99 は文字起こしにない |" in text


def test_T_B06_作り直しても正解とメモを引き継ぐ(meeting):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    xlsx = minutes.with_suffix(".evidence.xlsx")
    write_gold(xlsx, {"夜間受付は来月から": "3", "新しい研修制度": "なし"}, {"11月の受付": "確認済み"})
    minutes.write_text(MINUTES.replace("新しい研修制度の導入を検討している", "研修制度の見直しを検討している"), encoding="utf-8")
    ce.run(transcript, minutes)
    old = list((minutes.parent / "old").glob("*.evidence*.xlsx"))
    assert len(old) == 1
    rows = {r[2]: r for r in load_workbook(xlsx)[ce.LINK_SHEET].iter_rows(min_row=2, values_only=True)}
    assert rows["夜間受付は来月から当番制で行う(A)"][ce.GOLD_COL] == "3"
    assert rows["11月の受付件数は120件で、前月より増えた。(A)"][ce.MEMO_COL] == "確認済み"
    assert rows["研修制度の見直しを検討している(B)"][ce.GOLD_COL] is None
    text = minutes.with_suffix(".evidence.md").read_text(encoding="utf-8")
    lost = text.split("引き継げなかった正解")[1]
    assert "新しい研修制度の導入を検討している(B) | なし" in lost


def test_T_B06_同じ文の行が複数あっても取り違えず_メモだけの行も知らせる(meeting):
    transcript, minutes = meeting
    twice = MINUTES.replace("【会議内容】", "【会議内容】\n夜間受付は来月から当番制で行う(A)", 1)
    minutes.write_text(twice, encoding="utf-8")
    ce.run(transcript, minutes)
    xlsx = minutes.with_suffix(".evidence.xlsx")
    wb = load_workbook(xlsx)
    ws = wb[ce.LINK_SHEET]
    same = [r for r in ws.iter_rows(min_row=2) if r[2].value == "夜間受付は来月から当番制で行う(A)"]
    same[0][ce.GOLD_COL].value, same[1][ce.GOLD_COL].value = "3", "なし"
    for r in ws.iter_rows(min_row=2):
        if r[2].value.startswith("新しい研修制度"):
            r[ce.MEMO_COL].value = "メモだけ"
    wb.save(xlsx)
    minutes.write_text(twice.replace("新しい研修制度の導入", "研修制度の導入"), encoding="utf-8")
    ce.run(transcript, minutes)
    golds = [r[ce.GOLD_COL] for r in load_workbook(xlsx)[ce.LINK_SHEET].iter_rows(min_row=2, values_only=True)
             if r[2] == "夜間受付は来月から当番制で行う(A)"]
    assert golds == ["3", "なし"]
    lost = minutes.with_suffix(".evidence.md").read_text(encoding="utf-8").split("引き継げなかった正解")[1]
    assert "新しい研修制度の導入を検討している(B) |  | メモだけ" in lost


def test_T_B06_書き込みのない前回のファイルが開いていても止まる(meeting, monkeypatch):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    xlsx = minutes.with_suffix(".evidence.xlsx")
    before = xlsx.read_bytes()
    real_open = Path.open

    def locked(self, *args, **kwargs):
        if self == xlsx and args and "+" in args[0]:
            raise PermissionError("開いている")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", locked)
    with pytest.raises(SystemExit, match="閉じて"):
        ce.run(transcript, minutes)
    assert xlsx.read_bytes() == before


def test_T_B06_前回のファイルを移せなければ止まり_何も変えない(meeting, monkeypatch):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    xlsx = minutes.with_suffix(".evidence.xlsx")
    write_gold(xlsx, {"夜間受付は来月から": "3"})
    before = xlsx.read_bytes()
    report_before = minutes.with_suffix(".evidence.md").read_bytes()

    def locked(*_):
        raise PermissionError("開いている")

    monkeypatch.setattr(ce, "move_into", locked)
    with pytest.raises(SystemExit, match="閉じて"):
        ce.run(transcript, minutes)
    assert xlsx.read_bytes() == before
    assert minutes.with_suffix(".evidence.md").read_bytes() == report_before


def test_T_B07_一部の行の正解と比べる(meeting):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    # 自動：決定事項→[3]、研修制度→[]。正解：決定事項→3・1、研修制度→なし
    write_gold(minutes.with_suffix(".evidence.xlsx"), {"夜間受付は来月から": "3、1", "新しい研修制度": "なし"})
    c = ce.run(transcript, minutes)["compare"]
    assert c["gold_lines"] == 2
    assert c["recall"] == pytest.approx(1 / 2)  # 正解の組 (決定,3)(決定,1) のうち自動にあるのは1つ
    assert c["precision"] == pytest.approx(1.0)  # 自動の組 (決定,3) は正解にある
    assert c["grounded_agree"] == 2
    assert c["gold_coverage"] is None  # 全部の行には書いていない


def test_T_B07_全部の行に正解があれば正解で数えた拾えている割合を出す(meeting):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    write_gold(minutes.with_suffix(".evidence.xlsx"), {
        "受付件数と夜間": "1、3", "夜間受付は来月から": "3", "新しい研修制度": "なし",
        "11月の受付件数は120件で、": "1", "サポートデスクを強化": "4、5",
    })
    c = ce.run(transcript, minutes)["compare"]
    assert c["gold_lines"] == 5
    # 正解の組は6つ（要旨2・決定1・11月1・サポート2）。自動の組は3つ（決定3・11月1・サポート4）で、すべて正解にある
    assert c["recall"] == pytest.approx(3 / 6)
    assert c["precision"] == pytest.approx(1.0)
    assert c["grounded_agree"] == 4  # 要旨の行だけ、正解は根拠あり・自動は根拠なし
    assert c["gold_coverage"] == pytest.approx(4 / 4)  # 拾うべき発言 1・3・4・5 がすべて正解に入っている


def write_setting(path: Path, rows: list[tuple]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "自己点検"
    ws.append(["キー", "項目", "設定値", "既定値", "入力できる値", "説明"])
    for key, value in rows:
        ws.append([key, "", value, "", "", ""])
    wb.save(path)


KEYS = ce.KEYS


def test_T_B08_配布する設定と既定値(tmp_path):
    defaults = {k: setting.DEFAULTS[k] for k in KEYS}
    assert ce.settings(setting.load(setting.ROOT / "setting" / "setting.xlsx")) == defaults
    assert ce.settings(setting.load(tmp_path / "ない.xlsx")) == defaults
    no_sheet = Workbook()
    no_sheet.active.title = "文字起こし"
    no_sheet.active.append(["キー", "項目", "設定値", "既定値", "入力できる値", "説明"])
    no_sheet.save(tmp_path / "シートなし.xlsx")
    assert ce.settings(setting.load(tmp_path / "シートなし.xlsx")) == defaults
    write_setting(tmp_path / "空欄.xlsx", [(k, None) for k in KEYS])
    assert ce.settings(setting.load(tmp_path / "空欄.xlsx")) == defaults
    write_setting(tmp_path / "変更.xlsx", [("evidence_min_shared", 3), ("evidence_min_ratio", "0.7")])
    assert ce.settings(setting.load(tmp_path / "変更.xlsx"))["evidence_min_shared"] == 3
    assert ce.settings(setting.load(tmp_path / "変更.xlsx"))["evidence_min_ratio"] == pytest.approx(0.7)


@pytest.mark.parametrize("key,value", [
    ("evidence_min_shared", 0), ("evidence_min_shared", 2.5), ("evidence_min_ratio", 1.5),
    ("evidence_max_links", 21), ("evidence_target_min_tokens", "多い"),
])
def test_T_B08_範囲の外なら理由を示して止まる(tmp_path, key, value):
    write_setting(tmp_path / "s.xlsx", [(key, value)])
    lo, hi = setting.RANGES[key]
    with pytest.raises(SystemExit, match=rf"{key} は {lo:g}〜{hi:g}"):
        ce.settings(setting.load(tmp_path / "s.xlsx"))


def test_T_B08_配布する設定の既定値の列がコードと同じ():
    wb = load_workbook(setting.ROOT / "setting" / "setting.xlsx", read_only=True)
    ws = wb["自己点検"]
    header = [c.value for c in next(ws.iter_rows(max_row=1))]
    rows = {r[header.index("キー")]: r for r in ws.iter_rows(min_row=2, values_only=True) if r[0]}
    for key in KEYS:
        assert rows[key][header.index("既定値")] == setting.DEFAULTS[key]
        lo, hi = setting.RANGES[key]
        assert rows[key][header.index("入力できる値")] == f"{lo:g}〜{hi:g}"
    wb.close()


def test_T_B09_レビューに渡すのは2章まで(meeting):
    transcript, minutes = meeting
    ce.run(transcript, minutes)
    part = ce.review_part(minutes.with_suffix(".evidence.md").read_text(encoding="utf-8"))
    assert "## 1. 拾えていない発言" in part and "## 2. 根拠の見つからない行" in part
    assert ce.PER_LINE not in part and "## 4." not in part
