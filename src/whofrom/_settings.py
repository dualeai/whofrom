"""The settings of whofrom, read from the environment. Only this module reads it."""

import logging
import os
import sys
from pathlib import Path

LIBRARY_LOGGER_NAME = "whofrom"


def configure_logger() -> None:
    """Stay silent unless the application configures logging, and honor WHOFROM_LOG_LEVEL."""
    logger = logging.getLogger(LIBRARY_LOGGER_NAME)
    logger.addHandler(logging.NullHandler())
    level = os.environ.get("WHOFROM_LOG_LEVEL", "").strip().upper()
    if value := logging.getLevelNamesMapping().get(level):  # excludes NOTSET (0) and unknown names (None)
        logger.setLevel(value)


def cache_dir() -> Path:
    """The folder that holds one folder per version: WHOFROM_CACHE_DIR, else the user's cache folder."""
    if chosen := os.environ.get("WHOFROM_CACHE_DIR"):
        return Path(chosen)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "whofrom"
    # XDG Base Directory spec: an empty or relative value is invalid and is ignored
    xdg = Path(os.environ.get("XDG_CACHE_HOME", ""))
    return (xdg if xdg.is_absolute() else Path.home() / ".cache") / "whofrom"


def is_offline() -> bool:
    """Whether WHOFROM_OFFLINE=1 forbids the download."""
    return os.environ.get("WHOFROM_OFFLINE") == "1"


def github_token() -> str | None:
    """GITHUB_TOKEN: raises GitHub's limit of calls per hour."""
    # A token read from a file often ends with a newline. As a header, it is refused by an error that shows it.
    return os.environ.get("GITHUB_TOKEN", "").strip() or None
