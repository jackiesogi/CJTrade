"""The real backend's snapshot: the broker's, or an error, never an invented price."""
from types import SimpleNamespace as NS

import pytest
from cjtrade.apps.ArenaX.real_backend import ArenaX_Backend_RealTrade


class TestRealBackendSnapshot:
    def _backend(self, snapshots):
        b = ArenaX_Backend_RealTrade.__new__(ArenaX_Backend_RealTrade)
        b.real_account = NS(is_connected=lambda: True)
        b.market_data = NS(get_snapshots=snapshots)
        return b

    def test_no_snapshot_from_the_broker_is_an_error_not_an_invented_price(self):
        b = self._backend(lambda symbols: [])
        with pytest.raises(ConnectionError, match="2330"):
            b.snapshot("2330")

    def test_a_broker_failure_reaches_the_caller(self):
        def down(symbols):
            raise ConnectionError("session down")
        b = self._backend(down)
        with pytest.raises(ConnectionError, match="session down"):
            b.snapshot("2330")

    def test_the_brokers_snapshot_is_returned_as_is(self):
        snap = object()
        assert self._backend(lambda symbols: [snap]).snapshot("2330") is snap
