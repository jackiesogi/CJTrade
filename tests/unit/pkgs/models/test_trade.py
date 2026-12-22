"""Unit tests for the TradeRecord model (get_history's row type)."""
from datetime import datetime

from cjtrade.pkgs.models.order import OrderSource
from cjtrade.pkgs.models.trade import TradeRecord


class TestTradeRecord:
    def test_to_dict_serialises_timestamp_as_isoformat(self):
        rec = TradeRecord(symbol="2330", action="BUY", quantity=2, price=500.0,
                          timestamp=datetime(2024, 1, 15, 9, 5), fee=20.0,
                          source=OrderSource.BOT.value, ref="fill_1")
        d = rec.to_dict()
        assert d["timestamp"] == "2024-01-15T09:05:00"
        assert d["symbol"] == "2330" and d["quantity"] == 2
        assert d["source"] == "bot" and d["ref"] == "fill_1"

    def test_a_missing_timestamp_serialises_to_none(self):
        rec = TradeRecord(symbol="2454", action="BUY", quantity=3, price=900.0,
                          timestamp=None)
        assert rec.to_dict()["timestamp"] is None

    def test_defaults(self):
        rec = TradeRecord(symbol="2330", action="SELL", quantity=1, price=1.0,
                          timestamp=datetime(2024, 1, 1))
        assert rec.pnl is None
        assert rec.source == OrderSource.UNKNOWN.value
        assert rec.fee == 0.0 and rec.tax == 0.0 and rec.extra == {}
