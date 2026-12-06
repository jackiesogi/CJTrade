"""The scripts in examples/ still run.

An example nobody runs is a README that stops being true. 01 and 02 run
against the offline arenaxd the other integration tests share; 03 is a
strategy file, so `strategy-tool check` is the test.
"""
import json
import os
import subprocess
import sys

import pytest

from tests.integration.conftest import ARENAX_PORT
from tests.integration.conftest import REPO

EXAMPLES = REPO / "examples"


@pytest.mark.parametrize("name", ["01_trade_on_arenax.py", "02_market_data.py"])
def test_a_script_example_runs_against_arenax(arenax_server, name, tmp_path):
    env = {**os.environ, "ARENAX_PORT": str(ARENAX_PORT), "CJTRADE_HOME": str(tmp_path),
           "CJTRADE_OFFLINE": "1", "TZ": "Asia/Taipei"}
    proc = subprocess.run([sys.executable, EXAMPLES / name], cwd=REPO, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_strategy_example_passes_its_own_check(run_tool):
    source = (EXAMPLES / "03_trend_strategy.py").read_text()
    checked = json.loads(run_tool("strategy-tool", "check", stdin=source).stdout)
    assert checked["ok"] is True and checked["diagnostics"] == []
