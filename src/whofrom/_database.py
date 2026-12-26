"""The data file: one LMDB file, written by scripts/build_database.py and read here.

Two tables answer two questions: LISTS says what is behind an address, and PLACES where it is. Each maps the
last address of a range to a text, "" when nothing is known. The ranges leave no gap, so the first one that
ends at or after an address holds it. IPv4 and IPv6 share the numbers: `lookup` asks only for IPv6 addresses of
2000::/3, far above the IPv4 ones.

An installed version reads only the file that its own commit built, so the format can change freely.
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

import lmdb

LISTS = b"lists"
"""The text: the kind, the provider and the place, between tabs. The last two can be empty."""
PLACES = b"places"
"""The text: the country code (2 letters), then the city."""
DATE = b"date"
"""Outside the tables: the day the data was gathered, as an ISO date."""


class Kind(StrEnum):
    """What is behind an address."""

    DATACENTER = "datacenter"
    """In a range of a cloud or a hosting provider."""
    VPN = "vpn"
    """In a range of a VPN provider."""
    RELAY = "relay"
    """A privacy relay, such as iCloud Private Relay."""
    TOR = "tor"
    """A Tor exit."""
    PRIVATE = "private"
    """Not an address of the public internet: a private network, the machine itself, a reserved range."""


@dataclass(frozen=True, slots=True)
class Result:
    """What is known about an address. A field is None when nothing is known."""

    kind: Kind | None
    """None: the address is in none of the lists. It does not mean a home connection."""
    provider: str | None
    """Who runs it, such as "AWS" or "iCloud Private Relay"."""
    city: str | None
    """Name of the city, a best guess."""
    country: str | None
    """ISO 3166-1 code of the country, such as "FR", or "XK" for Kosovo."""


class Database:
    """The data file, open for the life of the process."""

    def __init__(self, path: Path) -> None:
        # lock=False: nobody writes to the file, so a read-only folder works, and so does a forked process
        self._env = lmdb.open(str(path), subdir=False, readonly=True, lock=False, max_dbs=2)
        self._lists = self._env.open_db(LISTS, create=False)
        self._places = self._env.open_db(PLACES, create=False)

    def date(self) -> date:
        """The day the data was gathered."""
        with self._env.begin() as transaction:
            return date.fromisoformat((transaction.get(DATE) or b"").decode())

    def find(self, address: int) -> Result | None:
        """What is known about a public address, or None."""
        key = address.to_bytes(16)
        with self._env.begin() as transaction:
            kind, provider, place = (_text(transaction.cursor(self._lists), key) or "\t\t").split("\t")
            place = place or _text(transaction.cursor(self._places), key)
        if not (kind or place):
            return None
        return Result(
            kind=Kind(kind) if kind else None,
            provider=provider or None,
            city=place[2:] or None,
            country=place[:2] or None,
        )


def _text(cursor: lmdb.Cursor, key: bytes) -> str:
    """The text of the range that holds an address."""
    return bytes(cursor.value()).decode() if cursor.set_range(key) else ""
