"""The build of the data file, on made-up lists written the way their publishers write them.

One list for each way of reading: test_data.py asks for every list of the day.
"""

import gzip
import json
import signal
import sys
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp
import build_database as build
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from hypothesis import given, settings
from hypothesis import strategies as st
from tenacity import wait_none

from tests.conftest import installed
from whofrom import Kind, Result, data_date, lookup
from whofrom._database import Row
from whofrom._download import FILE

# =============================================================================
# From the lists to the data file
# =============================================================================


def asn_table(*rows: tuple[str, str, int]) -> bytes:
    return gzip.compress("".join(f"{first}\t{last}\t{asn}\tUS\tNAME\n" for first, last, asn in rows).encode())


FILES: dict[str, object] = {
    "tor.txt": "171.25.193.25\n80.67.167.81\n",
    "icloud-private-relay.csv": "172.224.226.0/27,GB,GB-EN,London,\n2a02:26f7:b000::/45,FR,FR-IDF,Paris,\n",
    "mullvad.json": [
        {"ipv4_addr_in": "45.142.26.2", "country_code": "al", "city_name": "Tirana"},
        {"ipv4_addr_in": "45.142.26.9", "country_code": "al", "city_name": "Tirana"},
    ],
    "protonvpn.json": {
        "LogicalServers": [
            {"EntryCountry": "UK", "ExitCountry": "UK", "City": "London", "Servers": [{"EntryIP": "146.70.96.66"}]},
            # The same /24 in two places
            {"EntryCountry": "NL", "ExitCountry": "NL", "City": "Amsterdam", "Servers": [{"EntryIP": "185.107.56.3"}]},
            {"EntryCountry": "FR", "ExitCountry": "FR", "City": "Paris", "Servers": [{"EntryIP": "185.107.56.4"}]},
            # Two hops: the first one is no exit
            {"EntryCountry": "CH", "ExitCountry": "US", "City": None, "Servers": [{"EntryIP": "185.159.157.7"}]},
        ]
    },
    "x4bnet-vpn-asn.txt": "AS9009 # M247\n",
    "x4bnet-vpn-manual.txt": "# Manually added netblocks\n194.5.52.0/23 # A VPN\n45.142.26.201/32\n",  # then Mullvad's
    "aws.json": {
        "prefixes": [{"ip_prefix": "3.5.140.0/22"}, {"ip_prefix": "3.5.140.0/22"}],
        "ipv6_prefixes": [{"ipv6_prefix": "2600:1F18::/33"}],  # capitals are as valid
    },
    "google-cloud.json": {"prefixes": [{"ipv4Prefix": "34.1.208.0/20"}]},
    "google.json": {"prefixes": [{"ipv4Prefix": "34.0.0.0/15"}]},  # Google Cloud's too
    "yandex-cloud-ipv4.md": "| IPv4               |\n|--------------------|\n| `31.44.8.0/21`     |\n",
    "digitalocean.csv": "5.101.96.0/21,NL,NL-NH,Amsterdam,1098 XH\n168.144.228.0/22,None\n",
    "vultr.json": {"subnets": [{"ip_prefix": "43.224.32.0/22", "alpha2code": "JP", "city": "Shinagawa-ku"}]},
    "x4bnet-datacenter-asn.txt": "AS16276 # OVH\n-AS12360 # A home provider\n",
    "ip2asn-v4.tsv.gz": asn_table(
        ("5.39.0.0", "5.39.127.255", 16276),
        ("37.120.128.0", "37.120.129.255", 9009),
        ("8.8.4.0", "8.8.4.255", 15169),
        ("93.90.16.0", "93.90.31.255", 12360),
        ("43.224.32.0", "43.224.33.255", 16276),  # Vultr's too
    ),
    "ip2asn-v6.tsv.gz": asn_table(("2001:41d0::", "2001:41d0:ffff:ffff:ffff:ffff:ffff:ffff", 16276)),
}

DBIP = """\
0.0.0.0,2.255.255.255,ZZ,ZZ,,,0,0
3.0.0.0,3.255.255.255,NA,US,Virginia,Ashburn,39.0438,-77.4874
4.0.0.0,5.38.255.255,ZZ,ZZ,,,0,0
5.39.0.0,5.39.63.255,EU,FR,Hauts-de-France,"Roubaix (Centre)",50.6942,3.17456
5.39.64.0,5.39.255.255,EU,DE,Hesse,Frankfurt,50.1109,8.68213
5.40.0.0,168.144.227.255,ZZ,ZZ,,,0,0
168.144.228.0,168.144.231.255,NA,US,"New Jersey","North Bergen",40.8043,-74.0121
168.144.232.0,185.107.55.255,ZZ,ZZ,,,0,0
185.107.56.0,185.107.56.255,EU,BE,Brussels,Brussels,50.8505,4.34878
185.107.57.0,193.0.5.255,ZZ,ZZ,,,0,0
193.0.6.0,193.0.6.255,EU,NL,,,52.3676,4.90414
193.0.7.0,255.255.255.255,ZZ,ZZ,,,0,0
::,2600:1f17:ffff:ffff:ffff:ffff:ffff:ffff,ZZ,ZZ,,,0,0
2600:1f18::,2600:1f18:ffff:ffff:ffff:ffff:ffff:ffff,NA,US,Virginia,Ashburn,39.0438,-77.4874
2600:1f19::,ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,ZZ,ZZ,,,0,0
"""
"""DB-IP leaves no gap: the ranges that it does not know have a row too."""


@pytest.fixture
def lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A download folder with these lists only: the smallest accepted sizes give way."""
    folder = tmp_path / "downloads"
    folder.mkdir()
    for name, content in FILES.items():
        if isinstance(content, bytes):
            (folder / name).write_bytes(content)
        else:
            (folder / name).write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    (folder / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(DBIP.encode()))
    (folder / "date.txt").write_text("2026-12-03")
    sources = [replace(source, at_least=1) for source in build.SOURCES if source.file in FILES]
    monkeypatch.setattr(build, "SOURCES", sources)
    monkeypatch.setattr(build, "PLACES_AT_LEAST", 1)
    return folder


def datacenter(provider: str | None, city: str | None, country: str | None) -> Result:
    return Result(kind=Kind.DATACENTER, provider=provider, city=city, country=country)


def test_each_way_of_reading_a_list_reaches_the_answers(lists: Path, tmp_path: Path) -> None:
    build.build(lists, tmp_path / "build")
    mullvad = Result(kind=Kind.VPN, provider="Mullvad", city="Tirana", country="AL")
    unnamed_vpn = Result(kind=Kind.VPN, provider=None, city=None, country=None)
    expected = {
        "80.67.167.81": Result(kind=Kind.TOR, provider=None, city=None, country=None),
        "172.224.226.31": Result(kind=Kind.RELAY, provider="iCloud Private Relay", city="London", country="GB"),
        "2a02:26f7:b007::1": Result(kind=Kind.RELAY, provider="iCloud Private Relay", city="Paris", country="FR"),
        # The exits of a VPN server are beside its address
        "45.142.26.2": mullvad,
        "45.142.26.201": mullvad,
        "146.70.96.200": Result(kind=Kind.VPN, provider="ProtonVPN", city="London", country="GB"),
        "185.107.56.77": Result(kind=Kind.VPN, provider="ProtonVPN", city="Brussels", country="BE"),
        "185.159.157.7": None,
        "37.120.129.1": unnamed_vpn,
        "194.5.53.1": unnamed_vpn,
        "3.5.143.1": datacenter("AWS", "Ashburn", "US"),
        "3.5.144.1": Result(kind=None, provider=None, city="Ashburn", country="US"),
        "2600:1f18::1": datacenter("AWS", "Ashburn", "US"),
        "34.1.210.1": datacenter("Google Cloud", None, None),
        "34.0.0.1": datacenter("Google", None, None),
        "31.44.8.1": datacenter("Yandex Cloud", None, None),
        "5.101.96.1": datacenter("DigitalOcean", "Amsterdam", "NL"),
        "168.144.228.1": datacenter("DigitalOcean", "North Bergen", "US"),
        "43.224.33.1": datacenter("Vultr", "Shinagawa-ku", "JP"),
        # One range of a list, two places: each part has its own
        "5.39.63.255": datacenter(None, "Roubaix", "FR"),
        "5.39.64.0": datacenter(None, "Frankfurt", "DE"),
        "2001:41d0::1": datacenter(None, None, None),
        "5.39.200.1": Result(kind=None, provider=None, city="Frankfurt", country="DE"),
        "193.0.6.139": Result(kind=None, provider=None, city=None, country="NL"),
        "8.8.4.4": None,  # its network is in no list
        "93.90.17.1": None,  # X4BNet leaves its network out
    }
    with installed(tmp_path / "build" / FILE, tmp_path / "cache"):
        assert {ip: lookup(ip) for ip in expected} == expected
        assert data_date() == date(2026, 12, 3)


def test_a_country_becomes_its_iso_code(lists: Path, tmp_path: Path) -> None:
    expected = {
        "FR": "FR",
        "fr": "FR",  # Mullvad
        "UK": "GB",  # ProtonVPN
        "GBR": "GB",
        "XK": "XK",  # Kosovo has no ISO code of its own
        "AN": None,  # split into three countries
        "ZZ": None,  # DB-IP, for reserved addresses
        "None": None,  # DigitalOcean
        "EU": None,
        "": None,
    }
    rows = "".join(f"5.0.{at}.0,5.0.{at}.255,EU,{written},,,0,0\n" for at, written in enumerate(expected))
    (lists / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(rows.encode()))
    build.build(lists, tmp_path / "build")
    with installed(tmp_path / "build" / FILE, tmp_path / "cache"):
        answers = [lookup(f"5.0.{at}.1") for at in range(len(expected))]
    assert [answer and answer.country for answer in answers] == list(expected.values())


def test_tor_wins_then_relay_then_vpn_then_datacenter(lists: Path, tmp_path: Path) -> None:
    """The order that the README gives. Each network lies in the one of the next list."""
    build.build(lists, tmp_path / "build")  # the build below replaces its data
    (lists / "tor.txt").write_text("45.142.26.1\n")
    (lists / "icloud-private-relay.csv").write_text("45.142.26.0/30,GB,GB-EN,London,\n")
    # Mullvad has 45.142.26.0/24
    (lists / "aws.json").write_text('{"prefixes": [{"ip_prefix": "45.142.24.0/22"}], "ipv6_prefixes": []}')
    build.build(lists, tmp_path / "build")
    with installed(tmp_path / "build" / FILE, tmp_path / "cache"):
        answers = [lookup(ip) for ip in ("45.142.26.1", "45.142.26.2", "45.142.26.99", "45.142.24.1")]
    assert [answer and answer.kind for answer in answers] == ["tor", "relay", "vpn", "datacenter"]


def test_white_space_in_the_name_of_a_city_becomes_one_space(lists: Path, tmp_path: Path) -> None:
    """A tab separates the fields of an answer."""
    (lists / "icloud-private-relay.csv").write_text('172.224.226.0/27,GB,GB-EN,"Milton\tKeynes ",\n')
    rows = '5.39.0.0,5.39.0.255,EU,FR,,"La \t Rochelle",0,0\n'
    (lists / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(rows.encode()))
    build.build(lists, tmp_path / "build")
    with installed(tmp_path / "build" / FILE, tmp_path / "cache"):
        answers = [lookup(ip) for ip in ("172.224.226.1", "5.39.0.1")]
    assert [answer and answer.city for answer in answers] == ["Milton Keynes", "La Rochelle"]


def test_places_outside_the_public_part_of_ipv6_do_not_stop_the_build(lists: Path, tmp_path: Path) -> None:
    rows = """\
0.0.0.0,255.255.255.255,EU,NL,,Utrecht,0,0
::,::2:0:0,EU,IT,,Rome,0,0
::2:0:1,1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,ZZ,ZZ,,,0,0
2000::,3fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,EU,DE,,Bonn,0,0
4000::,fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,ZZ,ZZ,,,0,0
fe00::,fe7f:ffff:ffff:ffff:ffff:ffff:ffff:ffff,EU,CH,Fribourg,Murten/Morat,0,0
fe80::,ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,ZZ,ZZ,,,0,0
"""
    (lists / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(rows.encode()))
    build.build(lists, tmp_path / "build")
    with installed(tmp_path / "build" / FILE, tmp_path / "cache"):
        answers = [lookup(ip) for ip in ("1.1.1.1", "223.255.255.255", "2a00::1")]
    assert [answer and answer.city for answer in answers] == ["Utrecht", "Utrecht", "Bonn"]


def test_the_summary_counts_what_each_list_held(lists: Path, tmp_path: Path) -> None:
    build.build(lists, tmp_path / "build")
    summary = json.loads((tmp_path / "build" / "sources.json").read_text())
    assert (summary["date"], summary["dbip_month"]) == ("2026-12-03", "2026-12")
    assert summary["networks"]["aws.json"] == 3


def test_two_districts_of_a_city_become_one_range(lists: Path, tmp_path: Path) -> None:
    """With a range for each district, the file would weigh 12 % more."""
    rows = "5.39.0.0,5.39.0.255,EU,FR,,Roubaix (Centre),0,0\n5.39.1.0,5.39.1.255,EU,FR,,Roubaix (Nord),0,0\n"
    (lists / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(rows.encode()))
    build.build(lists, tmp_path / "build")
    assert json.loads((tmp_path / "build" / "sources.json").read_text())["places"] == 2  # and nothing after it


def test_a_place_out_of_order_stops_the_build(lists: Path, tmp_path: Path) -> None:
    rows = "5.39.1.0,5.39.1.255,EU,FR,,Roubaix,0,0\n5.39.0.0,5.39.0.255,EU,FR,,Lille,0,0\n"
    (lists / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(rows.encode()))
    with pytest.raises(ValueError, match="rows out of order"):
        build.build(lists, tmp_path / "build")
    assert not (tmp_path / "build" / "sources.json").exists()


def test_a_data_file_that_does_not_say_what_the_lists_say_stops_the_build(
    lists: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = build.write

    def wrong(path: Path, day: date, rows: Iterable[Row]) -> None:
        durres = Result(kind=Kind.VPN, provider="Mullvad", city="Durrës", country="AL")
        write(path, day, ((first, durres if known and known.city == "Tirana" else known) for first, known in rows))

    monkeypatch.setattr(build, "write", wrong)
    with pytest.raises(ValueError, match=r"Durrës.*Tirana"):
        build.build(lists, tmp_path / "build")
    assert not (tmp_path / "build" / "sources.json").exists()


def test_ctrl_c_stops_the_build_at_once(lists: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write = build.write

    def interrupted(path: Path, day: date, rows: Iterable[Row]) -> None:
        signal.raise_signal(signal.SIGINT)
        write(path, day, rows)

    monkeypatch.setattr(build, "write", interrupted)
    monkeypatch.setattr(sys, "argv", ["build_database.py", "build", str(lists), str(tmp_path / "build")])
    with pytest.raises(KeyboardInterrupt):
        build.main()
    assert not list((tmp_path / "build").iterdir())


WEB_PAGE = "<!doctype html><title>Sign in</title>"


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("yandex-cloud-ipv4.md", WEB_PAGE, "yandex-cloud-ipv4.md: 0 networks"),
        ("x4bnet-datacenter-asn.txt", WEB_PAGE, "x4bnet-datacenter-asn.txt: 0 networks"),
        ("tor.txt", WEB_PAGE, "Sign in"),
        ("ip2asn-v4.tsv.gz", WEB_PAGE, "gzip"),
        ("mullvad.json", "[]", "mullvad.json: 0 networks"),
        ("tor.txt", "::/0", "2000::/3"),
        ("digitalocean.csv", "::808:808,US,,New York,", "2000::/3"),  # its number is that of 8.8.8.8
        ("google.json", '{"ipv6Prefix": "fc00::/7"}', "2000::/3"),
    ],
)
def test_a_list_that_is_not_the_one_we_know_stops_the_build(
    lists: Path, tmp_path: Path, name: str, content: str, reason: str
) -> None:
    (lists / name).write_text(content)
    with pytest.raises(Exception, match=reason):
        build.build(lists, tmp_path / "build")
    assert not (tmp_path / "build").exists()


def test_an_as_outside_the_public_part_of_ipv6_stops_the_build(lists: Path, tmp_path: Path) -> None:
    (lists / "ip2asn-v6.tsv.gz").write_bytes(asn_table(("::", "2001:4860::ffff", 16276)))
    with pytest.raises(ValueError, match="2000::/3"):
        build.build(lists, tmp_path / "build")


def test_a_place_outside_the_public_part_of_ipv6_says_nothing_of_ipv4(lists: Path, tmp_path: Path) -> None:
    rows = "0.0.0.0,7.255.255.255,EU,NL,,Utrecht,0,0\n::,1fff:ffff::,EU,CH,,Murten,0,0\n"  # IPv4 stops there
    (lists / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(rows.encode()))
    build.build(lists, tmp_path / "build")
    with installed(tmp_path / "build" / FILE, tmp_path / "cache"):
        assert lookup("7.7.7.7") == Result(kind=None, provider=None, city="Utrecht", country="NL")
        assert lookup("8.8.8.8") is None


def test_a_list_with_too_few_networks_stops_the_build(
    lists: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [tor] = [source for source in build.SOURCES if source.file == "tor.txt"]
    monkeypatch.setattr(build, "SOURCES", [replace(tor, at_least=3)])
    with pytest.raises(ValueError, match=r"tor\.txt: 2 networks"):
        build.build(lists, tmp_path / "build")


def test_too_few_places_stop_the_build(lists: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build, "PLACES_AT_LEAST", 100)
    with pytest.raises(ValueError, match="DB-IP"):
        build.build(lists, tmp_path / "build")
    assert not (tmp_path / "build" / "sources.json").exists()


# =============================================================================
# One answer for each address
# =============================================================================


def test_the_place_of_the_list_wins_then_the_one_of_dbip() -> None:
    aws = datacenter("AWS", "Seoul", "KR")
    tor = Result(kind=Kind.TOR, provider=None, city=None, country=None)
    paris, lille = (Result(kind=None, provider=None, city=city, country="FR") for city in ("Paris", "Lille"))
    lists = [(0, None), (10, tor), (20, aws), (30, None), (50, tor), (60, None)]
    places = [(0, None), (5, paris), (15, lille), (25, None), (40, paris), (50, lille), (60, None)]
    assert list(build.merged(lists, places)) == [
        (0, None),
        (5, paris),
        (10, replace(tor, city="Paris", country="FR")),
        (15, replace(tor, city="Lille", country="FR")),
        (20, aws),
        (25, aws),
        (30, None),
        (40, paris),
        (50, replace(tor, city="Lille", country="FR")),  # both tables change here
        (60, None),
    ]


networks = st.tuples(st.integers(0, 63), st.integers(26, 32))
"""One of the addresses of 1.0.0.0/26, by its last byte, and the prefix of a network around it."""
ranges = st.tuples(st.integers(0, 63), st.integers(0, 63)).map(sorted)


@settings(deadline=None)  # it writes files
@given(vpns=st.lists(networks, min_size=1, max_size=8), datacenters=st.lists(ranges, min_size=1, max_size=5))
def test_the_first_list_wins_then_its_narrowest_network(
    vpns: list[tuple[int, int]], datacenters: list[list[int]]
) -> None:
    """Two lists that overlap in every way. Then each address is looked up."""
    with TemporaryDirectory() as name, pytest.MonkeyPatch.context() as patch:
        folder = Path(name)
        (folder / "vpn.csv").write_text("".join(f"1.0.0.{at}/{prefix},FR,,{prefix} bits\n" for at, prefix in vpns))
        (folder / "asn.txt").write_text("AS64500\n")
        rows = [(f"1.0.0.{first}", f"1.0.0.{last}", 64500) for first, last in datacenters]
        (folder / "table.tsv.gz").write_bytes(asn_table(*rows))
        (folder / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(b"0.0.0.0,255.255.255.255,ZZ,ZZ,,,0,0\n"))
        (folder / "date.txt").write_text("2026-12-26")
        sources = [
            build.Source("vpn.csv", "", Kind.VPN, "A VPN", build.read_geofeed, 1),
            build.Source("asn.txt", "", Kind.DATACENTER, "", build.read_asn, 1),
        ]
        patch.setattr(build, "SOURCES", sources)
        patch.setattr(build, "IPTOASN", {"table.tsv.gz": ""})
        patch.setattr(build, "PLACES_AT_LEAST", 1)
        build.build(folder, folder / "build")
        with installed(folder / "build" / FILE, folder / "cache"):
            answers = [lookup(f"1.0.0.{address}") for address in range(64)]

    for address, answer in enumerate(answers):
        holders = [prefix for at, prefix in vpns if at >> (32 - prefix) == address >> (32 - prefix)]
        expected = None
        if holders:
            expected = Result(kind=Kind.VPN, provider="A VPN", city=f"{max(holders)} bits", country="FR")
        elif any(first <= address <= last for first, last in datacenters):
            expected = datacenter(None, None, None)
        assert answer == expected, address


# =============================================================================
# Downloads
# =============================================================================


CUT = (0, b"")
"""An answer that never comes: the connection ends."""


@dataclass
class Pages:
    """A web server. Each path has its answers, given in order, and the last one stays."""

    url: str
    answers: dict[str, list[tuple[int, bytes]]]
    asked: list[tuple[str, str | None]] = field(default_factory=list)
    """The path and the credentials of each request."""


@pytest.fixture
async def pages(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Pages]:
    """The sites of two publishers, of IPtoASN and of DB-IP, which all answer."""

    async def answer(request: web.Request) -> web.Response:
        site.asked.append((request.path, request.headers.get("Authorization")))
        answers = site.answers.get(request.path, [(404, b"")])
        status, body = answers.pop(0) if len(answers) > 1 else answers[0]
        if (status, body) == CUT:
            assert request.transport
            request.transport.close()
        return web.Response(status=status or 200, body=body)

    app = web.Application()
    app.router.add_get("/{path}", answer)
    async with TestServer(app) as server:
        url = str(server.make_url("")).rstrip("/")
        this_month = f"/dbip-city-lite-{datetime.now(UTC):%Y-%m}.csv.gz"
        site = Pages(
            url,
            {
                "/aws.json": [(200, b"AWS")],
                "/github.json": [(200, b"GitHub")],
                "/ip2asn-v4.tsv.gz": [(200, b"IPtoASN")],
                this_month: [(200, b"DB-IP")],
            },
        )
        lists = [source for source in build.SOURCES if f"/{source.file}" in site.answers]
        monkeypatch.setattr(build, "SOURCES", [replace(source, url=f"{url}/{source.file}") for source in lists])
        monkeypatch.setattr(build, "IPTOASN", {"ip2asn-v4.tsv.gz": f"{url}/ip2asn-v4.tsv.gz"})
        monkeypatch.setattr(build, "DBIP_URL", f"{url}/")
        monkeypatch.setattr(build.fetch.retry, "wait", wait_none())
        yield site


async def test_the_download_brings_every_list_the_places_and_the_day(
    pages: Pages, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    # A failure is tried again. Two cuts, because aiohttp hides the first one: it calls again by itself.
    pages.answers["/aws.json"] = [(503, b""), CUT, CUT, (200, b"AWS")]
    before = datetime.now(UTC).date()
    await build.download(tmp_path / "downloads")
    files = {path.name: path.read_bytes() for path in (tmp_path / "downloads").iterdir()}
    day = date.fromisoformat(files.pop("date.txt").decode())
    assert before <= day <= datetime.now(UTC).date()
    assert files == {
        "aws.json": b"AWS",
        "github.json": b"GitHub",
        "ip2asn-v4.tsv.gz": b"IPtoASN",
        f"dbip-city-lite-{day:%Y-%m}.csv.gz": b"DB-IP",
    }
    # Only GitHub receives the token of GitHub
    assert {credentials for path, credentials in pages.asked if path == "/github.json"} == {"Bearer secret"}
    assert {credentials for path, credentials in pages.asked if path != "/github.json"} == {None}


async def test_a_list_that_cannot_be_had_stops_the_download(pages: Pages, tmp_path: Path) -> None:
    pages.answers["/aws.json"] = [(404, b"")]
    with pytest.raises(ExceptionGroup) as refused:
        await build.download(tmp_path / "downloads")
    assert refused.group_contains(aiohttp.ClientResponseError, match="404")
    assert not (tmp_path / "downloads" / "date.txt").exists()


async def test_a_page_of_azure_without_its_link_stops_the_download(
    pages: Pages, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    azure = replace(build.SOURCES[0], file="azure.json", url=f"{pages.url}/azure")
    monkeypatch.setattr(build, "SOURCES", [azure])
    pages.answers["/azure"] = [(200, b"<a href='https://example.com/ServiceTags_Public_20261221.json'>")]
    with pytest.raises(ExceptionGroup) as refused:
        await build.download(tmp_path / "downloads")
    assert refused.group_contains(ValueError, match="no link")


@pytest.mark.parametrize(
    ("day", "published", "expected"),
    [
        (date(2026, 12, 26), ["2026-11", "2026-12"], "2026-12"),
        (date(2027, 1, 1), ["2026-11", "2026-12"], "2026-12"),  # hours before the new file comes
        (date(2027, 1, 31), ["2026-12", "2027-01"], "2027-01"),
    ],
)
async def test_the_places_of_last_month_serve_until_the_new_ones_come(
    pages: Pages, day: date, published: list[str], expected: str
) -> None:
    pages.answers.clear()
    for month in published:
        pages.answers[f"/dbip-city-lite-{month}.csv.gz"] = [(200, month.encode())]
    async with aiohttp.ClientSession() as session:
        found = await build.fetch_places(session, day)
    assert found == (f"dbip-city-lite-{expected}.csv.gz", expected.encode())


async def test_an_outage_of_dbip_is_not_a_missing_month(pages: Pages, tmp_path: Path) -> None:
    this_month = datetime.now(UTC).date().replace(day=1)
    pages.answers[f"/dbip-city-lite-{this_month:%Y-%m}.csv.gz"] = [(500, b"")]
    pages.answers[f"/dbip-city-lite-{this_month - timedelta(days=1):%Y-%m}.csv.gz"] = [(200, b"old")]
    with pytest.raises(ExceptionGroup) as refused:
        await build.download(tmp_path / "downloads")
    assert refused.group_contains(aiohttp.ClientResponseError, match="500")
