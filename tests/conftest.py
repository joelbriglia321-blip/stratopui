"""Shared fixtures: loopback fake HTTP / raw TCP servers that record every request."""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class FakeServer:
    def __init__(self, routes: dict, default=(404, {}, b"not found")):
        self.routes = routes
        self.default = default
        self.requests: list[tuple[str, str, dict]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                outer.requests.append((self.command, self.path, dict(self.headers)))
                status, headers, body = outer.routes.get(self.path, outer.default)
                if callable(body):
                    body = body(self)
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                    headers = {"Content-Type": "application/json", **headers}
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()

    @property
    def paths(self):
        return [p for _, p, _ in self.requests]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class BannerServer:
    """Raw TCP server that writes a banner and closes (SSH/Redis-like)."""

    def __init__(self, banner: bytes):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.banner = banner
        self._stop = False
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        self.sock.settimeout(0.2)
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                continue
            try:
                c.sendall(self.banner)
            finally:
                c.close()

    def close(self):
        self._stop = True
        self.sock.close()


@pytest.fixture
def fake_http():
    servers = []

    def make(routes, **kw):
        s = FakeServer(routes, **kw)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


@pytest.fixture
def banner_server():
    servers = []

    def make(banner):
        s = BannerServer(banner)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()
