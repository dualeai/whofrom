"""The data file of the day, asked through `lookup`. It must be there, with its lists: `make download build`.

What to expect comes from outside our code: addresses that everyone knows, and the text of each publisher's
file, split into words. Our own readers would agree with their own mistakes.
"""

import csv
import gzip
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from contextlib import suppress
from ipaddress import IPv4Address, IPv6Address, ip_network
from itertools import islice
from pathlib import Path

import pytest

from tests.conftest import installed
from whofrom import Kind, lookup
from whofrom._download import FILE

ROOT = Path(__file__).parent.parent
LISTS = ROOT / "downloads"
DATA_FILE = ROOT / "build" / FILE

ORDER = [Kind.TOR, Kind.AI, Kind.RELAY, Kind.VPN, Kind.DATACENTER]
"""The README: an address that several lists hold gets the first of these kinds."""


@pytest.fixture(scope="module", autouse=True)
def cache(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The cache folder of a machine that has the data file of the day."""
    folder = tmp_path_factory.mktemp("installed") / "cache"
    with installed(DATA_FILE, folder):
        yield folder


def read(name: str) -> str:
    raw = (LISTS / name).read_bytes()
    return (gzip.decompress(raw) if name.endswith(".gz") else raw).decode()


def check(kind: Kind, provider: str | None, addresses: Iterable[str | IPv4Address | IPv6Address]) -> None:
    """Check the answers for addresses that a list of this kind holds. Another list can hold them too."""
    found: set[tuple[Kind | None, str | None]] = set()
    for ip in addresses:
        answer = lookup(ip)
        assert answer, ip
        assert answer.kind in ORDER[: ORDER.index(kind) + 1], ip
        # When the list names its provider, the answer has a name: this one, or that of the other list
        assert provider is None or answer.kind != kind or answer.provider, ip
        found.add((answer.kind, answer.provider))
    assert (kind, provider) in found


@pytest.mark.parametrize(
    ("ip", "provider"),
    [
        ("8.8.8.8", "Google"),  # its public DNS
        ("2001:4860:4860::8888", "Google"),
        ("2606:4700:4700::1111", "Cloudflare"),  # its public DNS
        ("185.199.108.153", "GitHub"),  # GitHub Pages
        ("168.63.129.16", "Azure"),  # the address that Azure gives to its own services in each virtual network
    ],
)
def test_a_well_known_address_has_its_provider(ip: str, provider: str) -> None:
    answer = lookup(ip)
    assert answer
    assert (answer.kind, answer.provider) == (Kind.DATACENTER, provider)


@pytest.mark.parametrize(
    ("ip", "country"),
    [
        ("129.104.30.4", "FR"),  # École polytechnique
        ("128.112.128.15", "US"),  # Princeton University
        ("130.60.184.1", "CH"),  # University of Zurich
        ("133.11.0.1", "JP"),  # University of Tokyo
        ("193.0.6.139", "NL"),  # RIPE NCC
    ],
)
def test_an_institution_that_runs_its_own_network_is_in_its_country(ip: str, country: str) -> None:
    answer = lookup(ip)
    assert answer
    assert (answer.kind, answer.country) == (None, country)


@pytest.mark.parametrize(
    ("name", "kind", "provider"),
    [
        ("tor.txt", Kind.TOR, None),
        ("amazon-amazonbot.json", Kind.AI, "Amazon"),
        ("amazon-searchbot.json", Kind.AI, "Amazon"),
        ("amazon-user.json", Kind.AI, "Amazon"),
        ("anthropic-sail.toml", Kind.AI, "Anthropic"),
        ("openai-chatgpt-agents.json", Kind.AI, "OpenAI"),
        ("openai-chatgpt-user.json", Kind.AI, "OpenAI"),
        ("openai-gptbot.json", Kind.AI, "OpenAI"),
        ("openai-searchbot.json", Kind.AI, "OpenAI"),
        ("openai-adsbot.json", Kind.AI, "OpenAI"),
        ("openai-browser.md", Kind.AI, "OpenAI"),
        ("anthropic-ip-addresses.md", Kind.AI, "Anthropic"),
        ("google-agent.json", Kind.AI, "Google"),
        ("grok-build-cloud.json", Kind.AI, "Grok Build"),
        ("grok-build-hosted.json", Kind.AI, "Grok Build"),
        ("common-crawl.json", Kind.AI, "Common Crawl"),
        ("langsmith.json", Kind.AI, "LangSmith"),
        ("linkup-bot.txt", Kind.AI, "Linkup"),
        ("linkup-user.txt", Kind.AI, "Linkup"),
        ("mistral-index.json", Kind.AI, "Mistral"),
        ("mistral-user.json", Kind.AI, "Mistral"),
        ("parallel.json", Kind.AI, "Parallel"),
        ("perplexity-bot.json", Kind.AI, "Perplexity"),
        ("perplexity-user.json", Kind.AI, "Perplexity"),
        ("reflection.json", Kind.AI, "Reflection AI"),
        ("fastly-meta.csv", Kind.AI, "Meta"),
        ("fastly-relay.csv", Kind.RELAY, "Fastly"),
        ("icloud-private-relay.csv", Kind.RELAY, "iCloud Private Relay"),
        ("x4bnet-vpn-manual.txt", Kind.VPN, None),
        ("x4bnet-vpn-pia.txt", Kind.VPN, None),
        ("x4bnet-vpn-protonvpn.txt", Kind.VPN, None),
        ("fly.csv", Kind.DATACENTER, "Fly.io"),
        ("modal.csv", Kind.DATACENTER, "Modal"),
        ("railway.csv", Kind.DATACENTER, "Railway"),
        ("render.csv", Kind.DATACENTER, "Render"),
        ("vercel.csv", Kind.DATACENTER, "Vercel"),
        ("aws.json", Kind.DATACENTER, "AWS"),
        ("azure.json", Kind.DATACENTER, "Azure"),
        ("cloudflare-v4.txt", Kind.DATACENTER, "Cloudflare"),
        ("cloudflare-v6.txt", Kind.DATACENTER, "Cloudflare"),
        ("digitalocean.csv", Kind.DATACENTER, "DigitalOcean"),
        ("fastly.json", Kind.DATACENTER, "Fastly"),
        ("github.json", Kind.DATACENTER, "GitHub"),
        ("google.json", Kind.DATACENTER, "Google"),
        ("google-cloud.json", Kind.DATACENTER, "Google Cloud"),
        ("oracle-cloud.json", Kind.DATACENTER, "Oracle Cloud"),
        ("vultr.json", Kind.DATACENTER, "Vultr"),
        ("yandex-cloud-baremetal.md", Kind.DATACENTER, "Yandex Cloud"),
        ("yandex-cloud-cdn.json", Kind.DATACENTER, "Yandex Cloud"),
        ("yandex-cloud-ipv4.md", Kind.DATACENTER, "Yandex Cloud"),
        ("yandex-cloud-ipv6.md", Kind.DATACENTER, "Yandex Cloud"),
    ],
)
def test_what_a_publisher_lists_is_found(name: str, kind: Kind, provider: str | None) -> None:
    # Any word that can be an address, with or without a "/", but not the ":" of JSON
    words = [word for word in re.split(r"[^\w.:/]+", read(name)) if "." in word or ":" in word[1:]]
    addresses: list[IPv4Address | IPv6Address] = []
    for word in words[:: len(words) // 2_000 + 1]:
        with suppress(ValueError):  # a link, a date
            network = ip_network(word, strict=False)
            addresses += [network[0], network[-1]]
    check(kind, provider, addresses)


@pytest.mark.parametrize(
    ("name", "address", "kind", "provider"),
    [
        ("devin.md", r"^\* (\S+)/\d+$", Kind.AI, "Devin"),  # not its addresses without a "/"
        ("mullvad.json", r'"ipv4_addr_in": ?"([^"]+)"', Kind.VPN, "Mullvad"),
    ],
)
def test_each_server_that_a_publisher_lists_is_found(name: str, address: str, kind: Kind, provider: str | None) -> None:
    check(kind, provider, re.findall(address, read(name), re.MULTILINE))


def test_each_exit_of_protonvpn_is_found() -> None:
    servers = json.loads(read("protonvpn.json"))["LogicalServers"]
    # Secure Core goes out through a second server, in another country, whose address the list does not give
    exits = [each["ExitIP"] for one in servers if one["EntryCountry"] == one["ExitCountry"] for each in one["Servers"]]
    check(Kind.VPN, "ProtonVPN", exits)


@pytest.mark.parametrize(
    ("number", "kind"),
    [
        (9009, Kind.VPN),  # M247, which hosts the servers of NordVPN
        (16276, Kind.DATACENTER),  # OVH
    ],
)
def test_the_addresses_of_a_network_that_x4bnet_names_are_found(number: int, kind: Kind) -> None:
    rows = re.findall(rf"^(\S+)\t(\S+)\t{number}\t", read("ip2asn-v4.tsv.gz") + read("ip2asn-v6.tsv.gz"), re.MULTILINE)
    check(kind, None, (ip for ends in rows for ip in ends))


@pytest.mark.parametrize(
    ("name", "provider"),
    [
        ("fastly-meta.csv", "Meta"),
        ("fastly-relay.csv", "Fastly"),
        ("icloud-private-relay.csv", "iCloud Private Relay"),
    ],
)
def test_an_address_is_where_its_publisher_says(name: str, provider: str) -> None:
    lines = [line for line in read(name).splitlines() if not line.startswith("#")]
    compared = 0
    for network, country, _, city, *_ in csv.reader(lines[:: len(lines) // 2_000 + 1]):
        answer = lookup(ip_network(network)[0])
        assert answer
        if answer.provider == provider:  # else another list holds it too
            assert (answer.country, answer.city) == (country, city.strip() or None), network
            compared += 1
    assert compared


def test_an_address_in_no_list_is_where_dbip_says() -> None:
    [path] = LISTS.glob("dbip-city-lite-*.csv.gz")
    compared = 0
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        for first, last, _, country, _, city, *_ in csv.reader(islice(file, None, None, 1_000)):
            for ip in (first, last):
                answer = lookup(ip)
                assert answer or country == "ZZ", ip  # how DB-IP writes that it does not know
                if answer and answer.kind is None:
                    assert answer.country == country, ip
                    # DB-IP adds the district of some cities: "Navi Mumbai (Gavate Wadi)"
                    assert city.startswith(answer.city or ""), ip
                    assert bool(answer.city) == bool(city), ip
                    compared += 1
    assert compared > 5_000


def test_the_examples_of_the_readme(cache: Path) -> None:
    """Each `print(...)  # value` prints that value, except the cities, which move from month to month."""
    blocks = re.findall(r"```python\n(.*?)```", (ROOT / "README.md").read_text(encoding="utf-8"), re.DOTALL)
    checked = 0
    for block in blocks:
        program = [sys.executable, "-c", block]
        environment = {"WHOFROM_CACHE_DIR": str(cache), "WHOFROM_OFFLINE": "1"}
        ended = subprocess.run(program, env=environment, capture_output=True, text=True, check=False)
        assert ended.returncode == 0, ended.stderr
        promised = re.findall(r"^print\((.*?)\) +# ([^:\n]+)", block, re.MULTILINE)
        for (expression, value), printed in zip(promised, ended.stdout.splitlines(), strict=True):
            if "city" not in expression:
                assert printed == value.strip(), expression
                checked += 1
    assert checked
