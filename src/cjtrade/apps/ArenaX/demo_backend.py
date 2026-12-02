from datetime import datetime
from typing import Optional

from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.market_data import ArenaX_Market
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import kv

log = get_logger("ArenaX.backend.demo")


class ArenaX_Backend_None(ArenaX_BackendBase):
	"""Replays a day from --data on a simulated account.

	Starts like the backtest backend (start_replay): on --start-date, or on a
	random day within what --data reaches. Its preset reads yfinance, which
	keeps about 30 days of 1m bars, so a random demo day is a recent one.
	"""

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
		self.start_replay(self._start_date)
		log.info("market time: %s", kv(self.market.get_market_time()))
