"""The limits of the data file, what the reader refuses, and what threads and forks do.

test_ranges.py asks for the answers themselves.
"""

import mmap
import os
import random
import signal
import sys
import sysconfig
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.conftest import installed
from tests.test_ranges import DAY, IPV6, cities, city
from whofrom import ConfigError, lookup, prefetch
from whofrom._database import HEAD, HEAD_CHECK, MOST_ANSWERS, Database, write

BODY = HEAD.size + HEAD_CHECK.size
"""The first byte after the head and its check."""


def test_as_many_answers_as_a_row_can_number(tmp_path: Path) -> None:
    rows = cities(*range(1, MOST_ANSWERS - 1))  # None and CUT take a number too
    write(tmp_path / "file", DAY, rows)
    assert list(Database(tmp_path / "file").rows()) == rows
    with pytest.raises(ValueError, match="262,145 different answers"):
        write(tmp_path / "file", DAY, [*rows, (MOST_ANSWERS, city("one more"))])


# =============================================================================
# A file that cannot be read
# =============================================================================


@pytest.mark.parametrize(
    "broken",
    [
        lambda _: b"",
        lambda whole: whole[:100],
        lambda whole: whole[: len(whole) // 2],
        lambda whole: whole[:-1],
        lambda whole: whole + b"\0",
        lambda whole: b"3" + whole[1:],  # the year 3026: the head is as long, and still says a day
        lambda whole: random.Random(0).randbytes(len(whole)),  # noqa: S311
        lambda _: b"<!doctype html>" * 100,
    ],
)
def test_a_file_that_is_not_whole_or_not_ours_is_refused(
    tmp_path: Path, made_up_file: Path, broken: Callable[[bytes], bytes]
) -> None:
    file = tmp_path / "file"
    file.write_bytes(broken(made_up_file.read_bytes()))
    with installed(file, tmp_path / "cache"), pytest.raises(ConfigError, match="delete it"):
        lookup("8.8.8.8")


@pytest.mark.parametrize(
    "damage",
    [
        lambda body: bytes(len(body)),
        lambda body: body[: len(body) // 2] + bytes(4096) + body[len(body) // 2 + 4096 :],  # a page of a disk
        lambda body: bytes([body[0] ^ 1]) + body[1:],
        lambda body: body[:-1] + bytes([body[-1] ^ 128]),
    ],
)
def test_prefetch_finds_damage_that_the_head_does_not_show(
    tmp_path: Path, made_up_file: Path, damage: Callable[[bytes], bytes]
) -> None:
    whole = made_up_file.read_bytes()
    damaged = whole[:BODY] + damage(whole[BODY:])
    assert len(damaged) == len(whole)
    assert damaged != whole
    file = tmp_path / "file"
    file.write_bytes(damaged)
    with installed(file, tmp_path / "cache"):
        with pytest.raises(ConfigError, match="delete it"):
            prefetch()
        file.unlink()
        file.write_bytes(whole)  # so the same process goes on with the new file
        assert prefetch().read_bytes() == whole


@pytest.mark.parametrize("damage", [b"datacentre", b"data\tenter", b"\xff" * 10])
def test_a_lookup_that_meets_a_damaged_text_says_so(tmp_path: Path, made_up_file: Path, damage: bytes) -> None:
    """And not that 8.8.8.8 is no address, as a ValueError would."""
    file = tmp_path / "file"
    file.write_bytes(made_up_file.read_bytes().replace(b"datacenter", damage))
    with installed(file, tmp_path / "cache"), pytest.raises(ConfigError, match="delete it"):
        lookup("8.8.8.8")


def test_a_lookup_in_a_damaged_file_never_says_that_the_address_is_wrong(tmp_path: Path, made_up_file: Path) -> None:
    """A ValueError would say so."""
    whole, chance, refused = made_up_file.read_bytes(), random.Random(0), 0  # noqa: S311
    for at in range(20):
        file = tmp_path / str(at)
        file.write_bytes(whole[:BODY] + chance.randbytes(len(whole) - BODY))
        find = Database(file).find
        for _ in range(200):
            try:
                find(chance.choice([chance.getrandbits(32), IPV6 + chance.getrandbits(125)]))
            except ConfigError as error:
                assert str(file) in str(error)
                refused += 1
    assert refused > 1_000


def test_a_file_that_the_system_does_not_open_is_a_config_error(
    tmp_path: Path, made_up_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ConfigError, match="missing"):
        Database(tmp_path / "missing")

    def refuse(*_: object, **__: object) -> None:
        raise OSError(19, "No such device")  # some network disks

    monkeypatch.setattr(mmap, "mmap", refuse)
    with pytest.raises(ConfigError, match="No such device"):
        Database(made_up_file)


# =============================================================================
# Threads and forks
# =============================================================================


@pytest.fixture
def many(tmp_path: Path) -> Database:
    """5,000 places in IPv6, 16 to a network of 64 bits: so each answer comes from the side table."""
    write(tmp_path / "file", DAY, cities(*(IPV6 + (at << 60) for at in range(5_000))))
    return Database(tmp_path / "file")


def is_right(database: Database, at: int) -> bool:
    found = database.find(IPV6 + (at << 60) + 5)
    return found is not None and found.city == str(at)


def without_the_gil() -> None:
    """On a Python made to run without the GIL, a package can turn it on again: these tests then prove nothing."""
    if sysconfig.get_config_var("Py_GIL_DISABLED"):
        assert not sys._is_gil_enabled()  # noqa: SLF001


def test_threads_read_one_file(many: Database) -> None:
    without_the_gil()
    together = threading.Barrier(8)

    def read() -> bool:
        together.wait()
        return all(is_right(many, at) for _ in range(500) for at in range(100))

    with ThreadPoolExecutor(8) as pool:
        assert all(each.result() for each in [pool.submit(read) for _ in range(8)])


@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_a_process_forked_while_threads_look_up_answers(many: Database) -> None:
    """A lock that a thread holds at the fork stays closed in the new process, so a lookup must take none."""
    without_the_gil()
    stop = threading.Event()

    def read() -> None:
        while not stop.is_set():
            for at in range(100):
                many.find(IPV6 + (at << 60))

    threads = [threading.Thread(target=read) for _ in range(6)]
    for thread in threads:
        thread.start()
    try:
        for _ in range(20):
            child = os.fork()
            if child == 0:
                signal.signal(signal.SIGALRM, signal.SIG_DFL)
                signal.alarm(20)
                status = 1
                try:
                    status = 0 if all(is_right(many, at) for at in range(100)) else 1
                finally:
                    os._exit(status)
            assert os.waitpid(child, 0)[1] == 0
    finally:
        stop.set()
        for thread in threads:
            thread.join()
