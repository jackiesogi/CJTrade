"""Resuming an account snapshot keeps what the snapshot holds."""
import json
from datetime import datetime

from cjtrade.apps.ArenaX.base_backend import ArenaX_AccountState
from cjtrade.apps.ArenaX.base_backend import ArenaX_BackendBase
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product


def _bare_backend() -> ArenaX_BackendBase:
    b = ArenaX_BackendBase.__new__(ArenaX_BackendBase)
    b.account_state = ArenaX_AccountState()
    b.skip_data_preload = True
    return b


class TestResumingASnapshot:
    def test_cancelled_orders_from_a_replay_survive_the_resume(self, tmp_path):
        source = _bare_backend()
        o = Order(product=Product(symbol="2330"), action=OrderAction.BUY, price=500.0,
                  quantity=2, price_type=PriceType.LMT, order_type=OrderType.ROD,
                  order_lot=OrderLot.IntraDayOdd, created_at=datetime(2025, 4, 14, 9, 5))
        source.account_state.orders_cancelled.append(o)
        source.account_state.all_order_status[o.id] = OrderStatus.CANCELLED
        path = tmp_path / "state.json"
        path.write_text(json.dumps(source._serialize_state_to_json()))

        resumed = _bare_backend()
        resumed._load_state_from(str(path))

        assert [c.id for c in resumed.account_state.orders_cancelled] == [o.id]

    def test_a_resumed_resting_order_keeps_its_bot_and_match_cursor(self, tmp_path):
        source = _bare_backend()
        o = Order(product=Product(symbol="2330"), action=OrderAction.BUY, price=500.0,
                  quantity=2, price_type=PriceType.LMT, order_type=OrderType.GTC,
                  order_lot=OrderLot.IntraDayOdd, created_at=datetime(2025, 4, 14, 9, 5),
                  opt_field={"bot_id": "b1", "session_id": "s1"})
        source.account_state.orders_committed.append(o)
        source.account_state.all_order_status[o.id] = OrderStatus.COMMITTED_WAIT_MATCHING
        source.account_state.match_cursor[o.id] = datetime(2025, 4, 14, 13, 30)
        path = tmp_path / "state.json"
        path.write_text(json.dumps(source._serialize_state_to_json()))

        resumed = _bare_backend()
        resumed._load_state_from(str(path))

        assert resumed.account_state.orders_committed == [o]
        assert resumed.account_state.match_cursor == {o.id: datetime(2025, 4, 14, 13, 30)}
