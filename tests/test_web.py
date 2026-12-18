"""The web server's request gate: host check, Cloudflare check, token, origin, body limits.

Each test talks to a real server on a random local port, the same way a browser would.
"""
import http.client
import threading
from http.server import ThreadingHTTPServer

import pytest

import cq_core as core
import cq_web as web

TOKEN = "t" * 43


@pytest.fixture
def server():
    core.load_pack("sy0-701")
    app = web.App(None, None, False, "no model in tests")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app, TOKEN, set()))
    port = httpd.server_address[1]
    allowed = {f"127.0.0.1:{port}"}
    httpd.RequestHandlerClass = web.make_handler(app, TOKEN, allowed)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port
    httpd.shutdown()
    httpd.server_close()


def call(port, method="GET", path="/api/info", headers=None, body=None):
    h = {"Host": f"127.0.0.1:{port}", "X-Token": TOKEN}
    h.update(headers or {})
    h = {k: v for k, v in h.items() if v is not None}
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in h.items():
        c.putheader(k, v)
    c.endheaders(body)
    r = c.getresponse()
    out = (r.status, dict(r.getheaders()), r.read())
    c.close()
    return out


def test_valid_request_works_and_has_security_headers(server):
    status, headers, _ = call(server)
    assert status == 200
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Cache-Control"] == "no-store"


def test_wrong_host_is_refused(server):
    assert call(server, headers={"Host": "evil.example"})[0] == 421


def test_missing_or_wrong_token_is_refused(server):
    assert call(server, headers={"X-Token": None})[0] == 403
    assert call(server, headers={"X-Token": "wrong"})[0] == 403


def test_cloudflare_request_without_access_config_is_refused(server):
    assert call(server, headers={"Cf-Ray": "abc"})[0] == 403


def test_cross_origin_request_is_refused(server):
    assert call(server, headers={"Origin": "https://evil.example"})[0] == 403


@pytest.mark.parametrize("length", ["-1", "abc", "70000"])
def test_bad_content_length_is_refused(server, length):
    status, _, _ = call(server, "POST", "/api/quiz/end",
                        headers={"Content-Type": "application/json", "Content-Length": length}, body=b"{}")
    assert status in (400, 413)


def test_non_json_body_is_refused(server):
    status, _, _ = call(server, "POST", "/api/quiz/end",
                        headers={"Content-Type": "text/plain", "Content-Length": "2"}, body=b"{}")
    assert status == 415


def test_installable_app_files_are_served_without_the_token(server):
    """The PWA manifest and icons load like app.js: no token needed, nothing secret inside."""
    import json
    import struct

    status, headers, body = call(server, path="/manifest.webmanifest", headers={"X-Token": None})
    assert status == 200 and headers["Content-Type"] == "application/manifest+json"
    m = json.loads(body)
    assert m["start_url"] == "/" and m["scope"] == "/" and m["display"] == "standalone"
    assert "t=" not in body.decode()
    assert "manifest-src 'self'" in headers["Content-Security-Policy"]
    for icon in m["icons"] + [{"src": "/apple-touch-icon.png", "sizes": "180x180"}]:
        status, headers, png = call(server, path=icon["src"], headers={"X-Token": None})
        assert status == 200 and headers["Content-Type"] == "image/png"
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        w, h = struct.unpack(">II", png[16:24])
        assert f"{w}x{h}" == icon["sizes"]
