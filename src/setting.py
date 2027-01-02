"""setting/setting.xlsx（記録者が変えられる処理のパラメータ）の読み出し。run_pipeline.py から使う（.venv）。

Excel の各シートの「キー」列で項目を見分け、「設定値」列の値を使う。空欄・ファイルがない場合は既定値。
pyannote の .venv-diar・.venv-diar4 には openpyxl がないので、ここで読んだ値をコマンドの引数にして diarize.py に渡す。

設定の変更（統合アプリの「設定」「通知先」の画面と同じ関数。REQ-U17・U18）:
    .venv/Scripts/python src/setting.py show                    # 項目の一覧をタブ区切りで出す
    .venv/Scripts/python src/setting.py set キー 値 [キー 値 ...]  # 確かめてから、前の Excel を setting/old/ に写して書く。値を "" にすると既定値
"""

import json
import os
import re
import shutil
import statistics
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from openpyxl import load_workbook

from errors import ToolError
from paths import GLOSSARY, OLD, ROOT, patiently

SETTING = ROOT / "setting" / "setting.xlsx"

AUTO = "自動"
DEFAULTS = {
    "whisper_glossary": "渡さない",  # 文字起こし：Whisper に用語集を渡すか（ISSUE-025。会議パターン対応 REQ-G02 で既定を「渡さない」に）
    "whisper_glossary_max_chars": 120,  # 文字起こし：渡す語の上限（文字数）。Whisper の上限はおよそ100〜150字
    "gap_fill_vad": "pyannote",  # 抜けの補完：話者分離なしのとき発話区間を何で求めるか（docs/issue/issue_md/ISSUE-026）
    "diar_enabled": "しない",  # 話者分離：②（pyannote）を行うか（docs/issue/issue_md/ISSUE-024）
    "diar_model": "4.x",  # 話者分離：モデル（「話者分離モデル一覧」の名前。REQ-D01）
    "diar_shift_sec": 2.0,  # 話者分離：10秒の窓をずらす幅（秒）。精度をほぼ保ち約2倍速（ISSUE-018。pyannote 本来は 1.0）
    "diar_min_cluster_size": AUTO,  # 話者分離：1話者あたりの最低特徴量数（3.1 だけ。REQ-D06）
    "voice_match": "使う",  # 声の照合：登録済みの声と照合し、確認画面の候補を作るか（GitHub Issue #33。REQ-A10）
    "voice_split": "使わない",  # 声の照合：1人の話者にまとまった2人以上の発言を、声で確かめて分けるか（REQ-A15）
    "voice_threshold": 0.55,  # 声の照合：似ている度合いがこれ以上なら氏名の候補を出す
    "review_agent": "使う",  # 議事録作成：議事録を書いた後、レビュー Agent（.claude/agents/minutes-reviewer.md）に点検させるか
    "review_model": "sonnet",  # 議事録作成：レビュー Agent のモデル（「モデル一覧」シートの名前）
    "split_chars": 20000,  # 議事録作成：文字起こしがこの文字数を超えたら区間に分けて書く（REQ-L01。話している時間で約60分）
    # ここから下は GitHub Issue #37 でコードから移した値（REQ-V05。既定値は今までコードに書いていた値）
    "whisper_model": "large-v3-turbo",  # 文字起こし：Whisper のモデル（CPU でも実用的な速さで、日本語の精度が高い）
    "whisper_device": "cpu",  # 文字起こし：動かす装置
    "whisper_compute_type": "int8",  # 文字起こし：計算の精度（int8 で速さとメモリを節約）
    "whisper_beam_size": 5,  # 文字起こし：探索の幅（標準値）
    "gap_merge_sec": 1.0,  # 抜けの補完：この秒数以内の話者区間はつなげて1つの発話区間とみなす
    "gap_min_span_sec": 3.0,  # 抜けの補完：これより短い区間は補わない
    "gap_max_coverage": 0.2,  # 抜けの補完：Whisper のセグメントが区間のこの割合未満しか覆っていなければ「抜け」
    "gap_pad_sec": 0.5,  # 抜けの補完：切り出す音声の前後の余白
    "gap_sparse_min_sec": 10.0,  # 抜けの補完：疎なセグメントとみなす最小の長さ
    "gap_sparse_max_cps": 1.5,  # 抜けの補完：1秒あたりの文字数がこれ未満なら疎（通常の日本語の発話は 5〜8 字/秒）
    "gap_chunk_sec": 25.0,  # 抜けの補完：一度に Whisper に渡す長さの上限（これより長いと潰れやすい）
    "section_writer_model": "opus",  # 議事録作成：区間に分けて書くときの Agent のモデル（「モデル一覧」の Claude のモデル）
    "split_overlap_sec": 60,  # 議事録作成：次の区間の頭に重ねる長さ（秒）
    "split_window": 0.15,  # 議事録作成：切る位置を探す幅（区間の長さに対する割合）
    "glossary_frequent_min": 3,  # 議事録作成：文字起こしにこの回数以上出る語を、用語集の候補にする
    "revise_max_chars": 20,  # 議事録作成：見直した議事録から用語の直しを拾うとき、これより長い語は言い回しの直しとみなす（REQ-G15）
    "revise_min_similarity": 0.3,  # 議事録作成：同じ種類の文字の語どうしで、似ている度合いがこれ未満なら言い回しの直しとみなす
    "coverage_threshold": 0.5,  # 自己点検：内容語のうち議事録に含まれる割合がこれ未満なら「抜けの候補」
    "coverage_min_tokens": 2,  # 自己点検：内容語がこれより少ないセグメント（相づちなど）は対象外
    "evidence_min_shared": 2,  # 自己点検：行と発言に共通する内容語がこの数以上なら結び付ける（REQ-B02・B08）
    "evidence_min_ratio": 0.5,  # 自己点検：共通する内容語の割合（行と発言の語の数の少ない方に対する）の下限
    "evidence_max_links": 5,  # 自己点検：1行に結び付ける発言の上限
    "evidence_target_min_tokens": 3,  # 自己点検：内容語がこの数以上ある発言を「拾うべき発言」とする（REQ-B03）
    # ここから下は GitHub Issue #48 でコードから移した値（REQ-V11。既定値は今までコードに書いていた値）
    "whisper_language": "ja",  # 文字起こし：言語（言語の自動判定を省く）
    "whisper_vad_filter": "使う",  # 文字起こし：無音区間を飛ばすか（速くなる）
    "whisper_previous_text": "引き継がない",  # 文字起こし：前の文脈を引き継ぐか（引き継ぐと長い音声で同じ文の繰り返し＝幻覚が起きやすい）
    "format_heading_max": 40,  # 自己点検：見出しの字数の目安（REQ-H04）
    "format_topic_max": 15,  # 自己点検：見出しの話題の字数の目安（REQ-H05）
    "format_item_max": 70,  # 自己点検：欄の1項目の字数（目安 40〜60字。REQ-W06）
    "format_summary_max": 300,  # 自己点検：会議要旨の全体の字数（目安 200字。REQ-W01）
    "format_page_lines": 38,  # 自己点検：1ページ目の行数の目安（テンプレートの A4 縦）
    "format_line_chars": 42,  # 自己点検：1行の字数（テンプレートの本文の幅）
    "estimate_transcribe": 0.8,  # 処理時間の見込み：① 文字起こし（処理時間 ÷ 録音の長さ。過去の記録がないときだけ）
    "estimate_diarize": 1.0,  # 処理時間の見込み：② 話者分離
    "estimate_detect": 0.07,  # 処理時間の見込み：区間検出（pyannote）
    "estimate_gap_fill": 0.25,  # 処理時間の見込み：③ 抜けの補完
    "estimate_minutes": 0.06,  # 処理時間の見込み：④ 議事録の作成
    "estimate_check": 0.02,  # 処理時間の見込み：⑤ 自己点検
    "estimate_outlier_factor": 3.0,  # 処理時間の見込み：過去の記録の中央値のこの倍数を超えたら、おかしい記録とみなす（REQ-V17・V18。GitHub Issue #21）
    "estimate_notice_min": 10,  # 処理時間の見込み：見込みとの差がこの分数以下なら、時間がかかったと知らせない（短い録音で毎回出ないように。REQ-V18）
    "gap_limit_min": 0.0,  # 抜けの補完：文字起こしし直す合計時間の上限（分）。0 なら上限なし（REQ-N10）
    "gap_min_chunk_sec": 0.3,  # 抜けの補完：これより短い区切りは文字起こしし直さない（秒）
    "detect_model": "pyannote/segmentation-3.0",  # 抜けの補完：区間検出のモデル
    "detect_venv": ".venv-diar",  # 抜けの補完：区間検出を動かす環境（pyannote 3 の環境）
    "detect_min_on_sec": 0.0,  # 抜けの補完：これより短い発話は区間にしない（pyannote の推奨値 0）
    "detect_min_off_sec": 0.0,  # 抜けの補完：これより短い無音は区間を分けない（pyannote の推奨値 0）
    "timezone_hours": 9.0,  # 共通：録音の開始日時を表す時差（日本時間）
    "keep_awake": "する",  # 共通：処理中に PC のスリープを止めるか
    "publish_max_mb": 5.0,  # 共通：公開前の検査のファイルの大きさの上限（MB。5 より大きくはできない。REQ-V13）
    "glossary_page_size": 30,  # 共通：用語集の画面で、未確認の候補を一度に出す件数（REQ-G18）
    # お知らせと再開（GitHub Issue #73。REQ-R17〜R21）
    "error_popup": "出す",  # ユーザー・システム管理者が直すエラーを、窓で知らせるか
    "notify_user_mail": "",  # ユーザーへの通知メールの宛先
    "notify_admin_mail": "",  # システム管理者への通知メールの宛先
    "mail_sender": "Gmail",  # 通知メールの送り方（notice_mail.SENDERS。GitHub Issue #96）
    "mail_on_done": "送る",  # 処理が終わったときも、ユーザーに知らせるか
    "mail_timeout_sec": 20,  # 通知メールのサーバーの返事を待つ秒数（返事がないときに、処理の終わりを待たせないため）
    "alert_check_sec": 30,  # 画面が、新しいエラーがないかを確かめる間隔（秒）
    "auto_resume": "する",  # 途中で止まった処理を、自動で続きから行うか
    "auto_resume_limit": 3,  # 同じ録音を自動で続けて再開する回数の上限（止まり続ける録音で、ほかの作業をふさがないため）
    # 作られた文の見分け（GitHub Issue #1。REQ-N08。根拠は docs/verification/Issue1_作られた文を見分ける基準の比較_20261213.md）
    "suspect_mark": "付ける",  # 作られた文らしい文に印を付けるか
    "suspect_logprob_in": -1.1,  # 会議中：Whisper の自信の度合いがこれ未満の文に印を付ける
    "suspect_target_in": "補完した文だけ",  # 会議中：印を付ける対象
    "suspect_logprob_out": -0.7,  # 会議の前後：同上
    "suspect_target_out": "すべての文",  # 会議の前後：同上
    "suspect_snr_step": 0.0,  # 声と雑音の差が小さい文ほど基準を 0 に近づける幅（1dB あたり）。0 なら使わない
    "suspect_keep_chars": 0,  # この文字数以下の文には、自信の度合いでは印を付けない。0 なら使わない
    "suspect_phrases": "ご視聴ありがとうございました",  # 自信の度合いによらず印を付ける定型文（「、」区切り。使わないなら「なし」）
    # 並行と順番待ち（GitHub Issue #118。REQ-U31・表 U-2）
    "parallel_max": 2,  # 同時に動かす①〜③の本数の上限。1 ならいつも1本ずつ
    "parallel_minutes_max": 2,  # 同時に動かす④の本数の上限
    "parallel_min_free_gb": 4.0,  # 2本目以降を始めるのに必要な空きメモリ（GB）
    "parallel_max_cpu": 60,  # 2本目以降を始めてよい CPU の使用率の上限（%）
    "queue_check_sec": 60,  # 順番待ちの列と PC の余裕を見る間隔（秒）
    # 会議体の候補（GitHub Issue #35。REQ-M69・表 M-5）
    "body_top_n": 3,  # 入る会議体の候補として出す数
    "body_weight_people": 0.6,  # 入る会議体の点数：参加者の重なりの重み
    "body_weight_name": 0.3,  # 入る会議体の点数：会議名の似ぐあいの重み
    "body_weight_interval": 0.1,  # 入る会議体の点数：間隔の合いぐあいの重み
    "body_new_overlap": 0.6,  # 新しい会議体の候補にする、参加者の重なりの基準
    "body_new_min_meetings": 3,  # 新しい会議体の候補にする、「その他」の会議の件数
    "body_recent_meetings": 3,  # 定義の直しで見る、直近の会議の回数
    "body_add_min": 2,  # メンバーに足す候補にする、出た回数
    "body_end_factor": 3.0,  # 終えた日を付ける候補にする、頻度に対するあいた期間の倍数
}
# 数値の項目の入力できる値（下限, 上限）。既定値が整数の項目は整数だけ（REQ-V03・V04）
RANGES = {
    "mail_timeout_sec": (5, 120),
    "alert_check_sec": (5, 600),
    "auto_resume_limit": (1, 10),
    "parallel_max": (1, 4),
    "parallel_minutes_max": (1, 4),
    "parallel_min_free_gb": (0.5, 64.0),
    "parallel_max_cpu": (10, 100),
    "queue_check_sec": (10, 600),
    "body_top_n": (1, 10),
    "body_weight_people": (0.0, 1.0),
    "body_weight_name": (0.0, 1.0),
    "body_weight_interval": (0.0, 1.0),
    "body_new_overlap": (0.1, 1.0),
    "body_new_min_meetings": (2, 20),
    "body_recent_meetings": (1, 20),
    "body_add_min": (1, 20),
    "body_end_factor": (1.0, 20.0),
    "whisper_glossary_max_chars": (20, 200),
    "diar_shift_sec": (0.5, 5.0),
    "voice_threshold": (0.3, 0.9),
    "split_chars": (10000, 200000),
    "whisper_beam_size": (1, 10),
    "gap_merge_sec": (0.0, 5.0),
    "gap_min_span_sec": (0.5, 30.0),
    "gap_max_coverage": (0.0, 1.0),
    "gap_pad_sec": (0.0, 2.0),
    "gap_sparse_min_sec": (1.0, 60.0),
    "gap_sparse_max_cps": (0.1, 5.0),
    "gap_chunk_sec": (5.0, 30.0),  # Whisper が一度に聞くのは 30秒まで
    "split_overlap_sec": (10, 300),  # 区間分けは前の区間の最後の発言を必ず1行以上重ねる
    "split_window": (0.05, 0.5),
    "glossary_frequent_min": (2, 20),
    "revise_max_chars": (5, 40),
    "revise_min_similarity": (0.0, 1.0),
    "coverage_threshold": (0.1, 0.9),
    "coverage_min_tokens": (1, 10),
    "evidence_min_shared": (1, 10),  # REQ-B08
    "evidence_min_ratio": (0.1, 1.0),
    "evidence_max_links": (1, 20),
    "evidence_target_min_tokens": (1, 10),
    "format_heading_max": (20, 80),
    "format_topic_max": (5, 40),
    "format_item_max": (30, 200),
    "format_summary_max": (100, 1000),
    "format_page_lines": (20, 60),
    "format_line_chars": (20, 80),
    "estimate_transcribe": (0.001, 10.0),
    "estimate_diarize": (0.001, 10.0),
    "estimate_detect": (0.001, 10.0),
    "estimate_gap_fill": (0.001, 10.0),
    "estimate_minutes": (0.001, 10.0),
    "estimate_check": (0.001, 10.0),
    "estimate_outlier_factor": (1.5, 100.0),
    "estimate_notice_min": (0, 600),
    "gap_limit_min": (0.0, 180.0),
    "gap_min_chunk_sec": (0.0, 3.0),
    "detect_min_on_sec": (0.0, 5.0),
    "detect_min_off_sec": (0.0, 5.0),
    "timezone_hours": (-12.0, 14.0),
    "glossary_page_size": (5, 200),
    "publish_max_mb": (0.1, 5.0),  # 上限の 5 を超える値は止める。大きくするときは PR で記録者の OK を取る（REQ-V13）
    "suspect_logprob_in": (-5.0, 0.0),
    "suspect_logprob_out": (-5.0, 0.0),
    "suspect_snr_step": (0.0, 0.2),
    "suspect_keep_chars": (0, 20),
}
# 選ぶ項目の選べる値
DO, DONT = "する", "しない"
SEND, NOT_SEND = "送る", "送らない"
GIVE, NOT_GIVE = "渡す", "渡さない"
CHOICES = {
    "error_popup": ("出す", "出さない"),
    "mail_sender": ("Gmail", NOT_SEND),
    "mail_on_done": (SEND, NOT_SEND),
    "auto_resume": (DO, DONT),
    "whisper_glossary": (GIVE, NOT_GIVE),
    "diar_enabled": (DO, DONT),
    "voice_match": ("使う", "使わない"),
    "voice_split": ("使う", "使わない"),
    "review_agent": ("使う", "使わない"),
    "gap_fill_vad": ("pyannote", "Silero"),
    "whisper_device": ("cpu", "cuda", "auto"),
    "whisper_compute_type": ("int8", "int8_float16", "float16", "float32", "auto"),
    "keep_awake": (DO, DONT),
    "whisper_vad_filter": ("使う", "使わない"),
    "whisper_previous_text": ("引き継ぐ", "引き継がない"),
    "suspect_mark": ("付ける", "付けない"),
    "suspect_target_in": ("補完した文だけ", "すべての文"),
    "suspect_target_out": ("補完した文だけ", "すべての文"),
}
# setting.xlsx に「モデル一覧」シートがない場合の既定の一覧：名前 → (提供元, 呼び出し名, 使える)
DEFAULT_MODELS = {
    "sonnet": ("Claude", "sonnet", True),
    "opus": ("Claude", "opus", True),
    "haiku": ("Claude", "haiku", True),
    "書き手と同じ": ("Claude", "", True),
}
PRIVATE = ("notify_user_mail", "notify_admin_mail")  # GitHub に上げるときに空欄にする項目（REQ-R21）
WINDOW_SEC = 10.0  # pyannote/segmentation-3.0 の窓の長さ
# 範囲から外れたときに、メッセージに足す説明
RANGE_NOTES = {"publish_max_mb": "5MB より大きくできません。上限を大きくするときは、PR で記録者の OK を取ってからコードの範囲を変えてください"}


@lru_cache(maxsize=8)
def _read_book(path: Path, _mtime: int, _size: int) -> dict[str, list[tuple]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return {ws.title: list(ws.iter_rows(values_only=True)) for ws in wb.worksheets}
    finally:
        wb.close()


def book_rows(path: Path) -> dict[str, list[tuple]]:
    """設定の Excel の全部のシート：名前 → 行の値。更新日時と大きさが同じ間は、一度読んだ値を使う（REQ-U37）。返った値は書き換えない。"""
    stat = path.stat()
    return _read_book(path, stat.st_mtime_ns, stat.st_size)


def key_rows(sheets, value=lambda c: c):
    """「キー」「設定値」の列があるシートの、設定の項目の行：(シートの名前, 見出し, 行)。

    sheets は (シートの名前, 行の並び) の並び。行がセルのときは、value でセルから値を取り出す。
    """
    for name, sheet in sheets:
        rows = iter(sheet)
        header = [str(value(c)).strip() if value(c) is not None else "" for c in next(rows, [])]
        if "キー" not in header or "設定値" not in header:
            continue
        k = header.index("キー")
        for row in rows:
            if value(row[k]) in DEFAULTS:
                yield name, header, row


def load(path: Path = SETTING) -> dict:
    return DEFAULTS | {r["キー"]: r["設定値"] for r in items(path) if r["設定値"] not in (None, "")}


def as_number(v):
    """文字として保存されたセル（「2.0」など）や画面から入れた文字も、数として読む。読めなければそのまま。"""
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            pass
    return v


def number(key: str, values: dict | None = None) -> int | float:
    """数値の項目を、入力できる値（RANGES）か確かめて返す。外れていれば理由を示して止める（REQ-V03）。"""
    values = values or load()
    v, (lo, hi) = as_number(values[key]), RANGES[key]
    whole = isinstance(DEFAULTS[key], int)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or (whole and not float(v).is_integer()):
        kind = "整数" if whole else "数"
        note = f"。{RANGE_NOTES[key]}" if key in RANGE_NOTES else ""
        raise ToolError("S101", f"{SETTING.name}：{key} は {lo:g}〜{hi:g} の{kind}で指定してください（今の値 {v}）{note}")
    return int(v) if whole else float(v)


def choice(key: str, values: dict | None = None) -> str:
    """選ぶ項目を、選べる値（CHOICES）か確かめて返す（REQ-V03）。"""
    values = values or load()
    v = str(values[key]).strip()
    if v not in CHOICES[key]:
        raise ToolError("S101", f"{SETTING.name}：{key} は {' / '.join(CHOICES[key])} で指定してください（今の値 {v}）")
    return v


def secret(name: str) -> str:
    """API キーや合言葉（環境変数、なければプロジェクト直下の .env）。設定の Excel には置かない（REQ-V08）。なければ空。"""
    value, env = os.environ.get(name, ""), ROOT / ".env"
    if not value and env.exists():
        for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            key, _, given = line.partition("=")
            if key.strip() == name:
                value = given.split(" #")[0].strip().strip("'\"") or value  # 後ろの「 # 説明」は値に含めない
    return value


def text(key: str, values: dict | None = None) -> str:
    """自由に書く項目（モデル名・環境の名前など）を返す。空なら止める。"""
    values = values or load()
    v = str(values[key]).strip()
    if not v:
        raise ToolError("S101", f"{SETTING.name}：{key} が空です")
    return v


def whisper_options(values: dict | None = None) -> dict:
    """Whisper のモデル・装置・計算の精度・探索の幅（REQ-V05）と、言語・無音を飛ばすか・前の文脈を引き継ぐか（REQ-V11）。"""
    values = values or load()
    return {
        "model": text("whisper_model", values),
        "device": choice("whisper_device", values),
        "compute_type": choice("whisper_compute_type", values),
        "beam_size": number("whisper_beam_size", values),
        "language": text("whisper_language", values),
        "vad_filter": choice("whisper_vad_filter", values) == "使う",
        "condition_on_previous_text": choice("whisper_previous_text", values) == "引き継ぐ",
    }


# 「話者分離モデル一覧」シートがない場合の既定の一覧：名前 → (呼び出し名, 実行環境, pyannote の版)（REQ-V12）
# pyannote.audio の 3 と 4 は1つの環境に同居できないので、モデルごとに環境を分ける（REQ-D01・D03）
DEFAULT_DIAR_MODELS = {
    "4.x": ("pyannote/speaker-diarization-community-1", ".venv-diar4", 4),
    "3.1": ("pyannote/speaker-diarization-3.1", ".venv-diar", 3),
}
PYANNOTE_VERSIONS = (3, 4)


def _sheet_rows(path: Path, sheet: str) -> list[tuple] | None:
    """一覧のシートの2行目からの行（1列目が空の行は除く）。ファイルかシートがなければ None。"""
    if not path.exists():
        return None
    sheets = book_rows(path)
    if sheet not in sheets:
        return None
    return [row for row in sheets[sheet][1:] if row and str(row[0] or "").strip()]


def diar_models(path: Path = SETTING) -> dict:
    """「話者分離モデル一覧」シート：名前 → (呼び出し名, 実行環境, pyannote の版)。行を足せば選べる（REQ-V12）。"""
    rows = _sheet_rows(path, "話者分離モデル一覧")
    if rows is None:
        return dict(DEFAULT_DIAR_MODELS)
    models = {}
    for row in rows:
        row = (*row, None, None, None)[:4]
        name, call, venv = (str(c or "").strip() for c in row[:3])
        try:
            version = float(row[3])
        except (TypeError, ValueError):
            version = None
        if not call or not venv or version not in PYANNOTE_VERSIONS:  # 3.5 などは版にない
            raise ToolError("S102", f"{SETTING.name}：「話者分離モデル一覧」の「{name}」は、呼び出し名・実行環境と、"
                                    f"pyannote の版（{' / '.join(map(str, PYANNOTE_VERSIONS))}）を書いてください")
        if name in models:
            raise ToolError("S102", f"{SETTING.name}：「話者分離モデル一覧」に「{name}」が2行あります")
        models[name] = (call, venv, int(version))
    if not models:
        raise ToolError("S102", f"{SETTING.name}：「話者分離モデル一覧」にモデルが1つもありません")
    return models


def venv_for_version(version: int, models: dict | None = None) -> str:
    """「話者分離モデル一覧」で、その pyannote の版の最初のモデルの実行環境（声の照合などで使う）。"""
    models = models or diar_models()
    for _, venv, v in models.values():
        if v == version:
            return venv
    raise ToolError("S102", f"{SETTING.name}：「話者分離モデル一覧」に pyannote {version} のモデルがありません")


def diar_model(values: dict | None = None, models: dict | None = None) -> str:
    """話者分離のモデル（「話者分離モデル一覧」の名前）を返す。models は diar_models() の結果（なければ読む）。"""
    values = values or load()
    models = models or diar_models()
    name = str(values["diar_model"]).strip()  # Excel では 3.1 が数値になることがある
    if name not in models:
        raise ToolError("S102", f"{SETTING.name}：「話者分離のモデル」は {' / '.join(models)} で指定してください（今の値 {name}）")
    return name


def diarize_args(values: dict | None = None, models: dict | None = None) -> list[str]:
    """diarize.py に渡す --model / --pipeline / --pyannote / --step / --min-cluster-size。値がおかしければ理由を示して止める。"""
    values = values or load()
    models = models or diar_models()
    model = diar_model(values, models)
    call, _, version = models[model]
    shift = number("diar_shift_sec", values)
    args = ["--model", model, "--pipeline", call, "--pyannote", str(version), "--step", f"{shift / WINDOW_SEC:g}"]
    mcs = min_cluster_size(values)
    if mcs is not None:
        if version == 3:
            args += ["--min-cluster-size", str(int(mcs))]
        else:
            print(f"{SETTING.name}：最低特徴量数（{int(mcs)}）は pyannote 3（3.1）だけの設定なので、{model} では使いません", flush=True)
    return args


def min_cluster_size(values: dict) -> int | None:
    """1話者あたりの最低特徴量数。「自動」なら None。2 以上の整数でなければ止める（REQ-D06）。"""
    mcs = values["diar_min_cluster_size"]
    if str(mcs).strip() == AUTO:
        return None
    if isinstance(mcs, bool) or not (isinstance(mcs, (int, float)) and float(mcs).is_integer() and mcs >= 2):
        raise ToolError("S101", f"{SETTING.name}：最低特徴量数は「{AUTO}」か 2 以上の整数で指定してください（今の値 {mcs}）")
    return int(mcs)


def detect_args(values: dict | None = None) -> tuple[str, list[str]]:
    """区間検出（detect_speech.py）の実行環境と、渡す --model / --min-on / --min-off（REQ-V12）。"""
    values = values or load()
    return text("detect_venv", values), ["--model", text("detect_model", values),
                                         "--min-on", f"{number('detect_min_on_sec', values):g}",
                                         "--min-off", f"{number('detect_min_off_sec', values):g}"]


def diarize_enabled(info_file: Path | None, values: dict | None = None) -> tuple[bool, str]:
    """②話者分離（pyannote）を行うかと、その理由を返す（ISSUE-024）。

    優先順位：会議情報ファイルの「話者分離」欄 ＞ 会議の種類（パターン）の既定 ＞ setting.xlsx の diar_enabled（REQ-S01）。
    パターンの既定：B 議題討議型・D ヒアリング型は「する」。複数の会議を含む録音で、どれか1つでも B・D があれば「する」。
    ほかのパターンと汎用は既定を持たず、setting.xlsx に従う。
    """
    from patterns import diarize_by_default, label, parse_list

    values = values or load()
    info = {}
    if info_file and info_file.exists():
        from meeting_info import parse

        info = parse(info_file.read_text(encoding="utf-8"))
    choice = (info.get("話者分離") or "").strip()
    source = "会議情報ファイル" if choice else SETTING.name
    if not choice:
        try:
            codes = parse_list(info.get("会議の種類"))
        except ValueError as e:
            raise ToolError("U205", f"会議情報ファイル：{e}")
        if diarize_by_default(codes):
            return True, f"会議の種類（{'、'.join(label(c) for c in codes)}）の既定でする"
    choice = choice or str(values["diar_enabled"]).strip()
    if choice not in (DO, DONT):
        raise ToolError("S101" if source == SETTING.name else "U204", f"{source}：「話者分離」は「{DO}」か「{DONT}」で指定してください（今の値 {choice}）")
    return choice == DO, f"{source}の設定で{choice}"


def gap_fill_vad(values: dict | None = None) -> str:
    """話者分離なしの③抜けの補完で、発話区間を求める方法（pyannote / Silero）を返す（ISSUE-026）。"""
    return choice("gap_fill_vad", values)


def voice_match_enabled(values: dict | None = None) -> bool:
    """文字起こしの後に、声の照合をするか（REQ-A10）。"""
    return choice("voice_match", values) == "使う"


def voice_split_enabled(values: dict | None = None) -> bool:
    """1人の話者にまとまった2人以上の発言を、声で確かめて分けるか（REQ-A15）。"""
    return choice("voice_split", values) == "使う"


def voice_match_command(audio, values: dict | None = None) -> list[str]:
    """声の照合のコマンド。pyannote 3.1 の環境で動かす。"""
    python = ROOT / venv_for_version(3) / "Scripts" / "python.exe"
    return [str(python), "src/voice_match.py", str(audio), "--threshold", f"{number('voice_threshold', values):g}",
            *(["--split"] if voice_split_enabled(values) else [])]


def whisper_hotwords(info_file: Path | None, values: dict | None = None) -> tuple[str | None, str]:
    """Whisper に渡す語（hotwords）と、その理由を返す。渡さない場合は (None, 理由)。

    優先順位：会議情報ファイルの「Whisper に用語集を渡す」欄 ＞ setting.xlsx の whisper_glossary。
    渡す語：参加者名 → 会議情報ファイルの「Whisper に渡す追加の語」 → 用語集の確認済みの語（誤変換例の多い順）。
    whisper_glossary_max_chars の文字数まで入れる。
    """
    values = values or load()
    info = {}
    if info_file and info_file.exists():
        from meeting_info import parse

        info = parse(info_file.read_text(encoding="utf-8"))
    choice = (info.get("Whisperに用語集を渡す") or "").strip()
    source = "会議情報ファイル" if choice else SETTING.name
    choice = choice or str(values["whisper_glossary"]).strip()
    if choice == NOT_GIVE:
        return None, f"{source}の設定で渡さない"
    if choice != GIVE:
        raise ToolError("S101" if source == SETTING.name else "U204",
                        f"{source}：「Whisper に用語集を渡す」は「{GIVE}」か「{NOT_GIVE}」で指定してください（今の値 {choice}）")
    max_chars = number("whisper_glossary_max_chars", values)

    words = list(info.get("参加者", []))
    words += [w.strip() for w in re.split(r"[、,]", info.get("Whisperに渡す追加の語", "")) if w.strip()]
    if GLOSSARY.exists():
        wb = load_workbook(GLOSSARY, read_only=True)
        scored = []
        for sheet in ("用語", "人名"):
            if sheet not in wb.sheetnames:
                continue
            for row in wb[sheet].iter_rows(min_row=2, values_only=True):
                if not row[1] or row[5] != "確認済":
                    continue
                misreads = [m for m in re.split(r"[、,\n]", str(row[3] or "")) if m.strip() and m.strip() not in ("—", "-", "None")]
                for name in re.split(r"\s*/\s*", re.sub(r"（.*?）|\(.*?\)", "", str(row[1]))):
                    if name.strip():
                        scored.append((len(misreads), name.strip()))
        wb.close()
        words += [w for _, w in sorted(scored, key=lambda x: -x[0])]
    picked, length = [], 0
    for w in dict.fromkeys(words):  # 重複を除き、順番を保つ
        if length + len(w) + 1 > max_chars:
            continue
        picked.append(w)
        length += len(w) + 1
    return ("、".join(picked) or None), f"{source}の設定で渡す（{len(picked)}語・{length}文字）"


def model_list(path: Path = SETTING) -> dict:
    """「モデル一覧」シート：名前 → (提供元, 呼び出し名, 使える)。新しいモデルはシートに行を足せば選べる。"""
    rows = _sheet_rows(path, "モデル一覧")
    if rows is None:
        return dict(DEFAULT_MODELS)
    return {str(row[0]).strip(): (str(row[1] or "").strip(), str(row[2] or "").strip(), str(row[3] or "").strip() == "使える")
            for row in rows}


def pick_model(key: str, name: str, path: Path = SETTING) -> tuple[str, str]:
    """「モデル一覧」シートから、使えるモデルの (提供元, 呼び出し名) を返す。ない・「使えない」なら止める。"""
    models = model_list(path)
    if name not in models:
        raise ToolError("S103", f"{SETTING.name}：{key} のモデル「{name}」が「モデル一覧」シートにありません（{' / '.join(models)}）")
    provider, call, usable = models[name]
    if not usable:
        raise ToolError("S103", f"{SETTING.name}：{key} のモデル「{name}」は「モデル一覧」シートで「使えない」になっています")
    return provider, call


def review_agent(values: dict | None = None, path: Path = SETTING) -> tuple[bool, str | None, str | None, str]:
    """レビュー Agent の設定を返す：(使うか, 提供元 Claude/OpenAI, 呼び出し名, 説明)（docs/issue/issue_md/ISSUE-027）。

    呼び出し名：Claude なら Agent ツールの model（空＝書き手と同じ）、OpenAI なら API のモデル名。
    """
    values = values or load()
    use = str(values["review_agent"]).strip()
    if use not in CHOICES["review_agent"]:
        raise ToolError("S101", f"{SETTING.name}：「レビュー Agent を使う」は「使う」か「使わない」で指定してください（今の値 {use}）")
    if use == "使わない":
        return False, None, None, f"{SETTING.name}の設定で使わない"
    name = str(values["review_model"]).strip()
    provider, call = pick_model("review_model", name, path)
    if provider == "OpenAI" and (not call or call.startswith("（")):
        raise ToolError("S103", f"{SETTING.name}：モデル「{name}」（OpenAI）の呼び出し名に、OpenAI のモデル名を書いてください")
    return True, provider, (call or None), f"{SETTING.name}の設定で使う（{name}：{provider} {call or '書き手と同じ'}）"


def publish_max_bytes(values: dict | None = None) -> int:
    """公開前の検査のファイルの大きさの上限（バイト）。5MB を超える値は止める（REQ-V13）。"""
    return int(number("publish_max_mb", values) * 1024 * 1024)


def split_chars(values: dict | None = None) -> int:
    """文字起こしを区間に分けて書く基準の文字数（REQ-L01）。"""
    return number("split_chars", values)


def section_writer(path: Path = SETTING, values: dict | None = None) -> str | None:
    """区間に分けて書くときの Agent のモデル（Agent ツールの model。None＝書き手と同じ）。

    「モデル一覧」で提供元が Claude の、使えるモデルだけを選べる（REQ-V05）。
    """
    name = str((values or load(path))["section_writer_model"]).strip()
    provider, call = pick_model("section_writer_model", name, path)
    if provider != "Claude":
        raise ToolError("S103", f"{SETTING.name}：section_writer_model は提供元が Claude のモデルを選んでください（今の値 {name}：{provider}）")
    return call or None


# 画面とコマンドから設定を変える（GitHub Issue #71。要件定義書 REQ-U17・U18）
ITEM_COLUMNS = ["シート", "キー", "項目", "設定値", "既定値", "入力できる値", "説明"]
MAIL = re.compile(r"[^@\s,、]+@[^@\s,、]+\.[^@\s,、]+")


def items(path: Path | None = None) -> list[dict]:
    """設定の Excel の項目を、シートの順に返す（画面の一覧と、コマンドの show が使う）。"""
    path = path or SETTING
    if not path.exists():
        return [dict.fromkeys(ITEM_COLUMNS, "") | {"キー": k, "既定値": v} for k, v in DEFAULTS.items()]
    return [{"シート": name} | {c: dict(zip(header, row, strict=False)).get(c) for c in ITEM_COLUMNS[1:]}
            for name, header, row in key_rows(book_rows(path).items())]


def mails(key: str, values: dict) -> list[str]:
    """通知メールの宛先（「,」か「、」で区切って複数書ける。空なら登録なし）。形が違えば止める（REQ-U18）。"""
    given = [m.strip() for m in re.split(r"[,、]", str(values[key] or "")) if m.strip()]
    wrong = [m for m in given if not MAIL.fullmatch(m)]
    if wrong:
        raise ToolError("S101", f"{SETTING.name}：{key} はメールアドレスで指定してください（形が違う値 {' / '.join(wrong)}）")
    return given


def validate(values: dict, path: Path = SETTING) -> None:
    """全部の項目を、処理で読むときと同じ確かめ方で確かめる。外れていれば、理由を示して止める（REQ-U17）。"""
    for key in RANGES:
        number(key, values)
    for key in CHOICES:
        choice(key, values)
    for key in PRIVATE:
        mails(key, values)
    for key, default in DEFAULTS.items():
        if isinstance(default, str) and default and key not in CHOICES and key not in PRIVATE:
            text(key, values)
    min_cluster_size(values)
    diar_model(values, diar_models(path))
    review_agent(values, path)
    section_writer(path, values)


def typed(key: str, value):
    """画面やコマンドから来た文字を、Excel に書く値にする（空なら None ＝ 既定値で動く）。"""
    value = "" if value is None else str(value).strip()
    if not value:
        return None
    if key in RANGES:
        return number(key, {key: value})
    if key == "diar_min_cluster_size" and value != AUTO:
        return min_cluster_size({key: as_number(value)})
    return value


def save(changes: dict, path: Path | None = None) -> Path | None:
    """設定を変えて書く。全部の項目を確かめてから、前の Excel を old/ に写し、それから書く。

    1つでも外れていれば、何も書かずに止める。変わる値がなければ何もせず None。返すのは写した前の Excel（REQ-U17）。
    """
    path = path or SETTING
    if not path.exists():
        raise ToolError("S101", f"{path.name} がありません。配布された {path.name} を {path.parent.name}/ に置いてから保存してください")
    unknown = [k for k in changes if k not in DEFAULTS]
    if unknown:
        raise ToolError("S101", f"{SETTING.name}：設定にない項目です（{' / '.join(unknown)}）")
    new = {k: typed(k, v) for k, v in changes.items()}
    current = {r["キー"]: r["設定値"] for r in items(path)}
    missing = [k for k in new if k not in current]
    if missing:
        raise ToolError("S101", f"{SETTING.name}：Excel にこの項目の行がありません（{' / '.join(missing)}）")
    new = {k: v for k, v in new.items() if v != current[k] and not (v is None and current[k] in (None, ""))}
    if not new:
        return None
    merged = DEFAULTS | {k: v for k, v in current.items() if v not in (None, "")}
    validate(merged | {k: DEFAULTS[k] if v is None else v for k, v in new.items()}, path)
    wb = load_workbook(path)
    for _, header, row in key_rows(((ws.title, ws.iter_rows()) for ws in wb.worksheets), lambda c: c.value):
        key = row[header.index("キー")].value
        if key in new:
            row[header.index("設定値")].value = new[key]
    backup = save_workbook(wb, path, path.parent / OLD)
    _read_book.cache_clear()
    return backup


def save_workbook(wb, path: Path, old: Path) -> Path:
    """今の Excel を old/ に日時付きの名前で写してから、別名に書いて入れ替える。返すのは写した前の Excel。

    設定（REQ-U17）と用語集（REQ-G04）で共通。Excel で開いていて書けなければ U305、空きがなければ S302。
    """
    stamp, n = datetime.now().strftime("%Y%m%d-%H%M%S"), 1
    backup = old / f"{path.stem}_{stamp}{path.suffix}"
    while backup.exists():  # 同じ秒に2回変えたとき
        n += 1
        backup = old / f"{path.stem}_{stamp}_{n}{path.suffix}"
    tmp = path.with_name(f"{path.stem}.tmp{path.suffix}")
    try:
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        patiently(lambda: wb.save(tmp))  # OneDrive などが使っているときは、少し待ってやり直す
        patiently(lambda: tmp.replace(path))
    except OSError as e:
        tmp.unlink(missing_ok=True)
        if isinstance(e, PermissionError):
            raise ToolError("U305", f"{path.name} を書けませんでした。Excel で開いていれば閉じてから、もう一度保存してください（{e}）") from e
        raise ToolError("S302", f"{path.name} を書けませんでした。保存先の空きを確かめてください（{e}）") from e
    return backup


def cli(args: list[str]) -> None:
    """コマンドの show と set（設定の画面と同じ関数。REQ-U17）。set の値を "" にすると既定値に戻す。"""
    if args[0] == "show":
        for row in items():
            print("\t".join("" if row[c] is None else str(row[c]) for c in ITEM_COLUMNS))
        return
    pairs = args[1:]
    if not pairs or len(pairs) % 2:
        raise ToolError("S101", "使い方：setting.py set キー 値 [キー 値 ...]")
    backup = save(dict(zip(pairs[::2], pairs[1::2], strict=True)))
    print(f"保存しました（前の設定：{backup.parent.name}/{backup.name}）" if backup else "変わる値はありませんでした")


# 見込みの処理時間（REQ-P09）：工程 → 「処理時間 ÷ 録音の長さ」の初期値の項目。過去の記録がない工程はこの値を使う
RATIO_KEYS = {"① 文字起こし": "estimate_transcribe", "② 話者分離": "estimate_diarize", "区間検出（pyannote）": "estimate_detect",
              "③ 抜けの補完": "estimate_gap_fill", "④ 議事録の作成": "estimate_minutes", "⑤ 自己点検": "estimate_check"}


def default_ratios(values: dict | None = None) -> dict:
    """工程ごとの倍率の初期値（setting.xlsx の「処理時間の見込み」シート。REQ-V11）。"""
    values = values or load()
    return {step: number(key, values) for step, key in RATIO_KEYS.items()}


def usual(found: list[float], factor: float) -> list[float]:
    """同じ工程の倍率のうち、中央値の factor 倍を超えるもの（PC のスリープなどで延びた記録）を除く（REQ-V17）。"""
    limit = statistics.median(found) * factor if found else 0
    return [r for r in found if r <= limit]


def time_ratios(values: dict | None = None) -> tuple[dict, dict, dict]:
    """transcripts/*/*.timing.json と .meta.json（録音の長さ）から、工程ごとの (倍率の中央値, 使った件数, 除いた件数) を求める。"""
    values = values or load()
    defaults, factor = default_ratios(values), number("estimate_outlier_factor", values)
    found: dict[str, list[float]] = {}
    for f in (ROOT / "transcripts").glob("*/*.timing.json"):
        meta = f.with_name(f.name.replace(".timing.json", ".meta.json"))
        try:
            record = json.loads(meta.read_text(encoding="utf-8"))
            sec = record.get("audio_duration_sec")
            steps = json.loads(f.read_text(encoding="utf-8")).get("steps", [])
        except (OSError, ValueError):
            continue
        if not sec:
            continue
        for s in steps:
            if s.get("step") == "① 文字起こし" and record.get("resumed_from_sec"):  # 続きの分だけの時間なので数えない
                continue
            if s.get("step") in defaults and "elapsed_min" in s and s.get("returncode", 0) == 0:
                found.setdefault(s["step"], []).append(s["elapsed_min"] * 60 / sec)
    used = {k: usual(found.get(k, []), factor) for k in defaults}
    ratios = {k: (statistics.median(used[k]) if used[k] else v) for k, v in defaults.items()}
    return ratios, {k: len(used[k]) for k in defaults}, {k: len(found.get(k, [])) - len(used[k]) for k in defaults}


def estimate(audio_sec: float, diarize: bool, ratios: dict | None = None) -> list[tuple[str, float]]:
    """見込みの処理時間（分）：[(工程, 分), ...]。②を行わない場合は区間検出（pyannote）を入れる。"""
    ratios = ratios or time_ratios()[0]
    steps = ["① 文字起こし", "② 話者分離" if diarize else "区間検出（pyannote）", "③ 抜けの補完", "④ 議事録の作成", "⑤ 自己点検"]
    return [(s, audio_sec * ratios[s] / 60) for s in steps]


if __name__ == "__main__":
    import sys

    from errors import utf8_stdio

    utf8_stdio()
    if sys.argv[1:2] in (["show"], ["set"]):
        cli(sys.argv[1:])
    elif sys.argv[1:] == ["review"]:  # 議事録作成スキルの手順5で使う
        use, provider, call, reason = review_agent()
        if not use:
            print(f"review_agent=使わない（{reason}）")
        else:
            print(f"review_agent=使う provider={provider} model={call or '書き手と同じ'}（{reason}）")
    else:
        print(load())
        print(diarize_args())
        print(diarize_enabled(None))
        print(gap_fill_vad())
        print(whisper_hotwords(None))
        print(review_agent())
        print(whisper_options())
        print(section_writer())
