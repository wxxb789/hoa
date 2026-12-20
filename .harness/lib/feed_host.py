"""Corporate package-feed host pattern shared by privacy and feed scanners.

Stdlib only: a bytes regex used by `privacy_scan.py` and
`test_no_corporate_feeds.py`.
"""

import re

FEED_HOST = re.compile(
    rb"""
    (?<![a-z0-9_.-])
    (?:[a-z0-9_-]+\.)*
    (?:
        pkgs\.(?:visualstudio|dev\.azure)\.com
        | artifacts\.dev\.azure\.com
        | microsoft\.io
        | [a-z0-9_-]*packagefeed[p]roxy[a-z0-9_-]*(?:\.[a-z0-9_-]+)*
        | (?:visualstudio\.com|dev\.azure\.com)
          (?=(?::[0-9]+)?/(?:[^\s"'<>?#]*/)?_packaging(?:[/\s"'<>?#]|$))
    )
    (?![a-z0-9_-]|\.[a-z0-9_-])
    """,
    re.IGNORECASE | re.VERBOSE,
)
