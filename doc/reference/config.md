# Configuration and paths

Setting sources and precedence, the available settings, and the
directories CJTrade writes to.

## Where settings come from

Settings are `KEY = value` pairs. Each key is resolved from these sources
in order; the **first** value found wins:

1. an environment variable (`export API_KEY=...`, or `API_KEY=... command`),
2. a `.env` file in the working directory,
3. any `*.cjconf` file in the working directory or below it (shallower
   directories first, then alphabetical),
4. `*.cjconf` files in the user config directory (see [Paths](#paths)),
5. the defaults shipped with CJTrade (`*.cjsys` files).

For arenaxd, a command-line option beats all of these; see
[ArenaX server settings](#arenax-server-settings).

An exported variable therefore overrides any file, and a project file
overrides one in the user config directory.

`*.cjconf` files hold your settings and secrets; keep them out of git (the
repository's `.gitignore` already excludes them). Generate a starting file
with `bash scripts/gen_config.sh arenax` or `... sinopac`.

!!! tip "Which file did a value come from?"
    `cjtrade.pkgs.config.config_loader.describe_sources()` prints every
    setting with its source file or variable.

## Broker settings (`*.cjconf`)

| Key | Used by | Meaning |
|---|---|---|
| `API_KEY` | ArenaX | `testkey123`, the key every ArenaX server accepts |
| `SINOPAC_API_KEY` | Sinopac | your API key |
| `SINOPAC_SECRET_KEY` | Sinopac | your API secret |
| `SINOPAC_CA_CERT_PATH` | Sinopac | path to your `Sinopac.pfx` certificate |
| `SINOPAC_CA_PASSWORD` | Sinopac | the certificate's password |
| `SINOPAC_SIMULATION` | Sinopac | `y` for Sinopac's sandbox, `n` for your **real account** (the generated file says `n`) |
| `FUBON_PERSONAL_ID` | Fubon | the account holder's ID number (身分證字號) |
| `FUBON_API_KEY` or `FUBON_PASSWORD` | Fubon | API-key login, or password login |
| `FUBON_CERT_PATH`, `FUBON_CERT_PASSWORD` | Fubon | the `.pfx` certificate and its password |
| `FUBON_ACCOUNT` | Fubon | optional: the account number to trade when the login returns several |
| `YUANTA_ACCOUNT` | Yuanta | `S` + branch (4) + account (7), e.g. `S98875005091` |
| `YUANTA_PASSWORD` | Yuanta | the account's electronic password |
| `YUANTA_CERT_PATH`, `YUANTA_CERT_PASSWORD` | Yuanta | the `.pfx` certificate and its password; required on Linux and macOS |
| `YUANTA_DLL_DIR` | Yuanta | the folder with Yuanta's Spark API files (`YuantaSparkAPI.dll`, ...) |
| `YUANTA_ENVIRONMENT` | Yuanta | `UAT` (Yuanta's test environment, the default) or `PROD` (your **real account**) |
| `LLM_MODEL`, `LLM_API_KEY`, `GEMINI_API_KEY` | LLM clients, CJShell `llm` | which model and its key |
| `FINMIND_TOKEN` | FinMind price source | optional; raises the request limit |

`bash scripts/gen_config.sh sinopac`, `... fubon` and `... yuanta` write
files with these keys. `cjtrade.pkgs.config.broker_settings` turns them into `AccountClient`
arguments: `AccountClient(BrokerType.FUBON, **fubon_config())`.

!!! note "Old Sinopac names"
    Sinopac's keys were unprefixed before (`API_KEY`, `SECRET_KEY`,
    `CA_CERT_PATH`, `CA_PASSWORD`, `SIMULATION`). They are still read when the
    `SINOPAC_` name is unset, with a warning. If either `SINOPAC_SIMULATION`
    or `SIMULATION` is `y`, the sandbox is used.

## CJTrade-wide variables

| Variable | Meaning |
|---|---|
| `CJTRADE_HOME` | root for every directory in the Paths table below |
| `CJTRADE_OFFLINE=1` | network price sources fail instead of connecting |
| `CJTRADE_LOG_LEVEL` | `DEBUG`, `INFO` (default), `WARNING`, ... |
| `ARENAX_PORT` | the port `AccountClient` connects to on ArenaX (default 8801) |
| `I_UNDERSTAND_REAL_TRADING_RISKS=y` | required to start `arenaxd --backend=real` |

## ArenaX server settings (`AX_*`) {#arenax-server-settings}

Every arenaxd setting is an option and an `AX_` variable with the same name
and the same text: `--start-date=2025-04-14` is `AX_START_DATE=2025-04-14`.
First hit wins: the command line, the environment (which includes `AX_`
keys in `.env` and `*.cjconf` files), the backend's preset
`src/cjtrade/apps/ArenaX/configs/<backend>.cjsys`, the built-in default.

| Option | Variable | Backends | demo / backtest / paper / real preset | Meaning |
|---|---|---|---|---|
| `--host` | `AX_HOST` | all | `127.0.0.1` | loopback address to bind |
| `--port` | `AX_PORT` | all | 8801 / 8802 / 8803 / 8888 | port to listen on |
| `--data` | `AX_DATA` | all | `cache,yfinance` / `cache,sinopac,yfinance` / `cache,sinopac` / `cache,sinopac` | where prices come from, in order |
| `--start-date` | `AX_START_DATE` | demo, backtest | random day within the sources' reach | first day of the replay |
| `--speed` | `AX_SPEED` | demo, backtest | 120 / 30000 | simulated seconds per real second |
| `--preload-days` | `AX_PRELOAD_DAYS` | demo, backtest | 11 / 300 | days of bars loaded from the start |
| `--skip-non-trading-hours` | `AX_SKIP_NON_TRADING_HOURS` | demo, backtest | `y` | jump over nights and weekends |
| `--skip-data-preload` | `AX_SKIP_DATA_PRELOAD` | demo, backtest | `n` | load bars when first asked for |
| `--account-start` | `AX_ACCOUNT_START` | demo, backtest, paper | `fresh` | `fresh`, `live` (paper only) or a snapshot path |
| `--initial-balance` | `AX_INITIAL_BALANCE` | demo, backtest, paper | 100000 | cash of a `fresh` account |
| `--commission-discount` | `AX_COMMISSION_DISCOUNT` | demo, backtest, paper | 1.0 | commission multiplier; 0.6 is a 六折 discount |
| `--slippage-model` | `AX_SLIPPAGE_MODEL` | demo, backtest, paper | `none` | `none`, `fixed_pct`, `fixed_tick` (not yet applied to ArenaX fills) |
| `--slippage-pct` | `AX_SLIPPAGE_PCT` | demo, backtest, paper | | per-side slippage, `fixed_pct` only |

`--data` entries: `sinopac`, `finmind`, `yfinance` download; `cache` is the
default price cache file and `cache:PATH` another one; `offline` is nothing
and only allowed last. Each entry covers everything to its right, so
`cache:exp.db` reads only that file and `cache:a.db,cache:b.db,yfinance`
reads a.db, then b.db, then yfinance, keeping what it downloads in both.

Common combinations:

| Command | Use it to |
|---|---|
| `arenaxd` | try ArenaX with no account: a recent day from yfinance (`--start-date` to repeat it) |
| `arenaxd --backend=backtest --start-date=2025-04-14` | backtest a chosen period, caching what it downloads |
| `arenaxd --backend=backtest --data=cache:exp.db --start-date=2025-04-14` | rerun an experiment on a file filled by `preload-prices`, offline |
| `arenaxd --backend=backtest --account-start=<snapshot> --start-date=...` | backtest in stages, or continue a run |
| `arenaxd --backend=paper` | paper trade on live quotes with play money |
| `arenaxd --backend=paper --account-start=live` | try a strategy on your real holdings, no real orders |
| `arenaxd --backend=paper --account-start=<snapshot>` | continue an earlier paper session |
| `arenaxd --backend=real` | trade for real (needs `I_UNDERSTAND_REAL_TRADING_RISKS=y`) |

A setting that does not apply to the backend, a combination that cannot
mean anything (`--account-start=live` on a replay, `--initial-balance` with
a snapshot, paper without `sinopac`), an unknown `AX_` variable, and a
replay with no bars to replay all stop arenaxd before it starts, with every
problem listed and where each value came from. The
[ArenaX README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/ArenaX/README.md#modes)
has the full list.

## FinHub settings (`FINHUB_*`)

See the [FinHub README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md#settings).

## Paths {#paths}

| Folder | Holds | macOS | Linux |
|---|---|---|---|
| config | `*.cjconf`, `finhub.env` | `~/Library/Application Support/cjtrade` | `~/.config/cjtrade` |
| data | reports, account snapshots, FinHub's database | `~/Library/Application Support/cjtrade` | `~/.local/share/cjtrade` |
| cache | the price cache `arenax_price.db` | `~/Library/Caches/cjtrade` | `~/.cache/cjtrade` |
| state, logs | runtime state, log files | `~/Library/Application Support/cjtrade`, `~/Library/Logs/cjtrade` | `~/.local/state/cjtrade`, `~/.local/state/cjtrade/log` |

With `CJTRADE_HOME=/some/path`, they become `/some/path/config`,
`/some/path/data`, `/some/path/cache`, `/some/path/state` and
`/some/path/logs`. `arenaxd` prints the directories it uses at startup.

## API

!!! warning
    `load_supported_config_files()` writes into `os.environ` for the whole
    process (first source wins), and the `paths` helpers create directories
    the first time they are asked.

::: cjtrade.pkgs.config.config_loader

::: cjtrade.pkgs.paths
