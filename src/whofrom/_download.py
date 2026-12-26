"""The data file of the installed version: downloaded from its GitHub release once, then read from disk."""

import fcntl
import hashlib
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import Iterator
from http import HTTPStatus
from http.client import HTTPException
from pathlib import Path
from typing import cast
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if sys.version_info >= (3, 14):
    from compression.zstd import ZstdFile
else:
    from backports.zstd import ZstdFile

from whofrom._settings import cache_dir, github_token, is_offline
from whofrom._version import __version__
from whofrom.exceptions import ConfigError, TransientError

logger = logging.getLogger(__name__)

FILE = "whofrom.lmdb"
ARCHIVE = f"{FILE}.zst"

_RELEASES_API = "https://api.github.com/repos/dualeai/whofrom/releases"
_RELEASES = "https://github.com/dualeai/whofrom/releases/download"

_CHUNK = 1024 * 1024
_METADATA_TIMEOUT_SECONDS = 15
_STALL_TIMEOUT_SECONDS = 30
"""A download has no total limit: only a stall ends it."""
_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 1.0
"""Doubled after each attempt."""


def ensure_file() -> Path:
    """The data file of this version, downloaded if this machine does not have it yet.

    The folder always carries the version: a new version never reads the data of an old one.
    """
    folder = cache_dir() / f"v{__version__}"
    path = folder / FILE
    try:
        if path.is_file():  # before the lock, so that a read-only folder works
            return path
        if is_offline():
            raise ConfigError(
                f"WHOFROM_OFFLINE=1 forbids the download and {path} does not exist. "
                "Call whofrom.prefetch() once without it, with the same WHOFROM_CACHE_DIR and the same version."
            )
        folder.mkdir(parents=True, exist_ok=True)
        # One download at a time, across threads and processes. The lock file stays: deleting it would let
        # a process lock the deleted file while another locks the new one.
        with (folder / f"{FILE}.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if not path.is_file():
                    _install(path)
            finally:
                # Closing is not enough: a process forked during the download holds a copy of the open file,
                # and the lock with it, so it would wait for itself
                fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError as error:
        raise ConfigError(
            f"Cannot keep the data file in {folder}: {error}. It needs about 500 MB. "
            "WHOFROM_CACHE_DIR chooses another folder."
        ) from error
    return path


def _install(path: Path) -> None:
    """Download, check and unpack under other names, then put the whole file in place at once."""
    archive = path.with_name(f"{ARCHIVE}.part")
    unpacked = path.with_name(f"{FILE}.part")
    try:
        tag, digest = _published_archive()
        _download(f"{_RELEASES}/{tag}/{ARCHIVE}", archive, digest)
        with ZstdFile(archive) as source, unpacked.open("wb") as target:
            shutil.copyfileobj(source, target, _CHUNK)
            target.flush()
            # A file cut short by a power failure would crash each process that reads it
            os.fsync(target.fileno())
        unpacked.replace(path)
        logger.info("Data file ready", extra={"path": str(path)})
    finally:
        archive.unlink(missing_ok=True)
        unpacked.unlink(missing_ok=True)


def _published_archive() -> tuple[str, str]:
    """The release tag of this version, and the digest that GitHub computed for its archive."""
    # A version that no release carries, such as a clone of the repository, reads the latest data
    wanted = "latest" if ".dev" in __version__ else f"tags/v{__version__}"
    request = Request(f"{_RELEASES_API}/{wanted}", headers={"Accept": "application/vnd.github+json"})  # noqa: S310 - constant https address
    if token := github_token():
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request, timeout=_METADATA_TIMEOUT_SECONDS) as response:  # noqa: S310 - constant https address
            release = cast("dict[str, object]", json.load(response))
        tag = cast("str", release["tag_name"])
        assets = {
            cast("str", asset["name"]): asset.get("digest")
            for asset in cast("list[dict[str, object]]", release["assets"])
        }
    except HTTPError as error:
        if error.code == HTTPStatus.NOT_FOUND:
            raise ConfigError(f"GitHub has no release of whofrom {__version__}: install another version.") from error
        if error.code == HTTPStatus.UNAUTHORIZED:
            raise ConfigError("GitHub refuses the token in GITHUB_TOKEN: replace it or unset it.") from error
        if error.code in (HTTPStatus.FORBIDDEN, HTTPStatus.TOO_MANY_REQUESTS):
            raise TransientError(
                "GitHub refused the call: without a token, it allows a few calls an hour per address. "
                f"Set GITHUB_TOKEN, or try again later ({error})."
            ) from error
        raise TransientError(f"GitHub did not describe the release of whofrom {__version__}: {error}") from error
    except (OSError, HTTPException, ValueError, KeyError) as error:
        raise TransientError(f"GitHub did not describe the release of whofrom {__version__}: {error!r}") from error
    if ARCHIVE not in assets:
        raise TransientError(f"The data file of whofrom {tag} is not published yet: try again in a few minutes.")
    digest = assets[ARCHIVE]
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise TransientError(f"GitHub gives no SHA-256 for the data file of whofrom {tag}: try again later.")
    return tag, digest.removeprefix("sha256:")


def _download(url: str, target: Path, digest: str) -> None:
    """Download into `target`, and try again after a network failure or a wrong digest."""
    for attempt in range(1, _ATTEMPTS + 1):
        logger.info("Downloading the data file", extra={"url": url, "attempt": attempt})
        try:
            sha256 = hashlib.sha256()
            with target.open("wb") as file:
                for chunk in _chunks(url):
                    sha256.update(chunk)
                    file.write(chunk)
            if sha256.hexdigest() != digest:
                raise TransientError(f"{url} does not match the SHA-256 that GitHub gives for it: {digest}")
        except TransientError:
            if attempt == _ATTEMPTS:
                raise
            logger.warning("Download failed, trying again", extra={"url": url, "attempt": attempt}, exc_info=True)
            time.sleep(_RETRY_DELAY_SECONDS * 2 ** (attempt - 1))
        else:
            return


def _chunks(url: str) -> Iterator[bytes]:
    """The body of a response. Only a network failure becomes a TransientError, never a full disk."""
    try:
        with urlopen(url, timeout=_STALL_TIMEOUT_SECONDS) as response:  # noqa: S310 - constant https address
            while chunk := response.read(_CHUNK):
                yield chunk
    except (OSError, HTTPException) as error:
        raise TransientError(f"Could not download {url}: {error!r}") from error
