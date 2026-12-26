"""How the data file reaches the cache folder, from a stand-in for GitHub."""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import whofrom
from tests.conftest import GitHub
from whofrom import ConfigError, TransientError, _download, lookup, prefetch

ARCHIVE = "whofrom.lmdb.zst"


@pytest.fixture
def released(github: GitHub, cache: Path, monkeypatch: pytest.MonkeyPatch) -> GitHub:
    """An installed release: version 1.2.3, on GitHub with its data file."""
    monkeypatch.setattr(_download, "__version__", "1.2.3")
    return github


def test_the_first_call_downloads_and_the_next_ones_do_not(released: GitHub, cache: Path, made_up_file: Path) -> None:
    path = prefetch()
    assert path == cache / "v1.2.3" / "whofrom.lmdb"
    assert path.read_bytes() == made_up_file.read_bytes()
    assert [request.path for request in released.requests] == ["/api/tags/v1.2.3", f"/download/v1.2.3/{ARCHIVE}"]
    assert prefetch() == path
    answer = lookup("8.8.8.8")
    assert answer
    assert answer.provider == "Google"
    assert len(released.requests) == 2
    assert {file.name for file in path.parent.iterdir()} == {"whofrom.lmdb", "whofrom.lmdb.lock"}


def test_lookup_downloads_when_nobody_called_prefetch(released: GitHub) -> None:
    answer = lookup("8.8.8.8")
    assert answer
    assert answer.provider == "Google"


def test_a_new_version_never_reads_the_data_of_an_old_one(released: GitHub, cache: Path) -> None:
    old = cache / "v1.2.2" / "whofrom.lmdb"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    assert prefetch() == cache / "v1.2.3" / "whofrom.lmdb"


def test_a_clone_of_the_repository_reads_the_latest_release(
    github: GitHub, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_download, "__version__", "0.0.0.dev0")
    prefetch()
    assert [request.path for request in github.requests] == ["/api/latest", f"/download/v1.2.3/{ARCHIVE}"]


@pytest.mark.parametrize("fault", ["cut", "server error"])
def test_a_network_failure_is_tried_again(released: GitHub, fault: str, made_up_file: Path) -> None:
    if fault == "cut":
        released.cut_downloads = 2
    else:
        released.archive_statuses = [503, 502]
    assert prefetch().read_bytes() == made_up_file.read_bytes()
    assert len(released.asked("/download/")) == 3


def test_a_file_that_does_not_match_the_digest_is_never_installed(released: GitHub, cache: Path) -> None:
    released.digest = "sha256:" + "0" * 64
    with pytest.raises(TransientError, match="SHA-256"):
        prefetch()
    assert {file.name for file in (cache / "v1.2.3").iterdir()} == {"whofrom.lmdb.lock"}
    released.digest = None  # the next call starts afresh
    assert prefetch().is_file()


@pytest.mark.parametrize(
    ("assets", "message"),
    [
        ([{"name": "sources.json"}], "not published yet"),
        ([{"name": ARCHIVE}], "SHA-256"),
        ([{"name": ARCHIVE, "digest": None}], "SHA-256"),
        ([{"name": ARCHIVE, "digest": "md5:0"}], "SHA-256"),
    ],
)
def test_a_release_without_a_checkable_file_can_be_tried_later(
    released: GitHub, assets: list[dict[str, object]], message: str
) -> None:
    released.assets = assets
    with pytest.raises(TransientError, match=message):
        prefetch()
    assert not released.asked("/download/")


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (401, ConfigError, "GITHUB_TOKEN"),
        (404, ConfigError, "no release of whofrom 1.2.3"),
        (403, TransientError, "GITHUB_TOKEN"),
        (429, TransientError, "GITHUB_TOKEN"),
        (500, TransientError, "1.2.3"),
    ],
)
def test_a_refusal_of_github_says_what_to_do(
    released: GitHub, status: int, error: type[Exception], message: str
) -> None:
    released.release_statuses = [status]
    with pytest.raises(error, match=message):
        prefetch()


def test_the_token_goes_to_the_api_of_github_and_nowhere_else(
    released: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret\n")  # as a file gives it
    released.release_statuses = [301]
    released.moved_to = f"{released.url}/api/moved"
    prefetch()
    assert [(request.path, request.authorization) for request in released.requests] == [
        ("/api/tags/v1.2.3", "Bearer secret"),
        ("/api/moved", None),
        (f"/download/v1.2.3/{ARCHIVE}", None),
    ]


def test_offline_says_which_file_is_missing(released: GitHub, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHOFROM_OFFLINE", "1")
    with pytest.raises(ConfigError, match=str(cache / "v1.2.3" / "whofrom.lmdb")):
        lookup("8.8.8.8")
    assert not released.requests


@pytest.fixture
def read_only(tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / "read-only"
    (folder / "v1.2.3").mkdir(parents=True)
    yield folder
    for path in (folder, folder / "v1.2.3"):
        path.chmod(0o755)


def test_a_read_only_folder_that_has_the_file_works(
    released: GitHub, read_only: Path, made_up_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = read_only / "v1.2.3" / "whofrom.lmdb"
    path.write_bytes(made_up_file.read_bytes())
    path.chmod(0o444)
    (read_only / "v1.2.3").chmod(0o555)
    monkeypatch.setenv("WHOFROM_CACHE_DIR", str(read_only))
    answer = lookup("8.8.8.8")
    assert answer
    assert answer.provider == "Google"
    assert not released.requests


@pytest.mark.parametrize("mode", [0o555, 0o000])
def test_a_folder_that_cannot_hold_the_file_says_which_setting_to_change(
    released: GitHub, read_only: Path, mode: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    (read_only / "v1.2.3").chmod(mode)
    monkeypatch.setenv("WHOFROM_CACHE_DIR", str(read_only))
    with pytest.raises(ConfigError, match="WHOFROM_CACHE_DIR"):
        prefetch()


def test_a_disk_that_fills_up_leaves_nothing_behind(released: GitHub, cache: Path) -> None:
    # A limit on the size of a file stops the unpacking as a full disk does: the archive passes, the data file does not
    program = f"""
import resource
from whofrom import ConfigError, _download, prefetch
_download._RELEASES_API, _download._RELEASES = {released.url + "/api"!r}, {released.url + "/download"!r}
_download.__version__ = "1.2.3"
resource.setrlimit(resource.RLIMIT_FSIZE, (8192, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
try:
    prefetch()
except ConfigError as error:
    print(error)
"""
    ended = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=True)
    assert "WHOFROM_CACHE_DIR" in ended.stdout
    assert released.asked("/download/")
    assert {file.name for file in (cache / "v1.2.3").iterdir()} == {"whofrom.lmdb.lock"}


def test_what_a_killed_process_left_behind_changes_nothing(released: GitHub, cache: Path, made_up_file: Path) -> None:
    folder = cache / "v1.2.3"
    folder.mkdir(parents=True)
    for name in ("whofrom.lmdb.lock", "whofrom.lmdb.part", f"{ARCHIVE}.part"):
        (folder / name).write_bytes(b"left behind" * 1_000_000)
    assert prefetch().read_bytes() == made_up_file.read_bytes()
    assert {file.name for file in folder.iterdir()} == {"whofrom.lmdb", "whofrom.lmdb.lock"}


def test_threads_that_start_together_download_once(released: GitHub) -> None:
    with ThreadPoolExecutor(8) as pool:
        assert len(set(pool.map(lambda _: prefetch(), range(8)))) == 1
    assert len(released.asked("/download/")) == 1


def test_processes_that_start_together_download_once(released: GitHub, cache: Path) -> None:
    program = f"""
from whofrom import _download, lookup
_download._RELEASES_API, _download._RELEASES = {released.url + "/api"!r}, {released.url + "/download"!r}
_download.__version__ = "1.2.3"
print(lookup("8.8.8.8").provider)
"""
    children = [subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True) for _ in range(6)]
    assert [child.communicate(timeout=50)[0].strip() for child in children] == ["Google"] * 6
    assert len(released.asked("/download/")) == 1


@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_a_process_forked_during_the_download_waits_for_its_end(
    released: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, go_on = threading.Event(), threading.Event()
    chunks = _download._chunks

    def slow_chunks(url: str) -> Iterator[bytes]:
        started.set()
        go_on.wait()
        yield from chunks(url)

    monkeypatch.setattr(_download, "_chunks", slow_chunks)
    downloading = threading.Thread(target=prefetch)
    downloading.start()
    started.wait()
    child = os.fork()
    if child == 0:
        status = 1
        try:
            status = 0 if prefetch().is_file() else 2
        finally:
            os._exit(status)
    go_on.set()
    downloading.join()
    deadline = time.monotonic() + 20
    while (ended := os.waitpid(child, os.WNOHANG))[0] == 0:
        if time.monotonic() > deadline:
            os.kill(child, 9)
            os.waitpid(child, 0)
            pytest.fail("the forked process waits for ever")
        time.sleep(0.01)
    assert os.waitstatus_to_exitcode(ended[1]) == 0


def test_windows_is_refused_with_the_way_out() -> None:
    program = "import sys; sys.platform = 'win32'; import whofrom"
    ended = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False)
    assert ended.returncode != 0
    assert "WSL2" in ended.stderr
    assert whofrom.ConfigError.__name__ in ended.stderr
