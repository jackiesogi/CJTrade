"""Place an order on ArenaX and look at what it did to the account.

Start the simulated broker in another terminal first:

    uv run arenaxd

Then run this file:

    uv run python examples/01_trade_on_arenax.py

The same calls work on Sinopac, Fubon and Yuanta; only the AccountClient
constructor changes. ArenaX listens on $ARENAX_PORT, or 8801.
"""
import time

from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.brokers.account_client import BrokerType
from cjtrade.pkgs.models.product import Product

client = AccountClient(BrokerType.ARENAX, api_key="testkey123")
client.connect()
try:
    print("balance before:", client.get_balance())

    snap = client.get_snapshots([Product("2330")])[0]
    print("last price:", snap.close)

    # Bid 2% above the last price so the order fills. Quantity is in shares.
    result = client.buy_stock("2330", 1, round(snap.close * 1.02, 1))
    print("order:", result.status.value, result.linked_order)

    time.sleep(3)  # ArenaX matches the order against the next minute's prices
    for order in client.list_orders():
        print("listed:", order.symbol, order.action, order.quantity, order.price, order.status)
    print("positions:", client.get_positions())
    print("balance after:", client.get_balance())
finally:
    client.disconnect()
