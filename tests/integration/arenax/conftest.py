"""Every ArenaX test talks to the arenaxd on :8801, started if absent."""
import pytest


@pytest.fixture(scope="session", autouse=True)
def _arenax_up(arenax_server):
    """Start (or reuse) the server before the first test here."""
