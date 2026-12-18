"""ExecutionEngine places, tracks, resolves and cancels the bots' orders.

The broker is a fake account client; the risk gate is the real one.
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
        return self.trades

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        answer = self.cancel_answer.get(order_id, result(OrderStatus.CANCELLED))
        if isinstance(answer, Exception):
            raise answer
        return answer


def trade(order_id, status):
    return SimpleNamespace(id=order_id, status=status)


def gate(**kw):
    return RiskGate(RiskLimits(**kw), initial_equity=1e6)


def run(coro):
    return asyncio.run(coro)


class TestPaperExecution:
    def test_a_buy_fills_at_its_price_and_opens_a_position(self):
        eng = execution.ExecutionEngine(None, initial_balance=1000)
        report = run(eng.execute(intent(qty=3, price=100)))
        ev = report.event
        assert (ev.new_status, ev.filled_quantity, ev.filled_price, ev.filled_value,
                ev.message, ev.timestamp) == \
            (OrderStatus.FILLED, 3, 100, 300, "signal", T0)
        assert report.balance == 700
        assert (report.position.quantity, report.position.avg_cost,
                report.position.market_value) == (3, 100, 300)

    def test_a_second_buy_averages_the_cost_and_marks_to_the_new_price(self):
        eng = execution.ExecutionEngine(None, initial_balance=1000)
        run(eng.execute(intent(qty=2, price=100)))
        pos = run(eng.execute(intent(qty=2, price=110))).position
        assert (pos.quantity, pos.avg_cost, pos.unrealized_pnl) == (4, 105, 20)

    def test_each_bot_has_its_own_ledger(self):
        eng = execution.ExecutionEngine(None, initial_balance=1000)
        run(eng.execute(intent(qty=5, price=100, bot="Bot_A")))
        assert run(eng.execute(intent(qty=1, price=100, bot="Bot_B"))).balance == 900

    def test_a_buy_the_balance_cannot_cover_is_rejected_unfilled(self):
        eng = execution.ExecutionEngine(None, initial_balance=100)
        ev = run(eng.execute(intent(qty=2, price=100))).event
        assert (ev.new_status, ev.filled_quantity, ev.filled_price, ev.message) == \
            (OrderStatus.REJECTED, 0, None, "insufficient balance")

    def test_a_buy_of_no_shares_is_rejected_as_invalid(self):
        eng = execution.ExecutionEngine(None)
        assert run(eng.execute(intent(qty=0))).event.message == "invalid qty"

    def test_selling_what_is_not_held_is_rejected(self):
        eng = execution.ExecutionEngine(None, initial_balance=1000)
        run(eng.execute(intent(qty=1)))
        ev = run(eng.execute(intent(OrderAction.SELL, qty=2))).event
        assert (ev.new_status, ev.message) == (OrderStatus.REJECTED,
                                               "no/insufficient position")

    def test_selling_everything_returns_the_cash_and_clears_the_cost(self):
        eng = execution.ExecutionEngine(None, initial_balance=1000)
        run(eng.execute(intent(qty=2, price=100)))
        report = run(eng.execute(intent(OrderAction.SELL, qty=2, price=120)))
        assert report.balance == 1040
        assert (report.position.quantity, report.position.avg_cost,
                report.position.market_value) == (0, 0.0, 0)

    def test_an_action_that_is_neither_buy_nor_sell_is_rejected(self):
        eng = execution.ExecutionEngine(None)
        ev = run(eng.execute(intent(OrderAction.CANCEL))).event
        assert ev.new_status == OrderStatus.REJECTED
        assert ev.message.startswith("unsupported action")

    def test_a_gate_refusal_is_a_rejection_from_the_bots_point_of_view(self):
        g = gate()
        g.halt("kill switch")
        eng = execution.ExecutionEngine(None, initial_balance=1000, gate=g)
        report = run(eng.execute(intent()))
        assert (report.event.new_status, report.event.message, report.balance) == \
            (OrderStatus.REJECTED, "trading halted: kill switch", 1000)


class TestBrokerExecution:
    def test_a_filled_order_reports_the_whole_quantity_and_the_brokers_account(self):
        broker = FakeBroker(OrderStatus.FILLED)
        eng = execution.ExecutionEngine(broker)
        report = run(eng.execute(intent(qty=2)))
        assert (report.event.new_status, report.event.filled_quantity) == \
            (OrderStatus.FILLED, 2)
        assert report.balance == 900 and report.position.symbol == "2330"
        assert eng._open == {}

    def test_the_bots_order_id_is_the_one_placed(self):
        broker = FakeBroker()
        it = intent(order_id="bot-order-1")
        run(execution.ExecutionEngine(broker).execute(it))
        assert broker.placed[0].id == "bot-order-1"

    def test_a_resting_order_is_remembered_and_reported_unfilled(self):
        broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
        eng = execution.ExecutionEngine(broker)
        it = intent(order_id="o1")
        report = run(eng.execute(it))
        assert report.event.filled_quantity == 0 and report.event.filled_price is None
        assert eng._open == {"o1": ("Bot_A", it.order)}

    def test_a_partial_fill_is_reported_as_nothing_filled_yet(self):
        report = run(execution.ExecutionEngine(FakeBroker(OrderStatus.PARTIAL))
                     .execute(intent(qty=5)))
        assert report.event.filled_quantity == 0

    def test_a_position_in_a_symbol_the_account_does_not_hold_is_none(self):
        report = run(execution.ExecutionEngine(FakeBroker()).execute(intent(symbol="0050")))
        assert report.position is None

    def test_a_server_refusal_on_placement_is_a_rejection_carrying_the_error(self):
        eng = execution.ExecutionEngine(FakeBroker(ValueError("Place order failed: no")))
        ev = run(eng.execute(intent())).event
        assert (ev.new_status, ev.message) == (OrderStatus.REJECTED, "Place order failed: no")
        assert eng._open == {}

    def test_a_lost_answer_on_placement_is_unknown_and_stays_tracked(self):
        """The server may have placed it. Calling it REJECTED dropped it from
        the orders a refresh reconciles and a stop cancels, and released its
        budget while it could still fill."""
        g = gate()
        eng = execution.ExecutionEngine(FakeBroker(ConnectionError("broker down")), gate=g)
        order_intent = intent()
        ev = run(eng.execute(order_intent)).event
        assert ev.new_status == OrderStatus.PLACED and "still tracked" in ev.message
        assert order_intent.order.id in eng._open
        assert g.exposure(order_intent.bot_id) > 0

    def test_a_gate_refusal_never_reaches_the_broker(self):
        broker = FakeBroker()
        eng = execution.ExecutionEngine(broker, gate=gate(max_orders_per_bar=0))
        report = run(eng.execute(intent()))
        assert broker.placed == []
        assert report.event.new_status == OrderStatus.REJECTED
        assert report.balance == 900

    def test_a_resting_buy_counts_against_the_bots_allocation(self):
        g = gate()
        eng = execution.ExecutionEngine(FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING), gate=g)
        run(eng.execute(intent(qty=2, price=100)))
        assert g.exposures == {"Bot_A": 200}

    def test_a_filled_buy_moves_into_the_bots_held_cost(self):
        g = gate()
        run(execution.ExecutionEngine(FakeBroker(OrderStatus.FILLED), gate=g)
            .execute(intent(qty=2, price=100, order_id="o1")))
        assert g.exposures == {"Bot_A": 200} and g._resting == {}

    def test_an_order_the_broker_rejected_is_not_recorded_by_the_gate(self):
        g = gate()
        run(execution.ExecutionEngine(FakeBroker(OrderStatus.REJECTED), gate=g)
            .execute(intent()))
        assert g.exposures == {}


def resting_engine(*order_ids, bot="Bot_A", g=None):
    broker = FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
    eng = execution.ExecutionEngine(broker, gate=g)
    for oid in order_ids:
        b, _, rest = oid.partition(":")
        run(eng.execute(intent(order_id=rest or b, bot=b if rest else bot)))
    return eng, broker


class TestPollOpenOrders:
    def test_nothing_is_asked_when_nothing_is_resting(self):
        eng, broker = resting_engine()
        assert run(eng.poll_open_orders(T1)) == [] and broker.listings == 0

    def test_the_paper_path_has_nothing_to_poll(self):
        assert run(execution.ExecutionEngine(None).poll_open_orders(T1)) == []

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

    def test_the_paper_path_has_nothing_to_cancel(self):
        assert run(execution.ExecutionEngine(None).cancel_open_orders(T1)) == []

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


class TestRunBasis:
    """What a run counts as its own: all of a simulated account, and in a real
    one only what its own executions did to its budget."""

    def test_without_scoping_the_account_is_the_run(self):
        basis = execution.RunBasis(1000)
        state = account(900.0, Position("2330", 2, 100.0, 100.0, 200.0))
        assert basis.cash(state) == 900.0
        assert basis.positions(state) == state.positions
        assert basis.equity(state) == 1100.0

    def test_a_real_run_starts_at_its_budget_whatever_the_account_holds(self):
        basis = execution.RunBasis(1000, scoped=True)
        state = account(50_000.0, Position("2330", 100, 90.0, 100.0, 10_000.0))
        assert (basis.cash(state), basis.positions(state), basis.equity(state)) == \
            (1000, [], 1000)

    def test_only_the_runs_executions_move_it(self):
        """The account's cash lags its trades by two days (T+2) and moves with
        anything else done on it; neither is the run's."""
        basis = execution.RunBasis(10_000, scoped=True)
        basis.record_execution("BUY", "2330", 10, 1000.0)
        state = account(50_000.0, Position("2330", 110, 95.0, 105.0, 11_550.0))
        [mine] = basis.positions(state)
        assert (mine.quantity, mine.current_price, mine.market_value) == (10, 105.0, 1050.0)
        assert basis.cash(state) == pytest.approx(10_000 - 1000 - 20)     # min commission
        assert basis.equity(state) == pytest.approx(10_000 - 1000 - 20 + 1050)

    def test_a_sell_books_its_proceeds_less_fees_and_tax(self):
        basis = execution.RunBasis(10_000, scoped=True)
        basis.record_execution("BUY", "2330", 10, 1000.0)
        basis.record_execution("SELL", "2330", 10, 1100.0)
        state = account(50_000.0)
        assert basis.positions(state) == []
        assert basis.cash(state) == pytest.approx(10_000 - 1020 + 1100 - 20 - 3.3)
        assert [f["quantity"] for f in basis.fills] == [10, -10]

    def test_a_loss_on_the_runs_shares_shows_in_its_equity(self):
        basis = execution.RunBasis(10_000, scoped=True)
        basis.record_execution("BUY", "2330", 10, 1000.0)
        assert basis.equity(account(0.0, Position("2330", 10, 100.0, 70.0, 700.0))) == \
            pytest.approx(10_000 - 1020 + 700)

    def test_the_bots_are_told_the_runs_cash_and_shares(self):
        broker = FakeBroker()
        broker.state = account(50_000.0, Position("2330", 102, 90.2, 100.0, 10_200.0))
        basis = execution.RunBasis(1000, scoped=True)
        eng = execution.ExecutionEngine(broker, initial_balance=1000, basis=basis)
        report = run(eng.execute(intent(qty=2, price=100)))
        assert report.balance == pytest.approx(1000 - 200 - 20)
        assert report.position.quantity == 2

    def test_the_saved_result_is_on_the_same_basis(self):
        """No trades on a 5,000 account with 1,000 for the run is a flat run,
        not a 4,000 profit. Its fills are the server's, for this session."""
        basis = execution.RunBasis(1000, scoped=True)
        rec = recorder.RunRecorder("s1", initial_balance=1000, basis=basis)
        asked = []
        client = SimpleNamespace(
            control_plane=SimpleNamespace(get_backtest_state=lambda session_id:
                                          asked.append(session_id) or {"fill_history": []}),
            get_account_state=lambda: account(5000.0))
        result = rec.build_result(client)
        assert (result.initial_balance, result.final_balance, result.final_equity) == \
            (1000, 1000, 1000)
        assert asked == ["s1"]


def real_engine(broker=None, budget=10_000.0):
    broker = broker or FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING)
    broker.state = account(1_000_000.0)
    return execution.ExecutionEngine(broker, initial_balance=budget,
                                  basis=execution.RunBasis(budget, scoped=True)), broker


class TestRealExecutions:
    """A real run books what executed, at the price it executed."""

    def test_an_immediate_fill_is_booked_at_its_deal_price_not_the_limit(self):
        eng, broker = real_engine(FakeBroker(OrderStatus.FILLED))
        broker.place_order = lambda order: OrderResult(
            status=OrderStatus.FILLED, message="", linked_order=order.id,
            metadata={"deals": [{"price": 95.0, "quantity": 10}]})
        run(eng.execute(intent(qty=10, price=100)))
        assert eng.basis.held("2330") == 10
        assert eng.basis.ledger_cash == pytest.approx(10_000 - 950 - 20)

    def test_a_partial_fill_then_cancel_still_books_the_partial(self):
        """It used to book nothing: PARTIAL was skipped, CANCELLED dropped."""
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="PARTIAL",
                                         filled_quantity=8, filled_value=792.0)]
        run(eng.poll_open_orders(T1))
        assert eng.basis.held("2330") == 8
        broker.trades = [SimpleNamespace(id="o1", status="CANCELLED",
                                         filled_quantity=8, filled_value=792.0)]
        run(eng.poll_open_orders(T1))
        assert eng.basis.held("2330") == 8 and eng._open == {}
        assert [f["quantity"] for f in eng.basis.fills] == [8]      # booked once

    def test_an_execution_reported_without_a_value_is_booked_at_the_order_price(self):
        """Yuanta reports how much executed but not at what price. Booked at
        0 it would have been free shares."""
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="FILLED",
                                         filled_quantity=10, filled_value=0.0)]
        run(eng.poll_open_orders(T1))
        assert eng.basis.ledger_cash == pytest.approx(10_000 - 1000 - 20)

    def test_a_cancel_books_what_had_filled_from_the_next_listing(self):
        eng, broker = real_engine()
        run(eng.execute(intent(qty=10, price=100, order_id="o1")))
        broker.trades = [SimpleNamespace(id="o1", status="CANCELLED",
                                         filled_quantity=3, filled_value=297.0)]
        run(eng.cancel_open_orders(T1))
        assert eng.basis.held("2330") == 3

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
        assert "held before the run" in report.event.message

    def test_a_sell_of_the_runs_own_shares_goes_through_once(self):
        eng, broker = real_engine()
        eng.basis.record_execution("BUY", "2330", 10, 1000.0)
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

    def test_simulated_runs_are_not_checked_here(self):
        eng = execution.ExecutionEngine(FakeBroker(), initial_balance=100)
        report = run(eng.execute(intent(action=OrderAction.SELL, qty=10)))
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
            seen.append(("a1" in eng._open, eng.basis.ledger_cash))
            return [SimpleNamespace(id="a1", status="CANCELLED",
                                    filled_quantity=45, filled_value=4455.0)]
        broker.list_orders = list_orders
        [report] = run(eng.cancel_open_orders(T1))
        assert seen == [(True, 10_000.0)]           # still reserved during the read
        assert eng._open == {} and eng.basis.held("2330") == 45
        assert report.balance == pytest.approx(10_000 - 4455 - eng.basis._costs.calc_commission(4455))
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
        assert eng.basis.held("2330") == 4 and eng._open == {}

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
        eng = execution.ExecutionEngine(broker)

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
        eng = execution.ExecutionEngine(broker)
        run(eng.execute(intent(order_id="dup")))
        again = run(eng.execute(intent(order_id="dup", reason="x")))
        assert again.event.new_status == OrderStatus.REJECTED
        assert "already used" in again.event.message and len(broker.placed) == 1

    def test_an_id_refused_by_the_gate_can_be_sent_again(self):
        broker = FakeBroker()
        eng = execution.ExecutionEngine(broker, gate=gate(max_orders_per_bar=0))
        run(eng.execute(intent(order_id="r1")))
        eng.gate = gate()
        assert run(eng.execute(intent(order_id="r1"))).event.new_status == OrderStatus.FILLED


class TestFencing:
    def test_a_fenced_bot_is_refused_without_a_broker_call(self):
        broker = FakeBroker()
        eng = execution.ExecutionEngine(broker)
        eng.fence("Bot_A")
        report = run(eng.execute(intent()))
        assert report.event.new_status == OrderStatus.REJECTED and broker.placed == []
        assert run(eng.execute(intent(bot="Bot_B"))).event.new_status == OrderStatus.FILLED

    def test_a_closed_engine_refuses_everyone(self):
        eng = execution.ExecutionEngine(FakeBroker())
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
        eng = execution.ExecutionEngine(broker)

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
    def test_a_report_without_an_account_read_carries_no_account_data(self):
        broker = FakeBroker()
        broker.get_account_state = lambda: (_ for _ in ()).throw(ConnectionError("down"))
        report = run(execution.ExecutionEngine(broker).execute(intent()))
        assert report.event.new_status == OrderStatus.FILLED
        assert report.balance is None and report.position is None

    def test_a_cancel_pass_goes_on_when_the_account_is_unreadable(self):
        """It used to stop after the first cancel, leaving the rest live."""
        eng, broker = resting_engine("o1", "o2")
        broker.get_account_state = lambda: (_ for _ in ()).throw(ConnectionError("down"))
        reports = run(eng.cancel_open_orders(T1))
        assert broker.cancelled == ["o1", "o2"] and eng._open == {}
        assert [r.balance for r in reports] == [None, None]

    def test_the_bot_keeps_its_ledger_when_a_report_has_no_account_data(self):
        from cjtrade.apps.CJTrade.bot_runner import LocalLedgerMirror
        from cjtrade.apps.CJTrade.protocol import OrderReport
        ledger = LocalLedgerMirror(800.0)
        ledger.positions["2330"] = Position("2330", 2, 100.0, 100.0, 200.0)
        event = execution.ExecutionEngine(None)._event(intent().order, OrderStatus.PLACED, 0, "x")
        ledger.apply(OrderReport(bot_id="Bot_A", event=event, balance=None))
        assert ledger.balance == 800.0 and ledger.positions["2330"].quantity == 2


class TestUncertainPlacement:
    def lost(self, g=None):
        eng = execution.ExecutionEngine(FakeBroker(ConnectionError("broker down")), gate=g)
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
        eng = execution.ExecutionEngine(broker)

        async def scenario():
            loop_thread = threading.get_ident()
            await eng.execute(intent(order_id="r1"))
            broker.trades = [trade("r1", "FILLED")]
            await eng.poll_open_orders(T1)
            return loop_thread
        loop_thread = run(scenario())

        assert set(broker.threads) == {"place_order", "get_account_state", "list_orders"}
        assert all(loop_thread not in ids for ids in broker.threads.values())

    def test_an_order_is_tracked_on_the_event_loop_thread(self, monkeypatch):
        import threading
        eng = execution.ExecutionEngine(FakeBroker(OrderStatus.COMMITTED_WAIT_MATCHING))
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
