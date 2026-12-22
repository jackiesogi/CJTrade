# Root conftest.py — applies to all tests under tests/
#
# Every test is a pytest test: plain `assert`, fixtures, `monkeypatch` for
# fakes. Nothing judges a result by a script's exit code or by reading
# printed output.
#
# Layout:
#   tests/unit/        Pure unit tests (no network, no disk I/O)
#   tests/integration/ Tests that require an ArenaX server or real broker
#   tests/manual/      Tests run by hand against a real broker or a running
#                      arenaxd. Not in testpaths, and skipped unless pytest
#                      gets --manual.
#
# Run commands:
#   pytest                      # unit + integration (integration skips itself
#                               # when no ArenaX server is listening)
#   pytest tests/unit/          # only unit tests
#   pytest tests/integration/   # only integration tests
#   pytest -m "not integration" # skip anything needing external services
#   pytest tests/manual --manual  # hand-run tests; real account, real orders
#
# Naming: a test is named after the behaviour it checks, as a sentence
# (test_cancelling_a_filled_order_is_rejected), never after a running number.
# pytest already runs tests in the order they are written, so a number adds
# nothing but a sequence to keep renumbering.
from pathlib import Path

import pytest

_TESTS = Path(__file__).parent
_MARKED_DIRS = ("unit", "integration", "manual")


def pytest_addoption(parser):
    # Registered here, not in the conftest that reads them: pytest only
    # accepts options from conftests it loads at startup.
    parser.addoption(
        "--cjshell-broker", choices=("arenax", "sinopac"), default="arenax",
        help="broker for tests/integration/cjshell. sinopac logs in to Sinopac "
             "and places real odd-lot orders unless SINOPAC_SIMULATION=y.")
    parser.addoption(
        "--manual", action="store_true",
        help="run tests/manual. They use a real Sinopac account (real orders) "
             "or an arenaxd already listening on :8801.")


def pytest_collection_modifyitems(config, items):
    """Mark every test by the directory it lives in; skip manual by default.

    Keeps the `unit` / `integration` / `manual` markers registered in
    pyproject.toml true without asking each file to remember to declare them.
    """
    skip_manual = pytest.mark.skip(reason="hand-run test; pass --manual to run it")
    for item in items:
        try:
            top = Path(item.fspath).relative_to(_TESTS).parts[0]
        except ValueError:
            continue
        if top in _MARKED_DIRS:
            item.add_marker(getattr(pytest.mark, top))
        if top == "manual" and not config.getoption("--manual"):
            item.add_marker(skip_manual)


def pytest_make_parametrize_id(config, val, argname):
    """Give str-like values without __len__ a plain parametrize ID.

    shioaji >= 1.7 enums (Action, OrderStatus, ...) pass isinstance(val, str)
    but are compiled types with no __len__. pytest >= 9.2 calls len() on every
    str parameter while building IDs, so collection aborts. Only root-level
    conftests can define this hook; it is not called per directory.
    """
    if isinstance(val, str):
        try:
            len(val)
        except TypeError:
            # The member's value ("Buy", "Filled"), which is what pytest used
            # as the ID before 9.2, so existing test IDs do not change.
            return str(getattr(val, "value", val))
    return None


@pytest.fixture(autouse=True)
def _wall_clock_logs():
    """Each test starts with log lines on the wall clock; a replay set elsewhere does not leak."""
    from cjtrade.pkgs.logger import set_market_clock
    set_market_clock(None)
    yield
    set_market_clock(None)
