"""A small made-up data file, and a machine that has it or that must download it."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from ipaddress import ip_address
from pathlib import Path

import pytest

import whofrom
from tests.github import GitHub, github_on_this_machine
from whofrom import Kind, Result, _download, _lookup
from whofrom._database import write
from whofrom._download import FILE

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

AWS = Result(kind=Kind.DATACENTER, provider="AWS", city="Seoul", country="KR")
GOOGLE = Result(kind=Kind.DATACENTER, provider="Google", city=None, country="US")
PARIS = Result(kind=None, provider=None, city="Paris", country="FR")
RELAY = Result(kind=Kind.RELAY, provider="iCloud Private Relay", city="London", country="GB")
TOR = Result(kind=Kind.TOR, provider=None, city="Zürich", country="CH")
VPN = Result(kind=Kind.VPN, provider=None, city=None, country=None)
ZURICH = Result(kind=None, provider=None, city="Zürich", country="CH")
RANGES = {
    "0.0.0.0": None,
    "3.5.140.0": AWS,
    "3.5.144.0": None,
    "5.1.0.0": PARIS,
    "5.1.1.0": VPN,
    "5.1.2.0": None,
    "8.8.8.0": GOOGLE,
    "8.8.9.0": None,
    "9.9.9.0": ZURICH,
    "9.9.9.9": TOR,
    "9.9.9.10": ZURICH,
    "9.9.10.0": None,
    "2a02:26f7::": RELAY,
    "2a02:26f7:1::": None,
}
"""The first address of each range of the made-up data file."""


@pytest.fixture(scope="session")
def made_up_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("made-up") / FILE
    write(path, date(2026, 11, 5), [(int(ip_address(first)), answer) for first, answer in RANGES.items()])
    return path


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty cache folder, and a process that has not opened a data file yet."""
    folder = tmp_path / "cache"
    monkeypatch.setenv("WHOFROM_CACHE_DIR", str(folder))
    monkeypatch.delenv("WHOFROM_OFFLINE", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(_lookup, "_database", None)
    return folder


@contextmanager
def installed(data_file: Path, cache: Path) -> Iterator[None]:
    """A process that has not opened anything yet, on a machine whose cache holds this data file. No network."""
    folder = cache / f"v{whofrom.__version__}"
    folder.mkdir(parents=True)
    (folder / FILE).symlink_to(data_file)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("WHOFROM_CACHE_DIR", str(cache))
        patch.setenv("WHOFROM_OFFLINE", "1")
        patch.setattr(_lookup, "_database", None)
        yield


@pytest.fixture
def data(tmp_path: Path, made_up_file: Path) -> Iterator[None]:
    """`lookup` answers from the made-up data file."""
    with installed(made_up_file, tmp_path / "cache"):
        yield


@pytest.fixture
def github(made_up_file: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    """GitHub offers the made-up data file."""
    monkeypatch.setattr(_download, "_RETRY_DELAY_SECONDS", 0)
    with github_on_this_machine(zstd.compress(made_up_file.read_bytes())) as stand_in:
        yield stand_in
