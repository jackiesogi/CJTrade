# import Dict
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Any
from typing import Dict
from typing import Optional

from .order import OrderSource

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
        Order quantity.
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
        How much of the order has executed so far, in the order's units.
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
    """One executed trade leg (a fill), as returned by ``get_history``.

    A broker-agnostic row of a position's buy/sell history: one side, one
    price, one time. ``pnl`` is set only for a realised (closed) leg a source
    reports it for. ``ref`` is the broker's own id (order no / seqno / fill
    id), used to de-duplicate and to match a leg back to a local record.

    Attributes
    ----------
    symbol : str
        Ticker.
    action : str
        'BUY' or 'SELL'.
    quantity : int
        Shares in this leg (always positive).
    price : float
        Execution price of this leg.
    timestamp : datetime
        Naive Asia/Taipei time of the execution.
    fee : float
        Commission (手續費) charged on this leg.
    tax : float
        Transaction tax (證交稅) charged on this leg.
    pnl : float, optional
        Realised P&L, when the source reports it (a closed leg); else None.
    source : str
        An OrderSource value: who placed it, or 'unknown'.
    ref : str
        Broker reference id for this leg, for de-duplication.
    extra : dict
        Any source-specific fields kept verbatim.
    """
    symbol: str
    action: str
    quantity: int
    price: float
    timestamp: datetime
    fee: float = 0.0
    tax: float = 0.0
    pnl: Optional[float] = None
    source: str = OrderSource.UNKNOWN.value
    ref: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Return the record as a JSON-ready dict (timestamp as isoformat)."""
        return {
            "symbol": self.symbol,
            "action": self.action,
            "quantity": self.quantity,
            "price": self.price,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "fee": self.fee,
            "tax": self.tax,
            "pnl": self.pnl,
            "source": self.source,
            "ref": self.ref,
            "extra": self.extra,
        }
