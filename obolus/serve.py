#!/usr/bin/env python3
"""Serve the Obolus web app locally for development: python3 obolus/serve.py [--port 8766].

Binds to 127.0.0.1 only. Serves a fixed allow-list of folders, never the repo root, so
progress files, tests and git data can't be fetched. Standard library only, like cert-quiz.
"""

import argparse
import http.server
import mimetypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

# URL prefix -> folder. Longest prefix wins. Engine tests are not served.
ROUTES = {
    "/engine/": HERE / "engine",
    "/content/": HERE / "content",
    "/vendor/": REPO / "web" / "vendor",  # xterm.js, shared with cert-quiz
    "/v86/": HERE / "vendor" / "v86",  # fetched by scripts/fetch-v86.sh, not in git
    "/": HERE / "web",
}

# v86 compiles WebAssembly ('wasm-unsafe-eval'), loads its BIOS and Linux image with fetch
# (connect-src 'self') and runs its timer in a worker it creates from a blob: URL (worker-src).
# Only same-origin script can mint a blob: URL. xterm.js sets inline styles. Nothing loads
# from another origin.
CSP = (
    "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; media-src 'none'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'none'"
)

mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")


def resolve(url_path):
    """Map a URL path to a file inside an allowed folder, or None."""
    path = url_path.split("?", 1)[0].split("#", 1)[0]
    if path == "/":
        path = "/index.html"
    for prefix in sorted(ROUTES, key=len, reverse=True):
        if path.startswith(prefix):
            root = ROUTES[prefix].resolve()
            target = (root / path[len(prefix):]).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                return None
            if target.name.endswith(".test.mjs"):
                return None
            return target
    return None


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "obolus-dev"
    sys_version = ""

    def do_GET(self):  # noqa: N802 (http.server naming)
        self._send(head_only=False)

    def do_HEAD(self):  # noqa: N802
        self._send(head_only=True)

    def _send(self, head_only):
        target = resolve(self.path)
        if target is None:
            self.send_error(404)
            return
        body = target.read_bytes()
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8766)
    args = ap.parse_args()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Obolus: http://127.0.0.1:{args.port}/  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
