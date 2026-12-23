# import Dict
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Any
from typing import Dict

from .order import OrderAction

@dataclass
class Trade:
    """An order as reported back by a broker, with its status and deal count.

    Attributes
    ----------
    id : str
        Order id.
    symbol : str
        Ticker.
    action, status, order_type, price_type : str
        String forms of the order's enums.
    quantity : int
        Order quantity in shares, board lot or not.
    price : float
        Order price.
    order_lot : int
        Order lot.
    order_datetime : str
        Time the order was placed.
    deals : int
        Number of deals (fills) so far.
    ordno : str
        Broker order number.
    filled_quantity : int
        How much of the order has executed so far, in shares.
    filled_value : float
        Sum of price x quantity over those executions. With filled_quantity
        it gives the average execution price, which need not be the order's
        limit price. 0 with a nonzero filled_quantity means the broker does
        not report execution prices (Yuanta); readers then value the
        executions at the order's price.
    """
    id: str
    symbol: str
    action: str
    quantity: int
    price: float
    status: str
    order_type: str
    price_type: str
    order_lot: int
    order_datetime: str
    deals: int
    ordno: str
    filled_quantity: int = 0
    filled_value: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """Return the trade as a dict."""
        return {
            "id": self.id,
            "symbol": self.symbol,
            "action": self.action,
            "quantity": self.quantity,
            "price": self.price,
            "status": self.status,
            "order_type": self.order_type,
            "price_type": self.price_type,
            "order_lot": self.order_lot,
            "order_datetime": self.order_datetime,
            "deals": self.deals,
            "ordno": self.ordno,
            "filled_quantity": self.filled_quantity,
            "filled_value": self.filled_value,
        }


@dataclass
class TradeRecord:
    """One executed leg (a fill) from a broker's trade history.

    Attributes
    ----------
    symbol : str
        Ticker.
    action : OrderAction
        BUY or SELL.
    quantity : int
        Base units in this leg (shares for a stock), always positive.
    price : float
        Execution price.
    timestamp : datetime
        When it executed.
    fee, tax : float
        Commission and transaction tax charged on this leg, 0 if unknown.
    ref : str
        The broker's id for this leg.
    opt_field : dict
        The placing order's opt_field, when the broker kept it.
    """
    symbol: str
    action: OrderAction
    quantity: int
    price: float
    timestamp: datetime
    fee: float = 0.0
    tax: float = 0.0
    ref: str = ""
    opt_field: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Return the record as a JSON-ready dict (timestamp as isoformat)."""
        return {
            "symbol": self.symbol,
            "action": self.action.value,
            "quantity": self.quantity,
            "price": self.price,
            "timestamp": self.timestamp.isoformat(),
            "fee": self.fee,
            "tax": self.tax,
            "ref": self.ref,
            "opt_field": self.opt_field,
        }
