"""CLI renderer: coloured prompts, choices picked with the arrow keys.

``select``, ``multiselect`` and ``checkbox`` open a menu with the cursor on
the default, so Enter on every field repeats the last run. Text, number and
date fields are typed, with the default pre-filled. Without a terminal that
can do this (stdin or stderr not a tty, no termios, ``TERM=dumb``) it falls
back to the numbered prompts of ``legacy-cli``.

Keys: up/down or left/right (also k/j, h/l) move, Enter accepts, Space
toggles in a multiselect, y/n answer a checkbox, Ctrl-C aborts.

Usage::

    FormEngine("form.toml", renderer="cli").run()
"""
from __future__ import annotations

import os
import sys
from typing import Any
from typing import Callable

from ..schema import FormField
from .legacy_cli import form_console  # noqa: F401  re-exported for the engine
from .legacy_cli import LegacyCLIRenderer

try:
    import termios
    import tty
except ImportError:                     # Windows
    termios = tty = None

_TTY = sys.stderr.isatty()

# Keys as read_key() names them.
UP, DOWN, LEFT, RIGHT, ENTER, SPACE = "up", "down", "left", "right", "enter", "space"
_ESCAPES = {"[A": UP, "[B": DOWN, "[C": RIGHT, "[D": LEFT, "OA": UP, "OB": DOWN,
            "OC": RIGHT, "OD": LEFT}
_LETTERS = {"k": UP, "j": DOWN, "h": LEFT, "l": RIGHT, " ": SPACE,
            "\r": ENTER, "\n": ENTER}


def arrow_keys_available() -> bool:
    """Whether this process can read single keys from a terminal and redraw it."""
    return (termios is not None and sys.stdin.isatty() and sys.stderr.isatty()
            and os.environ.get("TERM", "") not in ("", "dumb"))


def read_key() -> str:
    """One key press from stdin, without waiting for Enter.

    Ctrl-C still raises KeyboardInterrupt (cbreak mode keeps ISIG).
    """
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = os.read(fd, 1).decode(errors="ignore")
        if ch == "\x1b":
            ch += os.read(fd, 2).decode(errors="ignore")
            return _ESCAPES.get(ch[1:], "esc")
        if ch == "\x03":
            raise KeyboardInterrupt
        return _LETTERS.get(ch, ch.lower())
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def menu_step(cursor: int, count: int, key: str) -> int:
    """The cursor after `key`; it wraps at both ends."""
    if key in (UP, LEFT):
        return (cursor - 1) % count
    if key in (DOWN, RIGHT):
        return (cursor + 1) % count
    return cursor


class CLIRenderer(LegacyCLIRenderer):
    """The default terminal renderer: colours and arrow-key menus.

    Parameters
    ----------
    keys : callable, optional
        Returns the next key press; for tests. Given keys also force menus on
        without a terminal.
    """

    if _TTY:
        BOLD, DIM, ACCENT = "\033[1m", "\033[2m", "\033[96m"
        OK, BAD, RESET = "\033[92m", "\033[91m", "\033[0m"
        RULE, HEAVY_RULE = "─", "═"
        POINTER, MARK, DONE = "▸", "←", "✓ All fields collected."

    def __init__(self, keys: Callable[[], str] | None = None) -> None:
        self._keys = keys
        self._menus = keys is not None or arrow_keys_available()

    def _key(self) -> str:
        return self._keys() if self._keys is not None else read_key()

    def _draw(self, lines: list[str], previous: int) -> int:
        """Redraw the menu in place: up over the last frame, clear, print."""
        out = sys.stderr
        if previous:
            out.write(f"\033[{previous}F\033[J")
        out.write("\n".join(lines) + "\n")
        out.flush()
        return len(lines)

    def _settle(self, shown: int, answer: str) -> None:
        """Replace the menu by one line with the answer."""
        self._draw([f"  {self.ACCENT}{self.POINTER}{self.RESET} {answer}"], shown)

    def _option_line(self, label: str, current: bool, prefix: str = "") -> str:
        if current:
            return f"  {self.ACCENT}{self.POINTER} {prefix}{self.BOLD}{label}{self.RESET}"
        return f"    {self.DIM}{prefix}{self.RESET}{label}"

    # ------------------------------------------------------------------
    def _prompt_select(self, f: FormField, default: Any) -> Any:
        options = f.eff_options or []
        if not self._menus or not options:
            return super()._prompt_select(f, default)
        names = [str(o) for o in options]
        cursor = names.index(str(default)) if str(default) in names else 0
        shown = 0
        while True:
            shown = self._draw([self._option_line(n, i == cursor)
                                for i, n in enumerate(names)], shown)
            key = self._key()
            if key == ENTER:
                self._settle(shown, names[cursor])
                return options[cursor]
            cursor = menu_step(cursor, len(options), key)

    def _prompt_multiselect(self, f: FormField, default: Any) -> list[str]:
        options = f.eff_options or []
        if not self._menus or not options:
            return super()._prompt_multiselect(f, default)
        names = [str(o) for o in options]
        picked = {str(o) for o in default} if isinstance(default, list) else set()
        cursor, shown, note = 0, 0, f"{self.DIM}  Space toggles, Enter accepts{self.RESET}"
        while True:
            lines = [self._option_line(n, i == cursor, "[x] " if n in picked else "[ ] ")
                     for i, n in enumerate(names)]
            shown = self._draw(lines + [note], shown)
            key = self._key()
            if key == SPACE:
                picked ^= {names[cursor]}
            elif key == ENTER:
                if picked or f.optional:
                    chosen = [n for n in names if n in picked]
                    self._settle(shown, ", ".join(chosen) or "(none)")
                    return chosen
                note = f"{self.BAD}  Pick at least one (Space).{self.RESET}"
            else:
                cursor = menu_step(cursor, len(options), key)

    def _prompt_checkbox(self, f: FormField, default: Any) -> bool:
        if not self._menus:
            return super()._prompt_checkbox(f, default)
        value, shown = bool(default), 0
        while True:
            yes = f"{self.ACCENT}{self.BOLD}[Yes]{self.RESET}" if value else f"{self.DIM} Yes {self.RESET}"
            no = f"{self.DIM} No {self.RESET}" if value else f"{self.ACCENT}{self.BOLD}[No]{self.RESET}"
            shown = self._draw([f"  {self.ACCENT}{self.POINTER}{self.RESET} {yes}  {no}"], shown)
            key = self._key()
            if key in ("y", "n"):
                value = key == "y"
                key = ENTER
            if key == ENTER:
                self._settle(shown, "Yes" if value else "No")
                return value
            if key in (UP, DOWN, LEFT, RIGHT):
                value = not value
