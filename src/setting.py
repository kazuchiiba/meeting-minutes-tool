"""setting/setting.xlsx（記録者が変えられる処理のパラメータ）の読み出し。run_pipeline.py から使う（.venv）。

Excel の各シートの「キー」列で項目を見分け、「設定値」列の値を使う。空欄・ファイルがない場合は既定値。
pyannote の .venv-diar・.venv-diar4 には openpyxl がないので、ここで読んだ値をコマンドの引数にして diarize.py に渡す。
"""

import re
from pathlib import Path

from openpyxl import load_workbook

from paths import GLOSSARY, ROOT

SETTING = ROOT / "setting" / "setting.xlsx"

AUTO = "自動"
DEFAULTS = {
    "whisper_glossary": "渡さない",  # 文字起こし：Whisper に用語集を渡すか（ISSUE-025。会議パターン対応 REQ-G02 で既定を「渡さない」に）
    "whisper_glossary_max_chars": 120,  # 文字起こし：渡す語の上限（文字数）。Whisper の上限はおよそ100〜150字
    "gap_fill_vad": "pyannote",  # 抜けの補完：話者分離なしのとき発話区間を何で求めるか（docs/issue/issue_md/ISSUE-026）
    "diar_enabled": "しない",  # 話者分離：②（pyannote）を行うか（docs/issue/issue_md/ISSUE-024）
    "diar_model": "4.x",  # 話者分離：モデル（DIAR_VENVS のどれか。REQ-D01）
    "diar_shift_sec": 2.0,  # 話者分離：10秒の窓をずらす幅（秒）。精度をほぼ保ち約2倍速（ISSUE-018。pyannote 本来は 1.0）
    "diar_min_cluster_size": AUTO,  # 話者分離：1話者あたりの最低特徴量数（3.1 だけ。REQ-D06）
    "voice_match": "使う",  # 声の照合：登録済みの声と照合し、確認画面の候補を作るか（GitHub Issue #33。REQ-A10）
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
    "coverage_threshold": 0.5,  # 自己点検：内容語のうち議事録に含まれる割合がこれ未満なら「抜けの候補」
    "coverage_min_tokens": 2,  # 自己点検：内容語がこれより少ないセグメント（相づちなど）は対象外
    "evidence_min_shared": 2,  # 自己点検：行と発言に共通する内容語がこの数以上なら結び付ける（REQ-B02・B08）
    "evidence_min_ratio": 0.5,  # 自己点検：共通する内容語の割合（行と発言の語の数の少ない方に対する）の下限
    "evidence_max_links": 5,  # 自己点検：1行に結び付ける発言の上限
    "evidence_target_min_tokens": 3,  # 自己点検：内容語がこの数以上ある発言を「拾うべき発言」とする（REQ-B03）
}
# 数値の項目の入力できる値（下限, 上限）。既定値が整数の項目は整数だけ（REQ-V03・V04）
RANGES = {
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
    "coverage_threshold": (0.1, 0.9),
    "coverage_min_tokens": (1, 10),
    "evidence_min_shared": (1, 10),  # REQ-B08
    "evidence_min_ratio": (0.1, 1.0),
    "evidence_max_links": (1, 20),
    "evidence_target_min_tokens": (1, 10),
}
# 選ぶ項目の選べる値
DO, DONT = "する", "しない"
GIVE, NOT_GIVE = "渡す", "渡さない"
CHOICES = {
    "whisper_glossary": (GIVE, NOT_GIVE),
    "diar_enabled": (DO, DONT),
    "voice_match": ("使う", "使わない"),
    "review_agent": ("使う", "使わない"),
    "gap_fill_vad": ("pyannote", "Silero"),
    "whisper_device": ("cpu", "cuda", "auto"),
    "whisper_compute_type": ("int8", "int8_float16", "float16", "float32", "auto"),
}
# setting.xlsx に「モデル一覧」シートがない場合の既定の一覧：名前 → (提供元, 呼び出し名, 使える)
DEFAULT_MODELS = {
    "sonnet": ("Claude", "sonnet", True),
    "opus": ("Claude", "opus", True),
    "haiku": ("Claude", "haiku", True),
    "書き手と同じ": ("Claude", "", True),
}
WINDOW_SEC = 10.0  # pyannote/segmentation-3.0 の窓の長さ


def load(path: Path = SETTING) -> dict:
    values = dict(DEFAULTS)
    if not path.exists():
        return values
    wb = load_workbook(path, read_only=True, data_only=True)
    for ws in wb.worksheets:
        rows = ws.iter_rows(values_only=True)
        header = [str(c).strip() if c is not None else "" for c in next(rows, [])]
        if "キー" not in header or "設定値" not in header:
            continue
        k, v = header.index("キー"), header.index("設定値")
        for row in rows:
            if row[k] in DEFAULTS and row[v] not in (None, ""):
                values[row[k]] = row[v]
    wb.close()
    return values


def number(key: str, values: dict | None = None) -> int | float:
    """数値の項目を、入力できる値（RANGES）か確かめて返す。外れていれば理由を示して止める（REQ-V03）。"""
    values = values or load()
    v, (lo, hi) = values[key], RANGES[key]
    if isinstance(v, str):  # 文字として保存されたセル（「2.0」など）も数として読む
        try:
            v = float(v.strip())
        except ValueError:
            pass
    whole = isinstance(DEFAULTS[key], int)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or (whole and not float(v).is_integer()):
        kind = "整数" if whole else "数"
        raise SystemExit(f"{SETTING.name}：{key} は {lo:g}〜{hi:g} の{kind}で指定してください（今の値 {v}）")
    return int(v) if whole else float(v)


def choice(key: str, values: dict | None = None) -> str:
    """選ぶ項目を、選べる値（CHOICES）か確かめて返す（REQ-V03）。"""
    values = values or load()
    v = str(values[key]).strip()
    if v not in CHOICES[key]:
        raise SystemExit(f"{SETTING.name}：{key} は {' / '.join(CHOICES[key])} で指定してください（今の値 {v}）")
    return v


def whisper_options(values: dict | None = None) -> dict:
    """Whisper のモデル・装置・計算の精度・探索の幅（REQ-V05）。"""
    values = values or load()
    return {
        "model": str(values["whisper_model"]).strip(),
        "device": choice("whisper_device", values),
        "compute_type": choice("whisper_compute_type", values),
        "beam_size": number("whisper_beam_size", values),
    }


# 話者分離のモデル → 実行環境のフォルダ。pyannote.audio の 3 と 4 は1つの環境に同居できない（REQ-D01・D03）
DIAR_VENVS = {"4.x": ".venv-diar4", "3.1": ".venv-diar"}


def diar_model(values: dict | None = None) -> str:
    """話者分離のモデル（DIAR_VENVS のどれか）を返す。"""
    values = values or load()
    choice = str(values["diar_model"]).strip()  # Excel では 3.1 が数値になることがある
    if choice not in DIAR_VENVS:
        raise SystemExit(f"{SETTING.name}：「話者分離のモデル」は {' / '.join(DIAR_VENVS)} で指定してください（今の値 {choice}）")
    return choice


def diarize_args(values: dict | None = None) -> list[str]:
    """diarize.py に渡す --model / --step / --min-cluster-size。値がおかしければ理由を示して止める。"""
    values = values or load()
    model = diar_model(values)
    shift = number("diar_shift_sec", values)
    args = ["--model", model, "--step", f"{shift / WINDOW_SEC:g}"]
    mcs = values["diar_min_cluster_size"]
    if str(mcs).strip() != AUTO:
        if not (isinstance(mcs, (int, float)) and float(mcs).is_integer() and mcs >= 2):
            raise SystemExit(f"{SETTING.name}：最低特徴量数は「{AUTO}」か 2 以上の整数で指定してください（今の値 {mcs}）")
        if model == "3.1":
            args += ["--min-cluster-size", str(int(mcs))]
        else:
            print(f"{SETTING.name}：最低特徴量数（{int(mcs)}）は 3.1 だけの設定なので、{model} では使いません", flush=True)
    return args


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
            raise SystemExit(f"会議情報ファイル：{e}")
        if diarize_by_default(codes):
            return True, f"会議の種類（{'、'.join(label(c) for c in codes)}）の既定でする"
    choice = choice or str(values["diar_enabled"]).strip()
    if choice not in (DO, DONT):
        raise SystemExit(f"{source}：「話者分離」は「{DO}」か「{DONT}」で指定してください（今の値 {choice}）")
    return choice == DO, f"{source}の設定で{choice}"


def gap_fill_vad(values: dict | None = None) -> str:
    """話者分離なしの③抜けの補完で、発話区間を求める方法（pyannote / Silero）を返す（ISSUE-026）。"""
    return choice("gap_fill_vad", values)


def voice_match_enabled(values: dict | None = None) -> bool:
    """文字起こしの後に、声の照合をするか（REQ-A10）。"""
    return choice("voice_match", values) == "使う"


def voice_match_command(audio, values: dict | None = None) -> list[str]:
    """声の照合のコマンド。pyannote 3.1 の環境で動かす。"""
    python = ROOT / DIAR_VENVS["3.1"] / "Scripts" / "python.exe"
    return [str(python), "src/voice_match.py", str(audio), "--threshold", f"{number('voice_threshold', values):g}"]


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
        raise SystemExit(f"{source}：「Whisper に用語集を渡す」は「{GIVE}」か「{NOT_GIVE}」で指定してください（今の値 {choice}）")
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
    if not path.exists():
        return dict(DEFAULT_MODELS)
    wb = load_workbook(path, read_only=True, data_only=True)
    if "モデル一覧" not in wb.sheetnames:
        wb.close()
        return dict(DEFAULT_MODELS)
    models = {}
    for row in wb["モデル一覧"].iter_rows(min_row=2, values_only=True):
        if row and row[0]:
            models[str(row[0]).strip()] = (str(row[1] or "").strip(), str(row[2] or "").strip(), str(row[3] or "").strip() == "使える")
    wb.close()
    return models


def pick_model(key: str, name: str, path: Path = SETTING) -> tuple[str, str]:
    """「モデル一覧」シートから、使えるモデルの (提供元, 呼び出し名) を返す。ない・「使えない」なら止める。"""
    models = model_list(path)
    if name not in models:
        raise SystemExit(f"{SETTING.name}：{key} のモデル「{name}」が「モデル一覧」シートにありません（{' / '.join(models)}）")
    provider, call, usable = models[name]
    if not usable:
        raise SystemExit(f"{SETTING.name}：{key} のモデル「{name}」は「モデル一覧」シートで「使えない」になっています")
    return provider, call


def review_agent(values: dict | None = None) -> tuple[bool, str | None, str | None, str]:
    """レビュー Agent の設定を返す：(使うか, 提供元 Claude/OpenAI, 呼び出し名, 説明)（docs/issue/issue_md/ISSUE-027）。

    呼び出し名：Claude なら Agent ツールの model（空＝書き手と同じ）、OpenAI なら API のモデル名。
    """
    values = values or load()
    use = str(values["review_agent"]).strip()
    if use not in CHOICES["review_agent"]:
        raise SystemExit(f"{SETTING.name}：「レビュー Agent を使う」は「使う」か「使わない」で指定してください（今の値 {use}）")
    if use == "使わない":
        return False, None, None, f"{SETTING.name}の設定で使わない"
    name = str(values["review_model"]).strip()
    provider, call = pick_model("review_model", name)
    if provider == "OpenAI" and (not call or call.startswith("（")):
        raise SystemExit(f"{SETTING.name}：モデル「{name}」（OpenAI）の呼び出し名に、OpenAI のモデル名を書いてください")
    return True, provider, (call or None), f"{SETTING.name}の設定で使う（{name}：{provider} {call or '書き手と同じ'}）"


def split_chars(values: dict | None = None) -> int:
    """文字起こしを区間に分けて書く基準の文字数（REQ-L01）。"""
    return number("split_chars", values)


def section_writer(path: Path = SETTING) -> str | None:
    """区間に分けて書くときの Agent のモデル（Agent ツールの model。None＝書き手と同じ）。

    「モデル一覧」で提供元が Claude の、使えるモデルだけを選べる（REQ-V05）。
    """
    name = str(load(path)["section_writer_model"]).strip()
    provider, call = pick_model("section_writer_model", name, path)
    if provider != "Claude":
        raise SystemExit(f"{SETTING.name}：section_writer_model は提供元が Claude のモデルを選んでください（今の値 {name}：{provider}）")
    return call or None


# 見込みの処理時間（REQ-P09）：工程ごとの「処理時間 ÷ 録音の長さ」。過去の記録がない工程はこの値を使う
DEFAULT_RATIOS = {"① 文字起こし": 0.8, "② 話者分離": 1.0, "区間検出（pyannote）": 0.07, "③ 抜けの補完": 0.25,
                  "④ 議事録の作成": 0.06, "⑤ 自己点検": 0.02}


def time_ratios() -> tuple[dict, dict]:
    """transcripts/*/*.timing.json と .meta.json（録音の長さ）から、工程ごとの倍率の中央値と件数を求める。"""
    import json
    import statistics

    found: dict[str, list[float]] = {}
    for f in (ROOT / "transcripts").glob("*/*.timing.json"):
        meta = f.with_name(f.name.replace(".timing.json", ".meta.json"))
        try:
            sec = json.loads(meta.read_text(encoding="utf-8")).get("audio_duration_sec")
            steps = json.loads(f.read_text(encoding="utf-8")).get("steps", [])
        except (OSError, ValueError):
            continue
        if not sec:
            continue
        for s in steps:
            if s.get("step") in DEFAULT_RATIOS and "elapsed_min" in s and s.get("returncode", 0) == 0:
                found.setdefault(s["step"], []).append(s["elapsed_min"] * 60 / sec)
    ratios = {k: (statistics.median(found[k]) if found.get(k) else v) for k, v in DEFAULT_RATIOS.items()}
    return ratios, {k: len(found.get(k, [])) for k in DEFAULT_RATIOS}


def estimate(audio_sec: float, diarize: bool, ratios: dict | None = None) -> list[tuple[str, float]]:
    """見込みの処理時間（分）：[(工程, 分), ...]。②を行わない場合は区間検出（pyannote）を入れる。"""
    ratios = ratios or time_ratios()[0]
    steps = ["① 文字起こし", "② 話者分離" if diarize else "区間検出（pyannote）", "③ 抜けの補完", "④ 議事録の作成", "⑤ 自己点検"]
    return [(s, audio_sec * ratios[s] / 60) for s in steps]


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["review"]:  # 議事録作成スキルの手順5で使う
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
