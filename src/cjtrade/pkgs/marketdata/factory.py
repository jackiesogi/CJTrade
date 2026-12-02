"""Build a MarketData from a ``--data`` spec, as configuration and CLIs spell it.

A spec is a comma-separated list read left to right as "where to look, in
order":

``sinopac``, ``finmind``, ``yfinance``
    A source that downloads.
``cache``
    The default price cache file (``paths.price_db_path()``).
``cache:PATH``
    A price cache file at PATH (``~`` is expanded).
``offline``
    Nothing. Only allowed last; ``cache:x.db,offline`` is the same as
    ``cache:x.db``, and ``offline`` alone serves no data at all.

Each entry covers everything to its right. A cache answers from its file and
asks the rest of the list only for the windows it lacks, then keeps what
comes back; a source answers itself and falls back to the rest when it fails
or returns nothing. So::

    cache,yfinance              the default cache, then yfinance; fetched bars land in the cache
    cache:a.db,cache:b.db,yfinance
                                a.db, then b.db, then yfinance; fetched bars land in b.db and a.db
    yfinance,cache:x.db         yfinance first; x.db when yfinance fails or has nothing
    cache:exp.db                exp.db and nothing else
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import List
from typing import Optional

from cjtrade.pkgs import paths
from cjtrade.pkgs.marketdata.base import MarketData
from cjtrade.pkgs.marketdata.cache import PriceCache
from cjtrade.pkgs.marketdata.compose import Cached
from cjtrade.pkgs.marketdata.compose import Fallback

SOURCE_NAMES = ("sinopac", "finmind", "yfinance")
KEYWORDS = SOURCE_NAMES + ("cache", "offline")


class DataSpecError(ValueError):
    """A ``--data`` spec that cannot be built."""


@dataclass(frozen=True)
class Entry:
    """One entry of a spec: a source name, a cache file, or ``offline``."""
    kind: str                     # "source" | "cache" | "offline"
    name: str = ""                # source name, for kind == "source"
    path: str = ""                # absolute file, for kind == "cache"

    def __str__(self) -> str:
        if self.kind == "cache":
            return f"cache:{self.path}"
        return self.name or self.kind


@dataclass
class DataStack:
    """What a spec builds into.

    Attributes
    ----------
    entries : list of Entry
        The parsed spec.
    data : MarketData
        Everything in order, caches included: what bars are read through.
    live : MarketData
        The downloading sources only, no cache: for data that must be
        current (snapshots, today's bars). OfflineMarketData when the spec
        names none.
    caches : list of PriceCache
        The cache files, in spec order.
    """
    entries: List[Entry]
    data: MarketData
    live: MarketData
    caches: List[PriceCache] = field(default_factory=list)

    @property
    def spec(self) -> str:
        return ",".join(str(e) for e in self.entries)

    @property
    def has_downloading_source(self) -> bool:
        return any(e.kind == "source" for e in self.entries)

    def names(self) -> List[str]:
        return [e.name for e in self.entries if e.kind == "source"]

    @classmethod
    def around(cls, source: MarketData, cache_path: Optional[str] = None) -> "DataStack":
        """``cache[:cache_path]`` in front of an arbitrary source: what tests inject."""
        cache = PriceCache(cache_path)
        entries = [Entry("cache", path=cache.path), Entry("source", name=source.name)]
        return cls(entries=entries, data=Cached(source, cache), live=source, caches=[cache])


def parse(spec: str) -> List[Entry]:
    """Split a spec into entries, rejecting what cannot mean anything.

    Raises
    ------
    DataSpecError
        Empty, an unknown name, ``offline`` not last, or an entry repeated.
        The message is a predicate ("has offline before the end"), for the
        caller to put after the spec it came from.
    """
    raw = [part.strip() for part in str(spec or "").split(",")]
    if not any(raw):
        raise DataSpecError("is empty; name at least one of "
                            f"{', '.join(KEYWORDS)} or cache:PATH")
    entries: List[Entry] = []
    for i, part in enumerate(raw):
        if not part:
            raise DataSpecError("has an empty entry")
        low = part.lower()
        if low == "cache":
            entries.append(Entry("cache", path=str(paths.price_db_path())))
        elif low.startswith("cache:"):
            target = part[len("cache:"):].strip()
            if not target:
                raise DataSpecError("has cache: without a path; e.g. cache:exp.db")
            entries.append(Entry("cache", path=str(Path(os.path.expanduser(target)).resolve())))
        elif low == "offline":
            if i != len(raw) - 1:
                raise DataSpecError(
                    "has offline before the end; nothing after it would ever be asked")
            entries.append(Entry("offline", name="offline"))
        elif low in SOURCE_NAMES:
            entries.append(Entry("source", name=low))
        else:
            raise DataSpecError(
                f"has an unknown entry {part!r}; use {', '.join(KEYWORDS)}, "
                "or cache:PATH for a price cache file")
    seen = set()
    for e in entries:
        key = (e.kind, e.name, e.path)
        if key in seen:
            raise DataSpecError(f"names {e} twice")
        seen.add(key)
    return entries


def _source(name: str, *, sinopac, finmind_token) -> MarketData:
    if name == "sinopac":
        if sinopac is None:
            raise DataSpecError("names sinopac, which needs a connected Sinopac broker")
        from cjtrade.pkgs.marketdata.sinopac import SinopacMarketData
        return SinopacMarketData(sinopac)
    if name == "finmind":
        from cjtrade.pkgs.marketdata.finmind import FinMindMarketData
        return FinMindMarketData(token=finmind_token)
    from cjtrade.pkgs.marketdata.yfinance import YFinanceMarketData
    return YFinanceMarketData()


def _offline() -> MarketData:
    from cjtrade.pkgs.marketdata.offline import OfflineMarketData
    return OfflineMarketData()


def _chain(items: list) -> MarketData:
    """Compose items right to left: a cache wraps the rest, a source falls back to it."""
    if not items:
        return _offline()
    head, rest = items[0], items[1:]
    if isinstance(head, PriceCache):
        return Cached(_chain(rest), head)
    if not rest:
        return head
    tail = _chain(rest)
    return Fallback([head, *tail.sources]) if isinstance(tail, Fallback) else Fallback([head, tail])


def build(spec: str, *, sinopac=None, finmind_token: Optional[str] = None) -> DataStack:
    """Build the MarketData a spec describes.

    Parameters
    ----------
    spec : str
        See the module docstring.
    sinopac : SinopacBrokerAPI or AccountClient, optional
        A connected Sinopac broker; required when ``sinopac`` is named.
    finmind_token : str, optional
        Defaults to the ``FINMIND_TOKEN`` setting.

    Raises
    ------
    DataSpecError
        The spec does not parse, or names ``sinopac`` without a broker.

    Examples
    --------
    ```python
    build("cache,finmind,yfinance").data    # the default cache in front of FinMind, then yfinance
    build("cache:exp.db").data              # exp.db only
    ```
    """
    entries = parse(spec)
    items: list = []
    caches: List[PriceCache] = []
    live_sources: List[MarketData] = []
    for e in entries:
        if e.kind == "cache":
            cache = PriceCache(e.path)
            caches.append(cache)
            items.append(cache)
        elif e.kind == "source":
            src = _source(e.name, sinopac=sinopac, finmind_token=finmind_token)
            live_sources.append(src)
            items.append(src)
    live = (live_sources[0] if len(live_sources) == 1
            else Fallback(live_sources) if live_sources else _offline())
    return DataStack(entries=entries, data=_chain(items), live=live, caches=caches)
