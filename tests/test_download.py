"""How the data file reaches the cache folder, from a stand-in for GitHub."""

import fcntl
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import suppress
from multiprocessing import get_context
from pathlib import Path

import pytest

import whofrom
from tests.github import API, ARCHIVE, LATEST, RELEASE, ROOT, SITE, GitHub, send_calls_to
from whofrom import ConfigError, TransientError, WhofromError, _download, lookup, prefetch


@pytest.fixture
def released(github: GitHub, cache: Path, monkeypatch: pytest.MonkeyPatch) -> GitHub:
    """An installed release: version 1.2.3, on GitHub with its data file."""
    monkeypatch.setattr(_download, "__version__", "1.2.3")
    return github


def test_the_first_call_downloads_and_the_next_ones_do_not(released: GitHub, cache: Path, made_up_file: Path) -> None:
    path = prefetch()
    assert path == cache / "v1.2.3" / "whofrom.lmdb"
    assert path.read_bytes() == made_up_file.read_bytes()
    assert released.asked == [RELEASE, ARCHIVE]
    assert prefetch() == path
    answer = lookup("8.8.8.8")
    assert answer
    assert answer.provider == "Google"
    assert released.asked == [RELEASE, ARCHIVE]
    assert {file.name for file in path.parent.iterdir()} == {"whofrom.lmdb", "whofrom.lmdb.lock"}


def test_lookup_downloads_when_nobody_called_prefetch(released: GitHub) -> None:
    answer = lookup("8.8.8.8")
    assert answer
    assert answer.provider == "Google"


def test_nothing_is_left_to_open_after_prefetch(released: GitHub) -> None:
    """So an application that forks then never copies the lock of an opening."""
    prefetch().unlink()
    released.requests.clear()
    answer = lookup("8.8.8.8")
    assert answer
    assert answer.provider == "Google"
    assert not released.requests


def test_every_user_can_read_the_file(released: GitHub) -> None:
    before = os.umask(0o022)  # what most systems give
    try:
        path = prefetch()
    finally:
        os.umask(before)
    assert path.stat().st_mode & 0o004
    assert path.parent.stat().st_mode & 0o005 == 0o005


def test_a_lookup_sends_nothing(released: GitHub) -> None:
    program = """
import sys
from whofrom import lookup, prefetch
prefetch()
seen = []
sys.addaudithook(lambda event, _: seen.append(event) if event.startswith("socket.") else None)
print(lookup("8.8.8.8").provider, lookup("1.1.1.1"), lookup("2a02:26f7::1").provider, seen)
"""
    ended = subprocess.run(released.program(program), cwd=ROOT, capture_output=True, text=True, check=True)
    assert ended.stdout.strip() == "Google None iCloud Private Relay []"


@pytest.mark.parametrize("value", ["0", ""])
def test_only_1_forbids_the_download(released: GitHub, value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHOFROM_OFFLINE", value)
    assert prefetch().is_file()


LOGGING = "logging.basicConfig(format='%(levelname)s %(message)s', stream=sys.stdout)"


@pytest.mark.parametrize(
    ("application", "level", "expected"),
    [
        (
            LOGGING,
            "info",  # any case
            [
                "INFO Downloading the data file",
                "WARNING Download failed",
                "INFO Downloading the data file",
                "INFO Data file ready",
            ],
        ),
        (LOGGING, "", ["WARNING Download failed"]),
        (LOGGING, "nonsense", ["WARNING Download failed"]),
        ("", "info", []),  # it does not configure logging
    ],
)
def test_the_logs_show_only_when_asked(
    released: GitHub, application: str, level: str, expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    released.archive_statuses = [503]
    program = f"import logging, sys\n{application}\n_download._RETRY_DELAY_SECONDS = 0\n_download.ensure_file()"
    monkeypatch.setenv("WHOFROM_LOG_LEVEL", level)
    ended = subprocess.run(released.program(program), cwd=ROOT, capture_output=True, text=True, check=True)
    assert ended.stdout.splitlines() == expected
    assert not ended.stderr


def test_a_new_version_never_reads_the_data_of_an_old_one(released: GitHub, cache: Path) -> None:
    old = cache / "v1.2.2" / "whofrom.lmdb"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    assert prefetch() == cache / "v1.2.3" / "whofrom.lmdb"
    assert old.read_bytes() == b"old"


def test_a_clone_of_the_repository_reads_the_latest_release(
    github: GitHub, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_download, "__version__", "0.0.0.dev0")
    prefetch()
    assert github.asked == [LATEST, ARCHIVE]


@pytest.mark.parametrize("fault", ["cut", "server error"])
def test_a_network_failure_is_tried_again(released: GitHub, fault: str, made_up_file: Path) -> None:
    if fault == "cut":
        released.cut_downloads = 2
    else:
        released.archive_statuses = [503, 502]
    assert prefetch().read_bytes() == made_up_file.read_bytes()
    assert released.asked.count(ARCHIVE) == 3


def test_a_machine_without_a_network_can_try_later(released: GitHub) -> None:
    send_calls_to(1)  # nobody listens there
    with pytest.raises(TransientError):
        prefetch()


def test_the_web_page_of_a_hotel_in_place_of_github_can_be_tried_later(released: GitHub) -> None:
    released.release_body = b"<!doctype html><title>Sign in</title>"
    with pytest.raises(TransientError):
        prefetch()


@pytest.mark.parametrize(("host", "patience"), [(API, "_METADATA_TIMEOUT_SECONDS"), (SITE, "_STALL_TIMEOUT_SECONDS")])
def test_a_host_that_stops_answering_is_given_up(
    released: GitHub, host: str, patience: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_download, patience, 0.1)
    given_up = threading.Event()
    released.before_answering[host] = given_up.wait
    try:
        with pytest.raises(TransientError):
            prefetch()
    finally:
        given_up.set()


@pytest.mark.parametrize("digest", ["sha256:" + "0" * 64, None])
def test_a_file_without_a_matching_digest_is_never_installed(released: GitHub, cache: Path, digest: str | None) -> None:
    released.assets = [{"name": "whofrom.lmdb.zst", "digest": digest}]
    with pytest.raises(TransientError):
        prefetch()
    assert {file.name for file in (cache / "v1.2.3").iterdir()} == {"whofrom.lmdb.lock"}
    released.assets = None  # the next call starts afresh
    assert prefetch().is_file()


def test_a_release_still_without_its_file_can_be_tried_later(released: GitHub) -> None:
    released.assets = [{"name": "sources.json", "digest": "sha256:" + "0" * 64}]
    with pytest.raises(TransientError, match="not published yet"):
        prefetch()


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
    with pytest.raises(WhofromError, match=message) as refused:  # the README: it catches both
        prefetch()
    assert type(refused.value) is error


def test_the_token_goes_to_the_api_of_github_and_nowhere_else(
    released: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret\n")  # as a file gives it
    released.release_statuses = [301]
    released.moved_to = "https://api.github.com/repositories/1/releases/tags/v1.2.3"  # as for a renamed repository
    prefetch()
    assert released.requests == [(RELEASE, "Bearer secret"), (released.moved_to, None), (ARCHIVE, None)]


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
    # A limit on the size of a file stops the unpacking as a full disk does
    program = """
import resource
from whofrom import ConfigError, prefetch
resource.setrlimit(resource.RLIMIT_FSIZE, (8192, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
try:
    prefetch()
except ConfigError as error:
    print(error)
"""
    ended = subprocess.run(released.program(program), cwd=ROOT, capture_output=True, text=True, check=True)
    assert "WHOFROM_CACHE_DIR" in ended.stdout
    assert ARCHIVE in released.asked
    assert {file.name for file in (cache / "v1.2.3").iterdir()} == {"whofrom.lmdb.lock"}


def test_what_a_killed_process_left_behind_changes_nothing(released: GitHub, cache: Path, made_up_file: Path) -> None:
    folder = cache / "v1.2.3"
    folder.mkdir(parents=True)
    for name in ("whofrom.lmdb.lock", "whofrom.lmdb.part"):
        (folder / name).write_bytes(b"left behind" * 1_000_000)
    assert prefetch().read_bytes() == made_up_file.read_bytes()
    assert {file.name for file in folder.iterdir()} == {"whofrom.lmdb", "whofrom.lmdb.lock"}


def test_a_process_that_comes_during_the_download_waits_for_its_file(released: GitHub) -> None:
    program = released.program("print('ready', flush=True)\nprint(_download.ensure_file().is_file())")
    others: list[subprocess.Popen[str]] = []

    def start_another() -> None:
        del released.before_answering[SITE]
        others.append(subprocess.Popen(program, cwd=ROOT, stdout=subprocess.PIPE, text=True))
        assert others[0].stdout
        others[0].stdout.readline()
        with suppress(subprocess.TimeoutExpired):
            others[0].wait(0.5)  # it must wait for this process, so this wait runs out

    released.before_answering[SITE] = start_another
    prefetch()
    assert others[0].communicate(timeout=50)[0] == "True\n"
    assert released.asked == [RELEASE, ARCHIVE]


@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_a_process_forked_during_the_download_does_not_keep_the_lock(released: GitHub, cache: Path) -> None:
    fork = get_context("fork")
    end = fork.Event()
    child = fork.Process(target=end.wait)
    released.before_answering[SITE] = child.start  # another thread of this process, while the download waits
    try:
        prefetch()
        assert child.is_alive()
        with (cache / "v1.2.3" / "whofrom.lmdb.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # an error where another process would wait
    finally:
        end.set()
        child.join()


def test_windows_is_refused_with_the_way_out() -> None:
    program = "import sys; sys.platform = 'win32'; import whofrom"
    ended = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False)
    assert ended.returncode != 0
    assert "WSL2" in ended.stderr
    assert whofrom.ConfigError.__name__ in ended.stderr
