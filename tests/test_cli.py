import argparse
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

import wirecheck
from wirecheck import cli
from wirecheck.model import Finding, Severity

SRC = Path(__file__).resolve().parents[1] / "src"


class R:
    def __init__(self, root, findings):
        self.root = root
        self.base = "HEAD"
        self.findings = findings
        self.files_checked = ["app/a.py"]
        self.duration_s = 0.05
        self.stats = {}

    def counts(self):
        out = {"error": 0, "warning": 0, "info": 0}
        for f in self.findings:
            out[f.severity.value] += 1
        return out


@pytest.fixture
def project(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "a.py").write_text("def run(x):\n    return x\n")
    return tmp_path.resolve()


@pytest.fixture
def fake_engine(monkeypatch):
    try:
        from wirecheck import engine
    except ImportError:
        engine = types.ModuleType("wirecheck.engine")
        engine.FAST_RULES = {"WC101"}
        monkeypatch.setitem(sys.modules, "wirecheck.engine", engine)
    monkeypatch.setattr(wirecheck, "engine", engine, raising=False)
    ns = types.SimpleNamespace(findings=[], calls=[], raise_exc=None)

    def run_check(root, base=None, **kw):
        if ns.raise_exc:
            raise ns.raise_exc
        ns.calls.append({"root": root, "base": base, **kw})
        return R(root, list(ns.findings))

    monkeypatch.setattr(engine, "run_check", run_check, raising=False)
    return ns


ERR = Finding("WC201", Severity.ERROR, "app/a.py", 2, "`run` has no parameter `y`", hint="run(x)")
WARN = Finding("WC402", Severity.WARNING, "app/a.py", 1, "TODO left", hint="finish it")


def test_version_and_help(capsys):
    assert cli.main(["--version"]) == 0
    assert wirecheck.__version__ in capsys.readouterr().out
    assert cli.main([]) == 2
    assert cli.main(["check", "--format", "xml"]) == 2


def test_check_exit_codes(project, fake_engine, capsys):
    root = ["--root", str(project)]
    assert cli.main(["check", *root]) == 0
    assert "no findings" in capsys.readouterr().out
    fake_engine.findings = [WARN]
    assert cli.main(["check", *root]) == 0
    assert cli.main(["check", *root, "--fail-on", "warning"]) == 1
    fake_engine.findings = [ERR, WARN]
    assert cli.main(["check", *root]) == 1
    assert cli.main(["check", *root, "--fail-on", "never"]) == 0
    out = capsys.readouterr().out
    assert "app/a.py:2  WC201" in out and "\033[" not in out


def test_check_passes_options_to_engine(project, fake_engine):
    cli.main(["check", "--root", str(project), "--base", "main", "--no-cache", "app/a.py"])
    call = fake_engine.calls[-1]
    assert call["base"] == "main" and call["paths"] == ["app/a.py"] and call["use_cache"] is False
    assert call["root"] == project and call["staged"] is False
    cli.main(["check", "--root", str(project), "--staged"])
    assert fake_engine.calls[-1]["staged"] is True and fake_engine.calls[-1]["base"] is None
    cli.main(["check", "--root", str(project), "--files", "x.py", "y.py"])
    assert fake_engine.calls[-1]["files"] == ["x.py", "y.py"]
    assert cli.main(["check", "--root", str(project), "--staged", "--base", "main"]) == 2


def test_check_formats_and_output(project, fake_engine, capsys, tmp_path):
    fake_engine.findings = [ERR]
    assert cli.main(["check", "--root", str(project), "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["counts"]["error"] == 1
    out_file = tmp_path / "out" / "r.sarif"
    assert cli.main(["check", "--root", str(project), "--format", "sarif", "--output", str(out_file)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "1 error" in captured.err
    assert json.loads(out_file.read_text())["version"] == "2.1.0"
    cli.main(["check", "--root", str(project), "--format", "github"])
    assert capsys.readouterr().out.startswith("::error file=app/a.py,line=2,")
    cli.main(["check", "--root", str(project), "--color"])
    assert "\033[31m" in capsys.readouterr().out


def test_check_errors_exit_2(project, fake_engine, capsys):
    from wirecheck.gitdiff import GitError

    fake_engine.raise_exc = GitError("unknown base revision 'nope'")
    assert cli.main(["check", "--root", str(project), "--base", "nope"]) == 2
    assert "unknown base revision" in capsys.readouterr().err
    fake_engine.raise_exc = None
    (project / ".wirecheck.toml").write_text("this is = = not toml")
    assert cli.main(["check", "--root", str(project)]) == 2
    assert "configuration" in capsys.readouterr().err
    assert cli.main(["check", "--root", str(project / "missing")]) == 2


def test_explain_lists_rules_with_defaults(capsys):
    from wirecheck.config import ALL_RULES, DEFAULT_OFF

    assert cli.main(["explain"]) == 0
    listing = capsys.readouterr()
    assert listing.err == ""
    assert cli.main(["explain", "--list"]) == 0
    assert capsys.readouterr() == listing

    header, *lines = listing.out.splitlines()
    assert "Default severity" in header and "Enabled by default" in header
    rows = [line.split() for line in lines]
    assert [(rid, name) for rid, name, _, _ in rows] == sorted(ALL_RULES.items())
    assert {rid for rid, _, _, enabled in rows if enabled == "no"} == DEFAULT_OFF
    assert ["WC105", "unknown-member", "error", "yes"] in rows
    assert ["WC301", "orphan-symbol", "warning", "yes"] in rows
    assert ["WC506", "docstring-drift", "info", "no"] in rows


def test_explain(capsys, monkeypatch):
    from wirecheck import config

    monkeypatch.setattr(config, "ALL_RULES", {"WC105": "unknown-member"}, raising=False)
    monkeypatch.setattr(config, "RULE_DOCS", {"WC105": "A member that does not exist."}, raising=False)
    assert cli.main(["explain", "WC105"]) == 0
    out = capsys.readouterr().out
    assert cli.main(["explain", "wc105"]) == 0
    assert capsys.readouterr().out == out
    assert out.startswith("WC105 unknown-member") and "does not exist" in out
    assert cli.main(["explain", "unknown-member"]) == 0
    assert cli.main(["explain", "WC999"]) == 2


def test_context_map_contracts(project, capsys):
    assert cli.main(["context", "run things", "--root", str(project), "--budget", "300"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# wirecheck contract card: run things") and "def run(x)" in out
    assert cli.main(["map", "--root", str(project), "--focus", "app/a.py"]) == 0
    assert capsys.readouterr().out.startswith("app/a.py:")
    assert cli.main(["contracts", "--root", str(project), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "conventions" in data and "registration_hubs" in data and "co_change" in data
    assert cli.main(["contracts", "--root", str(project)]) == 0
    assert "Registration hubs:" in capsys.readouterr().out
    assert cli.main(["contracts", "--root", str(project), "--format", "markdown"]) == 0
    assert capsys.readouterr().out.startswith("# Project conventions")


def test_install_commands(project, capsys):
    assert cli.main(["install", "claude", "--root", str(project)]) == 0
    settings = json.loads((project / ".claude" / "settings.json").read_text())
    assert "Stop" in settings["hooks"] and "PostToolUse" in settings["hooks"]
    assert cli.main(["install", "git", "--root", str(project)]) == 0
    hook = project / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nmine\n")
    assert cli.main(["install", "git", "--root", str(project)]) == 2
    assert "--force" in capsys.readouterr().err
    assert cli.main(["install", "git", "--root", str(project), "--force"]) == 0


def test_module_entry_point(project):
    env = {"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"}
    proc = subprocess.run(
        [sys.executable, "-m", "wirecheck", "--version"], capture_output=True, text=True, env=env, cwd=project
    )
    assert proc.returncode == 0 and proc.stdout.startswith("wirecheck ")
    proc = subprocess.run(
        [sys.executable, "-m", "wirecheck", "hook", "claude-post-tool"],
        input=json.dumps({"cwd": str(project), "tool_input": {"file_path": str(project / "notes.txt")}}),
        capture_output=True,
        text=True,
        env=env,
        cwd=project,
    )
    assert proc.returncode == 0 and proc.stdout == ""


def test_action_yml_is_well_formed():
    yaml = pytest.importorskip("yaml")
    action = yaml.safe_load((Path(__file__).resolve().parents[1] / "action.yml").read_text())
    assert action["runs"]["using"] == "composite"
    assert {"base", "fail-on", "annotations", "python-version", "upload-sarif"} <= set(action["inputs"])
    assert action["inputs"]["upload-sarif"]["default"] == "true"
    uses = [s.get("uses", "") for s in action["runs"]["steps"]]
    assert any(u.startswith("actions/setup-python@v") for u in uses)
    assert any(u.startswith("github/codeql-action/upload-sarif@v") for u in uses)
    script = next(s["run"] for s in action["runs"]["steps"] if s.get("id") == "check")
    assert "--format sarif --output" in script and "--format github" in script


def test_budget_must_be_positive(project, capsys):
    assert cli.positive_int("3") == 3
    for bad in ("0", "-5", "x"):
        with pytest.raises(argparse.ArgumentTypeError):
            cli.positive_int(bad)
    assert cli.main(["map", "--root", str(project), "--budget", "0"]) == 2
    assert cli.main(["context", "fix it", "--root", str(project), "--budget", "-1"]) == 2
    assert "at least 1" in capsys.readouterr().err
