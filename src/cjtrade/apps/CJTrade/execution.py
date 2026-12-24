"""ExecutionEngine: places, tracks, books and cancels the bots' orders.

Usage::

    engine = ExecutionEngine(client, RunAccounts({"Bot_A": SubAccount("Bot_A", budget)}), gate=gate)
    report = await engine.execute(intent)
"""
import asyncio
import time
import uuid
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from datetime import datetime

from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.protocol import OrderReport
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.logger import at
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.models.event import OrderEvent
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.risk import RiskGate
from cjtrade.pkgs.venue import aggregate_status
from cjtrade.pkgs.venue import rules_for

# ── Logging ───────────────────────────────────────────────────────────────────
log = get_logger("engine")
log_risk = get_logger("engine.risk")

# How many identified order listings in a row must omit a placement whose
# answer was lost before it is taken as never placed.
UNLISTED_POLLS = 3

NOTHING = (0, 0.0)               # (quantity, value) executed by an order never placed


@dataclass
class _Parent:
    """A bot order sent as several children; what the bot hears about."""
    bot_id: str
    order: Order
    children: dict[str, Order] = field(default_factory=dict)    # id -> child, in send order
    last: tuple | None = None                                    # (status, filled) last reported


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

class ExecutionEngine:
    def __init__(self, account_client: AccountClient, accounts: RunAccounts,
                 gate: RiskGate | None = None):
        self.client = account_client
        # Each bot's SubAccount: what it may spend and sell, and what it is
        # told its cash and position are.
        self.accounts = accounts
        # The system's own pre-trade controls, as opposed to the broker's. The
        # broker decides whether the account can do this at all; the gate
        # decides whether this strategy should, right now.
        self.gate = gate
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
        # Which bot each order belongs to, for booking into its SubAccount.
        self._owner: dict[str, str] = {}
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
        # Bot orders sent as several children, by the bot's order id, and the
        # children the broker refused.
        self._parents: dict[str, _Parent] = {}
        self._rejected: set[str] = set()

    async def execute(self, intent: OrderIntent) -> OrderReport:
        if self._closed or intent.bot_id in self._fenced:
            # Refused without a broker call: cleanup decides what is open from
            # _open, so nothing may be placed once it has started.
            why = "the run is stopping" if self._closed else f"{intent.bot_id} is stopped"
            return OrderReport(bot_id=intent.bot_id, balance=None,
                               event=self._event(intent.order, OrderStatus.REJECTED, NOTHING, why))
        if intent.order.id in self._seen_ids:
            # One id, one placement: tracking, bookings and reservations are
            # all keyed by it, and a second order under the same id would be
            # taken for the first.
            return OrderReport(bot_id=intent.bot_id, balance=None, event=self._event(
                intent.order, OrderStatus.REJECTED, NOTHING,
                f"order id {intent.order.id[:8]} was already used in this run"))
        refusal = await self._refuse(intent)
        if refusal is not None:
            return refusal
        order = intent.order
        try:
            slices = rules_for(order.product).split(order.quantity, order.product,
                                                    order.lot_policy)
        except ValueError as e:
            log_risk.warning("refused %s %s x%d for %s: %s", order.action.value,
                             order.product.symbol, order.quantity, intent.bot_id, e,
                             extra=at(order.created_at))
            return await self._broker_report(intent, OrderStatus.REJECTED, NOTHING, str(e))
        self._seen_ids.add(order.id)
        bot = intent.bot_id
        self._in_flight[bot] = self._in_flight.get(bot, 0) + 1
        try:
            if len(slices) > 1:
                return await self._execute_parent(intent, slices)
            order.order_lot = slices[0].order_lot
            # Reserved from here, so a second intent cannot spend the same cash.
            self.accounts.of(bot).hold(order.id, order)
            self._owner[order.id] = bot
            return await self._execute_via_broker(intent)
        finally:
            self._in_flight[bot] -= 1

    # ── parent orders ─────────────────────────────────────────────────────────
    # A request one exchange order cannot carry (2,500 shares on TWSE) goes out
    # as children (2,000 board + 500 odd), each a real order with parent_id
    # set. The bot hears about the parent only, with its children's totals.

    async def _execute_parent(self, intent: OrderIntent, slices) -> OrderReport:
        parent, bot = intent.order, intent.bot_id
        children = [replace(parent, id=uuid.uuid4().hex, quantity=s.quantity,
                            order_lot=s.order_lot, parent_id=parent.id,
                            lot_policy="board" if s.order_lot == OrderLot.Common else "odd",
                            opt_field=dict(parent.opt_field))
                    for s in slices]
        self._parents[parent.id] = _Parent(bot, parent, {c.id: c for c in children})
        sub = self.accounts.of(bot)
        # Every child reserved before any is sent, so nothing else spends it meanwhile.
        for child in children:
            sub.hold(child.id, child)
            self._owner[child.id] = bot
            self._seen_ids.add(child.id)
        if self.gate is not None:
            # Counted once against the per-bar and duplicate checks.
            self.gate.record_submitted(bot, parent.product.symbol, parent.action.value,
                                       parent.quantity, parent.price)
        refused = []
        for child in children:
            if self._closed or bot in self._fenced:
                # Stopped while an earlier child was out: the rest stay unsent.
                sub.release(child.id)
                refused.append(f"{child.quantity} not sent: {bot} was stopped")
                continue
            self._placing[child.id] = bot
            try:
                report = await self._place(replace(intent, order=child))
            finally:
                self._placing.pop(child.id, None)
            if report.event.new_status == OrderStatus.REJECTED:
                refused.append(f"{child.quantity} refused: {report.event.message}")
        if self._closed or bot in self._fenced:
            for child_id in [cid for cid in self._parents[parent.id].children if cid in self._open]:
                await self._cancel_late(child_id, self._open[child_id][1])
        message = f"sent as {len(children)} orders" + "".join(f"; {r}" for r in refused)
        return await self._parent_report(parent.id, message)

    def _child_status(self, child_id: str, child: Order) -> OrderStatus:
        if child_id in self._open or child_id in self._placing:
            return OrderStatus.COMMITTED_WAIT_MATCHING
        if child_id in self._rejected:
            return OrderStatus.REJECTED
        done = self._executed(child_id)[0]
        return OrderStatus.FILLED if done >= child.quantity else OrderStatus.CANCELLED

    async def _parent_report(self, parent_id: str, message: str,
                             timestamp: datetime | None = None) -> OrderReport | None:
        """The parent's report from its children; None if nothing changed since the last."""
        p = self._parents.get(parent_id)
        if p is None:
            return None
        statuses = [self._child_status(cid, c) for cid, c in p.children.items()]
        executed = [self._executed(cid) for cid in p.children]
        filled = (sum(q for q, _ in executed), sum(v for _, v in executed))
        status = aggregate_status(statuses, filled[0], p.order.quantity)
        if (status, filled[0]) == p.last:
            return None
        p.last = (status, filled[0])
        if not protocol.is_resting(status):
            del self._parents[parent_id]
        return await self._broker_report(OrderIntent(bot_id=p.bot_id, order=p.order),
                                         status, filled, message, timestamp=timestamp)

    async def _report(self, bot_id: str, order: Order, status: OrderStatus,
                      message: str, timestamp: datetime | None = None) -> OrderReport | None:
        """An order's report, or its parent's when it is a child (None once the parent ended)."""
        if order.parent_id is not None:
            return await self._parent_report(order.parent_id, message, timestamp)
        return await self._broker_report(OrderIntent(bot_id=bot_id, order=order), status,
                                         self._executed(order.id), message, timestamp=timestamp)

    def _record_submitted(self, bot_id: str, order: Order, order_id: str) -> None:
        if self.gate is None:
            return
        args = (bot_id, order.product.symbol, order.action.value, order.quantity, order.price)
        if order.parent_id is not None:
            self.gate.track(order_id, *args)        # its parent was counted
        else:
            self.gate.record_submitted(*args, order_id=order_id)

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
        if reason is None:
            sub = self.accounts.of(intent.bot_id)
            try:
                parts = [s.quantity for s in rules_for(order.product).split(
                    order.quantity, order.product, order.lot_policy)]
            except ValueError:
                parts = None        # execute() refuses it with the reason
            reason = (sub.admit(order, parts) if sub is not None
                      else f"{intent.bot_id} has no SubAccount in this run")
        if reason is None:
            return None
        log_risk.warning("refused %s %s x%d px=%s for %s: %s",
                         order.action.value,
                         order.product.symbol, order.quantity, order.price,
                         intent.bot_id, reason, extra=at(order.created_at))
        return await self._broker_report(intent, OrderStatus.REJECTED, NOTHING, reason)

    def _book(self, order_id: str, order: Order, filled: tuple[int, float],
              when: datetime | None) -> None:
        """Book what has executed of `order` beyond what is already booked."""
        sub = self.accounts.of(self._owner.get(order_id, ""))
        if sub is None:
            log.error("order %s has no SubAccount; execution not booked", order_id[:8])
            return
        sub.on_executed(order_id, order, filled[0], filled[1], when)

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
        log.error("order %s outcome unknown, keeping it tracked: %s",
                  order_id[:8], why, extra=at(order.created_at))
        self._open[order_id] = (intent.bot_id, order)
        self._uncertain.add(order_id)
        self._record_submitted(intent.bot_id, order, order_id)
        # PLACED, a resting status, so the bot holds the symbol as it does
        # for any order still at the broker. UNKNOWN would end the order in
        # the bot's eyes and let it send another while this one may be live.
        return await self._broker_report(intent, OrderStatus.PLACED, self._executed(order_id),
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
        sub = self.accounts.of(self._owner.get(order_id, ""))
        if sub is not None:
            sub.release(order_id)
        if self.gate is not None:
            self.gate.record_outcome(order_id, filled=(status == OrderStatus.FILLED),
                                     executed=sub.booked(order_id) if sub else 0)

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
        try:
            trades = await asyncio.to_thread(self.client.list_orders)
            trade = next((t for t in trades or [] if t.id == order_id), None)
        except Exception as e:
            log.error("order %s: executions not readable after a late cancel; "
                      "kept tracked: %s", order_id[:8], e)
            return
        if trade is None:
            # An empty or partial listing (a failed request reads as []) is
            # not a confirmed zero fill. Kept tracked; the next refresh books
            # it from a listing that has it.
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
            self._rejected.add(order.id)
            self._note_outcome(order.id, OrderStatus.REJECTED)
            return await self._broker_report(intent, OrderStatus.REJECTED, NOTHING, str(e))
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
        if order_id != order.id:
            self.accounts.of(intent.bot_id).rekey(order.id, order_id)
            self._owner[order_id] = intent.bot_id
            if order.parent_id in self._parents:
                siblings = self._parents[order.parent_id].children
                siblings[order_id] = siblings.pop(order.id)
        if result.status == OrderStatus.REJECTED:
            self._rejected.add(order_id)
        if result.status == OrderStatus.UNKNOWN:
            # The broker answered but could not say: Sinopac returns UNKNOWN
            # for an order it accepted and could not record. As live as a
            # lost answer, and kept the same way.
            return await self._track_uncertain(intent, order_id, result.message or "UNKNOWN")
        self._book(order_id, order, self._executed_in_result(order, result),
                   order.created_at)
        if protocol.is_resting(result.status):
            self._open[order_id] = (intent.bot_id, order)

        if result.status != OrderStatus.REJECTED:
            self._record_submitted(intent.bot_id, order, order_id)
        self._note_outcome(order_id, result.status)

        return await self._broker_report(intent, result.status,
                                         self._executed(order_id), result.message)

    async def poll_open_orders(self, as_of: datetime | None) -> list[OrderReport]:
        """Reports for any resting order that has since resolved.

        `as_of` is the market time to stamp the events with; the engine holds no
        clock, so the caller — which just finished publishing a bar — says what
        time it is.
        """
        if not self._open:
            return []       # nothing resting, so no HTTP call

        try:
            trades = await asyncio.to_thread(self.client.list_orders)
        except Exception as e:
            log.warning("order status refresh failed: %s", e, extra=at(as_of))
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
            if status == OrderStatus.REJECTED:
                self._rejected.add(trade.id)
            self._note_outcome(trade.id, status)
            if report := await self._report(bot_id, order, status, "resolved on refresh", as_of):
                reports.append(report)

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
                log.warning("order %s no longer listed by broker, "
                            "reporting UNKNOWN", order_id[:8], extra=at(as_of))
                if report := await self._report(bot_id, order, OrderStatus.UNKNOWN,
                                                "broker no longer lists this order", as_of):
                    reports.append(report)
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
        if not self._open:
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
                log.warning("cancel %s failed: %s", order_id[:8], e, extra=at(as_of))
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
                log.warning("cancel %s answered %s; capital stays reserved",
                            order_id[:8], status.value, extra=at(as_of))
                if report := await self._report(bot_id, order, status, message, as_of):
                    reports.append(report)

        if settled:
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
            if report := await self._report(bot_id, order, status, message, as_of):
                reports.append(report)

        # Scoped to what this call was asked to cancel. Unscoped, stopping one
        # bot would report every other bot's live orders as a failure.
        leftover = [oid for oid, (bid, _) in self._open.items()
                    if only_bot is None or bid == only_bot]
        if leftover:
            log.error("%d order(s) still live at broker, or cancelled but not "
                      "yet reconciled: %s", len(leftover),
                      ", ".join(i[:8] for i in leftover), extra=at(as_of))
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
            log.error("executions of %d cancelled order(s) could not be read; "
                      "they stay tracked until a refresh can: %s", len(orders), e, extra=at(as_of))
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
            log.error("%d cancelled order(s) not in the listing; they stay tracked "
                      "until a refresh finds them", missing, extra=at(as_of))
        return found

    def _executed(self, order_id: str) -> tuple[int, float]:
        """(quantity, value) booked for `order_id` so far, whatever its status."""
        sub = self.accounts.of(self._owner.get(order_id, ""))
        if sub is None:
            return 0, 0.0
        return sub.booked(order_id), sub.booked_value(order_id)

    async def _broker_report(self, intent: OrderIntent, status: OrderStatus,
                             filled: tuple[int, float], message: str,
                             timestamp: datetime | None = None) -> OrderReport:
        """The report for an order outcome, with the bot's SubAccount cash and position.

        No broker read: the numbers are the SubAccount's, and the bot marks
        positions at its own last price. `filled` is (quantity, value) executed.
        """
        order = intent.order
        event = self._event(order, status, filled, message, timestamp)
        sub = self.accounts.of(intent.bot_id)
        if sub is None:
            return OrderReport(bot_id=intent.bot_id, event=event, balance=None)
        position = next((p for p in sub.positions({})
                         if p.symbol == order.product.symbol), None)
        return OrderReport(bot_id=intent.bot_id, event=event,
                           balance=sub.cash, position=position)

    # ── shared ────────────────────────────────────────────────────────────────

    def _event(self, order: Order, status: OrderStatus, filled: tuple[int, float],
               message: str, timestamp: datetime | None = None) -> OrderEvent:
        filled_qty, filled_value = filled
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
            # What it executed at, which a limit order can beat.
            filled_price=filled_value / filled_qty if filled_qty else None,
            filled_value=filled_value if filled_qty else None,
            message=message,
        )


def _as_status(raw) -> OrderStatus:
    """Trade.status is a plain string on the wire; widen it, don't guess."""
    try:
        return OrderStatus(raw)
    except ValueError:
        return OrderStatus.UNKNOWN
