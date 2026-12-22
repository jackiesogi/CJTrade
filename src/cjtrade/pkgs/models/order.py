import uuid
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from enum import Enum
from typing import Any
from typing import Dict
from typing import List
from typing import Optional

from .product import Product

# PARTIALLY ALIGNED WITH SINOPAC
class OrderAction(str, Enum):
    """Side of an order: BUY, SELL or CANCEL."""
    BUY = "BUY"
    SELL = "SELL"
    CANCEL = "CANCEL"

class PriceType(str, Enum):
    """Price type of an order: limit (LMT) or market (MKT)."""
    LMT = "LMT"    # 限價單
    MKT = "MKT"    # 市價單
    # STOP = "STOP"  # 停損單

class OrderType(str, Enum):
    """Common order types (time in force): ROD, IOC, FOK, GTC."""
    ROD = "ROD"    # 當日有效
    IOC = "IOC"    # 立即成交否則取消
    FOK = "FOK"    # 立即全部成交否則取消
    """Not fully supported, depends on broker's actual implementation."""
    GTC = "GTC"    # 長效單（Good Till Cancelled）

class OrderLot(str, Enum):
    """Order lot: intraday odd lot (盤中零股) or common lot (一般交易)."""
    IntraDayOdd = "IntraDayOdd"  # 盤中零股
    Common = "Common"            # 一般交易

# TODO: more useful and descriptive status set
# TODO: align with SINOPAC status as much as possible, and add more custom status if needed
class OrderStatus(str, Enum):
    """Lifecycle status of an order."""
    PLACED = "PLACED"         # Order created locally, pending commit (PendingSubmit)
    COMMITTED_WAIT_MARKET_OPEN = "COMMITTED_WAIT_MARKET_OPEN" # PreSubmitted
    COMMITTED_WAIT_MATCHING = "COMMITTED_WAIT_MATCHING"   # Submitted
    FILLED = "FILLED"         # Filled
    PARTIAL = "PARTIAL"       # PartFilled
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"     # Failed
    UNKNOWN = "UNKNOWN"


# PARTIALLY ALIGNED WITH SINOPAC
# order = api.Order(
#     price=17,
#     quantity=3,
#     action=sj.Action.Buy,
#     price_type=sj.StockPriceType.LMT,
#     order_type=sj.OrderType.ROD,
#     order_lot=sj.StockOrderLot.Common,
#     # daytrade_short=False,
#     custom_field="test",
#     account=api.stock_account
# )
@dataclass
class Order:
    """A CJTrade order for one product.

    Attributes
    ----------
    product : Product
        What to trade.
    action : OrderAction
        BUY or SELL.
    price : float
        Order price.
    quantity : int
        Shares, whatever `order_lot` is: one board lot is 1000. An adapter
        converts to its broker's unit, and back, at the wire.
    price_type : PriceType
        LMT or MKT.
    order_type : OrderType
        Time in force, e.g. ROD.
    order_lot : OrderLot
        Which book it goes to: board lot (整股) or intraday odd lot (盤中零股).
    id : str
        CJ order id; a random uuid4 hex by default.
    created_at : datetime
        Creation time as a naive UTC+8 datetime.
    broker : str
        Broker name, ``'na'`` by default.
    opt_field : dict
        Optional broker-specific fields.

    Warnings
    --------
    ``created_at`` defaults to the wall clock (``datetime.utcnow() + 8h``)
    at construction, not to any simulated or replayed time.
    """
    product: Product
    action: OrderAction
    price: float
    quantity: int
    price_type: PriceType
    order_type: OrderType
    order_lot: OrderLot

    # Auto generated fields
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    # utc+8 time
    created_at: datetime = field(default_factory=lambda: datetime.utcnow() + timedelta(hours=8))
    # created_at: datetime = field(default_factory=datetime.utcnow)

    broker: str = 'na'

    # Optional custom field for broker-specific usage
    opt_field: Dict[str, Any] = field(default_factory=dict)

    # def __str__(self) -> str:
    #     return (f"ID: {self.id} [{self.action}] {self}")


# PARTIALLY ALIGNED WITH SINOPAC
# status = OrderStatus(
#          id='531e27af',
#          status=<Status.PendingSubmit: 'PendingSubmit'>,
#          status_code='00',
#          order_datetime=datetime.datetime(2023, 1, 12, 11, 18, 3, 867490),
#          deals=[]
# )
# @dataclass
# class OrderStatus:
#     id: str
#     status: str
#     code: str
#     order_datetime: datetime.datetime
#     message: str



LOT_CHOICES = ("auto", "board", "odd")
MAX_BOARD_LOTS = 499    # per order, TWSE


def pick_lot(quantity: int, product: Product, lot: str = "auto") -> OrderLot:
    """The book an order of `quantity` shares goes to: whole lots to the board
    book, anything else to the odd-lot one, unless `lot` forces it."""
    if lot not in LOT_CHOICES:
        raise ValueError(f"lot must be one of {LOT_CHOICES}, not {lot!r}")
    if lot == "auto":
        lot = "odd" if quantity % product.lot_size else "board"
    return OrderLot.Common if lot == "board" else OrderLot.IntraDayOdd


def board_lot_error(order: Order) -> Optional[str]:
    """Why a board-lot order's quantity is not whole lots, or None."""
    size = order.product.lot_size
    if order.order_lot == OrderLot.Common and int(order.quantity) % size:
        return f"a board-lot order takes whole lots of {size} shares, not {order.quantity} shares"
    return None


def quantity_error(order: Order) -> Optional[str]:
    """Why TWSE would refuse this quantity, or None. For adapters to real brokers."""
    quantity, size = int(order.quantity or 0), order.product.lot_size
    if quantity <= 0:
        return "quantity must be positive"
    if order.order_lot == OrderLot.Common:
        if quantity // size > MAX_BOARD_LOTS:
            return f"a board-lot order takes 1 to {MAX_BOARD_LOTS} lots of {size} shares, not {quantity} shares"
        return board_lot_error(order)
    if quantity >= size:
        return (f"an odd-lot order takes 1 to {size - 1} shares, not {quantity}: "
                f"send the whole lots as a board-lot order and the rest separately")
    return None


# NOT ALIGNED WITH SINOPAC
@dataclass
class OrderResult:
    """Result of an order operation reported by a broker client.

    Attributes
    ----------
    status : OrderStatus
        Status after the operation.
    message : str
        Human-readable message from the broker or engine.
    metadata : dict
        Extra broker-specific detail.
    linked_order : str
        Id of the order this result refers to; may be empty.
    id : str
        Result id; a random uuid4 hex by default.
    """
    status: OrderStatus
    message: str
    metadata: Dict[str, Any]
    linked_order: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    def to_dict(self) -> Dict[str, Any]:
        """Return the result as a JSON-friendly dict, with ``status`` as its string value."""
        # Serialize to JSON-friendly dict
        status_val = self.status.value if hasattr(self.status, 'value') else self.status
        return {
            "status": status_val,
            "message": self.message,
            "metadata": self.metadata,
            "linked_order": self.linked_order,
            "id": self.id,
        }
