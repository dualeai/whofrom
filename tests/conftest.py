"""A small made-up data file, and a stand-in for GitHub's release pages."""

import hashlib
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_network
from pathlib import Path
from threading import Thread

import build_database
import pytest

import whofrom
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


@pytest.fixture
def data(cache: Path, made_up_file: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The made-up data file, already in the cache folder. The network is refused."""
    monkeypatch.setenv("WHOFROM_OFFLINE", "1")
    path = cache / f"v{whofrom.__version__}" / "whofrom.lmdb"
    path.parent.mkdir(parents=True)
    path.write_bytes(made_up_file.read_bytes())
    return path


@dataclass
class Request:
    path: str
    authorization: str | None


@dataclass
class GitHub:
    """GitHub's release API and its download pages, on this machine: the test host cannot run the real ones."""

    url: str
    archive: bytes
    tag: str = "v1.2.3"
    digest: str | None = None
    assets: list[dict[str, object]] | None = None
    release_statuses: list[int] = field(default_factory=list)
    """Answers to the next calls of the API. Then it answers 200."""
    archive_statuses: list[int] = field(default_factory=list)
    cut_downloads: int = 0
    """How many downloads stop half way."""
    moved_to: str | None = None
    requests: list[Request] = field(default_factory=list)

    def asked(self, word: str) -> list[Request]:
        return [request for request in self.requests if word in request.path]


@pytest.fixture
def github(made_up_file: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            pages.requests.append(Request(self.path, self.headers.get("Authorization")))
            if self.path.startswith("/api/"):
                status = pages.release_statuses.pop(0) if pages.release_statuses else 200
                assets = pages.assets
                if assets is None:
                    digest = pages.digest or "sha256:" + hashlib.sha256(pages.archive).hexdigest()
                    assets = [{"name": "sources.json"}, {"name": "whofrom.lmdb.zst", "digest": digest}]
                body = json.dumps({"tag_name": pages.tag, "assets": assets}).encode()
                location = pages.moved_to if status == 301 else None
            else:
                status = pages.archive_statuses.pop(0) if pages.archive_statuses else 200
                body, location = pages.archive, None
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.path.startswith("/download/") and pages.cut_downloads:
                pages.cut_downloads -= 1
                body = body[: len(body) // 2]
            self.wfile.write(body)

        def log_message(self, *arguments: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    pages = GitHub(f"http://127.0.0.1:{server.server_port}", zstd.compress(made_up_file.read_bytes()))
    monkeypatch.setattr(_download, "_RELEASES_API", f"{pages.url}/api")
    monkeypatch.setattr(_download, "_RELEASES", f"{pages.url}/download")
    monkeypatch.setattr(_download, "_RETRY_DELAY_SECONDS", 0)
    thread = Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    try:
        yield pages
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
