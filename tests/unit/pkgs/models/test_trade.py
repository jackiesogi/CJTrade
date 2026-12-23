"""TradeRecord, one leg of get_trade_history."""
from datetime import datetime

from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.trade import TradeRecord


class TestTradeRecord:
    def test_to_dict_is_json_ready(self):
        rec = TradeRecord(symbol="2330", action=OrderAction.BUY, quantity=2, price=500.0,
                          timestamp=datetime(2024, 1, 15, 9, 5), fee=20.0, ref="fill_1",
                          opt_field={"bot_id": "Bot_A"})
        assert rec.to_dict() == {
            "symbol": "2330", "action": "BUY", "quantity": 2, "price": 500.0,
            "timestamp": "2024-01-15T09:05:00", "fee": 20.0, "tax": 0.0,
            "ref": "fill_1", "opt_field": {"bot_id": "Bot_A"}}
