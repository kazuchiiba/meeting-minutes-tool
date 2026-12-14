"""Alloy のモデルの検査を全部実行する（要件定義書 REQ-M25〜M27。GitHub Issue #29）。

    python tools/run_alloy.py                      # docs/verification/ の .als を全部
    python tools/run_alloy.py docs/verification/decision_ledger.als
    python tools/run_alloy.py docs/verification/decision_ledger.als --command NoCycle   # 1つだけ

check は「反例なし（UNSAT）」、run は「例あり（SAT）」なら合格。1つでも外れれば終了コード 1。
Alloy の jar は版を固定し、ハッシュを確かめてから使う。手元になければ Maven Central から取って、
ユーザーのキャッシュ（~/.cache/alloy/）に置く。環境変数 ALLOY_JAR で置き場所を指定してもよい。
Java（17 以上）が要る。
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOY_VERSION = "6.2.0"
ALLOY_SHA256 = "6037cbeee0e8423c1c468447ed10f5fcf2f2743a2ffc39cb1c81f2905c0fdb9d"
ALLOY_URL = ("https://repo1.maven.org/maven2/org/alloytools/org.alloytools.alloy.dist/"
             f"{ALLOY_VERSION}/org.alloytools.alloy.dist-{ALLOY_VERSION}.jar")
# 命令の種類と Alloy の答えごとの、表示と合否
LABEL = {("check", "UNSAT"): ("反例なし", True), ("check", "SAT"): ("反例あり", False),
         ("run", "SAT"): ("例あり", True), ("run", "UNSAT"): ("例なし", False)}
# モデルの中の命令（check・run）の行
COMMAND_LINE = re.compile(r"^\s*(check|run)\s+\w", re.MULTILINE)
# Alloy の exec が1つの命令ごとに出す行：「00. check NoCycle   0   UNSAT」「10. run Todo   0   1/1   SAT」
RESULT_LINE = re.compile(r"^\s*\d+\.\s+(check|run)\s+(\S+)\s.*?\b(UNSAT|SAT)\s*$")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def alloy_jar() -> Path:
    """ハッシュの合った Alloy の jar の場所。なければ取ってくる。ハッシュが違えば止める。"""
    jar = Path(os.environ.get("ALLOY_JAR") or Path.home() / ".cache" / "alloy" / f"alloy-{ALLOY_VERSION}.jar")
    if not jar.exists():
        jar.parent.mkdir(parents=True, exist_ok=True)
        print(f"Alloy {ALLOY_VERSION} を取ってきます：{ALLOY_URL}")
        part = jar.with_name(jar.name + ".part")  # 途中で切れても、壊れた jar を残さない
        with urllib.request.urlopen(ALLOY_URL) as res, open(part, "wb") as out:
            shutil.copyfileobj(res, out)
        part.replace(jar)
    if sha256(jar) != ALLOY_SHA256:
        sys.exit(f"Alloy の jar のハッシュが違います（{jar}）。別の場所へ移してから、もう一度実行してください")
    return jar


def judge(output: str) -> list[tuple[str, str, str, bool]]:
    """Alloy の出力から（種類, 名前, 結果, 合格か）の一覧を作る。"""
    results = []
    for line in output.splitlines():
        m = RESULT_LINE.match(line)
        if m:
            kind, name, result = m.groups()
            results.append((kind, name, result, LABEL[kind, result][1]))
    return results


def run_model(model: Path, jar: Path, command: str | None = None) -> list[tuple[str, str, str, bool]]:
    """1つのモデルの命令（command を指定すればその1つ）を実行する。Alloy が止まった・命令が1つも読めないときは止める。"""
    with tempfile.TemporaryDirectory() as tmp:
        args = ["java", "-jar", str(jar), "exec", "-f", "-o", tmp] + (["-c", command] if command else []) + [str(model)]
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    results = judge(proc.stdout + proc.stderr)  # Alloy は結果を標準エラーに出す
    expected = 1 if command else len(COMMAND_LINE.findall(model.read_text(encoding="utf-8")))
    if proc.returncode != 0 or len(results) != expected:
        sys.exit(f"{model.name}：Alloy の結果を {expected} 件中 {len(results)} 件しか読めませんでした"
                 f"（終了コード {proc.returncode}）\n{proc.stdout}{proc.stderr}")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("models", nargs="*", type=Path, help="調べる .als（省略時は docs/verification/ の全部）")
    parser.add_argument("--command", help="実行する命令の名前（省略時は全部）")
    args = parser.parse_args(argv)
    models = args.models or sorted((ROOT / "docs" / "verification").glob("*.als"))
    if not models:
        sys.exit("調べる .als がありません")
    if args.command and len(models) != 1:
        sys.exit("--command を使うときは、モデルを1つだけ指定してください")
    jar = alloy_jar()
    failed = 0
    for model in models:
        print(f"== {model.name}")
        for kind, name, result, ok in run_model(model, jar, args.command):
            want = "反例なし" if kind == "check" else "例あり"
            print(f"  {'合格' if ok else '不合格'}  {kind} {name}：{LABEL[kind, result][0]}（期待：{want}）")
            failed += not ok
    print("すべて合格" if not failed else f"不合格 {failed} 件")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
