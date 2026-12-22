"""Legacy CLI renderer: plain-text prompts, choices picked by number.

No colours, no cursor movement and ASCII only, so it works on any terminal,
a serial console or a pipe. ``cli`` builds on it with arrow-key menus.

Usage::

    FormEngine("form.toml", renderer="legacy-cli").run()
"""
from __future__ import annotations

import logging
import re
import sys
from typing import Any

from cjtrade.pkgs.logger import get_console

from ..base_renderer import FormRenderer
from ..schema import FormField
from ..schema import FormSchema


def form_console() -> logging.Logger:
    """The console for form UI text: bare messages on stderr.

    stdout carries the export lines that ``eval "$(...)"`` captures, so the
    form's own text goes to stderr.
    """
    return get_console("form", stream="stderr")


_out = form_console()

# readline pre-fill support (Linux/macOS; skipped on Windows)
try:
    import readline as _rl
    _HAS_READLINE = True
except ImportError:
    _HAS_READLINE = False

_ANSI = re.compile(r"(\033\[[0-9;]*m)")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _rl_safe(prompt: str) -> str:
    """Mark ANSI sequences as non-printing for readline, so it counts the width right."""
    if not _HAS_READLINE:
        return prompt
    return _ANSI.sub(r"\001\1\002", prompt)


def _prefill_input(prompt: str, prefill: str) -> str:
    """Write `prompt` and pre-fill the edit buffer with `prefill` via readline.

    With stdout captured (``eval "$(...)"``) CPython skips readline, so the
    prompt goes to stderr and the input is plain.
    """
    if sys.stdout.isatty():
        rl_prompt = _rl_safe(prompt) if _HAS_READLINE else prompt
        if _HAS_READLINE and prefill:
            _rl.set_startup_hook(lambda: _rl.insert_text(str(prefill)))
            try:
                return input(rl_prompt)
            finally:
                _rl.set_startup_hook(None)
        return input(rl_prompt)
    sys.stderr.write(prompt)
    sys.stderr.flush()
    return input("")


class LegacyCLIRenderer(FormRenderer):
    """Renders each field as a plain terminal prompt.

    - Required fields are marked with ``*`` after the label.
    - The default is pre-filled (readline) and shown in brackets; Enter takes it.
    - ``select`` and ``multiselect`` list numbered options; ``checkbox`` takes y / n.
    - Ctrl-C raises ``KeyboardInterrupt`` (handled by the engine).

    Subclasses restyle it through the class attributes below.
    """

    BOLD = DIM = ACCENT = OK = BAD = RESET = ""
    RULE, HEAVY_RULE = "-", "="
    POINTER, MARK, DONE = ">", "<-", "All fields collected."

    def render(self, schema: FormSchema) -> dict[str, Any]:
        """Prompt for each field in order, writing all UI to stderr.

        Returns
        -------
        dict
            ``{field_name: value}``, without display-only fields.
        """
        rule = self.HEAVY_RULE * 56
        _out.info(f"\n{self.BOLD}{self.ACCENT}{rule}{self.RESET}")
        _out.info(f"{self.BOLD}{self.ACCENT}  {schema.title}{self.RESET}")
        _out.info(f"{self.BOLD}{self.ACCENT}{rule}{self.RESET}")
        _out.info(f"{self.DIM}  Ctrl-C to abort.{self.RESET}\n")
        results: dict[str, Any] = {}
        for f in schema.fields:
            val = self._prompt_field(f)
            if f.type != "display":
                results[f.name] = val
        _out.info(f"\n{self.OK}{self.DONE}{self.RESET}\n")
        return results

    # ------------------------------------------------------------------
    def _prompt_field(self, f: FormField) -> Any:
        if f.type == "display":
            return self._render_display(f)
        default = f.resolved_default()
        if self.RESET:
            # So a dim hint from the previous field cannot bleed into this label.
            sys.stderr.write(self.RESET)
            sys.stderr.flush()
        required = "" if f.optional else f"{self.BAD}*{self.RESET}"
        hints = self._build_hints(f, default)
        hint_str = f"  {self.DIM}{hints}{self.RESET}" if hints else ""
        _out.info(f"  {self.BOLD}{f.label}{required}{self.RESET}{hint_str}")
        if f.type == "select":
            return self._prompt_select(f, default)
        if f.type == "multiselect":
            return self._prompt_multiselect(f, default)
        if f.type == "checkbox":
            return self._prompt_checkbox(f, default)
        if f.type == "date":
            return self._prompt_date(f, default)
        return self._prompt_text(f, default)  # text | number | file

    @staticmethod
    def _build_hints(f: FormField, default: Any) -> str:
        parts: list[str] = []
        if f.type == "number":
            if f.eff_min is not None:
                parts.append(f"min={f.eff_min:g}")
            if f.eff_max is not None:
                parts.append(f"max={f.eff_max:g}")
            if f.eff_step is not None:
                parts.append(f"step={f.eff_step:g}")
        if f.type == "date":
            parts.append("YYYY-MM-DD")
        if f.type == "file" and f.eff_filter:
            parts.append(f.eff_filter)
        if f.placeholder and (default is None or str(default) != f.placeholder):
            parts.append(f.placeholder)
        if f.env_in:
            parts.append(f"${{env:{f.env_in}}}")
        return f"({', '.join(parts)})" if parts else ""

    def _ask(self, hint: str) -> str:
        """One line of input after the pointer; EOF reads as empty."""
        try:
            sys.stderr.write(_rl_safe(f"  {self.ACCENT}{self.POINTER} {hint} {self.RESET}"))
            sys.stderr.flush()
            return input("").strip()
        except EOFError:
            return ""

    # ------------------------------------------------------------------
    def _prompt_select(self, f: FormField, default: Any) -> Any:
        options = f.eff_options or []
        default_str = str(default) if default is not None else ""
        default_idx: int | None = None
        for i, opt in enumerate(options, 1):
            marker = f" {self.OK}{self.MARK}{self.RESET}" if str(opt) == default_str else ""
            _out.info(f"    {self.DIM}{i}){self.RESET} {opt}{marker}")
            if str(opt) == default_str:
                default_idx = i
        hint = f"[{default_idx}]" if default_idx else ""
        while True:
            raw = self._ask(hint)
            if raw == "" and default_idx is not None:
                return options[default_idx - 1]
            try:
                idx = int(raw)
                if 1 <= idx <= len(options):
                    return options[idx - 1]
            except ValueError:
                if raw in [str(o) for o in options]:
                    return options[[str(o) for o in options].index(raw)]
            _out.info(f"  {self.DIM}  Enter a number 1-{len(options)}.{self.RESET}")

    def _prompt_checkbox(self, f: FormField, default: Any) -> bool:
        default_bool = bool(default)
        yn = "Y/n" if default_bool else "y/N"
        while True:
            raw = self._ask(f"[{yn}]:").lower()
            if raw == "":
                return default_bool
            if raw in ("y", "yes", "true", "1"):
                return True
            if raw in ("n", "no", "false", "0"):
                return False
            _out.info(f"  {self.DIM}  Please enter y or n.{self.RESET}")

    def _prompt_multiselect(self, f: FormField, default: Any) -> list[str]:
        options = f.eff_options or []
        selected = {str(o) for o in default} if isinstance(default, list) else set()
        for i, opt in enumerate(options, 1):
            marker = f" {self.OK}{self.MARK}{self.RESET}" if str(opt) in selected else ""
            _out.info(f"    {self.DIM}{i}){self.RESET} {opt}{marker}")
        _out.info(f"  {self.DIM}  Space or comma-separated numbers (e.g. 1 3){self.RESET}")
        default_hint = ",".join(str(i) for i, o in enumerate(options, 1) if str(o) in selected)
        hint = f"[{default_hint}]" if default_hint else ""
        while True:
            raw = self._ask(hint)
            if raw == "" and selected:
                return [str(o) for o in options if str(o) in selected]
            if not raw:
                if f.optional:
                    return []
                _out.info(f"  {self.DIM}  At least one selection required.{self.RESET}")
                continue
            result: list[str] = []
            for token in raw.replace(",", " ").split():
                if token.isdigit() and 1 <= int(token) <= len(options):
                    result.append(str(options[int(token) - 1]))
                elif token in [str(o) for o in options]:
                    result.append(token)
                else:
                    _out.info(f"  {self.DIM}  '{token}' is not a valid option.{self.RESET}")
                    result = []
                    break
            if result:
                return result

    def _prompt_date(self, f: FormField, default: Any) -> str | None:
        entry = str(default) if default is not None else ""
        bracket = f"{self.DIM}[{entry}]{self.RESET}" if entry else ""
        prompt = f"  {self.ACCENT}{self.POINTER} {self.RESET}{bracket}{self.ACCENT}: {self.RESET}"
        while True:
            try:
                raw = _prefill_input(prompt, entry).strip()
            except EOFError:
                raw = entry
            if not raw:
                return default
            if _DATE_RE.match(raw):
                return raw
            _out.info(f"  {self.BAD}  Expected YYYY-MM-DD (e.g. 2026-01-15).{self.RESET}")

    def _render_display(self, f: FormField) -> None:
        heading = f.config.get("heading", f.label)
        body = f.config.get("body", "")
        if heading:
            _out.info(f"  {self.BOLD}{heading}{self.RESET}")
        if body:
            _out.info(f"  {self.DIM}{body}{self.RESET}")
        _out.info("")

    def _prompt_text(self, f: FormField, default: Any) -> Any:
        prefill = str(default) if default is not None else ""
        bracket = f"{self.DIM}[{prefill}]{self.RESET}" if prefill else ""
        prompt = f"  {self.ACCENT}{self.POINTER} {self.RESET}{bracket}{self.ACCENT}: {self.RESET}"
        while True:
            try:
                raw = _prefill_input(prompt, prefill).strip()
            except EOFError:
                raw = prefill
            if raw == "":
                if not f.optional and default is None:
                    _out.info(f"  {self.DIM}  This field is required.{self.RESET}")
                    continue
                return default
            if f.type == "number":
                try:
                    val = f.coerce(raw)
                except ValueError:
                    _out.info(f"  {self.DIM}  Please enter a valid number.{self.RESET}")
                    continue
                if f.eff_min is not None and val < f.eff_min:
                    _out.info(f"  {self.DIM}  Minimum value is {f.eff_min:g}.{self.RESET}")
                    continue
                if f.eff_max is not None and val > f.eff_max:
                    _out.info(f"  {self.DIM}  Maximum value is {f.eff_max:g}.{self.RESET}")
                    continue
                return val
            return raw
