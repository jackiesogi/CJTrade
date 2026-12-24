"""What a bot process starts from: its SubAccount's cash and assigned shares, its open orders, and its fills."""
from datetime import datetime

from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.bot_runner import InFlight
from cjtrade.apps.CJTrade.bot_runner import LocalLedgerMirror
from cjtrade.apps.CJTrade.bot_runner import new_fill
from cjtrade.apps.CJTrade.bot_runner import pending_of
from cjtrade.pkgs.models.event import EventType
from cjtrade.pkgs.models.event import OrderEvent
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderStatus

T0 = datetime(2026, 3, 2, 9, 1)


class TestHoldingsHandOver:

    def test_holdings_survive_the_environment_round_trip(self):
        text = protocol.encode_holdings({"2317": (1000, 180.5)})
        assert protocol.decode_holdings(text) == {"2317": (1000, 180.5)}

    def test_an_unset_variable_means_no_holdings(self):
        assert protocol.decode_holdings(None) == {}
        assert protocol.decode_holdings("") == {}


class TestLocalLedgerMirror:

    def test_assigned_shares_are_visible_before_any_report(self):
        ledger = LocalLedgerMirror(50_000.0, {"2317": (1000, 180.0)})
        [pos] = ledger.positions_list({"2317": 200.0})
        assert (pos["symbol"], pos["quantity"], pos["avg_cost"]) == ("2317", 1000, 180.0)
        assert ledger.equity({"2317": 200.0}) == 50_000.0 + 1000 * 200.0

    def test_no_holdings_starts_flat(self):
        ledger = LocalLedgerMirror(50_000.0)
        assert ledger.positions_list({}) == []
        assert ledger.equity({}) == 50_000.0


class TestPending:

    def test_each_symbol_reports_the_action_of_its_order_in_flight(self):
        inflight = {"2317": InFlight(order_id="a", bar_sent=3, action="SELL")}
        assert pending_of(inflight) == {"2317": "SELL"}

    def test_nothing_in_flight_is_nothing_pending(self):
        assert pending_of({}) == {}


class TestNewFill:
    """A report carries an order's executions so far; on_fill gets each new part once."""

    @staticmethod
    def report(status, qty, value, order_id="o1"):
        return OrderEvent(event_type=EventType.ORDER_STATUS_CHANGE, timestamp=T0,
                          order_id=order_id, symbol="2330", action=OrderAction.BUY,
                          quantity=10, price=100.0, old_status=OrderStatus.PLACED,
                          new_status=status, filled_quantity=qty,
                          filled_price=value / qty if qty else None,
                          filled_value=value if qty else None)

    def test_on_fill_gets_each_increment_once(self):
        notified = {}
        part = new_fill(self.report(OrderStatus.PARTIAL, 4, 400.0), notified)
        rest = new_fill(self.report(OrderStatus.FILLED, 10, 990.0), notified)
        assert (part.quantity, part.price) == (4, 100.0)
        assert (rest.quantity, rest.price) == (6, 98.33333333333333)
        assert new_fill(self.report(OrderStatus.FILLED, 10, 990.0), notified) is None

    def test_a_part_fill_whose_order_ended_cancelled_is_a_fill(self):
        fill = new_fill(self.report(OrderStatus.CANCELLED, 3, 297.0), {})
        assert (fill.quantity, fill.price) == (3, 99.0)

    def test_a_report_with_nothing_executed_is_no_fill(self):
        assert new_fill(self.report(OrderStatus.COMMITTED_WAIT_MATCHING, 0, 0.0), {}) is None
