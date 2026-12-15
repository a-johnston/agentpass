"""Guest loopback CONNECT adapter, executed as standalone Python. No DNS or policy here."""

import os
import select
import socket
import sys
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer


def send(data):
    sys.stdout.buffer.write(len(data).to_bytes(4) + data)
    sys.stdout.buffer.flush()


def read(size):
    data = bytearray()
    while len(data) < size:
        chunk = os.read(0, size - len(data))
        if not chunk:
            raise SystemExit
        data.extend(chunk)
    return bytes(data)


def upload(conn):
    try:
        while chunk := conn.recv(65536):
            send(chunk)
    except OSError:
        pass
    finally:
        send(b"")


class Connect(BaseHTTPRequestHandler):
    timeout = 30
    rbufsize = 0

    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        authority = self.path.encode("latin1")
        if not 0 < len(authority) <= 257:
            return self.send_error(400)
        send(authority)
        if read(1) != b"Y":
            return self.send_error(403)
        # The two directions are framed independently. Both must see an end
        # marker before reusing the slot, even after a local client disconnects.
        conn = self.connection
        sender = threading.Thread(target=upload, args=(conn,), daemon=True)
        sender.start()
        try:
            with suppress(OSError):
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            while size := int.from_bytes(read(4)):
                data = read(size)
                with suppress(OSError):
                    conn.sendall(data)
        finally:
            with suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
            sender.join(timeout=2)
            if sender.is_alive():
                raise SystemExit


def main(port):
    with HTTPServer(("127.0.0.1", port), Connect) as server:
        sys.stdout.buffer.write(server.server_port.to_bytes(2))
        sys.stdout.buffer.flush()
        while 0 not in select.select([0, server], [], [])[0]:
            server.handle_request()


if __name__ == "__main__":
    main(int(sys.argv[1]))
