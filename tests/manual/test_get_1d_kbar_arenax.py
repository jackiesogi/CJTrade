"""ArenaX serves K-bars over long ranges and at every interval.

Run with ``pytest tests/manual/test_get_1d_kbar_arenax.py --manual`` while
an arenaxd is listening on :8801 (``uv run arenaxd``). Prices come from
yfinance, so this needs the network.
"""
import pytest
import requests
from cjtrade.pkgs.brokers.arenax.arenax_broker_api import ArenaXBrokerAPI_v2
from cjtrade.pkgs.models.product import Product


@pytest.fixture(scope="module")
def arenax():
    try:
        requests.get("http://127.0.0.1:8801/health", timeout=2)
    except requests.RequestException:
        pytest.skip("no arenaxd on :8801; start it with `uv run arenaxd`")
    client = ArenaXBrokerAPI_v2(api_key="testkey123")
    assert client.connect()
    yield client
    client.disconnect()


_RECENT_ONLY = pytest.mark.xfail(
    reason="yfinance serves 1m/5m bars only for recent weeks, so 2024 comes back empty")


@pytest.mark.parametrize("interval", [pytest.param("1m", marks=_RECENT_ONLY),
                                      pytest.param("5m", marks=_RECENT_ONLY),
                                      "1h", "1d"])
def test_a_year_of_0050_bars_is_not_empty(arenax, interval):
    kbars = arenax.get_kbars(product=Product("0050"), start="2024-01-01",
                             end="2025-01-01", interval=interval)
    assert len(kbars) > 0


def test_daily_2330_bars_reach_back_to_2000(arenax):
    kbars = arenax.get_kbars(product=Product("2330"), start="2000-01-01",
                             end="2004-01-01", interval="1d")
    assert len(kbars) > 0
    assert kbars[0].timestamp.year == 2000
