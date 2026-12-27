"""Exercise the shared non-public feed-host signatures."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from hoa_cli.harness.lockfiles import (  # noqa: E402
    NON_PUBLIC_FEED_HOST,
    NON_PUBLIC_FEED_HOST_BYTES,
)


@pytest.mark.parametrize(
    "host, path",
    [
        ("mirror.PKGS.VisualStudio.COM", "/org/_packaging/npm"),
        ("pkgs.dev.azure.com", "/org/_packaging/npm"),
        ("artifacts.dev.azure.com", "/org/_packaging/npm"),
        ("feed.microsoft.io", "/pypi/simple"),
        ("npm.packagefeedproxy.example.test", "/npm"),
        ("foo-packagefeed.example.test", "/npm"),
        ("visualstudio.com", "/_packaging"),
        ("team.visualstudio.com", "/project/_packaging/npm"),
        ("dev.azure.com", "/org/project/_packaging/npm"),
    ],
)
def test_feed_host_signatures_report_the_same_host(host: str, path: str) -> None:
    url = f"https://{host}{path}"
    assert NON_PUBLIC_FEED_HOST.findall(url) == [host]
    assert NON_PUBLIC_FEED_HOST_BYTES.findall(url.encode("ascii")) == [
        host.encode("ascii")
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz",
        "https://dev.azure.com/org/project/_git/repo",
        "https://team.visualstudio.com/project/_packaging-not-a-feed",
        "https://feed.microsoft.io.example.test/pypi/simple",
    ],
)
def test_feed_host_signatures_accept_public_or_unrelated_urls(url: str) -> None:
    assert NON_PUBLIC_FEED_HOST.search(url) is None
    assert NON_PUBLIC_FEED_HOST_BYTES.search(url.encode("ascii")) is None
