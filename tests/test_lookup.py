"""What `lookup` answers, on a small made-up data file."""

import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import suppress
from datetime import date
from ipaddress import ip_address
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import pytest

import whofrom
from whofrom import Kind, Result, _lookup, lookup
from whofrom._database import Database

AWS = Result(kind=Kind.DATACENTER, provider="AWS", city="Seoul", country="KR")
GOOGLE = Result(kind=Kind.DATACENTER, provider="Google", city=None, country="US")
RELAY = Result(kind=Kind.RELAY, provider="iCloud Private Relay", city="London", country="GB")


@pytest.mark.usefixtures("data")
class TestAnswers:
    @pytest.mark.parametrize(
        ("ip", "expected"),
        [
            ("3.5.140.0", AWS),  # first address of the range, which has another place outside the lists
            ("3.5.141.7", AWS),
            ("3.5.143.255", AWS),  # last address of the range
            ("5.1.0.200", Result(kind=None, provider=None, city="Paris", country="FR")),
            ("5.1.1.1", Result(kind=Kind.VPN, provider=None, city=None, country=None)),
            ("8.8.8.8", GOOGLE),
            ("9.9.9.9", Result(kind=Kind.TOR, provider=None, city="Zürich", country="CH")),
            ("9.9.9.10", Result(kind=None, provider=None, city="Zürich", country="CH")),  # beside it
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
            "9.9.10.0",
            "223.255.255.254",
            "2001:4860:4860::8888",  # after the last IPv4 range, before the first IPv6 one
            "2a02:26f7:1::",
            "2c0f:ffff::1",  # after the last range
        ],
    )
    def test_a_public_address_in_no_range_gets_nothing(self, ip: str) -> None:
        assert lookup(ip) is None

    def test_a_server_that_listens_on_both_families_can_look_up_an_ipv4_visitor(self) -> None:
        assert lookup("::ffff:8.8.8.8") == GOOGLE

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
        "fe80::1%en0",  # with the network card that sees it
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


@pytest.mark.parametrize(
    "ip",
    [
        "",
        " 8.8.8.8",
        "8.8.8.8:443",
        "8.8.8",
        "8.8.8.0/24",
        "example.com",
        "[::1]",
        134744072,
        b"\x08\x08\x08\x08",
        None,
    ],
)
def test_what_is_not_an_address_is_refused(ip: Any) -> None:
    with pytest.raises(ValueError, match="address"):
        lookup(ip)


@pytest.mark.usefixtures("data")
def test_threads_that_start_together_open_the_file_once(monkeypatch: pytest.MonkeyPatch) -> None:
    openings: list[Path] = []
    company = threading.Barrier(2)

    def open_and_wait(path: Path) -> Database:
        openings.append(path)
        with suppress(threading.BrokenBarrierError):
            company.wait(0.5)  # the other thread must not come here, so this wait runs out
        return Database(path)

    monkeypatch.setattr(_lookup, "Database", open_and_wait)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lookup, ["8.8.8.8", "8.8.8.8"])) == [GOOGLE, GOOGLE]
    assert len(openings) == 1


@pytest.mark.usefixtures("data")
@pytest.mark.parametrize("opened_before", [True, False])
@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_a_forked_process_answers(opened_before: bool) -> None:
    """Web servers fork after they load the application."""
    if opened_before:
        lookup("8.8.8.8")
    with ProcessPoolExecutor(1, mp_context=get_context("fork")) as pool:
        assert pool.submit(lookup, "3.5.140.1").result() == AWS
    assert lookup("8.8.8.8") == GOOGLE
