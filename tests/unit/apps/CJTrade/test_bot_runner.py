"""What a bot process starts from: its SubAccount's cash and assigned shares, and its open orders."""
from cjtrade.apps.CJTrade import protocol
from cjtrade.apps.CJTrade.bot_runner import InFlight
from cjtrade.apps.CJTrade.bot_runner import LocalLedgerMirror
from cjtrade.apps.CJTrade.bot_runner import pending_of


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
