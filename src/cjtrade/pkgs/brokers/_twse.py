"""TWSE order-size rules, shared by the Taiwan broker adapters.

CJTrade counts shares; a TWSE board lot (張) is LOT_SIZE shares. Sinopac and
Yuanta count a board-lot order in lots on the wire, Fubon in shares.

Usage::

    if error := quantity_error(order):
        raise ValueError(error)
    wire_quantity = to_lots(order)
"""
from typing import Optional

from cjtrade.pkgs.models.order import board_lot_error
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderLot

LOT_SIZE = 1000          # shares per 張
MAX_BOARD_LOTS = 499     # per board-lot order


def quantity_error(order: Order) -> Optional[str]:
    """Why TWSE would refuse this order's quantity, or None."""
    quantity = int(order.quantity or 0)
    if order.product.lot_size != LOT_SIZE:
        return (f"{order.product.symbol} has a lot of {order.product.lot_size} shares; "
                f"a TWSE lot is {LOT_SIZE}")
    if quantity <= 0:
        return "quantity must be positive"
    if order.order_lot == OrderLot.Common:
        if quantity // LOT_SIZE > MAX_BOARD_LOTS:
            return f"a board-lot order takes 1 to {MAX_BOARD_LOTS} lots of {LOT_SIZE} shares, not {quantity} shares"
        return board_lot_error(order)
    if quantity >= LOT_SIZE:
        return (f"an odd-lot order takes 1 to {LOT_SIZE - 1} shares, not {quantity}: "
                f"send the whole lots as a board-lot order and the rest separately")
    return None


def to_lots(order: Order) -> int:
    """The quantity in the broker's unit: lots for a board-lot order, else shares."""
    quantity = int(order.quantity)
    return quantity // LOT_SIZE if order.order_lot == OrderLot.Common else quantity
