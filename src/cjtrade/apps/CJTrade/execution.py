"""ExecutionEngine: places, tracks, books and cancels the bots' orders.

Usage::

    engine = ExecutionEngine(client, gate=gate, basis=RunBasis(budget))
    report = await engine.execute(intent)
"""
import asyncio
import math
import time
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime

from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.clocks import _at
from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.protocol import OrderReport
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.brokers.account_client import AccountState
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.models.event import OrderEvent
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.position import Position
from cjtrade.pkgs.risk import RiskGate

# ── Logging ───────────────────────────────────────────────────────────────────
log = get_logger("engine")
log_risk = get_logger("engine.risk")

# How many identified order listings in a row must omit a placement whose
# answer was lost before it is taken as never placed.
UNLISTED_POLLS = 3


# ══════════════════════════════════════════════════════════════════════════════
#  ExecutionEngine — the only place that ever holds a broker session.
#
#  Note what is absent: no clock, no set_market_time, no mode check. Under
#  ReplayClock the server was already parked on bar t before the bot saw it, so
#  an order placed while handling bar t lands on a server whose mock time is t.
#  It lines up without this class knowing any of it.
#
#  Submitting an order and learning that it filled are two different events,
#  and the broker only answers the first one synchronously. place_order() comes
#  back COMMITTED_WAIT_MATCHING for anything that did not cross immediately --
#  the order is live on the server and will fill on a later bar. Reporting that
#  as REJECTED (which is what this used to do) tells the bot its cash is still
#  there while the broker has already spent it, and the two ledgers never
#  reconcile again. So resting orders are remembered and polled.
#
#  Polled, not pushed: ArenaXBrokerAPI.register_order_callback is a no-op
#  placeholder (arenax_broker_api.py:174), so there is no fill callback to
#  subscribe to. poll_open_orders() asks list_orders() -- broker-agnostic, same
#  call for sinopac -- and only when something is actually resting.
# ══════════════════════════════════════════════════════════════════════════════

class RunBasis:
    """The cash and positions this run counts as its own.

    Replay, demo and paper accounts belong to the run, so there the basis is
    the account itself. A real account does not: it holds cash and shares the
    run never touched, and its cash balance lags its trades (Taiwan settles
    T+2, so a filled buy shows the shares at once and the cash two days
    later). So a real run keeps its own ledger instead: it starts at the
    budget, and only the run's executions move it -- each at the quantity and
    price that actually executed, partial fills included, with commission and
    tax from CostModel. The account is read only for prices.

    That isolates the run. A manual trade, a dividend or a move in shares
    held before the run neither halts it nor hides its losses; the kill switch
    measures exactly what the strategy did. One object is used for every
    number the run reports -- the bots' reports, the equity the kill switch
    watches and the saved result, fills included -- so they cannot disagree.
    """

    def __init__(self, budget: float, scoped: bool = False,
                 costs: CostModel | None = None):
        self.budget = budget
        self.scoped = scoped
        self._costs = costs or CostModel()
        self._cash = budget
        self._held: dict[str, tuple[int, float]] = {}   # symbol -> (qty, avg cost)
        # Every execution booked, in the shape BacktestResult's fill_history
        # takes. For a real run this is the run's record of what it traded.
        self.fills: list[dict] = []

    @property
    def ledger_cash(self) -> float:
        """The run's own cash. Meaningful only when scoped."""
        return self._cash

    def held(self, symbol: str) -> int:
        """Shares of `symbol` the run itself bought and still holds."""
        return self._held.get(symbol, (0, 0.0))[0]

    def buy_cost(self, price: float, quantity: int) -> float:
        """What buying would take from the run's cash, commission included."""
        notional = price * quantity
        return notional + self._costs.calc_commission(notional)

    def record_execution(self, action: str, symbol: str, quantity: int,
                         value: float, when: datetime | None = None) -> None:
        """Book `quantity` executed for `value` (sum of price x quantity).

        Real runs only. Commission is charged per booking with its minimum,
        so an order that fills in several deals is charged slightly more
        than the broker will -- which errs towards halting.
        """
        if not self.scoped or quantity <= 0:
            return
        price = value / quantity
        held, cost = self._held.get(symbol, (0, 0.0))
        commission = self._costs.calc_commission(value)
        tax = 0.0
        if action == "BUY":
            self._cash -= value + commission
            self._held[symbol] = (held + quantity, (held * cost + value) / (held + quantity))
        else:
            tax = self._costs.calc_tax(value, "SELL", symbol)
            self._cash += value - commission - tax
            left = held - quantity
            if left > 0:
                self._held[symbol] = (left, cost)
            else:
                self._held.pop(symbol, None)
        self.fills.append({
            "time": (when or datetime.now()).isoformat(), "symbol": symbol,
            "action": action, "quantity": quantity if action == "BUY" else -quantity,
            "price": round(price, 4), "commission": commission, "tax": tax,
        })

    def cash(self, state: AccountState) -> float:
        return self._cash if self.scoped else state.balance

    def positions(self, state: AccountState) -> list[Position]:
        if not self.scoped:
            return list(state.positions)
        prices = {p.symbol: p.current_price for p in state.positions}
        out = []
        for symbol, (qty, cost) in self._held.items():
            price = prices.get(symbol) or cost
            out.append(Position(symbol=symbol, quantity=qty, avg_cost=cost,
                                current_price=price, market_value=price * qty,
                                unrealized_pnl=(price - cost) * qty))
        return out

    def equity(self, state: AccountState) -> float:
        return self.cash(state) + sum(p.market_value for p in self.positions(state))


@dataclass
class _PaperAccount:
    """Per-bot ledger for the no-broker path."""
    balance: float
    positions: dict[str, Position] = field(default_factory=dict)


class ExecutionEngine:
    def __init__(self, account_client: AccountClient | None,
                 initial_balance: float = 1_000_000.0,
                 gate: RiskGate | None = None,
                 basis: RunBasis | None = None):
        self.client = account_client
        self.initial_balance = initial_balance
        # What the bots are told their cash and positions are. The account
        # itself except in a real run, where it is the run's share of it.
        self.basis = basis or RunBasis(initial_balance)
        # The system's own pre-trade controls, as opposed to the broker's. The
        # broker decides whether the account can do this at all; the gate
        # decides whether this strategy should, right now.
        self.gate = gate
        self._ledger: dict[str, _PaperAccount] = {}
        # Orders the broker accepted but has not resolved: id -> (bot, order).
        # The Order is kept because a status refresh only tells us the status;
        # symbol, action, quantity and price have to come from somewhere.
        self._open: dict[str, tuple[str, Order]] = {}
        # Placements whose answer was lost: they may or may not be at the
        # broker. Tracked in _open like any resting order, and released only
        # once the broker settles them or has not listed them for
        # UNLISTED_POLLS identified refreshes in a row.
        self._uncertain: set[str] = set()
        self._unlisted: dict[str, int] = {}
        # Executions already booked into the run's ledger, per order: (qty,
        # value). Listings report cumulative executions, so only the part not
        # yet booked is booked again.
        self._booked: dict[str, tuple[int, float]] = {}
        # New submissions refused once a bot is stopped (fenced) or the run
        # is ending (closed); and placements under way, so cleanup can wait
        # for them before deciding what is still open.
        self._closed = False
        self._fenced: set[str] = set()
        self._in_flight: dict[str, int] = {}
        # Placements sent and not yet answered: order id -> bot. Unresolved
        # until they come back, and cancelled on arrival if their bot was
        # stopped meanwhile (see _execute_via_broker).
        self._placing: dict[str, str] = {}
        # Every order id this run has sent, so none is sent twice.
        self._seen_ids: set[str] = set()

    def _account_for(self, bot_id: str) -> _PaperAccount:
        return self._ledger.setdefault(bot_id, _PaperAccount(self.initial_balance))

    async def execute(self, intent: OrderIntent) -> OrderReport:
        if self._closed or intent.bot_id in self._fenced:
            # Refused without a broker call: cleanup decides what is open from
            # _open, so nothing may be placed once it has started.
            why = "the run is stopping" if self._closed else f"{intent.bot_id} is stopped"
            return OrderReport(bot_id=intent.bot_id, balance=None,
                               event=self._event(intent.order, OrderStatus.REJECTED, 0, why))
        if intent.order.id in self._seen_ids:
            # One id, one placement: tracking, bookings and reservations are
            # all keyed by it, and a second order under the same id would be
            # taken for the first.
            return OrderReport(bot_id=intent.bot_id, balance=None, event=self._event(
                intent.order, OrderStatus.REJECTED, 0,
                f"order id {intent.order.id[:8]} was already used in this run"))
        refusal = await self._refuse(intent)
        if refusal is not None:
            return refusal
        self._seen_ids.add(intent.order.id)
        if self.client is not None:
            bot = intent.bot_id
            self._in_flight[bot] = self._in_flight.get(bot, 0) + 1
            try:
                return await self._execute_via_broker(intent)
            finally:
                self._in_flight[bot] -= 1
        return self._execute_paper(intent)

    def fence(self, bot_id: str | None = None) -> None:
        """Refuse new orders from `bot_id`, or from every bot with None."""
        if bot_id is None:
            self._closed = True
        else:
            self._fenced.add(bot_id)

    async def drain(self, bot_id: str | None = None, timeout: float = 30.0) -> bool:
        """Wait for placements under way to come back. False on timeout."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pending = (self._in_flight.get(bot_id, 0) if bot_id is not None
                       else sum(self._in_flight.values()))
            if pending <= 0:
                return True
            await asyncio.sleep(0.05)
        return False

    def open_order_ids(self, bot_id: str | None = None) -> list[str]:
        """Orders that may still be live at the broker, all or one bot's:
        tracked ones, and placements not yet answered."""
        ids = [oid for oid, (bid, _) in self._open.items()
               if bot_id is None or bid == bot_id]
        ids += [oid for oid, bid in list(self._placing.items())
                if (bot_id is None or bid == bot_id) and oid not in ids]
        return ids

    async def _refuse(self, intent: OrderIntent) -> OrderReport | None:
        """Ask the gate first, so a refused order costs no broker round-trip.

        Refusing here and refusing at the broker look identical to the bot --
        both arrive as a REJECTED OrderReport -- which is the point: a strategy
        should not have to know which layer said no.
        """
        order = intent.order
        reason = None
        if self.gate is not None:
            reason = self.gate.check(intent.bot_id, order.product.symbol,
                                     order.action.value, order.quantity, order.price)
        if reason is None and self.basis.scoped:
            reason = self._outside_run(order)
        if reason is None:
            return None
        log_risk.warning("%srefused %s %s x%d px=%s for %s: %s",
                         _at(order.created_at), order.action.value,
                         order.product.symbol, order.quantity, order.price,
                         intent.bot_id, reason)
        if self.client is not None:
            return await self._broker_report(intent, OrderStatus.REJECTED, 0, reason)
        return self._paper_report(intent, self._account_for(intent.bot_id),
                                  OrderStatus.REJECTED, 0, reason)

    def _outside_run(self, order: Order) -> str | None:
        """Why a real run must not send this, or None.

        The ledger is only the run's if the run can only spend from it: a buy
        must fit in the cash left after the buys still resting, commission
        included, and a sell must be of shares the run bought and has not
        already offered. A strategy that sizes explicitly bypasses its own
        holdings check, and neither the gate nor the broker knows which of
        the account's shares are the run's.
        """
        if (order.price_type != PriceType.LMT or not isinstance(order.price, (int, float))
                or not math.isfinite(order.price) or order.price <= 0):
            # The cash check reserves price x quantity. A market order has no
            # price that bounds what it costs, so it could spend past the run's
            # budget; a real run takes limit orders only. A NaN price (an
            # indicator with missing data) would make every comparison False
            # and pass the cash check, for this order and every later one.
            return ("a real run takes limit orders with a positive, finite price, "
                    "so the budget bounds what it costs")
        symbol = order.product.symbol
        resting = [(o, o.quantity - self._booked.get(oid, (0, 0.0))[0])
                   for oid, (_, o) in self._open.items()]
        if order.action == OrderAction.SELL:
            offered = sum(q for o, q in resting
                          if o.action == OrderAction.SELL and o.product.symbol == symbol)
            sellable = self.basis.held(symbol) - offered
            if order.quantity > sellable:
                return (f"the run holds {max(sellable, 0)} sellable {symbol}; shares "
                        f"held before the run are not the run's to sell")
            return None
        reserved = sum(self.basis.buy_cost(o.price, q) for o, q in resting
                       if o.action == OrderAction.BUY and q > 0)
        left = self.basis.ledger_cash - reserved
        need = self.basis.buy_cost(order.price, order.quantity)
        if need > left:
            return (f"the run has {left:,.0f} of its budget left; this buy needs "
                    f"{need:,.0f} with commission")
        return None

    def _book(self, order_id: str, order: Order, filled: tuple[int, float],
              when: datetime | None) -> None:
        """Book what has executed of `order` beyond what is already booked."""
        if not self.basis.scoped:
            return
        qty, value = filled
        done_qty, done_value = self._booked.get(order_id, (0, 0.0))
        if qty <= done_qty:
            return
        self._booked[order_id] = (qty, value)
        self.basis.record_execution(order.action.value, order.product.symbol,
                                    qty - done_qty, value - done_value, when)

    @staticmethod
    def _executed_in_result(order: Order, result) -> tuple[int, float]:
        """(quantity, value) executed, from a placement or cancel answer."""
        deals = (getattr(result, "metadata", None) or {}).get("deals") or []
        if isinstance(deals, list) and deals:
            qty = sum(int(d.get("quantity") or 0) for d in deals)
            return qty, sum(float(d.get("price") or 0) * int(d.get("quantity") or 0)
                            for d in deals)
        if result is not None and result.status == OrderStatus.FILLED:
            # No deal data (a simulated backend): ArenaX fills whole orders
            # at the limit price.
            return order.quantity, order.quantity * order.price
        return 0, 0.0

    @staticmethod
    def _executed_in_listing(order: Order, trade, status: OrderStatus) -> tuple[int, float]:
        """(quantity, value) executed so far, from an order listing."""
        qty = int(getattr(trade, "filled_quantity", 0) or 0)
        if qty:
            value = float(getattr(trade, "filled_value", 0.0) or 0.0)
            # A broker that reports how much executed but not at what price
            # (Yuanta): the order's price, not 0, which would book free shares.
            return qty, value if value > 0 else qty * order.price
        if status == OrderStatus.FILLED:
            # A server from before listings carried executions.
            return order.quantity, order.quantity * order.price
        return 0, 0.0

    async def _track_uncertain(self, intent: OrderIntent, order_id: str, why: str) -> OrderReport:
        """Keep an order whose outcome is unknown tracked, budget reserved."""
        order = intent.order
        log.error("%sorder %s outcome unknown, keeping it tracked: %s",
                  _at(order.created_at), order_id[:8], why)
        self._open[order_id] = (intent.bot_id, order)
        self._uncertain.add(order_id)
        if self.gate is not None:
            self.gate.record_submitted(intent.bot_id, order.product.symbol,
                                       order.action.value, order.quantity,
                                       order.price, order_id=order_id)
        # PLACED, a resting status, so the bot holds the symbol as it does
        # for any order still at the broker. UNKNOWN would end the order in
        # the bot's eyes and let it send another while this one may be live.
        return await self._broker_report(intent, OrderStatus.PLACED, 0,
                                         f"outcome unknown, still tracked: {why}")

    def _note_outcome(self, order_id: str, status: OrderStatus) -> None:
        """An order reached a terminal state: tell the gate so it can release
        the capital it was holding against that bot's allocation.

        By order id, so the gate ignores what it never recorded (an order the
        broker rejected on placement) and counts each order only once."""
        if protocol.is_resting(status):
            return
        self._uncertain.discard(order_id)
        self._unlisted.pop(order_id, None)
        if self.gate is not None:
            self.gate.record_outcome(order_id, filled=(status == OrderStatus.FILLED),
                                     executed=self._booked.get(order_id, (0, 0.0))[0])

    # ── broker path ───────────────────────────────────────────────────────────
    # Only broker calls run in a worker thread; every ledger change happens on
    # the event loop, which also iterates _open.

    async def _execute_via_broker(self, intent: OrderIntent) -> OrderReport:
        order = intent.order
        self._placing[order.id] = intent.bot_id
        try:
            report = await self._place(intent)
        finally:
            self._placing.pop(order.id, None)
        if self._closed or intent.bot_id in self._fenced:
            # Its bot was stopped, or the run ended, while this was on its
            # way -- longer than cleanup waited. Nothing will cancel it later,
            # so cancel it now.
            for order_id in [oid for oid, (_, o) in list(self._open.items()) if o is order]:
                await self._cancel_late(order_id, order)
        return report

    async def _cancel_late(self, order_id: str, order: Order) -> None:
        try:
            result = await asyncio.to_thread(self.client.cancel_order, order_id)
        except Exception as e:
            log.error("order %s came back after its bot stopped and could not be "
                      "cancelled; it is live at the broker: %s", order_id[:8], e)
            return
        status = result.status if result else OrderStatus.UNKNOWN
        if status not in (OrderStatus.CANCELLED, OrderStatus.FILLED):
            log.error("order %s came back after its bot stopped; cancel answered %s, "
                      "so it may be live at the broker", order_id[:8], status.value)
            return
        if self.basis.scoped:
            try:
                trades = await asyncio.to_thread(self.client.list_orders)
                trade = next((t for t in trades or [] if t.id == order_id), None)
            except Exception as e:
                log.error("order %s: executions not readable after a late cancel; "
                          "kept tracked: %s", order_id[:8], e)
                return
            if trade is None:
                # An empty or partial listing (a failed request reads as
                # []) is not a confirmed zero fill. Kept tracked; the next
                # refresh books it from a listing that has it.
                log.error("order %s: not in the listing after a late cancel; kept "
                          "tracked until a refresh finds it", order_id[:8])
                return
            self._book(order_id, order, self._executed_in_listing(
                order, trade, _as_status(trade.status)), None)
        if self._open.pop(order_id, None) is None:
            return              # the event loop settled it meanwhile
        self._note_outcome(order_id, status)
        log.warning("order %s came back after its bot stopped; cancelled (%s)",
                    order_id[:8], status.value)

    async def _place(self, intent: OrderIntent) -> OrderReport:
        order = intent.order
        try:
            # place_order, not buy_stock/sell_stock: those build their own Order
            # and hand back a different id, which would make the bot's order id
            # and the broker's unrelatable. This keeps one id end to end.
            result = await asyncio.to_thread(self.client.place_order, order)
        except ValueError as e:
            # The server answered and said no (ArenaXMiddleWare.place_order).
            return await self._broker_report(intent, OrderStatus.REJECTED, 0, str(e))
        except Exception as e:
            # No answer, or an answer lost after the server acted on it: the
            # order may be live. Calling that REJECTED released its budget and
            # dropped it from the orders a refresh reconciles and a stop
            # cancels. Keep it tracked under our own id, which is the id ArenaX
            # uses, until a refresh or a cancel settles it.
            return await self._track_uncertain(intent, order.id, str(e))

        # The id the broker answers with, which for ArenaX is the id we sent
        # (OrderResult.linked_order), but do not assume that.
        order_id = result.linked_order or order.id
        if result.status == OrderStatus.UNKNOWN:
            # The broker answered but could not say: Sinopac returns UNKNOWN
            # for an order it accepted and could not record. As live as a
            # lost answer, and kept the same way.
            return await self._track_uncertain(intent, order_id, result.message or "UNKNOWN")
        self._book(order_id, order, self._executed_in_result(order, result),
                   order.created_at)
        if protocol.is_resting(result.status):
            self._open[order_id] = (intent.bot_id, order)

        if self.gate is not None and result.status != OrderStatus.REJECTED:
            self.gate.record_submitted(intent.bot_id, order.product.symbol,
                                       order.action.value, order.quantity,
                                       order.price, order_id=order_id)
        self._note_outcome(order_id, result.status)

        return await self._broker_report(intent, result.status,
                                         self._filled_qty(order, result.status),
                                         result.message)

    async def poll_open_orders(self, as_of: datetime | None) -> list[OrderReport]:
        """Reports for any resting order that has since resolved.

        `as_of` is the market time to stamp the events with; the engine holds no
        clock, so the caller — which just finished publishing a bar — says what
        time it is.
        """
        if self.client is None or not self._open:
            return []       # nothing resting, so no HTTP call

        try:
            trades = await asyncio.to_thread(self.client.list_orders)
        except Exception as e:
            log.warning("%sorder status refresh failed: %s", _at(as_of), e)
            return []

        reports = []
        for trade in trades or []:
            # One read of the entry: a late-placement cancel on a worker
            # thread can remove it between a membership check and a lookup.
            entry = self._open.get(trade.id)
            if entry is None:
                continue
            bot_id, order = entry
            self._unlisted.pop(trade.id, None)      # seen: the count restarts
            status = _as_status(trade.status)
            # Book what has executed, resting or not: a PARTIAL order that is
            # then cancelled has still bought what it bought.
            self._book(trade.id, order, self._executed_in_listing(order, trade, status),
                       as_of)
            if protocol.is_resting(status):
                continue
            if self._open.pop(trade.id, None) is None:
                continue            # settled meanwhile on the worker thread
            self._note_outcome(trade.id, status)
            reports.append(await self._broker_report(
                OrderIntent(bot_id=bot_id, order=order), status,
                self._filled_qty(order, status),
                "resolved on refresh", timestamp=as_of,
            ))

        # An order we are waiting on that the broker does not list at all is
        # gone, and no further poll will ever say so. Report it rather than
        # polling it forever: the bot holds off trading that symbol until it
        # hears a verdict, so silence here is a silent trading halt.
        #
        # Only when the broker listed *something* — an empty list is more likely
        # a hiccup than every order vanishing at once — and only when every
        # order it listed is identified. Sinopac lists an order whose id
        # mapping it could not read as "N/A", so absence from such a list
        # proves nothing.
        identified = trades and all(t.id and t.id != "N/A" for t in trades)
        if identified:
            listed = {t.id for t in trades}
            for order_id in [oid for oid in list(self._open) if oid not in listed]:
                if order_id in self._uncertain:
                    # It may never have reached the broker, or the listing
                    # may lag. Released only after several refreshes agree.
                    self._unlisted[order_id] = self._unlisted.get(order_id, 0) + 1
                    if self._unlisted[order_id] < UNLISTED_POLLS:
                        continue
                entry = self._open.pop(order_id, None)
                if entry is None:
                    continue        # settled meanwhile on the worker thread
                bot_id, order = entry
                if order_id in self._uncertain:
                    # Established now: the broker never had it, so nothing
                    # was spent and its reservation goes back.
                    self._note_outcome(order_id, OrderStatus.UNKNOWN)
                log.warning("%sorder %s no longer listed by broker, "
                            "reporting UNKNOWN", _at(as_of), order_id[:8])
                reports.append(await self._broker_report(
                    OrderIntent(bot_id=bot_id, order=order),
                    OrderStatus.UNKNOWN, 0,
                    "broker no longer lists this order", timestamp=as_of,
                ))
        return reports

    async def cancel_open_orders(self, as_of: datetime | None,
                                 reason: str = "cancelled at shutdown",
                                 only_bot: str | None = None) -> list[OrderReport]:
        """Pull resting orders back from the broker. All of them, or one bot's.

        `only_bot` is for stopping a single bot mid-run: its resting orders
        have to come back, because once the bot is gone nothing is mirroring
        the reports and an order that fills later would move the account with
        no strategy aware of it.

        Resting orders outlive this process. Under ReplayClock that is
        harmless -- the simulated session ends with the run -- but a paper or
        real run would walk away leaving live orders on the account.

        And a GTC order is never expired by anyone: ArenaX's ROD policy kills
        orders at the session close, GTC's deliberately does not, so an
        explicit cancel is the only thing that ever ends one.
        """
        if self.client is None or not self._open:
            return []

        reports = []
        settled: list[tuple[str, str, Order, OrderStatus, str]] = []
        for order_id in list(self._open):
            bot_id, order = self._open[order_id]
            if only_bot is not None and bot_id != only_bot:
                continue
            try:
                result = await asyncio.to_thread(self.client.cancel_order, order_id)
            except Exception as e:
                log.warning("%scancel %s failed: %s", _at(as_of),
                            order_id[:8], e)
                continue
            # Report whatever the broker said rather than assuming CANCELLED:
            # a cancel races the matcher, and "already filled" comes back as a
            # rejection of the cancel, not of the order.
            status = result.status if result else OrderStatus.UNKNOWN
            message = (result.message if result and result.message else reason)
            # Only an outcome the cancel establishes. A refused cancel usually
            # means the order filled first, so releasing its capital here would
            # hand the bot money it has already spent; it stays counted. It
            # also stays tracked: if the cancel simply failed, the order may
            # still be live, and the next refresh, cancel pass or the leftover
            # report below has to be able to see it.
            if status in (OrderStatus.CANCELLED, OrderStatus.FILLED):
                # Still in _open, so still reserved, until what it executed is
                # booked below: other bots trade while that listing is read.
                settled.append((order_id, bot_id, order, status, message))
            else:
                log.warning("%scancel %s answered %s; capital stays reserved",
                            _at(as_of), order_id[:8], status.value)
                reports.append(await self._broker_report(
                    OrderIntent(bot_id=bot_id, order=order), status, 0, message,
                    timestamp=as_of,
                ))

        if settled and self.basis.scoped:
            # A cancelled order may have filled in part first, and a cancel
            # answer does not say how much. One listing books it; if it cannot
            # be read, the orders stay tracked and reserved, and the next
            # refresh settles them from its own listing.
            found = await self._book_from_listing([(oid, o) for oid, _, o, _, _ in settled], as_of)
            settled = [entry for entry in settled if entry[0] in found]
        for order_id, bot_id, order, status, message in settled:
            if self._open.pop(order_id, None) is None:
                continue        # settled meanwhile by a late-placement cancel
            self._note_outcome(order_id, status)
            # After booking, so the cash and position it carries are the
            # ledger's as this pass leaves it.
            reports.append(await self._broker_report(
                OrderIntent(bot_id=bot_id, order=order), status, 0, message,
                timestamp=as_of,
            ))

        # Scoped to what this call was asked to cancel. Unscoped, stopping one
        # bot would report every other bot's live orders as a failure.
        leftover = [oid for oid, (bid, _) in self._open.items()
                    if only_bot is None or bid == only_bot]
        if leftover:
            log.error("%s%d order(s) still live at broker, or cancelled but not "
                      "yet reconciled: %s", _at(as_of), len(leftover),
                      ", ".join(i[:8] for i in leftover))
        return reports

    async def _book_from_listing(self, orders: list[tuple[str, Order]],
                                 as_of: datetime | None) -> set[str]:
        """Book what `orders` executed, from one listing.

        Returns the ids the listing had. Only those are reconciled: a failed
        request reads as an empty listing, and an order missing from it is
        not a confirmed zero fill -- settling it would lose a part fill for
        good.
        """
        try:
            trades = {t.id: t for t in await asyncio.to_thread(self.client.list_orders) or []}
        except Exception as e:
            log.error("%sexecutions of %d cancelled order(s) could not be read; "
                      "they stay tracked until a refresh can: %s", _at(as_of), len(orders), e)
            return set()
        found = set()
        for order_id, order in orders:
            trade = trades.get(order_id)
            if trade is None:
                continue
            found.add(order_id)
            self._book(order_id, order, self._executed_in_listing(
                order, trade, _as_status(trade.status)), as_of)
        missing = len(orders) - len(found)
        if missing:
            log.error("%s%d cancelled order(s) not in the listing; they stay tracked "
                      "until a refresh finds them", _at(as_of), missing)
        return found

    def _filled_qty(self, order: Order, status: OrderStatus) -> int:
        """How much of `order` is done, as far as we can tell.

        ArenaX fills whole orders at the limit price or not at all, and neither
        OrderResult nor Trade carries a filled quantity, so FILLED means all of
        it and anything else means none of it. A broker that reports partial
        fills would need a real number here, which is why PARTIAL says so out
        loud instead of quietly reporting zero.
        """
        if status == OrderStatus.FILLED:
            return order.quantity
        if status == OrderStatus.PARTIAL:
            log.warning("%sorder %s PARTIAL: fill qty unreadable, bot told 0 "
                        "filled until it completes", _at(order.created_at),
                        order.id[:8])
        return 0

    async def _broker_report(self, intent: OrderIntent, status: OrderStatus,
                             filled_qty: int, message: str,
                             timestamp: datetime | None = None) -> OrderReport:
        """The report for an order outcome, with the run's cash and position.

        Never raises for an unreadable account. The outcome is the part that
        matters, and a raise here used to end a cancel pass after its first
        order, leaving the rest live. Without a read the report carries no
        account data (balance None), and the bot keeps what it last knew.
        """
        order = intent.order
        symbol = order.product.symbol
        event = self._event(order, status, filled_qty, message, timestamp)
        # One sync for both numbers: get_balance() and get_positions() would
        # each run a full account sync and give two reads taken a round-trip
        # apart, which is not a state the account was ever actually in.
        try:
            state = await asyncio.to_thread(self.client.get_account_state)
        except Exception as e:
            log.warning("%saccount unreadable for the %s report on %s: %s",
                        _at(timestamp or order.created_at), status.value,
                        order.id[:8], e)
            return OrderReport(bot_id=intent.bot_id, event=event, balance=None)
        position = next((p for p in self.basis.positions(state) if p.symbol == symbol), None)
        return OrderReport(bot_id=intent.bot_id, event=event,
                           balance=self.basis.cash(state), position=position)

    # ── paper path (no broker session) ────────────────────────────────────────

    def _execute_paper(self, intent: OrderIntent) -> OrderReport:
        acct = self._account_for(intent.bot_id)
        order = intent.order
        symbol, qty, price = order.product.symbol, order.quantity, order.price

        if order.action == OrderAction.BUY:
            if qty <= 0 or price * qty > acct.balance:
                return self._paper_report(intent, acct, OrderStatus.REJECTED, 0,
                                          "insufficient balance" if qty > 0 else "invalid qty")
            acct.balance -= price * qty
            pos = acct.positions.setdefault(symbol, Position(
                symbol=symbol, quantity=0, avg_cost=0.0,
                current_price=price, market_value=0.0,
            ))
            total = pos.quantity + qty
            pos.avg_cost = (pos.quantity * pos.avg_cost + qty * price) / total
            pos.quantity = total
        elif order.action == OrderAction.SELL:
            pos = acct.positions.get(symbol)
            if not pos or pos.quantity < qty or qty <= 0:
                return self._paper_report(intent, acct, OrderStatus.REJECTED, 0,
                                          "no/insufficient position")
            acct.balance += price * qty
            pos.quantity -= qty
            if pos.quantity == 0:
                pos.avg_cost = 0.0
        else:
            return self._paper_report(intent, acct, OrderStatus.REJECTED, 0,
                                      f"unsupported action {order.action}")

        pos = acct.positions[symbol]
        pos.current_price = price
        pos.market_value = price * pos.quantity
        pos.unrealized_pnl = (price - pos.avg_cost) * pos.quantity
        return self._paper_report(intent, acct, OrderStatus.FILLED, qty, intent.reason)

    def _paper_report(self, intent: OrderIntent, acct: _PaperAccount,
                      status: OrderStatus, filled_qty: int, message: str) -> OrderReport:
        symbol = intent.order.product.symbol
        return OrderReport(
            bot_id=intent.bot_id,
            event=self._event(intent.order, status, filled_qty, message),
            balance=acct.balance,
            position=acct.positions.get(symbol),
        )

    # ── shared ────────────────────────────────────────────────────────────────

    def _event(self, order: Order, status: OrderStatus, filled_qty: int,
               message: str, timestamp: datetime | None = None) -> OrderEvent:
        # order.created_at is the market time the broker stamped on submission
        # (arenax_broker_api.place_order overwrites it from get_market_time), so
        # it is correct under replay where datetime.now() would be years off.
        return OrderEvent(
            event_type=protocol.event_type_for(status),
            timestamp=timestamp or order.created_at,
            order_id=order.id,
            symbol=order.product.symbol,
            action=order.action,
            quantity=order.quantity,
            price=order.price,
            old_status=OrderStatus.PLACED,
            new_status=status,
            filled_quantity=filled_qty,
            filled_price=order.price if filled_qty else None,
            filled_value=order.price * filled_qty if filled_qty else None,
            message=message,
        )


def _as_status(raw) -> OrderStatus:
    """Trade.status is a plain string on the wire; widen it, don't guess."""
    try:
        return OrderStatus(raw)
    except ValueError:
        return OrderStatus.UNKNOWN
