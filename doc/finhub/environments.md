# Environments and time

Every FinHub run trades against one ArenaX server. Which **backend** that
server runs decides where prices come from, whose money moves, and who moves
the clock. This page explains the four backends, what to start before each,
how the clock behaves during and after a run, and how to tell from the
console which situation you are in.

## The four modes at a glance

| Mode | Prices | Account | Clock | Who starts ArenaX |
|---|---|---|---|---|
| `demo` | a recent day, replayed (yfinance) | simulated, fresh | replayed by the engine | FinHub |
| `backtest` | any period, replayed | simulated, fresh | replayed by the engine | FinHub |
| `paper` | live, from Sinopac | simulated, fresh | the wall clock | FinHub |
| `real` | live, from Sinopac | **your real Sinopac account** | the wall clock | **you** |

FinHub talks to ArenaX on one port for every mode, `FINHUB_ARENAX_PORT`
(default `8802`). If a server is already listening there, FinHub reuses it
instead of starting one, but only if it runs the same backend as the run you
asked for; otherwise the run is refused with the reason.

## Before each mode

Every mode starts the same way: `uv run finhub`, sign in, **New run**. What
differs is what has to be in place first.

### demo

Nothing to prepare. FinHub starts `arenaxd --backend=demo`, which reads 1m
bars from the price cache and then yfinance, so it needs internet access.
yfinance keeps about 30 days of 1m bars: leave **Start date** empty (the
server picks a recent day) or pick a day inside the last month.

### backtest

FinHub starts `arenaxd --backend=backtest`. Its preset reads prices from the
cache, then **Sinopac**, then yfinance. A Sinopac price source logs in to your
real Sinopac account. It never places an order there, but it needs your
credentials and uses your API quota.

To backtest without Sinopac, fill a price file once and point ArenaX at it.
FinHub passes its environment to the server it starts, so set `AX_DATA` where
you start FinHub:

```sh
# once: copy the bars you need into a file. yfinance keeps only the last ~30
# days of 1m bars, so replace YYYY-MM-DD with a date inside that window; older
# windows need a Sinopac source or a cache that already holds them
uv run preload-prices --data=cache:~/cjtrade-exp.db,yfinance --symbols 2357 --start YYYY-MM-DD

# every time: FinHub, whose ArenaX reads only that file
AX_DATA=cache:~/cjtrade-exp.db CJTRADE_OFFLINE=1 uv run finhub
```

Then pick a **Start date** the file covers. FinHub asks the server to load
`Days + 1` days from it.

### paper

Needs Sinopac credentials (`bash scripts/gen_config.sh sinopac`, then fill in
the keys). FinHub starts `arenaxd --backend=paper`: live prices from Sinopac,
orders matched on a simulated account that starts with the run's **Fund**.
Nothing is sent to Sinopac.

### real

Places **real orders on your Sinopac account**. Three things must be true
before FinHub lets you start one:

1. Your FinHub user name is in `FINHUB_REAL_TRADING_USERS` (in
   `<config dir>/finhub.env`). The Environment page shows *Real runs for you:
   not allowed* until it is.
2. You started the real ArenaX server yourself, on FinHub's ArenaX port.
   FinHub never starts one:
   ```sh
   I_UNDERSTAND_REAL_TRADING_RISKS=y uv run arenaxd --backend=real --port=8802
   ```
3. At least one of your strategies is **Enabled**, has passed **Check**, and
   trades a symbol in the run's watch list. A real run never falls back to
   the engine's built-in bots.

In the run form you also tick the confirmation box. **Fund** is the most the
run may spend: the run uses the smaller of Fund and the account's cash at the
moment it starts, and counts every bot's cash, the risk gate and the report
against that. A real run can only sell shares it bought itself; shares you
held before the run are invisible to its bots.

## Who moves the clock {#who-moves-the-clock}

There are two clocks, and the console shows both:

- **ArenaX's market time**: the moment the broker thinks it is. It is the
  clock in the top bar, and the *Simulated clock* panel on the Market page
  shows it in detail (market time, timeline origin, playback speed, paused).
- **The engine's clock**: how the run steps through bars. The Dashboard shows
  it as *Clock*: `replay` or `realtime`.

### During a replay run (demo, backtest)

1. FinHub starts the server with the run's **Speed** and **Start date**. Its
   own clock starts running at once.
2. The engine moves the server's timeline to the run's Start date, then
   **pauses** the server clock. From here on the engine alone moves it: it
   publishes a bar to the bots, waits for every bot to answer, then steps the
   server clock to the next bar. This is what makes two runs over the same
   bars give the same orders.
3. **Speed** is market seconds per real second *within a session*: at 600 a
   1m bar takes 0.1 s. A night or a weekend costs one bar, so a run finishes
   faster end to end than the number suggests. `0` means as fast as possible.
   The engine currently accepts only 0, 0.5, 1, 2, 5, 10, 30, 60, 120, 600,
   1200, 3000, 6000, 12000 and 30000; any other value fails at start with
   `argument --speed: must be one of ...` in the run log.

While it runs, the Market page shows *Paused: yes* and the market time
advances one bar at a time.

### When a replay run ends

The engine cancels every order of the run that is still resting, writes its
report, and **hands the clock back** to the server: the server clock resumes
from the run's last bar, at the server's own playback speed. What happens
next depends on who started the server:

- **FinHub started it** (the normal case): FinHub stops it right after the
  engine exits. Positions, Orders and Market then say no ArenaX server is
  answering, and the next run starts on a fresh account.
- **You started it and FinHub reused it**: the server keeps running. Its
  clock moves on from the run's last bar (skipping nights and weekends when
  `skip_non_trading_hours` is on), and the account keeps the run's cash and
  positions. You can go on trading by hand in that replayed market; resting
  orders fill or expire as the clock passes them. A later run on the same
  server moves the timeline to *its* Start date but keeps the account.

Every order the bots and the Manual trade page place is a limit ROD order
(bots trade intraday odd lots). A ROD order that has not filled expires at
that day's 13:30 close.

### Paper and real

The clock is the wall clock. The Dashboard shows *Clock: realtime*, nothing
ever pauses it, and **Days** and **Speed** do not apply: the run goes on
until you press **Stop run**. Outside trading hours the engine holds the feed
(the run log says `market closed, holding feed`) and the bots wait.

## Reading the environment from the console {#reading-the-environment-from-the-console}

The **Environment** page answers "what am I trading on right now".

![The Environment page during a backtest run](../assets/img/finhub/environment.png)

- **The banner** is the verdict, most serious first: *Backtest: replayed
  prices, simulated account. No real money.*; *Paper: live Sinopac prices,
  orders on a simulated account*; or a red line naming the Sinopac account
  for a real backend. A red line also appears when two parts disagree, for
  example an engine bound to a different ArenaX process.
- **ArenaX server**: its URL, backend, whether it is running, and its
  *Instance* id.
- **Engine (run in flight)**: the run's backend, symbols and session.
  *Bound to ArenaX* must equal the server's *Instance*: the engine refuses
  orders on any other server process, so a mismatch means the server was
  replaced mid-run.
- **FinHub**: where its database and run logs are, and whether you may start
  real runs.

The settings table says how the server was started and where each value came
from (a flag FinHub passed, an `AX_` environment variable, the backend's
preset file, or the built-in default):

![ArenaX settings and where each came from](../assets/img/finhub/environment-settings.png)

For the clock, read these rows: `speed` (the server's own playback speed,
which is what the clock runs at once a run hands it back), `start_date`,
`skip_non_trading_hours`, `preload_days` and `data` (where bars come from).
`account_start` says whether the account began `fresh`, from Sinopac
(`live`), or from a saved snapshot.

To see the clock itself, open **Market**: *Paused: yes* means an engine is
stepping it; *Paused: no* with a market time that moves means the server is
running on its own.

## What a bot sees, and what you see

| | A bot (your strategy) | You, in the console |
|---|---|---|
| Prices | each closed 1m bar of its symbol, with the history since the run began | any symbol: Market page snapshots and bars |
| Cash (`account.cash`) | replay and paper: the simulated account's cash, shared by every bot and your manual trades; real: the run's own budget | Positions: the whole account |
| Shares (`account.shares`) | only the shares **this bot** bought during this run | Positions: every holding in the account |
| Orders | only through `buy()` / `sell()`, checked by the risk gate | Manual trade: straight to ArenaX, no risk gate |
| Your manual trades | not told about them; it learns new cash in its next order report | listed under *Orders placed by hand* |

Two consequences worth remembering:

- A manual trade **bypasses** the engine's risk gate: no per-bot allocation,
  no orders-per-bar limit, no kill switch. ArenaX still checks price,
  quantity, cash and stock.
- In replay and paper, a bot's cash is the account's. Buying by hand during a
  run spends money the bots size their orders against.
