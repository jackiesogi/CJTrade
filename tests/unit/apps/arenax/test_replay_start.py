"""Where a replay starts, and refusing to start one with no bars.

A server whose --data holds no bars used to start anyway: /health said
running, the clock route answered 500 and snapshots 503. It now refuses at
startup, and a replay over cache files picks among the days they hold
instead of probing random dates.
"""
from datetime import date
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.apps.ArenaX.backtest_backend import ArenaX_Backend_Historical
from cjtrade.apps.ArenaX.base_backend import ReplayDataError
from cjtrade.apps.ArenaX.demo_backend import ArenaX_Backend_None
from cjtrade.pkgs.marketdata import build
from cjtrade.pkgs.marketdata import Capabilities
from cjtrade.pkgs.marketdata import DataStack
from cjtrade.pkgs.marketdata import MarketData
from cjtrade.pkgs.marketdata import PriceCache
from cjtrade.pkgs.marketdata.base import in_window
from cjtrade.pkgs.marketdata.base import to_window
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


class _Recent(MarketData):
    """A downloading source that keeps `days` days of 1m bars, and says so."""
    name = "recent"

    def __init__(self, days=30):
        self.days, self.asked = days, []

    @property
    def capabilities(self):
        return Capabilities(intervals=frozenset({"1m"}), lookback={"1m": timedelta(days=self.days)})

    def get_kbars(self, symbol, start, end, interval="1m"):
        start, end = to_window(start, end)
        self.asked.append(start)
        if start < datetime.now() - timedelta(days=self.days):
            return []
        day = start.replace(hour=0, minute=0, second=0, microsecond=0)
        return in_window([Kbar(day.replace(hour=9) + timedelta(minutes=m), 1, 1, 1, 1, 1, symbol)
                          for m in range(1, 4)], start, end)


class TestReachFromCapabilities:
    """How far back a replay may start comes from the sources, not the backend."""

    def _backend(self, tmp_path, source, backend=ArenaX_Backend_None, **kw):
        stack = DataStack.around(source, str(tmp_path / "p.db"))
        return backend(data=stack, state_dir=str(tmp_path), num_days_preload=3, **kw)

    @pytest.mark.parametrize("backend", [ArenaX_Backend_None, ArenaX_Backend_Historical])
    def test_both_replays_take_a_start_date_inside_the_reach(self, tmp_path, backend):
        day = _recent_weekdays(1, back=10)[0]
        b = self._backend(tmp_path, _Recent(), backend, start_date=day)
        assert b.market.get_market_time()["mock_init_time"].date() == day.date()

    def test_a_start_date_beyond_the_reach_is_refused_without_a_download(self, tmp_path):
        source = _Recent(days=30)
        with pytest.raises(ReplayDataError, match="before what --data reaches .*recent 1m: last 30 days"):
            self._backend(tmp_path, source, start_date=MON)
        assert source.asked == []

    def test_a_cached_day_beyond_the_reach_is_still_accepted(self, tmp_path):
        _fill(tmp_path / "p.db", [MON])
        b = self._backend(tmp_path, _Recent(days=30), start_date=MON)
        assert b.market.get_market_time()["mock_init_time"].date() == MON.date()

    def test_a_start_date_in_the_future_is_refused(self, tmp_path):
        with pytest.raises(ReplayDataError, match="in the future"):
            self._backend(tmp_path, _Recent(), start_date=datetime.now() + timedelta(days=7))

    def test_a_random_start_stays_inside_the_reach(self, tmp_path):
        old, recent = MON, _recent_weekdays(1, back=6)[0]
        _fill(tmp_path / "p.db", [old, recent])      # the old day is outside the reach
        picks = {self._backend(tmp_path, _Recent(days=30))
                 .market.get_market_time()["mock_init_time"].date() for _ in range(10)}
        assert picks == {recent.date()}

    def test_a_random_start_probes_the_source_when_the_cache_is_empty(self, tmp_path):
        b = self._backend(tmp_path, _Recent(days=30))
        start = b.market.get_market_time()["mock_init_time"]
        assert datetime.now() - timedelta(days=31) <= start <= datetime.now()

    def test_a_source_with_no_stated_reach_needs_a_start_date(self, tmp_path):
        class Unbounded(_Recent):
            name = "unbounded"

            @property
            def capabilities(self):
                return Capabilities(intervals=frozenset({"1m"}))

        with pytest.raises(ReplayDataError, match="no source says how far back"):
            self._backend(tmp_path, Unbounded())

    def test_a_preload_longer_than_the_reach_leaves_nothing_to_pick(self, tmp_path):
        with pytest.raises(ReplayDataError, match="--preload-days=10 is longer than what --data reaches"):
            ArenaX_Backend_None(data=DataStack.around(_Recent(days=5), str(tmp_path / "p.db")),
                                state_dir=str(tmp_path), num_days_preload=10)


class TestEarliestBar:
    def test_yfinance_states_its_intraday_limits(self):
        from cjtrade.pkgs.marketdata.yfinance import YFinanceMarketData
        yf, now = YFinanceMarketData(), datetime(2026, 12, 1)
        assert yf.earliest_bar("1m", now) == now - timedelta(days=30)
        assert yf.earliest_bar("1h", now) == now - timedelta(days=730)
        assert yf.earliest_bar("1d", now) is None

    def test_a_fallback_reaches_as_far_as_its_widest_source(self):
        from cjtrade.pkgs.marketdata import Fallback

        class Since(_Recent):
            name = "since"

            @property
            def capabilities(self):
                return Capabilities(intervals=frozenset({"1m"}), earliest=date(2020, 3, 20))

        now = datetime(2026, 12, 1)
        assert Fallback([_Recent(30), Since()]).earliest_bar("1m", now) == datetime(2020, 3, 20)

    def test_an_unbounded_source_makes_the_fallback_unbounded(self):
        from cjtrade.pkgs.marketdata import Fallback
        from cjtrade.pkgs.marketdata import OfflineMarketData
        assert Fallback([_Recent(30), OfflineMarketData()]).earliest_bar("1m") is None
