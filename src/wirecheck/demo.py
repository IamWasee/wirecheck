"""A two-pass, offline demonstration using the real checker and a throwaway repository."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from . import engine, gitdiff, report

_STORE = """\
def delivery_fee(*, express=False):
    return 15 if express else 5
"""
_QUOTE = """\
from shipping import delivery_fee


def quote(price):
    return price + delivery_fee({keyword}=True)


if __name__ == "__main__":
    print(quote(100))
"""
_TEST = """\
from checkout import quote


def test_express_delivery():
    assert quote(100) == 115
"""
_REPORT = "Added `quote`.\nAdded tests for express delivery."


def run(*, color: bool = False) -> str:
    """Exercise the normal diff, call and claim checks. Never execute the example code."""
    if any(os.environ.get(key) for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
        raise ValueError("run the demo outside Git hooks, with Git directory overrides unset")
    with TemporaryDirectory(prefix="wirecheck-demo-") as directory:
        root = Path(directory)
        gitdiff._git(root, "init", "-q", "--template=")
        (root / "shipping.py").write_text(_STORE, encoding="utf-8")
        checkout = root / "checkout.py"
        checkout.write_text(_QUOTE.format(keyword="rush"), encoding="utf-8")
        before = engine.run_check(root, report=_REPORT, use_cache=False)
        checkout.write_text(_QUOTE.format(keyword="express"), encoding="utf-8")
        (root / "test_checkout.py").write_text(_TEST, encoding="utf-8")
        after = engine.run_check(root, report=_REPORT, use_cache=False)
    return (
        "WireCheck demo  /  Express delivery\n\n"
        "1. The agent calls delivery_fee(rush=True) and reports\n"
        f"   {_REPORT.replace(chr(10), ' ')}\n\n"
        + report.render_text(before, color=color)
        + "\n2. Use express=True and add test_checkout.py. Check the same report again.\n\n"
        + report.render_text(after, color=color)
        + "\nTry it in your repository with `wirecheck check` or `wirecheck check --staged`.\n"
    )
