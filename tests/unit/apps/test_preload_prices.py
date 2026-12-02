"""preload-prices: --data is where bars are read from, --output where they are written."""
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.apps import preload_prices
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


def test_a_window_is_copied_from_one_cache_file_into_another(tmp_path, monkeypatch):
    monkeypatch.setenv("CJTRADE_OFFLINE", "1")          # no download is possible
    _fill(tmp_path / "big.db")
    out = tmp_path / "exp.db"
    total = preload_prices.preload(str(out), f"cache:{tmp_path / 'big.db'}", ["2330"],
                                   "2025-04-14", "2025-04-15", ["1m"])
    assert total == 5
    copied = PriceCache(str(out)).get_kbars("2330", DAY, DAY + timedelta(days=1), "1m")
    assert len(copied) == 5


def test_the_output_is_not_mistaken_for_a_source(tmp_path, monkeypatch):
    """Reading from nothing leaves the output empty rather than reading the output."""
    monkeypatch.setenv("CJTRADE_OFFLINE", "1")
    out = tmp_path / "exp.db"
    total = preload_prices.preload(str(out), f"cache:{tmp_path / 'empty.db'}", ["2330"],
                                   "2025-04-14", "2025-04-15", ["1m"])
    assert total == 0


def test_offline_alone_has_nothing_to_read_from(tmp_path):
    with pytest.raises(DataSpecError, match="nothing to read from"):
        preload_prices.preload(str(tmp_path / "x.db"), "offline", ["2330"],
                               "2025-04-14", "2025-04-15", ["1m"])


def test_the_command_line_takes_output_and_data_separately(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CJTRADE_OFFLINE", "1")
    _fill(tmp_path / "big.db")
    out = tmp_path / "exp.db"
    assert preload_prices.main(["--output", str(out), "--data", f"cache:{tmp_path / 'big.db'}",
                                "--symbols", "2330", "--start", "2025-04-14",
                                "--end", "2025-04-15", "--interval", "1m"]) == 0
    assert f"5 bars in {out.resolve()}" in capsys.readouterr().out


def test_a_bad_data_spec_is_a_usage_error(tmp_path, capsys):
    with pytest.raises(SystemExit):
        preload_prices.main(["--output", str(tmp_path / "x.db"), "--data", "bloomberg",
                             "--symbols", "2330", "--start", "2025-04-14"])
    assert "--data='bloomberg' has an unknown entry" in capsys.readouterr().err
