"""A small made-up data file, and a machine that has it or that must download it."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from ipaddress import ip_network
from pathlib import Path

import build_database
import pytest

import whofrom
from tests.github import GitHub, github_on_this_machine
from whofrom import Kind, _download, _lookup

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

DATE = "2026-11-05"
"""The day on which the made-up data was gathered."""


def piece(network: str, kind: Kind | None, provider: str, place: str) -> build_database.Piece:
    block = ip_network(network)
    return int(block[0]), int(block[-1]), kind, provider, place


PIECES = [
    piece("3.5.140.0/22", Kind.DATACENTER, "AWS", "KRSeoul"),
    piece("5.1.0.0/24", None, "", "FRParis"),
    piece("5.1.1.0/24", Kind.VPN, "", ""),
    piece("8.8.8.0/24", Kind.DATACENTER, "Google", "US"),
    piece("9.9.9.9/32", Kind.TOR, "", "CHZürich"),
    piece("2a02:26f7::/48", Kind.RELAY, "iCloud Private Relay", "GBLondon"),
]


@pytest.fixture(scope="session")
def made_up_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("made-up") / "whofrom.lmdb"
    build_database.write(iter(PIECES), DATE, path)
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
    (folder / "whofrom.lmdb").symlink_to(data_file)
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
