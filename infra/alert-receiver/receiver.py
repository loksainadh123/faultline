"""Stands in for the incident agent during `make test-alerts`: accepts
Alertmanager's webhook on :8086/alerts and prints each payload as one line of
JSON, which the test reads from the container's logs. Standard library only."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 (the name http.server calls)
        if self.path != "/alerts":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        print(json.dumps(payload), flush=True)
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass  # only the payloads go to stdout


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8086), Handler).serve_forever()
