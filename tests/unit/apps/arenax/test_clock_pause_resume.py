"""pause_time_progress() and resume_time_progress() must not move mock time.

The bug this guards against: adjust_time() accumulates manual_time_offset,
pause_time_progress() folds it into paused_time, and resume_time_progress()
rebases start_date to that same paused_time -- so the offset is now baked
into start_date. Resume used to leave manual_time_offset untouched, so the
next get_market_time() added it a second time, jumping mock time forward by
the whole accumulated offset the instant resume took effect.
"""
from datetime import datetime
from datetime import timedelta

from cjtrade.apps.ArenaX.market_data import ArenaX_Market
from cjtrade.pkgs.marketdata import OfflineMarketData

START = datetime(2026, 11, 26, 9, 0)


def _market(tmp_path):
    market = ArenaX_Market(market_data=OfflineMarketData(),
                           price_db_path=str(tmp_path / "price.db"))
    market.set_historical_time_abs(datetime.now(), START)
    return market


def test_pause_then_resume_with_no_offset_does_not_move_time(tmp_path):
    market = _market(tmp_path)
    before = market.get_market_time()["mock_current_time"]
    market.pause_time_progress()
    market.resume_time_progress()
    after = market.get_market_time()["mock_current_time"]
    assert abs((after - before).total_seconds()) < 1


def test_resume_does_not_double_count_a_manual_offset(tmp_path):
    """This is the case the bug needed: a non-zero manual_time_offset at
    the moment of pause. Simulating a weekend skip (adjust_time) before
    pausing reproduces what _skip_to_trading_hours() does on a live server.
    """
    market = _market(tmp_path)
    market.adjust_time(60)   # a 60-hour skip, as a non-trading-hours jump would do

    paused_at = market.pause_time_progress()
    resumed_at = market.resume_time_progress()
    assert resumed_at == paused_at

    # The real regression: before the fix, the very next read jumped forward
    # by the 60-hour offset that had already been folded into start_date.
    right_after = market.get_market_time()["mock_current_time"]
    assert abs((right_after - resumed_at).total_seconds()) < 1
    assert market.manual_time_offset == timedelta(0)


def test_resume_excludes_the_real_time_spent_paused(tmp_path):
    """Wall-clock time that passes while paused must not count as elapsed
    mock time after resume -- pausing is supposed to freeze the replay, not
    just hide it from the one call that happens to be paused.
    """
    market = _market(tmp_path)
    before = market.get_market_time()["mock_current_time"]
    market.pause_time_progress()

    # Rewind real_init_time to fake a long wall-clock pause without sleeping.
    market.real_init_time -= timedelta(hours=1)
    assert abs((market.get_market_time()["mock_current_time"]
                - before).total_seconds()) < 1

    resumed_at = market.resume_time_progress()
    assert abs((resumed_at - before).total_seconds()) < 1


def test_resume_without_a_prior_pause_is_a_no_op(tmp_path):
    market = _market(tmp_path)
    before = market.get_market_time()["mock_current_time"]
    after = market.resume_time_progress()
    assert abs((after - before).total_seconds()) < 1
    assert not market.paused
