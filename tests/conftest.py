"""tests/ の pytest の共通設定（GitHub Issue #10）。"""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

os.environ["MINUTES_NO_POPUP"] = "1"  # テストでは、お知らせの窓を出さない
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(autouse=True)
def no_real_recordings(monkeypatch, tmp_path_factory):
    """一括実行のテストが、この PC にある止まったままの録音を再開しないようにする。"""
    try:
        import run_pipeline
    except ImportError:  # openpyxl のない環境
        return
    monkeypatch.setattr(run_pipeline, "TRANSCRIPTS", tmp_path_factory.mktemp("no_recordings"))


# fill_gaps.py は faster_whisper・av（audio_io.py）を読み込むが、テストする区間の計算は使わない。
# 入っていない環境（.venv-diar など）でも動くように、ないときだけ空のモジュールで代わりにする。
STUBS = {"faster_whisper": {"WhisperModel": object, "__version__": "stub"}, "av": {}}
for _name, _attrs in STUBS.items():
    if _name not in sys.modules and importlib.util.find_spec(_name) is None:
        sys.modules[_name] = types.SimpleNamespace(**_attrs)


@pytest.fixture
def av():
    """PyAV。ない環境（上の空のモジュールを含む）では飛ばす。"""
    module = pytest.importorskip("av")
    if not hasattr(module, "open"):
        pytest.skip("PyAV がない環境")
    return module
