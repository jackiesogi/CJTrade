"""SubAccount: one bot's share of the brokerage account (#83).

Each bot trades against its own budget, cash, holdings and fills. It can
only spend its own cash and sell shares it bought (or was assigned), and its
P&L is its own. The brokerage account is still one account: this is
bookkeeping inside the engine, which is the only process that places orders.

Usage::

    sub = SubAccount("Bot_C", budget=200_000)
    reason = sub.admit(order)            # None, or why it is refused
    sub.hold(order.id, order)            # reserve until it resolves
    sub.on_executed(order.id, order, qty_total=10, value_total=2400.0)
    sub.release(order.id)                # filled, cancelled or rejected
    sub.summary({"2317": 245.0})

RunAccounts is the run: its SubAccounts plus any cash no bot was given.
"""
import math
import threading
from datetime import datetime

from cjtrade.pkgs.brokers.account_client import AccountState
from cjtrade.pkgs.models.cost import CostModel
from cjtrade.pkgs.models.order import Order
from cjtrade.pkgs.models.order import OrderAction
from cjtrade.pkgs.models.order import PriceType
from cjtrade.pkgs.models.position import Position


class SubAccount:
    """One bot's budget, cash, holdings and fills.

    Parameters
    ----------
    name : str
        The bot it belongs to.
    budget : float
        Starting cash.
    costs : CostModel, optional
        Commission and tax, the same formula ArenaX settles with.
    holdings : dict, optional
        Shares assigned at start, ``{symbol: (quantity, avg_cost)}``.

    Every method takes the lock: placements and refreshes run as separate
    tasks, and a cancel can settle an order on another path.
    """

    def __init__(self, name: str, budget: float, costs: CostModel | None = None,
                 holdings: dict[str, tuple[int, float]] | None = None):
        self.name = name
        self.budget = float(budget)
        self._costs = costs or CostModel()
        self._lock = threading.Lock()
        self._cash = float(budget)
        # symbol -> [quantity, avg cost, basis]; basis includes buy commission
        self._held: dict[str, list] = {}
        for symbol, (qty, cost) in (holdings or {}).items():
            if int(qty) > 0:
                self._held[symbol] = [int(qty), float(cost), int(qty) * float(cost)]
        self.assigned = {s: h[0] for s, h in self._held.items()}   # shares given at start
        self.start_value = self.budget + sum(h[2] for h in self._held.values())
        self._resting: dict[str, Order] = {}              # order id -> order, reserved
        self._booked: dict[str, tuple[int, float]] = {}   # order id -> (qty, value) booked
        self._realised = 0.0
        self._round_trips = 0
        self.fills: list[dict] = []

    # ── reads ────────────────────────────────────────────────────────────────

    @property
    def cash(self) -> float:
        """Cash after every execution booked; resting buys are not deducted."""
        with self._lock:
            return self._cash

    def held(self, symbol: str) -> int:
        with self._lock:
            return self._held.get(symbol, [0])[0]

    def booked(self, order_id: str) -> int:
        """Quantity of `order_id` booked so far."""
        with self._lock:
            return self._booked.get(order_id, (0, 0.0))[0]

    def booked_value(self, order_id: str) -> float:
        """What the booked quantity of `order_id` executed for, before costs."""
        with self._lock:
            return self._booked.get(order_id, (0, 0.0))[1]

    def buy_cost(self, price: float, quantity: int) -> float:
        """What buying takes from cash, commission included."""
        notional = price * quantity
        return notional + self._costs.calc_commission(notional)

    def _unbooked(self, order_id: str, order: Order) -> int:
        return order.quantity - self._booked.get(order_id, (0, 0.0))[0]

    def _reserved_cash(self) -> float:
        return sum(self.buy_cost(o.price, q) for oid, o in self._resting.items()
                   if o.action == OrderAction.BUY and (q := self._unbooked(oid, o)) > 0)

    def _offered(self, symbol: str) -> int:
        return sum(max(self._unbooked(oid, o), 0) for oid, o in self._resting.items()
                   if o.action == OrderAction.SELL and o.product.symbol == symbol)

    @property
    def reserved(self) -> float:
        """Cash held back for resting buys, commission included."""
        with self._lock:
            return self._reserved_cash()

    # ── orders ───────────────────────────────────────────────────────────────

    def admit(self, order: Order, parts: list[int] | None = None) -> str | None:
        """Why this order must not be sent, or None.

        Limit orders with a positive, finite price only, so the price bounds
        what a buy costs. A buy must fit the cash left after resting buys; a
        sell must be of shares held and not already offered. `parts` are the
        quantities it goes out as when split; each pays its own commission.
        """
        if (order.price_type != PriceType.LMT or not isinstance(order.price, (int, float))
                or not math.isfinite(order.price) or order.price <= 0):
            return ("only limit orders with a positive, finite price, so the "
                    "budget bounds what they cost")
        if order.quantity <= 0:
            return "quantity must be positive"
        symbol = order.product.symbol
        with self._lock:
            if order.action == OrderAction.SELL:
                sellable = self._held.get(symbol, [0])[0] - self._offered(symbol)
                if order.quantity > sellable:
                    return (f"{self.name} holds {max(sellable, 0)} sellable {symbol}; "
                            f"shares it did not buy are not its to sell")
                return None
            left = self._cash - self._reserved_cash()
            need = sum(self.buy_cost(order.price, q) for q in (parts or [order.quantity]))
            if need > left:
                return (f"{self.name} has {left:,.0f} of its budget left; this buy "
                        f"needs {need:,.0f} with commission")
            return None

    def hold(self, order_id: str, order: Order) -> None:
        """Reserve cash or shares for `order` until release()."""
        with self._lock:
            self._resting[order_id] = order

    def rekey(self, old_id: str, new_id: str) -> None:
        """The broker answered with its own id for an order held under ours."""
        if old_id == new_id:
            return
        with self._lock:
            if old_id in self._resting:
                self._resting[new_id] = self._resting.pop(old_id)
            if old_id in self._booked:
                self._booked[new_id] = self._booked.pop(old_id)

    def release(self, order_id: str) -> None:
        """The order is done; what it did not execute is free again."""
        with self._lock:
            self._resting.pop(order_id, None)

    def on_executed(self, order_id: str, order: Order, qty_total: int,
                    value_total: float, when: datetime | None = None) -> int:
        """Book the part of `order` executed beyond what is already booked.

        `qty_total` and `value_total` are cumulative (a listing's numbers), so
        whole fills and partial fills go through the same path. Returns the
        quantity newly booked.
        """
        with self._lock:
            done_qty, done_value = self._booked.get(order_id, (0, 0.0))
            if qty_total <= done_qty:
                return 0
            self._booked[order_id] = (qty_total, value_total)
            self._book(order.action.value, order.product.symbol,
                       qty_total - done_qty, value_total - done_value, when)
            return qty_total - done_qty

    def _book(self, action: str, symbol: str, quantity: int, value: float,
              when: datetime | None) -> None:
        """Commission per booking with its minimum, as ArenaX charges per fill."""
        price = value / quantity
        commission = self._costs.calc_commission(value)
        tax = 0.0
        held = self._held.get(symbol)
        if action == "BUY":
            self._cash -= value + commission
            if held is None:
                self._held[symbol] = [quantity, price, value + commission]
            else:
                qty = held[0] + quantity
                held[1] = (held[0] * held[1] + value) / qty
                held[0], held[2] = qty, held[2] + value + commission
        else:
            tax = self._costs.calc_tax(value, "SELL", symbol)
            proceeds = value - commission - tax
            self._cash += proceeds
            if held is not None:
                sold = min(quantity, held[0])
                basis = held[2] * sold / held[0]
                self._realised += proceeds - basis
                held[0] -= sold
                held[2] -= basis
                if held[0] <= 0:
                    del self._held[symbol]
                    self._round_trips += 1
        self.fills.append({
            "time": (when or datetime.now()).isoformat(), "symbol": symbol,
            "action": action, "quantity": quantity if action == "BUY" else -quantity,
            "price": round(price, 4), "commission": commission, "tax": tax,
            "bot_id": self.name,
        })

    # ── valuation ────────────────────────────────────────────────────────────

    def positions(self, prices: dict[str, float]) -> list[Position]:
        """Holdings marked at `prices`, or at cost where a symbol has none."""
        with self._lock:
            out = []
            for symbol, (qty, cost, _basis) in self._held.items():
                price = prices.get(symbol) or cost
                out.append(Position(symbol=symbol, quantity=qty, avg_cost=cost,
                                    current_price=price, market_value=price * qty,
                                    unrealized_pnl=(price - cost) * qty))
            return out

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + sum(p.market_value for p in self.positions(prices))

    def exposure(self) -> float:
        """Capital committed: resting buys plus the cost of what is held."""
        with self._lock:
            return self._reserved_cash() + sum(h[2] for h in self._held.values())

    def summary(self, prices: dict[str, float]) -> dict:
        """Budget, cash, equity and P&L, for the status API."""
        positions = self.positions(prices)
        with self._lock:
            cash, reserved = self._cash, self._reserved_cash()
            basis = sum(h[2] for h in self._held.values())
            realised, trips, fills = self._realised, self._round_trips, len(self.fills)
        value = sum(p.market_value for p in positions)
        equity = cash + value
        return {
            "budget": round(self.budget, 2), "start_value": round(self.start_value, 2),
            "cash": round(cash, 2),
            "reserved": round(reserved, 2), "equity": round(equity, 2),
            "pnl": round(equity - self.start_value, 2),
            "realised_pnl": round(realised, 2),
            "unrealised_pnl": round(value - basis, 2),
            "fills": fills, "round_trips": trips,
            "positions": [p.to_dict() for p in positions],
        }


class RunAccounts:
    """The run's numbers: the sum of its SubAccounts plus unallocated cash.

    The account is read for prices only. Shares in the account that no
    SubAccount holds are not the run's, whatever the backend.
    """

    def __init__(self, accounts: dict[str, SubAccount], unallocated: float = 0.0):
        self.accounts = accounts
        self.unallocated = float(unallocated)

    def of(self, bot_id: str) -> SubAccount | None:
        return self.accounts.get(bot_id)

    @property
    def budget(self) -> float:
        return sum(a.budget for a in self.accounts.values()) + self.unallocated

    @staticmethod
    def prices(state: AccountState) -> dict[str, float]:
        return {p.symbol: p.current_price for p in state.positions if p.current_price}

    def cash(self, state: AccountState | None = None) -> float:
        return sum(a.cash for a in self.accounts.values()) + self.unallocated

    def positions(self, state: AccountState) -> list[Position]:
        """Holdings summed across SubAccounts, one Position per symbol."""
        merged: dict[str, Position] = {}
        for acct in self.accounts.values():
            for p in acct.positions(self.prices(state)):
                have = merged.get(p.symbol)
                if have is None:
                    merged[p.symbol] = p
                    continue
                qty = have.quantity + p.quantity
                have.avg_cost = (have.avg_cost * have.quantity + p.avg_cost * p.quantity) / qty
                have.quantity, have.market_value = qty, have.market_value + p.market_value
                have.unrealized_pnl = have.unrealized_pnl + p.unrealized_pnl
        return list(merged.values())

    def equity(self, state: AccountState) -> float:
        return self.cash() + sum(p.market_value for p in self.positions(state))

    @property
    def fills(self) -> list[dict]:
        return sorted((f for a in self.accounts.values() for f in a.fills),
                      key=lambda f: f["time"])

    def held(self, symbol: str) -> int:
        return sum(a.held(symbol) for a in self.accounts.values())

    def summaries(self, state: AccountState | None) -> dict[str, dict]:
        prices = self.prices(state) if state is not None else {}
        return {bot: a.summary(prices) for bot, a in self.accounts.items()}

    def drift(self, start: AccountState, now: AccountState) -> list[str]:
        """How the account moved differently from the SubAccounts since `start`.

        Only meaningful where nothing but this run trades the account (every
        backend but real). Cash is compared to the cent and holdings per
        symbol; an empty list means they agree.
        """
        out = []
        moved = now.balance - start.balance
        booked = self.cash() - self.budget
        if abs(moved - booked) > 0.01:
            out.append(f"cash moved {moved:,.2f} at the broker, {booked:,.2f} in the SubAccounts")
        before = {p.symbol: p.quantity for p in start.positions}
        after = {p.symbol: p.quantity for p in now.positions}
        assigned: dict[str, int] = {}
        for acct in self.accounts.values():
            for symbol, qty in acct.assigned.items():
                assigned[symbol] = assigned.get(symbol, 0) + qty
        for symbol in sorted(set(before) | set(after) | {p.symbol for p in self.positions(now)}):
            delta = after.get(symbol, 0) - before.get(symbol, 0)
            mine = self.held(symbol) - assigned.get(symbol, 0)
            if delta != mine:
                out.append(f"{symbol}: {delta:+d} at the broker, {mine:+d} in the SubAccounts")
        return out
