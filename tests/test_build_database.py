"""The build of the data file, on made-up lists written the way each publisher writes its own."""

import dataclasses
import gzip
import json
from collections.abc import Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from threading import Thread

import aiohttp
import build_database as build
import pytest
from hypothesis import given
from hypothesis import strategies as st
from tenacity import wait_none

from whofrom import Kind, Result
from whofrom._database import Database

# =============================================================================
# Countries
# =============================================================================


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("FR", "FR"),
        ("fr", "FR"),  # Mullvad
        ("UK", "GB"),  # ProtonVPN
        ("GBR", "GB"),
        ("XK", "XK"),  # Kosovo has no ISO code of its own
        ("AN", ""),  # split into three countries
        ("ZZ", ""),  # DB-IP, for reserved addresses
        ("None", ""),  # DigitalOcean
        ("EU", ""),
        ("", ""),
    ],
)
def test_a_country_becomes_its_iso_code(written: str, expected: str) -> None:
    assert build.country_code(written) == expected


@pytest.mark.parametrize(
    ("country", "city", "expected"),
    [
        ("IN", "Navi Mumbai (Gavate Wadi)", "INNavi Mumbai"),
        ("FR", "", "FR"),
        ("ZZ", "Nowhere", ""),
    ],
)
def test_a_place_is_a_country_then_a_city_without_its_district(country: str, city: str, expected: str) -> None:
    assert build.place(country, city) == expected


# =============================================================================
# One answer for each address
# =============================================================================

SPACE = 60
KINDS = (Kind.TOR, Kind.VPN, Kind.DATACENTER)

ranges = st.tuples(st.integers(0, SPACE), st.integers(0, SPACE)).map(sorted)
ranked_ranges = st.lists(st.tuples(st.integers(0, 2), ranges), max_size=12)


def fill(pieces: list[build.Piece]) -> dict[int, tuple[Kind | None, str, str]]:
    """The answer for each address, and the proof that no address has two."""
    answers: dict[int, tuple[Kind | None, str, str]] = {}
    for first, last, *answer in pieces:
        for address in range(first, last + 1):
            assert address not in answers
            kind, provider, place = answer
            answers[address] = (kind, provider, place)
    return answers


@given(ranked_ranges)
def test_the_first_list_wins_then_its_narrowest_range(entries: list[tuple[int, list[int]]]) -> None:
    ranked: list[tuple[int, build.Listed]] = [
        (rank, (first, last, KINDS[rank], f"{index}", "")) for index, (rank, (first, last)) in enumerate(entries)
    ]
    answers = fill(list(build.cut_overlaps(list(ranked))))
    for address in range(SPACE + 1):
        holders = [(rank, last - first, name) for rank, (first, last, _, name, _) in ranked if first <= address <= last]
        if not holders:
            assert address not in answers
            continue
        best = min(holders)[:2]
        assert answers[address][1] in {name for rank, width, name in holders if (rank, width) == best}


def apart(found: list[list[int]]) -> list[tuple[int, int]]:
    """The ranges in order, without the ones that overlap an earlier one."""
    kept: list[tuple[int, int]] = []
    for first, last in sorted(found):
        if not kept or first > kept[-1][1]:
            kept.append((first, last))
    return kept


@given(listed=st.lists(ranges, max_size=10), own_places=st.lists(st.booleans(), min_size=10), under=st.lists(ranges))
def test_a_list_keeps_its_own_place_and_takes_one_where_it_has_none(
    listed: list[list[int]], own_places: list[bool], under: list[list[int]]
) -> None:
    over: list[build.Listed] = [
        (first, last, Kind.VPN, "", f"FR{first}" if own else "")
        for (first, last), own in zip(apart(listed), own_places, strict=False)
    ]
    placed: list[build.Block] = [(first, last, f"DE{first}") for first, last in apart(under)]
    answers = fill(list(build.add_places(iter(over), iter(placed))))
    for address in range(SPACE + 1):
        above = [entry for entry in over if entry[0] <= address <= entry[1]]
        below = [place for first, last, place in placed if first <= address <= last]
        if above:
            assert answers[address] == (Kind.VPN, "", above[0][4] or (below or [""])[0])
        elif below:
            assert answers[address] == (None, "", below[0])
        else:
            assert address not in answers


def test_neighbours_that_say_the_same_become_one_range() -> None:
    paris, lyon = (None, "", "FRParis"), (None, "", "FRLyon")
    pieces: list[build.Piece] = [(1, 2, *paris), (3, 4, *paris), (5, 6, *lyon), (8, 9, *lyon), (10, 10, *lyon)]
    assert list(build.join_neighbours(iter(pieces))) == [(1, 4, *paris), (5, 6, *lyon), (8, 10, *lyon)]
    assert list(build.join_neighbours(iter([]))) == []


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
    "x4bnet-datacenter-asn.txt": "AS16276 # OVH\n-AS12360 # A home provider\n",
    "x4bnet-vpn-manual.txt": "# Manually added netblocks\n194.5.52.0/23 # A VPN\n",
    "x4bnet-vpn-pia.txt": "16.5.17.186/32\n",
    "x4bnet-vpn-protonvpn.txt": "2.58.241.68/30\n",
    "ip2asn-v4.tsv.gz": asn_table(
        ("5.39.0.0", "5.39.127.255", 16276),
        ("37.120.128.0", "37.120.129.255", 9009),
        ("8.8.4.0", "8.8.4.255", 15169),
        ("93.90.16.0", "93.90.31.255", 12360),
    ),
    "ip2asn-v6.tsv.gz": asn_table(
        ("2001:41d0::", "2001:41d0:ffff:ffff:ffff:ffff:ffff:ffff", 16276),
        ("2a02:2f0b::", "2a02:2f0b:ffff:ffff:ffff:ffff:ffff:ffff", 9009),
    ),
    "aws.json": {
        "prefixes": [{"ip_prefix": "3.5.140.0/22"}, {"ip_prefix": "3.5.140.0/22"}],
        "ipv6_prefixes": [{"ipv6_prefix": "2600:1f18::/33"}],
    },
    "azure.json": {"values": [{"properties": {"addressPrefixes": ["20.33.0.0/16", "2603:1000::/40"]}}]},
    "google-cloud.json": {"prefixes": [{"ipv4Prefix": "34.1.208.0/20"}]},
    "google.json": {"prefixes": [{"ipv4Prefix": "34.0.0.0/15"}, {"ipv6Prefix": "2001:4860::/32"}]},
    "oracle-cloud.json": {
        "regions": [{"cidrs": [{"cidr": "40.233.0.0/19"}], "ipv6_cidrs": [{"cidr": "2603:c028:8000::/35"}]}]
    },
    "fastly.json": {"addresses": ["23.235.32.0/20"], "ipv6_addresses": ["2a04:4e40::/32"]},
    "cloudflare-v4.txt": "173.245.48.0/20\n",
    "cloudflare-v6.txt": "2400:cb00::/32\n",
    "yandex-cloud-ipv4.md": "| IPv4               |\n|--------------------|\n| `31.44.8.0/21`     |\n",
    "yandex-cloud-ipv6.md": "| IPv6               |\n|--------------------|\n| `2a0d:d6c0::/29`   |\n",
    "yandex-cloud-baremetal.md": "| `46.243.218.0/23`  |\n",
    "yandex-cloud-cdn.json": '{"prefixes": ["5.63.111.80/28"]}',
    "digitalocean.csv": "5.101.96.0/21,NL,NL-NH,Amsterdam,1098 XH\n168.144.228.0/22,None\n",
    "vultr.json": {"subnets": [{"ip_prefix": "43.224.32.0/22", "alpha2code": "JP", "city": "Shinagawa-ku"}]},
    "github.json": {
        service: ["140.82.112.0/20"] for service in ("hooks", "web", "api", "git", "actions", "packages", "pages")
    },
}

DBIP = """\
0.0.0.0,0.255.255.255,ZZ,ZZ,,,0,0
3.0.0.0,3.255.255.255,NA,US,Virginia,Ashburn,39.0438,-77.4874
5.39.0.0,5.39.63.255,EU,FR,Hauts-de-France,"Roubaix (Centre)",50.6942,3.17456
5.39.64.0,5.39.255.255,EU,DE,Hesse,Frankfurt,50.1109,8.68213
100.64.0.0,100.127.255.255,ZZ,ZZ,,,0,0
168.144.228.0,168.144.231.255,NA,US,"New Jersey","North Bergen",40.8043,-74.0121
185.107.56.0,185.107.56.255,EU,BE,Brussels,Brussels,50.8505,4.34878
::,1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,ZZ,ZZ,,,0,0
2a0d:d6c0::,2a0d:d6c7:ffff:ffff:ffff:ffff:ffff:ffff,EU,RU,Moscow,Moscow,55.7558,37.6173
2c10::,fbff:ffff:ffff:ffff:ffff:ffff:ffff:ffff,EU,CH,Zurich,Zurich,47.3769,8.54169
"""


@pytest.fixture
def lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A download folder with every list, each of them tiny: the smallest accepted sizes give way."""
    folder = tmp_path / "downloads"
    folder.mkdir()
    for name, content in FILES.items():
        if isinstance(content, bytes):
            (folder / name).write_bytes(content)
        else:
            (folder / name).write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    (folder / "dbip-city-lite-2026-12.csv.gz").write_bytes(gzip.compress(DBIP.encode()))
    (folder / "date.txt").write_text("2026-12-26")
    monkeypatch.setattr(build, "SOURCES", tuple(dataclasses.replace(source, at_least=1) for source in build.SOURCES))
    monkeypatch.setattr(build, "DBIP_AT_LEAST", 1)
    return folder


def datacenter(provider: str | None, city: str | None, country: str | None) -> Result:
    return Result(kind=Kind.DATACENTER, provider=provider, city=city, country=country)


async def test_each_list_reaches_the_data_file(lists: Path, tmp_path: Path) -> None:
    await build.build(lists, tmp_path / "build")
    database = Database(tmp_path / "build" / "whofrom.lmdb")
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
        "2a02:2f0b::1": unnamed_vpn,
        "16.5.17.186": unnamed_vpn,
        "2.58.241.71": unnamed_vpn,
        "3.5.143.1": datacenter("AWS", "Ashburn", "US"),
        "3.5.144.1": Result(kind=None, provider=None, city="Ashburn", country="US"),
        "2600:1f18::1": datacenter("AWS", None, None),
        "20.33.1.1": datacenter("Azure", None, None),
        "34.1.210.1": datacenter("Google Cloud", None, None),
        "34.0.0.1": datacenter("Google", None, None),
        "2001:4860:4860::8888": datacenter("Google", None, None),
        "40.233.1.1": datacenter("Oracle Cloud", None, None),
        "2603:c028:8000::1": datacenter("Oracle Cloud", None, None),
        "23.235.33.1": datacenter("Fastly", None, None),
        "2a04:4e40::1": datacenter("Fastly", None, None),
        "173.245.48.1": datacenter("Cloudflare", None, None),
        "2400:cb00::1": datacenter("Cloudflare", None, None),
        "31.44.8.1": datacenter("Yandex Cloud", None, None),
        "46.243.219.1": datacenter("Yandex Cloud", None, None),
        "5.63.111.81": datacenter("Yandex Cloud", None, None),
        "2a0d:d6c0::1": datacenter("Yandex Cloud", "Moscow", "RU"),
        "5.101.96.1": datacenter("DigitalOcean", "Amsterdam", "NL"),
        "168.144.228.1": datacenter("DigitalOcean", "North Bergen", "US"),
        "43.224.33.1": datacenter("Vultr", "Shinagawa-ku", "JP"),
        "140.82.121.33": datacenter("GitHub", None, None),
        # One range of a list, two places: each part has its own
        "5.39.1.1": datacenter(None, "Roubaix", "FR"),
        "5.39.100.1": datacenter(None, "Frankfurt", "DE"),
        "2001:41d0::1": datacenter(None, None, None),
        "5.39.200.1": Result(kind=None, provider=None, city="Frankfurt", country="DE"),
        "8.8.4.4": None,  # its network is in no list
        "93.90.17.1": None,  # X4BNet leaves its network out
        "2c10::1": None,  # nobody uses it
    }
    assert {ip: database.find(int(ip_address(ip))) for ip in expected} == expected
    assert database.date() == date(2026, 12, 26)


async def test_the_summary_counts_what_each_list_held(lists: Path, tmp_path: Path) -> None:
    await build.build(lists, tmp_path / "build")
    summary = json.loads((tmp_path / "build" / "sources.json").read_text())
    assert (summary["date"], summary["dbip_month"]) == ("2026-12-26", "2026-12")
    assert summary["networks"].keys() == {source.name for source in build.SOURCES} | {"DB-IP"}
    assert summary["networks"]["AWS"] == 3
    assert summary["networks"]["DB-IP"] == 6  # without the reserved ranges


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("yandex-cloud-ipv4.md", "<!doctype html><title>IP addresses</title>"),  # a web page in place of the list
        ("yandex-cloud-baremetal.md", ""),
        ("tor.txt", ""),
        ("cloudflare-v6.txt", ""),
        ("x4bnet-vpn-pia.txt", "# Nothing left"),
        ("x4bnet-datacenter-asn.txt", ""),
        ("ip2asn-v6.tsv.gz", b""),
        ("cloudflare-v4.txt", "Too many requests"),
        ("cloudflare-v4.txt", "3.0.0.0/7"),
        ("cloudflare-v6.txt", "2002::/16"),  # Vultr's list held it by mistake
        ("cloudflare-v6.txt", "fd00::/64"),
        ("aws.json", "{}"),
        ("ip2asn-v4.tsv.gz", "<!doctype html>"),
    ],
)
async def test_a_list_that_is_not_the_one_we_know_stops_the_build(
    lists: Path, tmp_path: Path, name: str, content: str | bytes
) -> None:
    (lists / name).write_bytes(content.encode() if isinstance(content, str) else content)
    with pytest.raises(ExceptionGroup):
        await build.build(lists, tmp_path / "build")
    assert not (tmp_path / "build").exists()


async def test_a_list_with_too_few_networks_stops_the_build(
    lists: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [tor] = (source for source in build.SOURCES if source.name == "Tor exits")
    monkeypatch.setattr(build, "SOURCES", (dataclasses.replace(tor, at_least=3),))
    with pytest.raises(ExceptionGroup) as refused:
        await build.build(lists, tmp_path / "build")
    assert refused.group_contains(ValueError, match="Tor exits: 2 networks")


async def test_too_few_places_stop_the_build(lists: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build, "DBIP_AT_LEAST", 7)
    with pytest.raises(ValueError, match="DB-IP: 6 rows"):
        await build.build(lists, tmp_path / "build")
    assert not (tmp_path / "build" / "sources.json").exists()


@pytest.mark.parametrize(("now", "refused"), [(100, False), (50, False), (49, True), (0, True)])
async def test_a_list_that_lost_most_of_its_networks_is_refused(tmp_path: Path, now: int, refused: bool) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps({"networks": {"AWS": 100, "A list that we removed": 100}}))
    after.write_text(json.dumps({"networks": {"AWS": now, "A new list": 1}}))
    if refused:
        with pytest.raises(ValueError, match="AWS"):
            await build.compare(before, after)
    else:
        await build.compare(before, after)


# =============================================================================
# Downloads
# =============================================================================


@dataclasses.dataclass
class Pages:
    """A web server. Each path has its answers, given in order, and the last one stays."""

    url: str
    answers: dict[str, list[tuple[int, bytes]]] = dataclasses.field(default_factory=dict)
    asked: list[tuple[str, str | None]] = dataclasses.field(default_factory=list)
    """The path and the credentials of each request."""


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> Iterator[Pages]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            site.asked.append((self.path, self.headers.get("Authorization")))
            answers = site.answers.get(self.path, [(404, b"")])
            status, body = answers.pop(0) if len(answers) > 1 else answers[0]
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *arguments: object) -> None:
            pass

    monkeypatch.setattr(build.fetch.retry, "wait", wait_none())  # pyright: ignore[reportFunctionMemberAccess]
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site = Pages(f"http://127.0.0.1:{server.server_port}")
    thread = Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    try:
        yield site
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


async def test_a_failure_of_the_server_is_tried_again(pages: Pages) -> None:
    pages.answers["/list"] = [(503, b""), (429, b""), (200, b"content")]
    async with aiohttp.ClientSession() as session:
        assert await build.fetch(session, f"{pages.url}/list", None) == b"content"


async def test_a_missing_page_is_asked_once(pages: Pages) -> None:
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.ClientResponseError, match="404"):
            await build.fetch(session, f"{pages.url}/list", None)
    assert len(pages.asked) == 1


async def test_a_server_that_keeps_failing_stops_the_download(pages: Pages) -> None:
    pages.answers["/list"] = [(503, b"")]
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.ClientResponseError, match="503"):
            await build.fetch(session, f"{pages.url}/list", None)


@pytest.mark.parametrize(
    ("day", "published", "expected"),
    [
        (date(2026, 12, 26), ["2026-11", "2026-12"], "2026-12"),
        (date(2027, 1, 1), ["2026-11", "2026-12"], "2026-12"),  # hours before the new file comes
        (date(2027, 1, 31), ["2026-12", "2027-01"], "2027-01"),
    ],
)
async def test_the_places_of_last_month_serve_until_the_new_ones_come(
    pages: Pages, day: date, published: list[str], expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for month in published:
        pages.answers[f"/dbip-city-lite-{month}.csv.gz"] = [(200, month.encode())]
    monkeypatch.setattr(build, "DBIP_URL", f"{pages.url}/")
    async with aiohttp.ClientSession() as session:
        found = await build.fetch_places(session, day)
    assert found == (f"dbip-city-lite-{expected}.csv.gz", expected.encode())


async def test_an_outage_of_dbip_is_not_a_missing_month(pages: Pages, monkeypatch: pytest.MonkeyPatch) -> None:
    pages.answers["/dbip-city-lite-2026-12.csv.gz"] = [(500, b"")]
    pages.answers["/dbip-city-lite-2026-11.csv.gz"] = [(200, b"old")]
    monkeypatch.setattr(build, "DBIP_URL", f"{pages.url}/")
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.ClientResponseError, match="500"):
            await build.fetch_places(session, date(2026, 12, 26))


async def test_only_github_receives_the_token_of_github(pages: Pages, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    monkeypatch.setitem(build.URLS, "aws.json", f"{pages.url}/list")
    pages.answers["/list"] = [(200, b"content")]
    async with aiohttp.ClientSession() as session:
        await build.fetch_list(session, "aws.json")
    assert pages.asked == [("/list", None)]


async def test_a_page_of_azure_without_its_link_stops_the_download(
    pages: Pages, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(build.URLS, build.AZURE_FILE, f"{pages.url}/azure")
    pages.answers["/azure"] = [(200, b"<a href='https://example.com/ServiceTags_Public_20261221.json'>")]
    async with aiohttp.ClientSession() as session:
        with pytest.raises(ValueError, match="no link"):
            await build.fetch_list(session, build.AZURE_FILE)
