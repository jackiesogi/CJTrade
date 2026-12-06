"""preload-prices: fill a price file ahead of time, then replay it offline."""
import json
import subprocess
import time
from datetime import datetime

import pytest
import requests
from cjtrade.pkgs.marketdata import PriceCache

from tests.integration.conftest import BIN
from tests.integration.conftest import free_port
from tests.integration.conftest import load_price_fixture
from tests.integration.conftest import PRICES
from tests.integration.conftest import REPO

WEEK = ("2025-04-07", "2025-04-12")          # five sessions in the recorded bars


@pytest.fixture
def source_db(tmp_path):
    """A price file standing in for the shared cache: what there is to copy from."""
    path = tmp_path / "source.db"
    load_price_fixture(PRICES, path)
    return path


def _bars(path, start, end):
    return PriceCache(str(path)).get_kbars("2330", datetime.fromisoformat(start),
                                           datetime.fromisoformat(end), "1m")


def test_a_window_is_copied_into_a_new_file_with_no_network(run_tool, source_db, tmp_path):
    new = tmp_path / "not" / "yet" / "exp.db"
    done = run_tool("preload-prices", f"--data=cache:{new},cache:{source_db}",
                    "--symbols=2330", f"--start={WEEK[0]}", f"--end={WEEK[1]}", "--interval=1m")
    assert done.returncode == 0, done.stderr
    assert new.is_file()
    copied, original = _bars(new, *WEEK), _bars(source_db, *WEEK)
    assert len(copied) == len(original) > 1000
    assert [(b.timestamp, b.close) for b in copied] == [(b.timestamp, b.close) for b in original]


def test_a_bad_data_spec_is_a_usage_error_that_names_the_entry(run_tool, tmp_path):
    done = run_tool("preload-prices", "--data=cache,bloomberg", "--symbols=2330",
                    f"--start={WEEK[0]}")
    assert done.returncode == 2
    assert "unknown entry 'bloomberg'" in done.stderr


def test_the_filled_file_replays_in_arenaxd(source_db, tmp_path):
    """The documented flow: preload, then start arenaxd on the file alone."""
    new, port = tmp_path / "exp.db", free_port()
    env = {"PATH": "/usr/bin:/bin", "CJTRADE_HOME": str(tmp_path / "home"),
           "CJTRADE_OFFLINE": "1", "TZ": "Asia/Taipei"}
    subprocess.run([str(BIN / "preload-prices"), f"--data=cache:{new},cache:{source_db}",
                    "--symbols=2330", f"--start={WEEK[0]}", f"--end={WEEK[1]}"],
                   env=env, check=True, capture_output=True, cwd=REPO, timeout=120)
    server = subprocess.Popen(
        [str(BIN / "arenaxd"), "--backend=backtest", f"--port={port}", f"--data=cache:{new}",
         "--start-date=2025-04-08", "--preload-days=2"],
        env=env, cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 60
        while True:
            assert server.poll() is None, server.stderr.read()[-1500:]
            try:
                if requests.get(f"http://127.0.0.1:{port}/health", timeout=2).json().get("running"):
                    break
            except requests.RequestException:
                pass
            assert time.monotonic() < deadline, "arenaxd did not come up"
            time.sleep(0.5)
        clock = requests.get(f"http://127.0.0.1:{port}/api/v1/clock", timeout=5).json()
        assert clock["mock_init_time"] == "2025-04-08T09:00:00"
    finally:
        server.terminate()
        server.wait(timeout=20)
