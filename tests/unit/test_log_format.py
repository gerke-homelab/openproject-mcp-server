"""One record is one line, whatever it contains."""

import logging
import sys

from src.log_format import FORMAT, LineFormatter


def record(message, exc_info=None):
    return logging.LogRecord("n", logging.INFO, "p", 1, message, (), exc_info)


def test_control_characters_are_escaped():
    text = LineFormatter(FORMAT).format(record("a\r\nb\x1b[31m\x85\u2028c\x00é"))
    assert text.endswith(r"a\r\nb\x1b[31m\x85\u2028c\x00é")


def test_every_line_of_a_traceback_is_indented():
    try:
        raise ValueError("bad\n2027-01-01 - forged - INFO - line")
    except ValueError:
        text = LineFormatter(FORMAT).format(record("failed", sys.exc_info()))
    first, *rest = text.split("\n")
    assert first.endswith("failed")
    assert len(rest) > 2
    assert all(line.startswith("  | ") for line in rest)
