"""会議パターン（docs/design/会議パターン対応_要件定義書.md の表 P-1）。

パターンは記録者が指示で決める（AI は判定しない）。指定がなければ汎用。
会議情報ファイルの「会議の種類」欄には、記号（A〜G）・名前（定例会型 など）・記号と名前（A 定例会型）のどれで書いてもよい。
1本の録音に複数の会議があるときは、前から順に「、」区切りで書く（例：F、A）。1つだけなら全部の会議に使う。
旧名（チェックイン・ヒアリング・その他）も読める（REQ-P07）。

指示の言い方（「順番報告」「壁打ち」など）とパターンの対応は、Claude がスキル（.claude/skills/minutes/SKILL.md）の表で判断する。
ここでは、欄に書かれた記号・名前・旧名だけを機械的に読み、それ以外はエラーにする（あいまいなまま進めない）。
"""

import re

GENERIC = "汎用"
PATTERNS = {
    "A": "定例会型",
    "B": "議題討議型",
    "C": "レビュー・壁打ち型",
    "D": "ヒアリング型",
    "E": "説明・レクチャー型",
    "F": "1on1・相談型",
    "G": "報告会議型",
    GENERIC: GENERIC,
}
# パターンの定義（会議パターン対応_要件定義書の表 P-1 の「定義」。画面で種類を選ぶときに見せる）
DEFINITIONS = {
    "A": "参加者が順番に、自分の担当業務の進捗・予定・相談を報告し、短い質疑が入る会議。会議名に「定例」と付くかでは決めない",
    "B": "複数人が議題またはテーマに沿って、自由に報告・確認・議論する会議。フリーディスカッションを含む",
    "C": "記録者側が資料・仮説・要件を見せ、相手からコメント・指摘をもらう会議",
    "D": "聞き手が質問を主導し、相手から業務の内容・流れ・課題を引き出す会議。引継ぎを含む",
    "E": "説明者が自分の資料・構成に沿って説明し、聞き手が区切りごとか最後に質問する会議",
    "F": "2〜3人で、決まった議題なく相談・教わる・情報交換・雑談を行き来する会議",
    "G": "部署・チーム単位で、目標に対する成果・進捗を順番に報告し、上位者が講評する会議",
    GENERIC: "どの型にも当てはまらないとき、決めないとき。話題ごとにまとめる",
}
LEGACY = {"チェックイン": "A", "ヒアリング": "D", "その他": GENERIC}  # 旧名 → パターン
DIARIZE_BY_DEFAULT = {"B", "D"}  # 話者分離の既定が「する」のパターン（REQ-S01）
NAME_TO_CODE = {name: code for code, name in PATTERNS.items()}


def normalize(value: str | None) -> str:
    """欄の値1つを、パターンの記号（A〜G）か「汎用」にする。空欄は汎用。読めなければ ValueError。"""
    s = re.sub(r"\s+", "", (value or "")).replace("　", "")
    if not s:
        return GENERIC
    s = s.upper() if len(s) == 1 else s
    if s in PATTERNS:
        return s
    if s in NAME_TO_CODE:
        return NAME_TO_CODE[s]
    if s in LEGACY:
        return LEGACY[s]
    m = re.fullmatch(r"([A-Ga-g])[.:：)）]?(.*)", s)  # 「A 定例会型」「A:定例会型」など
    if m and (not m.group(2) or NAME_TO_CODE.get(m.group(2)) == m.group(1).upper()):
        return m.group(1).upper()
    raise ValueError(f"会議の種類「{value}」はパターンとして読めません（{' / '.join(label(c) for c in PATTERNS)}）")


def parse_list(value: str | None) -> list[str]:
    """欄の値（「、」区切り可）を、会議ごとのパターンの一覧にする。空欄は [汎用]。"""
    parts = [p for p in re.split(r"[、,，]", value or "") if p.strip()]
    return [normalize(p) for p in parts] or [GENERIC]


def for_meeting(codes: list[str], index: int) -> str:
    """index 番目（0 から）の会議のパターン。1つだけなら全部の会議に、足りなければ汎用（REQ-P08）。"""
    if len(codes) == 1:
        return codes[0]
    return codes[index] if index < len(codes) else GENERIC


def label(code: str) -> str:
    """表示名：「A 定例会型」「汎用」。"""
    return GENERIC if code == GENERIC else f"{code} {PATTERNS[code]}"


def diarize_by_default(codes: list[str]) -> bool:
    """どれか1つでも B・D があれば、録音全体に話者分離をする（REQ-S01）。"""
    return any(c in DIARIZE_BY_DEFAULT for c in codes)
