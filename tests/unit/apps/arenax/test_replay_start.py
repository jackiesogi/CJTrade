"""Where a replay starts, and refusing to start one with no bars.

A server whose --data holds no bars used to start anyway: /health said
running, the clock route answered 500 and snapshots 503. It now refuses at
startup, and a replay over cache files picks among the days they hold
instead of probing random dates.
"""
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.apps.ArenaX.backtest_backend import ArenaX_Backend_Historical
from cjtrade.apps.ArenaX.base_backend import ReplayDataError
from cjtrade.apps.ArenaX.demo_backend import ArenaX_Backend_None
from cjtrade.pkgs.marketdata import build
from cjtrade.pkgs.marketdata import PriceCache
from cjtrade.pkgs.models.kbar import Kbar

MON = datetime(2025, 4, 14)


def _fill(path, days, symbol="2357"):
    cache = PriceCache(str(path))
    for day in days:
        bars = [Kbar(day.replace(hour=9) + timedelta(minutes=m), 1, 1, 1, 1, 1, symbol)
                for m in range(1, 4)]
        cache.store(symbol, "1m", bars, "test")
    cache.close()


def _recent_weekdays(n, back=3):
    day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=back)
    out = []
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day -= timedelta(days=1)
    return out


class TestPriceCacheQueries:
    def test_has_bars_sees_any_symbol(self, tmp_path):
        _fill(tmp_path / "p.db", [MON])
        cache = PriceCache(str(tmp_path / "p.db"))
        assert cache.has_bars("1m", MON, MON + timedelta(days=1))
        assert not cache.has_bars("1m", MON + timedelta(days=1), MON + timedelta(days=2))
        assert not cache.has_bars("1d", MON, MON + timedelta(days=1))

    def test_days_with_bars_are_local_midnights(self, tmp_path):
        days = [MON, MON + timedelta(days=2)]
        _fill(tmp_path / "p.db", days)
        cache = PriceCache(str(tmp_path / "p.db"))
        assert cache.days_with_bars("1m", MON - timedelta(days=1), MON + timedelta(days=5)) == days


class TestBacktestStart:
    def _backend(self, tmp_path, spec, **kw):
        return ArenaX_Backend_Historical(data=build(spec), state_dir=str(tmp_path),
                                         num_days_preload=1, **kw)

    def test_a_start_date_in_the_cache_is_used_without_a_search(self, tmp_path):
        _fill(tmp_path / "p.db", [MON])
        b = self._backend(tmp_path, f"cache:{tmp_path / 'p.db'}", start_date=MON)
        assert b.market.get_market_time()["mock_init_time"] == MON.replace(hour=9)

    def test_a_weekend_start_date_moves_to_monday(self, tmp_path):
        _fill(tmp_path / "p.db", [MON])
        b = self._backend(tmp_path, f"cache:{tmp_path / 'p.db'}", start_date=MON - timedelta(days=2))
        assert b.market.get_market_time()["mock_init_time"].date() == MON.date()

    def test_a_start_date_without_bars_refuses_to_start(self, tmp_path):
        with pytest.raises(ReplayDataError, match="--start-date=2025-04-14: .* has no 1m bars that day"):
            self._backend(tmp_path, f"cache:{tmp_path / 'empty.db'}", start_date=MON)

    def test_without_a_start_date_a_day_the_cache_holds_is_picked(self, tmp_path):
        days = _recent_weekdays(5, back=10)
        _fill(tmp_path / "p.db", days)
        picks = {self._backend(tmp_path, f"cache:{tmp_path / 'p.db'}")
                 .market.get_market_time()["mock_init_time"].date() for _ in range(15)}
        assert picks <= {d.date() for d in days} and len(picks) > 1

    def test_an_empty_cache_refuses_to_start_and_says_what_to_do(self, tmp_path):
        with pytest.raises(ReplayDataError, match="preload-prices"):
            self._backend(tmp_path, f"cache:{tmp_path / 'empty.db'}")

    def test_offline_serves_nothing_so_it_refuses(self, tmp_path):
        with pytest.raises(ReplayDataError):
            self._backend(tmp_path, "offline")


class TestDemoStart:
    def _backend(self, tmp_path, preload):
        return ArenaX_Backend_None(data=build(f"cache:{tmp_path / 'p.db'}"),
                                   state_dir=str(tmp_path), num_days_preload=preload)

    def test_a_recent_day_the_cache_holds_is_picked(self, tmp_path):
        days = _recent_weekdays(3, back=5)
        _fill(tmp_path / "p.db", days)
        start = self._backend(tmp_path, 3).market.get_market_time()["mock_init_time"]
        assert start.date() in {d.date() for d in days}

    def test_a_preload_longer_than_the_window_still_starts_where_it_fits(self, tmp_path):
        """No day is both >= 30 days back and <= 20; the preload wins."""
        days = _recent_weekdays(1, back=30)
        preload = (datetime.now().date() - days[0].date()).days      # 30 or a little more
        _fill(tmp_path / "p.db", days)
        start = self._backend(tmp_path, preload).market.get_market_time()["mock_init_time"]
        assert start.date() == days[0].date()

    def test_nothing_recent_refuses_to_start(self, tmp_path):
        _fill(tmp_path / "p.db", [MON])        # long before the demo window
        with pytest.raises(ReplayDataError, match="has no 1m bars between"):
            self._backend(tmp_path, 3)
