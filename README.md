# whofrom

[![CI](https://github.com/dualeai/whofrom/actions/workflows/test.yml/badge.svg)](https://github.com/dualeai/whofrom/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/whofrom)](https://pypi.org/project/whofrom/)
[![Data](https://img.shields.io/github/release-date/dualeai/whofrom?label=data)](https://github.com/dualeai/whofrom/releases)
[![Python](https://img.shields.io/pypi/pyversions/whofrom)](https://pypi.org/project/whofrom/)
[![License](https://img.shields.io/pypi/l/whofrom)](https://opensource.org/licenses/Apache-2.0)

whofrom tells you where an IP address is and what is behind it: its city and country, whether it belongs to a VPN, a datacenter, an AI platform, a Tor exit or a privacy relay, and the provider's name when it is known. It answers from a file on your machine. You need no account and no API key, and the addresses that you look up never leave your process.

```python
from whofrom import lookup

# The first call downloads the data file from GitHub: 12 MB, and 35 MB on disk
answer = lookup("3.5.140.1")
print(answer.kind)  # datacenter
print(answer.provider)  # AWS
print(answer.country)  # KR

answer = lookup("172.224.226.1")
print(answer.kind)  # relay
print(answer.provider)  # iCloud Private Relay
print(answer.city)  # London

answer = lookup("129.104.30.4")
print(answer.kind)  # None
print(answer.city)  # Palaiseau
print(answer.country)  # FR
```

**Read an answer for what it is.** A place is a best guess, and never identifies a person or a household. No list of VPNs is complete: a kind of `None` means "in none of the lists", not "a home connection" ([What an answer means](#what-an-answer-means)).

Most places come from [IP Geolocation by DB-IP](https://db-ip.com). A web page that shows a place from whofrom must carry this link ([Credits](#credits)).

## Contents

- **Start:** [Install](#install) · [What an answer means](#what-an-answer-means)
- **Operate:** [Data file and offline use](#data-file-and-offline-use) · [Updates](#updates) · [Security and privacy](#security-and-privacy)
- **Reference:** [API reference](#api-reference) · [Configuration](#configuration)
- **Project:** [Credits](#credits) · [Contributing](#contributing) · [License](#license)

## Install

```bash
uv add whofrom       # or: pip install whofrom
```

- **Python:** 3.12, 3.13, 3.14, 3.15.
- **OS:** Linux or macOS, x64 or arm64. On Windows, use WSL2.
- **Disk:** about 40 MB free.

## What an answer means

`lookup()` returns a `Result`. When nothing at all is known about a public address, it returns `None`, so test the answer before you read it:

```python
from whofrom import lookup


def comes_from_a_vpn_or_a_datacenter(ip: str) -> bool:
    answer = lookup(ip)
    return answer is not None and answer.kind in ("vpn", "datacenter", "ai")
```

AI platforms work from datacenters, but an address gets one kind only: without `ai`, this test misses them.

An address can be in several lists, such as a VPN that rents its servers in a cloud. It gets the kind and the provider of one of them: `tor` first, then `ai`, `relay`, `vpn` and `datacenter`.

| `kind` | The address is | It does not prove |
|--------|----------------|-------------------|
| `datacenter` | In a range of a cloud or a hosting provider | That a bot is behind it: a company can send its staff's traffic through a cloud |
| `vpn` | In a range of a VPN provider | Which customer uses it, or that every VPN is found |
| `relay` | An exit of iCloud Private Relay, or of the relay that Fastly runs for privacy products and AI agents | Anything bad: people use a relay to hide their address. Nor that a person made the request: AI agents use the relay of Fastly |
| `ai` | In a range that an AI platform uses, for its agents, its crawlers or its other services | That an AI made the request: a person can take control of an agent's browser. Nor what sort of AI: crawlers and agents have the same kind |
| `tor` | A Tor exit seen by the Tor Project | |
| `private` | Not on the public internet: a private network, the machine itself, a reserved range | |
| `None` | In none of the lists | That it is a home connection: whofrom has no list of the proxies that go through homes. Nor that a person made the request: many AI agents have no public list of addresses, such as the computers of Grok Bot |

- **Provider.** `provider` is the name of the service: AWS, Azure, Cloudflare, DigitalOcean, Fastly, Fly.io, GitHub, Google, Google Cloud, Modal, Oracle Cloud, Railway, Render, Vercel, Vultr, Yandex Cloud, iCloud Private Relay, Mullvad or ProtonVPN. For the other datacenters and VPNs, it is `None`: whofrom knows their ranges, not their names.
- **Provider, when the kind is `ai`.** It is the platform, not its cloud: Amazon, Anthropic, Common Crawl (whose data trains AI models), Devin, Google, Grok Build (the former Cursor), LangSmith, Linkup, Meta, Mistral, OpenAI, Parallel, Perplexity or Reflection AI.
- **One name, two kinds.** Google is `ai` or `datacenter`, and Fastly is `relay` or `datacenter`: test `kind` and `provider` together.
- **Suppliers.** Where no list names the customer, the name is that of the supplier: an AI lab can work from the machines of another company.
- **Place.** `city` and `country` are where the address is most likely used. A [2026 study](https://arxiv.org/abs/2605.21937) measured the source of our places. On fixed networks, half of its answers were within 16 km of the truth. On mobile networks, half were within 207 km. Some errors reach hundreds of kilometres on any network. Some providers give only the country of a range: `city` is then `None`.
- **One address, many places.** Some services answer from one address all over the world. `1.1.1.1` gives Sydney.
- **Visitors behind your proxy.** Look up the visitor's address, not the address of your load balancer, which is often `private`.
- **IPv4 inside IPv6.** `::ffff:8.8.8.8`, which a server that listens on both protocols sees, gives the answer of `8.8.8.8`.

## Data file and offline use

The first `lookup()` of a public address, in each new version, downloads the data file from [GitHub Releases](https://github.com/dualeai/whofrom/releases), checks it, and unpacks it. That can take a minute, and the call waits. In a server, call `prefetch()` when the application starts, or while you build its image:

```dockerfile
FROM python:3.14-slim
COPY requirements.txt .
RUN pip install -r requirements.txt  # Pins whofrom: an upgrade then brings its new data
ENV WHOFROM_CACHE_DIR=/opt/whofrom
RUN python -c "import whofrom; whofrom.prefetch()"
ENV WHOFROM_OFFLINE=1
```

The image grows by about 35 MB. Set `WHOFROM_CACHE_DIR` in it: without it, the file goes to the home folder of the user who runs the build, and another user does not find it. Any user can read the file there, even on a read-only disk.

- **Where it goes.** One folder per version, in `~/.cache/whofrom` on Linux and `~/Library/Caches/whofrom` on macOS.
- **Old versions.** whofrom never deletes the file of an old version. Delete its folder when no process uses it.
- **Threads and processes.** Call `lookup()` from any thread. Call `prefetch()` before your application forks: a process that is forked during a download can hang. Processes that start together download the file once, and share most of its memory.
- **Async code.** `lookup()` is a plain function. Once the file is there, it reads it and never waits for the network.
- **Many machines behind one address.** Without a token, GitHub accepts 60 calls an hour from one address, and each download makes one. Set `GITHUB_TOKEN` to raise the limit.

`lookup()` keeps no answers: each call reads the file, which takes a few microseconds. If your application asks for the same addresses again and again, keep the answers yourself:

```python
from functools import lru_cache

from whofrom import lookup

cached_lookup = lru_cache(maxsize=10_000)(lookup)  # about 3 MB when it is full
```

The data does not change while a process runs, so an answer that you keep is the one that `lookup()` would give again.

## Updates

A new version comes out almost every day with the data of the day. The data is as old as the version that you installed, so upgrade to refresh it. Pin the version, and let a tool such as Dependabot or Renovate upgrade it for you: without a pin, a cached Docker layer keeps the old data.

The Tor, VPN, AI and cloud lists change from day to day. The places of DB-IP change once a month. `data_date()` gives the day of your data.

## Security and privacy

- **What leaves your machine.** For each new version, whofrom calls `api.github.com` and downloads one file from GitHub. It sends no address that you look up. When `GITHUB_TOKEN` is set, it goes to `api.github.com` only.
- **What is checked.** The download must match the SHA-256 that GitHub gives for it. `prefetch()` also reads the whole file on the disk, and refuses it when it is damaged.
- **Where files come from.** The package and the archive of the data file have a [provenance attestation](https://docs.github.com/en/actions/security-guides/using-artifact-attestations-to-establish-provenance-for-builds): check one with `gh attestation verify <file> --repo dualeai/whofrom`. Each release includes an SBOM (CycloneDX and SPDX) of the Python dependencies.

To report a vulnerability, follow the [security policy](https://github.com/dualeai/whofrom/blob/main/SECURITY.md).

## API reference

| Function | Returns | Raises |
|----------|---------|--------|
| `lookup(ip)` | `Result`, or `None` when nothing is known. `ip` is a `str`, an `IPv4Address` or an `IPv6Address` | `ValueError`: `ip` is not an IP address, such as `8.8.8.8:443`. The errors of `prefetch()`, but not for all damage: only `prefetch()` reads the whole data file |
| `prefetch()` | The `Path` of the data file, downloaded if this machine does not have it yet | `ConfigError`, `TransientError` |
| `data_date()` | The `date` on which the data was gathered | The same errors of `prefetch()` as `lookup()` |

A `Result` has four fields, each `None` when it is not known: `kind` (a `Kind`), `provider`, `city`, and `country` (the two letters of [ISO 3166-1](https://www.iso.org/iso-3166-country-codes.html), or `XK` for Kosovo). A `Kind` is also a string, so it equals `"vpn"`. A later version can bring a new kind, and give it addresses that had another kind.

Both errors are a `WhofromError`:

| Error | It means |
|-------|----------|
| `ConfigError` | The same call fails again until something changes: a setting, a folder, a damaged data file, or the installed version |
| `TransientError` | The same call can succeed later: the network, the limit of GitHub, or a version published a few minutes ago |

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `WHOFROM_CACHE_DIR` | OS cache folder | Folder that holds one folder per version |
| `WHOFROM_OFFLINE` | unset | `1`: never download. A missing data file raises `ConfigError` |
| `WHOFROM_LOG_LEVEL` | unset | Level of the `whofrom` logger (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Nothing shows until your application configures `logging` |
| `GITHUB_TOKEN` | unset | Sent to the GitHub API for the download (higher rate limit) |

## Credits

| Data | Source |
|------|--------|
| Places | [IP Geolocation by DB-IP](https://db-ip.com), City Lite, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). For a provider whose own list gives places, such as iCloud Private Relay or Vultr: the place in that list |
| Tor exits | [The Tor Project](https://check.torproject.org/torbulkexitlist) |
| ProtonVPN | [tn3w/ProtonVPN-IPs](https://github.com/tn3w/ProtonVPN-IPs), Apache-2.0 |
| The cloud browser of OpenAI | [hyperwatch/database](https://github.com/hyperwatch/database), Apache-2.0 |
| Other VPNs and datacenters | [X4BNet/lists_vpn](https://github.com/X4BNet/lists_vpn), MIT, with [IPtoASN](https://iptoasn.com), PDDL 1.0 |
| Yandex Cloud | [Its documentation](https://github.com/yandex-cloud/docs), CC BY 4.0, and the list of its CDN |
| Meta | [The list of Fastly](https://ip-geolocation.fastly.com/meta-masque) with Meta in its name |
| LangSmith | [Its documentation](https://github.com/langchain-ai/docs), MIT |
| Each other provider | The list that it publishes |

whofrom cuts and merges these lists. [THIRD_PARTY_NOTICES.md](https://github.com/dualeai/whofrom/blob/main/THIRD_PARTY_NOTICES.md) says what changes, and holds the licences.

- **Your web page shows a place from whofrom:** add `<a href='https://db-ip.com'>IP Geolocation by DB-IP</a>` to that page.
- **You pass the data file on:** pass the notices on with it.

## Contributing

A wrong place or a missing range is corrected by its source: [report a place to DB-IP](https://db-ip.com), and a range to the publisher of its list. whofrom takes the correction with the next file of that source.

To change the code, [open an issue](https://github.com/dualeai/whofrom/issues) first to discuss the change. Clone the [repository](https://github.com/dualeai/whofrom), then:

```bash
make install-sys       # Install shellcheck, with Homebrew
make install           # Set up the environment
make download build    # Fetch the lists of the day and build the data file, which the tests need
make test              # Run tests
make lint              # Format and lint
```

## License

The code is [Apache-2.0](https://opensource.org/licenses/Apache-2.0). The data keeps the licences of its sources ([Credits](#credits)).
