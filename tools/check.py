"""GitHub に上げる前の確認を、1回で全部流す（要件定義書 12章、GitHub Issue #18）。

CLAUDE.md「push 前の見直し」1 の確認を、決まった順に流して、項目ごとに 合格／不合格／確かめられない を出す。
1つでも不合格なら終了コード 1。確かめられない項目（置き換え表がない、GitHub につながらないなど）は理由を出し、
PR の本文に「確かめられなかったこと」として書く。

使い方（プロジェクトルートで）:
    .venv/Scripts/python tools/check.py            全部
    .venv/Scripts/python tools/check.py --list     項目の一覧
    .venv/Scripts/python tools/check.py --only 要件とテストの対応 説明書
"""

import argparse
import functools
import importlib.util
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

PASS, FAIL, SKIP = "合格", "不合格", "確かめられない"

# 書き方の検査で見る規則：文法の誤りと、使っていない import・変数など（ruff の昔の既定と同じ）
RUFF_SELECT = "E4,E7,E9,F"
# 使われていない関数の検査で、外から呼ばれるので使われていないように見える名前（画面の要求を受ける関数）
VULTURE_IGNORE = "do_GET,do_POST,log_message"

# 要件とテストの対応で、今は抜けていてよいもの。理由を書いてから足す。直したら消す（REQ-Q05）
KNOWN_GAPS = {
    **{f"REQ-U{n:02d}": "統合アプリの未実装の画面。画面ができたときにテスト項目を足す（テスト指示書 10章）"
       for n in (9, 10, 11, 13, 14, 19)},
    "REQ-U28": "録音の範囲の中だけを処理する仕組みが未実装。できたときにテスト項目を足す（テスト指示書 10章）",
    **{t: "決定台帳に議事録の中身を書き出す処理が未実装（GitHub Issue #5）"
       for t in ("T-M11", "T-M12", "T-M13", "T-M14", "T-M15", "T-M18", "T-M19", "T-M20")},
    **{t: "会議情報の項目の残りが未実装（要件定義書 2章の状態）" for t in ("T-M21", "T-M22", "T-M23")},
    **{t: "テストコードがない理由が分からない（ISSUE-057 で調べる）" for t in ("T-M24", "T-M29", "T-N03")},
}


@dataclass
class Result:
    status: str
    lines: list[str] = field(default_factory=list)


def tail(text: str, n: int) -> list[str]:
    """空でない最後の n 行。"""
    return [line for line in text.splitlines() if line.strip()][-n:]


def installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def run(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- 1. 手元が最新か（REQ-Q02） ----

def fetch_main(root: Path = ROOT) -> str | None:
    """GitHub の main を取り込み、その commit を返す。つながらなければ None。"""
    if run("git", "fetch", "-q", "origin", "main", cwd=root).returncode != 0:
        return None
    return run("git", "rev-parse", "FETCH_HEAD", cwd=root).stdout.strip() or None


def check_latest(main: str | None, root: Path = ROOT) -> Result:
    if main is None:
        return Result(SKIP, ["GitHub の main を取り込めない（ネットにつながらない、または origin がない）"])
    if run("git", "merge-base", "--is-ancestor", main, "HEAD", cwd=root).returncode == 0:
        return Result(PASS)
    return Result(FAIL, [f"今のブランチに GitHub の main（{main[:7]}）が入っていない。main を取り込んでからやり直す"])


# ---- 2・3. 書き方と使われていないコード（REQ-Q03） ----

def changed_py(main: str | None, root: Path = ROOT) -> list[str]:
    """GitHub の main から変わった py（commit していないもの、git にまだ入れていないものを含む）。"""
    fork = run("git", "merge-base", main, "HEAD", cwd=root).stdout.strip() if main else ""
    base = fork or main or "HEAD"  # main から分かれた所と比べる（main だけで変わったファイルは入れない）
    names = run("git", "diff", "--name-only", "--diff-filter=d", base, "--", cwd=root).stdout.split()
    names += run("git", "ls-files", "--others", "--exclude-standard", cwd=root).stdout.split()
    return sorted({n for n in names if n.endswith(".py") and (root / n).exists()})


def check_ruff(files: list[str], root: Path = ROOT) -> Result:
    if not files:
        return Result(PASS, ["変えた py はない"])
    if not installed("ruff"):
        return Result(FAIL, ["ruff が入っていない（.venv/Scripts/python -m pip install ruff）"])
    p = run(PY, "-m", "ruff", "check", "--no-cache", "--select", RUFF_SELECT, *files, cwd=root)
    return Result(PASS if p.returncode == 0 else FAIL, tail(p.stdout, 30))


def check_vulture(files: list[str], root: Path = ROOT) -> Result:
    targets = [f for f in files if f.startswith(("src/", "tools/"))]
    if not targets:
        return Result(PASS, ["変えた src・tools の py はない"])
    if not installed("vulture"):
        return Result(FAIL, ["vulture が入っていない（.venv/Scripts/python -m pip install vulture）"])
    # 使われているかはプロジェクト全体を見ないと分からないので、全体を流してから、変えたファイルの行だけを残す
    p = run(PY, "-m", "vulture", "src", "tools", "tests", "--ignore-names", VULTURE_IGNORE, cwd=root)
    # ライブラリの物の属性（Excel の書式など）は、使っているのに見つけられないので見ない
    hits = [line for line in p.stdout.splitlines()
            if line.split(":")[0].replace("\\", "/") in targets and "unused attribute" not in line]
    return Result(FAIL if hits else PASS, hits)


# ---- 4. テスト（REQ-Q04） ----

def check_command(*args: str, root: Path = ROOT) -> Result:
    p = run(PY, *args, cwd=root)
    return Result(PASS if p.returncode == 0 else FAIL, tail(p.stdout + p.stderr, 5))


# ---- 5. 要件とテストの対応（REQ-Q05） ----

def req_ids(text: str) -> set[str]:
    """文の中の REQ-ID。「REQ-M13〜M16・E09」のような続けた書き方も、1つずつに開く。"""
    found = set()
    for listed in re.findall(r"REQ-([A-Z]\d+(?:[・〜][A-Z]\d+)*)", text):
        for part in listed.split("・"):
            first, _, last = part.partition("〜")
            found |= {f"REQ-{first[0]}{n:02d}" for n in range(int(first[1:]), int((last or first)[1:]) + 1)}
    return found


def mapping_problems(requirements: str, tests: str, test_code: str, spec_names: set[str],
                     known: dict[str, str] = KNOWN_GAPS) -> list[str]:
    """テスト項目のない REQ-ID、テストコードのない「自動」の T-ID、仕様書のない機能の章。"""
    reqs = set(re.findall(r"^\| (REQ-[A-Z]\d+) \|", requirements, re.M))
    rows = [[c.strip() for c in line.strip().strip("|").split("|")]
            for line in tests.splitlines() if re.match(r"^\| T-[A-Z]+\d+ \|", line)]
    covered = set().union(*(req_ids(r[1]) for r in rows)) if rows else set()
    coded = {t.replace("_", "-") for name in re.findall(r"def (test_\w+)", test_code)
             for t in re.findall(r"T_[A-Z]+\d+", name)}
    found = [f"{r}：テスト項目がない" for r in sorted(reqs - covered) if r not in known]
    found += [f"{r[0]}：「自動」なのにテストコード（test_{r[0].replace('-', '_')}_…）がない"
              for r in rows if r[2] == "自動" and r[0] not in coded and r[0] not in known]
    for number, title, body in re.findall(r"^## (\d+)\. (.+?)\n(.*?)(?=^## |\Z)", requirements, re.M | re.S):
        linked = set(re.findall(r"\(仕様書/([^)]+)\.md\)", body))
        if not linked:
            found.append(f"要件定義書 {number}章（{title}）：仕様書へのリンクがない")
        found += [f"要件定義書 {number}章：仕様書「{n}」がない" for n in sorted(linked - spec_names)]
    still = [k for k in known if (k.startswith("REQ-") and k in covered) or (k in coded)]
    found += [f"{k}：抜けていなくなった。check.py の KNOWN_GAPS から消す" for k in still]
    return found


def check_mapping(root: Path = ROOT) -> Result:
    design = root / "docs" / "design"
    code = "\n".join(p.read_text(encoding="utf-8") for p in (root / "tests").rglob("test_*.py"))
    found = mapping_problems((design / "要件定義書.md").read_text(encoding="utf-8"),
                             (design / "テスト指示書.md").read_text(encoding="utf-8"), code,
                             {p.stem for p in (design / "仕様書").glob("*.md")})
    return Result(FAIL if found else PASS, found)


# ---- 6. 実名と公開してよいか（REQ-Q06） ----

def check_public(root: Path = ROOT, table_path: Path | None = None) -> Result:
    """一時フォルダに公開用コピーを書き出して、公開用コピーと同じ検査をする。手元のファイルも公開用コピーも変えない。"""
    ep = load("export_public", root / "tools" / "export_public.py")
    table_path = table_path or ep.TABLE
    if not table_path.exists():
        return Result(SKIP, [f"置き換え表がない（{table_path.name}。記録者の PC の private/ にだけある）"])
    table = ep.load_table(table_path)
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "public"
        dest.mkdir()
        ep.export(root, dest, table)
        problems = ep.check(dest, table)
    return Result(FAIL if problems else PASS, problems)


# ---- 7. 説明書が md より古くないか（REQ-Q07） ----

def check_manual(root: Path = ROOT) -> Result:
    """今の md から説明書を作り、docs の説明書と比べる（作った日時の行は比べない）。"""
    bm = load("build_manual", root / ".claude" / "skills" / "tool-manual" / "scripts" / "build_manual.py")
    stale = [f"docs/{name} が md より古い（tool-manual スキルのスクリプトで作り直す）"
             for name, fresh in bm.build("").items()
             if not same_manual(root / "docs" / name, fresh, bm.without_generated)]
    return Result(FAIL if stale else PASS, stale)


def same_manual(now: Path, fresh: str, without_generated) -> bool:
    """docs の説明書が、今の md から作ったものと同じか。"""
    return now.exists() and without_generated(now.read_text(encoding="utf-8")) == without_generated(fresh)


NAMES = ["手元が最新か", "書き方（ruff）", "使われていないコード（vulture）", "テスト（pytest）",
         "テスト（会議パターン）", "要件とテストの対応", "実名と公開してよいか", "説明書"]


def checks() -> list[tuple[str, object]]:
    """(項目の名前, 流す関数)。GitHub の main の取り込みと、変えた py の一覧は、使う項目を流すときに1回だけ行う。"""
    main = functools.cache(fetch_main)
    files = functools.cache(lambda: changed_py(main()))
    runners = [lambda: check_latest(main()), lambda: check_ruff(files()), lambda: check_vulture(files()),
               lambda: check_command("-m", "pytest", "-q", "tests"),
               lambda: check_command("tests/meeting_patterns/run_tests.py"),
               check_mapping, check_public, check_manual]
    return list(zip(NAMES, runners))


def select(items, only: list[str] | None):
    """名前に、指定した語のどれかを含む項目だけにする（指定がなければ全部）。"""
    return [(n, f) for n, f in items if not only or any(w in n for w in only)]


def summary(results: list[Result]) -> tuple[str, int]:
    """最後に出す1行と、終了コード。確かめられない項目だけなら 0（REQ-Q08）。"""
    failed = sum(r.status == FAIL for r in results)
    skipped = sum(r.status == SKIP for r in results)
    text = (f"確認：{'合格' if not failed else f'{failed} 項目が不合格。直してからやり直す'}"
            + (f"（確かめられない項目 {skipped} 件は、PR に書く）" if skipped else ""))
    return text, 1 if failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--list", action="store_true", help="項目の一覧を出す")
    parser.add_argument("--only", nargs="+", metavar="項目", help="名前に、この語を含む項目だけ流す")
    args = parser.parse_args()
    if args.list:
        print("\n".join(NAMES))
        return
    results = []
    for name, fn in select(checks(), args.only):
        result = fn()
        results.append(result)
        print(f"{result.status:　<7} {name}")
        for line in result.lines:
            print(f"        {line}")
    text, code = summary(results)
    print(text)
    sys.exit(code)


if __name__ == "__main__":
    main()
