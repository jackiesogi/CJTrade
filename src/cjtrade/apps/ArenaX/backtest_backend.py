from datetime import datetime
from datetime import timedelta
from typing import Optional

from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.market_data import ArenaX_Market
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import kv

log = get_logger("ArenaX.backend.backtest")

# How far back a random start may land when no --start-date is given.
_MAX_DAYS_BACK = 1300


class ArenaX_Backend_Historical(ArenaX_BackendBase):
    """Replays any period, on a simulated account."""

    def __init__(
        self,
        real_account: Optional[AccountClient] = None,
        playback_speed: float = 1.0,
        num_days_preload: int = 3,
        skip_data_preload: bool = False,
        start_date: Optional[datetime] = None,   # None: a random day with bars
        **kwargs
    ) -> None:
        super().__init__(
            real_account=real_account,
            playback_speed=playback_speed,
            num_days_preload=num_days_preload,
            skip_data_preload=skip_data_preload,
            **kwargs
        )
        self._start_date = start_date
        self.market = ArenaX_Market(market_data=self.market_data, data=self.data)
        self.market.set_playback_speed(playback_speed)
        self._initialize_market_time()

    def _initialize_market_time(self) -> None:
        """Start on --start-date (the next weekday if it falls on a weekend) or a random day.

        Raises
        ------
        ValueError
            --data does not serve 1m bars.
        ReplayDataError
            No bars on --start-date, or on any day in the random window.
        """
        if not self.data.supports("1m"):
            raise ValueError(
                f"the historical backend replays 1m bars, and {self.data.name} "
                f"does not serve them; choose a source that does (e.g. sinopac, yfinance)")
        if self._start_date is not None:
            day = self._start_date
            while day.weekday() >= 5:
                day += timedelta(days=1)
            self.require_bars_on(day)
            log.info("start date: %s", day.date())
        else:
            day = self.pick_replay_day(max(int(self.num_days_preload), 1),
                                       max(int(self.num_days_preload), _MAX_DAYS_BACK))
            log.info("start date: %s (random)", day.date())
        self.market.set_historical_time_abs(real_init_time=datetime.now(), mock_init_time=day)
        log.info("market time: %s", kv(self.market.get_market_time()))
