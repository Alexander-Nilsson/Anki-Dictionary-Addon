"""
Logging utility for the Anki Dictionary Addon.
"""

import logging
import os
import sys
from logging.handlers import TimedRotatingFileHandler

import aqt

from .paths import get_addon_root

# Define the log format
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"


class _LogFile(TimedRotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        """Ignore errors, e.g. when another program has the file open.

        The default prints them to stderr, which Anki shows in a dialog.
        """


def get_logger(name: str) -> logging.Logger:
    """
    Get a logger with the specified name.

    Args:
        name: The name for the logger.

    Returns:
        logging.Logger: A configured logger instance.
    """
    root = logging.getLogger("AnkiDict")
    root.propagate = False

    # The handlers are shared: Windows cannot rotate a log file that is open
    # more than once.
    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        # Console handler - stdout, because Anki shows an error dialog for
        # anything written to stderr
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.WARNING)
        console_handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(console_handler)

    if not any(isinstance(h, _LogFile) for h in root.handlers):
        # File handler (if Anki is running and we have a path)
        try:
            mw = getattr(aqt, "mw", None)
            if mw and mw.pm:
                log_dir = os.path.join(get_addon_root(), "logs")
                os.makedirs(log_dir, exist_ok=True)

                # A new file every day, keeping the last 3 days
                file_handler = _LogFile(
                    os.path.join(log_dir, "addon.log"),
                    when="midnight",
                    interval=1,
                    backupCount=3,
                    encoding="utf-8",
                )
                file_handler.setLevel(logging.DEBUG)
                file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
                root.addHandler(file_handler)
        except Exception:
            # Logging must never prevent the addon from starting; Anki may not
            # have finished initialising its profile yet.
            pass

    logger = logging.getLogger(f"AnkiDict.{name}")
    # Set base level to DEBUG so handlers can decide what to show
    logger.setLevel(logging.DEBUG)
    return logger
