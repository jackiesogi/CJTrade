import uuid
from dataclasses import dataclass
from dataclasses import field
from dataclasses import fields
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


_RESTING = frozenset((OrderStatus.PLACED, OrderStatus.COMMITTED_WAIT_MARKET_OPEN,
                      OrderStatus.COMMITTED_WAIT_MATCHING, OrderStatus.PARTIAL))


def resting(status: OrderStatus) -> bool:
    """Whether the broker still has the order, with nothing final decided.

    Anything else, UNKNOWN included, counts as ended: being wrongly done is
    recoverable, being wrongly pending is not.
    """
    return status in _RESTING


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
    lot_policy : str
        How a request larger than one order splits: 'auto' (whole lots, then
        odd shares), 'board' or 'odd'.
    parent_id : str, optional
        On an order sent as part of a larger request, that request's id.
    opt_field : dict
        Caller-defined fields carried with the order (``bot_id``,
        ``session_id``, ...). Brokers pass them through; ``None`` becomes ``{}``.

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

    lot_policy: str = "auto"              # how a parent splits: auto | board | odd
    parent_id: Optional[str] = None       # set on a child: the parent order it is part of

    # Optional custom field for broker-specific usage
    opt_field: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.opt_field is None:
            self.opt_field = {}

    def to_dict(self) -> Dict[str, Any]:
        """Return the order as a JSON-friendly dict; `from_dict` reads it back."""
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        d["product"] = self.product.to_dict()
        for key in ("action", "price_type", "order_type", "order_lot"):
            d[key] = getattr(d[key], "value", d[key])
        d["created_at"] = self.created_at.isoformat()
        d["opt_field"] = dict(self.opt_field)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Order":
        """Rebuild an order from `to_dict` output.

        Also reads ArenaX's older snapshot entries: a flat ``symbol`` instead
        of ``product``, and ``order_lot`` as a bool (True = odd lot).
        """
        known = {f.name for f in fields(cls)}
        d = {k: v for k, v in data.items() if k in known and v is not None}
        product = data.get("product") or {"symbol": data.get("symbol", "")}
        if not isinstance(product, Product):
            product_keys = {f.name for f in fields(Product)}
            product = Product(**{k: v for k, v in product.items() if k in product_keys})
        lot = data.get("order_lot", OrderLot.Common)
        if isinstance(lot, bool):
            lot = OrderLot.IntraDayOdd if lot else OrderLot.Common
        d.update(
            product=product,
            action=OrderAction(data.get("action", "BUY")),
            price=data.get("price", 0),
            quantity=data.get("quantity", 0),
            price_type=PriceType(data.get("price_type", "LMT")),
            order_type=OrderType(data.get("order_type", "ROD")),
            order_lot=OrderLot(lot),
        )
        if data.get("created_at"):
            d["created_at"] = datetime.fromisoformat(data["created_at"])
        return cls(**d)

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
