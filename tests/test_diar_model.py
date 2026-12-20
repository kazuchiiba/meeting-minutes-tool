"""話者分離のモデルの選択（GitHub Issue #31。テスト指示書 5章）。モデルも録音も使わない。"""

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
from openpyxl import load_workbook

import run_pipeline
import setting

SRC = Path(setting.__file__).resolve().parent


def values(**changes) -> dict:
    return {**setting.DEFAULTS, **changes}


def test_T_D01_choice(tmp_path):
    def edited(name, edit):
        wb = load_workbook(setting.SETTING)
        edit(wb["話者分離"])
        wb.save(tmp_path / name)
        return setting.diar_model(setting.load(tmp_path / name))

    assert setting.diar_model(setting.load()) == "4.x"
    row = next(r[0].row for r in load_workbook(setting.SETTING)["話者分離"].iter_rows() if r[0].value == "diar_model")
    assert edited("no_row.xlsx", lambda ws: ws.delete_rows(row)) == "4.x"
    assert edited("blank.xlsx", lambda ws: ws.cell(row, 3, "")) == "4.x"
    for value in ("3.1", 3.1):
        assert edited("old.xlsx", lambda ws: setattr(ws.cell(row, 3), "value", value)) == "3.1"
    with pytest.raises(SystemExit, match="話者分離のモデル"):
        setting.diar_model(values(diar_model="5.0"))


# diarize.py が読み込む外部のモジュールの偽物。pyannote.audio は、読み込まれた時点の環境変数を覚える
FAKES = """
import os, sys, types
from importlib.machinery import ModuleSpec
class Finder:
    def find_spec(self, name, path=None, target=None):
        return ModuleSpec(name, self) if name == "pyannote.audio" else None
    def create_module(self, spec):
        return types.ModuleType(spec.name)
    def exec_module(self, module):
        module.Pipeline = object
        print("送信:", os.environ.get("PYANNOTE_METRICS_ENABLED"))
for name in ("pyannote", "torch", "av"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["pyannote"].__path__ = []
sys.meta_path.insert(0, Finder())
import diarize
"""


def test_T_D02_metrics_off():
    env = {**os.environ, "PYANNOTE_METRICS_ENABLED": "1", "PYTHONPATH": str(SRC), "PYTHONUTF8": "1"}
    out = subprocess.run([sys.executable, "-c", FAKES], env=env, capture_output=True, text=True, encoding="utf-8", check=False)
    assert out.stdout.strip() == "送信: 0", out.stderr


class FakePipeline:
    calls = []

    @classmethod
    def from_pretrained(cls, name, **kwargs):
        cls.calls.append((name, sorted(kwargs)))
        return cls()

    def __init__(self):
        self._segmentation = types.SimpleNamespace(duration=10.0, step=None)
        self.params = {"clustering": {"min_cluster_size": 12}}

    def parameters(self, instantiated):
        return self.params

    def instantiate(self, params):
        self.params = params

    def to(self, device):
        pass


def test_T_D03_load_pipeline(monkeypatch):
    monkeypatch.setenv("PYANNOTE_METRICS_ENABLED", "0")  # diarize の読み込みで変わる値を、テストの後に戻す
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(device=str))
    monkeypatch.setitem(sys.modules, "pyannote", types.ModuleType("pyannote"))
    monkeypatch.setitem(sys.modules, "pyannote.audio", types.SimpleNamespace(Pipeline=FakePipeline))
    monkeypatch.delitem(sys.modules, "diarize", raising=False)
    import diarize

    monkeypatch.delitem(sys.modules, "diarize")
    FakePipeline.calls.clear()
    old, old_size = diarize.load_pipeline("pyannote/speaker-diarization-3.1", 3, 0.2, None)
    new, new_size = diarize.load_pipeline("pyannote/speaker-diarization-community-1", 4, 0.2, None)
    assert FakePipeline.calls == [("pyannote/speaker-diarization-3.1", ["use_auth_token"]),
                                  ("pyannote/speaker-diarization-community-1", ["token"])]
    assert (old._segmentation.step, old_size, old.params["clustering"]["min_cluster_size"]) == (2.0, 6, 6)
    assert (new._segmentation.step, new_size, new.params["clustering"]["min_cluster_size"]) == (2.0, None, 12)


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """run_pipeline を、一時フォルダで、工程を実行せずに動かす。呼ばれたコマンドを返す関数を渡す。"""
    audio = tmp_path / "input" / "会議.m4a"
    audio.parent.mkdir()
    audio.touch()
    audio.with_name("会議.会議情報.txt").write_text("話者分離: する\n", encoding="utf-8")
    stem = tmp_path / "out" / "会議"
    stem.parent.mkdir()
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(run_pipeline, "ROOT", tmp_path)
    monkeypatch.setattr(run_pipeline, "transcript_stem", lambda name: stem.with_name(name))
    monkeypatch.setattr(run_pipeline, "print_estimate", lambda *a: None)
    monkeypatch.setattr(run_pipeline, "keep_awake", lambda on, values=None: None)
    monkeypatch.setattr(run_pipeline.subprocess, "run", fake_run)

    def start(model: str, *venvs: str) -> list:
        for venv in venvs:
            python = tmp_path / venv / "Scripts" / "python.exe"
            python.parent.mkdir(parents=True)
            python.touch()
        for module in (setting, run_pipeline):
            monkeypatch.setattr(module, "load", lambda: values(diar_model=model))
        monkeypatch.setattr(sys, "argv", ["run_pipeline.py", str(audio), "--speakers", "2"])
        run_pipeline.main()
        return commands

    start.commands, start.timing = commands, stem.with_name("会議.timing.json")
    return start


@pytest.mark.parametrize("model, other, only", [("4.x", "3.1", ".venv-diar"), ("3.1", "4.x", ".venv-diar4")])
def test_T_D04_missing_venv(pipeline, model, other, only):
    with pytest.raises(SystemExit) as stop:
        pipeline(model, only)
    assert pipeline.commands == []
    assert "環境の作り方" in str(stop.value) and other in str(stop.value)
    assert "\n## 環境の作り方" in (SRC.parent / "README.md").read_text(encoding="utf-8")  # 案内先の見出しがある


@pytest.mark.parametrize("model, venv", [("4.x", ".venv-diar4"), ("3.1", ".venv-diar")])
def test_T_D05_run(pipeline, model, venv):
    diarize = pipeline(model, ".venv-diar", ".venv-diar4")[1]
    assert Path(diarize[0]).parts[-3] == venv
    assert diarize[diarize.index("--model") + 1] == model
    assert json.loads(pipeline.timing.read_text(encoding="utf-8"))["diar_model"] == model


def test_T_D06_min_cluster_size(capsys):
    assert setting.diarize_args(values(diar_model="3.1", diar_min_cluster_size=5))[-2:] == ["--min-cluster-size", "5"]
    assert capsys.readouterr().out == ""
    assert "--min-cluster-size" not in setting.diarize_args(values(diar_model="4.x", diar_min_cluster_size=5))
    assert "使いません" in capsys.readouterr().out
