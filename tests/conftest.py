"""tests/ の pytest の共通設定（GitHub Issue #10）。"""

import importlib.util
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# fill_gaps.py は faster_whisper・av（audio_io.py）を読み込むが、テストする区間の計算は使わない。
# 入っていない環境（.venv-diar など）でも動くように、ないときだけ空のモジュールで代わりにする。
for _name in ("faster_whisper", "av"):
    if _name not in sys.modules and importlib.util.find_spec(_name) is None:
        _stub = types.ModuleType(_name)
        _stub.WhisperModel = object
        _stub.__version__ = "stub"
        sys.modules[_name] = _stub
