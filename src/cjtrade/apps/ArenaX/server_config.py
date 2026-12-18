"""arenaxd's broker credentials, and what of them may be shown.

Usage::

    from cjtrade.apps.ArenaX.server_config import external_config, load_cjconf
    load_cjconf()                          # fills external_config from *.cjconf
    _redact_secrets(external_config)       # safe to log or serve
"""
import os

from cjtrade.pkgs.config.broker_settings import sinopac_config
from cjtrade.pkgs.config.config_loader import load_supported_config_files

# Broker / service credentials (API keys, certs), filled by load_cjconf().
external_config = {}

# Substrings that mark a config value as a secret. Matched, not listed exactly,
# so a key added later (another "*_api_key", a "token") is covered by default.
_SECRET_KEY_MARKERS = ("key", "secret", "password", "passwd", "token", "credential")

_REDACTED = "<redacted>"


def load_cjconf() -> None:
    """Fill external_config from *.cjconf and the environment."""
    load_supported_config_files()
    # The Sinopac login behind the sinopac price source and the paper/real
    # backends: SINOPAC_* settings, or the old unprefixed names.
    external_config.update(sinopac_config())
    for key in ('USERNAME', 'LLM_API_KEY', 'LLM_MODEL', 'GEMINI_API_KEY', 'NEWSAPI_API_KEY'):
        if os.environ.get(key):
            external_config[key.lower()] = os.environ[key]


def _redact_secrets(cfg: dict) -> dict:
    """Copy of `cfg` with secret values replaced. Key names are kept.

    Never mutates the input: the server reads these dicts to build the backend.
    """
    if not isinstance(cfg, dict):
        return cfg
    return {
        k: (_REDACTED if any(m in str(k).lower() for m in _SECRET_KEY_MARKERS) else v)
        for k, v in cfg.items()
    }


def _mask(account_id) -> str | None:
    """Enough of an account number to tell accounts apart: the last four."""
    text = str(account_id or "")
    return f"****{text[-4:]}" if len(text) >= 4 else None


def _describe_account(real_account) -> dict | None:
    """The broker session behind a paper or real backend, without secrets.

    None for backends that have no broker session (backtest, demo). Read from
    attributes only: no network call, so /api/v1/info stays cheap and works
    while the session is down.
    """
    if real_account is None:
        return None
    api = getattr(real_account, "broker_api", None)
    try:
        name = real_account.get_broker_name()
    except Exception:
        name = type(api).__name__ if api is not None else None
    connected = False
    try:
        connected = bool(api.is_connected()) if api is not None else False
    except Exception:
        pass
    stock_account = getattr(getattr(api, "api", None), "stock_account", None)
    return {
        "broker": name,
        # Sinopac's own sandbox (True) or the production account (False).
        "simulation": getattr(api, "simulation", None),
        "connected": connected,
        "account": _mask(getattr(stock_account, "account_id", None)),
    }
