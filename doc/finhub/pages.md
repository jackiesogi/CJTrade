# Page by page

What every FinHub page shows, and what each number means. The screenshots are
from a backtest of ASUS (2357) from 2024-04-29 over 10 days, run by the
engine's built-in ADX bot (`Bot_B`).

Colours follow the Taiwan convention: **red is a gain, green is a loss**.
Errors are a darker red and always come with the word or the reason.

## New run

**New run** in the top bar opens the run form.

![The New run form](../assets/img/finhub/new-run.png)

| Field | Meaning |
|---|---|
| Watch list | symbols the engine publishes bars for, comma separated. A strategy joins the run only if its symbol is here. |
| Mode | `backtest`, `demo`, `paper` or `real`; see [Environments and time](environments.md). |
| Bar interval | what one bar is. Only `1m` today. |
| Days | how many calendar days a replay covers, from Start date. Ignored by paper and real. |
| Fund | the simulated account's starting cash; for real, the most the run may use. A server FinHub reuses keeps the cash it already has, and the bots size against that (the run log warns when it differs). |
| Speed | market seconds per real second within a session; `0` is as fast as possible. Ignored by paper and real. |
| Start date | first day of a replay. Empty lets the server pick (backtest picks a random day it has bars for). |

Which bots take part: every strategy of yours that is **Enabled**, has passed
**Check**, and trades a symbol in the watch list. With none, a demo,
backtest or paper run uses the engine's built-in bot instead, which trades
2357 only: if 2357 is not in the watch list, no bot starts and the run
fails. A real run with none is refused. Strategies left out are listed in the FinHub log and counted as
`skipped` in the audit line.

## Dashboard

The run in flight. Everything here comes from the engine, so it is empty
between runs.

![The dashboard near the end of a run](../assets/img/finhub/dashboard.png)

- **Subtitle**: broker, backend, symbols and length of the run.
- **Progress**: bars served out of the replay's total, with the market time
  of the latest bar, the engine's clock (`replay` or `realtime`), the session
  id that tags this run's fills, and how long the engine has been up. A live
  run has no total, so the bar fills and shows bars served.
- **Equity**: cash plus positions at the latest bar, against the run's
  initial balance. For real runs this is the run's own money only, never
  the whole account.
- **P&L**: equity minus the initial balance, and as a percentage.
- **Round trips**: closed buy-then-sell pairs, the share that made money,
  and their realised profit after commission and tax.
- **Risk gate**: `OK`, or `HALTED` with the reason when the kill switch has
  fired (equity down 25%, or the account unreadable for 5 bars running).
  *Exposure* is the capital the bots have committed: resting buys plus the
  cost of what they hold. A halted run refuses new orders until it ends.
- **Equity curve**: one point per bar. Flat stretches are nights and
  weekends, and bars where the bot held nothing.
- **Bots**: one card per bot, the same cards as the Bots page.

**Auto refresh** polls every few seconds; untick it to freeze the page while
you read it.

## Runs

Every run you started, newest first, with its result.

![The Runs page with a finished run and its log](../assets/img/finhub/runs.png)

| Column | Meaning |
|---|---|
| Status | `starting`, `running`, `finished` (the engine exited cleanly), `stopped` (you pressed Stop), `failed` (the engine exited with an error; the last lines of its output are shown under the row), or `interrupted` (FinHub restarted while the run was going) |
| Bars | bars the engine served |
| P&L | the final equity minus Fund, as last reported by the engine |

Pick a row to read its **log**: the ArenaX server's and the engine's output,
interleaved, exactly as they printed it. Tick **Follow** to keep the bottom in
view while a run is going. When a run fails at start, the reason is here, for
example `no bots started, aborting` when no bot trades a watched symbol.

Above the log are each bot's result and the run's **signals**: every buy or
sell a bot asked for, its reason and its outcome. Runs from before this
history existed do not show it.

## Bots

Every bot you have, running or not.

![The Bots page during a run](../assets/img/finhub/bots.png)

- **Strategy cards** (dashed border) are your saved strategies when they are
  not running. The square says whether it passed **Check** (green), failed
  (red), or was never checked (grey), and the line under the symbol says
  whether it will join the next run and why not.
- **Live cards** are bots the engine is running: the strategy's name, the bot
  id, the latest bar, the bot's cash, the strategy's headline values (from
  `watch()`), any orders still in flight, and the bot's last decision, which
  is the reason it gave `hold()` or the order it sent. *Built in* marks the
  engine's own bots; your strategies show *Live*, and **Stop** stops that bot
  now and asks the broker to cancel its resting orders, without selling what
  it holds. A cancel the broker refuses or never answers leaves that order
  live, and the card does not say so: check the Orders page after Stop.

Click a live card for its history:

![A bot's detail panel](../assets/img/finhub/bot-detail.png)

**Signals** lists every time the strategy asked to buy or sell in this run,
newest first, with its reason and what became of it: *Resting*, *Part
filled*, *Filled* with the average price, *Cancelled*, or *Rejected* with
why. *Not sent* is a signal that never became an order, because its size came
out 0 or an earlier order was still open; repeats on following bars are
counted on one row. The list does not depend on the run log, and the Runs
page shows the same list for a run that is over.

The panel also shows every value the strategy `watch()`es, the price with every
line it `plot()`s, and one row per bar with its market time, the bot's cash
and the reason for its decision. This is where you read *why* a bot did, or
did not, trade on a given bar.

## Positions

The ArenaX account, the same numbers as CJShell's `balance` and `lspos`.

![The Positions page](../assets/img/finhub/positions.png)

**Cash** is the account's available cash; **Market value** and **Total cost**
are the holdings at the latest price and at what they cost; **Unrealised** is
the difference. Each row is one symbol, with its average cost and return.

This is the whole account, including what every bot and your manual trades
hold. In a real run it also includes holdings from before the run.

## Orders

![The Orders page](../assets/img/finhub/orders.png)

- **The top table** is every order the ArenaX server knows about this
  session, the bots' and yours, as `lsodr` shows them: the market time it was
  placed, side, quantity, limit price and status. A resting order has a
  cancel button; **Cancel all** cancels every resting order.
- **Orders placed by hand** lists your manual orders only, with the broker's
  answer when you placed it and their status now. A status followed by `?` is
  the last one known: the server no longer lists that order, usually because
  it was restarted.

## Market

![The Market page](../assets/img/finhub/market.png)

- **Snapshot**: the latest price of each symbol at ArenaX's market time. The
  close and timestamp are this moment's; open, high and low are the trading
  day's so far.
- **Historical bars**: closed bars of one symbol from the first date
  through the last, both included, at 1m, 5m, 1h or 1d. Only bars that have closed on the
  market clock are returned, so during a replay you cannot see ahead.
- **Simulated clock**: ArenaX's market time, the timeline origin, the real
  time, the playback speed, whether the clock is paused, and whether the
  market is open. [Environments and time](environments.md#who-moves-the-clock)
  explains how to read them.

## Manual trade

An order of your own, sent straight to ArenaX.

![The Manual trade page](../assets/img/finhub/trade.png)

The order is always a limit ROD order on TSE. The quantity is in shares. On
**Auto** the whole lots go as board lots and the rest as an odd lot, so 2,500
is sent as two orders (2,000 and 500), which the Orders page shows under one
row; **Odd lot only** and **Board lot only** send one order and refuse a size
that book cannot take. No tick-size rounding is applied. **Fetch price**
shows the latest price and whether the market is open. A closed market does
not refuse the order. Placed before the open, it waits for the open. Placed
after the 13:30 close, a ROD order is past its expiry: it is cancelled that
day and never fills at the next open.

The yellow box is the point of the page: a manual order **bypasses the
engine's risk gate**, and a running bot is not told about it. Tick the
acknowledgement to enable **Place order**. Every manual order is written to
the audit log.

## Strategies

The strategy editor. It has its own page: [Writing strategies](strategies.md).

## Audit

![The Audit page](../assets/img/finhub/audit.png)

Every action that changes something: `START_RUN` (with the settings and how
many strategies joined or were skipped), `STOP_RUN`, `MANUAL_ORDER` (with the
broker's answer), `CANCEL_ORDER` and `CANCEL_ALL`. Reads are not logged.

## Environment

Which ArenaX server, backend and broker account this FinHub trades on, and
the version of every part. It is explained in
[Environments and time](environments.md#reading-the-environment-from-the-console).
The shell equivalent is `uv run cjshell -B arenax info`.
