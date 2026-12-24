"""ExecutionEngine places, tracks, resolves and cancels the bots' orders.

The broker is a fake account client; the risk gate and the SubAccounts are
the real ones.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace

import pytest
from cjtrade.apps.CJTrade import execution
from cjtrade.apps.CJTrade import recorder
from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.sub_account import RunAccounts
from cjtrade.apps.CJTrade.sub_account import SubAccount
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderResult
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.position import Position
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.risk import RiskGate
from cjtrade.pkgs.risk import RiskLimits

T0 = datetime(2026, 3, 2, 9, 1)
T1 = T0 + timedelta(minutes=1)


def intent(action=OrderAction.BUY, qty=2, price=100.0, symbol="2330",
           bot="Bot_A", order_id=None, reason="signal"):
    order = Order(product=Product(symbol), action=action, price=price,
                  quantity=qty, price_type=PriceType.LMT,
                  order_type=OrderType.ROD, order_lot=OrderLot.Common,
                  created_at=T0)
    if order_id:
        order.id = order_id
    return OrderIntent(bot_id=bot, order=order, reason=reason)


def result(status, linked="", message="ok"):
    return OrderResult(status=status, message=message, metadata={},
                       linked_order=linked)


class FakeBroker:
    """An account client: places, lists and cancels, and reports one state."""

    def __init__(self, status=OrderStatus.FILLED):
        self.status = status
        self.placed, self.cancelled, self.listings = [], [], 0
        self.trades = []
        self.cancel_answer = {}
        self.state = SimpleNamespace(balance=900.0, positions=[
            Position("2330", 2, 100.0, 100.0, 200.0), Position("2317", 1, 50, 50, 50)])

    def place_order(self, order):
        if isinstance(self.status, Exception):
            raise self.status
        self.placed.append(order)
        return result(self.status, linked=order.id)

    def get_account_state(self):
        return self.state

    def list_orders(self):
        self.listings += 1
        if isinstance(self.trades, Exception):
            raise self.trades
        # A broker lists the orders it cancelled, as ArenaX does.
        listed = {t.id for t in self.trades}
        return self.trades + [trade(oid, "CANCELLED") for oid in self.cancelled
                              if oid not in listed]

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        answer = self.cancel_answer.get(order_id, result(OrderStatus.CANCELLED))
        if isinstance(answer, Exception):
            raise answer
        return answer


def trade(order_id, status):
    return SimpleNamespace(id=order_id, status=status)


BUDGET = 10_000.0


def engine(broker, gate=None, budget=BUDGET, bots=("Bot_A", "Bot_B"), holdings=None):
    """An engine whose bots each have a SubAccount of `budget`."""
    accounts = RunAccounts({b: SubAccount(b, budget, holdings=(holdings or {}).get(b))
                            for b in bots})
    return execution.ExecutionEngine(broker, accounts, gate=gate)


def gate(**kw):
    return RiskGate(RiskLimits(**kw), initial_equity=1e6)


def run(coro):
    return asyncio.run(coro)


class TestGateRefusal:
    def test_a_gate_refusal_is_a_rejection_from_the_bots_point_of_view(self):
        g = gate()
        g.halt("kill switch")
        broker = FakeBroker()
        report = run(engine(broker, gate=g).execute(intent()))
        assert (report.event.new_status, report.event.message, report.balance) == \
            (OrderStatus.REJECTED, "trading halted: kill switch", BUDGET)
        assert broker.placed == []


class TestBrokerExecution:
    def test_a_filled_order_reports_the_whole_quantity_and_the_bots_sub_account(self):
        broker = FakeBroker(OrderStatus.FILLED)
        eng = engine(broker)
        report = run(eng.execute(intent(qty=2)))
        assert (report.event.new_status, report.event.filled_quantity) == \
            (OrderStatus.FILLED, 2)
        assert report.balance == BUDGET - 200 - 20          # not the broker's 900
        assert (report.position.symbol, report.position.quantity) == ("2330", 2)
        assert eng._open == {}

    def test_the_bots_order_id_is_the_one_placed(self):
        broker = FakeBroker()
        it = intent(order_id="bot-order-1")
        run(engine(broker).execute(it))
        assert broker.placed[0].id == "bot-order-1"

    def test_a_resting_order_is_remembered_and_reported_unfilled(self):
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = engine(broker)
        it = intent(order_id="o1")
        report = run(eng.execute(it))
        assert report.event.filled_quantity == 0 and report.event.filled_price is None
        assert eng._open == {"o1": ("Bot_A", it.order)}

    def test_a_partial_fill_is_reported_as_nothing_filled_yet(self):
        report = run(engine(FakeBroker(OrderStatus.PARTIAL))
                     .execute(intent(qty=5)))
        assert report.event.filled_quantity == 0

    def test_a_symbol_the_bot_does_not_hold_has_no_position(self):
        """The account holds 2330; the bot's SubAccount does not."""
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        report = run(engine(broker).execute(intent(symbol="2330")))
        assert report.position is None

    def test_a_server_refusal_on_placement_is_a_rejection_carrying_the_error(self):
        eng = engine(FakeBroker(ValueError("Place order failed: no")))
        ev = run(eng.execute(intent())).event
        assert (ev.new_status, ev.message) == (OrderStatus.REJECTED, "Place order failed: no")
        assert eng._open == {}

    def test_a_lost_answer_on_placement_is_unknown_and_stays_tracked(self):
        """The server may have placed it. Calling it REJECTED dropped it from
        the orders a refresh reconciles and a stop cancels, and released its
        budget while it could still fill."""
        g = gate()
        eng = engine(FakeBroker(ConnectionError("broker down")), gate=g)
        order_intent = intent()
        ev = run(eng.execute(order_intent)).event
        assert ev.new_status == OrderStatus.PLACED and "still tracked" in ev.message
        assert order_intent.order.id in eng._open
        assert g.exposure(order_intent.bot_id) > 0

    def test_a_gate_refusal_never_reaches_the_broker(self):
        broker = FakeBroker()
        eng = engine(broker, gate=gate(max_orders_per_bar=0))
        report = run(eng.execute(intent()))
        assert broker.placed == []
        assert report.event.new_status == OrderStatus.REJECTED
        assert report.balance == BUDGET

    def test_a_resting_buy_counts_against_the_bots_allocation(self):
        g = gate()
        eng = engine(FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING), gate=g)
        run(eng.execute(intent(qty=2, price=100)))
        assert g.exposures == {"Bot_A": 200}

    def test_a_filled_buy_moves_into_the_bots_held_cost(self):
        g = gate()
        run(engine(FakeBroker(OrderStatus.FILLED), gate=g)
            .execute(intent(qty=2, price=100, order_id="o1")))
        assert g.exposures == {"Bot_A": 200} and g._resting == {}

    def test_an_order_the_broker_rejected_is_not_recorded_by_the_gate(self):
        g = gate()
        run(engine(FakeBroker(OrderStatus.REJECTED), gate=g)
            .execute(intent()))
        assert g.exposures == {}


def resting_engine(*order_ids, bot="Bot_A", g=None):
    broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
    eng = engine(broker, gate=g)
    for oid in order_ids:
        b, _, rest = oid.partition(":")
        run(eng.execute(intent(order_id=rest or b, bot=b if rest else bot)))
    return eng, broker


class TestPollOpenOrders:
    def test_nothing_is_asked_when_nothing_is_resting(self):
        eng, broker = resting_engine()
        assert run(eng.poll_open_orders(T1)) == [] and broker.listings == 0

    def test_a_resting_order_that_filled_is_reported_at_the_bar_it_was_seen(self):
        g = gate()
        eng, broker = resting_engine("o1", g=g)
        broker.trades = [trade("o1", "FILLED")]
        [report] = run(eng.poll_open_orders(T1))
        ev = report.event
        assert (ev.order_id, ev.new_status, ev.filled_quantity, ev.timestamp,
                ev.message) == ("o1", OrderStatus.FILLED, 2, T1, "resolved on refresh")
        assert eng._open == {} and g._resting == {}

    def test_an_order_still_resting_is_left_to_the_next_poll(self):
        eng, broker = resting_engine("o1")
        broker.trades = [trade("o1", "COMMITTED_WAIT_MATCHING"), trade("x", "FILLED")]
        assert run(eng.poll_open_orders(T1)) == [] and "o1" in eng._open

    def test_a_status_string_nobody_knows_ends_the_order_as_unknown(self):
        eng, broker = resting_engine("o1")
        broker.trades = [trade("o1", "SOMETHING_NEW")]
        [report] = run(eng.poll_open_orders(T1))
        assert report.event.new_status == OrderStatus.UNKNOWN and eng._open == {}

    def test_an_order_the_broker_no_longer_lists_is_reported_unknown(self):
        eng, broker = resting_engine("o1", "o2")
        broker.trades = [trade("o1", "COMMITTED_WAIT_MATCHING")]
        [report] = run(eng.poll_open_orders(T1))
        assert (report.event.order_id, report.event.new_status) == \
            ("o2", OrderStatus.UNKNOWN)
        assert list(eng._open) == ["o1"]

    def test_an_empty_listing_is_treated_as_a_hiccup_not_as_every_order_gone(self):
        eng, broker = resting_engine("o1")
        broker.trades = []
        assert run(eng.poll_open_orders(T1)) == [] and "o1" in eng._open

    def test_a_failed_listing_reports_nothing_and_keeps_the_orders(self):
        eng, broker = resting_engine("o1")
        broker.trades = ConnectionError("down")
        assert run(eng.poll_open_orders(T1)) == [] and "o1" in eng._open


class TestCancelOpenOrders:
    def test_every_resting_order_is_cancelled_and_reported(self):
        eng, broker = resting_engine("o1", "o2")
        reports = run(eng.cancel_open_orders(T1))
        assert broker.cancelled == ["o1", "o2"] and eng._open == {}
        assert {(r.event.order_id, r.event.new_status, r.event.timestamp)
                for r in reports} == {("o1", OrderStatus.CANCELLED, T1),
                                      ("o2", OrderStatus.CANCELLED, T1)}

    def test_only_the_named_bots_orders_are_cancelled(self):
        eng, broker = resting_engine("Bot_A:a1", "Bot_B:b1")
        reports = run(eng.cancel_open_orders(T1, only_bot="Bot_B"))
        assert broker.cancelled == ["b1"] and list(eng._open) == ["a1"]
        assert [r.bot_id for r in reports] == ["Bot_B"]

    def test_a_cancel_that_raises_leaves_the_order_tracked(self):
        eng, broker = resting_engine("o1")
        broker.cancel_answer["o1"] = ConnectionError("down")
        assert run(eng.cancel_open_orders(T1)) == [] and "o1" in eng._open

    def test_a_cancel_with_no_answer_is_reported_unknown_with_the_given_reason(self):
        eng, broker = resting_engine("o1")
        broker.cancel_answer["o1"] = None
        [report] = run(eng.cancel_open_orders(T1, reason="risk halt"))
        assert (report.event.new_status, report.event.message) == \
            (OrderStatus.UNKNOWN, "risk halt")

    def test_a_cancelled_buy_releases_its_capital(self):
        g = gate()
        eng, _ = resting_engine("o1", g=g)
        run(eng.cancel_open_orders(T1))
        assert g.exposures == {"Bot_A": 0.0}

    def test_a_refused_cancel_keeps_the_capital_reserved(self):
        g = gate()
        eng, broker = resting_engine("o1", g=g)
        broker.cancel_answer["o1"] = result(OrderStatus.REJECTED, message="already filled")
        [report] = run(eng.cancel_open_orders(T1))
        assert report.event.message == "already filled"
        assert g.exposures == {"Bot_A": 200}

    def test_a_refused_cancel_keeps_the_order_tracked(self):
        """A refused cancel may be a cancel that failed, with the order still
        live. Dropping it meant no later pass could retry or report it."""
        eng, broker = resting_engine("o1")
        broker.cancel_answer["o1"] = result(OrderStatus.REJECTED, message="busy")
        run(eng.cancel_open_orders(T1))
        assert "o1" in eng._open
        run(eng.cancel_open_orders(T1))
        assert broker.cancelled == ["o1", "o1"]


def account(balance, *positions):
    return SimpleNamespace(balance=balance, positions=list(positions))


class TestSubAccountReports:
    def test_the_bots_are_told_their_own_cash_and_shares(self):
        """Whatever the account holds, a bot sees only its SubAccount."""
        broker = FakeBroker()
        broker.state = account(50_000.0, Position("2330", 102, 90.2, 100.0, 10_200.0))
        eng = engine(broker, budget=1000)
        report = run(eng.execute(intent(qty=2, price=100)))
        assert report.balance == pytest.approx(1000 - 200 - 20)
        assert report.position.quantity == 2

    def test_two_bots_on_one_symbol_hold_their_own_shares(self):
        eng = engine(FakeBroker())
        run(eng.execute(intent(qty=2, bot="Bot_A")))
        run(eng.execute(intent(qty=3, bot="Bot_B")))
        assert (eng.accounts.of("Bot_A").held("2330"), eng.accounts.of("Bot_B").held("2330")) == (2, 3)
        sell = run(eng.execute(intent(action=OrderAction.SELL, qty=3, bot="Bot_A")))
        assert sell.event.new_status == OrderStatus.REJECTED

    def test_a_bot_with_no_sub_account_is_refused(self):
        broker = FakeBroker()
        report = run(engine(broker).execute(intent(bot="Bot_X")))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert "no SubAccount" in report.event.message

    def test_the_saved_result_is_on_the_same_basis(self):
        """No trades on a 5,000 account with 1,000 for the run is a flat run,
        not a 4,000 profit. Its fills are the server's, for this session."""
        accounts = RunAccounts({"Bot_A": SubAccount("Bot_A", 1000)})
        rec = recorder.RunRecorder("s1", initial_balance=1000, accounts=accounts)
        asked = []
        client = SimpleNamespace(
            control_plane=SimpleNamespace(get_backtest_state=lambda session_id:
                                          asked.append(session_id) or {"fill_history": []}),
            get_account_state=lambda: account(5000.0))
        result = rec.build_result(client)
        assert (result.initial_balance, result.final_balance, result.final_equity) == \
            (1000, 1000, 1000)
        assert asked == ["s1"]


def bought(eng, qty, value, bot="Bot_A", symbol="2330"):
    """Book shares straight into a bot's SubAccount."""
    o = intent(qty=qty, price=value / qty, symbol=symbol, bot=bot).order
    eng.accounts.of(bot).on_executed(o.id, o, qty, value)


def real_engine(broker=None, budget=10_000.0):
    """One bot, so the run's numbers are its SubAccount's."""
    broker = broker or FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
    broker.state = account(1_000_000.0)
    return engine(broker, budget=budget, bots=("Bot_A",)), broker


class TestRealExecutions:
    """A real run books what executed, at the price it executed."""

    def test_an_immediate_fill_is_booked_at_its_deal_price_not_the_limit(self):
        eng, broker = real_engine(FakeBroker(OrderStatus.FILLED))
        broker.place_order = lambda order: OrderResult(
            status=OrderStatus.FILLED, message="", linked_order=order.id,
            metadata={"deals": [{"price": 95.0, "quantity": 10}]})
        run(eng.execute(intent(qty=10, price=100)))
        assert eng.accounts.held("2330") == 10
        assert eng.accounts.cash() == pytest.approx(10_000 - 950 - 20)

    def test_a_partial_fill_then_cancel_still_books_the_partial(self):
        """It used to book nothing: PARTIAL was skipped, CANCELLED dropped."""
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="PARTIAL",
                                         filled_quantity=8, filled_value=792.0)]
        run(eng.poll_open_orders(T1))
        assert eng.accounts.held("2330") == 8
        broker.trades = [SimpleNamespace(id="o1", status="CANCELLED",
                                         filled_quantity=8, filled_value=792.0)]
        run(eng.poll_open_orders(T1))
        assert eng.accounts.held("2330") == 8 and eng._open == {}
        assert [f["quantity"] for f in eng.accounts.fills] == [8]      # booked once

    def test_a_part_filled_order_that_ends_cancelled_reports_what_executed(self):
        """It used to report 0 for anything not FILLED, so the bot never heard of the 8."""
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="CANCELLED",
                                         filled_quantity=8, filled_value=792.0)]
        (report,) = run(eng.poll_open_orders(T1))
        ev = report.event
        assert (ev.new_status, ev.filled_quantity, ev.filled_price, ev.filled_value) == \
            (OrderStatus.CANCELLED, 8, 99.0, 792.0)

    def test_a_fill_below_the_limit_reports_the_execution_price(self):
        eng, broker = real_engine(FakeBroker(OrderStatus.FILLED))
        broker.place_order = lambda order: OrderResult(
            status=OrderStatus.FILLED, message="", linked_order=order.id,
            metadata={"deals": [{"price": 95.0, "quantity": 10}]})
        ev = run(eng.execute(intent(qty=10, price=100))).event
        assert (ev.filled_quantity, ev.filled_price) == (10, 95.0)

    def test_an_order_cancelled_at_shutdown_reports_its_part_fill(self):
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="CANCELLED",
                                         filled_quantity=3, filled_value=297.0)]
        (report,) = run(eng.cancel_open_orders(T1))
        assert (report.event.filled_quantity, report.event.filled_price) == (3, 99.0)

    def test_an_execution_reported_without_a_value_is_booked_at_the_order_price(self):
        """Yuanta reports how much executed but not at what price. Booked at
        0 it would have been free shares."""
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="FILLED",
                                         filled_quantity=10, filled_value=0.0)]
        run(eng.poll_open_orders(T1))
        assert eng.accounts.cash() == pytest.approx(10_000 - 1000 - 20)

    def test_a_cancel_books_what_had_filled_from_the_next_listing(self):
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="CANCELLED",
                                         filled_quantity=3, filled_value=297.0)]
        run(eng.cancel_open_orders(T1))
        assert eng.accounts.held("2330") == 3

    def test_a_returned_unknown_is_kept_like_a_lost_answer(self):
        """Sinopac answers UNKNOWN for an order it accepted and could not
        record. It may be live, so it is not released."""
        eng, broker = real_engine()
        broker.place_order = lambda order: OrderResult(
            status=OrderStatus.UNKNOWN, message="recording failed", metadata={},
            linked_order=order.id)
        report = run(eng.execute(intent(order_id="u1")))
        assert report.event.new_status == OrderStatus.PLACED and "u1" in eng._open


class TestRealPreTradeChecks:
    def test_a_buy_beyond_the_runs_cash_with_commission_is_refused(self):
        eng, broker = real_engine(budget=1000.0)
        report = run(eng.execute(intent(qty=10, price=100)))       # 1,000 + 20 fee
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert "budget left" in report.event.message

    def test_resting_buys_count_against_the_cash_left(self):
        eng, broker = real_engine(budget=2500.0)
        run(eng.execute(intent(qty=10, price=100, order_id="b1")))
        report = run(eng.execute(intent(qty=15, price=100, order_id="b2", reason="x")))
        assert report.event.new_status == OrderStatus.REJECTED
        assert [o.id for o in broker.placed] == ["b1"]

    def test_a_sell_of_shares_the_run_never_bought_is_refused(self):
        """Shares held before the run are not the run's to sell."""
        eng, broker = real_engine()
        report = run(eng.execute(intent(action=OrderAction.SELL, qty=10)))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert "did not buy" in report.event.message

    def test_a_sell_of_the_runs_own_shares_goes_through_once(self):
        eng, broker = real_engine()
        bought(eng, 10, 1000.0)
        ok = run(eng.execute(intent(action=OrderAction.SELL, qty=10, order_id="s1")))
        again = run(eng.execute(intent(action=OrderAction.SELL, qty=10, order_id="s2",
                                       reason="x")))
        assert ok.event.new_status == OrderStatus.COMMITTED_WAIT_MATCHING
        assert again.event.new_status == OrderStatus.REJECTED   # already offered

    def test_a_market_order_is_refused_because_nothing_bounds_its_cost(self):
        eng, broker = real_engine()
        i = intent(qty=1, price=100)
        i.order.price_type = PriceType.MKT
        report = run(eng.execute(i))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert "limit orders" in report.event.message

    @pytest.mark.parametrize("price", [float("nan"), float("inf"), 0.0, -1.0])
    def test_a_price_that_is_not_a_positive_finite_number_is_refused(self, price):
        """NaN made every comparison False, so it passed the cash check and
        left a NaN reservation that let every later buy pass too."""
        eng, broker = real_engine()
        report = run(eng.execute(intent(qty=1, price=price)))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert eng._open == {}

    def test_a_simulated_account_is_checked_the_same_way(self):
        """The account holds 2330, but none of it is the bot's."""
        broker = FakeBroker()
        report = run(engine(broker).execute(intent(action=OrderAction.SELL, qty=2)))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []

    def test_assigned_shares_can_be_sold(self):
        broker = FakeBroker()
        eng = engine(broker, holdings={"Bot_A": {"2330": (2, 100.0)}})
        report = run(eng.execute(intent(action=OrderAction.SELL, qty=2)))
        assert report.event.new_status == OrderStatus.FILLED


class TestCancelReconciliation:
    def test_a_cancelled_orders_reservation_holds_until_its_fills_are_booked(self):
        """Other bots trade while the listing is read; the cancelled order's
        budget must still count against them until its fills are booked."""
        eng, broker = real_engine(budget=10_000.0)
        run(eng.execute(intent(qty=50, price=100, order_id="a1")))
        seen = []

        def list_orders():
            # The moment another bot could act: before booking.
            seen.append(("a1" in eng._open, eng.accounts.cash()))
            return [SimpleNamespace(id="a1", status="CANCELLED",
                                    filled_quantity=45, filled_value=4455.0)]
        broker.list_orders = list_orders
        [report] = run(eng.cancel_open_orders(T1))
        assert seen == [(True, 10_000.0)]           # still reserved during the read
        assert eng._open == {} and eng.accounts.held("2330") == 45
        assert report.balance == pytest.approx(10_000 - 4455 - CostModel().calc_commission(4455))
        assert report.position.quantity == 45      # built after booking

    def test_an_unreadable_listing_keeps_the_orders_tracked(self):
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="a1")))
        broker.list_orders = lambda: (_ for _ in ()).throw(ConnectionError("down"))
        assert run(eng.cancel_open_orders(T1)) == []
        assert "a1" in eng._open                  # settled by the next refresh

    def test_a_cancelled_order_missing_from_the_listing_is_not_settled(self):
        """A failed listing request reads as []: that is not a zero fill."""
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="a1")))
        broker.list_orders = lambda: []
        assert run(eng.cancel_open_orders(T1)) == []
        assert "a1" in eng._open
        broker.list_orders = lambda: [SimpleNamespace(id="a1", status="CANCELLED",
                                                      filled_quantity=4, filled_value=400.0)]
        run(eng.poll_open_orders(T1))
        assert eng.accounts.held("2330") == 4 and eng._open == {}

    def test_a_part_fill_stays_in_the_gates_exposure(self):
        """Released in full, the same bot could buy again past its allocation."""
        g = gate(max_notional_per_bot=5000)
        eng, broker = real_engine()
        eng.gate = g
        run(eng.execute(intent(qty=40, price=100, order_id="a1")))
        broker.trades = [SimpleNamespace(id="a1", status="CANCELLED",
                                         filled_quantity=30, filled_value=3000.0)]
        run(eng.poll_open_orders(T1))
        assert g.exposure("Bot_A") == pytest.approx(3000.0)
        again = run(eng.execute(intent(qty=40, price=100, order_id="a2", reason="x")))
        assert again.event.new_status == OrderStatus.REJECTED


class TestLatePlacement:
    def test_a_placement_back_after_its_bot_stopped_is_cancelled_on_arrival(self):
        import threading
        release = threading.Event()
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        slow = broker.place_order

        def place(order):
            release.wait(2)
            return slow(order)
        broker.place_order = place
        eng = engine(broker)

        async def scenario():
            task = asyncio.ensure_future(eng.execute(intent(order_id="late")))
            await asyncio.sleep(0.05)
            eng.fence("Bot_A")
            assert await eng.drain("Bot_A", timeout=0.1) is False
            assert eng.open_order_ids("Bot_A") == ["late"]     # reported unresolved
            release.set()
            await task
        run(scenario())
        assert broker.cancelled == ["late"] and eng._open == {}


class TestOrderIds:
    def test_an_order_id_is_placed_once(self):
        """Tracking, bookings and reservations are keyed by it."""
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = engine(broker)
        run(eng.execute(intent(order_id="dup")))
        again = run(eng.execute(intent(order_id="dup", reason="x")))
        assert again.event.new_status == OrderStatus.REJECTED
        assert "already used" in again.event.message and len(broker.placed) == 1

    def test_an_id_refused_by_the_gate_can_be_sent_again(self):
        broker = FakeBroker()
        eng = engine(broker, gate=gate(max_orders_per_bar=0))
        run(eng.execute(intent(order_id="r1")))
        eng.gate = gate()
        assert run(eng.execute(intent(order_id="r1"))).event.new_status == OrderStatus.FILLED


class TestFencing:
    def test_a_fenced_bot_is_refused_without_a_broker_call(self):
        broker = FakeBroker()
        eng = engine(broker)
        eng.fence("Bot_A")
        report = run(eng.execute(intent()))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert run(eng.execute(intent(bot="Bot_B"))).event.new_status == OrderStatus.FILLED

    def test_a_closed_engine_refuses_everyone(self):
        eng = engine(FakeBroker())
        eng.fence()
        assert "stopping" in run(eng.execute(intent(bot="Bot_B"))).event.message

    def test_drain_waits_for_a_placement_under_way(self):
        import threading
        release = threading.Event()
        broker = FakeBroker()
        slow = broker.place_order

        def place(order):
            release.wait(2)
            return slow(order)
        broker.place_order = place
        eng = engine(broker)

        async def scenario():
            task = asyncio.ensure_future(eng.execute(intent()))
            await asyncio.sleep(0.05)
            assert await eng.drain(timeout=0.1) is False
            release.set()
            assert await eng.drain(timeout=2) is True
            await task
        run(scenario())
        assert len(broker.placed) == 1


class TestUnreadableAccount:
    def test_a_report_needs_no_account_read(self):
        """The numbers are the SubAccount's, so an unreadable account changes nothing."""
        broker = FakeBroker()
        broker.get_account_state = lambda: (_ for _ in ()).throw(ConnectionError("down"))
        report = run(engine(broker).execute(intent()))
        assert report.event.new_status == OrderStatus.FILLED
        assert report.balance == BUDGET - 220 and report.position.quantity == 2

    def test_a_cancel_pass_goes_on_when_the_account_is_unreadable(self):
        """It used to stop after the first cancel, leaving the rest live."""
        eng, broker = resting_engine("o1", "o2")
        broker.get_account_state = lambda: (_ for _ in ()).throw(ConnectionError("down"))
        reports = run(eng.cancel_open_orders(T1))
        assert broker.cancelled == ["o1", "o2"] and eng._open == {}
        assert [r.balance for r in reports] == [BUDGET, BUDGET]

    def test_the_bot_keeps_its_ledger_when_a_report_has_no_account_data(self):
        from cjtrade.apps.CJTrade.bot_runner import LocalLedgerMirror
        from cjtrade.apps.CJTrade.protocol import OrderReport
        ledger = LocalLedgerMirror(800.0)
        ledger.positions["2330"] = Position("2330", 2, 100.0, 100.0, 200.0)
        event = engine(FakeBroker())._event(intent().order, OrderStatus.PLACED, execution.NOTHING, "x")
        ledger.apply(OrderReport(bot_id="Bot_A", event=event, balance=None))
        assert ledger.balance == 800.0 and ledger.positions["2330"].quantity == 2


class TestUncertainPlacement:
    def lost(self, g=None):
        eng = engine(FakeBroker(ConnectionError("broker down")), gate=g)
        order_intent = intent(order_id="u1")
        report = run(eng.execute(order_intent))
        eng.client.status = OrderStatus.FILLED
        return eng, eng.client, report

    def test_the_bot_is_told_it_is_still_pending(self):
        """PLACED is resting, so the bot keeps the symbol held. UNKNOWN would
        free it to send a second order while the first may be live."""
        from cjtrade.apps.CJTrade import protocol
        _, _, report = self.lost()
        assert report.event.new_status == OrderStatus.PLACED
        assert protocol.is_resting(report.event.new_status)

    def test_an_unidentified_listing_does_not_release_it(self):
        eng, broker, _ = self.lost()
        broker.trades = [trade("N/A", "COMMITTED_WAIT_MATCHING")]
        for _ in range(execution.UNLISTED_POLLS + 1):
            run(eng.poll_open_orders(T1))
        assert "u1" in eng._open

    def test_it_is_released_only_after_several_listings_omit_it(self):
        g = gate()
        eng, broker, _ = self.lost(g)
        broker.trades = [trade("other", "COMMITTED_WAIT_MATCHING")]
        for _ in range(execution.UNLISTED_POLLS - 1):
            assert run(eng.poll_open_orders(T1)) == []
        [report] = run(eng.poll_open_orders(T1))
        assert report.event.new_status == OrderStatus.UNKNOWN and eng._open == {}
        assert g.exposures == {"Bot_A": 0.0}       # it was never placed

    def test_a_listing_that_shows_it_settles_it(self):
        eng, broker, _ = self.lost()
        broker.trades = [trade("u1", "FILLED")]
        [report] = run(eng.poll_open_orders(T1))
        assert report.event.new_status == OrderStatus.FILLED and eng._open == {}


class TestAsStatus:
    @pytest.mark.parametrize("raw,status", [("FILLED", OrderStatus.FILLED),
                                            ("CANCELLED", OrderStatus.CANCELLED),
                                            ("Filled", OrderStatus.UNKNOWN),
                                            ("", OrderStatus.UNKNOWN)])
    def test_a_wire_status_is_widened_to_unknown_rather_than_guessed(self, raw, status):
        assert execution._as_status(raw) is status


class TestThreads:
    """Broker calls run in worker threads; the ledger changes on the event loop."""

    class _ThreadRecordingBroker(FakeBroker):
        def __init__(self, status=OrderStatus.FILLED):
            super().__init__(status)
            self.threads = {}

        def _note(self, name):
            import threading
            self.threads.setdefault(name, set()).add(threading.get_ident())

        def place_order(self, order):
            self._note("place_order")
            return super().place_order(order)

        def get_account_state(self):
            self._note("get_account_state")
            return super().get_account_state()

        def list_orders(self):
            self._note("list_orders")
            return super().list_orders()

    def test_broker_calls_never_block_the_event_loop(self):
        import threading
        broker = self._ThreadRecordingBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = engine(broker)

        async def scenario():
            loop_thread = threading.get_ident()
            await eng.execute(intent(order_id="r1"))
            broker.trades = [trade("r1", "FILLED")]
            await eng.poll_open_orders(T1)
            return loop_thread
        loop_thread = run(scenario())

        assert set(broker.threads) == {"place_order", "list_orders"}
        assert all(loop_thread not in ids for ids in broker.threads.values())

    def test_an_order_is_tracked_on_the_event_loop_thread(self, monkeypatch):
        import threading
        eng = engine(FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING))
        seen = []
        real_book = eng._book
        monkeypatch.setattr(eng, "_book", lambda *a: (seen.append(threading.get_ident()),
                                                     real_book(*a)))

        async def scenario():
            await eng.execute(intent(order_id="r1"))
            return threading.get_ident()
        loop_thread = run(scenario())

        assert "r1" in eng._open
        assert seen == [loop_thread]


class TestParentOrders:
    """A bot order one exchange order cannot carry goes out as children."""

    @staticmethod
    def sell(qty=1200, order_id="p1"):
        it = intent(action=OrderAction.SELL, qty=qty, price=100.0, order_id=order_id)
        it.order.order_lot = OrderLot.IntraDayOdd        # the bot's placeholder
        return it

    @staticmethod
    def holding(broker, qty=1200, g=None):
        return engine(broker, gate=g, holdings={"Bot_A": {"2330": (qty, 90.0)}})

    def test_a_sell_of_1200_goes_out_as_a_board_lot_and_200_odd_shares(self):
        broker = FakeBroker(OrderStatus.FILLED)
        report = run(self.holding(broker).execute(self.sell()))
        assert [(o.quantity, o.order_lot, o.parent_id) for o in broker.placed] == \
            [(1000, OrderLot.Common, "p1"), (200, OrderLot.IntraDayOdd, "p1")]
        ev = report.event
        assert (ev.order_id, ev.new_status, ev.filled_quantity, ev.filled_price) == \
            ("p1", OrderStatus.FILLED, 1200, 100.0)

    def test_a_refused_child_leaves_its_sibling_and_the_parent_says_why(self):
        broker = FakeBroker(OrderStatus.FILLED)
        placed = broker.place_order

        def place(order):
            if order.order_lot == OrderLot.Common:
                broker.placed.append(order)
                return result(OrderStatus.REJECTED, linked=order.id, message="over the limit")
            return placed(order)
        broker.place_order = place
        ev = run(self.holding(broker).execute(self.sell())).event
        assert (ev.new_status, ev.filled_quantity) == (OrderStatus.CANCELLED, 200)
        assert "1000 refused: over the limit" in ev.message

    def test_the_bot_hears_the_parent_once_its_last_child_resolves(self):
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = self.holding(broker)
        first = run(eng.execute(self.sell())).event
        board, odd = (o.id for o in broker.placed)
        broker.trades = [SimpleNamespace(id=board, status="FILLED", filled_quantity=1000,
                                         filled_value=100_000.0),
                         SimpleNamespace(id=odd, status="COMMITTED_WAIT_MATCHING")]
        (partial,) = run(eng.poll_open_orders(T1))
        broker.trades[1] = SimpleNamespace(id=odd, status="FILLED", filled_quantity=200,
                                           filled_value=20_000.0)
        (done,) = run(eng.poll_open_orders(T1))
        assert [(e.order_id, e.new_status, e.filled_quantity)
                for e in (first, partial.event, done.event)] == [
            ("p1", OrderStatus.COMMITTED_WAIT_MATCHING, 0),
            ("p1", OrderStatus.PARTIAL, 1000),
            ("p1", OrderStatus.FILLED, 1200)]

    def test_cancelling_open_orders_cancels_every_child(self):
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = self.holding(broker)
        run(eng.execute(self.sell()))
        (report,) = run(eng.cancel_open_orders(T1))
        assert sorted(broker.cancelled) == sorted(o.id for o in broker.placed)
        assert (report.event.order_id, report.event.new_status) == ("p1", OrderStatus.CANCELLED)

    def test_a_split_order_counts_once_against_the_per_bar_limit(self):
        g = gate(max_orders_per_bar=1)
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        run(self.holding(broker, g=g).execute(self.sell()))
        assert len(broker.placed) == 2
        assert g.check("Bot_A", "2330", "SELL", 1, 100.0) == "Bot_A already sent 1 order(s) this bar"

    def test_a_buy_that_splits_must_afford_every_child_s_commission(self):
        # 1,001 @ 10 is 10,030 as one order, 10,050 as 1,000 + 1: NT$20 minimum each.
        broker = FakeBroker(OrderStatus.FILLED)
        it = intent(qty=1001, price=10.0)
        ev = run(engine(broker, budget=10_040.0).execute(it)).event
        assert ev.new_status == OrderStatus.REJECTED
        assert "needs 10,050" in ev.message
        assert broker.placed == []

    def test_a_bot_stopped_while_a_child_is_out_sends_no_further_child(self):
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = self.holding(broker)
        placed = broker.place_order
        def place(order):
            eng.fence("Bot_A")              # the operator stops the bot meanwhile
            return placed(order)
        broker.place_order = place
        ev = run(eng.execute(self.sell())).event
        assert [o.quantity for o in broker.placed] == [1000]
        assert broker.cancelled == [broker.placed[0].id]
        assert "200 not sent: Bot_A was stopped" in ev.message
        assert eng.accounts.of("Bot_A")._resting == {}
