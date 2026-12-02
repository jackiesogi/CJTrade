from datetime import datetime
from datetime import timedelta
from typing import Dict
from typing import List
from typing import Optional

from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.market_data import ArenaX_RealMarket
from cjtrade.apps.ArenaX.time_in_force import policy_for
from cjtrade.apps.ArenaX.trading_calendar import TradingCalendar
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.models.quote import Snapshot

log = get_logger("ArenaX.backend.paper")


class ArenaX_Backend_PaperTrade(ArenaX_BackendBase):
	"""Live Sinopac quotes on the real clock, orders on a simulated account.

	Prices come from the live broker one snapshot at a time (see snapshot()),
	so there is no replay window: arenaxd refuses --speed, --preload-days and
	the other replay settings for paper rather than ignoring them.
	"""

	def __init__(
		self,
		real_account: Optional[AccountClient] = None,
		**kwargs
	) -> None:
		if not real_account:
			raise ValueError("real_account is required for ArenaX_Backend_PaperTrade")
		super().__init__(real_account=real_account, num_days_preload=0,
		                 skip_data_preload=True, **kwargs)
		self.market = ArenaX_RealMarket(real_account=real_account)
		self._kbar_buffer: Dict[str, List[Kbar]] = {}

	def _sync_with_real_account(self) -> None:
		if not self.real_account:
			return

		try:
			if not self.real_account.is_connected():
				self.real_account.connect()

			self.account_state.balance = self.real_account.get_balance()
			real_positions = self.real_account.get_positions()

			if not real_positions:
				self.account_state.positions = []
				return

			for pos in real_positions:
				self.account_state.fill_history.append({
					"id": f"init_{pos.symbol}_{int(datetime.now().timestamp())}",
					"order_id": "manual_sync",
					"symbol": pos.symbol,
					"action": "BUY",
					"quantity": pos.quantity,
					"price": pos.avg_cost,
					"time": "initial_sync",
				})

			self._reconstruct_positions_from_history()
			self._update_position_prices()
		except Exception as exc:
			log.error("sync with real account failed: %s", exc)

	def _load_state_from(self, path: str) -> None:
		super()._load_state_from(path)
		if self.account_state.positions:
			self._update_position_prices()

	def snapshot(self, symbol: str) -> Snapshot:
		self._check_if_any_order_filled()
		if self.real_account:
			if not self.real_account.is_connected():
				self.real_account.connect()
			snapshots = self.market_data.get_snapshots([symbol])
			if not snapshots:
				# This used to be a bare [0], so a broker that answered with
				# nothing surfaced as `IndexError: list index out of range` --
				# which names neither the symbol nor the broker, and which the
				# route below turned into a 500 with a Flask traceback. Seen in
				# a live paper run when the shioaji session lost its transport:
				# "could not open transport for tcp_TxRx", then every snapshot
				# timed out for the rest of the session.
				#
				# Deliberately not a fallback price. _create_fallback_snapshot
				# invents a random value around 100, and that number would go
				# straight into position marks, account equity and the engine's
				# kill switch.
				raise ConnectionError(
					f"the broker returned no snapshot for {symbol} — its "
					f"session is probably down")
			return snapshots[0]
		return super().snapshot(symbol)

	def _refresh_kbar_buffer(self, symbol: str) -> None:
		if not self.real_account:
			return

		today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
		tomorrow = today + timedelta(days=1)
		try:
			# Uncached: today's bars are still being written.
			kbars = self.market_data.get_kbars(symbol, today, tomorrow, "1m")
			self._kbar_buffer[symbol] = kbars if kbars else []
		except Exception as exc:
			log.warning("refresh kbar buffer for %s failed: %s", symbol, exc)
			self._kbar_buffer.setdefault(symbol, [])

	def _check_if_any_order_filled(self) -> bool:
		if not self.real_account:
			return super()._check_if_any_order_filled()

		if not self.account_state.orders_committed:
			return False

		symbols = {order.product.symbol for order in self.account_state.orders_committed}
		for symbol in symbols:
			self._refresh_kbar_buffer(symbol)

		calendar = getattr(getattr(self, "market", None), "calendar", None) or TradingCalendar()

		committed_copy = list(self.account_state.orders_committed)
		any_filled = False

		for order in committed_copy:
			target_price = order.price
			last_check_time = order.opt_field.get("last_check_for_fill", order.created_at)

			kbars = self._kbar_buffer.get(order.product.symbol, [])
			new_kbars = [kbar for kbar in kbars if kbar.timestamp > last_check_time]

			# Same deadline clamp as the base matcher: an order must not fill on
			# a bar later than the point its time-in-force ended it. Here the
			# buffer is the risk rather than a clock jump -- a refresh that
			# crosses a session boundary brings back bars from after the close.
			deadline = policy_for(order.order_type).expires_at(order, calendar)
			if deadline is not None:
				new_kbars = [kbar for kbar in new_kbars if kbar.timestamp <= deadline]

			if not new_kbars:
				continue

			order.opt_field["last_check_for_fill"] = new_kbars[-1].timestamp

			fill_kbar = None
			for kbar in new_kbars:
				if order.action == OrderAction.BUY and kbar.close <= target_price:
					fill_kbar = kbar
					break
				if order.action == OrderAction.SELL and kbar.close >= target_price:
					fill_kbar = kbar
					break

			if fill_kbar is None:
				continue

			# Settle through the base class so paper pays the same commission
			# and tax as backtest and records session_id. This used to be a
			# local copy that did `balance -= qty_signed * price` and nothing
			# else, which made paper and backtest P&L silently incomparable.
			if self._apply_fill(order, order.price, fill_kbar.timestamp):
				any_filled = True

		return any_filled

	def _trigger_order_matching(self) -> None:
		self._check_if_any_order_filled()
