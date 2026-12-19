# Risk gate

Pre-trade controls the trading engine applies before an order reaches the
broker: a per-bot capital allocation, an order rate limit, a duplicate-order
window and a loss kill switch. Every control is off unless set. The trading
engine leaves the allocation off: each bot's budget is its SubAccount
(`apps/CJTrade/sub_account.py`).

::: cjtrade.pkgs.risk.pre_trade
