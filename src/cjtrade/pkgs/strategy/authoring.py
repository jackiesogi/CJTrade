"""
pkgs/strategy/authoring.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
The whole vocabulary a hand-written strategy may use. Nothing else.

A strategy written against this module is a file like:

    from cjtrade.pkgs.strategy.authoring import *

    WINDOW = param.int(100, "Bollinger window", min=5, max=500)
    MIN_WIDTH = param.float(0.01, "Minimum band width", min=0.0, max=0.5)

    def on_bar(bar, account):
        upper, middle, lower = ta.bb(bar.closes, WINDOW)
        if upper is None:
            return hold("warming up")

        width = (upper - lower) / middle
        watch(upper=upper, middle=middle, lower=lower, width=width)
        plot(upper=upper, middle=middle, lower=lower)

        if width < MIN_WIDTH:
            return hold(f"squeeze: {width:.3%} under {MIN_WIDTH:.3%}")
        if bar.close <= lower and not account.holding:
            return buy(reason="lower band touch")
        if bar.close >= upper and account.holding:
            return sell(reason="upper band touch")
        return hold("price inside the bands")

`init()`, `on_fill(fill, account)` and `on_end(account)` are optional.

Why `buy()` here does not place an order
----------------------------------------
A `buy()` that called `client.buy_stock(...)` would hold a broker session and
place the order itself. That is right for a human at a REPL and wrong for a
bot, where it would give every bot process its own broker session, put every
order outside the RiskGate, and create a second answer for balance and
positions alongside master's ledger. So the control flow is inverted: here
`buy()` returns an *intent* and master's ExecutionEngine decides.

So this module imports no broker client and nothing that opens a socket: no
name in a strategy's namespace, and no attribute of any name in it, reaches a
broker session.

Be precise about what that is worth. It is NOT a sandbox. A strategy is
Python: it can `import os`, and because `cjtrade/__init__.py` imports the shell
the broker client is already in `sys.modules` of any process that loaded this
module, so a determined strategy can reach one in two lines. FinHub is a
single trust domain and an account on it is permission to run code on the
host, which is the only reason that is acceptable. What the narrow namespace
buys is different and still worth having: nobody reaches a broker by accident,
every order goes through master's RiskGate because that is the only path that
exists for the names on offer, and the editor's completion list is exactly the
supported surface rather than everything that happens to be importable.

Per-bar highs and lows
----------------------
`Bar` carries this bar's own `high` and `low` and the histories `highs`,
`lows` and `closes`, all oldest first and the same length. They come from the
closed bars the engine delivers, so `ta.adx`, `ta.atr` and `ta.stoch` get the
numbers they are defined on. `day_high` / `day_low` are a different thing, the
trading day's range so far; do not feed them to an indicator.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Any
from typing import Dict
from typing import List
from typing import Optional
from typing import Sequence

from cjtrade.pkgs.analytics.technical import ta as _talib
from cjtrade.pkgs.venue import LOT_CHOICES

__all__ = [
    # decisions
    "buy", "sell", "hold",
    # observation
    "watch", "plot",
    # persistent values
    "state", "param",
    # indicators
    "ta",
    # types, for annotations and for the editor's completion to describe
    "Bar", "Account", "Fill", "Intent",
    # a couple of things every strategy ends up wanting
    "math", "datetime",
]


# ═══════════════════════════════════════════════════════════════════════════
#  What a strategy is given
# ═══════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class Bar:
    """One closed bar, plus the history behind it.

    `closes` is ordered oldest-first, so `closes[-1] == close` and
    `ta.bb(bar.closes, 20)` reads the way every other Python series does. Pine
    Script indexes the other way round (`close[1]` is the previous bar); use
    `bar.ago(1)` for that, which cannot be confused with `closes[1]`.

    Parameters
    ----------
    symbol : str
        Stock ticker.
    time : datetime
        Time of this bar.
    open : float
        This bar's open.
    high : float
        This bar's own high.
    low : float
        This bar's own low.
    close : float
        This bar's close.
    volume : int
        This bar's volume, in lots.
    closes : sequence of float
        Close prices seen so far, oldest first, including this bar.
    highs, lows : sequence of float
        This bar's highs and lows seen so far, oldest first, including this
        bar. Always the same length as `closes`.
    day_high : float
        The trading day's high up to this bar, not this bar's own.
    day_low : float
        The trading day's low up to this bar, not this bar's own.
    volumes : sequence of int
        Volumes seen so far, oldest first; the same length as `closes`.
    opens : sequence of float
        Opens seen so far, oldest first; the same length as `closes`.
    times : sequence of datetime
        When each of those bars closed; the same length as `closes`. None for
        a bar the runner gave a close for but no bar.
    day_open : float
        Open of the trading day's first bar this bot received.
    day_volume : int
        The trading day's volume up to this bar, in lots.
    vwap : float
        The trading day's volume-weighted average price up to this bar,
        weighted by each bar's (high + low + close) / 3.
    prev_close : float or None
        The previous trading day's last close; None on the first day.
    daily_closes : sequence of float
        The last close of every earlier trading day, oldest first; today is
        not in it until the day is over.
    daily_opens, daily_highs, daily_lows : sequence of float
        The open, high and low of those same days; as long as `daily_closes`.

    Warnings
    --------
    `day_high` / `day_low` are day-to-date extremes, built from the day's
    bars; use `high` / `low` for this bar's own range. History length in
    `closes`, `highs` and `lows` is counted in bars, in `daily_closes` in days.
    """
    symbol: str
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    closes: Sequence[float]
    highs: Sequence[float]
    lows: Sequence[float]
    # The trading day's extremes up to this bar, NOT this bar's own. Named
    # so that nobody reads them as a bar range.
    day_high: float
    day_low: float
    volumes: Sequence[int] = ()
    day_open: float = 0.0
    day_volume: int = 0
    vwap: float = 0.0
    prev_close: Optional[float] = None
    daily_closes: Sequence[float] = ()
    opens: Sequence[float] = ()
    times: Sequence[datetime] = ()
    daily_opens: Sequence[float] = ()
    daily_highs: Sequence[float] = ()
    daily_lows: Sequence[float] = ()

    def ago(self, n: int) -> Optional[float]:
        """The close `n` bars before this one. `ago(0)` is this bar.

        None rather than an IndexError when the history is not that long yet:
        every strategy's first bars are short, and a crash there is a crash on
        bar 1 of every run.

        Parameters
        ----------
        n : int
            How many bars back to look.

        Returns
        -------
        float or None
            The close `n` bars ago, or None if `n` is negative or the history
            is shorter than that.
        """
        if n < 0 or n >= len(self.closes):
            return None
        return float(self.closes[-1 - n])

    @property
    def bars_seen(self) -> int:
        """Number of closes seen so far, including this bar."""
        return len(self.closes)


@dataclass(frozen=True)
class Account:
    """What this bot owns and may spend: its SubAccount.

    Everything here is THIS BOT's, not the whole brokerage account's. A
    strategy that sold `whatever the account holds` would sell shares another
    bot bought, or a long-term holding of yours.

    Parameters
    ----------
    cash : float
        This bot's cash.
    equity : float
        This bot's cash plus its shares at the latest close.
    shares : int
        Shares held by this bot in the bar's symbol.
    avg_cost : float
        Average cost of those shares.
    budget : float
        The cash this bot was given when the run started.
    start_value : float
        `budget` plus the shares it was assigned at start, at their cost.
    initial_shares : int
        Shares of the bar's symbol assigned to this bot at start.
    pending : str or None
        ``"BUY"`` or ``"SELL"`` while an order of this bot's in the symbol has
        not filled, been cancelled or rejected; None otherwise.
    entry_time : datetime or None
        When the current position was opened by a fill; None when flat or
        when the shares were assigned at start.
    unrealised_pnl : float
        `(latest close - avg_cost) * shares`, before costs.
    """
    cash: float
    equity: float
    shares: int
    avg_cost: float
    budget: float = 0.0
    start_value: float = 0.0
    initial_shares: int = 0
    pending: Optional[str] = None
    entry_time: Optional[datetime] = None
    unrealised_pnl: float = 0.0

    @property
    def holding(self) -> bool:
        """True if this bot holds any shares."""
        return self.shares > 0

    @property
    def market_value(self) -> float:
        """This bot's shares valued at `avg_cost` (not at the current price)."""
        return self.shares * self.avg_cost

    @property
    def pnl(self) -> float:
        """`equity - start_value`: this bot's profit so far, after costs."""
        return self.equity - self.start_value

    @property
    def pnl_pct(self) -> float:
        """`pnl` as a fraction of `start_value` (0.05 = +5%); 0 without one."""
        return self.pnl / self.start_value if self.start_value else 0.0


@dataclass(frozen=True)
class Fill:
    """An order of this bot's that executed.

    Parameters
    ----------
    symbol : str
        Stock ticker.
    action : str
        'BUY' or 'SELL'.
    quantity : int
        Shares filled.
    price : float
        Fill price.
    time : datetime
        Fill time.
    reason : str, optional
        Reason carried from the intent.
    """
    symbol: str
    action: str          # BUY | SELL
    quantity: int
    price: float
    time: datetime
    reason: str = ""


# ═══════════════════════════════════════════════════════════════════════════
#  What a strategy says back
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class Intent:
    """A request, not an order. Master's ExecutionEngine decides if and how it
    reaches the broker, and the RiskGate may refuse it outright.

    `shares is None` means "whatever the risk budget allows", which is the
    normal case and the reason position sizing is not a thing a strategy
    computes: the budget is risk policy and it lives with the risk gate.

    Parameters
    ----------
    action : str
        'BUY' or 'SELL'.
    shares : int, optional
        Exact share count; None means whatever the risk budget allows.
    amount : float, optional
        NT$ to spend, converted at the bar's close.
    price : float, optional
        Limit price; None means the bar's close.
    reason : str, optional
        Human-readable explanation.
    meta : dict, optional
        Extra data attached to the intent.
    lot : str, optional
        'auto', 'board' or 'odd'; see buy().
    """
    action: str                        # BUY | SELL
    shares: Optional[int] = None
    amount: Optional[float] = None     # NT$ to spend, converted at bar close
    price: Optional[float] = None      # limit price; None means the bar's close
    reason: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)
    lot: str = "auto"                  # auto | board | odd

    def __post_init__(self) -> None:
        if self.lot not in LOT_CHOICES:
            raise ValueError(f"lot must be one of {LOT_CHOICES}, not {self.lot!r}")


def buy(shares: Optional[int] = None, *, amount: Optional[float] = None,
        price: Optional[float] = None, reason: str = "",
        lot: str = "auto", **meta) -> Intent:
    """Ask to buy.

    buy()                -> as much as the risk budget allows
    buy(100)             -> 100 shares, as an odd lot (盤中零股)
    buy(2000)            -> 2000 shares, as 2 board lots (整股)
    buy(2500)            -> 2500 shares, sent as 2 board lots and 500 odd shares
    buy(amount=10_000)   -> about NT$10,000 worth, whole shares, rounded down
    buy(price=250.0)     -> limit at 250 instead of the bar's close

    Parameters
    ----------
    shares : int, optional
        Exact share count. Mutually exclusive with `amount`.
    amount : float, optional
        NT$ to spend; whole shares, rounded down.
    price : float, optional
        Limit price; defaults to the bar's close.
    reason : str, optional
        Human-readable explanation.
    lot : str, optional
        'auto' sends the whole lots to the board book and the rest as an odd
        lot, in as many orders as the exchange needs. 'board' or 'odd' sends
        it all to one book, and a size that book cannot take is refused.
    **meta
        Extra data attached to the intent.

    Returns
    -------
    Intent
        A BUY intent.

    Raises
    ------
    ValueError
        If both `shares` and `amount` are given.
    """
    if shares is not None and amount is not None:
        raise ValueError("buy() takes shares or amount, not both")
    return Intent("BUY", shares=shares, amount=amount, price=price,
                  reason=reason, meta=meta, lot=lot)


def sell(shares: Optional[int] = None, *, price: Optional[float] = None,
         reason: str = "", lot: str = "auto", **meta) -> Intent:
    """Ask to sell.

    sell()      -> everything THIS BOT holds (account.shares), not everything
                   the account holds
    sell(50)    -> 50 shares
    sell()      holding 1200 -> 1200, sent as 1 board lot and 200 odd shares

    Parameters
    ----------
    shares : int, optional
        Share count; None sells everything this bot holds.
    price : float, optional
        Limit price; defaults to the bar's close.
    reason : str, optional
        Human-readable explanation.
    lot : str, optional
        As for buy().
    **meta
        Extra data attached to the intent.

    Returns
    -------
    Intent
        A SELL intent.
    """
    return Intent("SELL", shares=shares, price=price, reason=reason, meta=meta, lot=lot)


def hold(reason: str = "") -> None:
    """Do nothing this bar, and say why.

    The reason is not decoration. on_bar declines for several different
    reasons and a caller looking at "no signal" cannot tell them apart, so
    this is what makes a quiet run explainable -- it becomes
    monitors()["last_decision"], which the engine's status API and FinHub both
    show. Returning None without calling hold() is allowed and simply leaves
    the previous reason standing.

    Parameters
    ----------
    reason : str, optional
        Why nothing happened this bar.

    Returns
    -------
    None
    """
    _sink().decision = reason
    return None


# ═══════════════════════════════════════════════════════════════════════════
#  Observation
# ═══════════════════════════════════════════════════════════════════════════

def watch(**values: Any) -> None:
    """Name values to be shown alongside this bot's state.

    Call it as often as you like per bar; the last value for a name wins. The
    runner handles everything that makes these safe to put on a wire --
    numpy scalars, rounding, dropping anything that is not a number or a
    string -- so there is no formatting to do here.
    """
    _sink().watched.update(values)


def plot(**series: float) -> None:
    """Name values to be drawn on the price chart, against this bar's time.

    Separate from watch() because the two are consumed differently: a watched
    value is a number to read now, a plotted one is a series accumulated over
    the run. Only numbers can be plotted.
    """
    for key, value in series.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            _sink().plotted[key] = float(value)


# ═══════════════════════════════════════════════════════════════════════════
#  Persistent values
# ═══════════════════════════════════════════════════════════════════════════

class _State:
    """Values that survive from one bar to the next.

    Python would make this `global counter` plus a declaration at module
    level; an object avoids the keyword and the two places. Any attribute that
    was never set reads as None rather than raising, because the first bar
    always reads before it writes:

        state.touches = (state.touches or 0) + 1
    """

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return None

    def _reset(self) -> None:
        self.__dict__.clear()

    def __repr__(self) -> str:
        shown = {k: v for k, v in self.__dict__.items()
                 if not k.startswith("_")}
        return f"state({shown})"


state = _State()


# ═══════════════════════════════════════════════════════════════════════════
#  Parameters
# ═══════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ParamSpec:
    """A declared parameter: its default, and enough to render a form field.

    Collected by reading the module in a declaration pass (see
    user_strategy.collect_params), which is how the editor gets a parameters
    panel without anyone maintaining a second list of what is tunable.

    Parameters
    ----------
    kind : str
        'int', 'float', 'bool' or 'choice'.
    default : Any
        Default value.
    label : str
        Form label.
    minimum, maximum : float, optional
        Bounds, if any.
    choices : tuple, optional
        Allowed values for a 'choice' parameter.
    """
    kind: str                       # int | float | bool | choice
    default: Any
    label: str
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    choices: tuple = ()

    def to_dict(self) -> dict:
        """Return a JSON-friendly dict; bounds and choices only when set."""
        out = {"kind": self.kind, "default": self.default, "label": self.label}
        if self.minimum is not None:
            out["min"] = self.minimum
        if self.maximum is not None:
            out["max"] = self.maximum
        if self.choices:
            out["choices"] = list(self.choices)
        return out


class _Param:
    """Declares a tunable value and evaluates to its default.

    `WINDOW = param.int(100, "Window")` leaves WINDOW equal to 100, so the
    module is ordinary Python that runs correctly on its own -- the
    declaration is a side effect, not a placeholder that has to be resolved
    before the file means anything.
    """

    def __init__(self) -> None:
        self._declared: Dict[int, ParamSpec] = {}
        self._order: List[ParamSpec] = []
        self._overrides: Dict[str, Any] = {}
        self._next: List[ParamSpec] = []

    # -- declaration ------------------------------------------------------

    def _declare(self, spec: ParamSpec, value: Any) -> Any:
        self._next.append(spec)
        return value

    def int(self, default: int, label: str = "", *, min: Optional[int] = None,
            max: Optional[int] = None) -> int:
        """Declare an integer parameter and return its default.

        Parameters
        ----------
        default : int
            Default value.
        label : str, optional
            Form label; "value" if empty.
        min, max : int, optional
            Bounds shown in the form.

        Returns
        -------
        int
            `default`, as an int.

        Warnings
        --------
        A window parameter is counted in bars, so its meaning changes with
        the bar interval.
        """
        return self._declare(ParamSpec("int", int(default), label or "value",
                                       min, max), int(default))

    def float(self, default: float, label: str = "", *,
              min: Optional[float] = None, max: Optional[float] = None) -> float:
        """Declare a float parameter and return its default.

        Parameters
        ----------
        default : float
            Default value.
        label : str, optional
            Form label; "value" if empty.
        min, max : float, optional
            Bounds shown in the form.

        Returns
        -------
        float
            `default`, as a float.
        """
        return self._declare(ParamSpec("float", float(default),
                                       label or "value", min, max),
                             float(default))

    def bool(self, default: bool, label: str = "") -> bool:
        """Declare a boolean parameter and return its default.

        Parameters
        ----------
        default : bool
            Default value.
        label : str, optional
            Form label; "flag" if empty.

        Returns
        -------
        bool
            `default`, as a bool.
        """
        return self._declare(ParamSpec("bool", bool(default), label or "flag"),
                             bool(default))

    def choice(self, default: str, label: str = "", *,
               choices: Sequence[str] = ()) -> str:
        """Declare a choice parameter and return its default.

        Parameters
        ----------
        default : str
            Default value; must be one of `choices`.
        label : str, optional
            Form label; "choice" if empty.
        choices : sequence of str, optional
            Allowed values; defaults to just `default`.

        Returns
        -------
        str
            `default`.

        Raises
        ------
        ValueError
            If `default` is not in `choices`.
        """
        opts = tuple(choices) or (default,)
        if default not in opts:
            raise ValueError(f"default {default!r} is not one of {opts}")
        return self._declare(ParamSpec("choice", default, label or "choice",
                                       choices=opts), default)

    # -- collection, for the runner ---------------------------------------

    def _drain(self) -> List[ParamSpec]:
        out, self._next = self._next, []
        return out


param = _Param()


# ═══════════════════════════════════════════════════════════════════════════
#  Indicators
# ═══════════════════════════════════════════════════════════════════════════

# Take a single close series.
_CLOSE_ONLY = ("bb", "ema", "sma", "rsi", "macd", "wma")
# Take (highs, lows, closes), one value per bar.
_RANGE_BASED = ("adx", "atr", "stoch")


class _Indicators:
    """The indicators a strategy can call.

    Each returns the LATEST value rather than the whole array, and None while
    there is not enough history. That removes the two lines every strategy
    would otherwise open with -- a length check and a `[-1]` -- and it removes
    the commonest mistake, which is forgetting the length check and reading
    nan.

    Warnings
    --------
    `ta.adx`, `ta.atr` and `ta.stoch` take `bar.highs, bar.lows, bar.closes`,
    not `bar.day_high` / `bar.day_low`. All `timeperiod` / `lookback`
    arguments are counted in bars.
    """

    @staticmethod
    def _latest(arrays, want: int):
        """Last element of each returned array, or None if it is not finite."""
        out = []
        for arr in arrays:
            if arr is None or len(arr) == 0:
                return None if want == 1 else (None,) * want
            value = float(arr[-1])
            if not math.isfinite(value):
                return None if want == 1 else (None,) * want
            out.append(value)
        return out[0] if want == 1 else tuple(out)

    def bb(self, closes: Sequence[float], timeperiod: int = 20,
           nbdevup: float = 2, nbdevdn: float = 2):
        """Bollinger bands of the latest bar.

        Parameters
        ----------
        closes : sequence of float
            Close prices, oldest first.
        timeperiod : int, optional
            Window, in bars.
        nbdevup, nbdevdn : float, optional
            Band widths in standard deviations.

        Returns
        -------
        tuple
            (upper, middle, lower), or (None, None, None) until `timeperiod`
            bars have been seen.
        """
        if len(closes) < timeperiod:
            return (None, None, None)
        arrays = _talib.bb(_as_array(closes, timeperiod), timeperiod=timeperiod,
                           nbdevup=nbdevup, nbdevdn=nbdevdn)
        return self._latest(arrays, 3)

    def sma(self, closes: Sequence[float], timeperiod: int = 20):
        """Simple moving average, or None until there is enough history."""
        if len(closes) < timeperiod:
            return None
        return self._latest([_talib.sma(_as_array(closes, timeperiod),
                                        timeperiod=timeperiod)], 1)

    def ema(self, closes: Sequence[float], timeperiod: int = 20):
        """Exponential moving average, or None until there is enough history.

        Fed the last `_SETTLE * timeperiod` bars: by then the bars before them
        weigh less than 1e-8, and the cost does not grow with the run.
        """
        if len(closes) < timeperiod:
            return None
        return self._latest([_talib.ema(_as_array(closes, _SETTLE * timeperiod),
                                        timeperiod=timeperiod)], 1)

    def rsi(self, closes: Sequence[float], timeperiod: int = 14):
        """Relative strength index 0-100, or None until there is enough history."""
        if len(closes) < timeperiod + 1:
            return None
        return self._latest([_talib.rsi(_as_array(closes, _SETTLE * timeperiod),
                                        timeperiod=timeperiod)], 1)

    def macd(self, closes: Sequence[float], fastperiod: int = 12,
             slowperiod: int = 26, signalperiod: int = 9):
        """MACD of the latest bar.

        Returns
        -------
        tuple
            (macd, signal, histogram), or (None, None, None) while there are
            fewer than `slowperiod + signalperiod` bars.
        """
        need = slowperiod + signalperiod
        if len(closes) < need:
            return (None, None, None)
        arrays = _talib.macd(_as_array(closes, _SETTLE * need), fastperiod=fastperiod,
                             slowperiod=slowperiod, signalperiod=signalperiod)
        return self._latest(arrays, 3)

    def wma(self, closes: Sequence[float], timeperiod: int = 20):
        """Weighted moving average, or None until there is enough history."""
        if len(closes) < timeperiod:
            return None
        return self._latest([_talib.wma(_as_array(closes, timeperiod),
                                        timeperiod=timeperiod)], 1)

    # ------------------------------------------------------------------
    @staticmethod
    def _same_length(highs, lows, closes) -> int:
        n = len(closes)
        if len(highs) != n or len(lows) != n:
            raise ValueError(
                "highs, lows and closes must be the same length; pass "
                "bar.highs, bar.lows and bar.closes")
        return n

    def adx(self, highs: Sequence[float], lows: Sequence[float],
            closes: Sequence[float], timeperiod: int = 14):
        """Wilder's average directional index 0-100, or None until `2 * timeperiod` bars."""
        if self._same_length(highs, lows, closes) < 2 * timeperiod:
            return None
        tail = _SETTLE * 2 * timeperiod
        return self._latest([_talib.adx(_as_array(highs, tail), _as_array(lows, tail),
                                        _as_array(closes, tail), timeperiod=timeperiod)], 1)

    def atr(self, highs: Sequence[float], lows: Sequence[float],
            closes: Sequence[float], timeperiod: int = 14):
        """Average true range, in price units, or None until `timeperiod + 1` bars."""
        if self._same_length(highs, lows, closes) < timeperiod + 1:
            return None
        tail = _SETTLE * timeperiod
        return self._latest([_talib.atr(_as_array(highs, tail), _as_array(lows, tail),
                                        _as_array(closes, tail), timeperiod=timeperiod)], 1)

    def stoch(self, highs: Sequence[float], lows: Sequence[float],
              closes: Sequence[float], fastk_period: int = 5,
              slowk_period: int = 3, slowd_period: int = 3):
        """Slow stochastic of the latest bar.

        Returns
        -------
        tuple
            (slow %K, slow %D) on a 0-100 scale, or (None, None) until there
            are enough bars.
        """
        need = fastk_period + slowk_period + slowd_period - 2
        if self._same_length(highs, lows, closes) < need:
            return (None, None)
        # Every stage is a finite window, so `need` bars give the exact value.
        arrays = _talib.stoch(_as_array(highs, need), _as_array(lows, need),
                              _as_array(closes, need),
                              fastk_period=fastk_period, slowk_period=slowk_period,
                              slowd_period=slowd_period)
        return self._latest(arrays, 2)

    # ------------------------------------------------------------------

    def highest(self, closes: Sequence[float], lookback: int):
        """Highest close over the last `lookback` bars (a Donchian top)."""
        if not len(closes):
            return None
        return float(max(closes[-lookback:]))

    def lowest(self, closes: Sequence[float], lookback: int):
        """Lowest close over the last `lookback` bars (a Donchian bottom)."""
        if not len(closes):
            return None
        return float(min(closes[-lookback:]))

    def efficiency(self, closes: Sequence[float], lookback: int = 14):
        """Trend strength 0-100: how much of the path was net directional.

        Scale-free, so the same number means the same thing on any symbol and
        any bar length. A random walk sits near 100/sqrt(lookback); a clean
        trend approaches 100. This is what adx.py uses; it needs closes only,
        where `ta.adx` needs `bar.highs` and `bar.lows` as well.
        """
        if len(closes) < lookback + 1:
            return None
        window = list(closes[-lookback:])
        path = sum(abs(window[i] - window[i - 1]) for i in range(1, len(window)))
        if path <= 0:
            return 0.0
        return min(100.0, abs(window[-1] - window[0]) / path * 100.0)

    def __getattr__(self, name: str):
        raise AttributeError(
            f"ta.{name} does not exist. Available: "
            + ", ".join(sorted(_CLOSE_ONLY + _RANGE_BASED
                               + ("highest", "lowest", "efficiency"))))


# Periods of history a recursive indicator (EMA, Wilder) is fed; older bars
# no longer move its value by more than about 1e-4 of itself.
_SETTLE = 10


def _as_array(closes: Sequence[float], tail: Optional[int] = None):
    """TA-Lib wants a float array. Slice first when the indicator only needs
    the tail, so the allocation does not grow with the whole run."""
    import numpy as np
    data = closes[-tail:] if tail else closes
    return np.asarray(data, dtype=float)


ta = _Indicators()


# ═══════════════════════════════════════════════════════════════════════════
#  Where watch/plot/hold write
# ═══════════════════════════════════════════════════════════════════════════

class _Sink:
    """Collects what the current bar reported.

    A module global rather than something threaded through every call, because
    one bot is one process is one strategy -- bot_runner.run_bot takes a single
    strategy and never runs two. If that ever stops being true this has to
    become a contextvar, and the symptom would be two strategies overwriting
    each other's `watch` values.
    """

    def __init__(self) -> None:
        self.watched: Dict[str, Any] = {}
        self.plotted: Dict[str, float] = {}
        self.decision: str = "not started"


_ACTIVE: Optional[_Sink] = None


def _sink() -> _Sink:
    """The live sink, or a throwaway one.

    A throwaway rather than an error so that a strategy module can be imported
    and its functions called directly -- in a test, in a notebook, or by a
    user who just runs the file -- without the bookkeeping being set up.
    """
    global _ACTIVE
    if _ACTIVE is None:
        _ACTIVE = _Sink()
    return _ACTIVE


def _install_sink(sink: Optional[_Sink]) -> None:
    """Point watch/plot/hold at `sink`. Called only by the runner."""
    global _ACTIVE
    _ACTIVE = sink
