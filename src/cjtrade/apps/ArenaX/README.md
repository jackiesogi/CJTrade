# ArenaX (試煉場 券商模擬器)

![](img/arenax.png)

## Introduction

ArenaX is a simulated broker written for CJTrade.
It is a complete trading environment that behaves the way a real broker does, so
a client application cannot tell it apart from a paper trading service — the
same `AccountClient` code talks to both.

ArenaX provides:

- **Market data**
  Prices come from any `MarketData` source (Sinopac, FinMind, yfinance, or one
  you write), and are cached locally so a repeated run does not refetch them.

- **Price data playback**
  Time in the virtual market is under your control. You set where the timeline
  begins, how fast it advances, and you can pause it or step it yourself.

- **Order submission and matching**
  Orders are matched against the incoming market data, with commission, 證交稅
  and slippage applied, and with each order's time-in-force (ROD / IOC / FOK /
  GTC) deciding when it expires.

- **Portfolio management**
  Accounts, positions, balance and trade history are all tracked inside the
  simulation, and a run can be resumed from a saved account snapshot.

Together this lets you test strategies and client applications without
connecting to a real broker or risking real money.

## Modes

> :memo: Most of the **data** in this doc refers to **price data**.

`--backend` picks one of four backends. Each fixes where orders go and which
clock runs, and ships a preset, `configs/<backend>.cjsys`, with its own port so
two can run side by side.

| `--backend` | Orders go to | Clock | Preset `--data` | Port |
| ----------- | ------------ | ----- | --------------- | ---- |
| `demo` (default) | a simulated account | a replay of a recent day (yfinance's reach), or `--start-date` | `cache,yfinance` | 8801 |
| `backtest` | a simulated account | a replay of any period | `cache,sinopac,yfinance` | 8802 |
| `paper` | a simulated account | the real clock, live Sinopac quotes | `cache,sinopac` | 8803 |
| `real` | **your Sinopac account** | the real clock | `cache,sinopac` | 8888 |

`demo` needs no broker account. `paper` and `real` need Sinopac credentials
(`SINOPAC_*` in a `.cjconf`), and `real` also needs
`I_UNDERSTAND_REAL_TRADING_RISKS=y`.

### Settings

Every setting is an option and an `AX_` variable with the same name and the
same text: `--start-date=2025-04-14` is `AX_START_DATE=2025-04-14`. A value is
taken from, first hit wins:

1. the command line,
2. the environment (including `AX_` keys in a `.env` or `.cjconf`, which
   arenaxd loads into it),
3. the backend's `configs/<backend>.cjsys`,
4. the built-in default.

| Option | Variable | For | Meaning |
| ------ | -------- | --- | ------- |
| `--host` | `AX_HOST` | all | loopback address to bind (default `127.0.0.1`; anything else is refused) |
| `--port` | `AX_PORT` | all | port to listen on |
| `--data` | `AX_DATA` | all | where prices come from, in order (below) |
| `--start-date` | `AX_START_DATE` | demo, backtest | first day of the replay, `YYYY-MM-DD`; unset: a random day within what `--data` reaches |
| `--speed` | `AX_SPEED` | demo, backtest | simulated seconds per real second |
| `--preload-days` | `AX_PRELOAD_DAYS` | demo, backtest | days of bars loaded from the start |
| `--skip-non-trading-hours` | `AX_SKIP_NON_TRADING_HOURS` | demo, backtest | `y`: jump the clock over nights and weekends |
| `--skip-data-preload` | `AX_SKIP_DATA_PRELOAD` | demo, backtest | `y`: load bars when first asked for, not at login |
| `--account-start` | `AX_ACCOUNT_START` | demo, backtest, paper | `fresh` (default), `live` (paper only) or a snapshot path (below) |
| `--initial-balance` | `AX_INITIAL_BALANCE` | demo, backtest, paper | cash of a `fresh` account (default 100000) |
| `--commission-discount` | `AX_COMMISSION_DISCOUNT` | demo, backtest, paper | commission multiplier; 0.6 is a 六折 discount |
| `--slippage-model` | `AX_SLIPPAGE_MODEL` | demo, backtest, paper | `none` (default), `fixed_pct`, `fixed_tick` |
| `--slippage-pct` | `AX_SLIPPAGE_PCT` | demo, backtest, paper | slippage per side, `fixed_pct` only |

`uv run arenaxd --help` prints the same list. Clients find the server through
`ARENAX_HOST` and `ARENAX_PORT`, which arenaxd itself does not read.

### `--data`: where prices come from

A comma-separated list, read left to right as "where to look, in order":

| Entry | Means |
| ----- | ----- |
| `sinopac`, `finmind`, `yfinance` | a source that downloads (`sinopac` logs in to Sinopac) |
| `cache` | the default price cache file, in the platform cache directory |
| `cache:PATH` | another price cache file (`~` is expanded) |
| `offline` | nothing; only allowed last |

Each entry covers everything to its right. A cache answers from its file, asks
the rest of the list only for windows it lacks, and keeps what comes back. A
source answers itself and falls back to the rest when it fails or has nothing.

| `--data` | Reads |
| -------- | ----- |
| `cache,yfinance` | the default cache, then yfinance; fetched bars are kept in the cache |
| `yfinance` | yfinance on every request, cached nowhere; arenaxd warns about it |
| `cache:exp.db` | only `exp.db`; the same as `cache:exp.db,offline` |
| `cache:mine.db,cache,sinopac` | `mine.db`, then the default cache, then Sinopac; fetched bars land in both files |
| `sinopac,cache:x.db` | Sinopac first, `x.db` when Sinopac fails or has nothing |
| `offline` | nothing at all |

FinMind reads `FINMIND_TOKEN` from your `.cjconf` and serves daily bars on a
free account; a 1m replay still needs a source of 1m bars for its window
(yfinance keeps only the last 30 days). From Python, pass any `MarketData` as
`ArenaX_BrokerSideServer(market_data=...)`.

A replay checks its bars before it starts, against what `--data` can serve.
Every downloading source states its reach in its `Capabilities`: yfinance keeps
about 30 days of 1m bars, Sinopac serves them from 2020-03-20. With
`--start-date`, that day must be held by a cache file or lie inside a
source's reach (then it is probed); without it, a random weekday is picked
inside the reach, a cached one first. So a random demo day is recent because
yfinance is, not because demo limits it, and a demo run is repeatable with
`--start-date`. Finding nothing stops arenaxd with the reason instead of
starting a server with an empty market.

### `--account-start`: where the simulated account starts

| Value | The account starts with |
| ----- | ----------------------- |
| `fresh` (default) | `--initial-balance` cash (default 100000) and no positions |
| `live` | your Sinopac balance and positions, read once at login; `paper` only |
| a path | a snapshot an earlier run wrote |

Every run writes its own snapshot to `<data dir>/account_states/<uuid>.json`
when it stops and never writes back to the one it started from, so a snapshot
can be resumed from any number of times. `live` is read once: orders you place
in the Sinopac app afterwards do not reach the simulated account.

### Combinations and when to use them

| # | Command | Use it to |
| - | ------- | --------- |
| 1 | `arenaxd` | try ArenaX with no account: a recent day from yfinance; add `--start-date` (within the last 30 days) to repeat a run exactly |
| 2 | `arenaxd --backend=backtest --start-date=2025-04-14` | backtest a chosen period; bars are fetched as needed and kept in the default cache |
| 3 | `arenaxd --backend=backtest --data=cache:exp.db --start-date=2025-04-14` | run a reproducible experiment on a file filled by `preload-prices`, with no network (CI and the integration tests do this) |
| 4 | `arenaxd --backend=backtest --account-start=<snapshot> --start-date=2025-05-01` | backtest in stages (walk-forward), or continue a run that stopped |
| 5 | `arenaxd --backend=paper` | paper trade on live quotes with play money (`--initial-balance` to choose it) |
| 6 | `arenaxd --backend=paper --account-start=live` | try a strategy on your real holdings without placing real orders |
| 7 | `arenaxd --backend=paper --account-start=<snapshot>` | continue yesterday's paper session |
| 8 | `I_UNDERSTAND_REAL_TRADING_RISKS=y arenaxd --backend=real` | trade for real on Sinopac |

A reproducible experiment, end to end:

<!-- cjcheck: static -->
```sh
uv run preload-prices --data=cache:exp.db,sinopac --symbols 2330,2317 --start 2025-04-07 --end 2025-04-19
CJTRADE_OFFLINE=1 uv run arenaxd --backend=backtest --data=cache:exp.db --start-date=2025-04-14
```

### Refused combinations

arenaxd checks every setting before it starts and lists every problem at once,
each naming where the value came from:

| Setting | Refused because |
| ------- | --------------- |
| `--speed`, `--preload-days`, the `--skip-*` options on paper or real | they run on the real clock |
| `--account-start`, `--initial-balance`, cost options on real | the account, its cash and costs are Sinopac's |
| `--account-start=live` on demo or backtest | a replay would start today's holdings in the past |
| `--initial-balance` with `live` or a snapshot | those set their own cash |
| `--slippage-pct` without `--slippage-model=fixed_pct` | nothing else uses it |
| paper or real without `sinopac` in `--data` | only Sinopac serves live quotes |
| `offline` anywhere but last, an entry named twice, an unknown name | the list cannot mean anything |
| a replay with no 1m bars on `--start-date`, or on any day in its window | there is nothing to replay |
| `--start-date` outside every source's reach and not in a cache | the message names each source's reach (e.g. `yfinance 1m: last 30 days`) |
| `--preload-days` longer than the sources reach | no start leaves the whole preload inside the data |
| an `AX_` variable arenaxd does not know | usually a typo or a renamed setting; the message names the new one |

<!-- cjcheck: static -->
```text
$ uv run arenaxd --backend=paper --speed=120 --data=cache,yfinance
arenaxd cannot start:
  - --speed does not apply to --backend=paper: paper runs on the real clock; this is for demo, backtest
  - --backend=paper needs live quotes, and only sinopac serves them; --data='cache:...,yfinance' has no sinopac
```

`GET /api/v1/config` returns every resolved setting with where it came from.
`GET /api/v1/market/<symbol>/kbars` returns only bars that have closed on the
simulated clock. `start` and `end` take whole dates (`end` inclusive) or ISO
datetimes (a half-open window).

Starting the server and starting the simulated backend are two steps. The
process comes up first and then logs in and preloads price data, which takes
somewhere between a few seconds and a minute depending on the window. Until
that finishes, `/health` answers `"running": false` — poll it rather than
guessing with `sleep`.

## Test with the server admin shell

### Start the server first!

<!-- cjcheck: static -->
```sh
uv run arenaxd
```

![server](./img/server.png)

### Then open the admin shell

<!-- cjcheck: static -->
```sh
uv run aresh  # stands for "ARE"nax "SH"ell
```

![admin-shell](./img/admin_shell.png)

## RESTful API

Everything below assumes the default demo port. Change `8801` to match your
mode.

### Server and backend

1. Check health — also the readiness probe:
<!-- cjcheck: static -->
```sh
curl http://127.0.0.1:8801/health
```

2. Start the simulated backend:
<!-- cjcheck: static -->
```sh
curl -X PUT -H "Content-Type: application/json" \
  -d '{"running": true}' http://127.0.0.1:8801/api/v1/backend
```

3. Stop it again (the server process stays up):
<!-- cjcheck: static -->
```sh
curl -X PUT -H "Content-Type: application/json" \
  -d '{"running": false}' http://127.0.0.1:8801/api/v1/backend
```

4. Read the configuration the server and the backend are actually running with:
<!-- cjcheck: static -->
```sh
curl http://127.0.0.1:8801/api/v1/config
```

> `server_config` is the broker-side server's own config — listening address and
> port. `backend_config` is the core logic it runs: playback speed, backtest
> duration, cost model.

### Clock

5. Read the current market time:
<!-- cjcheck: static -->
```sh
curl http://127.0.0.1:8801/api/v1/clock
```

6. Set where the timeline BEGINS. This is not "jump to this moment": it snaps to
09:00, and unless told otherwise it also starts the clock and refetches the data
cache.
<!-- cjcheck: static -->
```sh
curl -X PUT -H "Content-Type: application/json" \
  -d '{"mock_init_time": "2026-03-20T00:00:00"}' \
  http://127.0.0.1:8801/api/v1/clock/origin
```

7. List the bar timestamps a replay will step through. This is how a replay
driver (the trading engine's `ReplayClock`) finds its timeline: the kbars
route only returns bars the clock has already reached, while this returns
timestamps for the whole window, with no prices.

<!-- cjcheck: static -->
```sh
curl "http://127.0.0.1:8801/api/v1/clock/timeline?symbols=2330,2317&start=2026-03-02&end=2026-03-07"
```

### Trading

A client opens a session first (`POST /api/v1/session`), and then uses:

| Route | Purpose |
| ----- | ------- |
| `GET /api/v1/account` | Balance and positions |
| `GET /api/v1/account/fills` | Fill history, filterable by session |
| `GET /api/v1/orders` | Everything resting or resolved |
| `POST /api/v1/orders` | Place one order |
| `GET /api/v1/orders/<id>` | One order's status |
| `DELETE /api/v1/orders/<id>` | Cancel it |
| `GET /api/v1/market/<symbol>/snapshot` | A quote: price, bid/ask, the day's range so far |
| `GET /api/v1/market/<symbol>/kbars` | Closed K-bars over a date range, up to the simulated clock |
| `GET /api/v1/market/data-availability` | The price source's intervals and how far back each reaches |

The full interactive spec is served by the process itself — open
`http://127.0.0.1:8801/docs` while it is running.

### Useful test scripts

1. Watch how fast time progresses inside the ArenaX virtual environment:
<!-- cjcheck: static -->
```sh
watch -n 3 -d --color "curl -s http://127.0.0.1:8801/api/v1/clock | jq ."
```

2. Print the backend and server config as it changes:
<!-- cjcheck: static -->
```sh
watch -n 3 -d --color "curl -s http://127.0.0.1:8801/api/v1/config | jq ."
```

## Development

### Current architecture
![architecture](./img/arch.png)
