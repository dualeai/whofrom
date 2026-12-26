"""Where the data file is looked for."""

import re
import sys

import pytest

from whofrom import ConfigError, prefetch
from whofrom._download import FILE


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
    for name, value in {"HOME": "/home/ana", "WHOFROM_OFFLINE": "1", **environment}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(ConfigError, match=rf" {re.escape(expected)}/v[^/]+/{re.escape(FILE)} does not exist"):
        prefetch()
