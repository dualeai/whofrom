"""Build the data file of whofrom from public lists.

`download <folder>` fetches the lists of the day. `build <folder> <output>` writes whofrom.lmdb and
sources.json, which counts what each list held. A list that cannot be read, or that holds far less than
usual, stops the build: the last release then stays the latest one.

Two questions, two answers. What is behind an address comes from the lists below, the first one wins.
Where it is comes from that same list when it says so, else from DB-IP.
"""

import argparse
import asyncio
import csv
import gzip
import json
import logging
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from heapq import heappop, heappush
from http import HTTPStatus
from importlib.resources import files
from ipaddress import ip_network
from pathlib import Path
from socket import AF_INET, AF_INET6, inet_pton
from typing import Any

import aiohttp
import lmdb
from babel.core import get_global
from tenacity import before_sleep_log, retry, retry_if_exception, stop_after_attempt, wait_random_exponential

from whofrom._database import ABOUT, DATE, ID, KIND_CODES, PLACES, PROVIDERS, RANGE, RANGES, TABLES, Kind

type Block = tuple[int, int, str]
"""First address, last address, and the place that the list gives, or ""."""
type Listed = tuple[int, int, Kind, str, str]
"""First address, last address, kind, provider or "", place or ""."""
type Piece = tuple[int, int, Kind | None, str, str]
"""The same, for one range of the data file. A kind of None: in none of the lists."""
type Reader = Callable[[list[Path]], Iterable[Block]]

logger = logging.getLogger(__name__)

# =============================================================================
# Constants
# =============================================================================

# --- What we download ---

URLS = {
    "aws.json": "https://ip-ranges.amazonaws.com/ip-ranges.json",
    # The page of the list: its link to the file changes each week
    "azure.json": "https://www.microsoft.com/en-us/download/details.aspx?id=56519",
    "cloudflare-v4.txt": "https://www.cloudflare.com/ips-v4",
    "cloudflare-v6.txt": "https://www.cloudflare.com/ips-v6",
    "digitalocean.csv": "https://digitalocean.com/geo/google.csv",
    "fastly.json": "https://api.fastly.com/public-ip-list",
    "github.json": "https://api.github.com/meta",
    "google.json": "https://www.gstatic.com/ipranges/goog.json",
    "google-cloud.json": "https://www.gstatic.com/ipranges/cloud.json",
    "icloud-private-relay.csv": "https://mask-api.icloud.com/egress-ip-ranges.csv",
    "ip2asn-v4.tsv.gz": "https://iptoasn.com/data/ip2asn-v4.tsv.gz",
    "ip2asn-v6.tsv.gz": "https://iptoasn.com/data/ip2asn-v6.tsv.gz",
    "mullvad.json": "https://api.mullvad.net/www/relays/all/",
    "oracle-cloud.json": "https://docs.oracle.com/iaas/tools/public_ip_ranges.json",
    "protonvpn.json": "https://raw.githubusercontent.com/tn3w/ProtonVPN-IPs/master/protonvpn_logicals.json",
    "tor.txt": "https://check.torproject.org/torbulkexitlist",
    "vultr.json": "https://geofeed.constant.com/?json",
    "x4bnet-datacenter-asn.txt": "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/datacenter/ASN.txt",
    "x4bnet-vpn-asn.txt": "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ASN.txt",
    "x4bnet-vpn-manual.txt": "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ips/Manual.txt",
    "x4bnet-vpn-pia.txt": "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ips/pia.txt",
    "x4bnet-vpn-protonvpn.txt": "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ips/protonvpn.txt",
    "yandex-cloud-baremetal.md": "https://raw.githubusercontent.com/yandex-cloud/docs/master/en/_includes/public-ip/ru/baremetal.md",
    "yandex-cloud-cdn.json": "https://tech.cdn.yandex.net/prefixes/yc.json",
    "yandex-cloud-ipv4.md": "https://raw.githubusercontent.com/yandex-cloud/docs/master/en/_includes/public-ip/ru/vpc-ipv4.md",
    "yandex-cloud-ipv6.md": "https://raw.githubusercontent.com/yandex-cloud/docs/master/en/_includes/public-ip/ru/vpc-ipv6.md",
}
"""Name in the download folder -> address."""
AZURE_FILE = "azure.json"
AZURE_LINK = re.compile(r"https://download\.microsoft\.com/download/[\w/-]+/ServiceTags_Public_\d+\.json")
GITHUB_FILE = "github.json"
"""Without a token, GitHub answers 60 times an hour to all the machines behind an address."""
DBIP_URL = "https://download.db-ip.com/free/"
DBIP_FILE = "dbip-city-lite-{month}.csv.gz"
DAY_FILE = "date.txt"
"""The day of the download, in UTC."""

# --- How we download ---

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ip-list-reader)"}
"""Some of these servers refuse the name of an HTTP library."""
TIMEOUT = aiohttp.ClientTimeout(total=600, sock_connect=30, sock_read=60)
ATTEMPTS = 4
LONGEST_WAIT = timedelta(seconds=30)

# --- What we write ---

DATA_FILE = "whofrom.lmdb"
SUMMARY_FILE = "sources.json"
LARGEST_FILE = 8 << 30
"""LMDB wants a bound: the file takes only the room that it needs."""

# --- What we refuse ---

DBIP_AT_LEAST = 3_700_000
"""Half of the rows that it held on 2026-12-26. Each list has its own number, in SOURCES."""
KEPT_SHARE = 0.5
"""A list that loses more than this between two releases is broken, whatever its size."""
WIDEST = {4: 1 << (32 - 8), 6: 1 << (128 - 20)}
"""No list holds a network as wide as this. Vultr's once held 2002::/16 by mistake."""

# --- Addresses and countries ---

IPV4_END = 1 << 32
PUBLIC_IPV6 = range(1 << 125, 1 << 126)
"""2000::/3, the only public part of IPv6. It lies above every IPv4 address, so both share the file."""
COUNTRIES = frozenset(
    line.partition("\t")[0]
    for line in (files("tzdata.zoneinfo") / "iso3166.tab").read_text(encoding="utf-8").splitlines()
    if not line.startswith("#")
) | {"XK"}
"""The countries of ISO 3166-1, from the time zone database, and the code that everyone uses for Kosovo."""
COUNTRY_ALIASES = get_global("territory_aliases")
"""Unicode's table: "UK", "GBR" and "826" are GB. A country that split has several successors."""

# =============================================================================
# Reading a list
# =============================================================================


def number(address: str) -> int:
    return int.from_bytes(inet_pton(AF_INET6 if ":" in address else AF_INET, address))


def block(network: str, place: str) -> Block:
    """The block of a network such as "3.4.12.4/30". An address alone is a network of one."""
    parsed = ip_network(network, strict=False)
    return int(parsed.network_address), int(parsed.broadcast_address), place


def country_code(text: str) -> str:
    """The ISO code of a country, or "" for what is not one, such as "None" or "ZZ"."""
    code = text.strip().upper()
    successors = COUNTRY_ALIASES.get(code, [code])
    return successors[0] if len(successors) == 1 and successors[0] in COUNTRIES else ""


def place(country: str, city: str) -> str:
    """How the data file writes a place, or "" without a country."""
    code = country_code(country)
    return code and code + city.partition(" (")[0].strip()  # DB-IP adds the district: "Navi Mumbai (Gavate Wadi)"


def held[T](path: Path, found: Iterable[T]) -> list[T]:
    """What a file holds. A list made of several files can lose one of them and still look long enough."""
    everything = list(found)
    if not everything:
        raise ValueError(f"{path.name} holds nothing that we can read")
    return everything


def read_lines(paths: list[Path]) -> Iterator[Block]:
    """One network a line."""
    for path in paths:
        lines = (line.partition("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
        for network in held(path, filter(None, lines)):
            yield block(network, "")


def read_geofeed(paths: list[Path]) -> Iterator[Block]:
    """RFC 8805: network, country, region, city. A line can stop early."""
    for path in paths:
        with path.open(encoding="utf-8", newline="") as file:
            for row in csv.reader(file):
                if row and not row[0].startswith("#"):
                    network, country, _, city, *_ = [*row, "", "", ""]
                    yield block(network, place(country, city))


def read_json(networks: Callable[[Any], Iterable[str]]) -> Reader:
    def read(paths: list[Path]) -> Iterator[Block]:
        for path in paths:
            for network in networks(json.loads(path.read_bytes())):
                yield block(network, "")

    return read


def networks_of_aws(document: Any) -> Iterator[str]:
    yield from (entry["ip_prefix"] for entry in document["prefixes"])
    yield from (entry["ipv6_prefix"] for entry in document["ipv6_prefixes"])


def networks_of_azure(document: Any) -> Iterator[str]:
    for service in document["values"]:
        yield from service["properties"]["addressPrefixes"]


def networks_of_google(document: Any) -> Iterator[str]:
    for entry in document["prefixes"]:
        yield entry.get("ipv4Prefix") or entry["ipv6Prefix"]


def networks_of_oracle(document: Any) -> Iterator[str]:
    for region in document["regions"]:
        for entry in [*region.get("cidrs", []), *region.get("ipv6_cidrs", [])]:
            yield entry["cidr"]


def networks_of_fastly(document: Any) -> Iterator[str]:
    yield from document["addresses"]
    yield from document["ipv6_addresses"]


def networks_of_github(document: Any) -> Iterator[str]:
    for service in ("hooks", "web", "api", "git", "actions", "packages", "pages"):
        yield from document[service]


def read_vultr(paths: list[Path]) -> Iterator[Block]:
    for entry in json.loads(paths[0].read_bytes())["subnets"]:
        yield block(entry["ip_prefix"], place(entry["alpha2code"], entry["city"]))


def around(servers: Iterable[tuple[str, str]]) -> Iterator[Block]:
    """The /24 around each VPN server: its customers reach websites from other addresses of that /24.

    A /24 with servers in two places gets no place here, so DB-IP places each part of it.
    """
    places: defaultdict[str, set[str]] = defaultdict(set)
    for address, where in servers:
        places[address.rpartition(".")[0]].add(where)
    for start, found in places.items():
        yield block(f"{start}.0/24", found.pop() if len(found) == 1 else "")


def read_mullvad(paths: list[Path]) -> Iterator[Block]:
    relays = json.loads(paths[0].read_bytes())
    return around((relay["ipv4_addr_in"], place(relay["country_code"], relay["city_name"])) for relay in relays)


def read_protonvpn(paths: list[Path]) -> Iterator[Block]:
    return around(
        (server["EntryIP"], place(logical["ExitCountry"], logical["City"] or ""))
        for logical in json.loads(paths[0].read_bytes())["LogicalServers"]
        if logical["EntryCountry"] == logical["ExitCountry"]  # else the address is only the first of two hops
        for server in logical["Servers"]
    )


def read_yandex_cloud(paths: list[Path]) -> Iterator[Block]:
    """Tables of Yandex Cloud's documentation, and its CDN's JSON: each network stands between quotes."""
    for path in paths:
        for network in held(path, re.findall(r"[`\"]([0-9a-f.:]+/\d+)[`\"]", path.read_text(encoding="utf-8"))):
            yield block(network, "")


def read_x4bnet(paths: list[Path]) -> Iterator[Block]:
    """X4BNet's choice of networks, joined with IPtoASN, which gives the addresses of each network.

    We do not take the lists that X4BNet builds from this choice: they carry a share-alike licence.
    """
    chosen: set[str] = set()
    for path in paths:
        if path.name.endswith("-asn.txt"):  # "-AS12360" is a network that X4BNet leaves out
            chosen.update(held(path, re.findall(r"^AS(\d+)\b", path.read_text(encoding="utf-8"), re.MULTILINE)))
        elif path.name.endswith(".tsv.gz"):
            with gzip.open(path, "rt", encoding="utf-8") as file:
                rows = (row.split("\t", 3) for row in file)
                yield from held(
                    path, ((number(first), number(last), "") for first, last, asn, _ in rows if asn in chosen)
                )
        else:
            yield from read_lines([path])


# =============================================================================
# The lists
# =============================================================================


@dataclass(frozen=True, slots=True)
class Source:
    """A list of networks, and what it says of them."""

    name: str
    kind: Kind
    provider: str
    files: tuple[str, ...]
    read: Reader
    at_least: int
    """About half of the networks that it held on 2026-12-26: with fewer, it is not the list that we know."""


SOURCES = (
    Source("Tor exits", Kind.TOR, "", ("tor.txt",), read_lines, 600),
    Source(
        "iCloud Private Relay",
        Kind.RELAY,
        "iCloud Private Relay",
        ("icloud-private-relay.csv",),
        read_geofeed,
        140_000,
    ),
    Source("Mullvad", Kind.VPN, "Mullvad", ("mullvad.json",), read_mullvad, 130),
    Source("ProtonVPN", Kind.VPN, "ProtonVPN", ("protonvpn.json",), read_protonvpn, 150),
    Source(
        "X4BNet VPN",
        Kind.VPN,
        "",
        (
            "x4bnet-vpn-asn.txt",
            "ip2asn-v4.tsv.gz",
            "ip2asn-v6.tsv.gz",
            "x4bnet-vpn-manual.txt",
            "x4bnet-vpn-pia.txt",
            "x4bnet-vpn-protonvpn.txt",
        ),
        read_x4bnet,
        5_000,
    ),
    Source("AWS", Kind.DATACENTER, "AWS", ("aws.json",), read_json(networks_of_aws), 9_000),
    Source("Azure", Kind.DATACENTER, "Azure", (AZURE_FILE,), read_json(networks_of_azure), 50_000),
    # Before Google, whose list holds it too
    Source("Google Cloud", Kind.DATACENTER, "Google Cloud", ("google-cloud.json",), read_json(networks_of_google), 580),
    Source("Google", Kind.DATACENTER, "Google", ("google.json",), read_json(networks_of_google), 70),
    Source("Oracle Cloud", Kind.DATACENTER, "Oracle Cloud", ("oracle-cloud.json",), read_json(networks_of_oracle), 700),
    Source("Fastly", Kind.DATACENTER, "Fastly", ("fastly.json",), read_json(networks_of_fastly), 12),
    Source("Cloudflare", Kind.DATACENTER, "Cloudflare", ("cloudflare-v4.txt", "cloudflare-v6.txt"), read_lines, 11),
    Source(
        "Yandex Cloud",
        Kind.DATACENTER,
        "Yandex Cloud",
        ("yandex-cloud-ipv4.md", "yandex-cloud-ipv6.md", "yandex-cloud-baremetal.md", "yandex-cloud-cdn.json"),
        read_yandex_cloud,
        80,
    ),
    Source("DigitalOcean", Kind.DATACENTER, "DigitalOcean", ("digitalocean.csv",), read_geofeed, 600),
    Source("Vultr", Kind.DATACENTER, "Vultr", ("vultr.json",), read_vultr, 250),
    Source("GitHub", Kind.DATACENTER, "GitHub", (GITHUB_FILE,), read_json(networks_of_github), 3_500),
    Source(
        "X4BNet datacenters",
        Kind.DATACENTER,
        "",
        ("x4bnet-vpn-asn.txt", "x4bnet-datacenter-asn.txt", "ip2asn-v4.tsv.gz", "ip2asn-v6.tsv.gz"),
        read_x4bnet,
        30_000,
    ),
)
"""The first list that holds an address says what is behind it."""


def networks_of(source: Source, folder: Path) -> list[Block]:
    """The networks of a list, or an error when it does not look like the list that we know."""
    blocks = list(source.read([folder / name for name in source.files]))
    if len(blocks) < source.at_least:
        raise ValueError(f"{source.name}: {len(blocks)} networks, at least {source.at_least} expected")
    for first, last, _ in blocks:
        version = 4 if last < IPV4_END else 6
        if version == 6 and not (first in PUBLIC_IPV6 and last in PUBLIC_IPV6):
            raise ValueError(f"{source.name}: {first:#x} to {last:#x} is not in the public part of IPv6")
        if last - first >= WIDEST[version]:
            raise ValueError(f"{source.name}: {first:#x} to {last:#x} is too wide for a network")
    return blocks


def read_places(path: Path) -> Iterator[Block]:
    """The rows of DB-IP, in order. It gives a place to reserved ranges too: those are left out."""
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        for first, last, _, country, _, city, *_ in csv.reader(file):
            start, end = number(first), number(last)
            if (where := place(country, city)) and (end < IPV4_END or (start in PUBLIC_IPV6 and end in PUBLIC_IPV6)):
                yield start, end, where


# =============================================================================
# One answer for each address
# =============================================================================


def cut_overlaps(ranked: list[tuple[int, Listed]]) -> Iterator[Listed]:
    """Cut the ranges so that none overlap: the lowest rank wins, then the narrowest range.

    A reader looks only at the last range that starts before an address: with an overlap, it would read
    the wrong one.
    """
    ranked.sort(key=lambda entry: entry[1][0])
    active: list[tuple[int, int, int, int]] = []  # rank, width, last address, index
    position = index = 0
    while index < len(ranked) or active:
        if not active:
            position = max(position, ranked[index][1][0])
        while index < len(ranked) and ranked[index][1][0] <= position:
            rank, (first, last, *_) = ranked[index]
            heappush(active, (rank, last - first, last, index))
            index += 1
        while active and active[0][2] < position:
            heappop(active)
        if not active:
            continue
        _, _, last, winner = active[0]
        if index < len(ranked):
            last = min(last, ranked[index][1][0] - 1)
        yield position, last, *ranked[winner][1][2:]
        position = last + 1


def add_places(listed: Iterator[Listed], placed: Iterator[Block]) -> Iterator[Piece]:
    """Lay the listed ranges over DB-IP: they keep their own place, and take DB-IP's where they have none.

    Each input is in order and without overlaps, and so is the result.
    """
    over, under = next(listed, None), next(placed, None)
    position = 0
    while over or under:
        if over and over[1] < position:
            over = next(listed, None)
            continue
        if under and under[1] < position:
            under = next(placed, None)
            continue
        position = max(position, min(entry[0] for entry in (over, under) if entry))
        last = min(entry[1] if entry[0] <= position else entry[0] - 1 for entry in (over, under) if entry)
        where = under[2] if under and under[0] <= position else ""
        if over and over[0] <= position:
            yield position, last, over[2], over[3], over[4] or where
        else:
            yield position, last, None, "", where
        position = last + 1


def join_neighbours(pieces: Iterator[Piece]) -> Iterator[Piece]:
    """Join the pieces that touch and say the same."""
    current = next(pieces, None)
    for piece in pieces:
        if current and piece[0] == current[1] + 1 and piece[2:] == current[2:]:
            current = (current[0], piece[1], *piece[2:])
        else:
            if current:
                yield current
            current = piece
    if current:
        yield current


# =============================================================================
# Commands
# =============================================================================


def is_worth_a_retry(error: BaseException) -> bool:
    """A failure of the server or of the network. A missing page stays missing."""
    if isinstance(error, aiohttp.ClientResponseError):
        return error.status != HTTPStatus.NOT_FOUND
    return isinstance(error, aiohttp.ClientError | TimeoutError)


@retry(
    retry=retry_if_exception(is_worth_a_retry),
    stop=stop_after_attempt(ATTEMPTS),
    wait=wait_random_exponential(max=LONGEST_WAIT),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
async def fetch(session: aiohttp.ClientSession, url: str, token: str | None) -> bytes:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with session.get(url, headers=headers) as response:
        response.raise_for_status()
        return await response.read()


async def fetch_list(session: aiohttp.ClientSession, name: str) -> bytes:
    token = os.environ.get("GITHUB_TOKEN") if name == GITHUB_FILE else None
    body = await fetch(session, URLS[name], token)
    if name != AZURE_FILE:
        return body
    link = AZURE_LINK.search(body.decode())
    if not link:
        raise ValueError(f"{URLS[name]} has no link to the list of Azure")
    return await fetch(session, link[0], None)


async def fetch_places(session: aiohttp.ClientSession, today: date) -> tuple[str, bytes]:
    """DB-IP's file of this month, or of last month: the new one comes hours after the month begins."""
    this_month = today.replace(day=1)
    name = DBIP_FILE.format(month=f"{this_month:%Y-%m}")
    try:
        return name, await fetch(session, DBIP_URL + name, None)
    except aiohttp.ClientResponseError as error:
        if error.status != HTTPStatus.NOT_FOUND:
            raise
        name = DBIP_FILE.format(month=f"{this_month - timedelta(days=1):%Y-%m}")
        return name, await fetch(session, DBIP_URL + name, None)


async def download(folder: Path) -> None:
    """Fetch every list, all at once, into a new folder."""
    folder.mkdir(parents=True)
    today = datetime.now(UTC).date()

    async def save(name: str, body: bytes) -> None:
        await asyncio.to_thread((folder / name).write_bytes, body)
        logger.info("%s: %s bytes", name, f"{len(body):,}")

    async def save_list(name: str) -> None:
        await save(name, await fetch_list(session, name))

    async def save_places() -> None:
        await save(*await fetch_places(session, today))

    async with aiohttp.ClientSession(headers=HEADERS, timeout=TIMEOUT) as session, asyncio.TaskGroup() as tasks:
        for name in URLS:
            tasks.create_task(save_list(name))
        tasks.create_task(save_places())
    await asyncio.to_thread((folder / DAY_FILE).write_text, today.isoformat())


def write(pieces: Iterator[Piece], day: str, path: Path) -> int:
    """Write the data file, and return how many ranges it holds."""
    path.unlink(missing_ok=True)
    providers: dict[str, int] = {}
    places: dict[str, int] = {}

    def identify(names: dict[str, int], name: str) -> int:
        return names.setdefault(name, len(names) + 1) if name else 0

    def records() -> Iterator[tuple[bytes, bytes]]:
        for first, last, kind, provider, where in pieces:
            yield (
                first.to_bytes(16),
                RANGE.pack(
                    last.to_bytes(16),
                    KIND_CODES.index(kind),
                    identify(providers, provider),
                    identify(places, where),
                ),
            )

    with (
        lmdb.open(str(path), subdir=False, lock=False, max_dbs=len(TABLES), map_size=LARGEST_FILE) as environment,
        environment.begin(write=True) as transaction,
    ):
        tables = {name: environment.open_db(name, transaction) for name in TABLES}
        with transaction.cursor(tables[RANGES]) as cursor:
            _, count = cursor.putmulti(records(), append=True)
        for table, names in ((PROVIDERS, providers), (PLACES, places)):
            for name, identifier in names.items():
                transaction.put(ID.pack(identifier), name.encode(), db=tables[table])
        transaction.put(DATE, day.encode(), db=tables[ABOUT])
    return count


def assemble(lists: list[tuple[Source, list[Block]]], folder: Path, output: Path) -> None:
    """Lay the lists over DB-IP, and write the data file and its summary."""
    [places_path] = folder.glob(DBIP_FILE.format(month="*"))
    day = (folder / DAY_FILE).read_text()
    networks = {source.name: len(blocks) for source, blocks in lists}
    networks["DB-IP"] = 0

    def counted_places() -> Iterator[Block]:
        for row in read_places(places_path):
            networks["DB-IP"] += 1
            yield row

    ranked = [
        (rank, (first, last, source.kind, source.provider, where))
        for rank, (source, blocks) in enumerate(lists)
        for first, last, where in blocks
    ]
    output.mkdir(parents=True, exist_ok=True)
    pieces = join_neighbours(add_places(cut_overlaps(ranked), counted_places()))
    count = write(pieces, day, output / DATA_FILE)
    if networks["DB-IP"] < DBIP_AT_LEAST:
        raise ValueError(f"DB-IP: {networks['DB-IP']} rows, at least {DBIP_AT_LEAST} expected")
    month = places_path.name.removeprefix("dbip-city-lite-").removesuffix(".csv.gz")
    summary = {"date": day, "dbip_month": month, "ranges": count, "networks": networks}
    text = json.dumps(summary, indent=2)
    (output / SUMMARY_FILE).write_text(text + "\n")
    logger.info(text)


async def build(folder: Path, output: Path) -> None:
    """Write whofrom.lmdb and sources.json from a download folder."""
    async with asyncio.TaskGroup() as tasks:
        readings = [(source, tasks.create_task(asyncio.to_thread(networks_of, source, folder))) for source in SOURCES]
    await asyncio.to_thread(assemble, [(source, reading.result()) for source, reading in readings], folder, output)


async def compare(before: Path, after: Path) -> None:
    """Refuse the new sources.json when a list lost most of its networks since the last release."""
    new = json.loads(after.read_text())["networks"]
    for name, count in json.loads(before.read_text())["networks"].items():
        if name in new and new[name] < count * KEPT_SHARE:  # a list that is gone was removed on purpose
            raise ValueError(f"{name}: {new[name]} networks, {count} in the last release")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the data file of whofrom.")
    commands = parser.add_subparsers(required=True)
    for command, names in ((download, ("folder",)), (build, ("folder", "output")), (compare, ("before", "after"))):
        subparser = commands.add_parser(command.__name__, help=(command.__doc__ or "").partition("\n")[0])
        for name in names:
            subparser.add_argument(name, type=Path)
        subparser.set_defaults(command=command)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    arguments = vars(parser.parse_args())
    asyncio.run(arguments.pop("command")(**arguments))


if __name__ == "__main__":
    main()
