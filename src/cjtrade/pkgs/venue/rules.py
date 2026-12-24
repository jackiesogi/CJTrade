"""Which orders an exchange accepts, and how a larger request splits into them.

Usage::

    rules = rules_for(order.product)
    if error := rules.validate(order):
        ...                                   # refuse, with the reason
    slices = rules.split(2500, order.product) # [2000 board, 500 odd] on TWSE
"""
from dataclasses import dataclass
from typing import List
from typing import Optional
from typing import Protocol
from typing import Sequence

from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.order import resting
from cjtrade.pkgs.models.product import Exchange
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.models.product import ProductType

LOT_CHOICES = ("auto", "board", "odd")


@dataclass(frozen=True)
class OrderSlice:
    """One exchange order's worth of a larger request.

    Attributes
    ----------
    quantity : int
        Base units (shares for a stock).
    order_lot : OrderLot
        The book this slice goes to.
    """
    quantity: int
    order_lot: OrderLot


class VenueRules(Protocol):
    """What one exchange accepts in a single order."""

    name: str

    def validate(self, order: Order) -> Optional[str]:
        """Why the exchange would refuse `order` as one order, or None."""

    def split(self, quantity: int, product: Product, lot: str = "auto") -> List[OrderSlice]:
        """The orders a request for `quantity` goes out as; ValueError if it cannot."""


def rules_for(product: Product) -> VenueRules:
    """The rules of the exchange `product` trades on."""
    if product.exchange == Exchange.TSE and product.type == ProductType.STOCK:
        from cjtrade.pkgs.venue.twse import TWSE_STOCK
        return TWSE_STOCK
    raise NotImplementedError(f"no venue rules for {product.exchange.value}/{product.type.value}")


def aggregate_status(statuses: Sequence[OrderStatus], filled: int, total: int) -> OrderStatus:
    """A parent order's status, from its children's statuses and shares executed.

    Resting while any child rests; FILLED once every share executed. A parent
    that ended part filled is CANCELLED, with `filled` saying how much.
    """
    if any(resting(s) for s in statuses):
        return OrderStatus.PARTIAL if filled else OrderStatus.COMMITTED_WAIT_MATCHING
    if filled >= total:
        return OrderStatus.FILLED
    if not filled and statuses and all(s == OrderStatus.REJECTED for s in statuses):
        return OrderStatus.REJECTED
    return OrderStatus.CANCELLED
