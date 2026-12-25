"""Every signal a run's bots produced, and what became of it.

One row per signal: a sent order's row follows its order to the end, and a
signal that never became an order says why. Kept as JSON lines too, so a
finished or crashed run can still be read.

Usage::

    signals = SignalLog(session_id, path)
    signals.sent(intent)            # a bot asked for an order
    signals.reported(report)        # its order changed
    signals.not_sent("Bot_S1", {"action": "BUY", ..., "why": "size came out 0"}, now)
    signals.rows("Bot_S1")
"""
import json
from collections import defaultdict
from collections import deque
from datetime import datetime
from pathlib import Path

from cjtrade.apps.CJTrade.protocol import OrderIntent
from cjtrade.apps.CJTrade.protocol import OrderReport
from cjtrade.pkgs.logger import get_logger

log = get_logger("engine.signals")

SENT = "SENT"               # asked for, not answered yet
NOT_SENT = "NOT_SENT"       # the signal never became an order

# Rows kept in memory per bot; the file keeps them all.
MAX_ROWS = 20_000


class SignalLog:
    """The run's signals, by bot, in the order they were given."""

    def __init__(self, session_id: str, path: Path | None = None, max_rows: int = MAX_ROWS):
        self._rows: dict[str, deque] = defaultdict(lambda: deque(maxlen=max_rows))
        self._by_order: dict[str, dict] = {}
        self._total: dict[str, int] = defaultdict(int)
        self._unsaved: dict[str, dict] = {}     # bot -> merged row whose count moved
        self._file = None
        if path is not None:
            try:
                self._file = open(path, "w", buffering=1, encoding="utf-8")
                log.info("signal history: %s", path)
            except OSError as e:
                log.warning("signal history not saved: %s", e)
            self._write({"session_id": session_id})

    def sent(self, intent: OrderIntent) -> None:
        """A bot's order intent arrived; its reports update this row."""
        order = intent.order
        if order.id in self._by_order:
            return              # a reused id is refused; the first order keeps its row
        row = self._add(intent.bot_id, order.id, order.created_at, order.product.symbol,
                        order.action.value, order.quantity, order.price, intent.reason,
                        SENT, "")
        self._by_order[order.id] = row

    def reported(self, report: OrderReport) -> None:
        """Bring the order's row up to date with a report."""
        event = report.event
        row = self._by_order.get(event.order_id)
        if row is None:
            return
        row.update(status=event.new_status.value, message=event.message or "",
                   filled_quantity=int(event.filled_quantity or 0),
                   filled_price=event.filled_price, updated_at=_iso(event.timestamp))
        self._write(row)

    def not_sent(self, bot_id: str, signal: dict, when: datetime | None) -> None:
        """A signal that never became an order. Repeats in a row are counted, not listed."""
        rows = self._rows[bot_id]
        last = rows[-1] if rows else None
        key = (signal.get("symbol"), signal.get("action"), signal.get("why"))
        if (last is not None and last["status"] == NOT_SENT
                and (last["symbol"], last["action"], last["message"]) == key):
            last["count"] += 1
            last["updated_at"] = _iso(when)
            self._unsaved[bot_id] = last
            return
        self._add(bot_id, f"{bot_id}-{self._total[bot_id]}", when, signal.get("symbol"),
                  signal.get("action"), signal.get("quantity"), signal.get("price"),
                  signal.get("reason") or "", NOT_SENT, signal.get("why") or "")

    def rows(self, bot_id: str) -> list[dict]:
        """The bot's rows, oldest first."""
        return list(self._rows[bot_id]) if bot_id in self._rows else []

    def total(self, bot_id: str) -> int:
        """How many rows the bot has had, dropped ones included."""
        return self._total.get(bot_id, 0)

    def close(self) -> None:
        """Save the last counts and release the file. Safe to call twice."""
        for bot_id in list(self._unsaved):
            self._save_count(bot_id)
        if self._file is not None:
            self._file.close()
            self._file = None

    def _add(self, bot_id, row_id, when, symbol, action, quantity, price, reason,
             status, message) -> dict:
        self._save_count(bot_id)
        row = {"id": row_id, "bot_id": bot_id, "time": _iso(when), "symbol": symbol,
               "action": action, "quantity": quantity, "price": price, "reason": reason,
               "status": status, "message": message, "filled_quantity": 0,
               "filled_price": None, "updated_at": _iso(when), "count": 1}
        self._rows[bot_id].append(row)
        self._total[bot_id] += 1
        self._write(row)
        return row

    def _save_count(self, bot_id: str) -> None:
        row = self._unsaved.pop(bot_id, None)
        if row is not None:
            self._write(row)

    def _write(self, row: dict) -> None:
        """Append the row as it is now; a reader keeps the last line of each id."""
        if self._file is None:
            return
        try:
            self._file.write(json.dumps(row, ensure_ascii=False) + "\n")
        except (OSError, TypeError, ValueError) as e:
            log.warning("signal history write failed, no longer saved: %s", e)
            self._file = None


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if isinstance(when, datetime) else None
