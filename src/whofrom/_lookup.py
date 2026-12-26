"""The public functions."""

import threading
from datetime import date
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path

from whofrom._database import Database, Kind, Result
from whofrom._download import ensure_file

_PRIVATE = Result(kind=Kind.PRIVATE, provider=None, city=None, country=None)

_opening = threading.Lock()
_database: Database | None = None


def _open_database() -> Database:
    global _database  # noqa: PLW0603 - one handle per process: LMDB refuses to open a file twice
    if _database is None:
        with _opening:
            if _database is None:
                _database = Database(ensure_file())
    return _database


def _is_public(address: IPv4Address | IPv6Address) -> bool:
    """Whether a machine on the public internet can have this address.

    Python also calls global the addresses of a group (multicast), and IPv6 ones that nobody was given.
    """
    if isinstance(address, IPv6Address) and int(address) >> 125 != 1:  # 2000::/3, the only public part of IPv6
        return False
    return address.is_global and not address.is_multicast


def lookup(ip: str | IPv4Address | IPv6Address) -> Result | None:
    """Say where an IP address is and what is behind it, or None when nothing is known.

    The first lookup of a public address downloads the data file when this machine does not have it yet: see
    `prefetch`.

    Raises:
        ValueError: `ip` is not an address.
        ConfigError, TransientError: the data file cannot be had, as `prefetch` says.
    """
    address = ip_address(str(ip))  # as text: a number or bytes are not addresses here
    if isinstance(address, IPv6Address):  # a server that listens on both families sees 8.8.8.8 as ::ffff:8.8.8.8
        address = address.ipv4_mapped or address
    if not _is_public(address):
        return _PRIVATE
    return _open_database().find(int(address))


def prefetch() -> Path:
    """Download the data file of this version if this machine does not have it yet, open it, and return its path.

    Call it when a server starts or while an image is built, so that no lookup waits for the download, and
    before the application forks: a process forked while the file is downloaded or opened can hang.

    Raises:
        ConfigError: WHOFROM_OFFLINE=1 and the file is missing, the cache folder cannot hold it, GitHub
            refuses GITHUB_TOKEN, or it has no such release.
        TransientError: the network failed, GitHub's limit is reached, or the release is still being published.
    """
    _open_database()
    return ensure_file()


def data_date() -> date:
    """The day the data of this version was gathered. Raises as `prefetch` does."""
    return _open_database().date()
