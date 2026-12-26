"""The data file: one LMDB file, written by scripts/build_database.py and read here.

It maps each range of addresses to what is known about it. The ranges never overlap, so the range that
holds an address is the last one that starts at or before it. IPv4 and IPv6 share the key space: the
build keeps only IPv6 addresses of 2000::/3, far above the IPv4 ones.
"""

import struct
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

import lmdb

RANGES = b"ranges"
"""First address of a range -> its last address, its kind, the id of its provider and of its place."""
PROVIDERS = b"providers"
"""Id -> name of the provider."""
PLACES = b"places"
"""Id -> country code (2 letters), then the city. An id of 0 means none, here and for the providers."""
ABOUT = b"about"
"""DATE -> the day the data was gathered, as an ISO date."""
DATE = b"date"

TABLES = (RANGES, PROVIDERS, PLACES, ABOUT)
RANGE = struct.Struct(">16sBII")
ID = struct.Struct(">I")


class Kind(StrEnum):
    """What the lists say of an address."""

    DATACENTER = "datacenter"
    """A cloud or a hosting provider."""
    VPN = "vpn"
    """A VPN."""
    RELAY = "relay"
    """A privacy relay, such as iCloud Private Relay."""
    TOR = "tor"
    """A Tor exit."""
    PRIVATE = "private"
    """Not an address of the public internet: a private network, the machine itself, a reserved range."""


KIND_CODES: tuple[Kind | None, ...] = (None, Kind.TOR, Kind.RELAY, Kind.VPN, Kind.DATACENTER)
"""A kind is stored as its position here."""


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
    """ISO 3166-1 code of the country, such as "FR"."""


class Database:
    """The data file, open for the life of the process."""

    def __init__(self, path: Path) -> None:
        # lock=False: nobody writes to the file, so readers need no lock and a read-only folder works.
        # Reads then take no lock at all, so a forked process can go on reading through this handle:
        # closing it there instead would wait for ever for a lookup that another thread had begun.
        self._env = lmdb.open(str(path), subdir=False, readonly=True, lock=False, max_dbs=len(TABLES))
        self._ranges, self._providers, self._places, self._about = (
            self._env.open_db(name, create=False) for name in TABLES
        )

    def date(self) -> date:
        """The day the data was gathered."""
        with self._env.begin(db=self._about) as transaction:
            return date.fromisoformat((transaction.get(DATE) or b"").decode())

    def find(self, address: int) -> Result | None:
        """What is known about a public address, or None."""
        key = address.to_bytes(16)
        with self._env.begin() as transaction, transaction.cursor(self._ranges) as cursor:
            # The first range that starts at or after the address, then the one before it
            if cursor.set_range(key):
                if cursor.key() != key and not cursor.prev():
                    return None
            elif not cursor.last():
                return None
            record: tuple[bytes, int, int, int] = RANGE.unpack(cursor.value())
            last, kind, provider_id, place_id = record
            if key > last:
                return None
            provider = transaction.get(ID.pack(provider_id), db=self._providers)
            place = transaction.get(ID.pack(place_id), db=self._places)
        return Result(
            kind=KIND_CODES[kind],
            provider=provider.decode() if provider else None,
            city=place[2:].decode() or None if place else None,
            country=place[:2].decode() if place else None,
        )
