"""A real Sinopac contract converts to the matching CJTrade Product.

Run with ``pytest tests/manual/test_type_conversion.py --manual``. Logs in
to the real account but places no orders.
"""


def test_the_2890_contract_becomes_a_tse_product(sinopac_client):
    from cjtrade.pkgs.brokers.sinopac._internal_func import _from_sinopac_product

    contract = sinopac_client.broker_api.api.Contracts.Stocks.TSE.TSE2890
    product = _from_sinopac_product(contract)
    assert product is not None
    assert product.symbol == "2890"
    assert product.exchange == "TSE"
