"""backtest runs a strategy over recorded bars; insight reads what it left behind.

One backtest is run for the module, against the offline arenaxd every
integration test shares (recorded 1m bars, 2025-04-07 .. 04-18). insight then
reads the result from the same reports folder, as a user would.
"""
import json
import re

import pytest

from tests.integration.conftest import ARENAX_PORT
from tests.integration.conftest import make_tool_runner


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return make_tool_runner(tmp_path_factory.mktemp("backtest") / "home")


@pytest.fixture(scope="module")
def backtest(tools, arenax_server):
    done = tools("backtest", "--symbol", "2330", "--start", "2025-04-07", "--duration", "5",
                 "--interval", "1m", "--no-browser", env={"ARENAX_PORT": str(ARENAX_PORT)})
    assert done.returncode == 0, done.stdout[-1200:] + done.stderr[-1200:]
    return done


@pytest.fixture(scope="module")
def session(backtest):
    """The 8-hex id the backtest prints for insight."""
    found = re.search(r"insight ([0-9a-f]{8})", backtest.stdout)
    assert found, backtest.stdout[-800:]
    return found.group(1)


class TestBacktest:
    def test_it_saves_a_result_and_an_html_report(self, tools, backtest, session):
        reports = tools.home / "data" / "reports"
        assert (reports / f"oneshot_2330_{session}.pkl").is_file()
        assert (reports / f"oneshot_2330_{session}.html").is_file()

    def test_it_prints_the_numbers_a_run_is_judged_by(self, backtest):
        assert "Round trips" in backtest.stdout and "Max drawdown" in backtest.stdout

    def test_a_symbol_the_server_has_no_bars_for_fails_with_one_line(self, tools, arenax_server):
        done = tools("backtest", "--symbol", "9999", "--start", "2025-04-07", "--duration", "5",
                     "--interval", "1m", "--no-browser", env={"ARENAX_PORT": str(ARENAX_PORT)})
        assert done.returncode == 1
        assert "No kbars found for 9999 in range 2025-04-07 - 2025-04-12" in done.stderr
        assert "Traceback" not in done.stderr


class TestInsight:
    def test_the_run_is_listed(self, tools, session):
        done = tools("insight", "--list")
        assert done.returncode == 0, done.stderr
        assert f"2330_{session}" in done.stdout and "oneshot" in done.stdout

    def test_a_report_is_printed_and_written_beside_the_run(self, tools, session):
        done = tools("insight", session, "--stdout")
        assert done.returncode == 0, done.stderr[-800:]
        assert f"# Run insight — {session}" in done.stdout
        reports = tools.home / "data" / "reports"
        assert (reports / f"oneshot_2330_{session}.insight.md").is_file()
        data = json.loads((reports / f"oneshot_2330_{session}.insight.json").read_text())
        assert data

    def test_an_unknown_run_is_an_error_not_a_traceback(self, tools, session):
        done = tools("insight", "deadbeef")
        assert done.returncode != 0
        assert "Traceback" not in done.stderr
