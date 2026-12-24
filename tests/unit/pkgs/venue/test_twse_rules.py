"""TWSE stock rules: what one order may carry, and how a request splits into orders."""
import pytest
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import OrderType
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.venue import aggregate_status
from cjtrade.pkgs.venue import rules_for

P = Product("2330")
BOARD, ODD = OrderLot.Common, OrderLot.IntraDayOdd


def order(quantity, lot):
    return Order(product=P, action=OrderAction.BUY, price=100.0, quantity=quantity,
                 price_type=PriceType.LMT, order_type=OrderType.ROD, order_lot=lot)


class TestValidate:
    @pytest.mark.parametrize("quantity, lot", [(1, ODD), (999, ODD), (1000, BOARD), (499_000, BOARD)])
    def test_one_order_inside_the_book_s_limits_is_accepted(self, quantity, lot):
        assert rules_for(P).validate(order(quantity, lot)) is None

    @pytest.mark.parametrize("quantity, lot, why", [
        (0, ODD, "positive"), (1000, ODD, "odd-lot"), (1500, BOARD, "whole lots"),
        (500_000, BOARD, "1 to 499 lots"),
    ])
    def test_one_order_outside_them_is_refused_with_the_reason(self, quantity, lot, why):
        assert why in rules_for(P).validate(order(quantity, lot))


class TestSplit:
    @pytest.mark.parametrize("quantity, lot, expected", [
        (200, "auto", [(200, ODD)]),
        (1000, "auto", [(1000, BOARD)]),
        (1200, "auto", [(1000, BOARD), (200, ODD)]),
        (2500, "auto", [(2000, BOARD), (500, ODD)]),
        (600_000, "auto", [(499_000, BOARD), (101_000, BOARD)]),
        (600_200, "auto", [(499_000, BOARD), (101_000, BOARD), (200, ODD)]),
        (2000, "board", [(2000, BOARD)]),
        (999, "odd", [(999, ODD)]),
    ])
    def test_whole_lots_go_first_up_to_499_per_order_then_the_odd_shares(self, quantity, lot, expected):
        assert [(s.quantity, s.order_lot) for s in rules_for(P).split(quantity, P, lot)] == expected

    @pytest.mark.parametrize("quantity, lot", [(1500, "board"), (1500, "odd"), (0, "auto"), (100, "xyz")])
    def test_a_request_no_set_of_orders_can_carry_is_refused(self, quantity, lot):
        with pytest.raises(ValueError):
            rules_for(P).split(quantity, P, lot)

    def test_every_slice_is_an_order_the_rules_accept(self):
        for s in rules_for(P).split(600_200, P):
            assert rules_for(P).validate(order(s.quantity, s.order_lot)) is None


class TestAggregateStatus:
    @pytest.mark.parametrize("statuses, filled, expected", [
        ([OrderStatus.COMMITTED_WAIT_MATCHING] * 2, 0, OrderStatus.COMMITTED_WAIT_MATCHING),
        ([OrderStatus.FILLED, OrderStatus.COMMITTED_WAIT_MATCHING], 1000, OrderStatus.PARTIAL),
        ([OrderStatus.FILLED, OrderStatus.FILLED], 1200, OrderStatus.FILLED),
        ([OrderStatus.FILLED, OrderStatus.CANCELLED], 1000, OrderStatus.CANCELLED),
        ([OrderStatus.FILLED, OrderStatus.REJECTED], 1000, OrderStatus.CANCELLED),
        ([OrderStatus.REJECTED, OrderStatus.REJECTED], 0, OrderStatus.REJECTED),
        ([OrderStatus.CANCELLED, OrderStatus.REJECTED], 0, OrderStatus.CANCELLED),
    ])
    def test_a_parent_s_status_comes_from_its_children(self, statuses, filled, expected):
        assert aggregate_status(statuses, filled, 1200) == expected
