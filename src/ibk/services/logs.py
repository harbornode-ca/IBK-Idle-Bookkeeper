"""Writes IBK log messages to the terminal and to the log file."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

LOGGER_NAME = "ibk"
_MARK = "_ibk_handler"


def setup_logging(log_file: Path) -> None:
    """Replaces any handlers from an earlier call so repeated app starts do not duplicate lines."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        if getattr(handler, _MARK, False):
            logger.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    console = logging.StreamHandler(sys.stdout)
    file_handler = _file_handler(log_file)
    for handler in (console, file_handler):
        handler.setFormatter(formatter)
        setattr(handler, _MARK, True)
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def _file_handler(log_file: Path) -> logging.Handler:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    return logging.FileHandler(log_file, encoding="utf-8")
