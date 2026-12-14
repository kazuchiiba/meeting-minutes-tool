"""決定台帳の約束の検査のテスト（テスト指示書 T-M26・T-M27。GitHub Issue #29）。

Alloy を動かすテストは Java が要り、時間もかかる（全部で約2分半）。CI の「Alloyの検査」ジョブが
環境変数 RUN_ALLOY=1 を付けて動かす。手元で動かすときも RUN_ALLOY=1 を付ける。
出力の読み方のテスト（T-M27 の後半）は、いつも動く。
"""

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_alloy", ROOT / "tools" / "run_alloy.py")
ra = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ra)

MODEL = ROOT / "docs" / "verification" / "decision_ledger.als"
needs_alloy = pytest.mark.skipif(not os.environ.get("RUN_ALLOY"), reason="Alloy を動かすテストは RUN_ALLOY=1 のときだけ（CI の「Alloyの検査」）")

# Alloy 6.2.0 の exec が出す行の形
OUTPUT = """00. check NoCycle                  0       UNSAT
01. check Broken                   0    1/1     SAT
02. run   TodoCanFinish            0    1/1     SAT
03. run   Never                    0       UNSAT
"""


def test_T_M27_judge_reads_alloy_output():
    assert ra.judge(OUTPUT) == [
        ("check", "NoCycle", "UNSAT", True),
        ("check", "Broken", "SAT", False),
        ("run", "TodoCanFinish", "SAT", True),
        ("run", "Never", "UNSAT", False),
    ]
    assert ra.judge("Picked up JAVA_TOOL_OPTIONS: ...\n") == []


@needs_alloy
def test_T_M26_all_checks_pass(capsys):
    assert ra.main([str(MODEL)]) == 0
    out = capsys.readouterr().out
    assert "不合格" not in out
    # 表 M-7 の P1〜P10・R1〜R6 の 16 の検査が全部動いている
    assert out.count("  合格  ") == 16  # jar のハッシュは alloy_jar() が確かめている


# 外す決まり（モデルで「rule:名前」の印を付けた行）と、それで不合格になるはずの検査
MUTATIONS = {"same_kind": "ReplaceForwardSameKind", "replaced_final": "ReplacedIsFinal"}


@needs_alloy
@pytest.mark.parametrize(("name", "command"), MUTATIONS.items())
def test_T_M27_removed_rule_is_caught(tmp_path, name, command):
    lines = MODEL.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if f"rule:{name}" not in line]
    assert len(kept) == len(lines) - 1, f"rule:{name} の印がモデルに1行だけあるはず"
    mutant = tmp_path / f"mutant_{name}.als"
    mutant.write_text("".join(kept), encoding="utf-8")
    assert ra.main([str(mutant), "--command", command]) == 1
