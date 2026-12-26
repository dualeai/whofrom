"""The public functions."""

import os
import threading
from datetime import date
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path

from whofrom._database import Database, Kind, Result
from whofrom._download import ensure_file

_PRIVATE = Result(kind=Kind.PRIVATE, provider=None, city=None, country=None)

_opening = threading.Lock()
_database: Database | None = None


def _hold_opening() -> None:
    """Before a fork: wait for an opening to end. It takes milliseconds.

    LMDB remembers which files it has opened, and refuses to open one twice. A process forked in the middle
    of an opening would inherit that memory without the handle, and could never open the file.
    """
    _opening.acquire()


def _release_opening() -> None:
    """After a fork, in the parent."""
    _opening.release()


def _renew_opening() -> None:
    """After a fork, in the child: the threads that waited for the lock are gone, so it starts afresh."""
    global _opening  # noqa: PLW0603 - one handle per process
    _opening = threading.Lock()


os.register_at_fork(before=_hold_opening, after_in_parent=_release_opening, after_in_child=_renew_opening)


def _open_database() -> Database:
    global _database  # noqa: PLW0603 - one handle per process: LMDB refuses to open a file twice
    if _database is None:
        path = ensure_file()  # before the lock: a download lasts minutes, and a fork waits for the lock
        with _opening:
            if _database is None:
                _database = Database(path)
    return _database


def _on_the_internet(address: IPv4Address | IPv6Address) -> IPv4Address | IPv6Address:
    """The IPv4 address that an IPv6 one carries (mapped, 6to4 or Teredo), else the address itself.

    A server that listens on both families sees each IPv4 visitor as ::ffff:<IPv4>.
    """
    if isinstance(address, IPv4Address):
        return address
    teredo = address.teredo
    return address.ipv4_mapped or address.sixtofour or (teredo[1] if teredo else address)


def _is_public(address: IPv4Address | IPv6Address) -> bool:
    """Whether a machine on the public internet can have this address.

    Python also calls global the addresses of a group (multicast), and IPv6 ones that nobody was given.
    """
    if isinstance(address, IPv6Address) and int(address) >> 125 != 1:  # 2000::/3, the only public part of IPv6
        return False
    return address.is_global and not address.is_multicast


def lookup(ip: str | IPv4Address | IPv6Address) -> Result | None:
    """Say where an IP address is and what is behind it, or None when nothing is known.

    The first call downloads the data file when this machine does not have it yet: see `prefetch`.

    Raises:
        ValueError: `ip` is not an address.
        TypeError: `ip` is neither text nor an address of the `ipaddress` module.
        ConfigError, TransientError: the data file cannot be had, as `prefetch` says.
    """
    if not isinstance(ip, str | IPv4Address | IPv6Address):  # pyright: ignore[reportUnnecessaryIsInstance] - ip_address() would read a number or bytes as an address
        raise TypeError(f"An IP address must be a str, an IPv4Address or an IPv6Address, not {type(ip).__name__}")
    address = _on_the_internet(ip_address(ip))
    if not _is_public(address):
        return _PRIVATE
    return _open_database().find(int(address))


def prefetch() -> Path:
    """Download the data file of this version if this machine does not have it yet, and return its path.

    Call it when a server starts or while an image is built, so that no lookup waits for the download.

    Raises:
        ConfigError: WHOFROM_OFFLINE=1 and the file is missing, the cache folder cannot hold it, or GitHub
            has no such release.
        TransientError: the network failed, GitHub's limit is reached, or the release is still being published.
    """
    return ensure_file()


def data_date() -> date:
    """The day the data of this version was gathered. Raises as `prefetch` does."""
    return _open_database().date()
