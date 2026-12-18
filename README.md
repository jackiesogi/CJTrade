<div align="center">

<img src="https://raw.githubusercontent.com/jackiesogi/CJTrade/master/doc/assets/img/favicon.svg" alt="CJTrade logo" width="96" height="96">

# CJTrade

**Build, test and run trading systems for the Taiwan Stock Exchange in Python.**

[![CI](https://github.com/jackiesogi/CJTrade/actions/workflows/ci.yml/badge.svg)](https://github.com/jackiesogi/CJTrade/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-jackiesogi.github.io%2FCJTrade-blue)](https://jackiesogi.github.io/CJTrade/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/jackiesogi/CJTrade/blob/master/LICENSE)

[Documentation](https://jackiesogi.github.io/CJTrade/) ·
[繁體中文](https://jackiesogi.github.io/CJTrade/zh-TW/) ·
[Get started](https://jackiesogi.github.io/CJTrade/get-started/connect/)

</div>

Write a strategy once against the CJTrade API, then run it on a simulated
broker, a historical replay, or a real brokerage account without changing it.
The apps below are built on the same SDK.

<table>
  <tr>
    <th align="center">FinHub</th>
    <th align="center">CJShell</th>
    <th align="center">CJNews</th>
  </tr>
  <tr>
    <td><a href="https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md"><img src="https://raw.githubusercontent.com/jackiesogi/CJTrade/master/doc/assets/img/finhub/dashboard.png" alt="FinHub, the web console" width="320"></a></td>
    <td><a href="https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/CJShell/README.md"><img src="https://raw.githubusercontent.com/jackiesogi/CJTrade/master/doc/assets/img/showcase/cjshell.png" alt="CJShell, the interactive shell" width="320"></a></td>
    <td><a href="https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/CJNews/README.md"><img src="https://raw.githubusercontent.com/jackiesogi/CJTrade/master/doc/assets/img/showcase/cjnews.png" alt="CJNews, the news search" width="320"></a></td>
  </tr>
  <tr>
    <td align="center">Web console: start runs, watch bots, trade by hand</td>
    <td align="center">Interactive shell on any broker</td>
    <td align="center">News search from several sources</td>
  </tr>
</table>

## Features

- **One broker API.** `AccountClient` covers accounts, orders, quotes and
  bars the same way for every broker; switching brokers changes one argument.
- **ArenaX, a built-in simulated broker** for demos, paper trading and
  backtests, with TWSE commission and tax applied to every fill.
- **Reproducible backtesting.** The trading engine replays real bar
  timestamps, so two runs give the same orders.
- **Strategies and risk controls.** A strategy is one checked file
  (`on_bar`, `buy`, `sell`, `ta.*`); capital limits, order-rate limits and a
  loss kill switch guard every run.
- **Analytics.** TA-Lib indicators, TWSE fundamentals, news, LLM clients and
  quantstats reports.

| Broker | `BrokerType` | Status |
|---|---|---|
| **ArenaX** (simulated) | `ARENAX` | `demo`, `backtest`, `paper` backends |
| **Sinopac** 永豐金證券 | `SINOPAC` | Live trading and market data through `shioaji`; sandbox available |
| **Fubon** 富邦證券 | `FUBON` | Live trading and quotes through `fubon_neo`; **testing in progress, use at your own risk** |
| **Yuanta** 元大證券 | `YUANTA` | Live trading and quotes through the Spark API (.NET); **testing in progress, use at your own risk** |
| Cathay, Mega, Interactive Brokers | | Planned |

<!-- cjcheck: skip reason="a diagram" -->
```mermaid
flowchart LR
    Code["Your strategy / code"] --> AC["AccountClient"]
    AC --> AX["ArenaX adapter"] --> AXS["ArenaX (simulated)"]
    AC --> SP["Sinopac adapter"] --> SPS["Sinopac"]
    AC --> FB["Fubon adapter"] --> FBS["Fubon"]
    AC --> YT["Yuanta adapter"] --> YTS["Yuanta"]
```

## Installation

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/getting-started/installation/).
The apps and scripts target Linux and macOS, and the shell scripts need `jq`.

<!-- cjcheck: static -->
```sh
git clone https://github.com/jackiesogi/CJTrade
cd CJTrade
uv sync
```

`uv sync` installs everything, including the optional integrations. To use
CJTrade as a library instead, install the core and the extras you need:

<!-- cjcheck: skip reason="installs from PyPI into the current environment" -->
```sh
pip install 'cjtrade[sinopac,llm]'
```

The shell scripts (`scripts/`, `poc/`, `tests/`) are not in the package; use
a checkout for those.

Extras: `sinopac`, `fubon`, `yuanta`, `llm`, `news`, `finhub` and `all`.
See [Install](https://jackiesogi.github.io/CJTrade/get-started/install/) for what each one adds.

Reports, account snapshots and the price cache are written to per-user
platform directories, not the checkout. Set `CJTRADE_HOME` to keep them in
one place.

## Quick start

Start the simulated broker and leave it running:

<!-- cjcheck: static -->
```sh
uv run arenaxd
```

Then connect to it from Python:

<!-- cjcheck: static -->
```python
from cjtrade.pkgs.brokers.account_client import AccountClient, BrokerType
from cjtrade.pkgs.models.product import Product

client = AccountClient(BrokerType.ARENAX, api_key="testkey123")
client.connect()

print(client.get_balance())
print(client.get_snapshots([Product("2330")])[0].close)
result = client.buy_stock("2330", 1, 1000.0)    # 1 share, limit 1000
print(result.status)

client.disconnect()
```

Or explore the same API interactively with the shell:

<!-- cjcheck: static -->
```sh
bash scripts/gen_config.sh arenax   # writes arenax_system.cjconf
uv run cjshell --broker=arenax
```

The [Get started guide](https://jackiesogi.github.io/CJTrade/get-started/connect/)
walks through accounts, orders, market data, strategies and backtests.

### Live brokers

The same client connects to a real account; only the constructor changes:

<!-- cjcheck: static -->
```python
client = AccountClient(BrokerType.SINOPAC, api_key="...", secret_key="...",
                       ca_path="Sinopac.pfx", ca_passwd="...", simulation=True)
client = AccountClient(BrokerType.FUBON, personal_id="A123456789", api_key="...",
                       cert_path="A123456789.pfx", cert_pass="...")
client = AccountClient(BrokerType.YUANTA, account="S98875005091", password="...",
                       cert_path="cert.pfx", cert_pass="...", dll_dir="YuantaSparkAPI",
                       environment="UAT")
```

> [!CAUTION]
> A live session places **real orders**, and the shell does not ask for
> confirmation. Set `SINOPAC_SIMULATION = y` in the config file to use
> Sinopac's sandbox. Fubon has no sandbox; Yuanta uses its test environment
> until `YUANTA_ENVIRONMENT = PROD`. Their settings are `FUBON_*` and
> `YUANTA_*` (`bash scripts/gen_config.sh fubon` / `yuanta`).

> [!WARNING]
> **Fubon and Yuanta: testing in progress, use at your own risk.** Both
> adapters follow the brokers' official SDKs and are unit-tested, but have
> not yet placed an order on a live account. Start with small odd-lot
> orders and check every result against the broker's own app.

[Live brokers](https://jackiesogi.github.io/CJTrade/get-started/live-brokers/)
compares the brokers and shows what each adapter converts.

## Backtesting

`cjtrade` is the trading engine. Each strategy runs as its own process; only
the main process holds the broker session and the risk gate. The engine steps
through real bar timestamps, so `--speed=0` and `--speed=60` produce the same
bars, orders and fills.

<!-- cjcheck: static -->
```sh
uv run arenaxd --backend=backtest --port=8802 > /dev/null 2>&1 &
sleep 15
uv run cjtrade --broker=arenax \
  --backend=backtest --watch-list=2357 \
  --fund=1000000 --days=30 --start-date=2025-09-01 --speed=0
```

Each run leaves a result file and an HTML tearsheet; `uv run insight` turns
the latest one into a diagnostic report. To watch runs in a browser, start
`uv run finhub`.

> [!NOTE]
> By default the `backtest` backend reads prices from Sinopac, so it needs
> the `sinopac` extra and credentials. `arenaxd --data=cache,finmind,yfinance`
> runs it without a broker account, and `--data=cache:FILE` runs it on bars
> preloaded with `preload-prices`, with no network at all.

More in [Backtesting](https://jackiesogi.github.io/CJTrade/get-started/backtesting/), [Run the trading engine](https://jackiesogi.github.io/CJTrade/get-started/trading-engine/) and the
[FinHub README](https://github.com/jackiesogi/CJTrade/blob/master/src/cjtrade/apps/FinHub/README.md).

## Writing a strategy

<!-- cjcheck: static -->
```sh
uv run strategy-tool templates                      # available templates
uv run strategy-tool template --kind bb             # a complete starter file (JSON)
uv run strategy-tool check < my_strategy.py         # diagnostics before you run it
```

See [Write a strategy](https://jackiesogi.github.io/CJTrade/get-started/strategy/)
for the full vocabulary.

## Development

<!-- cjcheck: static -->
```sh
uv run pytest                                       # unit + integration
uv run python scripts/check_readme_examples.py      # README commands still work
uv run --group docs mkdocs serve                    # docs at http://127.0.0.1:8000
```

The same checks run as pre-commit hooks and in CI. Developer notes, design
records and the to-do list are in [`ref/`](https://github.com/jackiesogi/CJTrade/tree/master/ref/); every command and
script is listed in [`ref/TOOLS.md`](https://github.com/jackiesogi/CJTrade/blob/master/ref/TOOLS.md), and the branch,
commit and PR conventions are in [`AGENTS.md`](https://github.com/jackiesogi/CJTrade/blob/master/AGENTS.md) §11.

## License

[MIT](https://github.com/jackiesogi/CJTrade/blob/master/LICENSE).

CJTrade is not investment advice, and nothing it prints is a recommendation to
buy or sell. It can place real orders on a real account; you are responsible
for every order it sends and for any loss that follows. Test a strategy on
ArenaX, then with small orders on a live account (Sinopac's sandbox where
available), before trading real money.
