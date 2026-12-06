"""The log prefix: a fixed-width level, so every line starts its timestamp in one column."""
import logging

import pytest
from cjtrade.pkgs.logger import Formatter
from cjtrade.pkgs.logger import level_tag


def _line(level, name="cjtrade.brokers.sinopac", msg="hello"):
    record = logging.LogRecord(name, level, __file__, 1, msg, None, None)
    return Formatter().format(record), record


@pytest.mark.parametrize("level, tag", [
    (logging.DEBUG, "DBG"), (logging.INFO, "INF"), (logging.WARNING, "WRN"),
    (logging.ERROR, "ERR"), (logging.CRITICAL, "CRT"),
])
def test_each_level_prints_as_three_letters(level, tag):
    line, _ = _line(level)
    assert line.startswith(f"[{tag}][")


def test_every_level_puts_the_timestamp_in_the_same_column():
    columns = {_line(level)[0].index("][") for level in
               (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL)}
    assert columns == {4}


def test_the_cjtrade_prefix_is_dropped_from_the_name():
    line, _ = _line(logging.INFO)
    assert line.endswith("] brokers.sinopac: hello")


def test_the_record_other_handlers_see_is_left_alone():
    _, record = _line(logging.WARNING)
    assert record.levelname == "WARNING" and record.name == "cjtrade.brokers.sinopac"
    assert not hasattr(record, "level")


def test_an_unregistered_level_is_cut_to_three_letters():
    assert level_tag("NOTICE") == "NOT"
    assert level_tag("X") == "X  "
