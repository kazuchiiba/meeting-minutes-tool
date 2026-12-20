"""秒と時刻の文字（`00:01:02`・SRT の `00:01:02,500`）の変換（GitHub Issue #19）。

文字起こし・話者分離・照合の各環境（.venv・.venv-diar・.venv-diar4）から読むので、標準ライブラリだけを使う。
"""


def fmt_ts(sec: float, srt: bool = False) -> str:
    """秒を `HH:MM:SS` にする（秒未満は切り捨て）。srt なら SRT の `HH:MM:SS,mmm`。"""
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    if srt:
        return f"{h:02}:{m:02}:{s:02},{int((sec - int(sec)) * 1000):03}"
    return f"{h:02}:{m:02}:{s:02}"


def to_sec(text: str) -> float:
    """`1:02:03`・`22:45`・`1365`・`00:00:01,500`・`0:0:3.2` を秒にする。"""
    sec = 0.0
    for part in text.strip().replace(",", ".").split(":"):
        sec = sec * 60 + float(part)
    return sec
