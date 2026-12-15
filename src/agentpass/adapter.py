"""Guest side of the inference pipe. Sent verbatim to python3 -I -c; stdlib only.

One exchange at a time. Each frame is a big-endian uint32 length and that
many bytes. Guest sends a request body (empty frame cancels); host sends an
HTTP status, then SSE chunks, then an empty frame to release the slot.
"""

import json
import os
import select
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

MAX_REQUEST = 4 * 1024 * 1024


def frame(data):
    return len(data).to_bytes(4) + data


def send(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def receive(size):
    # No read-ahead: select must see the next frame even after a short read.
    data = bytearray()
    while len(data) < size:
        part = os.read(0, size - len(data))
        if not part:
            raise SystemExit
        data.extend(part)
    return bytes(data)


class Adapter(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def headers_for(self, status, content_type):
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self):
        if self.path != "/v1/models":
            return self.send_error(404)
        self.headers_for(200, "application/json")
        model = {"object": "model", "id": self.server.alias}
        self.wfile.write(json.dumps({"object": "list", "data": [model]}).encode())

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send_error(400)
        if not 0 < size <= MAX_REQUEST or "Transfer-Encoding" in self.headers:
            return self.send_error(400)
        body = self.rfile.read(size)
        if len(body) != size:
            return
        send(frame(body))
        started = cancelled = False
        while True:
            # Observe an aborted Pi request even during a cold start, before
            # the first response byte. Drain through the end marker on cancel.
            if not cancelled and self.connection in select.select([0, self.connection], [], [])[0]:
                send(frame(b""))
                cancelled = True
            length = int.from_bytes(receive(4))
            if not length:
                return
            chunk = receive(length)
            if cancelled:
                continue
            try:
                if not started:
                    status = int(chunk)
                    self.headers_for(status, "text/event-stream" if status == 200 else "application/json")
                    started = True
                else:
                    self.wfile.write(chunk)
            except OSError:
                send(frame(b""))
                cancelled = True


def main(port, alias):
    with HTTPServer(("127.0.0.1", port), Adapter) as server:
        server.alias = alias
        send(server.server_port.to_bytes(2))  # Ready, after binding successfully.
        while 0 not in select.select([0, server], [], [])[0]:
            server.handle_request()


if __name__ == "__main__":
    main(int(sys.argv[1]), sys.argv[2])
