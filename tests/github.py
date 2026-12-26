"""A stand-in for GitHub: the test host cannot run the real one.

The library keeps its own addresses. Each https call it makes comes here instead, with the host it was for.
"""

import hashlib
import json
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener, install_opener

from whofrom import _download

API = "api.github.com"
SITE = "github.com"

# https://docs.github.com/en/rest/releases/releases#get-a-release-by-tag-name
RELEASE = "https://api.github.com/repos/dualeai/whofrom/releases/tags/v1.2.3"
LATEST = "https://api.github.com/repos/dualeai/whofrom/releases/latest"
ARCHIVE = "https://github.com/dualeai/whofrom/releases/download/v1.2.3/whofrom.bin.zst"
"""The only place, with FILE of whofrom._download, that writes the name: users download it from there."""


def send_calls_to(port: int) -> None:
    """From now on, each https call of this process goes to that port of this machine."""

    class ToThisMachine(HTTPSHandler):
        def https_open(self, req: Request) -> HTTPResponse:
            req.host = f"127.0.0.1:{port}"  # the Host header, already written, keeps the real one
            return self.do_open(HTTPConnection, req)

    install_opener(build_opener(ProxyHandler({}), ToThisMachine))


@dataclass
class GitHub:
    """What GitHub answers. By default, version 1.2.3 is published with its data file."""

    port: int
    archive: bytes
    assets: list[dict[str, object]] | None = None
    """None: the archive, with its digest."""
    release_body: bytes | None = None
    """An answer that does not come from GitHub."""
    release_statuses: list[int] = field(default_factory=list)
    """Answers to the next calls of the API. Then it answers 200."""
    archive_statuses: list[int] = field(default_factory=list)
    cut_downloads: int = 0
    """How many downloads stop half way."""
    moved_to: str | None = None
    before_answering: dict[str, Callable[[], object]] = field(default_factory=dict)
    """What a host does between a call and its answer."""
    requests: list[tuple[str, str | None]] = field(default_factory=list)
    """The address and the credentials of each call."""

    @property
    def asked(self) -> list[str]:
        return [url for url, _ in self.requests]

    def program(self, body: str) -> list[str]:
        """The command of another process, with version 1.2.3 installed, whose calls come here too."""
        start = f"from tests.github import send_calls_to\nfrom whofrom import _download\nsend_calls_to({self.port})\n"
        return [sys.executable, "-c", f"{start}_download.__version__ = '1.2.3'\n{body}"]


ROOT = Path(__file__).parent.parent
"""Where a program must start, to find this file."""


@contextmanager
def github_on_this_machine(archive: bytes) -> Iterator[GitHub]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            host = self.headers["Host"]
            github.requests.append((f"https://{host}{self.path}", self.headers.get("Authorization")))
            location = None
            if host == API:
                status = github.release_statuses.pop(0) if github.release_statuses else 200
                digest = "sha256:" + hashlib.sha256(github.archive).hexdigest()
                assets = github.assets or [{"name": _download.ARCHIVE, "digest": digest}]
                body = github.release_body or json.dumps({"tag_name": "v1.2.3", "assets": assets}).encode()
                location = github.moved_to if status == 301 else None
            else:
                status = github.archive_statuses.pop(0) if github.archive_statuses else 200
                body = github.archive
            if host in github.before_answering:
                github.before_answering[host]()
            with suppress(ConnectionError):  # the caller gave up
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if host == SITE and github.cut_downloads:
                    github.cut_downloads -= 1
                    body = body[: len(body) // 2]
                self.wfile.write(body)

        def log_message(self, *arguments: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    github = GitHub(server.server_port, archive)
    thread = Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    send_calls_to(github.port)
    try:
        yield github
    finally:
        install_opener(None)  # back to the standard one
        server.shutdown()
        thread.join()
        server.server_close()
