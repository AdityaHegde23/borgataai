"""Logging reverse proxy between Claude Code and Ollama (cache probe, issue #35).

Usage: python proxy.py OUT_DIR [--listen 11435] [--upstream http://127.0.0.1:11434]
Every request body is saved to OUT_DIR/NNN-<path>.json, timing to NNN.meta.json.
Responses (including SSE streams) are relayed chunk by chunk.
"""

from __future__ import annotations

import argparse
import itertools
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOP = {"connection", "keep-alive", "transfer-encoding", "content-length", "host"}
_counter = itertools.count(1)
_lock = threading.Lock()


def make_handler(out: Path, upstream: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

        def _proxy(self) -> None:
            n = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(n) if n else b""
            with _lock:
                idx = next(_counter)
            tag = self.path.split("?")[0].strip("/").replace("/", "_") or "root"
            if body:
                (out / f"{idx:03d}-{tag}.json").write_bytes(body)
            hdrs = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            req = urllib.request.Request(
                upstream + self.path, data=body or None, headers=hdrs, method=self.command
            )
            t0 = time.time()
            first: float | None = None
            try:
                resp = urllib.request.urlopen(req, timeout=3600)
                status = resp.status
            except urllib.error.HTTPError as e:
                resp, status = e, e.code
            self.send_response(status)
            for k, v in resp.headers.items():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            size = 0
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if first is None:
                    first = time.time() - t0
                size += len(chunk)
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            meta = {
                "idx": idx,
                "method": self.command,
                "path": self.path,
                "status": status,
                "start": t0,
                "ttfb_s": first,
                "total_s": time.time() - t0,
                "bytes": size,
            }
            (out / f"{idx:03d}.meta.json").write_text(json.dumps(meta))

        do_POST = _proxy
        do_GET = _proxy

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--listen", type=int, default=11435)
    ap.add_argument("--upstream", default="http://127.0.0.1:11434")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", a.listen), make_handler(out, a.upstream))
    server.serve_forever()


if __name__ == "__main__":
    main()
