"""A small made-up data file, and a machine that has it or that must download it."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from build_database import cut_overlaps, network_range, write

import whofrom
from tests.github import GitHub, github_on_this_machine
from whofrom import _download, _lookup

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

LISTS = [
    network_range("3.5.140.0/22", "datacenter\tAWS\tKRSeoul"),
    network_range("5.1.1.0/24", "vpn\t\t"),
    network_range("8.8.8.0/24", "datacenter\tGoogle\tUS"),
    network_range("9.9.9.9/32", "tor\t\t"),
    network_range("2a02:26f7::/48", "relay\tiCloud Private Relay\tGBLondon"),
]
PLACES = [
    network_range("3.5.140.0/24", "USAshburn"),
    network_range("5.1.0.0/24", "FRParis"),
    network_range("9.9.9.0/24", "CHZürich"),
]


@pytest.fixture(scope="session")
def made_up_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("made-up") / "whofrom.lmdb"
    write(path, "2026-11-05", cut_overlaps([LISTS]), cut_overlaps([PLACES]))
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
