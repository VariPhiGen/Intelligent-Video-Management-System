"""A webhook receiver for the E2E stack: keeps what it is sent, says what it got.

J11 approves an item on the Quality page and needs to see what actually left
the appliance: the body, and the headers a real receiver would deduplicate on.
Event integrations refuses loopback targets, so the receiver has to be another
host on the compose bridge, and this is it.

    POST <any path>     store {path, headers, body}; answer 200
    GET  /received      every stored request, oldest first (JSON)
    DELETE /received    forget them (a test's own clean slate)
    GET  /              health

In memory only, and only on the compose bridge (no published port): what is
posted here is test data and dies with the container.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_LOCK = threading.Lock()
_RECEIVED = []
_MAX = 200          # a runaway sender must not grow this without bound


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/received":
            with _LOCK:
                return self._send(200, list(_RECEIVED))
        return self._send(200, {"ok": True})

    def do_DELETE(self):
        if self.path == "/received":
            with _LOCK:
                _RECEIVED.clear()
        return self._send(200, {"ok": True})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        with _LOCK:
            _RECEIVED.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                              "body": body})
            del _RECEIVED[:-_MAX]
        return self._send(200, {"ok": True})

    def log_message(self, fmt, *args):      # one line per request, no bodies
        print(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
