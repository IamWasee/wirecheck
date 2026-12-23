"""Shared helpers for the wirecheck evaluation scripts (standard library only).

Everything here treats cloned repositories and GitHub content as untrusted data:
nothing from a clone is imported or executed, git runs with hooks disabled, and
wirecheck itself runs with ``-P`` (no current directory on ``sys.path``) so a module
planted in a checked-out tree cannot shadow the standard library or wirecheck.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

EVAL_DATA = Path(os.environ.get("WIRECHECK_EVAL_DATA", str(Path.home() / "wirecheck-eval-data")))
BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
WIRECHECK_SRC = REPO_ROOT / "src"

FAMILIES = {
    "WC1": "existence",
    "WC2": "interface",
    "WC3": "wiring",
    "WC4": "honesty",
    "WC5": "style",
    "WC6": "claims",
}


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- GitHub


class GhError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


_search_lock = threading.Lock()
_last_search = [0.0]
SEARCH_INTERVAL = float(os.environ.get("WC_SEARCH_INTERVAL", "2.4"))  # seconds between search calls


def _cache_path(kind: str, key: str) -> Path:
    h = hashlib.sha256(key.encode()).hexdigest()[:24]
    d = EVAL_DATA / "cache" / kind
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}.json"


def gh_get(path: str, params: dict | None = None, *, cache: str | None = None, retries: int = 6):
    """GET a GitHub REST endpoint through the `gh` CLI; optional on-disk JSON cache.

    Returns parsed JSON, or raises GhError (status 404/422 are not retried).
    """
    params = params or {}
    key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    cp = _cache_path(cache, key) if cache else None
    if cp and cp.exists():
        data = json.loads(cp.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("__error__"):
            raise GhError(data["__error__"], data.get("status"))
        return data
    is_search = path.startswith("search/")
    cmd = ["gh", "api", "-X", "GET", path]
    for k, v in params.items():
        cmd += ["-f", f"{k}={v}"]
    delay = 30.0
    for attempt in range(retries):
        if is_search:
            with _search_lock:
                wait = SEARCH_INTERVAL - (time.time() - _last_search[0])
                if wait > 0:
                    time.sleep(wait)
                _last_search[0] = time.time()
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if p.returncode == 0 and p.stdout:
            data = json.loads(p.stdout)
            if cp:
                cp.write_text(json.dumps(data), encoding="utf-8")
            return data
        err = (p.stderr or "empty response") + (p.stdout or "")[:500]
        m = re.search(r"HTTP (\d{3})", err)
        status = int(m.group(1)) if m else None
        if status in (404, 410, 422, 451) or (status == 403 and "rate limit" not in err.lower()):
            if cp and status in (404, 410, 451):
                cp.write_text(json.dumps({"__error__": err[:300], "status": status}), encoding="utf-8")
            raise GhError(err[:300], status)
        log(f"gh retry {attempt + 1}/{retries} ({status}) {path}: {err.strip()[:120]}")
        time.sleep(delay)
        delay = min(delay * 2, 300)
    raise GhError(f"gave up after {retries} attempts: {path}", None)


def repo_infos(repos: list[str], batch: int = 40) -> dict[str, dict | None]:
    """Repository metadata (stars, language, fork, default branch, size) via search/repositories.

    The repo-scoped REST endpoints may be unavailable (e.g. behind an allow-listing proxy), so
    repositories are looked up through the search API with many ``repo:`` qualifiers per query
    (they are OR-ed). A repository missing from the results (deleted, renamed, private) maps to
    None. Results are cached per repository.
    """
    out: dict[str, dict | None] = {}
    todo = []
    d = EVAL_DATA / "cache" / "repoinfo"
    d.mkdir(parents=True, exist_ok=True)
    for r in dict.fromkeys(repos):
        cp = d / (r.lower().replace("/", "__") + ".json")
        if cp.exists():
            data = json.loads(cp.read_text(encoding="utf-8"))
            out[r] = None if data.get("__missing__") else data
        else:
            todo.append(r)
    for i in range(0, len(todo), batch):
        chunk = todo[i : i + batch]
        q = " ".join(f"repo:{r}" for r in chunk)
        try:
            res = gh_get("search/repositories", {"q": q, "per_page": 100})
        except GhError as e:
            log(f"repo search failed ({e.status}) for {len(chunk)} repos")
            continue
        found = {}
        for it in res.get("items") or []:
            found[it["full_name"].lower()] = {
                k: it.get(k)
                for k in (
                    "full_name",
                    "stargazers_count",
                    "language",
                    "fork",
                    "archived",
                    "private",
                    "default_branch",
                    "size",
                    "created_at",
                    "pushed_at",
                    "html_url",
                )
            }
        complete = not res.get("incomplete_results")
        for r in chunk:
            info = found.get(r.lower())
            cp = d / (r.lower().replace("/", "__") + ".json")
            if info is not None:
                cp.write_text(json.dumps(info))
            elif complete:
                cp.write_text(json.dumps({"__missing__": True}))
            out[r] = info
    return out


def search_issues(q: str, page: int = 1, per_page: int = 100, sort: str | None = None, order: str = "desc"):
    params = {"q": q, "per_page": per_page, "page": page}
    if sort:
        params["sort"] = sort
        params["order"] = order
    return gh_get("search/issues", params, cache="search")


# --------------------------------------------------------------------------- path classes

TEST_RE = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_tests?\.py$|(^|/)conftest\.py$")
DOC_RE = re.compile(r"(^|/)(docs?|documentation|examples?)/|\.(md|rst|txt|adoc)$", re.I)


def is_test_path(p: str) -> bool:
    return bool(TEST_RE.search(p))


def is_doc_path(p: str) -> bool:
    return bool(DOC_RE.search(p))


def is_source_py(p: str) -> bool:
    """A .py file that is neither a test nor documentation/example code."""
    return p.endswith(".py") and not is_test_path(p) and not is_doc_path(p)


# --------------------------------------------------------------------------- git

GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_LFS_SKIP_SMUDGE": "1",
    "GIT_CONFIG_NOSYSTEM": "1",
}
GIT_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=never"]

_repo_locks: dict[str, threading.Lock] = {}
_repo_locks_guard = threading.Lock()


def repo_lock(repo: str) -> threading.Lock:
    with _repo_locks_guard:
        return _repo_locks.setdefault(repo, threading.Lock())


def git(gitdir: Path, *args: str, timeout: int = 1800, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(
        ["git", *GIT_SAFE, "--git-dir", str(gitdir), *args],
        capture_output=True,
        text=True,
        env=GIT_ENV,
        timeout=timeout,
        cwd="/",
    )
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {p.stderr.strip()[-400:]}")
    return p


def clone_dir(repo: str, clones: Path | None = None) -> Path:
    return (clones or EVAL_DATA / "clones") / repo.replace("/", "__")


def ensure_clone(repo: str, clones: Path | None = None) -> Path:
    """Blobless bare clone of github.com/<repo>, made once into its own new directory."""
    dest = clone_dir(repo, clones)
    if (dest / "HEAD").exists() and (dest / ".wc-complete").exists():
        return dest
    if dest.exists():
        shutil.rmtree(dest)
    tmp = dest.with_name(dest.name + ".partial")
    if tmp.exists():
        shutil.rmtree(tmp)
    url = f"https://github.com/{quote(repo)}.git"
    p = subprocess.run(
        ["git", *GIT_SAFE, "clone", "--bare", "--filter=blob:none", "--no-tags", url, str(tmp)],
        capture_output=True,
        text=True,
        env=GIT_ENV,
        timeout=3600,
        cwd="/",
    )
    if p.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"clone {repo} failed: {p.stderr.strip()[-400:]}")
    tmp.rename(dest)
    (dest / ".wc-complete").write_text(time.strftime("%Y-%m-%dT%H:%M:%S"))
    return dest


def has_commit(gitdir: Path, sha: str) -> bool:
    return git(gitdir, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0


def ensure_commit(gitdir: Path, sha: str, refspec: str | None = None) -> None:
    if has_commit(gitdir, sha):
        return
    if refspec:
        git(gitdir, "fetch", "--no-tags", "origin", refspec, check=False)
        if has_commit(gitdir, sha):
            return
    git(gitdir, "fetch", "--no-tags", "origin", sha, check=False)
    if not has_commit(gitdir, sha):
        raise RuntimeError(f"commit {sha} not available from origin")


def merge_base(gitdir: Path, a: str, b: str) -> str | None:
    p = git(gitdir, "merge-base", a, b, check=False)
    return p.stdout.strip() or None


def add_worktree(gitdir: Path, wt: Path, sha: str) -> None:
    if wt.exists():
        remove_worktree(gitdir, wt)
    wt.parent.mkdir(parents=True, exist_ok=True)
    # A run that was killed can leave the worktree registered but missing on disk.
    git(gitdir, "worktree", "prune", check=False)
    git(gitdir, "worktree", "add", "--detach", "--force", "--force", str(wt), sha, timeout=3600)


def remove_worktree(gitdir: Path, wt: Path) -> None:
    git(gitdir, "worktree", "remove", "--force", str(wt), check=False)
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    git(gitdir, "worktree", "prune", check=False)


INTEGRATION_BRANCHES = ("main", "master", "develop", "dev", "development", "staging", "next", "trunk")


def is_ancestor(gitdir: Path, a: str, b: str) -> bool:
    return git(gitdir, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def resolve_pr_base(gitdir: Path, head: str, default_branch: str, merged: bool, created_at: str):
    """Guess the commit a PR was diffed against, using git only (no PR API).

    Candidate target branches: the default branch plus common integration branches.
    * merged by merge commit (head is an ancestor of a target): base = merge-base(M^1, head)
      where M is a merge commit (created after the PR) whose second-or-later parent is head;
    * otherwise (squash/rebase merge, or never merged): the target with the fewest commits
      in target..head, and base = merge-base(target, head) (GitHub's three-dot diff).
    Returns (base_sha, base_ref, method) or (None, None, reason).
    """
    refs = git(gitdir, "for-each-ref", "--format=%(refname:short)", "refs/heads", check=False).stdout.split()
    targets = [default_branch] + [b for b in INTEGRATION_BRANCHES if b in refs and b != default_branch]
    targets = [b for b in targets if b in refs]
    if not targets:
        return None, None, "no_target_branch"
    since = None
    if created_at:
        # a bare date makes git fill in the current time of day, so give a full timestamp
        day = _dt.date.fromisoformat(created_at[:10]) - _dt.timedelta(days=1)
        since = f"{day.isoformat()}T00:00:00Z"
    for b in targets:
        if is_ancestor(gitdir, head, b):
            if not merged:
                return None, b, "unmerged_but_contained"
            args = ["log", "--merges", "--format=%H %P", b]
            if since:
                args.insert(3, f"--since={since}")
            for line in git(gitdir, *args, check=False).stdout.splitlines():
                parts = line.split()
                if len(parts) >= 3 and head in parts[2:]:
                    mb = merge_base(gitdir, parts[1], head)
                    if mb and mb != head:
                        return mb, b, "merge_commit"
            return None, b, "contained_without_merge_commit"
    best = None
    for b in targets:
        p = git(gitdir, "rev-list", "--count", f"{b}..{head}", check=False)
        if p.returncode != 0:
            continue
        n = int(p.stdout.strip() or 0)
        if best is None or n < best[0]:
            best = (n, b)
    if best is None:
        return None, None, "no_merge_base"
    mb = merge_base(gitdir, best[1], head)
    if not mb or mb == head:
        return None, best[1], "no_merge_base"
    return mb, best[1], "three_dot"


def changed_paths(gitdir: Path, base: str, head: str) -> list[str]:
    p = git(gitdir, "diff", "--name-only", "--no-renames", base, head)
    return [x for x in p.stdout.splitlines() if x]


def fetch_pr_head(gitdir: Path, number: int) -> str | None:
    ref = f"refs/wc/pr/{number}"
    p = git(gitdir, "fetch", "--no-tags", "origin", f"+refs/pull/{number}/head:{ref}", check=False, timeout=1800)
    if p.returncode != 0:
        return None
    return git(gitdir, "rev-parse", ref).stdout.strip()


# --------------------------------------------------------------------------- running wirecheck


def wirecheck_command(base: str) -> list[str]:
    """The command to run inside a worktree. Override with WIRECHECK_CMD (``{base}`` is substituted)."""
    tmpl = os.environ.get("WIRECHECK_CMD")
    if tmpl:
        return [part.replace("{base}", base) for part in shlex.split(tmpl)]
    return [sys.executable, "-P", "-s", "-m", "wirecheck", "check", "--base", base, "--format", "json", "--no-cache"]


def run_wirecheck(worktree: Path, base: str, timeout: int) -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PYTHON") and k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
    }
    env.update(
        PYTHONPATH=str(WIRECHECK_SRC),
        PYTHONSAFEPATH="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_LFS_SKIP_SMUDGE="1",
    )
    cmd = wirecheck_command(base)
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=worktree, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as e:
        return {
            "status": "timeout",
            "duration_s": round(time.time() - t0, 2),
            "error": f"timed out after {timeout}s",
            "stderr_tail": (e.stderr or b"")[-2000:].decode(errors="replace")
            if isinstance(e.stderr, bytes)
            else (e.stderr or "")[-2000:],
        }
    out = {
        "returncode": p.returncode,
        "duration_s": round(time.time() - t0, 2),
        "stderr_tail": p.stderr[-2000:],
        "command": cmd,
    }
    try:
        parsed = json.loads(p.stdout)
    except ValueError:
        out.update(status="error", error="stdout is not JSON", stdout_head=p.stdout[:2000])
        return out
    out.update(status="ok", output=parsed)
    return out


def findings_of(result: dict) -> list[dict]:
    """Findings from a result record, tolerant of the exact JSON shape wirecheck emits."""
    out = result.get("output")
    if isinstance(out, list):
        items = out
    elif isinstance(out, dict):
        items = out.get("findings")
        if items is None and isinstance(out.get("results"), list):
            items = out["results"]
        items = items or []
    else:
        items = []
    norm = []
    for f in items:
        if not isinstance(f, dict):
            continue
        sev = f.get("severity") or f.get("level") or ""
        if isinstance(sev, dict):
            sev = sev.get("value", "")
        norm.append(
            {
                "rule": str(f.get("rule") or f.get("rule_id") or f.get("id") or "?"),
                "severity": str(sev).lower(),
                "path": f.get("path") or f.get("file") or "",
                "line": f.get("line") or 0,
                "message": f.get("message") or "",
            }
        )
    return norm


def family(rule: str) -> str:
    return FAMILIES.get(rule[:3].upper(), "other")


def write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(path)


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


# --------------------------------------------------------------------------- statistics


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def mean_ci(xs: list[float], z: float = 1.959964) -> tuple[float, float, float]:
    n = len(xs)
    if n == 0:
        return (float("nan"),) * 3
    m = sum(xs) / n
    if n < 2:
        return (m, float("nan"), float("nan"))
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    half = z * math.sqrt(var / n)
    return (m, m - half, m + half)


def _norm_sf(x: float) -> float:
    return 0.5 * math.erfc(x / math.sqrt(2))


def two_proportion_z(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """Pooled two-proportion z-test; returns (z, two-sided p)."""
    if n1 == 0 or n2 == 0:
        return (float("nan"), float("nan"))
    p = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return (0.0, 1.0)
    z = (k1 / n1 - k2 / n2) / se
    return (z, 2 * _norm_sf(abs(z)))


def _logc(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_exact(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher's exact test p-value for the table [[a, b], [c, d]]."""
    r1, c1, n = a + b, a + c, a + b + c + d
    if n == 0:
        return float("nan")
    lo, hi = max(0, c1 - (n - r1)), min(r1, c1)

    def logp(x: int) -> float:
        return _logc(r1, x) + _logc(n - r1, c1 - x) - _logc(n, c1)

    p_obs = logp(a)
    total = 0.0
    for x in range(lo, hi + 1):
        lp = logp(x)
        if lp <= p_obs + 1e-7:
            total += math.exp(lp)
    return min(1.0, total)


def fmt_pct(k: int, n: int) -> str:
    if n == 0:
        return "n/a"
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.1f}% [{100 * lo:.1f}, {100 * hi:.1f}] ({k}/{n})"


# --------------------------------------------------------------------------- study runner


def wirecheck_fingerprint() -> str:
    """Hash of the wirecheck sources, recorded with every result (the repo is not a git checkout)."""
    h = hashlib.sha256()
    for p in sorted((WIRECHECK_SRC / "wirecheck").rglob("*.py")):
        h.update(p.relative_to(WIRECHECK_SRC).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def run_one(item: dict, results_dir: Path, timeout: int, worktrees: Path | None = None, keep: bool = False) -> dict:
    """Check one change: item needs id, repo, head_sha, base_sha; optional pr_number.

    The base actually used is merge-base(base_sha, head_sha) (falling back to base_sha).
    """
    worktrees = worktrees or EVAL_DATA / "worktrees"
    rec = {k: v for k, v in item.items()}
    rec["started_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    rec["wirecheck_fingerprint"] = wirecheck_fingerprint()  # per item: the sources may change mid-run
    rec["command_template"] = wirecheck_command("<base>")
    repo, head, base = item["repo"], item["head_sha"], item["base_sha"]
    wt = worktrees / item["id"]
    gitdir = None
    try:
        with repo_lock(repo):
            gitdir = ensure_clone(repo)
            refspec = None
            if item.get("number") is not None:
                refspec = f"+refs/pull/{item['number']}/head:refs/wc/pr/{item['number']}"
            ensure_commit(gitdir, head, refspec)
            ensure_commit(gitdir, base)
            mb = merge_base(gitdir, base, head)
            used = mb if mb and mb != head else base
            rec["base_used"] = used
            rec["base_is_merge_base"] = bool(mb and mb == used)
            add_worktree(gitdir, wt, head)
        res = run_wirecheck(wt, used, timeout)
        rec.update(res)
    except Exception as e:  # noqa: BLE001 - every failure is recorded, never fatal
        rec.update(status="error", error=f"{type(e).__name__}: {str(e)[:1000]}")
    finally:
        if gitdir is not None and not keep:
            with repo_lock(repo):
                try:
                    remove_worktree(gitdir, wt)
                except Exception as e:  # noqa: BLE001
                    log(f"worktree cleanup failed for {item['id']}: {e}")
    rec["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    write_json_atomic(results_dir / f"{item['id']}.json", rec)
    return rec


FINGERPRINT = wirecheck_fingerprint() if (WIRECHECK_SRC / "wirecheck").exists() else "unknown"


def run_study(
    items: list[dict],
    results_dir: Path,
    *,
    workers: int,
    timeout: int,
    retry_errors: bool,
    force: bool,
    keep: bool = False,
) -> dict:
    """Run every item not yet done (resumable), in a small thread pool. Returns status counts."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results_dir.mkdir(parents=True, exist_ok=True)
    todo = []
    for it in items:
        rp = results_dir / f"{it['id']}.json"
        if rp.exists() and not force:
            try:
                prev = json.loads(rp.read_text())
            except ValueError:
                prev = {}
            if prev.get("status") == "ok" or (prev.get("status") and not retry_errors):
                continue
        todo.append(it)
    log(f"{len(items)} items, {len(items) - len(todo)} already done, running {len(todo)} with {workers} workers")
    counts: dict[str, int] = {}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(run_one, it, results_dir, timeout, None, keep): it for it in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            it = futs[fut]
            try:
                rec = fut.result()
                st = rec.get("status", "?")
                extra = f"{len(findings_of(rec))} findings" if st == "ok" else (rec.get("error") or "")[:160]
            except Exception as e:  # noqa: BLE001
                st, extra = "crash", str(e)[:160]
            counts[st] = counts.get(st, 0) + 1
            log(f"[{i}/{len(todo)}] {it['id']}: {st} {extra} ({time.time() - t0:.0f}s)")
    return counts


# --------------------------------------------------------------------------- analysis helpers


def load_results(manifest_rows: list[dict], results_dir: Path) -> list[dict]:
    """Join manifest rows with result files. Each returned row gains status/findings/error."""
    out = []
    for row in manifest_rows:
        r = dict(row)
        rp = results_dir / f"{row['id']}.json"
        if not rp.exists():
            r.update(status="missing", findings=[], error=None)
        else:
            try:
                res = json.loads(rp.read_text())
            except ValueError:
                res = {"status": "error", "error": "unreadable result file"}
            r.update(
                status=res.get("status", "error"),
                findings=findings_of(res) if res.get("status") == "ok" else [],
                error=res.get("error"),
                base_used=res.get("base_used"),
                duration_s=res.get("duration_s"),
                wirecheck_fingerprint=res.get("wirecheck_fingerprint"),
            )
        out.append(r)
    return out


def n_sev(row: dict, sev: str) -> int:
    return sum(1 for f in row["findings"] if f["severity"] == sev)


def has_family(row: dict, fam: str, sev: str | None = None) -> bool:
    return any(family(f["rule"]) == fam and (sev is None or f["severity"] == sev) for f in row["findings"])


def md_table(headers: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        lines.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(lines)


def fmt_mean(xs: list[float]) -> str:
    if not xs:
        return "n/a"
    m, lo, hi = mean_ci(xs)
    if math.isnan(lo):
        return f"{m:.2f}"
    if min(xs) >= 0:
        lo = max(0.0, lo)
    return f"{m:.2f} [{lo:.2f}, {hi:.2f}]"


def fmt_p(p: float) -> str:
    if math.isnan(p):
        return "n/a"
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def stratified_finding_sample(rows: list[dict], strata_key, n: int, seed: int, severity: str = "error") -> list[dict]:
    """Seeded stratified sample of findings of one severity.

    Strata get equal shares (shortfalls are redistributed to strata with findings left);
    inside a stratum findings are drawn round-robin over changes (one per change first) so a
    single noisy change cannot dominate.
    """
    import random

    rng = random.Random(seed)
    strata: dict = {}
    for row in rows:
        fs = [f for f in row["findings"] if f["severity"] == severity]
        if not fs:
            continue
        rng.shuffle(fs)
        strata.setdefault(strata_key(row), []).append((row, fs))
    queues = {}
    for key in sorted(strata, key=str):
        changes = strata[key]
        rng.shuffle(changes)
        q = []
        depth = 0
        while True:
            layer = [(row, fs[depth]) for row, fs in changes if depth < len(fs)]
            if not layer:
                break
            q.extend(layer)
            depth += 1
        queues[key] = q
    alloc = {k: 0 for k in queues}
    remaining = n
    while remaining > 0:
        open_keys = [k for k in queues if alloc[k] < len(queues[k])]
        if not open_keys:
            break
        share = max(1, remaining // len(open_keys))
        for k in open_keys:
            take = min(share, len(queues[k]) - alloc[k], remaining)
            alloc[k] += take
            remaining -= take
            if remaining == 0:
                break
    picked = []
    for k, q in queues.items():
        for row, f in q[: alloc[k]]:
            picked.append((k, row, f))
    rng.shuffle(picked)
    return [{"stratum": k, "row": row, "finding": f} for k, row, f in picked]


def blob_url(repo: str, sha: str, path: str, line) -> str:
    url = f"https://github.com/{repo}/blob/{sha}/{quote(path)}"
    try:
        if int(line) > 0:
            url += f"#L{int(line)}"
    except (TypeError, ValueError):
        pass
    return url
