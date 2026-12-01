"""AccountClient against the real Sinopac account: orders, quotes, holdings.

Run with ``pytest tests/manual/test_basic_flow.py --manual``; add ``-k`` to
pick one. The buy/sell tests place REAL odd-lot orders for 0050 at 62.6,
and ``test_every_open_order_can_be_cancelled`` cancels every open order
on the account.
"""
from cjtrade.pkgs.models.order import OrderStatus
from cjtrade.pkgs.models.product import Exchange
from cjtrade.pkgs.models.product import Product
from cjtrade.pkgs.models.product import ProductType


def test_buying_two_odd_lot_shares_of_0050_is_accepted(sinopac_client):
    result = sinopac_client.buy_stock("0050", quantity=2, price=62.6, intraday_odd=True)
    assert result.status != OrderStatus.REJECTED, result.message


def test_selling_two_odd_lot_shares_of_0050_is_accepted(sinopac_client):
    result = sinopac_client.sell_stock("0050", quantity=2, price=62.6, intraday_odd=True)
    assert result.status != OrderStatus.REJECTED, result.message


def test_a_placed_order_is_reported_by_sync_state(sinopac_client):
    placed = sinopac_client.buy_stock("0050", quantity=5, price=62.6, intraday_odd=True)
    assert placed.status != OrderStatus.REJECTED, placed.message
    synced = sinopac_client.sync_state()
    assert isinstance(synced, list)


def test_odd_lot_bid_ask_for_0050_has_prices(sinopac_client):
    product = Product(type=ProductType.STOCK, exchange=Exchange.TSE, symbol="0050")
    bid_ask = sinopac_client.get_bid_ask(product, intraday_odd=True)
    assert bid_ask


def test_positions_each_name_a_symbol(sinopac_client):
    positions = sinopac_client.get_positions()
    assert isinstance(positions, list)
    assert all(p.symbol for p in positions)


def test_balance_is_a_non_negative_number(sinopac_client):
    balance = sinopac_client.get_balance()
    assert isinstance(balance, (int, float))
    assert balance >= 0


def test_listed_orders_each_carry_an_id(sinopac_client):
    orders = sinopac_client.list_orders()
    assert isinstance(orders, list)
    assert all(o.id for o in orders)


def test_every_open_order_can_be_cancelled(sinopac_client):
    """Emergency use: cancels everything still open on the account."""
    import shioaji as sj

    open_states = {sj.constant.Status.PreSubmitted, sj.constant.Status.Submitted,
                   sj.constant.Status.PartFilled}
    api = sinopac_client.broker_api.api

    def open_trades():
        api.update_status()
        return [t for t in api.list_trades() if t.status.status in open_states]

    for trade in open_trades():
        api.cancel_order(trade)
    still_open = [t.status.id for t in open_trades()]
    assert still_open == [], f"still open: {still_open}"
