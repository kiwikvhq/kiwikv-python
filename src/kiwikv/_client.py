from __future__ import annotations

import io
import json
import re
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import IO, Any, Callable, Dict, Iterator, List, Mapping, NoReturn, Optional, Tuple, Union
from urllib.parse import quote, urlencode

from ._errors import KiwiError
from ._http import Http, Response
from ._version import __version__

DEFAULT_BASE_URL = "https://api.kiwikv.my.id"
USER_AGENT = f"kiwikv-python/{__version__}"

Seconds = Union[int, timedelta]
When = Union[int, datetime]


@dataclass(frozen=True)
class VersionInfo:
    #: Id of the version: use with ``get(key, version=...)`` and ``if_match``.
    version_id: str
    #: When it was saved (ISO time).
    updated_at: Optional[str]
    content_type: Optional[str]
    #: Unix seconds, when the value expires.
    expires_at: Optional[int]


@dataclass(frozen=True)
class Entry(VersionInfo):
    value: Any


@dataclass(frozen=True)
class KeyListing:
    key: str
    size: int
    last_modified: str
    version_id: str


@dataclass(frozen=True)
class ListPage:
    keys: List[KeyListing]
    #: Pass to ``list`` for the next page; None on the last one.
    cursor: Optional[str]


@dataclass(frozen=True)
class Version:
    version_id: str
    last_modified: str
    is_delete_marker: bool
    size: int


@dataclass(frozen=True)
class ConnectRequest:
    """What to show your person: they open ``url`` and check ``code``."""

    code: str
    url: str
    #: Seconds until the code stops working.
    expires_in: int


@dataclass(frozen=True)
class Connected:
    client: "KiwiKV"
    api_key: str
    key_id: str
    namespace: str
    read_only: bool

    def __repr__(self) -> str:
        return f"Connected(key_id={self.key_id!r}, namespace={self.namespace!r}, read_only={self.read_only!r})"


def _key_path(key: str) -> str:
    # "." and ".." would be read as folders in the address.
    if not isinstance(key, str):
        raise TypeError("key must be a string")
    if key in ("", ".", "..") or "/" in key or len(key.encode()) > 512:
        raise ValueError('key must be 1 to 512 bytes, without "/", and not "." or ".."')
    return f"/kv/{quote(key, safe='')}"


def _int(value: Optional[str]) -> Optional[int]:
    return int(value) if value and re.fullmatch(r"[0-9]+", value) else None


def _refused(res: Response) -> NoReturn:
    text = res.content.decode("utf-8", "replace").strip()
    if "json" in (res.headers.get("Content-Type") or ""):
        try:
            answer = json.loads(text)
            text = answer.get("message") or answer.get("status") or text
        except (ValueError, AttributeError):
            pass
    raise KiwiError(res.status, text, _int(res.headers.get("Retry-After")))


def _check(res: Response) -> Response:
    if not 200 <= res.status < 300:
        _refused(res)
    return res


def _info(res: Response) -> Dict[str, Any]:
    h = res.headers
    return {
        "version_id": h.get("X-Version-Id") or (h.get("ETag") or "").replace('"', ""),
        "updated_at": h.get("X-Updated-At"),
        "content_type": h.get("Content-Type"),
        "expires_at": _int(h.get("Kiwi-Expires-At")),
    }


def _read(res: Response, read_as: str) -> Any:
    if read_as not in ("auto", "text", "json", "bytes"):
        raise ValueError('read_as must be "auto", "text", "json" or "bytes"')
    kind = read_as
    if kind == "auto":
        type_ = (res.headers.get("Content-Type") or "").lower()
        if re.search(r"\bjson\b", type_):
            kind = "json"
        else:
            kind = "text" if type_ == "" or type_.startswith("text/") else "bytes"
    if kind == "json":
        return json.loads(res.content.decode("utf-8"))
    return res.content.decode("utf-8", "replace") if kind == "text" else res.content


def _body(value: Any) -> Tuple[Union[bytes, IO[bytes]], int, str]:
    """The bytes (or file) to send, how many, and their type."""
    if isinstance(value, str):
        data = value.encode("utf-8")
        return data, len(data), "text/plain; charset=utf-8"
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        return data, len(data), "application/octet-stream"
    if isinstance(value, io.TextIOBase):
        raise TypeError('open the file in binary mode ("rb") to save it')
    if hasattr(value, "read"):
        try:
            start = value.tell()
            size = value.seek(0, io.SEEK_END) - start
            value.seek(start)
            return value, size, "application/octet-stream"
        except (AttributeError, OSError):  # a pipe or socket: its size isn't known ahead
            data = value.read()
            return data, len(data), "application/octet-stream"
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return data, len(data), "application/json"


def _expiry(expires_in: Optional[Seconds], expires_at: Optional[When]) -> Dict[str, str]:
    headers = {}
    if expires_in is not None:
        headers["Kiwi-Expires-In"] = str(int(expires_in.total_seconds()) if isinstance(expires_in, timedelta) else expires_in)
    if expires_at is not None:
        headers["Kiwi-Expires-At"] = str(int(expires_at.timestamp()) if isinstance(expires_at, datetime) else expires_at)
    return headers


class KiwiKV:
    """A client for one API key (``kiwi_…``, from the dashboard).

    One client can be shared by many threads. ``timeout`` is how many seconds
    to wait for the server to connect or to send more. Refusals raise
    ``KiwiError``; network trouble raises ``OSError`` (timeouts included).
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: Optional[float] = 30,
        ssl_context: Optional[ssl.SSLContext] = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required (an API key from the dashboard, kiwi_…)")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._http = Http(self.base_url, timeout, ssl_context)

    def __enter__(self) -> "KiwiKV":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Closes idle connections. The client still works afterwards."""
        self._http.close()

    def request(
        self,
        method: str,
        path: str,
        body: Union[bytes, IO[bytes], None] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> Response:
        """One API call; answers the response as it came, errors included."""
        return self._http.send(
            method,
            path,
            {"User-Agent": USER_AGENT, **(headers or {}), "Authorization": f"Bearer {self._api_key}"},
            body,
        )

    def get(self, key: str, *, version: Optional[str] = None, read_as: str = "auto") -> Any:
        """The newest value (or an older ``version``); None when the key doesn't exist.

        JSON is parsed, text is a ``str``, anything else is ``bytes``;
        ``read_as`` forces "text", "json" or "bytes".
        """
        entry = self.get_entry(key, version=version, read_as=read_as)
        return entry.value if entry else None

    def get_entry(self, key: str, *, version: Optional[str] = None, read_as: str = "auto") -> Optional[Entry]:
        """The value with its version id, time and expiry; None when the key doesn't exist."""
        query = f"?{urlencode({'version': version})}" if version else ""
        res = self.request("GET", _key_path(key) + query)
        if res.status == 404:
            return None
        _check(res)
        return Entry(**_info(res), value=_read(res, read_as))

    def has(self, key: str) -> bool:
        """Whether the key exists, without downloading it."""
        res = self.request("HEAD", _key_path(key))
        if res.status == 404:
            return False
        _check(res)
        return True

    def put(
        self,
        key: str,
        value: Any,
        *,
        if_match: Optional[str] = None,
        only_if_new: bool = False,
        expires_in: Optional[Seconds] = None,
        expires_at: Optional[When] = None,
        max_versions: Union[int, str, None] = None,
        content_type: Optional[str] = None,
    ) -> VersionInfo:
        """Saves a new version. ``str`` is text, ``bytes`` and binary files are binary, anything else is JSON.

        if_match: save only if this version is still the newest (compare-and-swap).
        only_if_new: save only if the key doesn't exist yet.
        expires_in: seconds (or a timedelta) until the value expires.
        expires_at: when it expires, Unix seconds or a datetime.
        max_versions: how many versions this key keeps (1 to your plan's ceiling), or "default".
        """
        path = _key_path(key)
        body, size, type_ = _body(value)
        headers = {"Content-Type": content_type or type_, "Content-Length": str(size), **_expiry(expires_in, expires_at)}
        if if_match:
            headers["If-Match"] = if_match
        if only_if_new:
            headers["If-None-Match"] = "*"
        if max_versions is not None:
            headers["Kiwi-Max-Versions"] = str(max_versions)
        return VersionInfo(**_info(_check(self.request("PUT", path, body, headers))))

    def delete(self, key: str) -> None:
        """Deletes the key. Its versions stay for 30 days and can be read or restored."""
        res = self.request("DELETE", _key_path(key))
        if res.status != 404:
            _check(res)

    def incr(
        self,
        key: str,
        by: int = 1,
        *,
        if_match: Optional[str] = None,
        expires_in: Optional[Seconds] = None,
        expires_at: Optional[When] = None,
    ) -> int:
        """Adds ``by`` (may be negative) to a counter and answers the new total."""
        if not isinstance(by, int) or isinstance(by, bool):
            raise TypeError("by must be a whole number")
        headers = {"Content-Type": "text/plain; charset=utf-8", **_expiry(expires_in, expires_at)}
        if if_match:
            headers["If-Match"] = if_match
        return int(_check(self.request("POST", f"{_key_path(key)}/incr", str(by).encode(), headers)).content)

    def versions(self, key: str) -> List[Version]:
        """The key's versions, newest first, deletes included."""
        raw = json.loads(_check(self.request("GET", f"{_key_path(key)}/versions")).content)
        return [Version(v["VersionID"], v["LastModified"], v["IsDeleteMarker"], v["Size"]) for v in raw]

    def restore(self, key: str, version_id: str) -> VersionInfo:
        """Puts an older version back as the newest (works on a deleted key too)."""
        old = self.get_entry(key, version=version_id, read_as="bytes")
        if old is None:
            raise KiwiError(404, f"no version {version_id} of {key}")
        newest = next(iter(self.versions(key)), None)
        if newest and not newest.is_delete_marker:
            return self.put(key, old.value, content_type=old.content_type, if_match=newest.version_id)
        return self.put(key, old.value, content_type=old.content_type, only_if_new=True)

    def list(self, *, prefix: str = "", limit: Optional[int] = None, cursor: Optional[str] = None) -> ListPage:
        """One page of live keys, sorted. Pass ``cursor`` from the last page for the next."""
        query = urlencode({k: v for k, v in {"prefix": prefix, "limit": limit, "cursor": cursor}.items() if v})
        raw = json.loads(_check(self.request("GET", f"/kv?{query}" if query else "/kv")).content)
        keys = [KeyListing(k["Key"], k["Size"], k["LastModified"], k["VersionID"]) for k in raw["keys"]]
        return ListPage(keys, raw.get("cursor"))

    def keys(self, *, prefix: str = "", page_size: Optional[int] = None) -> Iterator[KeyListing]:
        """Every live key (with a prefix, if given), page after page."""
        cursor: Optional[str] = None
        while True:
            page = self.list(prefix=prefix, limit=page_size, cursor=cursor)
            yield from page.keys
            cursor = page.cursor
            if not cursor:
                return

    def usage(self) -> Dict[str, Any]:
        """Your plan and this month's usage against it."""
        return json.loads(_check(self.request("GET", "/usage")).content)

    @staticmethod
    def connect(
        on_code: Callable[[ConnectRequest], object],
        *,
        name: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: Optional[float] = 30,
        ssl_context: Optional[ssl.SSLContext] = None,
    ) -> Connected:
        """For an AI agent or script without a key: asks for one with an approve link.

        ``on_code`` gets the link to show your person; this answers with a
        client using the approved key, or raises if they deny or it expires.
        """
        http = Http(base_url.rstrip("/"), timeout, ssl_context)

        def post(path: str, payload: Dict[str, Any]) -> Response:
            return http.send("POST", path, {"User-Agent": USER_AGENT, "Content-Type": "application/json"}, json.dumps(payload).encode())

        try:
            start = post("/agent/connect", {"name": name} if name else {})
            if start.status != 201:
                _refused(start)
            s = json.loads(start.content)
            on_code(ConnectRequest(s["code"], s["url"], s["expiresIn"]))
            wait = s["interval"]
            deadline = time.monotonic() + s["expiresIn"] + 60
            while time.monotonic() < deadline:
                time.sleep(wait)
                res = post("/agent/token", {"token": s["token"]})
                if res.status == 200:
                    k = json.loads(res.content)
                    client = KiwiKV(k["apiKey"], base_url=base_url, timeout=timeout, ssl_context=ssl_context)
                    return Connected(client, k["apiKey"], k["keyId"], k["namespace"], k["readOnly"])
                if res.status == 429:
                    wait += 1
                elif res.status != 202:
                    _refused(res)
            raise KiwiError(410, "the approve code expired")
        finally:
            http.close()
