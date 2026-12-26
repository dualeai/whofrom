"""The data file of the installed version: downloaded from its GitHub release once, then read from disk."""

import fcntl
import hashlib
import json
import logging
import shutil
import sys
import time
from http import HTTPStatus
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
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

_METADATA_TIMEOUT_SECONDS = 15
_STALL_TIMEOUT_SECONDS = 30
"""A download has no total limit: only a stall ends it."""
_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 1.0
"""Multiplied by the number of attempts so far."""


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
            finally:  # closing is not enough: a process forked during the download holds the same lock
                fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError as error:
        raise ConfigError(
            f"Cannot keep the data file in {folder}: {error}. It needs about 300 MB. "
            "WHOFROM_CACHE_DIR chooses another folder."
        ) from error
    return path


def _install(path: Path) -> None:
    """Download and unpack under another name, then put the whole file in place at once."""
    tag, digest = _published_archive()
    archive = _download(f"{_RELEASES}/{tag}/{ARCHIVE}", digest)
    unpacked = path.with_name(f"{FILE}.part")
    try:
        with ZstdFile(BytesIO(archive)) as source, unpacked.open("wb") as target:
            shutil.copyfileobj(source, target)
        unpacked.replace(path)
        logger.info("Data file ready", extra={"path": str(path)})
    finally:
        unpacked.unlink(missing_ok=True)


def _published_archive() -> tuple[str, str]:
    """The release tag of this version, and the digest that GitHub computed for its archive."""
    # A clone of the repository (".dev") has no release of its own: it takes the latest data, once. Delete its
    # v0.0.0.dev0 folder to refresh the data, or when the format of the file changes.
    wanted = "latest" if ".dev" in __version__ else f"tags/v{__version__}"
    request = Request(f"{_RELEASES_API}/{wanted}", headers={"Accept": "application/vnd.github+json"})  # noqa: S310 - constant https address
    if token := github_token():
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request, timeout=_METADATA_TIMEOUT_SECONDS) as response:  # noqa: S310 - constant https address
            release = json.load(response)
        tag: str = release["tag_name"]
        digests: dict[str, str] = {asset["name"]: asset["digest"] for asset in release["assets"]}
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
    if ARCHIVE not in digests:
        raise TransientError(f"The data file of whofrom {tag} is not published yet: try again in a few minutes.")
    return tag, digests[ARCHIVE]


def _download(url: str, digest: str) -> bytes:
    """The archive, asked again after a network failure or a wrong digest."""
    failure = ""
    for attempt in range(1, _ATTEMPTS + 1):
        logger.info("Downloading the data file", extra={"url": url, "attempt": attempt})
        try:
            with urlopen(url, timeout=_STALL_TIMEOUT_SECONDS) as response:  # noqa: S310 - constant https address
                archive: bytes = response.read()
            if f"sha256:{hashlib.sha256(archive).hexdigest()}" == digest:
                return archive
            failure = f"it does not match the SHA-256 that GitHub gives for it: {digest}"
        except (OSError, HTTPException) as error:
            failure = repr(error)
        logger.warning("Download failed", extra={"url": url, "attempt": attempt, "failure": failure})
        if attempt < _ATTEMPTS:
            time.sleep(_RETRY_DELAY_SECONDS * attempt)
    raise TransientError(f"Could not download {url}: {failure}")
