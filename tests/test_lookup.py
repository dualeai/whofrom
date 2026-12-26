"""What `lookup` answers, on a small made-up data file."""

import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from tempfile import TemporaryDirectory

import build_database
import pytest
from hypothesis import given
from hypothesis import strategies as st

import whofrom
from whofrom import Kind, Result, _lookup, lookup
from whofrom._database import KIND_CODES, Database

AWS = Result(kind=Kind.DATACENTER, provider="AWS", city="Seoul", country="KR")
GOOGLE = Result(kind=Kind.DATACENTER, provider="Google", city=None, country="US")
RELAY = Result(kind=Kind.RELAY, provider="iCloud Private Relay", city="London", country="GB")


@pytest.mark.usefixtures("data")
class TestAnswers:
    @pytest.mark.parametrize(
        ("ip", "expected"),
        [
            ("3.5.140.0", AWS),  # first address of the range
            ("3.5.141.7", AWS),
            ("3.5.143.255", AWS),  # last address of the range
            ("5.1.0.200", Result(kind=None, provider=None, city="Paris", country="FR")),
            ("5.1.1.1", Result(kind=Kind.VPN, provider=None, city=None, country=None)),
            ("8.8.8.8", GOOGLE),
            ("9.9.9.9", Result(kind=Kind.TOR, provider=None, city="Zürich", country="CH")),
            ("2a02:26f7:0:1::1", RELAY),
        ],
    )
    def test_an_address_gets_what_its_range_says(self, ip: str, expected: Result) -> None:
        assert lookup(ip) == expected
        assert lookup(ip_address(ip)) == expected

    @pytest.mark.parametrize(
        "ip",
        [
            "1.1.1.1",  # before the first range
            "3.5.139.255",
            "3.5.144.0",
            "9.9.9.10",
            "223.255.255.254",
            "2001:4860:4860::8888",  # after the last IPv4 range, before the first IPv6 one
            "2a02:26f7:1::",
            "2c0f:ffff::1",  # after the last range
        ],
    )
    def test_a_public_address_in_no_range_gets_nothing(self, ip: str) -> None:
        assert lookup(ip) is None

    @pytest.mark.parametrize(
        "ip",
        [
            "::ffff:8.8.8.8",  # how a server that listens on both families sees an IPv4 visitor
            "2002:808:808::1",  # 6to4
            "2001:0:4136:e378:8000:63bf:f7f7:f7f7",  # Teredo: the last 32 bits are the address, inverted
        ],
    )
    def test_an_ipv4_address_inside_an_ipv6_one_is_looked_up(self, ip: str) -> None:
        assert lookup(ip) == GOOGLE

    def test_the_date_of_the_data(self) -> None:
        assert whofrom.data_date() == date(2026, 11, 5)


@pytest.mark.usefixtures("cache")
@pytest.mark.parametrize(
    "ip",
    [
        "10.0.0.1",
        "127.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "0.0.0.0",
        "100.64.0.1",  # shared by the customers of a mobile network
        "192.0.2.1",  # documentation
        "255.255.255.255",
        "::",
        "::1",
        "::8.8.8.8",  # an abandoned way to write IPv4
        "::ffff:10.0.0.1",
        "fd00::1",
        "fe80::1",
        "2001:db8::1",  # documentation
        "224.0.0.251",  # a group of machines
        "ff0e::1",
        "fec0::1",  # abandoned
        "4000::1",  # given to nobody
    ],
)
def test_an_address_that_is_not_public_needs_no_data(ip: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHOFROM_OFFLINE", "1")  # and the cache is empty: reading the data would fail
    assert lookup(ip) == Result(kind=Kind.PRIVATE, provider=None, city=None, country=None)


@pytest.mark.parametrize("ip", ["", " 8.8.8.8", "8.8.8.8:443", "8.8.8", "8.8.8.0/24", "example.com", "[::1]"])
def test_text_that_is_not_an_address_is_refused(ip: str) -> None:
    with pytest.raises(ValueError, match="address"):
        lookup(ip)


@pytest.mark.parametrize("ip", [134744072, b"\x08\x08\x08\x08", None])
def test_another_type_is_refused(ip: object) -> None:
    with pytest.raises(TypeError, match=type(ip).__name__):
        lookup(ip)  # pyright: ignore[reportArgumentType]


ADDRESSES = st.integers(1 << 24, (1 << 24) + 40) | st.integers(1 << 125, (1 << 125) + 40)


@given(
    bounds=st.sets(ADDRESSES, min_size=1, max_size=30),
    asked=st.lists(ADDRESSES, min_size=1, max_size=20),
    kinds=st.lists(st.sampled_from(KIND_CODES), min_size=30, max_size=30),
)
def test_the_range_that_holds_an_address_answers(bounds: set[int], asked: list[int], kinds: list[Kind | None]) -> None:
    ordered = sorted(bounds)
    pieces = [
        (first, last, kind, f"provider {first}", f"FR{last}")
        for first, last, kind in zip(ordered[::2], ordered[1::2], kinds, strict=False)
    ]
    with TemporaryDirectory() as folder:
        path = Path(folder) / "whofrom.lmdb"
        build_database.write(iter(pieces), "2026-11-05", path)
        database = Database(path)
        for address in asked:
            holders = [piece for piece in pieces if piece[0] <= address <= piece[1]]
            expected = [
                Result(kind=kind, provider=provider, city=place[2:], country="FR")
                for _, _, kind, provider, place in holders
            ]
            assert [database.find(address)] == (expected or [None])


def test_threads_that_start_together_share_one_opening(data: Path) -> None:
    barrier = threading.Barrier(16)

    def first_lookup(_: int) -> Result | None:
        barrier.wait()
        return lookup("8.8.8.8")

    with ThreadPoolExecutor(16) as pool:
        assert list(pool.map(first_lookup, range(16))) == [GOOGLE] * 16


def fork_and_look_up() -> int:
    """Start a forked process, which ends with 0 when it gets the right answers."""
    child = os.fork()
    if child == 0:
        status = 1
        try:
            status = 0 if lookup("3.5.140.1") == AWS and lookup("1.1.1.1") is None else 2
        finally:
            os._exit(status)
    return child


def exit_code(child: int) -> int:
    deadline = time.monotonic() + 20
    while (ended := os.waitpid(child, os.WNOHANG))[0] == 0:
        if time.monotonic() > deadline:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
            pytest.fail("the forked process hangs")
        time.sleep(0.01)
    return os.waitstatus_to_exitcode(ended[1])


@pytest.mark.usefixtures("data")
@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
class TestFork:
    """Web servers fork after they load the application, and other threads can be in the middle of a lookup."""

    @pytest.mark.parametrize("opened_before", [True, False])
    def test_a_forked_process_answers(self, opened_before: bool) -> None:
        if opened_before:
            lookup("8.8.8.8")
        assert exit_code(fork_and_look_up()) == 0
        assert lookup("8.8.8.8") == GOOGLE

    def test_a_process_forked_in_the_middle_of_the_opening_answers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        opened = threading.Event()

        def open_slowly(path: Path) -> Database:
            database = Database(path)
            opened.set()
            time.sleep(0.3)  # the fork comes here
            return database

        monkeypatch.setattr(_lookup, "Database", open_slowly)
        opening = threading.Thread(target=lookup, args=("8.8.8.8",))
        opening.start()
        opened.wait()
        child = fork_and_look_up()
        opening.join()
        assert exit_code(child) == 0
        assert lookup("8.8.8.8") == GOOGLE

    def test_processes_forked_while_threads_look_up_answer(self) -> None:
        stop = threading.Event()

        def keep_looking() -> None:
            while not stop.is_set():
                lookup("8.8.8.8")

        threads = [threading.Thread(target=keep_looking) for _ in range(4)]
        for thread in threads:
            thread.start()
        try:
            children = [fork_and_look_up() for _ in range(20)]
            assert [exit_code(child) for child in children] == [0] * 20
            assert lookup("8.8.8.8") == GOOGLE
        finally:
            stop.set()
            for thread in threads:
                thread.join()


def test_an_ipv6_scope_is_accepted(data: Path) -> None:
    assert lookup(IPv6Address("fe80::1%en0")) == Result(kind=Kind.PRIVATE, provider=None, city=None, country=None)
