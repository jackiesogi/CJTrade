from dataclasses import dataclass
from dataclasses import field
from enum import Enum
from typing import Any
from typing import Dict
from typing import List


class Exchange(str, Enum):
    """Exchange a product is listed on (only TSE for now)."""
    TSE = "TSE"
    # to be added (e.g., OTC, NYSE, NASDAQ, etc.)


class ProductType(str, Enum):
    """Type of a product (only stocks for now)."""
    STOCK = "Stocks"
    # ETF = "ETF"
    # REIT = "REIT"
    # BOND = "BOND"
    # OPTION = "OPTION"
    # FUTURE = "FUTURE"
    # FOREX = "FOREX"

# NOT ALIGNED WITH SINOPAC!!!
# contract=Stock(
#         exchange=<Exchange.TSE: 'TSE'>,
#         code='2890',
#         symbol='TSE2890',
#         name='永豐金',
#         category='17',
#         unit=1000,
#         limit_up=19.05,
#         limit_down=15.65,
#         reference=17.35,
#         update_date='2023/01/12',
#         day_trade=<DayTrade.Yes: 'Yes'>
# )
# {ProductType}.{Exchange}.{Symbol}
@dataclass(frozen=True)  # Note that Product == Contract == 標的
class Product:
    """An immutable tradable instrument (contract, 標的).

    Attributes
    ----------
    symbol : str
        Ticker, e.g. ``"2330"``.
    type : ProductType
        STOCK by default.
    exchange : Exchange
        TSE by default.
    category : str
        Category label; empty by default.
    tags : list of str
        Free-form tags.
    metadata : dict
        Free-form extra data.
    lot_size : int
        Units in one board lot: 1,000 shares (張) for a TWSE stock, 1 where a
        market has no separate odd-lot book.
    """
    symbol: str
    type: ProductType = ProductType.STOCK
    exchange: Exchange = Exchange.TSE
    category: str = ""
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    lot_size: int = 1000

    def __post_init__(self) -> None:
        # A Product rebuilt from JSON (ArenaX's order route does
        # Product(**payload)) arrives with "Stocks" and "TSE" as plain
        # strings, and a dataclass does not convert them. Broker adapters
        # read .value off these fields, so a plain string failed there --
        # Sinopac's as "Cannot resolve Sinopac contract". Converting here
        # makes every Product carry the enums, wherever it was built from,
        # and an unknown value is refused at construction.
        object.__setattr__(self, "type", ProductType(self.type))
        object.__setattr__(self, "exchange", Exchange(self.exchange))
        if type(self.lot_size) is not int or self.lot_size < 1:
            raise ValueError(f"lot_size must be a positive int, not {self.lot_size!r}")

    def to_dict(self) -> Dict[str, Any]:
        """Return the product as a dict, with enum fields as their string values."""
        return {
            "symbol": self.symbol,
            "type": self.type.value if hasattr(self.type, 'value') else self.type,
            "exchange": self.exchange.value if hasattr(self.exchange, 'value') else self.exchange,
            "category": self.category,
            "tags": self.tags,
            "metadata": self.metadata,
            "lot_size": self.lot_size,
        }
