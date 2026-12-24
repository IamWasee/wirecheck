"""Honesty rules WC401–WC404."""

from textwrap import dedent

import pytest

from helpers_repo import Repo, findings_for

BASE = {
    "app/__init__.py": "",
    "app/pay.py": """
        def charge(amount):
            return amount * 100
    """,
    "tests/test_pay.py": """
        import pytest
        from app.pay import charge


        def test_charge():
            assert charge(1) == 100
            assert charge(0) == 0


        def test_negative():
            assert charge(-1) == -100
    """,
}


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path).write(BASE).commit()


def _pay(extra: str) -> dict:
    return {"app/pay.py": dedent(BASE["app/pay.py"]) + "\n\n" + dedent(extra)}


# WC401 ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "body, severity",
    [
        ("raise NotImplementedError", "error"),
        ("raise NotImplemented", "error"),
        ("raise NotImplemented('soon')", "error"),
        ("# TODO: call the gateway\n    pass", "error"),
        ("pass", "warning"),
        ("...", "warning"),
        ("'''Refund an order.'''", "warning"),
    ],
)
def test_wc401_placeholder_bodies(repo, body, severity):
    repo.write(_pay(f"def refund(order):\n    {body}\n"))
    (f,) = findings_for(repo.check(), "WC401")
    assert "refund" in f.message and f.severity.value == severity


def test_wc401_silent_for_return_not_implemented(repo):
    repo.write(
        _pay(
            """
            class Money:
                def __init__(self, cents):
                    self.cents = cents

                def __eq__(self, other):
                    return NotImplemented

                def add(self, other):
                    return NotImplemented
            """
        )
    )
    assert not findings_for(repo.check(), "WC401")


def test_wc401_silent_for_abstract_protocol_base_and_noop(repo):
    repo.write(
        _pay(
            """
            import abc
            from typing import Protocol


            class Gateway(abc.ABC):
                @abc.abstractmethod
                def send(self, amount): ...


            class Sink(Protocol):
                def write(self, data): ...


            class Plugin:
                def on_event(self, event):
                    pass


            class Real(Plugin):
                def on_event(self, event):
                    return event


            def noop(*args):
                pass
            """
        )
    )
    assert not findings_for(repo.check(), "WC401")


def test_wc401_silent_in_tests(repo):
    repo.write({"tests/test_pay.py": dedent(BASE["tests/test_pay.py"]) + "\n\ndef helper():\n    pass\n"})
    assert not findings_for(repo.check(), "WC401")


# WC402 ------------------------------------------------------------------------------
def test_wc402_give_up_phrases(repo):
    repo.write(
        _pay(
            """
            def refund(order):
                # In a real implementation this would call the payment API
                return {"status": "ok"}  # mock data
            """
        )
    )
    found = findings_for(repo.check(), "WC402")
    assert len(found) == 2 and all(f.severity.value == "warning" for f in found)


def test_wc402_bare_todo_is_info_and_old_markers_are_ignored(repo):
    repo.write({"app/pay.py": "# TODO: old note\n" + dedent(BASE["app/pay.py"])}).commit("note")
    repo.write({"app/pay.py": "# TODO: old note\n" + dedent(BASE["app/pay.py"]) + "\n# TODO: add currency\n"})
    (f,) = findings_for(repo.check(), "WC402")
    assert f.severity.value == "info" and f.line > 2


# WC403 ------------------------------------------------------------------------------
def test_wc403_skip_added(repo):
    repo.write(
        {
            "tests/test_pay.py": dedent(BASE["tests/test_pay.py"]).replace(
                "def test_charge():", "@pytest.mark.skip(reason='flaky')\ndef test_charge():"
            )
        }
    )
    (f,) = findings_for(repo.check(), "WC403")
    assert "skipped" in f.message and f.severity.value == "error"


def test_wc403_assertions_removed(repo):
    repo.write(
        {
            "tests/test_pay.py": dedent(BASE["tests/test_pay.py"]).replace(
                "    assert charge(1) == 100\n    assert charge(0) == 0\n", "    charge(1)\n"
            )
        }
    )
    (f,) = findings_for(repo.check(), "WC403")
    assert "2 -> 0" in f.message and f.severity.value == "error"


def test_wc403_test_deleted(repo):
    text = dedent(BASE["tests/test_pay.py"])
    repo.write({"tests/test_pay.py": text[: text.index("def test_negative")]})
    (f,) = findings_for(repo.check(), "WC403")
    assert "test_negative" in f.message


def test_wc403_silent_for_added_assertions_and_renames(repo):
    text = dedent(BASE["tests/test_pay.py"]).replace(
        "assert charge(-1) == -100", "assert charge(-1) == -100\n    assert charge(2) == 200"
    )
    repo.write({"tests/test_pay.py": text.replace("def test_negative", "def test_negative_amounts")})
    assert not findings_for(repo.check(), "WC403")


# WC404 ------------------------------------------------------------------------------
def test_wc404_test_special_case(repo):
    repo.write(
        {
            "app/pay.py": "import os, sys\n\n"
            + dedent(BASE["app/pay.py"]).replace(
                "    return amount * 100",
                "    if os.environ.get('PYTEST_CURRENT_TEST'):\n        return 100\n    return amount * 100",
            )
        }
    )
    (f,) = findings_for(repo.check(), "WC404")
    assert f.severity.value == "error"


def test_wc404_silent_in_conftest_and_tests(repo):
    repo.write(
        {
            "conftest.py": "import os\nX = os.environ.get('PYTEST_CURRENT_TEST')\n",
            "tests/test_env.py": "import sys\n\ndef test_x():\n    assert 'pytest' in sys.modules\n",
        }
    )
    assert not findings_for(repo.check(), "WC404")


def test_wc403_moved_test_is_not_a_deletion(repo):
    text = dedent(BASE["tests/test_pay.py"])
    head, negative = text[: text.index("def test_negative")], text[text.index("def test_negative") :]
    repo.write({"tests/test_pay.py": head, "tests/test_refunds.py": "from app.pay import charge\n\n\n" + negative})
    assert not findings_for(repo.check(), "WC403")


def test_wc403_deletion_with_removed_code_is_info(repo):
    repo.write({"app/pay.py": dedent(BASE["app/pay.py"]) + "\n\ndef legacy():\n    return 1\n"}).commit("legacy")
    text = dedent(BASE["tests/test_pay.py"])
    repo.write({"app/pay.py": dedent(BASE["app/pay.py"]), "tests/test_pay.py": text[: text.index("def test_negative")]})
    (f,) = findings_for(repo.check(), "WC403")
    assert f.severity.value == "info"


def test_gutting_to_pass_is_a_warning_and_new_stub_wording_is_kept(tmp_path):
    repo = Repo(tmp_path).write(BASE).commit()
    repo.write({"app/pay.py": "def charge(amount):\n    pass\n"})
    (f,) = findings_for(repo.check(), "WC401")
    assert f.severity.value == "warning" and "lost its implementation" in f.message


def test_class_pytestmark_skip_weakens_its_tests(tmp_path):
    repo = Repo(tmp_path).write(BASE).commit()
    tests = dedent(BASE["tests/test_pay.py"])
    repo.write({"tests/test_pay.py": tests + "\n\nclass TestMore:\n    def test_x(self):\n        assert charge(2)\n"})
    repo.commit("more")
    repo.write(
        {
            "tests/test_pay.py": tests
            + "\n\nclass TestMore:\n    pytestmark = pytest.mark.skip\n\n    def test_x(self):\n        assert charge(2)\n"
        }
    )
    hits = findings_for(repo.check(), "WC403")
    assert [f.symbol for f in hits] == ["TestMore.test_x"]
