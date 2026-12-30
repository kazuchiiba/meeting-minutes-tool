"""会議情報ファイル（INPUT/<名前>.会議情報.txt）のひな形作成と読み込み。

記録者が議事録作成の前に記入する（docs/issue/issue_md/ISSUE-001・008）。予定表とは連携しない。
会議名は記録者が決める。既定値は入力ファイル名（音声ファイル名、テキスト入力ならテキストファイル名。拡張子なし）。
記録者が会議名を書き換えていれば、議事録のタイトルにその名前を使う。既定値のままなら【会議要旨】からタイトルを付ける（REQ-F03）。
日時の既定値は「2026年12月12日(土) 16:30-17:00(仮)」の形。録音ファイルに記録された開始日時と録音の長さから求める。
求められなければ時刻を「XX:XX-XX:XX」にする（REQ-F04・F05）。
会議の種類はパターン（src/patterns.py）。空欄なら汎用（AI は判定しない。REQ-P03）。
話者対応表が空欄の場合は、議事録作成の前に Claude が文字起こしから推定して「（AI推定）」付きで書き込む。

使い方:
    .venv/Scripts/python src/meeting_info.py init INPUT/<名前>.m4a --participants C,A [--recorder A]
    .venv/Scripts/python src/meeting_info.py show INPUT/<名前>.m4a
"""

import argparse
import json
import re
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from errors import ToolError, step_main
from timecode import to_sec

ROOT = Path(__file__).resolve().parent.parent
WEEKDAYS = "月火水木金土日"
FIELDS = ["会議名", "日時", "場所", "会議の種類", "会議体", "記録者", "参加者", "資料", "会議の開始位置", "会議の終了位置", "話者分離", "Whisperに用語集を渡す", "Whisperに渡す追加の語"]
UNKNOWN_TIME = "XX:XX-XX:XX"


def info_path(audio: Path) -> Path:
    return audio.with_name(f"{audio.stem}.会議情報.txt")


def format_day(d: date) -> str:
    return f"{d.year}年{d.month:02}月{d.day:02}日({WEEKDAYS[d.weekday()]})"


def probe(audio: Path) -> tuple[float, str | None] | None:
    """録音の長さ（秒）と、録音に記録された開始日時の文字（なければ None）を1回開いて読む。
    ファイルがない・音声として読めない・PyAV がないときは None（GitHub Issue #19）。
    ファイルの更新日時と大きさが同じ間は、一度読んだ値を使う（REQ-U37）。"""
    if not audio or not audio.exists():
        return None
    try:
        import av

        unreadable = (av.FFmpegError, OSError)  # 音声として読めない・開けない
    except (ImportError, AttributeError):  # PyAV のない環境（テストの空のモジュールを含む）
        return None
    try:
        stat = audio.stat()
        return _read_recording(str(audio), stat.st_mtime_ns, stat.st_size)
    except unreadable:
        return None


@lru_cache(maxsize=512)
def _read_recording(path: str, _mtime: int, _size: int) -> tuple[float, str | None]:
    """probe の中身。例外は覚えないので、読めなかった録音は次も調べる。"""
    import av

    with av.open(path) as c:
        seconds = (c.duration or 0) / 1_000_000
        try:
            created = c.metadata.get("creation_time") or next(
                (s.metadata.get("creation_time") for s in c.streams if s.metadata.get("creation_time")), None)
        except ValueError:  # 文字コードの読めないタグ（UnicodeDecodeError）。長さは使い、開始日時はないものとする
            created = None
        return seconds, created


def audio_seconds(audio: Path) -> float | None:
    """録音の長さ（秒）。読めなければ None。"""
    info = probe(audio)
    return (info[0] or None) if info else None


def local_time(utc: datetime, values: dict | None = None) -> datetime:
    """UTC の日時を、setting.xlsx の時差（timezone_hours）の日時にする（REQ-V15）。"""
    from setting import number  # 照合（.venv-diar）もこのファイルを読む。openpyxl がない環境でも起動するよう、ここで読む（REQ-A12）

    return utc.astimezone(timezone(timedelta(hours=number("timezone_hours", values))))


def recording_time(audio: Path) -> tuple[datetime, float] | None:
    """録音ファイルに記録された開始日時（日本時間）と録音の長さ（秒）。読めなければ None。"""
    info = probe(audio)
    if not info:
        return None
    seconds, created = info
    if not created:
        return None
    try:
        start = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if start.year < 2000:  # 1904年・1970年など、記録されていないときの値
        return None
    return local_time(start), seconds


def default_datetime(audio: Path) -> str:
    """日時の既定値：録音の開始日時と長さから「YYYY年MM月DD日(曜) HH:MM-HH:MM(仮)」。
    求められなければ、ファイル名の日付と「XX:XX-XX:XX」。日付もなければ空欄。"""
    rec = recording_time(audio)
    if rec:
        start, seconds = rec
        end = start + timedelta(seconds=seconds)
        return f"{format_day(start.date())} {start:%H:%M}-{end:%H:%M}(仮)"
    m = re.match(r"(\d{4})(\d{2})(\d{2})", audio.stem)
    if m:
        try:
            return f"{format_day(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))} {UNKNOWN_TIME}"
        except ValueError:
            pass
    return ""


def template(audio: Path, participants: list[str], recorder: str, values: dict | None = None) -> str:
    """会議情報ファイルの本文。説明は「#」の行に分け、値の欄はコロンの後ろだけにする。

    values：既存のファイルから読んだ値（parse の結果）。指定すると記入済みの値と話者対応表を引き継ぐ。
    """
    v = values or {}
    from patterns import PATTERNS, label

    day = default_datetime(audio)

    def joined(x) -> str:
        return "、".join(x) if isinstance(x, list) else (x or "")

    lines = [
        "# 会議情報（議事録作成の前に記録者が記入する）",
        "# 「#」で始まる行は説明。値はコロン（:）の後ろに書く。空欄の項目は議事録でも空欄になる。",
        "",
        "# 議事録の題名（既定は入力ファイル名。書き換えるとその名前が題名になる。既定のままなら AI が会議の要旨から付ける）",
        f"会議名: {v.get('会議名') or audio.stem}",
        "# 「(仮)」は録音ファイルの記録から求めた時刻。分からない時刻は XX:XX-XX:XX",
        f"日時: {v.get('日時') or day}",
        f"場所: {v.get('場所', '')}",
        f"# {' / '.join(label(c) for c in PATTERNS)}（記号だけでもよい。空欄なら汎用）",
        "# 1つの録音に会議が複数あるときは、前から順に「、」区切りで（例：F、A）。1つだけなら全部の会議に使う",
        f"会議の種類: {v.get('会議の種類', '')}",
        "# どの会議体の会議か（任意）。議事録の Word のひな形が会議体で決まる。空欄なら、保管してある所の会議体か、共通のひな形",
        f"会議体: {v.get('会議体', '')}",
        f"記録者: {v.get('記録者') or recorder}",
        "# 氏名を「、」区切りで（所属は用語集の「人名」シートから付く）",
        f"参加者: {joined(v.get('参加者')) or joined(participants)}",
        f"資料: {v.get('資料', '')}",
        "",
        "# 以下は処理の設定。空欄なら setting/setting.xlsx の設定に従う（この会議だけ変えるときに書く）",
        "# 録音の中で会議が始まる位置と終わる位置（例：4:40、1:02:30。時計の時刻ではなく、再生したときの時間）",
        "# 書くと、その前後の雑音から作られたらしい文を議事録に渡さない。空欄なら録音全体を会議中とみなす",
        f"会議の開始位置: {v.get('会議の開始位置', '')}",
        f"会議の終了位置: {v.get('会議の終了位置', '')}",
        "# する / しない",
        f"話者分離: {v.get('話者分離', '')}",
        "# 渡す / 渡さない",
        f"Whisperに用語集を渡す: {v.get('Whisperに用語集を渡す', '')}",
        "# この会議で出てきそうな固有名詞などを「、」区切りで（任意）",
        f"Whisperに渡す追加の語: {v.get('Whisperに渡す追加の語', '')}",
        "",
        "# 話者対応表（「SPEAKER_00: 氏名」の形で1行ずつ）。話者分離をしない場合は不要",
        "# 空欄なら議事録作成の前に AI が推定して「（AI推定）」付きで記入する",
        "# 話者ごとの発言例は .venv/Scripts/python src/speaker_samples.py transcripts/<名前>/<名前>.json で確認できる",
        "[話者対応表]",
    ]
    lines += [f"{k}: {val}" for k, val in (v.get("話者対応表") or {}).items()]
    return "\n".join(lines) + "\n"


def parse(text: str) -> dict:
    info = {k: "" for k in FIELDS}
    info["話者対応表"] = {}
    in_map = False
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s == "[話者対応表]":
            in_map = True
            continue
        key, _, value = s.partition(":")
        key, value = key.strip(), value.strip()
        if in_map:
            if key:
                info["話者対応表"][key] = value
        elif key in FIELDS:
            # ひな形の説明書き（「（空欄なら…）」など）は値として扱わない。値の後ろに残っていても除く
            if key != "会議体":  # 会議体は後から足した欄で、値の後ろに説明が付いたことはない。名前に（任意参加）などが入ることがある
                value = re.sub(r"\s*（[^）]*(空欄なら|から1つ|任意)[^）]*）", "", value).strip()
            info[key] = value
    info["参加者"] = [p.strip() for p in re.split(r"[、,]", info["参加者"]) if p.strip()]
    return info


def position(value: str, field: str) -> float | None:
    """録音の中の位置（「分:秒」か「時:分:秒」）を秒にする。空欄なら None。"""
    if not value:
        return None
    if not re.fullmatch(r"\d{1,2}:[0-5]\d(:[0-5]\d)?", value := value.replace("：", ":")):
        raise ToolError("U202", f"会議情報ファイル：「{field}」は「4:40」「1:02:30」の形で書いてください（今の値 {value}）")
    return to_sec(value)


def meeting_range(path: Path) -> tuple[float | None, float | None]:
    """会議情報ファイルの、録音の中の会議の開始・終了（秒）。ファイルがない・空欄なら None（REQ-N07）。"""
    if not path.exists():
        return None, None
    info = parse(path.read_text(encoding="utf-8"))
    start, end = (position(info[f], f) for f in ("会議の開始位置", "会議の終了位置"))
    if start is not None and end is not None and start >= end:
        raise ToolError("U203", "会議情報ファイル：「会議の終了位置」は「会議の開始位置」より後にしてください")
    return start, end


def check_meeting_range(path: Path, seconds: float | None) -> None:
    """会議の開始・終了を読み取った結果を知らせる。録音の長さより後なら、時計の時刻の書き間違いとみて止まる。"""
    start, end = meeting_range(path)
    if start is None and end is None:
        return
    if seconds and max(start or 0, end or 0) > seconds:
        raise ToolError("U203", "会議情報ファイル：「会議の開始位置」「会議の終了位置」が録音の長さ"
                                f"（{seconds / 60:.0f}分）を超えています。時計の時刻ではなく、録音を再生したときの時間を書いてください")
    before = f"録音の最初の {start / 60:.1f}分" if start else ""
    after = f"録音の {end / 60:.1f}分 より後" if end is not None else ""
    print(f"会議の前後とみなす部分：{'、'.join(x for x in (before, after) if x) or 'なし'}（作られた文らしい文を議事録に渡しません）", flush=True)


def table_name(value: str) -> str:
    """話者対応表の値から氏名の部分だけを取り出す（「A（AI推定）」→「A」。「不明」は空にする）。"""
    name = re.split(r"[（(]", value or "")[0].strip()
    return "" if name == "不明" else name


SPLIT = re.compile(r".+-\d+")  # 2人以上の声が入っていた話者を、声で分けた記号（SPEAKER_01-1 など。REQ-A13）


def update_table(text: str, table: dict[str, str]) -> str:
    """会議情報ファイルの話者対応表に、声で確認した氏名を入れる。記録者が書いた行は変えない（REQ-A09）。

    確定を取り消した話者記号（table の値が空）は、前に声で確認した行だけを空欄に戻す。
    声で分けた記号（SPLIT）は、氏名が決まっていなくても行を足し、table にない前の記号の行は除く。
    """
    head, mark, tail = text.partition("[話者対応表]")
    if not mark:
        return text
    rest, lines = dict(table), []
    for line in tail.strip("\n").splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if SPLIT.fullmatch(key) and key not in table and (not value or "声で確認" in value):
            continue
        new = rest.pop(key, None)
        if (new and (not value or "AI推定" in value)) or (new is not None and "声で確認" in value):
            line = f"{key}: {new}"
        lines.append(line)
    lines += [f"{k}: {v}" for k, v in sorted(rest.items()) if v or SPLIT.fullmatch(k)]
    return f"{head}{mark}\n" + "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("audio", type=Path)
    i.add_argument("--participants", default="")
    i.add_argument("--recorder", default="A")
    f = sub.add_parser("reformat", help="既存の会議情報ファイルを今のひな形の形に直す（記入済みの値は引き継ぐ）")
    f.add_argument("audio", type=Path)
    s = sub.add_parser("show")
    s.add_argument("audio", type=Path)
    args = parser.parse_args()

    path = info_path(args.audio)
    if args.cmd == "init":
        if path.exists():
            print(f"既にあります（上書きしません）：{path}")
        else:
            path.write_text(template(args.audio, [p for p in re.split(r"[、,]", args.participants) if p], args.recorder),
                            encoding="utf-8")
            print(f"作成しました：{path}")
        return

    if args.cmd == "reformat":
        values = parse(path.read_text(encoding="utf-8"))
        path.write_text(template(args.audio, values["参加者"], values["記録者"] or "A", values), encoding="utf-8")
        print(f"今の形に直しました：{path}")
        return

    if not path.exists():
        raise ToolError("U201", f"会議情報ファイルがありません：{path}（init で作成し、記録者に記入してもらう）")
    info = parse(path.read_text(encoding="utf-8"))
    if not info["会議名"]:
        info["会議名"] = args.audio.stem  # 空欄なら入力ファイル名を使う
    print(json.dumps(info, ensure_ascii=False, indent=1))
    if not info["参加者"]:
        print("未記入：参加者（記録者に確認する）")
    from patterns import label, parse_list
    from setting import diarize_enabled

    try:
        codes = parse_list(info["会議の種類"])
    except ValueError as e:
        raise ToolError("U205", f"会議情報ファイル：{e}（記録者に確認する）")
    print(f"会議の種類（パターン）：{'、'.join(label(c) for c in codes)}{'' if info['会議の種類'] else '（空欄のため汎用）'}")
    edited = info["会議名"] != args.audio.stem
    print(f"タイトル：{'記録者が付けた会議名を使う' if edited else '会議名が既定のまま（【会議要旨】から付ける）'}")
    if not re.search(r"\d{1,2}:\d{2}|XX:XX", info["日時"]):
        print(f"日時に時刻がない：{default_datetime(args.audio) or UNKNOWN_TIME}（録音ファイルの記録から。議事録ではこの形で書く）")

    diarize, reason = diarize_enabled(path)
    print(f"話者分離（pyannote）：{'する' if diarize else 'しない'}（{reason}）")
    if not diarize:
        print("話者分離なし：話者対応表は使わない（Claude が発言内容から発言者を推定する）")
    elif not info["話者対応表"] or any(not v for v in info["話者対応表"].values()):
        print("話者対応表が未記入（Claude が推定して「（AI推定）」付きで記入し、該当の発言者に【推定】を付ける）")


if __name__ == "__main__":
    step_main(main)
