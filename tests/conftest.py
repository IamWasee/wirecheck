"""Keep throwaway repositories isolated, even under a Git-managed home directory."""

import os

import pytest


@pytest.fixture(autouse=True)
def isolate_git_discovery(tmp_path_factory, monkeypatch):
    # A test without a .git directory must not start indexing an ancestor repository.
    ceiling = str(tmp_path_factory.getbasetemp())
    previous = os.environ.get("GIT_CEILING_DIRECTORIES")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", ceiling + os.pathsep + previous if previous else ceiling)
