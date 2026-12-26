"""Checks what the client sends and how it reads answers, against a local fake server."""

import io
import json
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kiwikv import KiwiError, KiwiKV


class Fake:
    """Answers each call with ``answer(call)``: (status, headers, body)."""

    def __init__(self, answer):
        self.calls = []
        self.connections = set()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def handle_one(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                call = {"method": self.command, "path": self.path, "headers": self.headers, "body": body}
                fake.calls.append(call)
                fake.connections.add(self.client_address)
                status, headers, out = answer(call)
                out = out.encode() if isinstance(out, str) else out
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(out)

            do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = handle_one

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self, KiwiKV("kiwi_test", base_url=self.url + "/")

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


TEXT = {"Content-Type": "text/plain; charset=utf-8"}
JSON = {"Content-Type": "application/json"}


class ClientTest(unittest.TestCase):
    def test_reads_by_content_type(self):
        def answer(c):
            if "json" in c["path"]:
                return 200, {**JSON, "X-Version-Id": "v1", "X-Updated-At": "2026-01-01T00:00:00Z"}, '{"a":"é"}'
            if "bin" in c["path"]:
                return 200, {"Content-Type": "image/png", "ETag": '"v3"'}, b"\x00\xff"
            if "missing" in c["path"]:
                return 404, {}, "not found"
            return 200, {**TEXT, "Kiwi-Expires-At": "2000000000"}, "héllo"

        with Fake(answer) as (fake, kv):
            self.assertEqual(kv.get("json"), {"a": "é"})
            self.assertEqual(kv.get("json", read_as="text"), '{"a":"é"}')
            self.assertEqual(kv.get("bin"), b"\x00\xff")
            self.assertEqual(kv.get("t"), "héllo")
            self.assertIsNone(kv.get("missing"))
            self.assertIsNone(kv.get_entry("missing"))
            self.assertFalse(kv.has("missing"))
            self.assertTrue(kv.has("t"))
            entry = kv.get_entry("json", version="v 1")
            self.assertEqual((entry.version_id, entry.updated_at, entry.expires_at), ("v1", "2026-01-01T00:00:00Z", None))
            self.assertEqual(fake.calls[-1]["path"], "/kv/json?version=v+1")
            self.assertEqual(kv.get_entry("t").expires_at, 2000000000)
            self.assertEqual(kv.get_entry("bin").version_id, "v3")
            self.assertEqual(fake.calls[0]["headers"]["Authorization"], "Bearer kiwi_test")
            self.assertEqual(len(fake.connections), 1)  # one connection, kept open

    def test_escapes_keys(self):
        with Fake(lambda c: (200, TEXT, "x")) as (fake, kv):
            kv.get("user:1 é?#%+&")
            self.assertEqual(fake.calls[0]["path"], "/kv/user%3A1%20%C3%A9%3F%23%25%2B%26")
            for bad in ("", "a/b", ".", "..", "é" * 257):
                with self.assertRaises(ValueError):
                    kv.get(bad)
            self.assertEqual(len(fake.calls), 1)

    def test_sends_options_as_headers(self):
        with Fake(lambda c: (200, {"X-Version-Id": "v2", "Kiwi-Expires-At": "2000000000"}, "")) as (fake, kv):
            saved = kv.put("k", "text", if_match="v1", expires_in=60, max_versions=3)
            self.assertEqual((saved.version_id, saved.expires_at), ("v2", 2000000000))
            h = fake.calls[0]["headers"]
            self.assertEqual((fake.calls[0]["method"], fake.calls[0]["body"]), ("PUT", b"text"))
            self.assertEqual(h["Content-Type"], "text/plain; charset=utf-8")
            self.assertEqual((h["If-Match"], h["Kiwi-Expires-In"], h["Kiwi-Max-Versions"]), ("v1", "60", "3"))
            self.assertIsNone(h["If-None-Match"])

            kv.put("k", {"n": 1, "s": "é"}, only_if_new=True, expires_at=datetime.fromtimestamp(2_000_000_000, timezone.utc))
            h = fake.calls[1]["headers"]
            self.assertEqual(fake.calls[1]["body"], '{"n":1,"s":"é"}'.encode())
            self.assertEqual((h["Content-Type"], h["If-None-Match"], h["Kiwi-Expires-At"]), ("application/json", "*", "2000000000"))

            kv.put("k", b"\x01\x02", expires_in=timedelta(hours=1))
            self.assertEqual(fake.calls[2]["headers"]["Content-Type"], "application/octet-stream")
            self.assertEqual(fake.calls[2]["headers"]["Kiwi-Expires-In"], "3600")

            for value, sent in ((None, b"null"), (True, b"true"), (1.5, b"1.5"), ([], b"[]"), ("", b"")):
                kv.put("k", value)
                self.assertEqual(fake.calls[-1]["body"], sent)

    def test_sends_files_with_their_size(self):
        with Fake(lambda c: (200, {}, "")) as (fake, kv):
            with tempfile.TemporaryFile() as f:
                f.write(b"skip" + b"x" * 300_000)
                f.seek(4)
                kv.put("f", f, content_type="image/png")
            self.assertEqual(len(fake.calls[0]["body"]), 300_000)
            self.assertEqual(fake.calls[0]["headers"]["Content-Length"], "300000")
            self.assertEqual(fake.calls[0]["headers"]["Content-Type"], "image/png")
            r, w = os.pipe()
            os.write(w, b"piped")
            os.close(w)
            with os.fdopen(r, "rb") as pipe:
                kv.put("f", pipe)
            self.assertEqual(fake.calls[1]["body"], b"piped")
            with self.assertRaises(TypeError):
                kv.put("f", io.StringIO("text"))

    def test_refusals_raise_kiwi_error(self):
        def answer(c):
            if c["method"] == "PUT":
                return 412, TEXT, "version changed\n"
            if c["method"] == "DELETE":
                return 403, JSON, '{"status":"denied","message":"read-only key"}'
            if c["method"] == "HEAD":
                return 401, {}, ""
            return 429, {"Retry-After": "7"}, "slow down"

        with Fake(answer) as (_, kv):
            with self.assertRaises(KiwiError) as e:
                kv.put("k", "v", if_match="old")
            self.assertTrue(e.exception.is_conflict)
            self.assertEqual((e.exception.status, e.exception.message), (412, "version changed"))
            with self.assertRaises(KiwiError) as e:
                kv.delete("k")
            self.assertTrue(e.exception.is_read_only)
            self.assertEqual(e.exception.message, "read-only key")
            with self.assertRaises(KiwiError) as e:
                kv.usage()
            self.assertTrue(e.exception.is_rate_limited)
            self.assertEqual(e.exception.retry_after, 7)
            with self.assertRaises(KiwiError) as e:
                kv.has("k")
            self.assertEqual(e.exception.status, 401)
        with self.assertRaises(ValueError):
            KiwiKV("")

    def test_counts_versions_and_pages(self):
        def answer(c):
            if c["path"].endswith("/incr"):
                return 200, TEXT, "6\n"
            if c["path"].endswith("/versions"):
                return 200, JSON, json.dumps([{"VersionID": "v2", "LastModified": "2026-01-02", "IsDeleteMarker": False, "Size": 3}])
            last = "cursor=c1" in c["path"]
            key = {"Key": "b" if last else "a", "Size": 1, "LastModified": "t", "VersionID": "v"}
            return 200, JSON, json.dumps({"keys": [key], "cursor": None if last else "c1"})

        with Fake(answer) as (fake, kv):
            self.assertEqual(kv.incr("n", 5), 6)
            self.assertEqual((fake.calls[0]["method"], fake.calls[0]["body"]), ("POST", b"5"))
            for bad in (1.5, "1", True):
                with self.assertRaises(TypeError):
                    kv.incr("n", bad)
            self.assertEqual(kv.versions("doc")[0].version_id, "v2")
            self.assertEqual([k.key for k in kv.keys(prefix="p", page_size=1)], ["a", "b"])
            self.assertEqual(fake.calls[-1]["path"], "/kv?prefix=p&limit=1&cursor=c1")

    def test_connects_an_agent_once_approved(self):
        polls = []

        def answer(c):
            if c["path"] == "/agent/connect":
                self.assertEqual(json.loads(c["body"]), {"name": "bot"})
                s = {"code": "ABCD-1234", "url": "https://kv.test/connect", "token": "t", "expiresIn": 600, "interval": 0}
                return 201, JSON, json.dumps(s)
            polls.append(json.loads(c["body"]))
            if len(polls) < 2:
                return 202, JSON, "{}"
            return 200, JSON, json.dumps({"apiKey": "kiwi_new", "keyId": "k1", "namespace": "default", "readOnly": False})

        seen = []
        with Fake(answer) as (fake, _):
            got = KiwiKV.connect(seen.append, name="bot", base_url=fake.url)
        self.assertEqual((seen[0].code, polls), ("ABCD-1234", [{"token": "t"}, {"token": "t"}]))
        self.assertEqual((got.api_key, got.key_id, got.read_only), ("kiwi_new", "k1", False))
        self.assertNotIn("kiwi_new", repr(got))

    def test_reconnects_when_the_server_closed_an_idle_connection(self):
        answer = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nok"
        with socket.create_server(("127.0.0.1", 0)) as server:
            closed = threading.Event()

            def serve():
                for _ in range(2):
                    conn, _ = server.accept()
                    conn.recv(65536)
                    conn.sendall(answer)
                    conn.close()
                    closed.set()

            threading.Thread(target=serve, daemon=True).start()
            kv = KiwiKV("kiwi_test", base_url=f"http://127.0.0.1:{server.getsockname()[1]}")
            self.assertEqual(kv.get("a"), "ok")
            closed.wait(5)
            self.assertEqual(kv.get("a"), "ok")

    def test_network_trouble_is_an_os_error(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            def serve():
                conn, _ = server.accept()
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nshort")
                conn.close()

            threading.Thread(target=serve, daemon=True).start()
            port = server.getsockname()[1]
            with self.assertRaises(OSError):
                KiwiKV("kiwi_test", base_url=f"http://127.0.0.1:{port}").get("a")
        with self.assertRaises(OSError):
            KiwiKV("kiwi_test", base_url=f"http://127.0.0.1:{port}").get("a")


if __name__ == "__main__":
    unittest.main()
