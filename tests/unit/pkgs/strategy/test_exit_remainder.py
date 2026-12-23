"""A built-in strategy keeps selling until flat when one order cannot carry its whole position."""
from datetime import datetime
from datetime import timedelta

import pytest
from cjtrade.pkgs.models.kbar import Kbar
from cjtrade.pkgs.strategy.adx import ADXAdaptiveStrategy
from cjtrade.pkgs.strategy.base_strategy import Signal
from cjtrade.pkgs.strategy.base_strategy import StrategyContext
from cjtrade.pkgs.strategy.bb import BollingerStrategy
from cjtrade.pkgs.strategy.donchian import DonchianBreakoutStrategy
from cjtrade.pkgs.strategy.snr import SupportResistanceStrategy

T0 = datetime(2025, 9, 1, 9, 1)
SYM = "2317"


def ctx_for(prices, held, pending=None):
    positions = [{"symbol": SYM, "quantity": held, "avg_cost": 100.0, "current_price": prices[-1],
                  "market_value": held * 100.0, "unrealized_pnl": 0.0}] if held else []
    return StrategyContext(timestamp=T0, balance=1_000_000.0, equity=1_000_000.0,
                           positions=positions, price_history={SYM: list(prices)},
                           bar_index=len(prices), params={"bb__window_size": 5, "bb__min_width_pct": 0.0},
                           pending=pending or {})


def bar(close, i):
    return Kbar(T0 + timedelta(minutes=i), close, close, close, close, 10, symbol=SYM)


@pytest.mark.parametrize("make", [BollingerStrategy, DonchianBreakoutStrategy,
                                  ADXAdaptiveStrategy, SupportResistanceStrategy])
class TestExitRemainder:
    @staticmethod
    def exiting(make):
        s = make()
        s.on_start(ctx_for([100.0], 0))
        s._exiting[SYM] = 1200          # a sell of 1,200 has just gone out as 1,000
        return s

    def test_the_rest_is_sold_once_the_first_order_is_done(self, make):
        s, prices = self.exiting(make), [100.0] * 30
        assert s.on_bar(bar(100.0, 30), ctx_for(prices, 1200, {SYM: "SELL"})) == []
        (sig,) = s.on_bar(bar(100.0, 31), ctx_for(prices, 200))
        assert (sig.action, sig.quantity) == ("SELL", 200)

    def test_a_flat_position_ends_the_exit(self, make):
        s = self.exiting(make)
        s.on_bar(bar(100.0, 30), ctx_for([100.0] * 30, 0))
        assert SYM not in s._exiting

    def test_a_sell_that_did_not_fill_is_not_resent(self, make):
        s = self.exiting(make)
        sigs = s.on_bar(bar(100.0, 30), ctx_for([100.0] * 30, 1200)) or []   # refused: still 1,200
        assert not any("rest of position" in sig.reason for sig in sigs)


class TestBollingerSignals:
    def test_bb_returns_real_signals_the_engine_can_route(self):
        s = BollingerStrategy()
        s.on_start(ctx_for([100.0], 0))
        prices = [100.0, 100.0, 100.0, 100.0, 100.0, 120.0]
        sigs = []
        for i in range(1, len(prices) + 1):
            sigs = s.on_bar(bar(prices[i - 1], i), ctx_for(prices[:i], 1200)) or sigs
        (sig,) = sigs
        assert isinstance(sig, Signal) and sig.lot == "auto"
        assert (sig.action, sig.quantity) == ("SELL", 1000)
        assert SYM in s._exiting
