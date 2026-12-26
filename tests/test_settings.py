"""The environment variables."""

import subprocess
import sys
from pathlib import Path

import pytest

from whofrom import _settings


@pytest.mark.parametrize(
    ("platform", "environment", "expected"),
    [
        ("darwin", {}, "/home/ana/Library/Caches/whofrom"),
        ("linux", {}, "/home/ana/.cache/whofrom"),
        ("linux", {"XDG_CACHE_HOME": "/var/tmp/ana"}, "/var/tmp/ana/whofrom"),
        ("linux", {"XDG_CACHE_HOME": ""}, "/home/ana/.cache/whofrom"),
        ("linux", {"XDG_CACHE_HOME": "relative"}, "/home/ana/.cache/whofrom"),
        ("linux", {"WHOFROM_CACHE_DIR": "/data", "XDG_CACHE_HOME": "/var/tmp/ana"}, "/data"),
        ("darwin", {"WHOFROM_CACHE_DIR": "/data"}, "/data"),
        ("darwin", {"WHOFROM_CACHE_DIR": ""}, "/home/ana/Library/Caches/whofrom"),
    ],
)
def test_the_cache_folder(
    platform: str, environment: dict[str, str], expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("WHOFROM_CACHE_DIR", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", "/home/ana")
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "platform", platform)
    assert _settings.cache_dir() == Path(expected)


@pytest.mark.parametrize(("value", "expected"), [("1", True), ("0", False), ("", False)])
def test_only_1_forbids_the_download(value: str, expected: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHOFROM_OFFLINE", value)
    assert _settings.is_offline() is expected


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("info", ["INFO Downloading"]),  # any case
        ("", []),
        ("nonsense", []),
    ],
)
def test_the_logs_show_only_when_asked(level: str, expected: list[str]) -> None:
    program = """
import logging, sys
import whofrom
logging.basicConfig(format="%(levelname)s %(message)s", stream=sys.stdout)
logging.getLogger("whofrom._download").info("Downloading")
"""
    environment = {"WHOFROM_LOG_LEVEL": level}
    ended = subprocess.run([sys.executable, "-c", program], env=environment, capture_output=True, text=True, check=True)
    assert ended.stdout.splitlines() == expected
    assert not ended.stderr
