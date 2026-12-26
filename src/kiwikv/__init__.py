"""kiwikv: a small client for the kiwikv key-value API, with version history,
expiring keys, counters and compare-and-swap. No dependencies.

    from kiwikv import KiwiKV
    kv = KiwiKV(os.environ["KIWI_KEY"])
    kv.put("greeting", "Hello")
    kv.get("greeting")  # "Hello"
"""

from ._client import (
    DEFAULT_BASE_URL,
    Connected,
    ConnectRequest,
    Entry,
    KeyListing,
    KiwiKV,
    ListPage,
    Version,
    VersionInfo,
)
from ._errors import KiwiError
from ._http import Response
from ._version import __version__

__all__ = [
    "DEFAULT_BASE_URL",
    "ConnectRequest",
    "Connected",
    "Entry",
    "KeyListing",
    "KiwiError",
    "KiwiKV",
    "ListPage",
    "Response",
    "Version",
    "VersionInfo",
    "__version__",
]
