"""コードの整理（要件定義書 14章、テスト指示書 T-Y01〜T-Y08・T-Y10。GitHub Issue #19）。

時刻の変換と議事録 md の読み分けを1か所にまとめたこと、テキストの取り込みの読み取り、抜けの補完の記録の説明、
録音の読み取りの失敗の扱い、一括実行の出力の文字コードを確かめる。
"""

import ast
import os
import re
import subprocess
import sys
import types
import wave
from pathlib import Path

import pytest

import check_coverage
import check_evidence
import import_text
import meeting_info
import split_transcript
from timecode import fmt_ts, to_sec

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize(("sec", "text", "srt"), [
    (0, "00:00:00", "00:00:00,000"),
    (59.99, "00:00:59", "00:00:59,990"),
    (61.5, "00:01:01", "00:01:01,500"),
    (3661.25, "01:01:01", "01:01:01,250"),
    (36000, "10:00:00", "10:00:00,000"),
])
def test_T_Y01_秒を時刻の文字にする(sec, text, srt):
    assert fmt_ts(sec) == text
    assert fmt_ts(sec, srt=True) == srt
    assert split_transcript.fmt(sec) == text
    assert split_transcript.fmt(None) == "--:--:--"


def test_T_Y02_時刻の変換を自前で書いていない():
    """秒と時刻の変換（3600 を使う計算、60 を掛けて足す計算、fmt_ts などの定義）が timecode.py の外にない。"""
    found = []
    for path in sorted(SRC.glob("*.py")):
        if path.name == "timecode.py":
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#")[0]
            if "=>" in code:  # 画面の中で動く JavaScript（app.py）。ブラウザで動くので Python の関数は使えない
                continue
            if re.search(r"\b3600\b|\*\s*60\s*\+|def (fmt_ts|to_sec|parse_ts)\b", code):
                found.append(f"{path.name}:{no}: {line.strip()}")
    assert not found, "\n".join(found)


@pytest.mark.parametrize(("text", "sec"), [
    ("1365", 1365),
    ("22:45", 1365),
    ("1:02:03", 3723),
    ("00:00:01,500", 1.5),
    ("00:00:01.500", 1.5),
    ("0:0:3.2", 3.2),
    (" 00:01:02,250 ", 62.25),
])
def test_T_Y03_時刻の文字を秒にする(text, sec):
    assert to_sec(text) == pytest.approx(sec)
    assert fmt_ts(to_sec(text)) == fmt_ts(sec)


def test_T_Y04_VTTを読む():
    vtt = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:05.000\n<v Aさん>おはようございます。</v>\n\n"
        "00:00:05.500 --> 00:00:09.000\nBさん: 始めましょう。\n\n"
        "メモだけの区切り\n\n"
        "00:00:09.000 --> 00:00:10.000\n<v Cさん></v>\n"
    )
    assert import_text.parse_vtt(vtt) == [
        {"start": 1.0, "end": 5.0, "speaker": "Aさん", "text": "おはようございます。"},
        {"start": 5.5, "end": 9.0, "speaker": "Bさん", "text": "始めましょう。"},
    ]


def test_T_Y04_NotionやTeamsの行を読む():
    lines = [
        "# 見出しは読まない",
        "[00:01:02] Aさん: 一つ目です。",
        "Bさん  1:10",
        "見出し行に続く本文、",
        "その続き。",
        "Cさん：時刻のない発言。",
        "0:0:0.0 --> 0:0:3.2",
        "Dさん",
        "旧形式の本文。",
        "- 話者のない本文。",
    ]
    rows = import_text.parse_lines(lines)
    assert [(r["start"], r["end"], r["speaker"], r["text"]) for r in rows] == [
        (62.0, None, "Aさん", "一つ目です。"),
        (70.0, None, "Bさん", "見出し行に続く本文、 その続き。"),
        (None, None, "Cさん", "時刻のない発言。"),
        (0.0, 3.2, "Dさん", "旧形式の本文。"),
        (None, None, "", "話者のない本文。"),
    ]
    import_text.fill_end(rows)
    assert [r["end"] for r in rows] == [70.0, 100.0, None, 3.2, None]  # 次の行に開始時刻がなければ30秒後
    assert import_text.readable(rows[:1]) == "[00:01:02] Aさん: 一つ目です。\n"


MINUTES = """# 第1回 定例
【会議要旨】
- 方針を決めた。
- なし
【決定事項】
- 来月から始める。
【会議内容】
## 1. 進め方
### 補足
- 週に1回集まる。
| 表 | 対象外 |
# 第2回 定例
【TODO】
- 資料を作る（担当：A）
"""


def test_T_Y05_議事録mdの読み分けが1か所():
    kinds = [(kind, s) for _, kind, s in check_coverage.md_lines(MINUTES)]
    assert kinds[:4] == [("title", "第1回 定例"), ("section", "【会議要旨】"), ("line", "- 方針を決めた。"), ("line", "- なし")]
    assert ("heading", "1. 進め方") in kinds and ("sub", "### 補足") in kinds
    meetings = check_coverage.split_meetings(MINUTES)
    assert [m["title"] for m in meetings] == ["第1回 定例", "第2回 定例"]
    assert meetings[0]["fields"]["【会議要旨】"] == ["方針を決めた。"] and meetings[0]["headings"] == ["1. 進め方"]
    assert meetings[1]["fields"]["【TODO】"] == ["資料を作る（担当：A）"]
    assert [(r["line"], r["section"], r["text"]) for r in check_evidence.minutes_lines(MINUTES)] == [
        (3, "【会議要旨】", "方針を決めた。"),
        (6, "【決定事項】", "来月から始める。"),
        (10, "1. 進め方", "- 週に1回集まる。"),
        (14, "【TODO】", "資料を作る（担当：A）"),
    ]
    # 欄の見分け方を、点検のほかのファイルで書き直していない。Word の出力（make_docx.py）は、字下げ・表・注記も
    # 読むため別に持つ（仕様書「コードの整理」）
    other = [p.name for p in SRC.glob("*.py")
             if p.name not in ("check_coverage.py", "make_docx.py") and "【[^】]{1,10}】" in p.read_text(encoding="utf-8")]
    assert not other, other


def test_T_Y06_抜けの補完の記録が実際の動きと合う():
    code = (SRC / "fill_gaps.py").read_text(encoding="utf-8")
    assert re.findall(r"vad_filter=(\w+)", code) == ["False"]  # 再文字起こしは VAD なしの1か所だけ
    assert "VAD ありで" not in code
    rule = code[code.index('"rule": ('):code.index('"spans"')]
    assert rule.count("VAD なしで再文字起こし") == 2  # 話者分離あり・なしの両方の説明


def write_wav(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))
    return path


@pytest.fixture
def av():
    """PyAV。ない環境（conftest.py の空のモジュールを含む）では飛ばす。"""
    module = pytest.importorskip("av")
    if not hasattr(module, "open"):
        pytest.skip("PyAV がない環境")
    return module


def test_T_Y07_録音を読めないときはNone(tmp_path, monkeypatch, av):
    assert meeting_info.probe(tmp_path / "ない.m4a") is None
    broken = tmp_path / "x.m4a"
    broken.write_bytes(b"not audio" * 100)
    assert meeting_info.probe(broken) is None
    assert meeting_info.audio_seconds(broken) is None
    assert meeting_info.recording_time(broken) is None
    good = write_wav(tmp_path / "y.wav", 2.0)
    assert meeting_info.audio_seconds(good) == pytest.approx(2.0, abs=0.05)
    assert meeting_info.recording_time(good) is None  # 開始日時の記録がない
    monkeypatch.setitem(sys.modules, "av", None)  # PyAV がない環境
    assert meeting_info.probe(good) is None
    monkeypatch.setitem(sys.modules, "av", types.SimpleNamespace())  # テストの空のモジュール（conftest.py）
    assert meeting_info.probe(good) is None


def test_T_Y07_タグの文字コードが読めなくても長さは読む(tmp_path, monkeypatch, av):
    good = write_wav(tmp_path / "y.wav", 1.0)
    real_open = av.open

    class BadTags:
        def __init__(self, container):
            self.container = container

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.container.close()

        def __getattr__(self, name):
            if name == "metadata":
                raise UnicodeDecodeError("utf-8", b"\x82", 0, 1, "invalid start byte")
            return getattr(self.container, name)

    monkeypatch.setattr(av, "open", lambda *a, **k: BadTags(real_open(*a, **k)))
    assert meeting_info.probe(good) == (pytest.approx(1.0, abs=0.05), None)


def test_T_Y07_想定外の誤りは隠さない(tmp_path, monkeypatch, av):
    good = write_wav(tmp_path / "y.wav", 1.0)

    def broken_open(*_args, **_kwargs):
        raise RuntimeError("想定外")

    monkeypatch.setattr(av, "open", broken_open)
    with pytest.raises(RuntimeError, match="想定外"):
        meeting_info.audio_seconds(good)


def test_T_Y08_一括実行の出力はUTF8():
    """出力先の文字コードが Shift-JIS（cp932）でも、工程の入り口（step_main）を通る一括実行は UTF-8 で書く。"""
    env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0", "PYTHONPATH": str(SRC)}
    done = subprocess.run([sys.executable, str(SRC / "run_pipeline.py")], env=env, capture_output=True, check=False)
    assert done.returncode == 2  # 使い方の誤り
    assert "音声ファイルかテキストファイルを指定してください" in done.stderr.decode("utf-8")


def test_T_Y08_録音ステータスの表示もUTF8(tmp_path):
    env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0", "PYTHONPATH": str(SRC)}
    done = subprocess.run([sys.executable, str(SRC / "run_status.py")], env=env, capture_output=True, check=False)
    assert done.returncode == 2
    assert "録音の名前か --all を指定してください" in done.stderr.decode("utf-8")


def test_T_Y08_文字コードの設定し直しは1か所():
    found = [p.name for p in sorted(SRC.glob("*.py")) for line in p.read_text(encoding="utf-8").splitlines() if ".reconfigure(" in line]
    assert found == ["errors.py"], found


def branches(func: ast.AST) -> int:
    """関数の分岐の数（要件定義書 REQ-Y09）：if・for・while・except・式の if・and/or の数と、内包表記の for と if の数に、1を足したもの。
    関数の中で定義した関数（入れ子）は、外の関数には数えない。"""
    count = 1
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler)):
            count += 1
        elif isinstance(node, ast.BoolOp):
            count += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            count += 1 + len(node.ifs)
        stack.extend(ast.iter_child_nodes(node))
    return count


def test_T_Y10_一括実行のどの関数も分岐が20以下():
    tree = ast.parse((SRC / "run_pipeline.py").read_text(encoding="utf-8"))
    counts = {f.name: branches(f) for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert {"run", "start_point"} <= set(counts)  # ファイルを読めている
    assert not {name: n for name, n in counts.items() if n > 20}, counts
    nested = ast.parse("def f(x):\n    def g():\n        if x: pass\n    return [a for a in x if a] if x and x else None")
    assert branches(nested.body[0]) == 1 + 2 + 1 + 1  # 内包表記の for と if、式の if、and。入れ子の g は数えない
