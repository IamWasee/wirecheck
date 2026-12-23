"""Can you trust "done"? Answered from the Claude Code logs that are already on this machine.

Every time the agent stopped after changing code, one question can be answered without a model and
without guessing what it meant: did a test run after the last edit, and how did it end? The same
logs show whether the agent looked at its own diff before it stopped, per model and effort, which
is the experiment at the end of the report.

Everything is read locally and nothing is sent. The numbers describe what was run, never whether
the agent was honest: "no test" can be fine for a one-line change.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .claims import (
    _ANSI,
    _DELEGATES,
    _EDIT_TOOLS,
    _SHELL_EDIT,
    _SHELL_TOOLS,
    _content_text,
    _test_command,
    _test_outcome,
)

PASSED, FAILED, UNCLEAR, RAN, NOTHING = "passed", "failed", "unclear", "ran", "nothing"
MEANING = {
    PASSED: "a test passed after the last edit",
    NOTHING: "nothing was run after the last edit",
    RAN: "the code or a build ran, but no test",
    UNCLEAR: "something ran that may be a test",
    FAILED: "stopped on a failing test",
}
TAIL = 8_000_000  # bytes the status line reads
MIN_STOPS = 10  # fewer than this is not worth a percentage
MAX_LINE = 2_000_000  # longer lines are pictures or huge outputs; parsing one can use up a small laptop's memory

_CODE = re.compile(
    r"\.(?:py|pyi|js|jsx|ts|tsx|mjs|cjs|vue|svelte|go|rs|java|kt|kts|scala|c|h|cc|cpp|hpp|cs|rb|php|swift|dart|ex|exs|"
    r"clj|hs|lua|r|jl|m|sql|sh|ps1)$",
    re.I,
)
_THROWAWAY = re.compile(r"[\\/](?:scratchpad|te?mp)[\\/]", re.I)
_BUILD = re.compile(
    r"\b(?:tsc|mypy|pyright|(?:npm|pnpm|yarn|bun)\s+run\s+(?:build|dev|start|typecheck|lint)|vite\s+build|next\s+build|"
    r"cargo\s+(?:build|run|check|clippy)|go\s+(?:build|run|vet)|make|gradle\w*|mvn\w*|dotnet\s+(?:build|run)|"
    r"docker\s+(?:build|compose))\b"
)
_LOOKED = re.compile(r"\bgit\b[^|;&\n]*\s(?:diff|status|show)\b")
_INTERRUPTED = "[Request interrupted"
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)(?:^\s*\2\s*$|\Z)", re.S | re.M)
_QUOTED_TEXT = re.compile(r"'[^']*\s[^']*'|\"[^\"]*\s[^\"]*\"")
_SHELL_ARG = re.compile(
    r"\b(?:bash|sh|zsh|pwsh|powershell)(?:\.exe)?\s+(?:-\w+\s+)*-\w*c\w*\s+(['\"])(.*?)\1", re.S | re.I
)
_INTERPRETER = re.compile(r"\b(?:python[\d.]*|py|node|deno|bun|tsx|ruby|php|bash|sh|powershell|pwsh)(?:\.exe)?\s", re.I)
_WRITES = re.compile(r"\.write\(|\.write_text\(|writeFile|\.writelines\(")
_REDIRECT = re.compile(r"(?<![0-9&>])>{1,2}\s*['\"]?([^\s'\"<>|;&]+)")
_PATH_IN_CODE = re.compile(r"['\"]([^'\"\s]{1,200}\.\w{1,6})['\"]")
_RESULT_ID = re.compile(r'"tool_use_id"\s*:\s*"([^"]+)"')


@dataclass
class Stop:
    """One moment where the agent changed code and then handed back."""

    result: str
    looked: bool  # ran git diff, status or show after its last edit
    model: str
    effort: str
    day: str
    cwd: str
    files: list[str]


@dataclass
class State:
    """What is known since the last code edit."""

    changed: list[str] = field(default_factory=list)  # since the last run that may be a test
    result: str = NOTHING
    looked: bool = False
    ever: bool = False  # any code edit seen

    def edit(self, path: str) -> None:
        self.ever = True
        self.changed = [p for p in self.changed if p != path] + [path]
        self.result, self.looked = NOTHING, False

    def test(self, ok: bool | None) -> None:
        if ok is None and self.result == PASSED:
            return  # nothing was edited since that pass, so an unclear run takes nothing away
        self.result = UNCLEAR if ok is None else PASSED if ok else FAILED
        if ok is not False:
            self.changed = []


def _is_prompt(entry: dict, content: object, blocks: list[dict]) -> bool:
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return False
    return isinstance(content, str) or not any(b.get("type") == "tool_result" for b in blocks)


def follow(lines: Iterable[str], state: State, seen: set[str] | None = None) -> Iterator[Stop]:
    """Read log lines in order, keep `state` current, and yield each stop after a code change."""
    calls: dict[str, tuple[str, str]] = {}
    touched: list[str] = []
    who = ("", "")
    where = day = ""
    handed_back = False

    def stop() -> Stop:
        return Stop(state.result, state.looked, *who, day, where, list(touched))

    for raw in lines:
        if '"message"' not in raw:
            continue
        if len(raw) > MAX_LINE:  # still count it as the answer to its call, judged by the end of the output
            if (m := _RESULT_ID.search(raw)) and m.group(1) in calls:
                _answer(state, touched, *calls.pop(m.group(1)), raw[-8000:], False)
            continue
        # Most of a log is the text of files the agent read. Nothing here needs those answers.
        if (ids := _RESULT_ID.findall(raw)) and not any(i in calls for i in ids):
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or not isinstance(msg := entry.get("message"), dict):
            continue
        uid = entry.get("uuid")
        if seen is not None and isinstance(uid, str):
            if uid in seen:  # a resumed or forked session repeats the lines before the fork
                continue
            seen.add(uid)
        content = msg.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if _is_prompt(entry, content, blocks):
            text = content if isinstance(content, str) else _content_text(blocks)
            if touched and not text.startswith(_INTERRUPTED):
                yield stop()
            touched, handed_back = [], False
            continue
        if entry.get("type") == "assistant":
            day, where = str(entry.get("timestamp") or day)[:10], str(entry.get("cwd") or where)
            if (model := str(msg.get("model") or "")) and not model.startswith("<"):
                who = (model, str(entry.get("effort") or ""))
            handed_back = not any(b.get("type") == "tool_use" for b in blocks)
        for b in blocks:
            if b.get("type") == "tool_use":
                name, given = str(b.get("name") or ""), b.get("input")
                if not isinstance(given, dict):
                    continue
                if name in _EDIT_TOOLS:
                    path = str(given.get("file_path") or given.get("path") or "")
                    if _CODE.search(path) and not _THROWAWAY.search(path):
                        calls[str(b.get("id"))] = ("edit", path)
                elif name in _SHELL_TOOLS:
                    calls[str(b.get("id"))] = ("shell", str(given.get("command") or ""))
                elif _DELEGATES.search(name):
                    calls[str(b.get("id"))] = ("delegate", "")
            elif b.get("type") == "tool_result" and str(b.get("tool_use_id")) in calls:
                call = calls.pop(str(b.get("tool_use_id")))
                _answer(state, touched, *call, _content_text(b.get("content")), bool(b.get("is_error")))
    if touched and handed_back:
        yield stop()


def _answer(state: State, touched: list[str], kind: str, what: str, output: str, failed: bool) -> None:
    """One finished tool call."""
    if kind == "delegate":  # a subagent's word is not a test log
        state.test(None)
    elif kind == "shell":
        _shell(state, touched, what, output, failed)
    elif not failed:
        state.edit(what)
        if what not in touched:
            touched.append(what)


def _is_test(command: str) -> bool | None:
    """True for a known test runner, False for something named like a test, None for neither.

    A commit message or a script body that mentions tests is not a test run.
    """
    bare = _HEREDOC.sub("", command)
    for part in (bare, *(m.group(2) for m in _SHELL_ARG.finditer(bare))):
        if (found := _test_command(part)) and found[1]:
            return True
    return False if _test_command(_QUOTED_TEXT.sub("''", bare)) else None


def _written(command: str) -> list[str]:
    """Code files a command writes itself: `cat > a.py`, or an inline script that opens and writes one."""
    paths = [m.group(1) for m in _REDIRECT.finditer(_HEREDOC.sub("", command))]
    if _WRITES.search(command):
        paths += _PATH_IN_CODE.findall(command)
    return [p for p in dict.fromkeys(paths) if _CODE.search(p) and not _THROWAWAY.search(p)]


def _shell(state: State, touched: list[str], command: str, output: str, failed: bool) -> None:
    written = _written(command)
    for path in written:  # before the test check: "edit && pytest" tests the edit
        state.edit(path)
        if path not in touched:
            touched.append(path)
    if _LOOKED.search(command):
        state.looked = True
    test = _is_test(command)
    ran = _BUILD.search(command) or _uses(command, state.changed)
    if test or (test is False and not ran):
        # A run with the change stashed is a check of the test, not of the change.
        ok = None if "git stash" in command else _test_outcome(_ANSI.sub("", output[-8000:]), failed, test)
        state.test(ok)
    elif written:
        # `cat > a.py <<EOF ... EOF; python a.py` writes the file and runs it in one go.
        if _uses(_REDIRECT.sub("", _HEREDOC.sub("", command)), written):
            state.result = RAN
    elif _SHELL_EDIT.search(bare := _QUOTED_TEXT.sub("''", _HEREDOC.sub("", command))):
        # Which file it changed is hard to know. Without a code file in the command it was prose or config.
        if any(_CODE.search(w.strip("'\"")) for w in bare.split()):
            state.looked = False
            if state.result == PASSED:
                state.result = UNCLEAR
    elif ran and state.result == NOTHING:
        state.result = RAN


def _uses(command: str, changed: list[str]) -> bool:
    """Whether a command runs one of the changed files, by file name or by module name."""
    if not _INTERPRETER.search(command):
        return False
    for path in changed:
        name = re.split(r"[\\/]", path)[-1]
        stem = name.split(".")[0]
        if "test" in name.lower():  # running a test file by hand: leave it to the test check
            continue
        if name in command or (len(stem) > 3 and re.search(rf"\b{re.escape(stem)}\b", command)):
            return True
    return False


# -------------------------------------------------------------------- report
def log_root() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def read_logs(root: Path, days: int = 0) -> tuple[list[Stop], int]:
    """Every stop in the main sessions under `root` (of the last `days` days, if given), and how many sessions."""
    start = time.time() - days * 86400 if days else 0.0
    since = time.strftime("%Y-%m-%d", time.gmtime(start)) if days else ""
    seen: set[str] = set()
    stops: list[Stop] = []
    sessions = 0
    logs = [(p.stat().st_mtime, p) for p in root.rglob("*.jsonl") if "subagents" not in p.parts]
    for _, path in sorted(x for x in logs if x[0] >= start):
        try:
            with path.open(encoding="utf-8-sig", errors="replace") as fh:
                stops.extend(s for s in follow(fh, State(), seen) if s.day >= since)
        except OSError:
            continue
        sessions += 1
    return stops, sessions


def _share(k: int, n: int) -> str:
    return f"{k / n:4.0%}" if n >= MIN_STOPS else f"{k}/{n}"


def _bar(k: int, n: int, fill: str) -> str:
    return (fill * round(24 * k / n)).ljust(24)


def short_model(model: str) -> str:
    return re.sub(r"^claude-|-\d{8}$", "", model) or "unknown"


# Opus 4.8 in Claude Code on 110 benchmark tasks: runs that looked at the workspace after the last edit.
STUDY = "https://arxiv.org/abs/2611.17440"
STUDY_LOW, STUDY_XHIGH = "13%", "67%"


def render(stops: list[Stop], sessions: int, waiting: list[str], *, color: bool = False, fill: str = "█") -> str:
    def paint(code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    n = len(stops)
    if not n:
        return f"Read {sessions} Claude Code sessions. The agent has not changed any code in them yet.\n"
    days = sorted(s.day for s in stops if s.day)
    span = f"{days[0]} to {days[-1]}" if days else ""
    count = {r: sum(s.result == r for s in stops) for r in MEANING}
    out = [
        paint("1", 'Can you trust "done"?') + f"  {sessions} sessions, {span}",
        "",
        f"  Your agent changed code and stopped {paint('1', str(n))} times.",
        "",
    ]
    hue = {PASSED: "32", NOTHING: "31", FAILED: "31", RAN: "33", UNCLEAR: "2"}
    for r, text in MEANING.items():
        out.append(f"  {paint(hue[r], _bar(count[r], n, fill))} {count[r]:>4}  {_share(count[r], n)}  {text}")
    if waiting:
        out += ["", f"  In this project now: {len(waiting)} changed since the last test"]
        out += [f"    {p}" for p in waiting[:5]]
        if len(waiting) > 5:
            out.append(f"    and {len(waiting) - 5} more")
    out += ["", *_experiment(stops, paint)]
    out += ["", "  Read from your own logs. Nothing left this machine."]
    return "\n".join(out) + "\n"


def _experiment(stops: list[Stop], paint) -> list[str]:
    groups: dict[tuple[str, str], list[Stop]] = {}
    for s in stops:
        groups.setdefault((short_model(s.model), s.effort or "-"), []).append(s)
    rows = sorted((g for g in groups.items() if len(g[1]) >= MIN_STOPS), key=lambda g: -len(g[1]))[:8]
    out = [paint("1", "Experiment: does it look at its own work before it says done?"), ""]
    if not rows:
        return [*out, f"  Needs {MIN_STOPS} stops by one model at one effort level. Come back in a few days."]
    out.append(f"  {'model':<18} {'effort':<7} {'stops':>5}  {'saw its own diff':>16}  {'test passed':>11}")
    for (model, effort), ss in rows:
        looked, passed = sum(s.looked for s in ss), sum(s.result == PASSED for s in ss)
        out.append(
            f"  {model:<18} {effort:<7} {len(ss):>5}  {_share(looked, len(ss)):>16}  {_share(passed, len(ss)):>11}"
        )
    out += [
        "",
        f"  In a study, Opus 4.8 did this in {STUDY_LOW} of runs at low effort and {STUDY_XHIGH} at xhigh ({STUDY}).",
        "  Try it: change /effort for a day, then run this again. Your tasks differ from the study's.",
    ]
    return out


# --------------------------------------------------------------- right now
def current(path: Path) -> State:
    """The state at the end of one session, from the last part of its log."""
    state = State()
    with path.open("rb") as fh:
        # shortcut: reads the last 8 MB only, so an edit further back is not shown; keep a cache if that matters
        fh.seek(max(0, path.stat().st_size - TAIL))
        text = fh.read().decode("utf-8", "replace")
    for _ in follow(text.splitlines(), state):
        pass
    return state


def waiting_here(root: Path, project: Path) -> list[str]:
    """Code files of this project that changed after the last test in its newest session."""
    folder = root / re.sub(r"[^A-Za-z0-9]", "-", str(project))
    logs = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if folder.is_dir() else []
    out = []
    for p in current(logs[-1]).changed if logs else []:
        try:
            out.append((project / p).resolve().relative_to(project).as_posix())
        except (ValueError, OSError):
            continue  # a file of another project
    return [p for p in out if (project / p).exists()]


def status_line(data: dict, *, color: bool = True) -> str:
    """One line for Claude Code's status bar, or nothing when no code was changed."""
    path = data.get("transcript_path")
    if not isinstance(path, str) or not Path(path).is_file():
        return ""
    state = current(Path(path))
    if not state.ever:
        return ""
    k = len(state.changed)
    files = f"{k} code file{'s' if k != 1 else ''} changed"
    hue, text = {
        PASSED: ("32", "✓ tests passed after the last edit"),
        FAILED: ("31", "✗ the last test run failed"),
        NOTHING: ("31", f"✗ {files}, nothing run since"),
        RAN: ("33", f"~ {files}, code ran, no test"),
        UNCLEAR: ("33", "? something ran since the last edit, maybe a test"),
    }[state.result]
    return f"\033[{hue}m{text}\033[0m" if color else text
