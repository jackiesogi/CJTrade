"""Fixtures for the hand-run tests.

Everything here is skipped unless pytest gets ``--manual`` (tests/conftest.py)
and is left out of testpaths, so a plain ``pytest`` never reaches it.

The Sinopac fixtures log in to the REAL account (``simulation=False``), as
these tests exist to see actual holdings: the order tests place real
odd-lot orders. Credentials come from the usual config files and ``.env``,
read only when a fixture runs.
"""
import pytest


def _sinopac_credentials() -> dict:
    from cjtrade.pkgs.config.broker_settings import setting
    from cjtrade.pkgs.config.config_loader import load_supported_config_files

    load_supported_config_files()
    return {
        "api_key": setting("SINOPAC_API_KEY", "API_KEY"),
        "secret_key": setting("SINOPAC_SECRET_KEY", "SECRET_KEY"),
        "ca_path": setting("SINOPAC_CA_CERT_PATH", "CA_CERT_PATH"),
        "ca_passwd": setting("SINOPAC_CA_PASSWORD", "CA_PASSWORD"),
    }


@pytest.fixture(scope="module")
def sinopac_credentials() -> dict:
    pytest.importorskip("shioaji")
    creds = _sinopac_credentials()
    missing = [k for k, v in creds.items() if not v]
    if missing:
        pytest.skip(f"Sinopac credentials not set: {', '.join(missing)}")
    return creds


@pytest.fixture(scope="module")
def sinopac_client(sinopac_credentials):
    """A connected AccountClient on the real Sinopac account."""
    from cjtrade.pkgs.brokers.account_client import AccountClient
    from cjtrade.pkgs.brokers.account_client import BrokerType

    client = AccountClient(BrokerType.SINOPAC, simulation=False, **sinopac_credentials)
    client.connect()
    yield client
    client.disconnect()
