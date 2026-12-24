import time
from datetime import datetime
from typing import List
from typing import Optional

from cjtrade.apps.ArenaX.base_backend import _rejected
from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.apps.ArenaX.market_data import ArenaX_RealMarket
from cjtrade.apps.ArenaX.time_in_force import policy_for
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import one_line
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderResult
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.position import Position
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.models.quote import Snapshot
from cjtrade.pkgs.models.trade import Trade

log = get_logger("ArenaX.backend.real")
log_tif = get_logger("ArenaX.backend.tif")


class ArenaX_Backend_RealTrade(ArenaX_BackendBase):
    """ArenaX backend that proxies all operations to a live real broker.

    The ArenaX HTTP server uses this backend when launched in 'live' mode.
    Orders, balance and positions are delegated to the injected
    ``real_account`` (AccountClient); snapshots and kbars come from
    ``market_data``, which defaults to that account's broker.  The local
    ``account_state`` is kept in sync so that the server's in-memory state
    matches the broker at all times.

    Data-format notes
    -----------------
    * ``real_account.get_positions()``  → ``List[Position]``          (direct use)
    * ``market_data.get_snapshots()``   → ``List[Snapshot]``          (direct use)
    * ``real_account.list_orders()``    → ``List[Trade]``             (direct use)
    * ``real_account.list_orders()``    → executions (filled_quantity/value) for fill_history,
      from whichever broker adapter real_account wraps; nothing here is Sinopac's
    * ``real_account.place_order()``    → ``OrderResult``             (direct return)
    * ``real_account.cancel_order()``   → ``OrderResult``             (direct return)
    * ``market_data.get_kbars()``       → ``List[Kbar]``              (through the price cache)
    """

    def __init__(
        self,
        real_account: Optional[AccountClient] = None,
        **kwargs,
    ) -> None:
        if not real_account:
            raise ValueError("real_account is required for ArenaX_Backend_RealTrade")
        super().__init__(real_account=real_account, num_days_preload=0,
                         skip_data_preload=True, **kwargs)

        self.market = ArenaX_RealMarket(real_account=real_account)

        if self.real_account and not self.real_account.is_connected():
            self.real_account.connect()

    # ─── Internal sync helpers ─────────────────────────────────────────────────

    def _sync_with_real_account(self) -> None:
        """Pull balance + positions from real broker into local account_state."""
        if not self.real_account:
            return

        try:
            if not self.real_account.is_connected():
                self.real_account.connect()

            self.account_state.balance = self.real_account.get_balance()
            real_positions = self.real_account.get_positions()
            self.account_state.positions = real_positions or []

            # Seed fill_history so _reconstruct_positions_from_history stays consistent
            for pos in (real_positions or []):
                self.account_state.fill_history.append({
                    "id": f"init_{pos.symbol}_{int(datetime.now().timestamp())}",
                    "order_id": "manual_sync",
                    "symbol": pos.symbol,
                    "action": "BUY",
                    "quantity": pos.quantity,
                    "price": pos.avg_cost,
                    "time": "initial_sync",
                })
        except Exception as exc:
            log.error("sync with real account failed: %s", exc)

    # How often the matching loop may ask Sinopac for executions. Listings
    # asked for by a client (orders, fills) are never throttled.
    RECONCILE_INTERVAL_S = 5.0

    def _check_if_any_order_filled(self) -> bool:
        """Record executions of this server's orders, at most every few seconds.

        Called by the matching loop. Only while some order this server placed
        is unfinished: there is nothing to learn otherwise, and each call is a
        Sinopac round trip.
        """
        unfinished = self.account_state.orders_placed + self.account_state.orders_committed
        if not unfinished or not self.real_account:
            return False
        now = time.monotonic()
        if now - getattr(self, "_last_reconcile", 0.0) < self.RECONCILE_INTERVAL_S:
            return False
        self._last_reconcile = now
        try:
            self._record_executions(self.real_account.list_orders() or [])
        except Exception as exc:
            log.error("poll broker for fills failed: %s", exc)
            return False
        return True

    def refresh_fills(self) -> None:
        """Bring fill_history up to date before it is read (GET /account/fills)."""
        self._record_executions(self.real_account.list_orders() or [])

    def _record_executions(self, trades: List[Trade]) -> None:
        """Add what has executed since last time to fill_history, and settle
        orders the broker has finished.

        Only orders this server placed: their session id is on the order, and
        an execution of someone else's order (the Sinopac app, another tool)
        is not this server's to report. Each execution is recorded once, at
        its own price -- the listing's cumulative quantity and value minus what
        is already recorded -- so a limit order that fills below its limit, or
        in parts, is recorded as it happened.

        This replaces polling Sinopac's sync_state(), which lists only orders
        still open: a filled order never appeared there, so no fill of a real
        order was ever recorded.
        """
        mine = {o.id: o for o in (self.account_state.orders_placed
                                  + self.account_state.orders_committed
                                  + self.account_state.orders_filled
                                  + self.account_state.orders_cancelled)}
        recorded = self.__dict__.setdefault("_recorded", {})
        for trade in trades:
            order = mine.get(trade.id)
            if order is None:
                continue
            qty = int(getattr(trade, "filled_quantity", 0) or 0)
            value = float(getattr(trade, "filled_value", 0.0) or 0.0)
            if qty and value <= 0:
                # The broker reports how much executed but not at what price
                # (Yuanta): the order's price, not 0.
                value = qty * order.price
            done_qty, done_value = recorded.get(order.id, (0, 0.0))
            if qty > done_qty:
                recorded[order.id] = (qty, value)
                self._record_fill(order, qty - done_qty, value - done_value)
            try:
                status = OrderStatus(trade.status)
            except ValueError:
                continue
            self._settle(order, status)

    def _record_fill(self, order: Order, quantity: int, value: float) -> None:
        side = order.action.value
        commission = self._cost_model.calc_commission(value)
        tax = self._cost_model.calc_tax(value, side, order.product.symbol)
        self.account_state.fill_history.append({
            "id": f"fill_{order.id}_{len(self.account_state.fill_history)}",
            "order_id": order.id,
            "symbol": order.product.symbol,
            "action": side,
            "quantity": quantity if side == "BUY" else -quantity,
            "price": round(value / quantity, 4),
            # Estimates from the cost model: Sinopac's actual charges are on
            # its statement, not in the order listing.
            "commission": round(commission, 2),
            "tax": round(tax, 2),
            "time": datetime.now().isoformat(),
            "session_id": (order.opt_field or {}).get("session_id"),
            "bot_id": (order.opt_field or {}).get("bot_id"),
        })
        log.info("order %s executed %d @ %.4f", order.id, quantity, value / quantity)

    def _settle(self, order: Order, status: OrderStatus) -> None:
        """Move a finished order to where the base class keeps finished ones."""
        if order.id in self._expired() and status != OrderStatus.FILLED:
            return      # the exchange expired it; a stale "Submitted" must not revive it
        self.account_state.all_order_status[order.id] = status
        target = {OrderStatus.FILLED: self.account_state.orders_filled,
                  OrderStatus.CANCELLED: self.account_state.orders_cancelled,
                  OrderStatus.REJECTED: self.account_state.orders_cancelled}.get(status)
        if target is None:
            return
        sources = [self.account_state.orders_placed, self.account_state.orders_committed]
        if order.id in self._expired():
            sources.append(self.account_state.orders_cancelled)    # a fill seen late
        for lst in sources:
            if order in lst and lst is not target:
                lst.remove(order)
                target.append(order)
                return

    # ─── Account queries ───────────────────────────────────────────────────────

    # No cached fallback on these two. A cached number served as a fresh one
    # is the dangerous case on a real account: the engine's loss limit and its
    # "account unreadable" halt both depend on knowing when a read failed. The
    # error reaches the caller as an HTTP 500, and the caller decides.

    def account_balance(self) -> float:
        """Fetch the live balance from the real broker. Raises on failure."""
        try:
            balance = self.real_account.get_balance()
        except Exception as exc:
            log.error("fetch balance failed: %s", exc)
            raise
        self.account_state.balance = balance
        return balance

    def list_positions(self) -> List[Position]:
        """Fetch live positions from the real broker. Raises on failure."""
        try:
            positions = self.real_account.get_positions()
        except Exception as exc:
            log.error("fetch positions failed: %s", exc)
            raise
        self.account_state.positions = positions or []
        return self.account_state.positions

    # ─── Market data ───────────────────────────────────────────────────────────

    def snapshot(self, symbol: str) -> Snapshot:
        """Fetch live snapshot from real broker. Raises on failure, never invents a price."""
        if not self.real_account.is_connected():
            self.real_account.connect()
        snapshots = self.market_data.get_snapshots([symbol])
        if not snapshots:
            raise ConnectionError(
                f"the broker returned no snapshot for {symbol}; its session is probably down")
        return snapshots[0]

    def kbars(self, symbol: str, start: str, end: str, interval: str = "1m") -> List[Kbar]:
        """Fetch kbars from real broker."""
        try:
            return super().kbars(symbol, start, end, interval)
        except Exception as exc:
            log.error("kbars %s [%s, %s] failed: %s", one_line(symbol),
                      one_line(start), one_line(end), exc)
            return []

    # ─── Time in force ─────────────────────────────────────────────────────────

    def _expired(self) -> set:
        """Ids of this server's orders that ran past their deadline unfilled."""
        return self.__dict__.setdefault("_expired_ids", set())

    def expire_resting_orders(self, now: Optional[datetime] = None) -> List[str]:
        """Settle this server's orders whose time in force has run out.

        Nothing is sent to the broker: the exchange expires them itself (ROD
        at the close), a cancel after the close is refused, and the matching
        loop would repeat it every pass. The listing is read once first, so
        an execution before the deadline is still recorded. IOC and FOK are
        the broker's to end; only orders with a deadline are settled here.
        """
        now = now or datetime.now()
        due = []
        for order in self._resting_orders():
            deadline = policy_for(order.order_type).expires_at(order, self.market.calendar)
            if deadline is not None and now >= deadline:
                due.append((order, deadline))
        if not due:
            return []
        try:
            self._record_executions(self.real_account.list_orders() or [])
        except Exception as exc:
            log.warning("expiry deferred, broker listing unreadable: %s", exc)
            return []
        expired = []
        for order, deadline in due:
            if order not in self._resting_orders():
                continue                    # the listing settled it
            self._settle(order, OrderStatus.CANCELLED)
            self._expired().add(order.id)
            expired.append(order.id)
            log_tif.info("%s %s expired at session close %s (exchange-side, no cancel sent)",
                         order.order_type.value, order.id, f"{deadline:%Y-%m-%d %H:%M}")
        return expired

    # ─── Trade operations ──────────────────────────────────────────────────────

    def list_trades(self) -> List[Trade]:
        """Return order list from real broker; fall back to local state on error."""
        try:
            broker_trades = self.real_account.list_orders()
            if broker_trades is not None:
                # The same listing records this server's executions, so what
                # the orders say and what the fill history says agree.
                self._record_executions(broker_trades)
                # Brokers know nothing of parent orders; the link is ours.
                parents = {o.id: o.parent_id for o in (self.account_state.orders_placed
                                                       + self.account_state.orders_committed
                                                       + self.account_state.orders_filled
                                                       + self.account_state.orders_cancelled)
                           if o.parent_id}
                for trade in broker_trades:
                    trade.parent_id = parents.get(trade.id, getattr(trade, "parent_id", None))
                    if (trade.id in self._expired()
                            and self.account_state.all_order_status.get(trade.id) == OrderStatus.CANCELLED):
                        trade.status = OrderStatus.CANCELLED.value
                return broker_trades
        except Exception as exc:
            log.warning("list broker trades failed, using local: %s", exc)
        # Fallback: build Trade objects from locally tracked orders (same as base class)
        return super().list_trades()

    def place_order(self, order: Order) -> OrderResult:
        """Validate then forward order to real broker; track locally if accepted."""
        if not self._is_valid_price(order):
            return _rejected(order.id, "Order rejected due to invalid price (must be positive).", order.opt_field)
        if not self._is_valid_quantity(order):
            return _rejected(order.id, "Order rejected due to invalid quantity (must be positive).", order.opt_field)

        try:
            if not self.real_account.is_connected():
                self.real_account.connect()
            result = self.real_account.place_order(order)
        except Exception as exc:
            log.error("place order failed: %s", exc)
            return OrderResult(
                status=OrderStatus.REJECTED,
                message=f"Broker error: {exc}",
                metadata=order.opt_field or {},
                linked_order=order.id,
            )

        # Track locally so sync_state / cancel_order can follow up
        if result.status != OrderStatus.REJECTED:
            order.opt_field = order.opt_field or {}
            order.opt_field["last_check_for_fill"] = datetime.now()
            self.account_state.orders_placed.append(order)
            self.account_state.all_order_status[order.id] = result.status

        return result

    def cancel_order(self, order_id: str) -> OrderResult:
        """Forward cancel request to real broker and clean up local state."""
        try:
            if not self.real_account.is_connected():
                self.real_account.connect()
            result = self.real_account.cancel_order(order_id)
        except Exception as exc:
            log.error("cancel order %s failed: %s", order_id, exc)
            return OrderResult(
                status=OrderStatus.REJECTED,
                message=f"Broker error: {exc}",
                linked_order=order_id,
            )

        if result.status == OrderStatus.CANCELLED:
            for lst in (self.account_state.orders_placed, self.account_state.orders_committed):
                order_to_cancel = next((o for o in lst if o.id == order_id), None)
                if order_to_cancel:
                    lst.remove(order_to_cancel)
                    self.account_state.orders_cancelled.append(order_to_cancel)
                    break
            self.account_state.all_order_status[order_id] = OrderStatus.CANCELLED

        return result

    def sync_state(self, order_id: str) -> OrderResult:
        """Move a placed order to committed state, then eagerly poll broker for fills.

        This mirrors the base-class contract (placed → committed) while also
        triggering an immediate fill-check so market orders that fill instantly
        are reflected right away.
        """
        order = next((o for o in self.account_state.orders_placed if o.id == order_id), None)
        if not order:
            return _rejected(order_id, "Specified order id not found for commit.")

        self.account_state.orders_placed.remove(order)
        self.account_state.orders_committed.append(order)
        self.account_state.all_order_status[order.id] = OrderStatus.COMMITTED_WAIT_MATCHING

        # Eagerly poll for immediate fills (e.g. market orders)
        self._check_if_any_order_filled()

        final_status = self.account_state.all_order_status.get(
            order.id, OrderStatus.COMMITTED_WAIT_MATCHING
        )
        return OrderResult(
            status=final_status,
            message="Order committed and polled for immediate fill.",
            metadata={"market_open": self.market.is_market_open()},
            linked_order=order.id,
        )
