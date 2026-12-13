"""処理の設定のテスト（テスト指示書 T-V01〜T-V09。GitHub Issue #37）。

設定を変えて確かめる項目は、一時フォルダに作った setting.xlsx を使い、リポジトリの setting/setting.xlsx は変えない。
T-V06・T-V07 は「設定値の直書き」の検査。新しい定数で不合格になったら、setting.xlsx に移すか、
残す理由を書いて FIXED に足す（仕様書「処理の設定」）。
"""

import ast
import re
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

import paths
import setting

ROOT = Path(__file__).resolve().parents[1]
HEADER = ["キー", "項目", "設定値", "既定値", "入力できる値", "説明"]

# 表 V-1（要件定義書 6章）：設定に移した値と、今までコードに書いていた値
TABLE_V1 = {
    "whisper_model": "large-v3-turbo", "whisper_device": "cpu", "whisper_compute_type": "int8", "whisper_beam_size": 5,
    "gap_merge_sec": 1.0, "gap_min_span_sec": 3.0, "gap_max_coverage": 0.2, "gap_pad_sec": 0.5,
    "gap_sparse_min_sec": 10.0, "gap_sparse_max_cps": 1.5, "gap_chunk_sec": 25.0,
    "section_writer_model": "opus", "split_overlap_sec": 60, "split_window": 0.15, "glossary_frequent_min": 3,
    "coverage_threshold": 0.5, "coverage_min_tokens": 2,
}

# 固定値の一覧（REQ-V06）：コードに残す定数と、残す理由
FIXED = {
    "audio_io.SAMPLE_RATE": "Whisper・pyannote が受け取る音声の形式（16kHz）",
    "check_coverage.HEADING_MAX": "要件（REQ-H04）で決めた見出しの字数",
    "check_coverage.TOPIC_MAX": "要件（REQ-H05）で決めた話題の字数",
    "check_coverage.ITEM_MAX": "要件（REQ-W06）で決めた欄の1項目の字数",
    "check_coverage.SUMMARY_MAX": "要件（REQ-W01）で決めた会議要旨の字数",
    "check_coverage.PAGE_LINES": "Word のテンプレート（A4 縦）の1ページの行数",
    "check_coverage.LINE_CHARS": "Word のテンプレートの本文の幅",
    "detect_speech.SEGMENTATION": "区間検出のモデル名（モデルの決まり）",
    "detect_speech.PARAMS": "区間検出のモデル（segmentation-3.0）の推奨値",
    "diarize.PIPELINES": "話者分離のモデルごとの呼び出し名。どれを使うかは setting.xlsx の diar_model で選ぶ（GitHub Issue #31）",
    "diar_timing.DEFAULT_STEP": "pyannote 本来の既定値（実際の値は setting.xlsx の diar_shift_sec から渡す）",
    "diar_timing.DEFAULT_MIN_CLUSTER_SIZE": "pyannote 本来の既定値（実際の値は setting.xlsx の diar_min_cluster_size から渡す）",
    "meeting_info.JST": "日本の時差",
    "run_pipeline.ES_CONTINUOUS": "Windows のスリープ抑止の決まった値",
    "run_pipeline.ES_SYSTEM_REQUIRED": "Windows のスリープ抑止の決まった値",
    "setting.DEFAULTS": "設定の既定値そのもの（REQ-V04）",
    "setting.RANGES": "設定の入力できる値そのもの（REQ-V04）",
    "setting.DEFAULT_MODELS": "「モデル一覧」シートがないときの既定の一覧",
    "setting.WINDOW_SEC": "pyannote のモデル（segmentation-3.0）の窓の長さ",
    "setting.DEFAULT_RATIOS": "処理時間の見込みの初期値。過去の記録がない工程だけで使う",
    "voice_match.MODEL": "声の特徴を出すモデル名（モデルの決まり）。登録済みの声の特徴の控えとも対応する",
    "voice_match.MIN_SEC": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.WINDOW_SEC": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.SAME_VOICE": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.MIN_GROUP": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.MAX_PER_SPEAKER": "処理時間とメモリを抑えるための上限",
    "voice_match.CLIPS": "要件（REQ-A03）で決めた音声の数",
    "voice_match.CLIPS_MATCH": "要件（REQ-A03）で決めた音声の数",
    "voice_match.CLIP_GAP": "確認画面に同じ発言ばかり並べないための間隔",
    "voice_review.MAX_BODY": "確認画面が受け取るデータの大きさの上限（安全のための決まり）",
    "voice_store.MARGIN": "「迷う」とみなす差。照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "export_public.MAX_BYTES": "公開用の検査の決まり。弱めるときは記録者の OK が要る",
}

MODEL_LIKE = re.compile(r"^[\w-]+/[\w.-]*\d[\w.-]*$|large-v|turbo|sonnet|opus|haiku|fable|gpt-|claude-", re.IGNORECASE)
SKILL_MODEL = re.compile(r"\bmodel\s*[:=]\s*[`\"']?(opus|sonnet|haiku|fable)\b", re.IGNORECASE)


def setting_candidates(files: list[Path]) -> dict[str, int]:
    """ファイルの一番外側で、大文字の名前に数値かモデル名らしい文字を入れている定数：{"ファイル名.名前": 行}。"""
    found = {}
    for f in files:
        for node in ast.parse(f.read_text(encoding="utf-8")).body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [n.id for t in targets for n in ast.walk(t)
                     if isinstance(n, ast.Name) and re.fullmatch(r"[A-Z][A-Z0-9_]*", n.id)]
            literal = any(isinstance(c, ast.Constant) and (type(c.value) in (int, float)
                                                           or (isinstance(c.value, str) and MODEL_LIKE.search(c.value)))
                          for c in ast.walk(node.value))
            if literal:
                found.update({f"{f.stem}.{n}": node.lineno for n in names})
    return found


def skill_model_lines(files: list[Path]) -> list[str]:
    return [f"{f.name}:{i}" for f in files for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
            if SKILL_MODEL.search(line)]


def make_setting(path: Path, values: dict, models: list[tuple] | None = None) -> Path:
    """一時フォルダに setting.xlsx を作る。values：キー → 設定値（None は空欄）。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "設定"
    ws.append(HEADER)
    for k, v in values.items():
        ws.append([k, "", v, setting.DEFAULTS[k], "", ""])
    if models is not None:
        m = wb.create_sheet("モデル一覧")
        m.append(["名前", "提供元", "呼び出し名", "使える", "説明"])
        for row in models:
            m.append([*row, ""])
    wb.save(path)
    return path


def repo_rows() -> dict[str, tuple]:
    """リポジトリの setting.xlsx の項目：キー → (既定値, 入力できる値)。"""
    wb = load_workbook(ROOT / "setting" / "setting.xlsx", read_only=True, data_only=True)
    rows = {}
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        header = [str(c).strip() if c is not None else "" for c in next(it, [])]
        if "キー" not in header:
            continue
        k, d, a = header.index("キー"), header.index("既定値"), header.index("入力できる値")
        for row in it:
            if row[k]:
                assert row[k] not in rows, f"キー {row[k]} が2か所にある"
                rows[row[k]] = (row[d], row[a])
    wb.close()
    return rows


def test_T_V01_moved_values_keep_old_defaults():
    import check_coverage
    import fill_gaps
    import split_transcript
    import transcribe

    v = TABLE_V1
    for key, old in v.items():
        assert setting.DEFAULTS[key] == old, key
    assert transcribe.SETTINGS == {"model": v["whisper_model"], "device": v["whisper_device"],
                                   "compute_type": v["whisper_compute_type"], "beam_size": v["whisper_beam_size"],
                                   "language": "ja", "vad_filter": True, "condition_on_previous_text": False}
    assert (fill_gaps.MERGE_GAP, fill_gaps.MIN_SPAN, fill_gaps.MAX_COVERAGE, fill_gaps.PAD, fill_gaps.SPARSE_MIN_SEC,
            fill_gaps.SPARSE_MAX_CPS, fill_gaps.CHUNK_SEC) == tuple(v[k] for k in (
                "gap_merge_sec", "gap_min_span_sec", "gap_max_coverage", "gap_pad_sec", "gap_sparse_min_sec",
                "gap_sparse_max_cps", "gap_chunk_sec"))
    assert (split_transcript.OVERLAP_SEC, split_transcript.WINDOW) == (v["split_overlap_sec"], v["split_window"])
    assert (check_coverage.COVERAGE_THRESHOLD, check_coverage.MIN_TOKENS) == (v["coverage_threshold"], v["coverage_min_tokens"])
    assert setting.number("glossary_frequent_min") == v["glossary_frequent_min"]
    assert setting.section_writer() == v["section_writer_model"]


def test_T_V02_blank_or_missing_file_uses_defaults(tmp_path):
    blank = make_setting(tmp_path / "setting.xlsx", {k: None for k in TABLE_V1})
    assert setting.load(blank) == setting.DEFAULTS
    assert setting.load(tmp_path / "ない.xlsx") == setting.DEFAULTS


@pytest.mark.parametrize("key, value", [
    ("gap_chunk_sec", 31),  # 範囲の外
    ("gap_max_coverage", -0.1),
    ("whisper_beam_size", 2.5),  # 整数のキーに小数
    ("split_overlap_sec", "六十"),  # 数値のキーに文字
    ("coverage_min_tokens", True),
])
def test_T_V03_out_of_range_number_stops(key, value):
    values = {**setting.DEFAULTS, key: value}
    with pytest.raises(SystemExit, match=rf"{key}.*今の値 {value}"):
        setting.number(key, values)


def test_T_V03_bad_choice_and_writer_model_stop(tmp_path):
    with pytest.raises(SystemExit, match=r"whisper_device.*今の値 gpu"):
        setting.whisper_options({**setting.DEFAULTS, "whisper_device": "gpu"})
    models = [("opus", "Claude", "opus", "使える"), ("openai", "OpenAI", "gpt-x", "使える"), ("haiku", "Claude", "haiku", "使えない")]
    for name in ("openai", "haiku", "ない名前"):
        path = make_setting(tmp_path / f"{name}.xlsx", {"section_writer_model": name}, models)
        with pytest.raises(SystemExit, match=rf"section_writer_model.*{name}"):
            setting.section_writer(path=path)


def test_T_V04_excel_matches_code():
    rows = repo_rows()
    assert set(rows) == set(setting.DEFAULTS), "setting.xlsx とコードのキーが違う"
    for key, (default, allowed) in rows.items():
        want = setting.DEFAULTS[key]
        if isinstance(want, (int, float)):
            assert default == pytest.approx(want), key
        else:
            assert str(default).strip() == want, key
        if key in setting.RANGES:
            lo, hi = setting.RANGES[key]
            assert allowed == f"{lo:g}〜{hi:g}", key
        if key in setting.CHOICES:
            assert allowed == " / ".join(setting.CHOICES[key]), key
    # 範囲・選べる値の表にない項目は、入力できる値の書き方を個別に確かめる
    free = {k: a for k, (_, a) in rows.items() if k not in setting.RANGES and k not in setting.CHOICES}
    assert free == {"diar_min_cluster_size": "「自動」または 2 以上の整数", "diar_model": " / ".join(setting.DIAR_VENVS),
                    "review_model": free.get("review_model"), "section_writer_model": free.get("section_writer_model"),
                    "whisper_model": free.get("whisper_model")}
    assert "モデル一覧" in free["review_model"] and "モデル一覧" in free["section_writer_model"]
    assert free["whisper_model"].startswith("faster-whisper のモデル名")


def test_T_V05_changed_values_are_used(tmp_path):
    models = [("opus", "Claude", "opus", "使える"), ("haiku", "Claude", "haiku", "使える"), ("書き手と同じ", "Claude", None, "使える")]
    path = make_setting(tmp_path / "setting.xlsx", {"gap_chunk_sec": 15, "whisper_model": "large-v3",
                                                    "section_writer_model": "haiku"}, models)
    values = setting.load(path)
    assert setting.number("gap_chunk_sec", values) == 15.0
    assert setting.number("diar_shift_sec", {"diar_shift_sec": " 2.0 "}) == 2.0  # 文字として保存されたセル
    assert setting.whisper_options(values)["model"] == "large-v3"
    assert setting.section_writer(path=path) == "haiku"
    same = make_setting(tmp_path / "same.xlsx", {"section_writer_model": "書き手と同じ"}, models)
    assert setting.section_writer(path=same) is None


def code_files() -> list[Path]:
    return sorted((ROOT / "src").glob("*.py")) + sorted((ROOT / "tools").glob("*.py"))


def test_T_V06_no_unlisted_setting_in_code():
    found = setting_candidates(code_files())
    new = sorted(k for k in found if k not in FIXED)
    assert not new, ("コードに設定値らしい定数がある：" + "、".join(f"{k}（{found[k]}行目）" for k in new)
                     + "。setting.xlsx に移すか、残す理由を書いて tests/test_settings.py の FIXED に足す")
    stale = sorted(k for k in FIXED if k not in found)
    assert not stale, "固定値の一覧に、もうない定数が残っている：" + "、".join(stale)
    assert all(reason.strip() for reason in FIXED.values())


def test_T_V07_detector_finds_planted_values(tmp_path):
    f = tmp_path / "planted.py"
    f.write_text('import re\nLIMIT = 0.35\nMODEL = "org/model-2.0"\nNAMES = ("a", "b")\nPATTERN = re.compile(r"x")\n'
                 'def f():\n    return 3\n', encoding="utf-8")
    assert set(setting_candidates([f])) == {"planted.LIMIT", "planted.MODEL"}
    md = tmp_path / "SKILL.md"
    md.write_text("区間ごとに Agent を起動する（`model: opus`）\nレビューは model=\"sonnet\" で呼ぶ\n表示された `model` を指定する\n",
                  encoding="utf-8")
    assert skill_model_lines([md]) == ["SKILL.md:1", "SKILL.md:2"]
    assert not skill_model_lines(sorted((ROOT / ".claude" / "skills").rglob("*.md")))


def test_T_V08_no_secret_in_setting():
    wb = load_workbook(ROOT / "setting" / "setting.xlsx", read_only=True)
    cells = [str(c) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    wb.close()
    assert not [c for c in cells if re.search(r"\b(sk-|hf_)[A-Za-z0-9_-]{16,}", c)]
    assert not [k for k in setting.DEFAULTS if re.search(r"(^|_)(api_?key|key|token|secret|password)$", k, re.IGNORECASE)]


def test_T_V09_glossary_path_in_one_place():
    import check_coverage
    import glossary_tool

    assert setting.GLOSSARY == check_coverage.GLOSSARY == glossary_tool.GLOSSARY == paths.GLOSSARY
    found = []
    for f in code_files() + sorted((ROOT / ".claude" / "skills").rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        found += [f.name for n in ast.walk(tree)
                  if isinstance(n, ast.Constant) and isinstance(n.value, str) and "用語集.xlsx" in n.value and id(n) not in docs]
    assert found == ["paths.py"]
