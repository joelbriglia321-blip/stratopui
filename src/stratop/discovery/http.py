"""Minimal bounded HTTP GET for loopback origins. No proxies, no redirects, no cookies."""
from __future__ import annotations

import http.client
import json
import socket
from dataclasses import dataclass, field

FINGERPRINT_BODY_CAP = 256 * 1024
TELEMETRY_BODY_CAP = 2 * 1024 * 1024


@dataclass
class Resp:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    error: str | None = None  # timeout | refused | not_http | tls | too_large | os_error

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def get(host: str, port: int, path: str, *, timeout: float = 1.0, cap: int = FINGERPRINT_BODY_CAP,
        headers: dict[str, str] | None = None) -> Resp:
    if not path.startswith("/"):
        raise ValueError("path must be absolute")
    h = {"Accept": "application/json", "User-Agent": "stratop", "Connection": "close"}
    if headers:
        h.update(headers)
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", path, headers=h)
        r = conn.getresponse()
        body = r.read(cap + 1)
        resp = Resp(status=r.status, headers={k.lower(): v for k, v in r.getheaders()}, body=body[:cap])
        if len(body) > cap:
            resp.error = "too_large"
        return resp
    except (socket.timeout, TimeoutError):
        return Resp(error="timeout")
    except ConnectionRefusedError:
        return Resp(error="refused")
    except http.client.BadStatusLine as e:
        line = str(e).encode("latin-1", "replace")
        return Resp(error="tls" if line[:1] in (b"\x15", b"\x16") else "not_http")
    except (http.client.HTTPException, UnicodeError):
        return Resp(error="not_http")
    except OSError as e:
        return Resp(error="os_error" if e.errno else "not_http")
    finally:
        conn.close()
