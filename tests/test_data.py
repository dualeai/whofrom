"""The data file of the day, against the lists that made it. Both must be there: `make download build`.

Each test draws a sample, new at each run. How ranges are cut is proved on every case of a small space,
in test_build_database.py.
"""

import csv
import gzip
import random
import re
import subprocess
import sys
from collections.abc import Iterator
from ipaddress import IPv4Address, ip_address
from itertools import islice
from pathlib import Path

import build_database as build
import lmdb
import pytest

import whofrom
from whofrom import Result, _lookup, lookup
from whofrom._database import RANGE, RANGES

ROOT = Path(__file__).parent.parent
LISTS = ROOT / "downloads"
DATA_FILE = ROOT / "build" / "whofrom.lmdb"


@pytest.fixture(scope="module", autouse=True)
def installed(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The cache folder of an installed version that has the data file of the day. The network is refused."""
    cache = tmp_path_factory.mktemp("cache")
    folder = cache / f"v{whofrom.__version__}"
    folder.mkdir()
    (folder / "whofrom.lmdb").symlink_to(DATA_FILE)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("WHOFROM_CACHE_DIR", str(cache))
        patch.setenv("WHOFROM_OFFLINE", "1")
        patch.setattr(_lookup, "_database", None)
        yield cache


@pytest.fixture
def cursor() -> Iterator[lmdb.Cursor]:
    environment = _lookup._open_database()._env
    with environment.begin() as transaction:
        yield transaction.cursor(environment.open_db(RANGES, create=False))


def test_neighbour_ranges_never_overlap(cursor: lmdb.Cursor) -> None:
    """A lookup reads the last range that starts before an address: an overlap would hide the right one."""
    for _ in range(20_000):
        family = random.choice([(1 << 24, 224 << 24), (1 << 125, 0x2C10 << 112)])
        if not cursor.set_range(random.randrange(*family).to_bytes(16)):
            continue
        first, (last, *_) = cursor.key(), RANGE.unpack(cursor.value())
        assert first <= last
        if cursor.next():
            assert last < cursor.key()


@pytest.mark.parametrize("rank", range(len(build.SOURCES)), ids=[source.name for source in build.SOURCES])
def test_an_address_of_a_list_is_answered_by_that_list_or_by_one_before_it(rank: int) -> None:
    source = build.SOURCES[rank]
    before = {(other.kind, other.provider or None) for other in build.SOURCES[:rank]}
    for first, last, place in random.choices(build.networks_of(source, LISTS), k=2_000):
        ip = ip_address(random.randint(first, last))
        found = lookup(ip)
        assert found
        if isinstance(ip, IPv4Address):
            assert lookup(f"::ffff:{ip}") == found
        if (found.kind, found.provider) in before:
            continue
        assert (found.kind, found.provider) == (source.kind, source.provider or None)
        assert found.country is None or re.fullmatch("[A-Z]{2}", found.country)
        if place and source.provider:
            # Two networks of a list can hold the same address: then the narrowest one places it
            assert found.country


def test_an_address_in_no_list_is_where_dbip_says() -> None:
    [path] = LISTS.glob("dbip-city-lite-*.csv.gz")
    compared = 0
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        for row in csv.reader(islice(file, random.randrange(1_000), None, 1_000)):
            country, city = row[3], row[5].split(" (")[0]
            if country == "ZZ" or row[0].startswith(("2c10:", "fe", "fc", "::")):  # reserved ranges
                continue
            found = lookup(ip_address(random.randint(build.number(row[0]), build.number(row[1]))))
            assert found
            if found.kind is None:
                assert found == Result(kind=None, provider=None, city=city or None, country=country)
                compared += 1
    assert compared > 1_000


def test_the_examples_of_the_readme(installed: Path) -> None:
    """Each `print(...)  # value` prints that value, except the cities, which move from month to month."""
    blocks = re.findall(r"```python\n(.*?)```", (ROOT / "README.md").read_text(encoding="utf-8"), re.DOTALL)
    environment = {"WHOFROM_CACHE_DIR": str(installed), "WHOFROM_OFFLINE": "1"}
    checked = 0
    for block in blocks:
        program = [sys.executable, "-c", block]
        ended = subprocess.run(program, env=environment, capture_output=True, text=True, check=False)
        assert ended.returncode == 0, ended.stderr
        promised = re.findall(r"^print\((.*?)\) +# ([^:\n]+)", block, re.MULTILINE)
        for (expression, value), printed in zip(promised, ended.stdout.splitlines(), strict=True):
            if "city" not in expression:
                assert printed == value.strip(), expression
                checked += 1
    assert checked
