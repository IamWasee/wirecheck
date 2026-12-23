#!/usr/bin/env python3
"""Collect fresh agent PRs for the claims study v2 (see claims/PREREG_v2.md). No cloning.

Usage:
    python3 -I bench/collect_claims_v2.py [--target 60] [--pages 5]

Writes bench/data/agent_prs_v2.jsonl and $WIRECHECK_EVAL_DATA/claims_v2/<id>.json
(description + per-file patches), in the same shapes as v1.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchlib as bl  # noqa: E402
from collect_agent_prs import AGENT_QUERIES, candidate, repo_ok  # noqa: E402

WINDOW = "2026-11-15..2026-12-14"  # searched one day at a time


def pr_files(repo: str, n: int) -> tuple[list[dict], bool]:
    files, truncated = [], False
    for page in range(1, 31):
        batch = bl.gh_get(f"repos/{repo}/pulls/{n}/files", {"per_page": 100, "page": page}, cache="prfiles")
        for f in batch:
            if "patch" not in f and f.get("changes"):
                truncated = True
            files.append({"path": f["filename"], "status": f["status"], "patch": f.get("patch", "")})
        if len(batch) < 100:
            return files, truncated
    return files, True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", type=int, default=60, help="PRs per agent per outcome")
    ap.add_argument("--pages", type=int, default=3, help="search pages per query (per day)")
    ap.add_argument("--manifest", type=Path, default=bl.BENCH_DIR / "data" / "agent_prs_v2.jsonl")
    ap.add_argument("--out", type=Path, default=bl.EVAL_DATA / "claims_v2")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    v1_repos = {r["repo"].lower() for r in bl.read_jsonl(bl.BENCH_DIR / "data" / "agent_prs.jsonl")}
    rows: list[dict] = []
    stats: dict[str, dict[str, int]] = {}
    for agent, queries in AGENT_QUERIES.items():
        for merged in (True, False):
            bucket = f"{agent}/{'merged' if merged else 'rejected'}"
            st = stats.setdefault(bucket, {})

            def bump(why: str, st: dict = st) -> None:
                st[why] = st.get(why, 0) + 1

            cands: dict[tuple[str, int], dict] = {}
            day, end = dt.date(2026, 11, 15), dt.date(2026, 12, 14)
            windows = []
            while day <= end:  # one search per day: a single query stops at 1,000 results
                windows.append(day.isoformat())
                day += dt.timedelta(days=1)
            for q_agent, window in ((q, w) for q in queries for w in windows):
                q = f"is:pr is:public {'is:merged' if merged else 'is:unmerged'} is:closed language:python {q_agent} created:{window}"
                for page in range(1, args.pages + 1):
                    try:
                        res = bl.search_issues(q, page=page)
                    except bl.GhError as e:
                        bl.log(f"search failed ({e.status}): {q}")
                        break
                    items = res.get("items") or []
                    for it in items:
                        c, why = candidate(it, agent)
                        if c is None or it.get("state") != "closed":
                            bump(why if c is None else "not_closed")
                            continue
                        if c["repo"].lower() in v1_repos:
                            bump("repo_in_v1")
                            continue
                        cands[(c["repo"], c["number"])] = c
                    if len(items) < 100:
                        break
            order = sorted(cands.values(), key=lambda c: (c["repo"], c["number"]))
            random.Random(f"11/{bucket}").shuffle(order)
            infos = bl.repo_infos(sorted({c["repo"] for c in order}))
            taken, repos_used = 0, set()
            for c in order:
                if taken >= args.target:
                    break
                if c["repo"].lower() in repos_used:
                    bump("per_repo")
                    continue
                why = repo_ok(infos.get(c["repo"]), 50)
                if why:
                    bump(why)
                    continue
                try:
                    files, truncated = pr_files(c["repo"], c["number"])
                    body = bl.gh_get(f"repos/{c['repo']}/pulls/{c['number']}", cache="pr").get("body") or ""
                except bl.GhError:
                    bump("api_error")
                    continue
                paths = [f["path"] for f in files]
                if not 1 <= len(paths) <= 40:
                    bump("file_count")
                    continue
                if not any(bl.is_source_py(p) for p in paths):
                    bump("no_source_py")
                    continue
                rid = f"{c['repo'].replace('/', '__')}__pr{c['number']}"
                bl.write_json_atomic(
                    args.out / f"{rid}.json", {"id": rid, "body": body, "files": files, "truncated": truncated}
                )
                rows.append({**c, "id": rid, "changed_files": len(paths)})
                repos_used.add(c["repo"].lower())
                taken += 1
                bump("ok")
            bl.log(f"{bucket}: {taken} PRs from {len(cands)} candidates")
    args.manifest.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    bl.write_json_atomic(bl.BENCH_DIR / "data" / "agent_prs_v2_stats.json", stats)
    print(json.dumps({"prs": len(rows)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
