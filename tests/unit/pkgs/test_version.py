"""cjtrade.pkgs.version: what every tool reports as the running version."""
import subprocess

from cjtrade.pkgs import version


def test_the_installed_version_is_always_there():
    version.describe.cache_clear()
    assert version.describe()["version"]


def test_outside_a_checkout_there_is_no_commit(monkeypatch):
    def no_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(subprocess, "check_output", no_git)
    version.describe.cache_clear()
    try:
        d = version.describe()
        assert (d["commit"], d["dirty"]) == (None, None)
        assert version.version_string() == d["version"]
    finally:
        version.describe.cache_clear()


def test_a_checkout_adds_the_commit_and_says_when_it_is_modified(monkeypatch):
    answers = {"rev-parse": b"abc1234\n", "status": b" M src/x.py\n"}
    monkeypatch.setattr(subprocess, "check_output",
                        lambda argv, **k: answers[argv[1]])
    version.describe.cache_clear()
    try:
        assert version.version_string().endswith("(abc1234, modified)")
    finally:
        version.describe.cache_clear()
