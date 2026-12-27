"""What is written is what is read: every row comes back, and every address gets the answer of its row."""

from datetime import date
from itertools import accumulate, pairwise
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from whofrom import Kind, Result
from whofrom._database import ROWS, Database, Row, write

DAY = date(2026, 12, 26)
IPV4_END = 1 << 32
NETWORK = 1 << 64
"""An IPv6 network of 64 bits."""
IPV6 = 1 << 125
"""2000::, the first IPv6 address that `lookup` asks for."""
END = 1 << 128


def city(name: object) -> Result:
    return Result(kind=None, provider=None, city=str(name), country="FR")


def behind(kind: Kind, provider: str | None = None) -> Result:
    return Result(kind=kind, provider=provider, city=None, country=None)


def cities(*starts: int) -> list[Row]:
    """Nothing, then another city from each of these addresses on."""
    return [(0, None), *((start, city(at)) for at, start in enumerate(starts))]


def check(folder: Path, rows: list[Row]) -> None:
    """Write the rows, read them all, then ask for the first, a middle and the last address of each one."""
    write(folder / "file", DAY, rows)
    database = Database(folder / "file")
    assert list(database.rows()) == rows
    for (first, answer), (after, _) in pairwise([*rows, (END, None)]):
        for address in (first, (first + after) // 2, after - 1):
            assert database.find(address) == answer, hex(address)


@pytest.mark.parametrize(
    "starts",
    [
        [1],
        [65_535],
        [65_536],
        [65_537],
        [65_536, 65_537, 65_538],
        [6, 3 << 16, (3 << 16) + 8],  # nothing starts in 0.1.0.0/16, and one starts on 0.3.0.0
        [6, (7 << 16) + 10],  # nothing starts in six networks of 16 bits
        [255 << 24, IPV4_END - 1],
        [IPV4_END],
        [IPV4_END - 1, IPV4_END],
    ],
)
def test_the_edges_of_the_networks_of_ipv4(tmp_path: Path, starts: list[int]) -> None:
    check(tmp_path, cities(*starts))


@pytest.mark.parametrize("count", [0, 1, 2, 62, 63, 64, 65, 126, 127, 128])
def test_any_number_of_ranges_of_ipv6(tmp_path: Path, count: int) -> None:
    check(tmp_path, cities(*(IPV6 + 10 * at * NETWORK for at in range(count))))


@pytest.mark.parametrize(
    "step", [1, 4, 5, 255, 256, 257, 65_535, 65_536, 65_537, (1 << 32) + 1, 1 << 40, (1 << 40) + 1]
)
def test_any_distance_between_ranges_of_ipv6(tmp_path: Path, step: int) -> None:
    check(tmp_path, cities(*(IPV6 + step * at * NETWORK for at in range(200))))


@pytest.mark.parametrize("last", [255, 256, 65_535, 65_536, (1 << 32) - 1, 1 << 32])
def test_the_largest_distance_that_a_number_of_each_size_holds(tmp_path: Path, last: int) -> None:
    """In the second block, from its first row to its last one. The first block goes from 0 to 2000::."""
    networks = [*range(ROWS - 1), *range(100, 100 + ROWS - 1), 100 + last]
    check(tmp_path, cities(*(IPV6 + network * NETWORK for network in networks)))


def test_ranges_at_round_distances_take_less_room(tmp_path: Path) -> None:
    sizes: list[int] = []
    for step in (1, 256, 65_536, 257, 65_537, (1 << 32) + 1):
        write(tmp_path / "file", DAY, cities(*(IPV6 + step * at * NETWORK for at in range(1_000))))
        sizes.append((tmp_path / "file").stat().st_size)
    assert sizes[0] == sizes[1] == sizes[2] < sizes[3] < sizes[4] < sizes[5]


def test_ipv6_past_the_public_part(tmp_path: Path) -> None:
    """The last addresses are past the largest signed number of 64 bits."""
    check(tmp_path, cities(IPV6 + 6, 2 * IPV6, 2 * IPV6 + 6, END // 2, END // 2 + 6, END - 1))


def test_providers_have_no_limit(tmp_path: Path) -> None:
    check(tmp_path, [(at, behind(Kind.DATACENTER, f"{'Ü' * at} {at}")) for at in range(1_000)])


@pytest.mark.parametrize("first", [0, 3])
@pytest.mark.parametrize("end", [6, NETWORK, NETWORK + 1, 3 * NETWORK + 8])
def test_a_range_inside_a_network_of_64_bits(tmp_path: Path, first: int, end: int) -> None:
    check(tmp_path, [(0, None), (IPV6 + first, behind(Kind.VPN)), (IPV6 + end, None)])


def test_ranges_inside_two_networks_side_by_side(tmp_path: Path) -> None:
    second = IPV6 + NETWORK
    vpn, tor = behind(Kind.VPN), behind(Kind.TOR)
    check(tmp_path, [(0, None), (IPV6 + 3, vpn), (IPV6 + 6, None), (second + 3, tor), (second + 6, None)])


ANSWERS = [
    None,
    behind(Kind.VPN),
    Result(kind=Kind.DATACENTER, provider="AWS", city="Seoul", country="KR"),
    Result(kind=None, provider=None, city=None, country="FR"),
    city("Paris"),
]
STARTS = st.one_of(
    st.integers(0, 300),
    st.builds(lambda network, at: (network << 16) + at, st.integers(1, 5), st.sampled_from([0, 1, 9, 65_535])),
    st.integers(IPV4_END - 40, IPV4_END),
    st.builds(
        lambda network, at: IPV6 + network * NETWORK + at,
        st.integers(0, 6),
        st.sampled_from([0, 1, 7, NETWORK // 2, NETWORK - 1]),
    ),
    st.integers(END - 40, END - 1),
)


def table(steps: dict[int, int]) -> list[Row]:
    """The first address of each row, and how far its answer is from the one before in ANSWERS: never the same."""
    starts = sorted({0: 0, **steps})
    numbers = accumulate(steps.get(start, 0) for start in starts)
    return [(start, ANSWERS[number % len(ANSWERS)]) for start, number in zip(starts, numbers, strict=True)]


@settings(max_examples=300, deadline=None)  # it writes files
@given(rows=st.dictionaries(STARTS, st.integers(1, len(ANSWERS) - 1), max_size=90).map(table))
def test_any_rows(tmp_path_factory: pytest.TempPathFactory, rows: list[Row]) -> None:
    check(tmp_path_factory.mktemp("any"), rows)


def test_neighbours_that_say_the_same_become_one_row(tmp_path: Path) -> None:
    paris, vpn = city("Paris"), behind(Kind.VPN)
    rows = [(0, None), (5, None), (9, paris), (IPV4_END, paris), (IPV6, vpn), (IPV6 + 3, vpn), (IPV6 + NETWORK, None)]
    write(tmp_path / "file", DAY, rows)
    assert list(Database(tmp_path / "file").rows()) == [(0, None), (9, paris), (IPV6, vpn), (IPV6 + NETWORK, None)]


def test_ipv6_before_the_public_part(tmp_path: Path) -> None:
    """The first of these numbers are also those of IPv4."""
    check(tmp_path, cities(IPV4_END - 1, IPV4_END, IPV4_END + 5, NETWORK - 1, NETWORK, 9 * NETWORK + 1))


@pytest.mark.parametrize("second", [5, 9])
def test_rows_out_of_order_are_refused(tmp_path: Path, second: int) -> None:
    with pytest.raises(ValueError, match="out of order"):
        write(tmp_path / "file", DAY, cities(9, second))


@pytest.mark.parametrize("first", [END, END + 5])
def test_an_address_past_the_last_one_is_refused(tmp_path: Path, first: int) -> None:
    with pytest.raises(OverflowError):
        write(tmp_path / "file", DAY, [(0, None), (first, city("A"))])
