"""HTTP over the standard library, keeping connections open between calls."""

from __future__ import annotations

import base64
import http.client
import os
import selectors
import ssl
import threading
from email.message import Message
from typing import IO, List, Mapping, NamedTuple, Optional, Union
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

MAX_IDLE = 10


class Response(NamedTuple):
    """An answer as it came: ``headers`` takes names in any case."""

    status: int
    headers: Message
    content: bytes


def _dropped(conn: http.client.HTTPConnection) -> bool:
    """Whether the server closed an idle connection: it then reads as ready."""
    if conn.sock is None:
        return True
    with selectors.DefaultSelector() as sel:
        sel.register(conn.sock, selectors.EVENT_READ)
        return bool(sel.select(0))


class Http:
    """One host's connections. Safe to use from many threads."""

    def __init__(self, base_url: str, timeout: Optional[float], ssl_context: Optional[ssl.SSLContext]) -> None:
        url = urlsplit(base_url)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError(f"base_url must start with https:// (got {base_url!r})")
        self._https = url.scheme == "https"
        self._host = url.hostname
        self._port = url.port
        self._path = url.path.rstrip("/")
        self._timeout = timeout
        self._ssl = (ssl_context or ssl.create_default_context()) if self._https else None
        self._idle: List[http.client.HTTPConnection] = []
        self._lock = threading.Lock()
        self._pid = os.getpid()

    def _connect(self) -> http.client.HTTPConnection:
        if not self._https:
            return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
        proxy = None if proxy_bypass(self._host) else getproxies().get("https")
        if not proxy:
            return http.client.HTTPSConnection(self._host, self._port, timeout=self._timeout, context=self._ssl)
        p = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        conn = http.client.HTTPSConnection(p.hostname or "", p.port or 80, timeout=self._timeout, context=self._ssl)
        headers = {}
        if p.username:
            login = f"{unquote(p.username)}:{unquote(p.password or '')}".encode()
            headers["Proxy-Authorization"] = "Basic " + base64.b64encode(login).decode()
        conn.set_tunnel(self._host, self._port or 443, headers)
        return conn

    def _take(self) -> http.client.HTTPConnection:
        with self._lock:
            if self._pid != os.getpid():
                # A forked worker must not share its parent's connections.
                self._idle, self._pid = [], os.getpid()
            while self._idle:
                conn = self._idle.pop()
                if not _dropped(conn):
                    return conn
                conn.close()
        return self._connect()

    def send(self, method: str, path: str, headers: Mapping[str, str], body: Union[bytes, IO[bytes], None]) -> Response:
        conn = self._take()
        try:
            try:
                conn.request(method, self._path + path, body=body, headers=dict(headers))
            except BrokenPipeError:
                pass  # Refused before the whole body was read: the answer says why.
            res = conn.getresponse()
            answer = Response(res.status, res.headers, res.read())
        except http.client.HTTPException as e:
            conn.close()
            if isinstance(e, OSError):
                raise
            raise ConnectionError(f"the connection broke: {e!r}") from e
        except BaseException:
            conn.close()
            raise
        if res.will_close:
            conn.close()
            return answer
        with self._lock:
            if len(self._idle) < MAX_IDLE:
                self._idle.append(conn)
                return answer
        conn.close()
        return answer

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for conn in idle:
            conn.close()

    def __del__(self) -> None:
        for conn in getattr(self, "_idle", []):
            conn.close()
