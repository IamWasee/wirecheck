"""Configuration, dependency oracle and convention miner."""

import json
from textwrap import dedent

import pytest

from wirecheck import cli
from wirecheck.config import ALL_RULES, DEFAULT_OFF, DEFAULT_SEVERITY, RULE_DOCS, Config, load_config
from wirecheck.conventions import CAMEL, PASCAL, SNAKE, UPPER, find_hubs, mine, naming_style
from wirecheck.deps import DependencyOracle, declared_distributions, normalise
from wirecheck.index import build_index
from wirecheck.model import Severity


def write(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(dedent(text).lstrip("\n"))


# config -------------------------------------------------------------------------------
def test_every_rule_is_documented_and_numbered_by_family():
    assert set(ALL_RULES) == set(RULE_DOCS) == set(DEFAULT_SEVERITY)
    assert len(ALL_RULES) == 29
    assert {r[2] for r in ALL_RULES} == {"1", "2", "3", "4", "5", "6"}
    assert set(ALL_RULES) >= DEFAULT_OFF


def test_rule_enabled_defaults_and_overrides(tmp_path):
    cfg = Config(root=tmp_path)
    assert cfg.rule_enabled("WC101") and not cfg.rule_enabled("WC506")
    write(
        tmp_path,
        {
            "pyproject.toml": '[tool.wirecheck]\nenable = ["docstring-drift"]\ndisable = ["wc101", "orphan-symbol"]\nfail_on = "warning"\n'
        },
    )
    cfg = load_config(tmp_path)
    assert cfg.rule_enabled("WC506") and not cfg.rule_enabled("WC101") and not cfg.rule_enabled("WC301")
    assert cfg.fail_on.value == "warning"


@pytest.mark.parametrize("rule", ["undefined-name", "WC104", "wc104"])
def test_severity_override_by_rule_name_or_id(tmp_path, capsys, rule):
    write(
        tmp_path,
        {
            "pyproject.toml": f'[tool.wirecheck.severity]\n{rule} = "warning"\n',
            "example.py": "result = missing_name\n",
        },
    )
    exit_code = cli.main(["check", "--root", str(tmp_path), "--files", "example.py", "--format", "json"])
    output = json.loads(capsys.readouterr().out)
    findings = [f for f in output["findings"] if f["rule"] == "WC104"]
    assert [f["severity"] for f in findings] == ["warning"]
    assert exit_code == 0
    assert load_config(tmp_path).severity == {"WC104": Severity.WARNING}


def test_dedicated_config_file_wins_and_bad_config_exits(tmp_path):
    write(tmp_path, {".wirecheck.toml": "min_support = 2\n", "pyproject.toml": "[tool.wirecheck]\nmin_support = 9\n"})
    assert load_config(tmp_path).min_support == 2
    write(tmp_path, {".wirecheck.toml": "min_support = [\n"})
    with pytest.raises(SystemExit):
        load_config(tmp_path)


# deps ---------------------------------------------------------------------------------
def test_declared_dependencies_from_many_formats(tmp_path):
    write(
        tmp_path,
        {
            "pyproject.toml": """
                [project]
                dependencies = ["Requests>=2", "PyYAML"]
                [project.optional-dependencies]
                dev = ["pytest"]
                [tool.poetry.dependencies]
                python = "^3.11"
                httpx = "^0.27"
            """,
            "requirements-dev.txt": "black==24.1\n# comment\n-e git+https://x/y.git#egg=mylib\n",
            "setup.cfg": "[options]\ninstall_requires =\n    click>=8\n",
        },
    )
    names = declared_distributions(tmp_path)
    assert {"requests", "pyyaml", "pytest", "httpx", "black", "mylib", "click"} <= names


def test_setup_cfg_inline_and_multiline_requirements(tmp_path):
    write(
        tmp_path,
        {
            "setup.cfg": """
                [options]
                install_requires = polars>=1
                tests_require = pytest
                [options.extras_require]
                docs = sphinx
                dev =
                    ruff>=0.6
                    helper @ https://example.org/a%20file.whl
                [tool:pytest]
                install_requires = unrelated
            """
        },
    )
    assert declared_distributions(tmp_path) == {"polars", "pytest", "sphinx", "ruff", "helper"}


def test_bad_setup_cfg_does_not_hide_other_manifests(tmp_path):
    write(tmp_path, {"setup.cfg": "[options\ninstall_requires = polars", "requirements.txt": "click"})
    assert declared_distributions(tmp_path) == {"click"}


def test_requirements_follows_r_and_requirement_includes(tmp_path):
    write(
        tmp_path,
        {
            "requirements.txt": """
                -r deps/base.txt  # core deps
                --requirement deps/extra.txt
                --requirement=deps/pinned.txt
                -r deps/missing.txt
                -r ../outside.txt
                -r "deps/quoted.txt"
            """,
            "deps/base.txt": "polars\n-r nested/sub.txt\n",
            "deps/nested/sub.txt": "duckdb\n-r ../base.txt\n",
            "deps/extra.txt": "httpx\n",
            "deps/pinned.txt": "click==8.1.0\n",
            "deps/quoted.txt": "pyyaml\n",
        },
    )
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("should_not_be_read\n")
    try:
        names = declared_distributions(tmp_path)
    finally:
        outside.unlink(missing_ok=True)
    assert {"polars", "duckdb", "httpx", "click", "pyyaml"} <= names
    assert "should-not-be-read" not in names


def test_requirements_include_in_staged_tree(tmp_path):
    import subprocess

    from wirecheck.gitdiff import StagedTree

    write(
        tmp_path,
        {
            "requirements.txt": "-r deps/base.txt\n--requirement deps/missing.txt\n-r ../outside.txt\n",
            "deps/base.txt": "polars\n-r loop.txt\n",
            "deps/loop.txt": "duckdb\n-r base.txt\n",
        },
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    # Remove working-tree files to prove reads come from the git index.
    (tmp_path / "deps" / "base.txt").unlink()
    (tmp_path / "deps" / "loop.txt").unlink()
    oracle = DependencyOracle(tmp_path, set(), staged_tree=StagedTree.load(tmp_path))
    assert {"polars", "duckdb"} <= oracle.declared


def test_dependency_classification(tmp_path):
    write(tmp_path, {"requirements.txt": "pyyaml\nscikit-learn\n"})
    oracle = DependencyOracle(tmp_path, {"myproj"})
    assert oracle.classify("json") == "stdlib"
    assert oracle.classify("myproj") == "project"
    assert oracle.classify("yaml") == "declared"
    assert oracle.classify("sklearn") == "declared"
    assert oracle.classify("surely_not_a_real_pkg_123") == "unknown"
    assert normalise("Foo_Bar.baz") == "foo-bar-baz"


def test_conda_channel_prefix_is_declared(tmp_path):
    write(
        tmp_path,
        {
            "environment.yml": """
                name: demo
                channels:
                  - conda-forge
                dependencies:
                  - conda-forge::polars=1.0
                  - pip:
                    - requests
                """,
        },
    )
    names = declared_distributions(tmp_path)
    assert "polars" in names
    assert "requests" in names
    assert "conda-forge" not in names


def test_conda_dependencies_key_with_comment_is_declared(tmp_path):
    write(
        tmp_path,
        {
            "environment.yml": """
                name: demo
                channels:
                  - conda-forge
                dependencies:  # core
                  - conda-forge::polars=1.0
                  - pip:
                    - requests
                """,
        },
    )
    names = declared_distributions(tmp_path)
    assert "polars" in names
    assert "requests" in names
    assert "conda-forge" not in names


@pytest.mark.parametrize(
    "module, dist",
    [
        ("bson", "pymongo"),
        ("gridfs", "pymongo"),
        ("win32con", "pywin32"),
        ("win32gui", "pywin32"),
        ("win32com", "pywin32"),
        ("pythoncom", "pywin32"),
        ("pywintypes", "pywin32"),
        ("Cryptodome", "pycryptodomex"),
        ("cv2", "opencv-contrib-python-headless"),
        ("imblearn", "imbalanced-learn"),
        ("skopt", "scikit-optimize"),
        ("community", "python-louvain"),
        ("pywt", "PyWavelets"),
        ("pylab", "matplotlib"),
        ("pyximport", "cython"),
        ("pynvml", "nvidia-ml-py"),
        ("cpuinfo", "py-cpuinfo"),
        ("wx", "wxPython"),
        ("AppKit", "pyobjc"),
        ("AppKit", "pyobjc-framework-Cocoa"),
        ("board", "adafruit-blinka"),
        ("bluetooth", "pybluez"),
        ("memcache", "python-memcached"),
        ("telebot", "pyTelegramBotAPI"),
    ],
)
def test_import_name_that_differs_from_the_package_is_declared(tmp_path, module, dist):
    write(tmp_path, {"requirements.txt": f"{dist}\n"})
    assert DependencyOracle(tmp_path, set()).classify(module) == "declared"
    write(tmp_path, {"requirements.txt": "requests\n"})
    assert DependencyOracle(tmp_path, set()).classify(module) != "declared"


# conventions ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name, style",
    [("get_user", SNAKE), ("getUser", CAMEL), ("UserRepo", PASCAL), ("MAX_SIZE", UPPER), ("_private_x", SNAKE)],
)
def test_naming_style(name, style):
    assert naming_style(name) == style


def test_conventions_and_hubs_are_mined_with_evidence(tmp_path):
    files = {"plugins/__init__.py": "from plugins import a, b, c, d\n"}
    for n in "abcd":
        files[f"plugins/{n}.py"] = (
            f"import logging\nlog = logging.getLogger(__name__)\n\ndef run_{n}():\n    log.info('x')\n"
        )
    write(tmp_path, files)
    idx = build_index(tmp_path, load_config(tmp_path), use_cache=False)
    conv = mine(idx)
    assert conv.items["naming.function"].value == SNAKE
    assert conv.items["output.library"].value == "logging"
    hubs = find_hubs(idx, set())
    assert hubs["plugins"].hub_path == "plugins/__init__.py" and len(hubs["plugins"].registered) == 4
    assert conv.to_dict()["conventions"]
