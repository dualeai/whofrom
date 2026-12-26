"""The check that ends the build: it must see any difference between the data file and its rows."""

from collections.abc import Callable
from pathlib import Path

import build_database as build
import pytest

from tests.test_ranges import DAY, IPV6, NETWORK, behind, city
from whofrom import Kind
from whofrom._database import Database, Row, write

ROWS: list[Row] = [
    (0, city("Paris")),
    (100, behind(Kind.VPN)),
    (200, None),
    (IPV6, city("Lille")),
    (IPV6 + 5 * NETWORK, behind(Kind.TOR)),  # it ends inside a network of 64 bits
    (IPV6 + 5 * NETWORK + 9, city("Lille")),
    (IPV6 + 40 * NETWORK, city("Rome")),
]


@pytest.fixture(autouse=True)
def ask_the_search_each_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build, "SAMPLE", 1)


def test_a_right_file_passes(tmp_path: Path) -> None:
    write(tmp_path / "file", DAY, ROWS)
    assert build.check(tmp_path / "file", ROWS) == len(ROWS)


@pytest.mark.parametrize(
    "rows",
    [
        [*ROWS[:3], (400, city("Rome")), (500, None), *ROWS[3:]],
        [*ROWS[:5], (IPV6 + 5 * NETWORK + 3, behind(Kind.VPN)), (IPV6 + 5 * NETWORK + 5, ROWS[4][1]), *ROWS[5:]],
        [ROWS[0], (101, ROWS[1][1]), *ROWS[2:]],
        [*ROWS[:5], (IPV6 + 5 * NETWORK + 8, ROWS[5][1]), ROWS[6]],
        [*ROWS[:2], *ROWS[3:]],
        ROWS[:-1],
        [*ROWS, (IPV6 + 50 * NETWORK, None)],
    ],
)
def test_a_wrong_row_is_seen(tmp_path: Path, rows: list[Row]) -> None:
    write(tmp_path / "file", DAY, rows)
    with pytest.raises(ValueError, match="the data file says"):
        build.check(tmp_path / "file", ROWS)


@pytest.mark.parametrize(
    "asked_for", [lambda address: address + 1, lambda address: max(address - 1, 0), lambda address: address // 2]
)
def test_a_search_that_goes_wrong_is_seen(
    tmp_path: Path, asked_for: Callable[[int], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "file", DAY, ROWS)
    find = Database.find
    monkeypatch.setattr(Database, "find", lambda database, address: find(database, asked_for(address)))
    with pytest.raises(ValueError, match="the search does not find"):
        build.check(tmp_path / "file", ROWS)
