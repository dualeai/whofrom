"""The public functions."""

from bisect import bisect_right
from datetime import date
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from socket import AF_INET, AF_INET6, inet_ntop, inet_pton

from whofrom._database import Database, Kind, Result
from whofrom._download import ensure_file
from whofrom.exceptions import ConfigError

_PRIVATE = Result(kind=Kind.PRIVATE, provider=None, city=None, country=None)


def _edges(*public: tuple[str, str]) -> tuple[int, ...]:
    return tuple(int(ip_address(edge)) for pair in public for edge in pair)


# What a machine on the public internet can have: from the first address of each pair up to the second one, which
# is reserved again. From the registries of IANA, IPv4 of 2026-12-08 and IPv6 of 2025-10-09:
# https://www.iana.org/assignments/iana-ipv4-special-registry/
# https://www.iana.org/assignments/iana-ipv6-special-registry/
# Where they say neither yes nor no, or have an exception, as Python does: 192.88.99.0/24 is public, and 64:ff9b::/96,
# 2001::/32, 2001:10::/28 and 2002::/16 are not. The `ipaddress` module holds these ranges too, but it is much slower,
# and each version of Python has its own copy.
_PUBLIC_IPV4 = _edges(
    ("1.0.0.0", "10.0.0.0"),
    ("11.0.0.0", "100.64.0.0"),
    ("100.128.0.0", "127.0.0.0"),
    ("128.0.0.0", "169.254.0.0"),
    ("169.255.0.0", "172.16.0.0"),
    ("172.32.0.0", "192.0.0.0"),
    ("192.0.0.9", "192.0.0.11"),
    ("192.0.1.0", "192.0.2.0"),
    ("192.0.3.0", "192.168.0.0"),
    ("192.169.0.0", "198.18.0.0"),
    ("198.20.0.0", "198.51.100.0"),
    ("198.51.101.0", "203.0.113.0"),
    ("203.0.114.0", "224.0.0.0"),
)
_PUBLIC_IPV6 = _edges(
    ("2000::", "2001::"),
    ("2001:1::1", "2001:1::4"),
    ("2001:3::", "2001:4::"),
    ("2001:4:112::", "2001:4:113::"),
    ("2001:20::", "2001:40::"),
    ("2001:200::", "2001:db8::"),
    ("2001:db9::", "2002::"),
    ("2003::", "3fff::"),
    ("3fff:1000::", "4000::"),
)

_database: Database | None = None


def _open_database() -> Database:
    global _database  # noqa: PLW0603 - one open file per process
    database = _database
    if database is None:  # two threads can both come here: the last one stays
        database = _database = Database(ensure_file())
    return database


def _public_number(ip: str) -> int | None:
    """The number of an address, or None when it is not public. ValueError when it is not an address.

    A server that listens on both families sees 8.8.8.8 as ::ffff:8.8.8.8: its number is that of 8.8.8.8.
    """
    if "." in ip:
        family, text, edges = AF_INET, ip.removeprefix("::ffff:"), _PUBLIC_IPV4
    else:
        family, text, edges = AF_INET6, ip, _PUBLIC_IPV6
    try:
        packed = inet_pton(family, text)
    except (OSError, ValueError):  # ValueError: a NUL, or a character that UTF-8 cannot hold
        packed = b""
    # The system reads an address much faster than `ip_address`, but some accept more: macOS takes 1.2.3.04. So its
    # number counts only when it writes the same text back. `ip_address` reads all the rest, outside the `except`:
    # its error is the one to show.
    if packed and inet_ntop(family, packed) == text:
        number = int.from_bytes(packed)
    else:
        address = ip_address(ip)
        if isinstance(address, IPv6Address):
            address = address.ipv4_mapped or address
        number, edges = int(address), _PUBLIC_IPV4 if isinstance(address, IPv4Address) else _PUBLIC_IPV6
    return number if bisect_right(edges, number) % 2 else None  # else after the end of a pair, or before them all


def lookup(ip: str | IPv4Address | IPv6Address) -> Result | None:
    """Say where an IP address is and what is behind it, or None when nothing is known.

    The first lookup of a public address downloads the data file when this machine does not have it yet: see
    `prefetch`.

    Raises:
        ValueError: `ip` is not an address.
        ConfigError, TransientError: the data file cannot be had, as `prefetch` says. Only `prefetch` finds all
            damage: a lookup does not read the whole file.
    """
    number = _public_number(str(ip))  # as text: a number or bytes are not addresses here
    return _PRIVATE if number is None else _open_database().find(number)


def prefetch() -> Path:
    """Download the data file of this version if this machine does not have it yet, check it, and return its path.

    Call it when a server starts or while an image is built, so that no lookup waits for the download, and
    before the application forks: a process forked while the file is downloaded or opened can hang.

    Raises:
        ConfigError: WHOFROM_OFFLINE=1 and the file is missing, the cache folder cannot hold it, the file is
            damaged, GitHub refuses GITHUB_TOKEN, or it has no such release.
        TransientError: the network failed, GitHub's limit is reached, or the release is still being published.
    """
    global _database  # noqa: PLW0603 - as above
    try:
        _open_database().verify()
    except ConfigError:
        _database = None  # the next call opens the file that replaces it
        raise
    return ensure_file()


def data_date() -> date:
    """The day the data of this version was gathered. Raises as `lookup` does."""
    return _open_database().date()
