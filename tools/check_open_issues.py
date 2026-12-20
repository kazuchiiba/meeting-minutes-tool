"""閉じ忘れの Issue の候補を出す（要件定義書 16章、GitHub Issue #106）。

PR を main にマージした後に1回流し、開いている Issue のうち、対応が終わっているように見えるものを、
理由を付けて一覧にする。Issue は閉じない。GitHub にコメントも書かない（読むだけ）。
結果は、マージを報告するチャットの返事の中で短く知らせる（CLAUDE.md「変更の進め方」10）。

使い方（リポジトリの中で。GitHub への読み取りに gh を使う）:
    python tools/check_open_issues.py
    python tools/check_open_issues.py --repo 持ち主/リポジトリ名
"""

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass

# 最後のコメントが「別の Issue に移した」と書いているとみなす言い方（REQ-X04）
MOVED_WORDS = ("で扱う", "で扱います", "に移", "へ移", "で引き継", "に引き継", "へ引き継", "にまとめ", "に統合", "で続け")


@dataclass
class Candidate:
    number: int
    title: str
    reasons: list[str]


def linked_prs(timeline: list[dict], repo: str) -> tuple[list[int], bool]:
    """Issue の動きから、同じリポジトリでこの Issue に触れた PR のうちマージ済みの番号と、開いたままの PR があるかを返す。"""
    merged, still_open = set(), False
    for event in timeline:
        if event.get("event") != "cross-referenced":
            continue
        source = (event.get("source") or {}).get("issue") or {}
        pr = source.get("pull_request")
        if not pr or (source.get("repository") or {}).get("full_name", repo).lower() != repo.lower():
            continue
        if pr.get("merged_at"):
            merged.add(source["number"])
        elif source.get("state") == "open":
            still_open = True
    return sorted(merged), still_open


def all_tasks_done(body: str | None) -> bool:
    """本文にチェック項目が1つ以上あり、全部に印が付いているか。"""
    boxes = re.findall(r"^\s*[-*+]\s+\[( |x|X)\]\s", body or "", re.MULTILINE)
    return bool(boxes) and all(b != " " for b in boxes)


def moved_to(comment: str | None, own: int) -> list[int]:
    """最後のコメントが別の Issue に移したと書いていれば、移した先の番号を返す。"""
    text = comment or ""
    if not any(w in text for w in MOVED_WORDS):
        return []
    return sorted({int(n) for n in re.findall(r"#(\d+)", text)} - {own})


def last_comment(timeline: list[dict]) -> str | None:
    """Issue の動きの中のコメントのうち、最後のものの本文。"""
    bodies = [e.get("body") for e in timeline if e.get("event") == "commented"]
    return bodies[-1] if bodies else None


def numbers(ns: list[int]) -> str:
    return "・".join(map(str, ns))


def judge(issue: dict, timeline: list[dict], repo: str) -> Candidate | None:
    """1つの Issue が閉じ忘れの候補かを決める。候補でなければ None。"""
    reasons = []
    merged, still_open = linked_prs(timeline, repo)
    if merged and not still_open:
        reasons.append(f"ひも付く PR {numbers(merged)} がマージ済みで、開いたままの PR がない")
    if all_tasks_done(issue.get("body")):
        reasons.append("本文のチェック項目が全部済")
    moved = moved_to(last_comment(timeline), issue["number"])
    if moved:
        reasons.append(f"最後のコメントで Issue {numbers(moved)} に移したと書いている")
    return Candidate(issue["number"], issue["title"], reasons) if reasons else None


def gh_pages(path: str) -> list[dict]:
    """gh api で一覧を全ページ読む（--paginate は途中で止まることがあるので、ページを数える）。"""
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        out = subprocess.run(["gh", "api", f"{path}{sep}per_page=100&page={page}"],
                             capture_output=True, text=True, encoding="utf-8", check=True).stdout
        batch = json.loads(out)
        if not isinstance(batch, list):
            raise RuntimeError(f"{path} の答えが一覧ではない")
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def find_candidates(repo: str) -> list[Candidate]:
    found = []
    for issue in gh_pages(f"repos/{repo}/issues?state=open"):
        if "pull_request" in issue:  # 一覧には PR も入るので除く
            continue
        # 動き（timeline）には、PR からの言及もコメントも入っているので、Issue ごとに1回読めば足りる
        candidate = judge(issue, gh_pages(f"repos/{repo}/issues/{issue['number']}/timeline"), repo)
        if candidate:
            found.append(candidate)
    return found


def current_repo() -> str:
    """今のフォルダの origin から「持ち主/リポジトリ名」を読む。"""
    url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True, check=True).stdout.strip()
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not match:
        raise RuntimeError(f"origin から GitHub のリポジトリが分からない：{url}")
    return match.group(1)


def report(candidates: list[Candidate]) -> str:
    if not candidates:
        return "閉じ忘れの候補はありません。"
    lines = [f"閉じ忘れの候補が {len(candidates)} 件あります（閉じるかは記録者が決める）。"]
    lines += [f"- Issue {c.number}（{c.title}）：" + "。".join(c.reasons) for c in candidates]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="閉じ忘れの Issue の候補を出す（Issue は閉じない）")
    parser.add_argument("--repo", help="持ち主/リポジトリ名（省くと、今のフォルダのリポジトリ）")
    args = parser.parse_args(argv)
    try:
        print(report(find_candidates(args.repo or current_repo())))
    except (subprocess.CalledProcessError, FileNotFoundError, RuntimeError, ValueError) as e:  # ValueError は JSON でない答え
        detail = getattr(e, "stderr", None) or str(e)
        print(f"確かめられない：GitHub から Issue を読めなかった（{detail.strip()}）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
