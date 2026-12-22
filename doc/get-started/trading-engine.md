# Run the trading engine

The [oneshot backtest](backtesting.md) is fast but simplified. The trading
engine, `cjtrade`, runs strategies as they run live: minute by minute, on
ArenaX's clock, with real order matching. This page replays a week of
1-minute bars for one stock offline and walks through the report.

## What the engine does

```mermaid
flowchart TB
    subgraph E["cjtrade (main process)"]
        direction TB
        R["Risk gate"]
        K["Replay clock"]
        CL["Broker connection"]
    end
    subgraph Bots["Bots, one process and one symbol each"]
        direction TB
        B1["Bot_B · 2357"]
        B2["Bot_U · your strategy file"]
    end
    K -- "newest closed bar" --> B1 & B2
    B1 & B2 -- "buy / sell / hold" --> R
    R -- "orders that pass" --> CL
    CL <-- "orders, fills, account" --> AX["ArenaX"]
```

Per bar:

```mermaid
sequenceDiagram
    participant Clock as Replay clock
    participant Main as cjtrade (main)
    participant Bot as Bot
    participant AX as ArenaX
    Clock->>Main: next bar time
    Main->>AX: closed bars up to that time
    Main->>Bot: newest closed bar
    Bot-->>Main: buy / sell / hold
    Main->>Main: risk gate check
    Main->>AX: place order (if it passes)
    Main->>AX: refresh open orders and account
    Main-->>Bot: fills
    Note over Main,Bot: waits for every bot before the next bar
```

- Each strategy runs as a **bot** in its own process, on one symbol.
- Bots never talk to the broker. They answer the main process, which checks
  each order against the bot's **SubAccount** (its own budget, cash and
  shares) and the **risk gate** (at most 3 orders per bar, a stop at a 25%
  drawdown of the run) before sending it.
- The engine waits for every bot before advancing, so a replay produces the
  same orders on every run, at any speed.

The set of bots is `BOT_ROSTER` in
[`src/cjtrade/apps/CJTrade/config.py`](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/CJTrade/config.py).
The default is one bot, `Bot_B`, trading `2357` (ASUS) with an ADX regime
strategy. To replace it with your own file, see
[Run your own strategy](#run-your-own-strategy).

## Step 1: download the prices

Fetch three weeks of 1-minute bars for 2357 into a file. This is the only
step that needs the network:

```sh
uv run preload-prices --data=cache:prices.db,yfinance --symbols 2357 --start 2026-11-02 --end 2026-11-21 --interval 1m,1d
```

The window must fall within the last 30 days, the limit of Yahoo Finance,
the free minute-bar source.

Expected output:

```text
2357 1m: 3639 bars over 15 days (2026-11-02 09:01 .. 2026-11-20 13:25)
2357 1d: 15 bars over 15 days (2026-11-02 09:00 .. 2026-11-20 09:00)
3654 bars in prices.db
```

## Step 2: start ArenaX on that file

In a separate terminal:

```sh
CJTRADE_OFFLINE=1 uv run arenaxd --backend=backtest --data=cache:prices.db --start-date=2026-11-03 --initial-balance=1000000
```

| Part | Meaning |
|---|---|
| `CJTRADE_OFFLINE=1` | no network; any download attempt fails |
| `--backend=backtest` | replay mode; listens on port **8802**, which the engine expects |
| `--data=cache:prices.db` | read prices only from the file |
| `--start-date=2026-11-03` | the day the replay starts; it must have bars in the file |
| `--initial-balance=1000000` | simulated account starts with NT$1,000,000 (default 100,000) |

Wait for `sim env started` (a few seconds). If the file has no bars on the
start date, arenaxd stops at once and says so instead.

## Step 3: run the engine

In a second terminal:

```sh
uv run cjtrade --broker=arenax --backend=backtest --watch-list=2357 --fund=1000000 --days=5 --start-date=2026-11-03 --speed=0
```

| Option | Meaning |
|---|---|
| `--broker=arenax` | trade on ArenaX |
| `--backend=backtest` | connect to the `backtest` server on port 8802 (`demo` is 8801, `paper` 8803) |
| `--watch-list=2357` | symbols to feed; every bot's symbol must be listed |
| `--fund=1000000` | capital the bots size orders against |
| `--days=5` | number of days to replay |
| `--start-date=2026-11-03` | first day; omit for a random day |
| `--speed=0` | unpaced; `60` is one market minute per wall-clock second |

!!! tip "Leave options out to be asked"
    The engine prompts in the terminal for any omitted option, with
    defaults pre-filled, and remembers the answers for the next run.

Expected output (shortened):

```text
[INF] ... engine: broker=arenax backend=backtest clock=replay symbols=2357 fund=1000000 days=5
[INF] ... engine.clock: replay: 961 bars, 2026-11-03 09:01:00 .. 2026-11-06 13:25:00, flat out (no pacing)
[INF] ... engine: spawned Bot_B (bot_b.py, 2357)
[INF] ... bot.Bot_B: started (2357) strategy=ADX_Adaptive
[INF] ... engine: Let's take the time machine back to 2026-11-03 09:01 🚀
[INF] 2026-11-03T09:34:00 engine: FILLED BUY 2357 x218/218 px=915.0 for Bot_B (resolved on refresh) balance=800246
[INF] 2026-11-03T10:04:00 engine: FILLED SELL 2357 x218/218 px=908.0 for Bot_B (resolved on refresh) balance=997314
...
[INF] 2026-11-06T13:25:00 engine: replay done: 960 bars in 12.6s (76 bars/s)
==================================================
  Backtest Summary
==================================================
  PnL (Total)  :      -76,768.08  (-7.68%)
  Total fills  : 13
  Max drawdown : -7.21%
  Round trips  : 9  (win 0 / loss 9,  win rate 0.0%)
  ...
[INF] ... engine.report: result saved: .../reports/engine_be329ab8.pkl
HTML saved -> .../reports/engine_be329ab8.html
```

Notes:

- `replay: 961 bars` is four trading days of 1-minute bars. `--days=5`
  counts calendar days (3 to 7 November), and the 7th is a Saturday.
- `@2026-11-03 09:34` is the event's *market* time; the bracketed field at
  the start of the line is wall-clock time.
- `FILLED BUY 2357 x218/218 px=915.0`: 218 of 218 shares filled at 915.
- The summary has the same lines as the [oneshot report](backtesting.md#read-the-summary).
  This run lost money; the default bot did not suit that week.
- The result is saved as a `.pkl` file and an HTML report; both paths are
  printed.

During a run, status (bots, positions, recent orders) is served at
<http://127.0.0.1:8898/status>.

Stop the ArenaX server with Ctrl+C when done.

## Step 4: look into a run with `insight`

`insight` joins a run's result with the prices for the same period and
writes a diagnostic report:

```sh
uv run insight --list      # every run on this machine
uv run insight             # the most recent one
```

Expected output:

```text
1 run(s) in .../reports:
  be329ab8                                 engine   2026-11-27 15:21     40,893 bytes

Run be329ab8 — 13 fill(s), 9 round trip(s), net -76,768.08
  Sharpe -10.754 · Sortino -10.147 · CAGR -99.81% · max drawdown -7.21%
  report  .../reports/engine_be329ab8.insight.md
  json    .../reports/engine_be329ab8.insight.json
```

The `.insight.md` file has the full write-up. Annualised figures such as
CAGR are not meaningful over a run this short.

## Run your own strategy {#run-your-own-strategy}

To run a strategy file from [Write a strategy](strategy.md) as a bot, list it
in a *roster* file, `roster.json`:

```json
[
  {"bot_id": "Bot_U", "script": "bot_custom.py", "symbol": "2357",
   "extra": ["/absolute/path/to/my_strategy.py"]}
]
```

- `bot_id`: any name; it appears in the logs.
- `script`: `bot_custom.py`, the bot that runs a strategy file.
- `symbol`: the traded stock; it must also be in `--watch-list`.
- `extra`: the **absolute** path of the strategy file.
- `budget` (optional): the bot's starting cash. Bots without one share what
  is left of the run's money evenly.
- `holdings` (optional): shares already in the account the bot may trade,
  `{"2357": 1000}`, at the account's cost.

Then add `--roster=roster.json` to the command in step 3.

Each bot trades its own **SubAccount**: it can spend only its budget and
sell only shares it bought or was given in `holdings`. Shares nobody was
given are outside every bot, on every backend. The run's equity, kill switch
and report are the sum of the SubAccounts, and on a simulated account the
engine logs an error if the broker's cash or shares stop matching them.

## Other modes

| `--backend` | ArenaX started with | Clock |
|---|---|---|
| `backtest` | `uv run arenaxd --backend=backtest` | replays a chosen period, paced by `--speed` |
| `demo` | `uv run arenaxd` | the demo server's own accelerated clock |
| `paper` | `uv run arenaxd --backend=paper` | real clock, during market hours, live Sinopac prices |

The [FinHub web UI](shell-and-finhub.md#finhub) starts ArenaX and the engine
and shows the same run in a browser:

![A run in FinHub's dashboard](https://raw.githubusercontent.com/jackiesogi/CJTrade/master/doc/assets/img/finhub/dashboard.png)

Next: [CJShell and FinHub](shell-and-finhub.md).
