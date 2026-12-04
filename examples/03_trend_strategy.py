"""A strategy file: buy when the price rises above its average and RSI is not
stretched, sell when it falls back under.

A strategy file holds only the strategy. Check it before you run it:

    uv run strategy-tool check < examples/03_trend_strategy.py

Paste it into the editor in FinHub (`uv run finhub`) to run it on a
backtest, or read `doc/get-started/strategy.md` for the whole vocabulary.
Windows are counted in bars, so the same file behaves differently on 1m
and 1d bars.
"""
from cjtrade.pkgs.strategy.authoring import *

WINDOW = param.int(30, "Average window", min=5, max=300)
RSI_MAX = param.float(70.0, "Do not buy above this RSI", min=50.0, max=95.0)


def on_bar(bar, account):
    average = ta.sma(bar.closes, WINDOW)
    rsi = ta.rsi(bar.closes, 14)
    if average is None or rsi is None:
        return hold(f"warming up: {bar.bars_seen} of {WINDOW} bars")

    watch(average=average, rsi=rsi)
    plot(average=average)

    if bar.close > average and rsi < RSI_MAX and not account.holding:
        return buy(reason=f"above the {WINDOW}-bar average, RSI {rsi:.0f}")
    if bar.close < average and account.holding:
        return sell(reason=f"fell under the {WINDOW}-bar average")
    return hold(f"price {bar.close:.2f}, average {average:.2f}, RSI {rsi:.0f}")
