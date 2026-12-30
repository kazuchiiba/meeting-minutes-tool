"""処理の設定のテスト（テスト指示書 T-V01〜T-V09・T-V13〜T-V19。GitHub Issue #37・#48・#21）。

設定を変えて確かめる項目は、一時フォルダに作った setting.xlsx を使い、リポジトリの setting/setting.xlsx は変えない。
T-V06・T-V07 は「設定値の直書き」の検査。新しい定数で不合格になったら、setting.xlsx に移すか、
残す理由を書いて FIXED に足す（仕様書「処理の設定」）。
"""

import ast
import json
import re
import types
from datetime import UTC, datetime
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

# 表 V-2（要件定義書 6章。GitHub Issue #48）：設定に移した値と、今までコードに書いていた値
TABLE_V2 = {
    "whisper_language": "ja", "whisper_vad_filter": "使う", "whisper_previous_text": "引き継がない",
    "format_heading_max": 40, "format_topic_max": 15, "format_item_max": 70, "format_summary_max": 300,
    "format_page_lines": 38, "format_line_chars": 42,
    "estimate_transcribe": 0.8, "estimate_diarize": 1.0, "estimate_detect": 0.07, "estimate_gap_fill": 0.25,
    "estimate_minutes": 0.06, "estimate_check": 0.02, "estimate_outlier_factor": 3.0,
    "gap_min_chunk_sec": 0.3, "detect_model": "pyannote/segmentation-3.0", "detect_venv": ".venv-diar", "detect_min_on_sec": 0.0, "detect_min_off_sec": 0.0,
    "timezone_hours": 9.0, "keep_awake": "する", "publish_max_mb": 5.0,
}
OLD_DIAR_MODELS = {"4.x": ("pyannote/speaker-diarization-community-1", ".venv-diar4", 4),
                   "3.1": ("pyannote/speaker-diarization-3.1", ".venv-diar", 3)}

# 固定値の一覧（REQ-V06・表 V-3）：コードに残す定数と、残す理由
FIXED = {
    "app.FLASH_MAX": "保存した後の画面に渡す知らせを、取り出されないまま置いておく数の上限。メモリを増やし続けないためだけの値で、処理の結果には効かない",
    "audio_io.SAMPLE_RATE": "Whisper・pyannote が受け取る音声の形式（16kHz）。変えると文字起こし・話者分離が誤る",
    "diar_timing.DEFAULT_STEP": "pyannote 本来の既定値。比べる基準と「自動」の計算にだけ使う（実際の値は diar_shift_sec から渡す）",
    "diar_timing.DEFAULT_MIN_CLUSTER_SIZE": "pyannote 本来の既定値。「自動」の計算にだけ使う（実際の値は diar_min_cluster_size から渡す）",
    "run_pipeline.ES_CONTINUOUS": "Windows が決めたスリープを止める合図の番号。止めるかどうかは keep_awake で選ぶ",
    "run_pipeline.ES_SYSTEM_REQUIRED": "Windows が決めたスリープを止める合図の番号。止めるかどうかは keep_awake で選ぶ",
    "suspect.SNR_BASE": "声と雑音の差による調整の中心。調整の強さは setting.xlsx の suspect_snr_step で変える",
    "suspect.LOUD_PERCENTILE": "文の音の大きさの測り方。調整の強さは suspect_snr_step で変える",
    "suspect.FLOOR_PERCENTILE": "雑音の床の測り方。調整の強さは suspect_snr_step で変える",
    "suspect.DIGITAL_SILENCE": "録音アプリの無音処理で消された部分を除くための値",
    "suspect.FRAME": "音の大きさを測る細かさ（30ミリ秒）",
    "errors.NO_MEMORY_WINERROR": "Windows が決めたエラー番号（メモリ不足）。調整する値ではない",
    "glossary_book.NO": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.OFFICIAL": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.MEANING": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.MISREAD": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.NOTE": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.STATE": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_KIND": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_HEARD": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_GUESS": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_LINE": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_SOURCE": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_TARGET": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_OFFICIAL": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_MEANING": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_CHECK": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_COMMENT": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "glossary_book.C_ADVICE": "用語集の Excel の列の位置（用語集の形で決まる）。調整する値ではない",
    "errors.DISK_FULL_WINERROR": "Windows が決めたエラー番号（ディスクの空き不足）。調整する値ではない",
    "check.KNOWN_GAPS": "要件とテストの対応で、今は抜けていてよいものの一覧（理由付き）。運用で変える値ではなく、抜けを直したら消す（REQ-Q05）",
    "errors.EXIT_NO_MEMORY": "Windows が決めた終了コード（メモリ不足）。調整する値ではない",
    "errors.EXIT_CTRL_C": "Windows が決めた終了コード（Ctrl+C）。調整する値ではない",
    "run_queue.JUST_STARTED_SEC": "ボタンの二度押しで二重に始めないための待ち（REQ-U22・U31）。始めた処理が記録に「処理中」と出るまでの時間で決まり、PC の負荷の調整は queue_check_sec で行う",
    "run_queue.CPU_SAMPLE_SEC": "CPU の使用率を測る長さ（1秒）。使ってよい上限は parallel_max_cpu で変える",
    "resume.STAGE": "工程の番号。名前そのもので、調整する値ではない",
    "setting.DEFAULTS": "設定の既定値そのもの（REQ-V04）",
    "setting.RANGES": "設定の入力できる値そのもの（REQ-V04）",
    "setting.DEFAULT_MODELS": "「モデル一覧」シートがないときの既定の一覧",
    "setting.DEFAULT_DIAR_MODELS": "「話者分離モデル一覧」シートがないときの既定の一覧",
    "setting.PYANNOTE_VERSIONS": "このツールが読み込み方を知っている pyannote の版。版を足すにはコードの対応が要る",
    "setting.WINDOW_SEC": "話者分離のモデルが一度に聞く長さ（10秒）。モデルの作りそのもので、変えると精度が落ちるか動かない",
    "voice_match.MODEL": "声の特徴を出すモデル名（モデルの決まり）。登録済みの声の特徴の控えとも対応する",
    "voice_match.MIN_SEC": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.WINDOW_SEC": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.SAME_VOICE": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.MIN_GROUP": "照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
    "voice_match.MIN_GROUP_ALL": "照合の条件。3か所のままだと、同じ人の声が細かく分かれて候補に出た（GitHub Issue #70 で測った）",
    "voice_match.MAX_PER_SPEAKER": "処理時間とメモリを抑えるための上限",
    "voice_match.CLIPS": "要件（REQ-A03）で決めた音声の数",
    "voice_match.CLIPS_MATCH": "要件（REQ-A03）で決めた音声の数",
    "voice_match.PIECE_MIN_SEC": "照合の条件。1秒より短い声では、だれの声かを決められない（GitHub Issue #38 で測った）",
    "voice_match.HELD_CLIPS": "確認の手間を抑えるための、画面に出す音声の数（REQ-A14）",
    "voice_match.CLIP_GAP": "確認画面に同じ発言ばかり並べないための間隔",
    "voice_review.MAX_BODY": "確認画面が受け取るデータの大きさの上限（安全のための決まり）",
    "body_candidates.FREQUENCY_DAYS": "頻度の名前（週次・隔週・月次）と日数の対応。言葉の意味そのもので、運用で変える値ではない",
    "body_review.MAX_BODY": "確認画面が受け取るデータの大きさの上限（安全のための決まり。声の確認画面と同じ）",
    "voice_store.MARGIN": "「迷う」とみなす差。照合の条件。基準 0.55（setting.xlsx の voice_threshold）はこの条件で決めたので、変えると基準の意味が変わる",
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
            assert str(default or "").strip() == want, key
        if key in setting.RANGES:
            lo, hi = setting.RANGES[key]
            assert allowed == f"{lo:g}〜{hi:g}", key
        if key in setting.CHOICES:
            assert allowed == " / ".join(setting.CHOICES[key]), key
    # 範囲・選べる値の表にない項目は、入力できる値の書き方を個別に確かめる
    free = {k: a for k, (_, a) in rows.items() if k not in setting.RANGES and k not in setting.CHOICES}
    assert set(free) == {"diar_min_cluster_size", "diar_model", "review_model", "section_writer_model", "whisper_model",
                         "detect_model", "detect_venv", "whisper_language", "suspect_phrases", *setting.PRIVATE}
    assert free["diar_min_cluster_size"] == "「自動」または 2 以上の整数"
    assert free["diar_model"] == "「話者分離モデル一覧」シートの「名前」から1つ"
    assert free["suspect_phrases"] == "文字（「、」区切り）または「なし」"
    assert "モデル一覧" in free["review_model"] and "モデル一覧" in free["section_writer_model"]
    assert "pyannote 3" in free["detect_model"] and "pyannote 3" in free["detect_venv"]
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
    assert not [c for c in cells if "@" in c]  # 通知メールの宛先（REQ-R21）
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


def test_T_V13_more_values_keep_old_defaults():
    import check_coverage

    for key, old in TABLE_V2.items():
        assert setting.DEFAULTS[key] == old, key
    assert (check_coverage.HEADING_MAX, check_coverage.TOPIC_MAX, check_coverage.ITEM_MAX, check_coverage.SUMMARY_MAX,
            check_coverage.PAGE_LINES, check_coverage.LINE_CHARS) == tuple(TABLE_V2[k] for k in (
                "format_heading_max", "format_topic_max", "format_item_max", "format_summary_max",
                "format_page_lines", "format_line_chars"))
    assert setting.default_ratios() == {step: TABLE_V2[key] for step, key in setting.RATIO_KEYS.items()}
    import fill_gaps

    assert fill_gaps.MIN_CHUNK == TABLE_V2["gap_min_chunk_sec"]
    assert setting.diar_models() == OLD_DIAR_MODELS == setting.DEFAULT_DIAR_MODELS


def make_diar_models(path: Path, rows: list[tuple]) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "話者分離モデル一覧"
    ws.append(["名前", "呼び出し名", "実行環境", "pyannote の版", "説明"])
    for row in rows:
        ws.append([*row, ""])
    wb.save(path)
    return path


def test_T_V14_diar_model_list(tmp_path):
    rows = [*[(n, *v) for n, v in OLD_DIAR_MODELS.items()], ("新しいモデル", "org/new-diarization-9", ".venv-new", 3)]
    path = make_diar_models(tmp_path / "setting.xlsx", rows)
    assert setting.diar_models(path)["新しいモデル"] == ("org/new-diarization-9", ".venv-new", 3)
    bad = make_diar_models(tmp_path / "bad.xlsx", [("壊れた行", "org/x", ".venv-x", 5)])
    with pytest.raises(SystemExit, match="壊れた行"):
        setting.diar_models(bad)
    for name, rows_bad, msg in (("half.xlsx", [("半端な版", "org/x", ".venv-x", 3.5)], "半端な版"),
                                ("dup.xlsx", [("同じ名前", "org/x", ".venv-x", 3), ("同じ名前", "org/y", ".venv-y", 4)], "2行"),
                                ("empty.xlsx", [], "1つもありません")):
        with pytest.raises(SystemExit, match=msg):
            setting.diar_models(make_diar_models(tmp_path / name, rows_bad))
    models = setting.DEFAULT_DIAR_MODELS | {"新しいモデル": ("org/new-diarization-9", ".venv-new", 3)}
    args = setting.diarize_args({**setting.DEFAULTS, "diar_model": "新しいモデル", "diar_min_cluster_size": 5}, models)
    assert args[:6] == ["--model", "新しいモデル", "--pipeline", "org/new-diarization-9", "--pyannote", "3"]
    assert args[-2:] == ["--min-cluster-size", "5"]  # 使える設定は名前ではなく版で決まる


def test_T_V15_publish_limit_only_stricter():
    assert setting.publish_max_bytes() == 5 * 1024 * 1024
    assert setting.publish_max_bytes({"publish_max_mb": 1}) == 1024 * 1024
    with pytest.raises(SystemExit, match="大きくできません.*記録者の OK"):
        setting.publish_max_bytes({"publish_max_mb": 6})
    assert setting.RANGES["publish_max_mb"][1] == 5.0
    import importlib.util

    spec = importlib.util.spec_from_file_location("export_public", ROOT / "tools" / "export_public.py")
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    assert ep.MAX_BYTES == setting.publish_max_bytes()


def test_T_V16_keep_awake_switch(monkeypatch):
    import run_pipeline

    calls = []
    fake = types.SimpleNamespace(kernel32=types.SimpleNamespace(SetThreadExecutionState=calls.append))
    monkeypatch.setattr(run_pipeline.os, "name", "nt")
    monkeypatch.setattr(run_pipeline.ctypes, "windll", fake, raising=False)
    for choice, called in (("する", True), ("しない", False)):
        calls.clear()
        run_pipeline.keep_awake(True, {**setting.DEFAULTS, "keep_awake": choice})
        assert bool(calls) is called, choice


def test_T_V17_timezone():
    import meeting_info

    utc = datetime(2026, 12, 13, 1, 30, tzinfo=UTC)
    assert meeting_info.local_time(utc).strftime("%H:%M") == "10:30"  # 既定は +9
    for hours, want in ((9.0, "10:30"), (-5.0, "20:30"), (0.0, "01:30")):
        assert meeting_info.local_time(utc, {**setting.DEFAULTS, "timezone_hours": hours}).strftime("%H:%M") == want
    src = (ROOT / "src" / "meeting_info.py").read_text(encoding="utf-8")
    assert "hours=9" not in src and "local_time(start)" in src  # 録音の開始日時はこの関数で直す


def test_T_V18_format_limits_follow_setting(tmp_path, monkeypatch):
    path = make_setting(tmp_path / "setting.xlsx", {"format_heading_max": 25})
    assert setting.number("format_heading_max", setting.load(path)) == 25
    doc = (ROOT / "docs" / "design" / "要件定義書.md").read_text(encoding="utf-8")
    for key in ("format_heading_max", "format_topic_max", "format_item_max", "format_summary_max"):
        assert f"`{key}`" in doc  # 要件定義書の表 V-2 に、要件の値を既定値として載せている


def past_records(root: Path, ratios: list[float]) -> None:
    """60分の録音の①の記録を、倍率ごとに1件ずつ置く。"""
    for i, ratio in enumerate(ratios):
        folder = root / "transcripts" / f"録音{i}"
        folder.mkdir(parents=True)
        (folder / f"録音{i}.meta.json").write_text('{"audio_duration_sec": 3600}', encoding="utf-8")
        steps = [{"step": "① 文字起こし", "elapsed_min": 60 * ratio, "returncode": 0}]
        (folder / f"録音{i}.timing.json").write_text(json.dumps({"steps": steps}, ensure_ascii=False), encoding="utf-8")


def test_T_V19_outliers_are_left_out_of_the_estimate(tmp_path, monkeypatch, capsys):
    import run_pipeline

    step = "① 文字起こし"
    monkeypatch.setattr(setting, "ROOT", tmp_path)
    monkeypatch.setattr(run_pipeline, "audio_seconds", lambda path: 3600.0)
    past_records(tmp_path, [1.0, 9.0, 1.2, 1.0])
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    ratios, used, left_out = setting.time_ratios(dict(setting.DEFAULTS))
    assert (ratios[step], used[step], left_out[step]) == (1.0, 3, 1)
    run_pipeline.print_estimate(tmp_path / "x.m4a", tmp_path / "ない.txt", "音声のみ", False)
    shown = capsys.readouterr().out
    assert "①3件" in shown and "見込みに使っていません：① 文字起こし 1件\n" in shown
    ratios, used, left_out = setting.time_ratios({**setting.DEFAULTS, "estimate_outlier_factor": 10})
    assert (ratios[step], used[step], left_out[step]) == (pytest.approx(1.1), 4, 0)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*.json")} == before
    (tmp_path / "transcripts" / "録音1" / "録音1.timing.json").unlink()
    run_pipeline.print_estimate(tmp_path / "x.m4a", tmp_path / "ない.txt", "音声のみ", False)
    assert "使っていません" not in capsys.readouterr().out
