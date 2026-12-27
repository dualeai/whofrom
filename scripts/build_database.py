"""Build the data file of whofrom from public lists.

- `download <folder>` fetches the lists of the day.
- `build <folder> <output>` writes whofrom.bin and sources.json, which counts what each list held.

A list that cannot be fetched or read, or that holds far less than usual, stops the release: the last one
then stays the latest. So does a data file that does not give back what was written.

Two questions, two tables. What is behind an address comes from the first list of SOURCES that holds it.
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
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from heapq import merge
from http import HTTPStatus
from importlib.resources import files
from ipaddress import ip_network
from itertools import groupby, zip_longest
from operator import itemgetter
from pathlib import Path
from socket import AF_INET, AF_INET6, inet_pton

import aiohttp
from babel.core import get_global
from tenacity import before_sleep_log, retry, retry_if_exception_type, stop_after_attempt, wait_random_exponential

from whofrom._database import Database, Kind, Result, Row, joined, write
from whofrom._download import FILE

type Range = tuple[int, int, Result | None]
"""First address, last address, and what is known of them: a reader gives the place alone, or None."""

logger = logging.getLogger(__name__)

# =============================================================================
# Constants
# =============================================================================

# --- What we download, beside SOURCES ---

IPTOASN = {
    "ip2asn-v4.tsv.gz": "https://iptoasn.com/data/ip2asn-v4.tsv.gz",
    "ip2asn-v6.tsv.gz": "https://iptoasn.com/data/ip2asn-v6.tsv.gz",
}
"""The addresses of each AS, for the lists that choose AS numbers."""
DBIP_URL = "https://download.db-ip.com/free/"
DBIP_FILE = "dbip-city-lite-{month}.csv.gz"
DAY_FILE = "date.txt"
"""The day of the download, in UTC."""

# --- How we download ---

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ip-list-reader)"}
"""Some of these servers refuse the name of an HTTP library."""
TIMEOUT = aiohttp.ClientTimeout(total=600, sock_connect=30, sock_read=60)
ATTEMPTS = 4
AZURE_FILE = "azure.json"
"""Its address is a page, whose link to the file changes each week."""
AZURE_LINK = re.compile(r"https://download\.microsoft\.com/download/[\w/-]+/ServiceTags_Public_\d+\.json")
GITHUB_FILE = "github.json"
"""Without a token, GitHub answers 60 times an hour to all the machines behind an address."""

# --- What we write ---

SUMMARY_FILE = "sources.json"
SAMPLE = 1_000
"""The build also asks `Database.find` for one row in so many."""

# --- What we read ---

NETWORK = re.compile(r"[0-9a-fA-F]+[.:][0-9a-fA-F.:]*/\d+")
"""A network in any text, such as "3.5.140.0/22"."""
PLACES_AT_LEAST = 3_300_000
"""About half of the usual number of places, neighbours joined. Each list has its own number, in SOURCES."""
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
    """Much faster than `ip_address`, for the millions of rows of DB-IP."""
    return int.from_bytes(inet_pton(AF_INET6 if ":" in address else AF_INET, address))


def is_public(address: str) -> bool:
    """Whether `lookup` can ask for an address. The numbers of the first IPv6 addresses are also those of IPv4."""
    return ":" not in address or number(address) >> 125 == 1


def address_range(first: str, last: str, known: Result | None) -> Range:
    """The range between two addresses. All lists come through here, so none can speak for IPv4 by mistake."""
    if not is_public(first):
        raise ValueError(f"{first} is not in 2000::/3, the only public part of IPv6")
    return number(first), number(last), known


def network_range(network: str, known: Result | None) -> Range:
    """The range of a network such as "3.4.12.4/30". An address alone is a network of one."""
    parsed = ip_network(network, strict=False)
    return address_range(str(parsed.network_address), str(parsed.broadcast_address), known)


def country_code(text: str) -> str:
    """The ISO code of a country, or "" for what is not one, such as "None" or "ZZ"."""
    code = text.upper()
    successors = COUNTRY_ALIASES.get(code, [code])
    return successors[0] if len(successors) == 1 and successors[0] in COUNTRIES else ""


def place(country: str, city: str) -> Result | None:
    """A place alone, or None without a country."""
    code = country_code(country)
    name = " ".join(city.partition(" (")[0].split())  # DB-IP adds the district: "Navi Mumbai (Gavate Wadi)"
    return Result(kind=None, provider=None, city=name or None, country=code) if code else None


def read_networks(path: Path) -> Iterator[Range]:
    """Every network that the file writes, whatever its format."""
    for network in NETWORK.findall(path.read_text(encoding="utf-8")):
        yield network_range(network, None)


def read_lines(path: Path) -> Iterator[Range]:
    """One network or address a line. A comment starts with #."""
    for line in path.read_text(encoding="utf-8").splitlines():
        if network := line.partition("#")[0].strip():
            yield network_range(network, None)


def read_geofeed(path: Path) -> Iterator[Range]:
    """RFC 8805: network, country, region, city. A line can stop early, and a comment starts with #."""
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.reader(line for line in file if not line.startswith("#")):
            network, country, _, city, *_ = [*row, "", "", ""]
            yield network_range(network, place(country, city))


def read_quoted(path: Path) -> Iterator[Range]:
    """Every network or address between quotes. Anthropic and Amazon write an address alone, without its "/32"."""
    for network in re.findall(r'"([\da-fA-F.:/]+)"', path.read_text(encoding="utf-8")):
        yield network_range(network, None)


def read_vultr(path: Path) -> Iterator[Range]:
    for entry in json.loads(path.read_bytes())["subnets"]:
        yield network_range(entry["ip_prefix"], place(entry["alpha2code"], entry["city"]))


def around(servers: Iterable[tuple[str, Result | None]]) -> Iterator[Range]:
    """The /24 around each VPN server: its customers reach websites from other addresses of that /24.

    A /24 with servers in two places gets no place here, so DB-IP places each part of it.
    """
    places: defaultdict[str, set[Result | None]] = defaultdict(set)
    for address, where in servers:
        places[address.rpartition(".")[0]].add(where)
    for start, found in places.items():
        yield network_range(f"{start}.0/24", found.pop() if len(found) == 1 else None)


def read_mullvad(path: Path) -> Iterator[Range]:
    relays = json.loads(path.read_bytes())
    return around((relay["ipv4_addr_in"], place(relay["country_code"], relay["city_name"])) for relay in relays)


def read_protonvpn(path: Path) -> Iterator[Range]:
    return around(
        (server["EntryIP"], place(logical["ExitCountry"], logical["City"]))
        for logical in json.loads(path.read_bytes())["LogicalServers"]
        if logical["EntryCountry"] == logical["ExitCountry"]  # else the address is only the first of two hops
        for server in logical["Servers"]
    )


def read_asn(path: Path) -> Iterator[Range]:
    """The addresses, given by IPtoASN, of the AS numbers (whole companies) that X4BNet chooses.

    We do not take the lists that X4BNet builds from this choice: they carry a share-alike licence.
    """
    # "-AS12360" is an AS that X4BNet leaves out
    chosen = set(re.findall(r"^AS(\d+)\b", path.read_text(encoding="utf-8"), re.MULTILINE))
    for table in IPTOASN:
        with gzip.open(path.with_name(table), "rt", encoding="utf-8") as file:
            for first, last, asn, _ in (row.split("\t", 3) for row in file):
                if asn in chosen:
                    yield address_range(first, last, None)


# =============================================================================
# The lists
# =============================================================================


@dataclass(frozen=True, slots=True)
class Source:
    """A list of networks, and what it says of them."""

    file: str
    """Its name in the download folder."""
    url: str
    kind: Kind
    provider: str
    read: Callable[[Path], Iterable[Range]]
    at_least: int
    """About half of the usual number of networks, or of the fewest that a short list ever held: with fewer, it is
    not the list that we know."""


SOURCES = (
    Source("tor.txt", "https://check.torproject.org/torbulkexitlist", Kind.TOR, "", read_lines, 600),
    Source(
        "openai-chatgpt-agents.json", "https://openai.com/chatgpt-agents.json", Kind.AI, "OpenAI", read_networks, 1_700
    ),
    Source("openai-chatgpt-user.json", "https://openai.com/chatgpt-user.json", Kind.AI, "OpenAI", read_networks, 180),
    Source("openai-gptbot.json", "https://openai.com/gptbot.json", Kind.AI, "OpenAI", read_networks, 9),
    Source("openai-searchbot.json", "https://openai.com/searchbot.json", Kind.AI, "OpenAI", read_networks, 17),
    Source("openai-adsbot.json", "https://openai.com/adsbot.json", Kind.AI, "OpenAI", read_networks, 1),
    Source(
        "openai-browser.md",
        "https://raw.githubusercontent.com/hyperwatch/database/main/robots/chatgpt-agent.md",
        Kind.AI,
        "OpenAI",
        read_networks,
        1,
    ),
    Source("anthropic-sail.toml", "https://claude.com/.well-known/sail", Kind.AI, "Anthropic", read_quoted, 5),
    # The whole page: it also holds the addresses where Anthropic answers, and old ones
    Source(
        "anthropic-ip-addresses.md",
        "https://platform.claude.com/docs/en/api/ip-addresses.md",
        Kind.AI,
        "Anthropic",
        read_networks,
        4,
    ),
    # Its addresses without a "/" are not read
    Source("devin.md", "https://docs.devin.ai/admin/common-issues.md", Kind.AI, "Devin", read_networks, 1),
    Source(
        "google-agent.json",
        "https://developers.google.com/static/crawling/ipranges/user-triggered-agents.json",
        Kind.AI,
        "Google",
        read_networks,
        9,
    ),
    Source(
        "grok-build-cloud.json",
        "https://docs.grok.com/build/agents-window/ips.json",
        Kind.AI,
        "Grok Build",
        read_networks,
        200,
    ),
    Source(
        "grok-build-hosted.json",
        "https://docs.grok.com/build/agents-window/agent-sdk/egress-ips.json",
        Kind.AI,
        "Grok Build",
        read_networks,
        25,
    ),
    Source(
        "amazon-amazonbot.json",
        "https://amzndevresources.com/amazonbot/amazonbot-ip-addresses.json",
        Kind.AI,
        "Amazon",
        read_quoted,
        260,
    ),
    Source(
        "amazon-searchbot.json",
        "https://amzndevresources.com/amazonbot/searchbot-ip-addresses.json",
        Kind.AI,
        "Amazon",
        read_quoted,
        250,
    ),
    Source(
        "amazon-user.json",
        "https://amzndevresources.com/amazonbot/amznuser-ip-addresses.json",
        Kind.AI,
        "Amazon",
        read_quoted,
        500,
    ),
    Source("common-crawl.json", "https://index.commoncrawl.org/ccbot.json", Kind.AI, "Common Crawl", read_networks, 2),
    Source(
        "langsmith.json",
        "https://docs.langchain.com/langsmith/egress-ip-addresses.json",
        Kind.AI,
        "LangSmith",
        read_networks,
        45,
    ),
    Source("linkup-bot.txt", "https://www.linkup.so/linkupbot-ips.txt", Kind.AI, "Linkup", read_networks, 1),
    Source("linkup-user.txt", "https://www.linkup.so/linkup-user-ips.txt", Kind.AI, "Linkup", read_networks, 1),
    Source("mistral-index.json", "https://mistral.ai/mistralai-index-ips.json", Kind.AI, "Mistral", read_networks, 1),
    Source("mistral-user.json", "https://mistral.ai/mistralai-user-ips.json", Kind.AI, "Mistral", read_networks, 2),
    Source("parallel.json", "https://docs.parallel.ai/resources/shapbot.json", Kind.AI, "Parallel", read_networks, 5),
    Source(
        "perplexity-bot.json", "https://www.perplexity.ai/perplexitybot.json", Kind.AI, "Perplexity", read_networks, 4
    ),
    Source(
        "perplexity-user.json",
        "https://www.perplexity.ai/perplexity-user.json",
        Kind.AI,
        "Perplexity",
        read_networks,
        2,
    ),
    Source("reflection.json", "https://reflection.ai/bot/ips.json", Kind.AI, "Reflection AI", read_networks, 1),
    Source("fastly-meta.csv", "https://ip-geolocation.fastly.com/meta-masque", Kind.AI, "Meta", read_geofeed, 1_800),
    Source(
        "icloud-private-relay.csv",
        "https://mask-api.icloud.com/egress-ip-ranges.csv",
        Kind.RELAY,
        "iCloud Private Relay",
        read_geofeed,
        140_000,
    ),
    Source(
        "fastly-relay.csv", "https://ip-geolocation.fastly.com/agent-relay", Kind.RELAY, "Fastly", read_geofeed, 3_700
    ),
    Source("mullvad.json", "https://api.mullvad.net/www/relays/all/", Kind.VPN, "Mullvad", read_mullvad, 130),
    Source(
        "protonvpn.json",
        "https://raw.githubusercontent.com/tn3w/ProtonVPN-IPs/master/protonvpn_logicals.json",
        Kind.VPN,
        "ProtonVPN",
        read_protonvpn,
        150,
    ),
    Source(
        "x4bnet-vpn-asn.txt",
        "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ASN.txt",
        Kind.VPN,
        "",
        read_asn,
        2_900,
    ),
    Source(
        "x4bnet-vpn-manual.txt",
        "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ips/Manual.txt",
        Kind.VPN,
        "",
        read_lines,
        1,
    ),
    Source(
        "x4bnet-vpn-pia.txt",
        "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ips/pia.txt",
        Kind.VPN,
        "",
        read_lines,
        800,
    ),
    Source(
        "x4bnet-vpn-protonvpn.txt",
        "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/vpn/ips/protonvpn.txt",
        Kind.VPN,
        "",
        read_lines,
        1_300,
    ),
    # Before AWS, whose list holds some addresses of Fly.io
    Source("fly.csv", "https://geofeed.flyio.net/geofeed.csv", Kind.DATACENTER, "Fly.io", read_geofeed, 90),
    Source("modal.csv", "https://geofeed.modal.com/geofeed.csv", Kind.DATACENTER, "Modal", read_geofeed, 120),
    Source("railway.csv", "https://geofeed.railway.com", Kind.DATACENTER, "Railway", read_geofeed, 8),
    Source("render.csv", "https://render.com/geofeed.csv", Kind.DATACENTER, "Render", read_geofeed, 10),
    Source("vercel.csv", "https://ip-ranges.vercel-infra.com/geofeed.csv", Kind.DATACENTER, "Vercel", read_geofeed, 45),
    Source("aws.json", "https://ip-ranges.amazonaws.com/ip-ranges.json", Kind.DATACENTER, "AWS", read_networks, 9_000),
    Source(
        "azure.json",
        "https://www.microsoft.com/en-us/download/details.aspx?id=56519",
        Kind.DATACENTER,
        "Azure",
        read_networks,
        50_000,
    ),
    # Before Google, whose list holds it too
    Source(
        "google-cloud.json",
        "https://www.gstatic.com/ipranges/cloud.json",
        Kind.DATACENTER,
        "Google Cloud",
        read_networks,
        580,
    ),
    Source("google.json", "https://www.gstatic.com/ipranges/goog.json", Kind.DATACENTER, "Google", read_networks, 70),
    Source(
        "oracle-cloud.json",
        "https://docs.oracle.com/iaas/tools/public_ip_ranges.json",
        Kind.DATACENTER,
        "Oracle Cloud",
        read_networks,
        700,
    ),
    Source("fastly.json", "https://api.fastly.com/public-ip-list", Kind.DATACENTER, "Fastly", read_networks, 12),
    Source("cloudflare-v4.txt", "https://www.cloudflare.com/ips-v4", Kind.DATACENTER, "Cloudflare", read_networks, 7),
    Source("cloudflare-v6.txt", "https://www.cloudflare.com/ips-v6", Kind.DATACENTER, "Cloudflare", read_networks, 3),
    Source(
        "yandex-cloud-ipv4.md",
        "https://raw.githubusercontent.com/yandex-cloud/docs/master/en/_includes/public-ip/ru/vpc-ipv4.md",
        Kind.DATACENTER,
        "Yandex Cloud",
        read_networks,
        17,
    ),
    Source(
        "yandex-cloud-ipv6.md",
        "https://raw.githubusercontent.com/yandex-cloud/docs/master/en/_includes/public-ip/ru/vpc-ipv6.md",
        Kind.DATACENTER,
        "Yandex Cloud",
        read_networks,
        1,
    ),
    Source(
        "yandex-cloud-baremetal.md",
        "https://raw.githubusercontent.com/yandex-cloud/docs/master/en/_includes/public-ip/ru/baremetal.md",
        Kind.DATACENTER,
        "Yandex Cloud",
        read_networks,
        4,
    ),
    Source(
        "yandex-cloud-cdn.json",
        "https://tech.cdn.yandex.net/prefixes/yc.json",
        Kind.DATACENTER,
        "Yandex Cloud",
        read_networks,
        60,
    ),
    Source(
        "digitalocean.csv",
        "https://digitalocean.com/geo/google.csv",
        Kind.DATACENTER,
        "DigitalOcean",
        read_geofeed,
        600,
    ),
    Source("vultr.json", "https://geofeed.constant.com/?json", Kind.DATACENTER, "Vultr", read_vultr, 250),
    Source("github.json", "https://api.github.com/meta", Kind.DATACENTER, "GitHub", read_networks, 4_100),
    Source(
        "x4bnet-datacenter-asn.txt",
        "https://raw.githubusercontent.com/X4BNet/lists_vpn/main/input/datacenter/ASN.txt",
        Kind.DATACENTER,
        "",
        read_asn,
        30_000,
    ),
)
"""The first list that holds an address says what is behind it.

README promises the order of the kinds: Tor, AI, relay, VPN, datacenter. Within a kind, X4BNet comes last: it
names no provider.
"""


def networks_of(source: Source, folder: Path) -> list[Range]:
    """What a list says of each network, or an error when it does not look like the list that we know."""
    behind = Result(kind=source.kind, provider=source.provider or None, city=None, country=None)
    networks = [(first, last, combined(behind, where)) for first, last, where in source.read(folder / source.file)]
    if len(networks) < source.at_least:
        raise ValueError(f"{source.file}: {len(networks)} networks, at least {source.at_least} expected")
    return networks


def read_places(path: Path) -> Iterator[Row]:
    """The rows of DB-IP, in order. They leave no gap: an unknown range has a row too, without a country.

    A place outside 2000::/3 is left out: `lookup` never asks for one.
    """
    after = 0  # a row starts there: the numbers of IPv6 start again at 0
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        for first, last, _, country, _, city, *_ in csv.reader(file):
            yield after, place(country, city) if is_public(first) else None
            after = number(last) + 1
    yield after, None


# =============================================================================
# One answer for each address
# =============================================================================


def cut_overlaps(lists: list[list[Range]]) -> Iterator[Row]:
    """One answer for each address: the first list that holds it wins, then the narrowest range of that list."""
    bounds = sorted({0}.union(*({first, last + 1} for ranges in lists for first, last, _ in ranges)))
    answers: list[Result | None] = [None] * len(bounds)
    # From one bound to the next, every address has the same answer: the winner writes last
    for ranges in reversed(lists):
        for first, last, answer in sorted(ranges, key=lambda each: each[0] - each[1]):
            start, end = bisect_left(bounds, first), bisect_left(bounds, last + 1)
            answers[start:end] = [answer] * (end - start)
    return zip(bounds, answers, strict=True)


def combined(who: Result | None, where: Result | None) -> Result | None:
    """What a list says, with the place of the second one when the list gives none."""
    if not who or not where:
        return who or where
    return who if who.country else replace(who, city=where.city, country=where.country)


def merged(lists: Iterable[Row], places: Iterable[Row]) -> Iterator[Row]:
    """One answer from both tables, at each address where one of them changes."""
    now: list[Result | None] = [None, None]
    both = merge(((first, 0, answer) for first, answer in lists), ((first, 1, answer) for first, answer in places))
    for first, news in groupby(both, itemgetter(0)):
        for _, table, answer in news:
            now[table] = answer
        yield first, combined(*now)


def check(path: Path, rows: Iterable[Row]) -> int:
    """Compare the data file with the rows that it was made from. Returns how many it has, neighbours joined.

    `Database.rows` gives all of them, and `Database.find` a sample, on each side of a change.
    """
    database = Database(path)
    database.verify()
    count, before = 0, None
    for found, expected in zip_longest(database.rows(), joined(rows)):
        if found is None or found != expected:
            raise ValueError(f"after {count:,} right rows, the data file says {found}, not {expected}")
        first, answer = found
        if count % SAMPLE == 0:
            for asked, right in ((first, answer), (first - 1, before)):
                if asked >= 0 and database.find(asked) != right:
                    raise ValueError(f"the search does not find {right} at {asked}")
        count, before = count + 1, answer
    return count


# =============================================================================
# Commands
# =============================================================================


@retry(
    retry=retry_if_exception_type((aiohttp.ClientError, TimeoutError)),
    stop=stop_after_attempt(ATTEMPTS),
    wait=wait_random_exponential(multiplier=10),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
async def fetch(session: aiohttp.ClientSession, url: str, token: str | None) -> bytes:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with session.get(url, headers=headers) as response:
        response.raise_for_status()
        return await response.read()


async def fetch_list(session: aiohttp.ClientSession, name: str, url: str) -> tuple[str, bytes]:
    token = os.environ.get("GITHUB_TOKEN") if name == GITHUB_FILE else None
    body = await fetch(session, url, token)
    if name != AZURE_FILE:
        return name, body
    link = AZURE_LINK.search(body.decode())
    if not link:
        raise ValueError(f"{url} has no link to the list of Azure")
    return name, await fetch(session, link[0], None)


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
    async with aiohttp.ClientSession(headers=HEADERS, timeout=TIMEOUT) as session, asyncio.TaskGroup() as tasks:
        urls = {source.file: source.url for source in SOURCES} | IPTOASN
        fetching = [tasks.create_task(fetch_list(session, name, url)) for name, url in urls.items()]
        fetching.append(tasks.create_task(fetch_places(session, today)))
    for name, body in (task.result() for task in fetching):
        (folder / name).write_bytes(body)
        logger.info("%s: %s bytes", name, f"{len(body):,}")
    (folder / DAY_FILE).write_text(today.isoformat())


def build(folder: Path, output: Path) -> None:
    """Write whofrom.bin and sources.json from a download folder."""
    lists = [networks_of(source, folder) for source in SOURCES]
    [places_path] = folder.glob(DBIP_FILE.format(month="*"))
    places = sum(1 for _ in joined(read_places(places_path)))
    if places < PLACES_AT_LEAST:
        raise ValueError(f"DB-IP: {places} places, at least {PLACES_AT_LEAST} expected")
    day = date.fromisoformat((folder / DAY_FILE).read_text())
    output.mkdir(parents=True, exist_ok=True)
    write(output / FILE, day, merged(cut_overlaps(lists), read_places(places_path)))
    rows = check(output / FILE, merged(cut_overlaps(lists), read_places(places_path)))
    logger.info("%s: its %s rows are those that were written", FILE, f"{rows:,}")
    month = places_path.name.removeprefix("dbip-city-lite-").removesuffix(".csv.gz")
    networks = {source.file: len(networks) for source, networks in zip(SOURCES, lists, strict=True)}
    counts = {"date": day.isoformat(), "dbip_month": month, "networks": networks, "places": places}
    summary = json.dumps(counts, indent=2)
    (output / SUMMARY_FILE).write_text(summary + "\n")
    logger.info(summary)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the data file of whofrom.")
    commands = parser.add_subparsers(dest="command", required=True)
    fetching = commands.add_parser("download", help="Fetch the lists of the day into a new folder.")
    building = commands.add_parser("build", help="Write whofrom.bin and sources.json from that folder.")
    for command in (fetching, building):
        command.add_argument("folder", type=Path)
    building.add_argument("output", type=Path)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if arguments.command == "download":
        asyncio.run(download(arguments.folder))
    else:
        build(arguments.folder, arguments.output)


if __name__ == "__main__":
    main()
