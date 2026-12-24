# Writing strategies

A strategy is a small Python file with one required function, `on_bar`. You
write it on FinHub's **Strategies** page; each enabled, checked strategy then
runs as its own bot in every run that watches its symbol.

![The Strategies page with the Bollinger example open](../assets/img/finhub/strategies.png)

## The Strategies page

- **Your strategies** (left) lists every strategy with its symbol and when it
  was last saved. The square is its check result: green passed, red has
  errors, grey not checked yet.
- **New strategy** asks for a name, one symbol, and a template to start from:
  Bollinger mean reversion, monthly dollar-cost averaging, the ADX regime
  switch, or a nearly blank file. The symbol belongs to the strategy, because
  thresholds tuned on one stock rarely transfer to another.
- **Restore examples** brings back the three example strategies a new user
  starts with.
- **The editor** is a code editor with Python highlighting and completion
  for every name in the authoring API. *Unsaved* appears while the text
  differs from what is stored.
- **Enabled** decides whether the strategy may join a run. Switching it off
  while it runs stops its bot at once and cancels its resting orders; what it
  already holds is not sold.
- **Check** runs the static check (syntax, a missing or misshaped `on_bar`,
  wrong hook signatures, names that are never defined) and lists the
  parameters the file declares. Problems appear under the editor with their
  line number; click one to jump to it. **Save** stores the text and checks
  it in one step. A strategy joins a run only after a check has passed.
- **Delete** removes the strategy. Past runs keep the name they ran under.

The check does not call `on_bar`, but it does run the file's top level, to
collect the `param` declarations, and the editor checks on its own after a
pause in typing. Code at the top level of the file (outside any function)
therefore runs while you edit; keep it to imports and `param` lines.

A file can pass the check and still fail on bar 1;
the bot's last decision then reads `on_bar raised — ...` with the line, and
after 5 bars in a row that raise, the strategy switches itself off for the
rest of the run.

## A complete strategy

```python
from cjtrade.pkgs.strategy.authoring import *

WINDOW = param.int(20, "Bollinger window", min=5, max=500)
MIN_WIDTH = param.float(0.01, "Minimum band width", min=0.0, max=0.5)

def on_bar(bar, account):
    upper, middle, lower = ta.bb(bar.closes, WINDOW)
    if upper is None:
        return hold(f"warming up: {bar.bars_seen} of {WINDOW} bars")

    width = (upper - lower) / middle
    watch(width=width)
    plot(upper=upper, middle=middle, lower=lower)

    if width < MIN_WIDTH:
        return hold(f"squeeze: {width:.3%}")
    if bar.close <= lower and not account.holding:
        return buy(reason="lower band touch")
    if bar.close >= upper and account.holding:
        return sell(reason="upper band touch")
    return hold("inside the bands")
```

Every bar, the engine calls `on_bar` with the bar that just closed and this
bot's account. `on_bar` answers with **one decision**: `buy(...)`, `sell(...)`
or `hold("why")`. It may also return a list of decisions, or `None` (keep the
previous reason). The decision is a request: the engine's risk gate checks
it, and the broker fills it or not. The strategy never talks to the broker.

The import line is optional (the names are there without it) but keeps
editors and linters from flagging every name.

## The hooks

| Hook | Called | Required |
|---|---|---|
| `on_bar(bar, account)` | once per closed bar of the strategy's symbol | yes |
| `init()` | once, before the first bar; set up `state` here | no |
| `on_fill(fill, account)` | after one of this bot's orders executes; `account` already includes it | no |
| `on_end(account)` | once, when the run ends | no |

All four are plain functions, not `async`. The check rejects any other number
of arguments.

## `bar`: the bar that just closed

| Name | Type | Meaning |
|---|---|---|
| `bar.symbol` | str | the strategy's symbol |
| `bar.time` | datetime | when the bar closed (market time, Asia/Taipei) |
| `bar.open`, `bar.high`, `bar.low`, `bar.close` | float | this bar's prices |
| `bar.volume` | int | this bar's volume, in lots (張) |
| `bar.closes` | list of float | every close since the run began, **oldest first**, including this one: `bar.closes[-1] == bar.close` |
| `bar.opens`, `bar.highs`, `bar.lows` | list of float | the same for opens, highs and lows; always as long as `closes` |
| `bar.times` | list of datetime | when each of those bars closed; as long as `closes` |
| `bar.day_high`, `bar.day_low` | float | the trading day's high and low so far, from the bars this bot has received; not this bar's |
| `bar.volumes` | list of int | the same for volumes, in lots |
| `bar.day_open`, `bar.day_volume` | float, int | the trading day's first open and its volume so far |
| `bar.vwap` | float | the trading day's volume-weighted average price so far, by `(high + low + close) / 3` |
| `bar.prev_close` | float or None | the previous trading day's last close; `None` on the first day |
| `bar.daily_closes` | list of float | the last close of every earlier trading day, oldest first; today joins it tomorrow |
| `bar.daily_opens`, `bar.daily_highs`, `bar.daily_lows` | list of float | the open, high and low of those same days; as long as `daily_closes` |
| `bar.bars_seen` | int | `len(bar.closes)` |
| `bar.ago(n)` | float or None | the close `n` bars ago; `ago(0)` is this bar, `None` while history is shorter |

One bar is one minute: the engine replays 1m bars. A window of 20 is 20
minutes. Before the first bar the engine fills the history with up to 300
earlier bars, when the broker has them; `on_bar` is not called for those.

A replay starts at 09:00, so `day_high` and `day_low` cover the whole day. A
paper or real run started mid-session does not: on its first day they start
from the first bar it received, so a breakout against `day_high` compares
with a level lower than the day's real high.

## `account`: what this bot has

| Name | Type | Meaning |
|---|---|---|
| `account.cash` | float | this bot's cash |
| `account.equity` | float | that cash plus this bot's shares at the latest close |
| `account.shares` | int | shares **this bot** holds: those it was assigned at start plus what it bought, less what it sold |
| `account.avg_cost` | float | the average cost of those shares |
| `account.holding` | bool | `shares > 0` |
| `account.market_value` | float | `shares * avg_cost`, at cost rather than the current price |
| `account.budget` | float | the cash this bot was given when the run started |
| `account.start_value` | float | `budget` plus the assigned shares at their cost |
| `account.initial_shares` | int | shares assigned to this bot at start |
| `account.pnl`, `account.pnl_pct` | float | `equity - start_value`, and that as a fraction of `start_value` |
| `account.unrealised_pnl` | float | `(latest close - avg_cost) * shares`, before costs |
| `account.pending` | str or None | `"BUY"` or `"SELL"` while one of this bot's orders has not resolved |
| `account.entry_time` | datetime or None | when a fill opened the current position; `None` when flat or for assigned shares |

Everything in `account` is this bot's SubAccount, never the whole brokerage
account: a bot cannot sell shares another bot bought, or that you hold and
did not assign to it. Its budget is its share of the run's fund, so size
with `account.budget` or `account.cash` rather than a number written into
the strategy, and the same file works whatever the bot is given.

`cash` changes when this bot hears about one of its own orders; a resting
buy is not deducted until it fills. While `pending` is set, a new `buy()` or
`sell()` in the same symbol is skipped, so `pending` is how a strategy tells
"waiting for my order" from "nothing to do".

`account` is a snapshot. Assigning to it changes nothing; to remember a
value, use `state`.

## Decisions

| Call | Asks for |
|---|---|
| `buy()` | as many shares as the risk budget allows: 20% of `account.equity` at this bar's close |
| `buy(100)` | exactly 100 shares |
| `buy(2000)` | exactly 2,000 shares, sent as 2 board lots |
| `buy(amount=10_000)` | about NT$10,000 worth, whole shares, rounded down |
| `buy(price=250.0)` | a limit at 250 instead of this bar's close (combine with any of the above) |
| `sell()` | everything this bot holds |
| `sell(50)` | exactly 50 shares |
| `hold("reason")` | nothing this bar, and why |

Every order is a limit ROD order, priced at the bar's close unless you pass
`price=`. Sizes are always shares. Whole lots of 1,000 go to the board-lot
(整股) book and the rest as an intraday odd lot (盤中零股), so a size one order
cannot carry goes out as several: `buy(2500)` sends 2,000 as board lots and
500 as an odd lot, and the bot hears one result for the whole request.
`lot="board"` or `lot="odd"` sends it all to one book; a size that book cannot
take (`buy(1500, lot="board")`) is refused, and the last decision says why.
`reason="..."` on `buy` or `sell` is shown in
the bot's history and the run log. A decision whose size comes out as 0 (not
enough cash for one share, or `sell()` with nothing held) is dropped, and the
last decision says so.

Always give `hold` a reason. It is what the bot's card and history show for
every quiet bar, and the only way to tell "warming up" from "squeeze" from
"already holding" when you read a run afterwards.

The risk gate may still refuse a decision: at most 3 orders per bar, no
identical order within 3 bars, no buy past the bot's share of the fund, and
nothing at all once the kill switch has fired. A refusal reaches the bot as a
rejected order, and the run log line from `engine.risk` says why.

## Indicators: `ta`

Each returns the **latest** value only. Until there are enough bars, a
single-value indicator returns `None`, and `ta.bb`, `ta.macd` and `ta.stoch`
return a tuple of `None`s, such as `(None, None, None)`. That tuple is not
`None` itself, so unpack it and check an element:

```python
upper, middle, lower = ta.bb(bar.closes, 20)
if upper is None:                     # not: if ta.bb(...) is None
    return hold("warming up")
```

| Call | Returns |
|---|---|
| `ta.sma(bar.closes, 20)`, `ta.ema(...)`, `ta.wma(...)` | a moving average |
| `ta.rsi(bar.closes, 14)` | RSI, 0-100 |
| `ta.bb(bar.closes, 20, nbdevup=2, nbdevdn=2)` | `(upper, middle, lower)` |
| `ta.macd(bar.closes, 12, 26, 9)` | `(macd, signal, histogram)` |
| `ta.highest(bar.closes, n)`, `ta.lowest(bar.closes, n)` | the highest or lowest close of the last `n` bars |
| `ta.efficiency(bar.closes, 14)` | trend strength 0-100: net move over path length |
| `ta.adx(bar.highs, bar.lows, bar.closes, 14)` | ADX, 0-100 |
| `ta.atr(bar.highs, bar.lows, bar.closes, 14)` | average true range, in price units |
| `ta.stoch(bar.highs, bar.lows, bar.closes, 5, 3, 3)` | `(slow %K, slow %D)` |

`ta.highest` and `ta.lowest` are the exception: they never return `None`
once there is one bar, and use however many bars there are when fewer than
`n`. When a rule needs the full window, check `bar.bars_seen >= n` first.

`ta.adx`, `ta.atr` and `ta.stoch` take this bar's highs and lows
(`bar.highs, bar.lows`), never `bar.day_high` / `bar.day_low`. `math` and
`datetime` are available too.

## Remembering things: `state`

```python
def on_bar(bar, account):
    state.touches = (state.touches or 0) + 1
```

`state` keeps values from bar to bar. An attribute never set reads as `None`,
so the first bar can read before it writes. It is cleared at the start of
every run.

## Showing things: `watch` and `plot`

- `watch(name=value, ...)` shows numbers or text in the bot's detail panel,
  updated every bar. The bot's card shows only these names, when watched:
  `regime`, `volatility`, `signals_emitted`, `upper_touches`, `lower_touches`
  and `mid_crossings`. A name that clashes with a built-in one
  (`bars_seen`, `own_shares`, ...) is shown with a `w_` prefix.
- `plot(name=value, ...)` adds a point to a line drawn over the price chart in
  the bot's detail panel. Numbers only.

Neither affects trading.

## Parameters: `param`

```python
WINDOW = param.int(20, "Bollinger window", min=5, max=500)
STOP = param.float(0.03, "Stop loss", min=0.0, max=0.5)
TRAIL = param.bool(False, "Trailing stop")
MODE = param.choice("fast", "Mode", choices=["fast", "slow"])
```

Each call declares a tunable value and returns its default, so the file is
ordinary Python. **Check** lists the declared parameters with their bounds
under the editor. FinHub runs a strategy with its defaults; to change one,
edit the default in the file and save.

## What the editor completes

Type `bar.`, `account.` or `ta.` and the editor lists what is available,
with a one-line description. That list is exactly the supported API: a name
that is not on it is not part of what a strategy may rely on.

!!! warning "Strategies are code that runs on this machine"
    The narrow API keeps a strategy from reaching the broker by accident,
    and every order goes through the risk gate. It is not a sandbox: the file
    is Python and can import anything. Only run strategies you trust, and do
    not give FinHub accounts to people you would not give a shell.
