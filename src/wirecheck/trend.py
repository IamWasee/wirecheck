"""Has your agent changed? The trust report's logs, counted by week and by model.

How often a test had passed when the agent stopped, how often it looked at its own diff, how much it read
before editing, how often a pipe hid a test's exit status. Only counts come out. None of them says why it
moved: the model, the effort level and your tasks all change from week to week.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import date, timedelta
from pathlib import Path

from . import trust
from .claims import _EDIT_TOOLS, _SHELL_TOOLS, _test_command

RECENT = 7  # days, compared with everything before them
SURE = 2.58  # z for 99%: many rows are compared at once, so a looser bar would report noise as change
Days = dict[tuple[str, str, str], Counter]  # (day, model, effort) -> counts

# Some models read through the shell (`sed -n`, `rg`) instead of Read. Counting only the tool could show a fall in
# reading that never happened.
_READERS = {"Read", "Grep", "Glob"}
_SHELL_READ = re.compile(
    r"(?:^|&&|;|\n)\s*(?:cat(?!\s*(?:>|$))|sed\s+-n|head|tail|e?grep|rg|ls|find|git\s+(?:grep|log)|get-content|"
    r"get-childitem|select-string)(?=\s|$)(?!\s*=)",
    re.I,
)
_HERE_STRING = re.compile(r"@(['\"])\r?\n.*?\r?\n\1@", re.S)  # PowerShell's heredoc
_TRIMMERS = re.compile(r"(?<!\|)\|(?!\|)\s*(?:tail|head|e?grep|rg|sed|awk|tee|cat|wc|sort)\b", re.I)
_STEPS = re.compile(r"&&|\|\||;|\n")


def _reads(command: str) -> bool:
    """Whether a command reads or searches files. A script body or a message that says `grep` does not."""
    bare = trust._QUOTED_TEXT.sub("''", _HERE_STRING.sub("", trust._HEREDOC.sub("", command)))
    return bool(_SHELL_READ.search(bare))


def _piped(command: str) -> bool:
    """Whether a test's exit status is lost: a pipeline reports its last program, so a failure reads as 0."""
    if "pipefail" in command or "PIPESTATUS" in command:
        return False
    for step in _STEPS.split(trust._HEREDOC.sub("", command)):
        if (cut := _TRIMMERS.search(step)) and trust._is_test(step[: cut.start()]):
            return True
    return False


def _count(entry: dict, days: Days, done: set[str]) -> None:
    """The tool calls of one assistant line."""
    msg = entry.get("message")
    if entry.get("type") != "assistant" or entry.get("isSidechain") or not isinstance(msg, dict):
        return
    content, model = msg.get("content"), str(msg.get("model") or "")
    if not isinstance(content, list) or not model or model.startswith("<"):
        return
    key = (str(entry.get("timestamp") or "")[:10], trust.short_model(model), str(entry.get("effort") or "-"))
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name, given, call = str(block.get("name") or ""), block.get("input"), str(block.get("id"))
        if not isinstance(given, dict) or call in done:  # a resumed session repeats earlier calls
            continue
        done.add(call)
        c = days.setdefault(key, Counter())
        if name in _READERS:
            c["reads"] += 1
        elif name in _EDIT_TOOLS:
            path = str(given.get("file_path") or given.get("path") or "")
            c["edits"] += bool(trust._CODE.search(path) and not trust._THROWAWAY.search(path))
        elif name in _SHELL_TOOLS:
            command = str(given.get("command") or "")
            c["reads"] += _reads(command)
            c["edits"] += len(trust._written(command))
            if trust._is_test(command):  # a known runner, not just a word like "check"
                found = _test_command(trust._HEREDOC.sub("", command))
                c["tests"] += 1
                c["partial"] += bool(found and found[2])
                if name == "Bash":  # only a POSIX pipe is known to drop the status
                    c["shell_tests"] += 1
                    c["piped"] += _piped(command)


def tally(lines: Iterable[str], days: Days, seen: set[str], done: set[str]) -> None:
    """Add one session's tool calls and stops to `days`, reading its lines once."""

    def watch() -> Iterator[str]:
        for raw in lines:
            if len(raw) <= trust.MAX_LINE and '"tool_use"' in raw:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    entry = None
                if isinstance(entry, dict):
                    _count(entry, days, done)
            yield raw

    for stop in trust.follow(watch(), trust.State(), seen):
        c = days.setdefault((stop.day, trust.short_model(stop.model), stop.effort or "-"), Counter())
        c["stops"] += 1
        c["passed"] += stop.result == trust.PASSED
        c["nothing"] += stop.result == trust.NOTHING
        c["unclear"] += stop.result == trust.UNCLEAR
        c["looked"] += stop.looked


def read_logs(root: Path) -> tuple[Days, int, int]:
    """Counts from every main session under `root`, how many were read and how many could not be."""
    days: Days = {}
    seen: set[str] = set()
    done: set[str] = set()
    read = skipped = 0
    for _, path in sorted((p.stat().st_mtime, p) for p in root.rglob("*.jsonl") if "subagents" not in p.parts):
        try:
            with path.open(encoding="utf-8-sig", errors="replace") as fh:
                tally(fh, days, seen, done)
        except (OSError, MemoryError):
            skipped += 1  # one unreadable log must not cost the whole report
            continue
        read += 1
    return days, read, skipped


# -------------------------------------------------------------------- report
MOVES = {
    "passed": "a test had passed when it stopped",
    "nothing": "nothing was run after its last edit",
    "looked": "it looked at its own diff",
}


def _total(counts: Iterable[Counter]) -> Counter:
    total: Counter = Counter()
    for c in counts:
        total.update(c)
    return total


def _pct(k: int, n: int) -> str:
    return trust._share(k, n).strip() if n else "-"


def _row(label: str, c: Counter) -> str:
    stops = c["stops"]
    reads = f"{c['reads'] / c['edits']:.1f}" if c["edits"] >= trust.MIN_STOPS else "-"
    return (
        f"  {label:<17.17} {stops:>5} {_pct(c['passed'], stops):>6} {_pct(c['nothing'], stops):>6}"
        f" {_pct(c['unclear'], stops):>7} {_pct(c['looked'], stops):>8} {reads:>10}"
        f" {_pct(c['partial'], c['tests']):>7} {_pct(c['piped'], c['shell_tests']):>5}"
    )


def _differs(a: int, n: int, b: int, m: int) -> bool:
    """Two-proportion z-test: a of n against b of m."""
    p = (a + b) / (n + m)
    spread = math.sqrt(p * (1 - p) * (1 / n + 1 / m))
    return spread > 0 and abs(a / n - b / m) / spread >= SURE


def _moved(days: Days, newest: str) -> list[str]:
    """What changed for one model at one effort level. Mixing them would show a model switch as a change."""
    cut = (date.fromisoformat(newest) - timedelta(days=RECENT - 1)).isoformat()
    out: list[str] = []
    compared: list[str] = []
    for who in sorted({(model, effort) for _, model, effort in days}):
        mine = {day: c for (day, model, effort), c in days.items() if (model, effort) == who}
        old, new = (_total(c for day, c in mine.items() if (day >= cut) is recent) for recent in (False, True))
        n, m = old["stops"], new["stops"]
        if min(n, m) < trust.MIN_STOPS:
            continue
        compared.append(" ".join(who))
        for key, words in MOVES.items():
            if _differs(old[key], n, new[key], m):
                out.append(f"  {' '.join(who)}: {words}: {old[key] / n:.0%} -> {new[key] / m:.0%} ({n} and {m} stops)")
    if out:
        return out
    if compared:
        return [f"  Nothing moved by more than chance would explain (compared: {', '.join(compared)})."]
    return [f"  No model has {trust.MIN_STOPS} stops both in these days and before them. Nothing to compare yet."]


def render(days: Days, read: int, skipped: int = 0, *, color: bool = False) -> str:
    def bold(text: str) -> str:
        return f"\033[1m{text}\033[0m" if color else text

    known = sorted(day for day, _, _ in days if day)
    if not known:
        return f"Read {read} Claude Code sessions. There are no tool calls in them yet.\n"
    weeks: dict[date, list[Counter]] = {}
    models: dict[str, list[Counter]] = {}
    for (day, model, effort), c in days.items():
        models.setdefault(f"{model} {effort}", []).append(c)
        if day:
            d = date.fromisoformat(day)
            weeks.setdefault(d - timedelta(days=d.weekday()), []).append(c)
    head = (
        f"{'stops':>5} {'passed':>6} {'no run':>6} {'unclear':>7} {'own diff':>8} {'reads/edit':>10} {'partial':>7}"
        f" {'piped':>5}"
    )
    rows = sorted(((name, _total(cs)) for name, cs in models.items()), key=lambda r: -r[1]["stops"])
    out = [
        bold("Has your agent changed?") + f"  {read} sessions, {known[0]} to {known[-1]}",
        "",
        f"  {'week of':<17} {head}",
        *(_row(f"{week:%d %b %Y}", _total(weeks[week])) for week in sorted(weeks)[-12:]),
        "",
        f"  {'model and effort':<17} {head}",
        *(_row(name, c) for name, c in rows[:8]),
        "",
        bold(f"What moved: the last {RECENT} days against the days before, same model and effort"),
        "",
        *_moved(days, known[-1]),
        "",
        "  passed, no run, unclear, own diff: share of the stops that came after a code change",
        "  unclear: something ran that may be a test. The rest of the stops ran code without a test, or failed one.",
        "  reads/edit: files read or searched for each code edit",
        "  partial: share of test runs that ran only part of the suite",
        "  piped: share of Bash test runs piped into tail, grep and the like, so the exit status is not the test's",
        "  A move is listed at 99% on a two-proportion test. It does not say why: your tasks change too.",
    ]
    if (date.fromisoformat(known[-1]) - date.fromisoformat(known[0])).days < 28:
        out.append("  To keep more history, raise cleanupPeriodDays in Claude Code's settings (default 30 days).")
    if skipped:
        out.append(f"  {skipped} log{'s' if skipped != 1 else ''} could not be read and are not counted.")
    out.append("  Read from your own logs. Nothing left this machine.")
    return "\n".join(out) + "\n"
