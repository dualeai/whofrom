"""The data file: one flat file. `write` makes it from rows, and `Database` reads it.

1. What it holds. 2. The parts. 3. A lookup, step by step. 4. How to change the format. 5. What we did not choose.
Sizes, counts and times are those of the data of 2026-12-26: 7 million rows, 35.1 MB, 12.2 MB with zstd.


1. What it holds
================

A row is a range of addresses: its first address, and its answer (a `Result`, or None). A range ends where the next
one starts, so the last row that starts at or before an address is the row of that address. Each lookup is a search
for that row.

        first address    answer
        0.0.0.0          None
        3.5.140.0        AWS, Seoul, KR       3.5.141.7 is here
        3.5.144.0        Ashburn, US

The layout follows from three facts:

- Python is slow, and `bisect` is written in C. So a lookup has no loop: it is a few calls of `bisect` on sorted
  columns of numbers. The system maps the file in memory, and `memoryview.cast` reads the numbers in place.
- Few answers, many rows: 170,000 answers for 7 million rows. So a row holds the number of its answer.
- Numbers of the same sort compress well side by side. So the file has a column for each field, not a record for
  each row.


2. The parts
============

        HEAD        the day of the data, the CRC-32 of the parts, then the size of each part
        HEAD_CHECK  CRC-32 of HEAD
        parts       one after the other, in the order of PARTS

All numbers are unsigned and little-endian. The rows of IPv4 come first, then those of IPv6: r is the number of a row.

Starts of IPv4: `index4`, `starts4` (6.9 MB, 3.3 million rows)
    `index4[n]` is the first row that starts at or after the /16 network n. It has 65,537 numbers: the last one is the
    count of IPv4 rows. `starts4[r]` is the last 16 bits of the start of row r: the index gives the first 16.
    When no row starts between the /16 and the address, the row just before holds it: it began in another /16.

Starts of IPv6: `bases6`, `shifts6`, `widths6`, `places6`, `steps6_1`, `_2`, `_4`, `_8` (8.4 MB, 3.7 million rows)
    A row starts at a /64 network: a number of 64 bits. The rows are in blocks of ROWS. Block b starts at the network
    `bases6[b]`, and each of its rows is a step from there. The last `shifts6[b]` bits of all its steps are zero, so
    they are left out. The steps are in the column with 1, 2, 4 or 8 bytes for each number, as `widths6[b]` says
    (0 to 3), from number `places6[b]` on: a count of numbers, not of bytes. 81 % of the blocks need 1 or 2 bytes.
    The last row is repeated to fill the last block.
    The first row is network 0. Its numbers are those of IPv4 too: here it starts where IPv4 ends.

Answers: `answers_low`, `answers_high`, `ends`, `texts` (19.4 MB)
    The number of an answer has 18 bits. `answers_low[r]` holds the low 16. `answers_high[r // 4]` holds the other 2
    for four rows, the first one in the lowest bits.
    The text of answer a is the UTF-8 bytes `ends[a]` to `ends[a + 1]` of `texts`: "kind TAB provider TAB place". The
    place is the code of the country (2 letters), then the city. What is not known is empty.
    Answer 0 is an empty text: None. The others come in the order of their first use.

Cut networks: `side_networks`, `side_halves`, `side_answers` (0.4 MB, 9,123 networks)
    A few lists give ranges smaller than a /64. The row of such a network has the answer CUT, whose text is empty, and
    the side table has a row for each part of it: the network, the last 64 bits of the first address, and the answer.
    The first part starts at 0. The networks after a cut one, up to the next row, have the answer of its last part.


3. A lookup, step by step
=========================

8.8.8.8 is the number 134,744,072: the /16 network 2,056, and 2,056 again for the last 16 bits.

        index4[2056], index4[2057]                      79,548 and 79,605: the row is among these 57, or just before
        bisect_right(starts4, 2056, 79548, 79605) - 1   row 79,554: it starts at 2,048, so at 8.8.8.0
        answers_low[79554]                              15,682
        answers_high[79554 // 4] >> 2 * (79554 % 4) & 3 0
        0 << 16 | 15682                                 answer 15,682
        texts[ends[15682] : ends[15683]]                "datacenter TAB Google TAB USMountain View"

2a00:1450:4007:80e::200e is in the network 0x2a0014504007080e.

        bisect_right(bases6, network) - 1               block 43,003, which starts at 0x2a00144800000000
        (network - base) >> 16                          step 540,679: shifts6 says 16
        bisect_right(steps6_4, step, 424576, 424640)    the row 52 of the block: widths6 says 2, places6 424,576
        index4[-1] + 43003 * 64 + 52                    row 6,065,863, then the same as above


4. How to change the format
===========================

A version reads only the file of its own release, so the format can change with any version: there is no number of the
format, and no code for old files. Only a clone of the repository can meet a file of another format, because it takes
the one of the latest release. The head refuses that file when PARTS has changed, but it does not see that a part has
another meaning. Until the next release, a clone needs the file that `make build` makes.

- Change `write` and `Database` together. `Database.rows` reads the whole file without a search. `make build` compares
  it with what was written, and asks `find` for a sample: a difference stops the release. So `write` has no checks of
  its own, but for the order of the rows and the number of answers.
- 18 bits number MOST_ANSWERS answers. If the lists need more, give each row 4 high bits in place of 2: 1.8 MB more.
- Do not slice a memoryview in `find`: the comment in `__init__` says why.


5. What we did not choose
=========================

"Less" and "more" compare with our file, before and after zstd. "Find" is the time from the number of an address to the
number of its answer, IPv4 / IPv6: 0.8 / 1.4 us here, on a loaded arm64 machine. A whole `Database.find` also makes the
`Result`: 1.5 / 2.5 us.

Another store
    LMDB, until v0.1.0. 275 MB, 36 MB with zstd, and a compiled package to install. `Database.find` took 3.6 / 3.5 us.
        We lose a format that others test and maintain: this file and its tests are the price.
    SQLite. 109 MB without the texts, find 1.7 / 1.9 us. The best choice if nobody wants to keep a format of our own.
    MMDB, the usual format of such data. 92 MB for its tree alone, and 7 to 27 us in Python: the tree has a step for
        each bit. We lose the tools that read it.
    Tries (Poptrie), Elias-Fano, Eytzinger order, learned indexes. Fast or small in C, but each needs a loop, and a
        loop in Python costs more than the whole `bisect`.

Fewer bytes on the disk
    Blocks packed by bits. 8 MB less, but 4.5 MB more with zstd, which finds nothing to repeat, and twice the time.
    "Same answer as 2, 3 or 4 rows before", true for 39 % of the rows. 7.5 MB less, 0.4 MB less with zstd, but 0.8 to
        1.1 us more.
    A list of the answers of each 256 rows, and 1 byte for each row. 6 MB less, 0.2 MB less with zstd, 0.3 us more.
    IPv6 blocks of variable length. 1.9 MB less, 0.1 MB less with zstd, and 20 more lines to choose where to cut.
    Texts in groups of 32, with one end for each group. 0.5 MB less, 0.2 MB less with zstd, but 1.4 us more: a lookup
        must split the group.
    The first two are worth another look with a reader in a compiled language, where a loop costs little.

Fewer bytes to download
    xz in place of zstd. 1.4 MB less, but 0.6 s more for each install.
    The two bytes of `starts4` in two columns. 0.9 MB less, but a second search, and more code.
    The answers in the order of kind, provider, country and use. 0.4 MB less, but each row gets its number twice.
    A format for the download alone. 2.5 MB less, but 3 s and 920 MB of memory to rebuild the file.

Simpler
    3 bytes for the number of an answer. One column in place of two, but 5.3 MB more, and `memoryview` has no such type.
    128 bits for each IPv6 start, and no side table. 9,123 networks need it, and 3.7 million rows would pay for it.
    One table for the lists and one for the places, as in the sources. The builder would not merge them, but the file
        is 2 % larger and each lookup searches twice: 0.6 to 1.2 us more.
    A cache of answers. Only the caller knows which addresses come back: README shows how to add one.
    A check of the whole file at each start. It takes about 1 ms and reads 35 MB from the disk, so `prefetch` does it,
        and `lookup` only checks the head and the size.
"""

import mmap
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from itertools import accumulate, batched, groupby, pairwise
from math import gcd
from operator import itemgetter
from pathlib import Path
from struct import Struct
from typing import Literal
from zlib import crc32

from whofrom.exceptions import ConfigError

PARTS: dict[str, Literal["B", "H", "I", "Q"]] = {
    "index4": "I",
    "starts4": "H",
    "bases6": "Q",
    "shifts6": "B",
    "widths6": "B",
    "places6": "I",
    "steps6_1": "B",
    "steps6_2": "H",
    "steps6_4": "I",
    "steps6_8": "Q",
    "answers_low": "H",
    "answers_high": "B",
    "ends": "I",
    "texts": "B",
    "side_networks": "Q",
    "side_halves": "Q",
    "side_answers": "I",
}
"""The parts of the file, and the size of their numbers: 1, 2, 4 or 8 bytes for B, H, I and Q."""
HEAD = Struct(f"<10sI{len(PARTS)}Q")
"""The day of the data (an ISO date), the CRC-32 of the parts, then the size of each part in bytes."""
HEAD_CHECK = Struct("<I")
"""The CRC-32 of HEAD, right after it."""
ROWS = 64
"""The rows of a block of IPv6. With 32 the file is 1 % smaller, but it has twice the blocks to search."""
CUT = 1
"""The answer that sends a lookup to the side table."""
MOST_ANSWERS = 1 << 18
"""What the 18 bits of a row can number: 170,214 are used."""
IPV4_END = 1 << 32
"""The first number that is not one of IPv4."""
HALF = (1 << 64) - 1
"""The last 64 bits of an address."""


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


type Row = tuple[int, Result | None]
"""The first address of a range, and what is known of it, up to the next row. IPv4 and IPv6 share the numbers."""


class Database:
    """The data file, open for the life of the process."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._file, self._day, self._check, sizes = _open(path)
        whole = memoryview(self._file)
        bounds = pairwise(accumulate(sizes, initial=HEAD.size + HEAD_CHECK.size))
        # Every view is made here, and a lookup only reads numbers of them. Without the GIL, threads that slice one
        # memoryview can release it for all: https://github.com/python/cpython/pull/156248. A slice of the mmap, or a
        # list, takes a lock instead, which a process forked at that moment never gets back: hence `bytes` and a tuple.
        views = {
            name: whole[first:end].cast(letter)
            for (name, letter), (first, end) in zip(PARTS.items(), bounds, strict=True)
        }
        self._index4, self._starts4 = views["index4"], views["starts4"]
        self._bases6, self._shifts6 = views["bases6"], views["shifts6"]
        self._widths6, self._places6 = views["widths6"], views["places6"]
        self._steps6 = views["steps6_1"], views["steps6_2"], views["steps6_4"], views["steps6_8"]
        self._answers_low, self._answers_high = views["answers_low"], views["answers_high"]
        self._ends, self._texts = views["ends"], views["texts"].tobytes()
        self._side_networks, self._side_halves = views["side_networks"], views["side_halves"]
        self._side_answers = views["side_answers"]

    def verify(self) -> None:
        """Read the whole file, and raise when it is not what the build wrote. A lookup does not do it."""
        with memoryview(self._file) as whole, whole[HEAD.size + HEAD_CHECK.size :] as body:
            if crc32(body) != self._check:
                raise _damaged(self._path)

    def date(self) -> date:
        """The day the data was gathered."""
        return self._day

    def find(self, address: int) -> Result | None:
        """What is known about a public address, or None."""
        try:
            if address < IPV4_END:
                network = address >> 16
                first, end = self._index4[network], self._index4[network + 1]
                row = bisect_right(self._starts4, address & 0xFFFF, first, end) - 1  # maybe of a network before
            else:
                network = address >> 64
                block = bisect_right(self._bases6, network) - 1
                step = (network - self._bases6[block]) >> self._shifts6[block]
                first = self._places6[block]
                after = bisect_right(self._steps6[self._widths6[block]], step, first, first + ROWS)
                row = self._index4[-1] + block * ROWS + after - first - 1
            number = self._number(row)
            if number == CUT:
                first, end = bisect_left(self._side_networks, network), bisect_right(self._side_networks, network)
                number = self._side_answers[bisect_right(self._side_halves, address & HALF, first, end) - 1]
            return _result(self._texts[self._ends[number] : self._ends[number + 1]].decode())
        except (IndexError, ValueError) as error:  # a ValueError of `lookup` means "not an IP address"
            raise _damaged(self._path) from error

    def rows(self) -> Iterator[Row]:
        """Every range of the file, in order, for the check that ends the build.

        It reads all the parts and never searches: so it finds a fault of `write` that `find` would hide, and the other
        way round.
        """
        return joined(self._each_row())

    def _each_row(self) -> Iterator[Row]:
        """As the file has them: `joined` drops the repeated rows at the end of the last block."""
        answers = [_result(self._texts[first:end].decode()) for first, end in pairwise(self._ends)]
        for network in range(1 << 16):
            for row in range(self._index4[network], self._index4[network + 1]):
                yield network << 16 | self._starts4[row], answers[self._number(row)]
        side = 0
        for row in range(len(self._bases6) * ROWS):
            block, at = divmod(row, ROWS)
            step = self._steps6[self._widths6[block]][self._places6[block] + at]
            network = self._bases6[block] + (step << self._shifts6[block])
            number = self._number(self._index4[-1] + row)
            if number != CUT:
                yield max(network << 64, IPV4_END), answers[number]  # network 0 begins with all of IPv4
            while number == CUT and side < len(self._side_networks) and self._side_networks[side] == network:
                yield max(network << 64 | self._side_halves[side], IPV4_END), answers[self._side_answers[side]]
                side += 1

    def _number(self, row: int) -> int:
        """The number of the answer of a row."""
        return self._answers_low[row] | (self._answers_high[row >> 2] >> 2 * (row & 3) & 3) << 16


def _result(text: str) -> Result | None:
    """What the text of an answer says."""
    if not text:
        return None
    kind, provider, place = text.split("\t")
    return Result(
        kind=Kind(kind) if kind else None,
        provider=provider or None,
        city=place[2:] or None,
        country=place[:2] or None,
    )


def _open(path: Path) -> tuple[mmap.mmap, date, int, list[int]]:
    """The file, its day, the check of its parts and their sizes, or an error when it is not a whole file of ours."""
    try:
        with path.open("rb") as file:
            head, head_check = file.read(HEAD.size), file.read(HEAD_CHECK.size)
            if head_check != HEAD_CHECK.pack(crc32(head)):
                raise _damaged(path)
            whole = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
    except OSError as error:
        raise ConfigError(f"Cannot open the data file {path}: {error}") from error
    day, check, *sizes = HEAD.unpack(head)
    if len(whole) != HEAD.size + HEAD_CHECK.size + sum(sizes):
        raise _damaged(path)
    return whole, date.fromisoformat(day.decode()), check, sizes


def _damaged(path: Path) -> ConfigError:
    return ConfigError(f"{path} is damaged, or not a data file of this version of whofrom: delete it.")


def joined(rows: Iterable[Row]) -> Iterator[Row]:
    """The rows that say something else than the row before."""
    return (next(same) for _, same in groupby(rows, key=itemgetter(1)))


# =============================================================================
# Writing, for scripts/build_database.py
# =============================================================================


def write(path: Path, day: date, rows: Iterable[Row]) -> None:
    """Write a data file from rows in order, the first one at address 0. Neighbours that say the same are joined."""
    numbers: dict[Result | None, int] = {None: 0}
    starts4, answers4 = array("I"), array("I")
    networks6, answers6 = array("Q", [0]), array("I", [0])
    side: list[tuple[int, int, int]] = []
    last, number = -1, 0
    for first, answer in joined(rows):
        if first <= last:
            raise ValueError(f"rows out of order: {first} comes after {last}")
        last, before, number = first, number, numbers.setdefault(answer, len(numbers) + CUT)  # CUT takes a number too
        network, half = divmod(first, HALF + 1)
        if first < IPV4_END:
            starts4.append(first)
            answers4.append(number)
        if first <= IPV4_END:
            answers6[0] = number  # network 0 starts where IPv4 ends
        elif half == 0:
            networks6.append(network)
            answers6.append(number)
        else:
            if networks6[-1] != network:  # the row before goes on into this network
                networks6.append(network)
                answers6.append(before)
            if answers6[-1] != CUT:  # the first cut of this network
                side.append((network, 0, answers6[-1]))
                answers6[-1] = CUT
            side.append((network, half, number))
    if len(numbers) + CUT > MOST_ANSWERS:
        raise ValueError(f"{len(numbers) + CUT:,} different answers, but a row can only number {MOST_ANSWERS:,}")
    missing = -len(networks6) % ROWS
    networks6.extend(networks6[-1:] * missing)
    answers = answers4 + answers6 + answers6[-1:] * missing
    texts = [b"", b"", *(_text(answer) for answer in numbers if answer)]  # None, CUT, then the others

    parts = {name: array(letter) for name, letter in PARTS.items()}
    parts["index4"].extend(bisect_left(starts4, network << 16) for network in range((1 << 16) + 1))
    parts["starts4"].extend(start & 0xFFFF for start in starts4)
    _fill_steps6(parts, networks6)
    parts["answers_low"].extend(number & 0xFFFF for number in answers)
    for four in batched(answers, 4):
        parts["answers_high"].append(sum(number >> 16 << 2 * at for at, number in enumerate(four)))
    parts["ends"].extend(accumulate(map(len, texts), initial=0))
    parts["texts"].frombytes(b"".join(texts))
    for name, column in zip(("side_networks", "side_halves", "side_answers"), zip(*side, strict=True), strict=False):
        parts[name].extend(column)

    columns = [part.tobytes() for part in parts.values()]
    body = b"".join(columns)
    head = HEAD.pack(day.isoformat().encode(), crc32(body), *map(len, columns))
    path.write_bytes(head + HEAD_CHECK.pack(crc32(head)) + body)


def _fill_steps6(parts: dict[str, array[int]], networks: array[int]) -> None:
    """The starts of IPv6, in blocks: each row as its distance from the first one, in the fewest bytes."""
    for at in range(0, len(networks), ROWS):
        block = networks[at : at + ROWS]
        steps = [network - block[0] for network in block]
        common = gcd(*steps) or 1
        shift = (common & -common).bit_length() - 1  # the zeros that end each step
        width = next(width for width in range(4) if steps[-1] >> shift < 1 << (8 << width))
        column = parts[f"steps6_{1 << width}"]
        parts["bases6"].append(block[0])
        parts["shifts6"].append(shift)
        parts["widths6"].append(width)
        parts["places6"].append(len(column))
        column.extend(step >> shift for step in steps)


def _text(answer: Result) -> bytes:
    """What `_result` reads."""
    return f"{answer.kind or ''}\t{answer.provider or ''}\t{answer.country or ''}{answer.city or ''}".encode()
