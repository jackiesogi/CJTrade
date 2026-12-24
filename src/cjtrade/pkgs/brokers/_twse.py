"""Share <-> lot conversion for the Taiwan broker adapters.

CJTrade counts shares; Sinopac and Yuanta count a board-lot order in lots (張)
on the wire. Whether an order is acceptable is pkgs.venue's question.

Usage::

    wire_quantity = to_wire_quantity(order)
"""
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.venue.twse import TwseStockRules

LOT_SIZE = TwseStockRules.LOT_SIZE      # shares per 張


def to_wire_quantity(order: Order) -> int:
    """The quantity in the broker's unit: lots for a board-lot order, else shares."""
    quantity = int(order.quantity)
    return quantity // LOT_SIZE if order.order_lot == OrderLot.Common else quantity
