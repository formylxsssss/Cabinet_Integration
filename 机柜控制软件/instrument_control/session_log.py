"""Persistent bounded communication logs for field diagnostics."""

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys


def communication_log():
    base = (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) if sys.platform == "win32"
            else Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")))
    path = base / "td-cabinet/communication.log"
    logger = logging.getLogger("td.cabinet.communication")
    logger.disabled = False
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        logger.propagate = False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(str(path), maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
        except OSError:
            logger.addHandler(logging.NullHandler())
    return logger, path
