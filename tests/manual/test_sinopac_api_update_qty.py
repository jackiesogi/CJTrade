"""Shioaji's update_order(qty=1) cancels one share of an open order.

Run with ``pytest tests/manual/test_sinopac_api_update_qty.py --manual``.
Talks to shioaji directly, on the real account, and changes the first open
order it finds. Skips when the account has no open order.
"""
import pytest


@pytest.fixture(scope="module")
def shioaji_api(sinopac_credentials):
    import shioaji as sj

    api = sj.Shioaji(simulation=False)
    api.login(api_key=sinopac_credentials["api_key"],
              secret_key=sinopac_credentials["secret_key"])
    api.activate_ca(ca_path=sinopac_credentials["ca_path"],
                    ca_passwd=sinopac_credentials["ca_passwd"])
    yield api
    api.logout()


def _first_open_trade(api):
    import shioaji as sj

    api.update_status()
    done = {sj.constant.Status.Filled, sj.constant.Status.Cancelled}
    return next((t for t in api.list_trades() if t.status.status not in done), None)


def test_updating_qty_by_one_raises_the_cancelled_quantity_by_one(shioaji_api):
    trade = _first_open_trade(shioaji_api)
    if trade is None:
        pytest.skip("no open order on the account to update")
    order_id = trade.order.id
    cancelled_before = trade.status.cancel_quantity

    shioaji_api.update_order(trade, qty=1)

    trade = _first_open_trade(shioaji_api)
    assert trade is not None and trade.order.id == order_id, "the order is no longer open"
    assert trade.status.cancel_quantity == cancelled_before + 1
