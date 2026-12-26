"""Look up an IP address offline: its city and country, and what is behind it.

>>> from whofrom import lookup
>>> answer = lookup("10.0.0.1")
>>> answer.kind
<Kind.PRIVATE: 'private'>
"""

import sys

from whofrom.exceptions import ConfigError, TransientError, WhofromError

if sys.platform == "win32":  # no fcntl there, so no lock between processes
    raise ConfigError("whofrom runs on Linux or macOS, not on Windows. On Windows, run it in WSL2.")

from whofrom._database import Kind, Result
from whofrom._lookup import data_date, lookup, prefetch
from whofrom._settings import configure_logger
from whofrom._version import __version__

__all__ = [
    "ConfigError",
    "Kind",
    "Result",
    "TransientError",
    "WhofromError",
    "__version__",
    "data_date",
    "lookup",
    "prefetch",
]

configure_logger()
