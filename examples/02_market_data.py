"""Read quotes and bars from the broker you are connected to.

    uv run arenaxd                                  # in another terminal
    uv run python examples/02_market_data.py

Dates are on ArenaX's simulated clock, so the script asks the broker what
"now" is instead of using today's date. Bars are stamped at their close and
only closed bars are returned.
"""
from datetime import datetime
from datetime import timedelta

from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.brokers.account_client import BrokerType

SYMBOL = "2330"

client = AccountClient(BrokerType.ARENAX, api_key="testkey123")
client.connect()
try:
    now = client.get_market_time()["mock_current_time"]
    if isinstance(now, str):
        now = datetime.fromisoformat(now)
    print("market time:", now)

    for snap in client.market.get_snapshots([SYMBOL]):
        print(snap.symbol, snap.close, snap.volume)

    today = now.replace(hour=9, minute=0, second=0, microsecond=0)
    daily = client.market.get_kbars(SYMBOL, today - timedelta(days=7), today, "1d")
    print(f"{len(daily)} daily bars")
    for bar in daily[-3:]:
        print(" ", bar)

    minutes = client.market.get_kbars(SYMBOL, today - timedelta(days=1), now, "1m")
    print(f"{len(minutes)} one-minute bars over the last day")
finally:
    client.disconnect()
