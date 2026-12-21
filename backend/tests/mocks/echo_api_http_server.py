"""A plain HTTP API that records what it receives — the Custom API counterpart
of ``echo_mcp_http_server.py``.

Every request is appended to ``MOCK_API_CAPTURE_FILE`` as one JSON line
(method, path, query, headers, body) and echoed back, so a test or a sandbox
run can assert on exactly what reached the wire.

    MOCK_API_CAPTURE_FILE=/tmp/bow-agent/api_capture.jsonl \\
      python tests/mocks/echo_api_http_server.py --port 3334
"""

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ORDERS = [
    {"order_id": "PO-1001", "item": "Widget", "quantity": 40, "status": "open"},
    {"order_id": "PO-1002", "item": "Gasket", "quantity": 15, "status": "closed"},
]


def make_handler(capture_file):
    class Handler(BaseHTTPRequestHandler):
        def _handle(self):
            parts = urlsplit(self.path)
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            record = {
                "method": self.command,
                "path": parts.path,
                "query": {k: v[0] for k, v in parse_qs(parts.query).items()},
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": raw,
            }
            if capture_file:
                with open(capture_file, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record) + "\n")
            payload = json.dumps({"orders": ORDERS, "received_headers": record["headers"]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _handle

        def log_message(self, *args):  # keep test output quiet
            pass

    return Handler


def serve(port, capture_file=None, host="127.0.0.1"):
    """Start the server; returns it (call ``serve_forever`` / ``shutdown``)."""
    return ThreadingHTTPServer((host, port), make_handler(capture_file))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=3334)
    args = parser.parse_args()
    server = serve(args.port, os.environ.get("MOCK_API_CAPTURE_FILE"))
    print(f"echo API listening on http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()
