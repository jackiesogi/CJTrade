"""Build the ArenaX backend a set of resolved settings describes.

Usage::

    from cjtrade.apps.ArenaX.backend_factory import build_backend
    backend, real_account = build_backend(resolve("demo"))
"""
import os
from typing import Optional

from cjtrade.apps.ArenaX.backtest_backend import ArenaX_Backend_Historical
from cjtrade.apps.ArenaX.demo_backend import ArenaX_Backend_None
from cjtrade.apps.ArenaX.paper_backend import ArenaX_Backend_PaperTrade
from cjtrade.apps.ArenaX.real_backend import ArenaX_Backend_RealTrade
from cjtrade.apps.ArenaX.server_config import _redact_secrets
from cjtrade.apps.ArenaX.server_config import external_config
from cjtrade.apps.ArenaX.settings import REPLAY
from cjtrade.apps.ArenaX.settings import Settings
from cjtrade.apps.ArenaX.settings import SIMULATED
from cjtrade.pkgs.brokers.account_client import AccountClient
from cjtrade.pkgs.brokers.account_client import BrokerType
from cjtrade.pkgs.logger import get_logger
from cjtrade.pkgs.logger import kv
from cjtrade.pkgs.marketdata import build
from cjtrade.pkgs.marketdata import DataStack
from cjtrade.pkgs.marketdata import MarketData
from cjtrade.pkgs.models.cost import CostModel

log = get_logger("ArenaX.server")


def build_backend(settings: Settings, market_data: Optional[MarketData] = None):
    """The backend `settings` describe, and the Sinopac account it uses (or None).

    Only the settings that apply to the backend are passed; settings.py has
    already refused the rest, so nothing is accepted and then ignored.
    `market_data` replaces --data's sources, behind its first cache file (tests).
    """
    b = settings.backend
    log.info("settings: %s", kv(settings.public()["settings"]))
    log.info("credentials: %s", kv(_redact_secrets(external_config)))
    if b == "real" and os.environ.get("I_UNDERSTAND_REAL_TRADING_RISKS", "n").lower() not in (
            "y", "yes", "true", "1"):
        raise ValueError("Real trading backend is currently disabled for safety reasons. "
                         "Please enable it by setting the environment variable "
                         "I_UNDERSTAND_REAL_TRADING_RISKS=y")
    names = [n.split(":")[0] for n in settings.data.split(",")]
    # Sinopac is logged in to only when something needs it: the account
    # itself (paper and real trade on it, live seeds from it) or its prices.
    needs_account = b in ("paper", "real") or settings.account_start == "live"
    needs_sinopac_data = market_data is None and "sinopac" in names
    real = (AccountClient(broker_type=BrokerType.SINOPAC, **external_config)
            if needs_account or needs_sinopac_data else None)
    if needs_sinopac_data:
        real.connect()
    if market_data is None:
        stack = build(settings.data, sinopac=real)
    else:
        first_cache = next((e[len("cache:"):] for e in settings.data.split(",")
                            if e.startswith("cache:")), None)
        stack = DataStack.around(market_data, first_cache)
    log.info("market data: %s", stack.spec)
    if not stack.caches:
        log.warning("--data=%s names no cache: every bar is downloaded again on every "
                    "request and kept nowhere; put cache in front to keep them", stack.spec)

    kwargs = dict(data=stack, real_account=real)
    if b in SIMULATED:
        kwargs.update(
            account_start=settings.account_start,
            initial_balance=settings.initial_balance,
            cost_model=CostModel(
                commission_discount=settings.get("commission_discount", 1.0),
                slippage_model=settings.get("slippage_model", "none"),
                slippage_pct=settings.get("slippage_pct", 0.0005)))
    if b in REPLAY:
        kwargs.update(playback_speed=settings.get("speed", 1.0),
                      num_days_preload=settings.get("preload_days", 3),
                      skip_data_preload=settings.get("skip_data_preload", False),
                      start_date=settings.start_date)
    if b == "backtest":
        return ArenaX_Backend_Historical(**kwargs), real
    if b == "demo":
        return ArenaX_Backend_None(**kwargs), real
    if b == "paper":
        return ArenaX_Backend_PaperTrade(**kwargs), real
    return ArenaX_Backend_RealTrade(**kwargs), real
