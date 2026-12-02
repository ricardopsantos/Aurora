"""R670: a request body the server does not read is never answered as a second request, and a chunked POST is refused."""
import re
import socket
from urllib.parse import urlparse

import pytest

from tests.test_web import app  # noqa: F401

HIDDEN = b"GET /manifest.webmanifest HTTP/1.1\r\nHost: x\r\n\r\n"


def _talk(app, head: str, body: bytes) -> bytes:  # noqa: F811
    u = urlparse(app.base)
    with socket.create_connection((u.hostname, u.port), timeout=5) as s:
        s.sendall(head.encode() + b"\r\n" + body)
        s.settimeout(3)
        got = b""
        try:
            while d := s.recv(65536):
                got += d
        except OSError:
            pass
    return got


@pytest.mark.parametrize("path,auth,code", [("/api/stop", "wrong", b"401"), ("/nope", "t0k", b"404")])
def test_r670_an_unread_body_is_not_a_second_request(app, path, auth, code):  # noqa: F811
    got = _talk(app, f"POST {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {auth}\r\nContent-Length: {len(HIDDEN)}\r\n", HIDDEN)
    assert re.findall(rb"HTTP/1\.1 (\d+)", got) == [code]


def test_r670_a_chunked_post_runs_nothing(app, monkeypatch):  # noqa: F811
    ran = []
    monkeypatch.setattr(app.s, "stop", lambda: ran.append(1))
    got = _talk(app, "POST /api/stop HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer t0k\r\nTransfer-Encoding: chunked\r\n",
                b"2\r\n{}\r\n0\r\n\r\n")
    assert re.findall(rb"HTTP/1\.1 (\d+)", got) == [b"411"] and not ran
