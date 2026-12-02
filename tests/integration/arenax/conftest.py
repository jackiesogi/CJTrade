"""Every ArenaX test talks to the offline arenaxd from tests/integration/conftest.py.

Only symbols in fixtures/prices_1m.csv.gz have prices: 0050, 2330, 2317, 2454
and 2412.
"""
import pytest


@pytest.fixture(scope="session", autouse=True)
def _arenax_up(arenax_server):
    """Start the server before the first test here."""
