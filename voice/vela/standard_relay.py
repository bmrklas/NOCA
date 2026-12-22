# SPDX-License-Identifier: Apache-2.0
"""Local NOCA provider inside WSL. Only framed JSON crosses the Vela stdio pipes.

This script runs via /usr/bin/python3 -I -u and uses only the standard library.
It has no OpenAI credential, URL forwarding, tool execution or access logging.
"""

import hashlib
import hmac
import os
import re
import select
import stat
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = 18189
MAX_BODY = 32_000_000


def local_key():
    path = Path.home() / ".config" / "noca-vela" / "router.key"
    for item, kind in ((path.parent, stat.S_ISDIR), (path, stat.S_ISREG)):
        attrs = item.lstat()
        if not kind(attrs.st_mode) or attrs.st_uid != os.getuid() or attrs.st_mode & 0o077:
            raise ValueError("Unsafe local provider key permissions")
    # Detect edits after installation, including optional external guardrail services.
    router = Path.home() / ".noca" / "router.yaml"
    if (
        hashlib.sha256(router.read_bytes()).hexdigest()
        != (path.parent / "router.sha256").read_text()
    ):
        raise ValueError("Router configuration changed")
    key = path.read_bytes().strip()
    if not re.fullmatch(b"[a-f0-9]{64}", key):
        raise ValueError("Bad local provider key")
    return key


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(12)
        super().setup()

    def do_POST(self):
        self.close_connection = True
        auth = self.headers.get_all("Authorization", [])
        if (
            self.path != "/v1/chat/completions"
            or self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
            or self.headers.get("Origin") is not None
            or len(auth) != 1
            or not hmac.compare_digest(auth[0].encode(), b"Bearer " + self.server.key)
        ):
            return self.send_error(403)
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not re.fullmatch(r"[1-9][0-9]{0,7}", lengths[0])
            or int(lengths[0]) > MAX_BODY
            or "Transfer-Encoding" in self.headers
            or "Content-Encoding" in self.headers
            or self.headers.get_content_type() != "application/json"
        ):
            return self.send_error(400)
        body = self.rfile.read(int(lengths[0]))
        if len(body) != int(lengths[0]):
            return self.send_error(400)
        out = sys.stdout.buffer
        out.write(len(body).to_bytes(4, "big") + body)
        out.flush()
        flags = sys.stdin.buffer.read(5)
        if len(flags) != 5:
            raise SystemExit
        length = int.from_bytes(flags[1:], "big")
        if flags[0:1] not in (b"J", b"S", b"E") or not 0 < length <= 8_000_000:
            raise SystemExit
        result = sys.stdin.buffer.read(length)
        if len(result) != length:
            raise SystemExit
        self.send_response(400 if flags[:1] == b"E" else 200)
        self.send_header(
            "Content-Type", "text/event-stream" if flags[:1] == b"S" else "application/json"
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(length))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(result)


def serve():
    key = local_key()
    with HTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.key = key
        print("READY", flush=True)
        while True:
            # Parent exit closes the pipe, including while the listener is idle.
            ready, _, _ = select.select([server, sys.stdin.buffer], [], [])
            if sys.stdin.buffer in ready:
                return
            server.handle_request()


if __name__ == "__main__":
    serve()
