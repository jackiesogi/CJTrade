"""Every place an order can be refused accepts exactly what the venue rules accept.

ArenaX, the three Taiwan broker adapters and the one-shot backtest each check
orders; they must agree with pkgs.venue on every case here, or a strategy
would trade in simulation what a real broker refuses.
"""
from datetime import datetime

import pytest
from cjtrade.apps.ArenaX.backtest_backend import ArenaX_Backend_Historical
from cjtrade.pkgs.analytics.backtest import engine as engine_module
from cjtrade.pkgs.analytics.backtest.engine import BacktestEngine
from cjtrade.pkgs.brokers.fubon import _internal_func as fubon
from cjtrade.pkgs.brokers.sinopac._internal_func import _to_sinopac_order
from cjtrade.pkgs.brokers.yuanta import _internal_func as yuanta
from cjtrade.pkgs.marketdata import DataStack
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.strategy.base_strategy import BaseStrategy
from cjtrade.pkgs.strategy.base_strategy import Signal
from cjtrade.pkgs.venue import rules_for

from tests.unit.apps.arenax.test_backend_orders import _Source
from tests.unit.apps.arenax.test_backend_orders import at
from tests.unit.apps.arenax.test_backend_orders import MON

BOARD, ODD = OrderLot.Common, OrderLot.IntraDayOdd
CORPUS = [
    (1, ODD, 1.0), (999, ODD, 1.0), (1000, ODD, 1.0), (1001, ODD, 1.0), (1500, ODD, 1.0),
    (1000, BOARD, 1.0), (1200, BOARD, 1.0), (1500, BOARD, 1.0), (2000, BOARD, 1.0),
    (499_000, BOARD, 1.0), (500_000, BOARD, 1.0),
    (0, ODD, 1.0), (10, ODD, 0.0), (10, ODD, -1.0),
]


def order(quantity, lot, price):
    return Order(product=Product("2330"), action=OrderAction.BUY, price=price, quantity=quantity,
                 price_type=PriceType.LMT, order_type=OrderType.ROD, order_lot=lot,
                 created_at=at(9, 30))


@pytest.fixture
def arenax(tmp_path):
    b = ArenaX_Backend_Historical(
        data=DataStack.around(_Source(), str(tmp_path / "price.db")), start_date=MON,
        state_dir=str(tmp_path / "states"), num_days_preload=3, initial_balance=10_000_000.0)
    assert b.login()
    b.market.set_market_time(at(9, 30))
    return b


def sinopac(o):
    try:
        _to_sinopac_order(None, o)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("quantity, lot, price", CORPUS)
def test_every_backend_accepts_exactly_what_the_venue_accepts(arenax, quantity, lot, price):
    o = order(quantity, lot, price)
    expected = rules_for(o.product).validate(o) is None
    accepted = {
        "ArenaX": arenax.place_order(order(quantity, lot, price)).status != OrderStatus.REJECTED,
        "Sinopac": sinopac(o),
        "Yuanta": yuanta.validate_order(o) is None,
        "Fubon": fubon.validate_order(o) is None,
    }
    assert {name: ok for name, ok in accepted.items() if ok != expected} == {}


class _OneSignal(BaseStrategy):
    name = "ONE"

    def __init__(self, quantity, lot):
        self._signal = Signal("BUY", "2330", quantity, 1.0, "t", lot=lot)

    def on_bar(self, bar, ctx):
        signal, self._signal = self._signal, None
        return [signal] if signal else []


@pytest.mark.parametrize("quantity, lot", [(1, "auto"), (1200, "auto"), (600_200, "auto"),
                                           (1500, "board"), (1500, "odd"), (2000, "board")])
def test_the_one_shot_backtest_sends_only_orders_the_venue_accepts(monkeypatch, quantity, lot):
    sent = []

    def buy(self, symbol, qty, price, timestamp, reason=""):
        sent.append(qty)
    monkeypatch.setattr(engine_module._SimAccount, "buy", buy)
    bars = [Kbar(datetime(2025, 9, 1, 9, 1), 1.0, 1.0, 1.0, 1.0, 10, symbol="2330")]
    BacktestEngine(kbars=bars, symbol="2330", initial_balance=1e9).run(_OneSignal(quantity, lot))
    p = Product("2330")
    try:
        expected = [s.quantity for s in rules_for(p).split(quantity, p, lot)]
    except ValueError:
        expected = []
    assert sent == expected
    for qty, s in zip(sent, rules_for(p).split(quantity, p, lot) if expected else []):
        assert rules_for(p).validate(order(qty, s.order_lot, 1.0)) is None
