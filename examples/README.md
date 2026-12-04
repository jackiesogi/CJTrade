# Examples

Small programs you can run as they are. Each one has the commands to start it
at the top of the file.

| File | What it shows | Needs |
|---|---|---|
| [`01_trade_on_arenax.py`](01_trade_on_arenax.py) | Connect, read a quote, place an order, list orders and positions | `uv run arenaxd` |
| [`02_market_data.py`](02_market_data.py) | Quotes, daily bars and one-minute bars from the broker | `uv run arenaxd` |
| [`03_trend_strategy.py`](03_trend_strategy.py) | A strategy file: moving average with an RSI filter | nothing to run it; `strategy-tool check` validates it |

They use ArenaX, the built-in simulated broker, so they need no account. To
run the first two on a real broker, change the `AccountClient` constructor as
shown in [Live brokers](https://jackiesogi.github.io/CJTrade/get-started/live-brokers/)
and read its warnings first: a live account places real orders.

More in the [documentation](https://jackiesogi.github.io/CJTrade/).
