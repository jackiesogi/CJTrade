"""preload-prices reads a window through --data as arenaxd would; the caches keep it."""
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.apps import preload_prices
from cjtrade.pkgs.marketdata import build
from cjtrade.pkgs.marketdata import DataSpecError
from cjtrade.pkgs.marketdata import PriceCache
from cjtrade.pkgs.models.kbar import Kbar

DAY = datetime(2025, 4, 14)


def _fill(path, symbol="2330", day=DAY, n=5):
    cache = PriceCache(str(path))
    bars = [Kbar(day.replace(hour=9) + timedelta(minutes=m), 1, 1, 1, 1, 1, symbol)
            for m in range(1, n + 1)]
    cache.store(symbol, "1m", bars, "test")
    cache.mark_fetched(symbol, "1m", day, day + timedelta(days=1), "test")
    cache.close()


def _bars(path):
    return PriceCache(str(path)).get_kbars("2330", DAY, DAY + timedelta(days=1), "1m")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("CJTRADE_OFFLINE", "1")      # no download is possible here


def test_a_window_is_copied_from_one_cache_into_the_one_in_front(tmp_path):
    _fill(tmp_path / "big.db")
    exp = tmp_path / "exp.db"
    total = preload_prices.preload(f"cache:{exp},cache:{tmp_path / 'big.db'}", ["2330"],
                                   "2025-04-14", "2025-04-15", ["1m"])
    assert total == 5
    assert len(_bars(exp)) == 5


def test_a_cache_that_does_not_exist_is_created_with_its_directory(tmp_path):
    _fill(tmp_path / "big.db")
    new = tmp_path / "new" / "dir" / "exp.db"
    preload_prices.preload(f"cache:{new},cache:{tmp_path / 'big.db'}", ["2330"],
                           "2025-04-14", "2025-04-15", ["1m"])
    assert new.is_file() and len(_bars(new)) == 5


def test_arenax_reading_the_same_spec_creates_and_fills_the_file_too(tmp_path):
    """The same --data, read by a server instead of up front, leaves the same file."""
    _fill(tmp_path / "big.db")
    new = tmp_path / "srv" / "exp.db"
    stack = build(f"cache:{new},cache:{tmp_path / 'big.db'}")
    assert len(stack.data.get_kbars("2330", DAY, DAY + timedelta(days=1), "1m")) == 5
    assert new.is_file() and len(_bars(new)) == 5


def test_a_spec_with_no_cache_still_runs_and_warns_that_nothing_keeps_the_bars(tmp_path, caplog):
    with caplog.at_level("WARNING"):
        total = preload_prices.preload("yfinance", ["2330"], "2025-04-14", "2025-04-15", ["1m"])
    assert total == 0                                  # offline: yfinance answers nothing
    assert "names no cache, so nothing keeps the bars" in caplog.text
    assert "--data=cache:exp.db,yfinance" in caplog.text


def test_the_command_line_names_the_front_cache_which_holds_it_all(tmp_path, capsys):
    _fill(tmp_path / "big.db")
    exp = tmp_path / "exp.db"
    assert preload_prices.main(["--data", f"cache:{exp},cache:{tmp_path / 'big.db'}",
                                "--symbols", "2330", "--start", "2025-04-14",
                                "--end", "2025-04-15", "--interval", "1m"]) == 0
    assert f"5 bars in {exp.resolve()}" in capsys.readouterr().out


def test_a_bad_data_spec_is_a_usage_error(capsys):
    with pytest.raises(SystemExit):
        preload_prices.main(["--data", "cache,bloomberg", "--symbols", "2330",
                             "--start", "2025-04-14"])
    assert "--data='cache,bloomberg' has an unknown entry" in capsys.readouterr().err


def test_output_is_no_longer_an_option(capsys):
    with pytest.raises(SystemExit):
        preload_prices.main(["--output", "x.db", "--symbols", "2330", "--start", "2025-04-14"])
    assert "unrecognized arguments: --output" in capsys.readouterr().err
