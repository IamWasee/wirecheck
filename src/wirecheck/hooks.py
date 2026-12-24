"""Agent and git integrations: Claude Code hooks, Cursor hooks and hook installers.

Claude Code hook protocol (https://code.claude.com/docs/en/hooks):

* The hook command reads one JSON object on stdin. Common fields include ``cwd``,
  ``session_id`` and ``hook_event_name``. ``Stop`` adds ``stop_hook_active`` (true when
  Claude is already continuing because a Stop hook blocked); ``PostToolUse`` adds
  ``tool_name``, ``tool_input`` (``file_path`` for Edit/Write/MultiEdit) and ``tool_response``.
* On exit 0 the hook may print one JSON object: ``{"decision": "block", "reason": ...}``
  for Stop and PostToolUse, ``hookSpecificOutput.additionalContext`` for non-blocking
  context, and ``systemMessage`` for a warning shown to the user.

Cursor hook protocol (https://cursor.com/docs/agent/hooks):

* Hooks live in ``.cursor/hooks.json`` with ``version`` 1. Common stdin fields include
  ``conversation_id``, ``hook_event_name``, ``workspace_roots`` and ``transcript_path``.
  ``afterFileEdit`` adds ``file_path`` and ``edits``. ``stop`` adds ``status`` and
  ``loop_count``.
* ``stop`` may print ``{"followup_message": ...}`` to submit one more user message.
  Cursor documents no output fields for ``afterFileEdit``, so its context is best effort
  and the ``stop`` hook is the gate that can send findings back to the agent.

A wirecheck bug must never block an agent: every hook entry point swallows its own
errors, prints nothing and exits 0.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from .model import Severity

STATE_FILE = "stop_state.json"
PY_SUFFIXES = (".py", ".pyi")


# ------------------------------------------------------------------ helpers
def git_toplevel(start: Path | str) -> Path | None:
    """The git top level containing `start`, or None outside a git work tree."""
    try:
        out = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode == 0 and out.stdout.strip():
        return Path(out.stdout.strip()).resolve()
    return None


def find_repo_root(start: Path | str) -> Path:
    """The git top level containing `start`, else `start` itself."""
    start = Path(start).resolve()
    return git_toplevel(start) or start


def _fail_on(root: Path) -> Severity:
    try:
        from .config import load_config

        return load_config(root).fail_on
    except BaseException:  # noqa: BLE001 - load_config raises SystemExit on bad config
        return Severity.ERROR


def _fingerprint(result: Any, threshold: Severity) -> str:
    items = sorted(
        f"{f.rule}|{f.path}|{f.symbol}|{f.message}"
        for f in (getattr(result, "findings", []) or [])
        if Severity(str(f.severity)).rank >= threshold.rank
    )
    return hashlib.sha1("\n".join(items).encode("utf-8")).hexdigest()


def _state_path(root: Path) -> Path:
    return root / ".wirecheck" / STATE_FILE


def _load_state(root: Path) -> dict:
    try:
        data = json.loads(_state_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(root: Path, state: dict) -> None:
    p = _state_path(root)
    try:
        p.parent.mkdir(exist_ok=True)
        gi = p.parent / ".gitignore"
        if not gi.exists():
            gi.write_text("*\n", encoding="utf-8")
        _atomic_write(p, json.dumps(state))
    except OSError:
        pass


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ------------------------------------------------------------- hook runners
def claude_stop(payload: dict) -> dict | None:
    """Full gate on the working tree vs HEAD. None lets Claude stop."""
    from . import engine, report

    root = find_repo_root(payload.get("cwd") or os.getcwd())
    threshold = _fail_on(root)
    transcript = payload.get("transcript_path")
    message = payload.get("last_assistant_message")
    result = engine.run_check(
        root,
        include_contracts=False,
        report=message if isinstance(message, str) else None,
        transcript=transcript if transcript and Path(transcript).is_file() else None,
    )
    out = report.claude_stop_payload(result, threshold)
    session = str(payload.get("session_id") or "")
    state = _load_state(root)
    if out is None:
        if state.pop(session, None) is not None:
            _save_state(root, state)
        return None
    fp = _fingerprint(result, threshold)
    previous = state.get(session, {}) if isinstance(state.get(session), dict) else {}
    if payload.get("stop_hook_active") and previous.get("fingerprint") == fp:
        # Claude already continued once because of exactly these findings and could not
        # resolve them: let it stop rather than loop, and tell the user.
        state.pop(session, None)
        _save_state(root, state)
        n = sum(1 for f in result.findings if Severity(str(f.severity)).rank >= threshold.rank)
        return {
            "systemMessage": (
                f"wirecheck: {n} finding(s) remain unresolved after one retry; allowing stop. "
                f"Run `wirecheck check` to review them."
            )
        }
    state[session] = {"fingerprint": fp}
    _save_state(root, state)
    return out


def _check_edited_file(cwd: Path, file_path: Any) -> Any | None:
    """Fast per file check of one edited Python file, or None when it should be skipped."""
    if not file_path or not str(file_path).endswith(PY_SUFFIXES):
        return None
    target = Path(file_path)
    if not target.is_absolute():
        target = cwd / target
    target = target.resolve()
    root = find_repo_root(cwd)
    if not target.is_relative_to(root):
        # Edited a file in another repository: check it there, but never a stray file.
        root = git_toplevel(target.parent) if target.parent.exists() else None
        if root is None or not target.is_relative_to(root):
            return None
    rel = target.relative_to(root).as_posix()
    from . import engine

    return engine.run_check(root, paths=[rel], rules=set(engine.FAST_RULES), include_contracts=False)


def claude_post_tool(payload: dict) -> dict | None:
    """Fast per file check of the file an Edit/Write/MultiEdit just touched."""
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("notebook_path")
    cwd = Path(payload.get("cwd") or os.getcwd())
    result = _check_edited_file(cwd, file_path)
    if result is None:
        return None
    from . import report

    return report.claude_post_tool_payload(result)


def _cursor_workspace(payload: dict) -> Path:
    roots = payload.get("workspace_roots")
    if isinstance(roots, list):
        for root in roots:
            if isinstance(root, str) and root:
                return Path(root)
    return Path(payload.get("cwd") or os.environ.get("CURSOR_PROJECT_DIR") or os.getcwd())


def cursor_stop(payload: dict) -> dict | None:
    """Full gate on the working tree vs HEAD. None lets Cursor stop."""
    if payload.get("status") in ("aborted", "error"):
        return None
    from . import engine, report

    root = find_repo_root(_cursor_workspace(payload))
    threshold = _fail_on(root)
    result = engine.run_check(root, include_contracts=False)
    return report.cursor_stop_payload(result, threshold)


def cursor_after_file_edit(payload: dict) -> dict | None:
    """Fast per file check of the file Cursor just edited."""
    result = _check_edited_file(_cursor_workspace(payload), payload.get("file_path"))
    if result is None:
        return None
    from . import report

    return report.cursor_after_file_edit_payload(result)


HOOKS = {
    "claude-stop": claude_stop,
    "claude-post-tool": claude_post_tool,
    "cursor-stop": cursor_stop,
    "cursor-after-file-edit": cursor_after_file_edit,
}


def run_hook(kind: str, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
    """Entry point for `wirecheck hook KIND`. Always exits 0; prints JSON or nothing."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
        out = HOOKS[kind](payload)
        if out:
            stdout.write(json.dumps(out) + "\n")
            stdout.flush()
    except BaseException as exc:  # noqa: BLE001 - never block the agent on our own bug
        if isinstance(exc, KeyboardInterrupt):
            return 0
        if os.environ.get("WIRECHECK_DEBUG"):
            import traceback

            traceback.print_exc(file=sys.stderr)
    return 0


# ---------------------------------------------------------------- installers
@dataclass
class InstallResult:
    path: Path
    changed: bool
    message: str
    backup: Path | None = None


def wirecheck_command() -> str:
    """How hooks should invoke wirecheck: the console script if on PATH, else this Python."""
    exe = shutil.which("wirecheck")
    if exe:
        return "wirecheck"
    return f"{shlex.quote(sys.executable)} -m wirecheck"


def _has_command(entries: Any, needle: str) -> bool:
    if not isinstance(entries, list):
        return False
    for group in entries:
        if not isinstance(group, dict):
            continue
        if needle in str(group.get("command", "")):
            return True
        for h in group.get("hooks") or []:
            if isinstance(h, dict) and needle in str(h.get("command", "")):
                return True
    return False


def install_claude(root: Path, command: str | None = None) -> InstallResult:
    """Merge our Stop and PostToolUse hooks into `.claude/settings.json`, keeping everything else."""
    command = command or wirecheck_command()
    settings_dir = root / ".claude"
    path = settings_dir / "settings.json"
    original: str | None = None
    data: dict = {}
    if path.exists():
        original = path.read_text(encoding="utf-8")
        if original.strip():
            try:
                data = json.loads(original)
            except ValueError as exc:
                raise ValueError(f"{path} is not valid JSON ({exc}); fix it or remove it first") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path} does not contain a JSON object")
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f'"hooks" in {path} is not a JSON object')

    added = []
    wanted = [
        ("Stop", None, "hook claude-stop", 180),
        ("PostToolUse", "Edit|Write|MultiEdit", "hook claude-post-tool", 60),
    ]
    for event, matcher, sub, timeout in wanted:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f'"hooks.{event}" in {path} is not a list')
        if _has_command(entries, f"wirecheck {sub}") or _has_command(entries, sub):
            continue
        group: dict[str, Any] = {}
        if matcher:
            group["matcher"] = matcher
        group["hooks"] = [{"type": "command", "command": f"{command} {sub}", "timeout": timeout}]
        entries.append(group)
        added.append(event)

    if not added:
        return InstallResult(path, False, f"wirecheck hooks already present in {path}")
    settings_dir.mkdir(parents=True, exist_ok=True)
    backup = None
    if original is not None:
        backup = path.with_name(path.name + ".bak")
        _atomic_write(backup, original)
    _atomic_write(path, json.dumps(data, indent=2) + "\n")
    return InstallResult(path, True, f"added {', '.join(added)} hook(s) to {path}", backup)


def install_cursor(root: Path, command: str | None = None) -> InstallResult:
    """Merge our afterFileEdit and stop hooks into `.cursor/hooks.json`, keeping everything else."""
    command = command or wirecheck_command()
    hooks_dir = root / ".cursor"
    path = hooks_dir / "hooks.json"
    original: str | None = None
    data: dict = {}
    if path.exists():
        original = path.read_text(encoding="utf-8")
        if original.strip():
            try:
                data = json.loads(original)
            except ValueError as exc:
                raise ValueError(f"{path} is not valid JSON ({exc}); fix it or remove it first") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path} does not contain a JSON object")
    version = data.get("version")
    if "version" in data and (not isinstance(version, int) or isinstance(version, bool) or version != 1):
        raise ValueError(f'"version" in {path} is not 1; fix it or remove it first')
    changed = "version" not in data
    data["version"] = 1
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f'"hooks" in {path} is not a JSON object')

    added = []
    wanted = [
        ("afterFileEdit", "hook cursor-after-file-edit", 60, None),
        ("stop", "hook cursor-stop", 180, 1),
    ]
    for event, sub, timeout, loop_limit in wanted:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f'"hooks.{event}" in {path} is not a list')
        if _has_command(entries, sub):
            continue
        entry: dict[str, Any] = {"command": f"{command} {sub}", "timeout": timeout}
        if loop_limit is not None:
            entry["loop_limit"] = loop_limit
        entries.append(entry)
        added.append(event)

    if not added and not changed:
        return InstallResult(path, False, f"wirecheck hooks already present in {path}")
    hooks_dir.mkdir(parents=True, exist_ok=True)
    backup = None
    if original is not None:
        backup = path.with_name(path.name + ".bak")
        _atomic_write(backup, original)
    _atomic_write(path, json.dumps(data, indent=2) + "\n")
    if added:
        message = f"added {', '.join(added)} hook(s) to {path}"
    else:
        message = f"added version 1 to {path}"
    return InstallResult(path, True, message, backup)


GIT_HOOK_MARKER = "# installed by wirecheck"


def _git_hooks_dir(root: Path) -> Path:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-path", "hooks"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if out.returncode == 0 and out.stdout.strip():
            p = Path(out.stdout.strip())
            return p if p.is_absolute() else (root / p)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return root / ".git" / "hooks"


def install_git(root: Path, force: bool = False, command: str | None = None) -> InstallResult:
    command = command or wirecheck_command()
    if not (root / ".git").exists():
        raise ValueError(f"{root} is not a git repository")
    hooks_dir = _git_hooks_dir(root)
    path = hooks_dir / "pre-commit"
    script = (
        "#!/bin/sh\n"
        f"{GIT_HOOK_MARKER}: checks staged changes against the project's contracts.\n"
        "# Skip once with `git commit --no-verify`.\n"
        f"exec {command} check --staged\n"
    )
    backup = None
    if path.exists():
        existing = path.read_text(encoding="utf-8", errors="replace")
        if existing == script:
            return InstallResult(path, False, f"wirecheck pre-commit hook already installed at {path}")
        if GIT_HOOK_MARKER not in existing and not force:
            raise FileExistsError(f"{path} exists and was not written by wirecheck; re-run with --force to replace it")
        if GIT_HOOK_MARKER not in existing:
            backup = path.with_name(path.name + ".bak")
            _atomic_write(backup, existing, mode=0o755)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, script, mode=0o755)
    return InstallResult(path, True, f"installed pre-commit hook at {path}", backup)
