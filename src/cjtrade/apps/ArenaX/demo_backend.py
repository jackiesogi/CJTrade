from datetime import datetime
from typing import Optional

from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.market_data import ArenaX_Market
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import kv

log = get_logger("ArenaX.backend.demo")


# Upper bound on how far back the simulated "now" is placed. Roughly the 1m
# history a free data source will serve, which is all this backend has.
_MAX_DAYS_BACK = 20


class ArenaX_Backend_None(ArenaX_BackendBase):
	"""Replays a recent day it picks itself, on a simulated account."""

	def __init__(
		self,
		real_account: Optional[AccountClient] = None,
		playback_speed: float = 1.0,
		num_days_preload: int = 3,
		skip_data_preload: bool = False,
		**kwargs
	) -> None:
		super().__init__(
			real_account=real_account,
			playback_speed=playback_speed,
			num_days_preload=num_days_preload,
			skip_data_preload=skip_data_preload,
			**kwargs
		)
		self.market = ArenaX_Market(market_data=self.market_data, data=self.data)
		self.market.set_playback_speed(playback_speed)
		self._initialize_market_time()

	def _initialize_market_time(self) -> None:
		"""Start on a random recent day with bars, or raise ReplayDataError.

		At least `num_days_preload` days back, so the preload window fits in
		data that exists, and no further than _MAX_DAYS_BACK -- unless the
		preload is longer, in which case the preload wins.
		"""
		lo = max(int(self.num_days_preload), 1)
		day = self.pick_replay_day(lo, max(lo, _MAX_DAYS_BACK))
		self.market.set_historical_time_abs(real_init_time=datetime.now(), mock_init_time=day)
		log.info("market time: %s", kv(self.market.get_market_time()))
