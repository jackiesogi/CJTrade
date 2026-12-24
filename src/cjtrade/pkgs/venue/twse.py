"""TWSE stock rules: board lots (整股) of 1,000 shares, odd lots (盤中零股) below that.

Usage::

    TWSE_STOCK.split(2500, product)   # [OrderSlice(2000, Common), OrderSlice(500, IntraDayOdd)]
"""
from typing import List
from typing import Optional

from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderLot
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.venue.rules import LOT_CHOICES
from cjtrade.pkgs.venue.rules import OrderSlice


class TwseStockRules:
    """What one TWSE stock order may carry."""

    name = "TWSE"
    LOT_SIZE = 1000          # shares per 張
    MAX_BOARD_LOTS = 499     # per board-lot order
    MAX_ODD_SHARES = LOT_SIZE - 1

    def validate(self, order: Order) -> Optional[str]:
        """Why TWSE would refuse this order's quantity, or None."""
        quantity, size = int(order.quantity or 0), self.LOT_SIZE
        if order.product.lot_size != size:
            return (f"{order.product.symbol} has a lot of {order.product.lot_size} shares; "
                    f"a TWSE lot is {size}")
        if quantity <= 0:
            return "quantity must be positive"
        if order.price_type == PriceType.LMT and not (order.price or 0) > 0:
            return "a limit order needs a positive price"
        if order.order_lot == OrderLot.Common:
            if quantity % size:
                return f"a board-lot order takes whole lots of {size} shares, not {quantity} shares"
            if quantity // size > self.MAX_BOARD_LOTS:
                return (f"a board-lot order takes 1 to {self.MAX_BOARD_LOTS} lots of {size} "
                        f"shares, not {quantity} shares")
            return None
        if quantity > self.MAX_ODD_SHARES:
            return (f"an odd-lot order takes 1 to {self.MAX_ODD_SHARES} shares, not {quantity}: "
                    f"send the whole lots as a board-lot order and the rest separately")
        return None

    def split(self, quantity: int, product: Product, lot: str = "auto") -> List[OrderSlice]:
        """Whole lots first, up to 499 per order, then the odd shares; `lot` forces one book."""
        if lot not in LOT_CHOICES:
            raise ValueError(f"lot must be one of {LOT_CHOICES}, not {lot!r}")
        quantity = int(quantity)
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        size = self.LOT_SIZE
        if lot == "odd":
            if quantity > self.MAX_ODD_SHARES:
                raise ValueError(f"an odd-lot order takes 1 to {self.MAX_ODD_SHARES} shares, "
                                 f"not {quantity}")
            return [OrderSlice(quantity, OrderLot.IntraDayOdd)]
        if lot == "board" and quantity % size:
            raise ValueError(f"a board-lot order takes whole lots of {size} shares, "
                             f"not {quantity} shares")
        lots, odd = divmod(quantity, size)
        slices = []
        while lots:
            n = min(lots, self.MAX_BOARD_LOTS)
            slices.append(OrderSlice(n * size, OrderLot.Common))
            lots -= n
        if odd:
            slices.append(OrderSlice(odd, OrderLot.IntraDayOdd))
        return slices


TWSE_STOCK = TwseStockRules()
