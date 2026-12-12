"""The HTTP client is bounded: per-read timeout, whole-request deadline, size caps."""
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import client  # noqa: E402
from client import Client  # noqa: E402


def serve(handler):
    """One-connection-at-a-time raw TCP server running handler(conn)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)

    def loop():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return server


def read_request(conn):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


class ClientTests(unittest.TestCase):
    def client(self, handler, **kw):
        server = serve(handler)
        self.addCleanup(server.close)
        return Client(tcp=("127.0.0.1", server.getsockname()[1]), **kw)

    def test_trickling_response_hits_the_request_deadline(self):
        def trickle(conn):
            read_request(conn)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            try:
                for _ in range(1000):
                    conn.sendall(b"x")  # progress on every read, never finishing
                    time.sleep(0.1)
            except OSError:
                pass
            conn.close()

        c = self.client(trickle, timeout=5, request_seconds=1.5)
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            c.get("/")
        self.assertLess(time.monotonic() - started, 3)

    def test_silent_server_hits_the_read_timeout(self):
        def silent(conn):
            read_request(conn)
            time.sleep(10)
            conn.close()

        c = self.client(silent, timeout=0.5, request_seconds=30)
        started = time.monotonic()
        with self.assertRaises(OSError):
            c.get("/")
        self.assertLess(time.monotonic() - started, 2)

    def test_oversized_body_is_refused(self):
        def big(conn):
            read_request(conn)
            try:
                conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * (client.MAX_BODY + 70000))
            except OSError:
                pass
            conn.close()

        with self.assertRaises(client.ResponseError):
            self.client(big).get("/")

    def test_chunked_and_content_length(self):
        def chunked(conn):
            request = read_request(conn)
            if b"GET /chunked" in request:
                conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
                             b"Content-Type: application/json\r\n\r\n"
                             b"4\r\n{\"a\"\r\n3\r\n: 1\r\n1\r\n}\r\n0\r\n\r\n")
                time.sleep(2)  # complete without waiting for EOF
            else:
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /x\r\nContent-Length: 0\r\n\r\n")
            conn.close()

        c = self.client(chunked, request_seconds=1.5)
        resp = c.get("/chunked")
        self.assertEqual((resp.status, resp.json()), (200, {"a": 1}))
        resp = c.get("/plain")
        self.assertEqual((resp.status, resp.header("Location"), resp.body), (302, "/x", b""))


class FramingTests(unittest.TestCase):
    """Malformed framing fails promptly (< 2 s) instead of spinning inside the parser."""

    def respond(self, raw):
        def handler(conn):
            read_request(conn)
            try:
                conn.sendall(raw)
                time.sleep(5)  # keep the connection open: only parsing can end the request
            except OSError:
                pass
            conn.close()
        server = serve(handler)
        self.addCleanup(server.close)
        cli = Client(tcp=("127.0.0.1", server.getsockname()[1]), timeout=10,
                      request_seconds=20)
        started = time.monotonic()
        with self.assertRaises(client.ResponseError):
            cli.get("/")
        self.assertLess(time.monotonic() - started, 2.0)

    def chunked(self, body):
        return (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + body)

    def test_negative_chunk_size_that_rewinds_the_cursor(self):
        self.respond(self.chunked(b"-6\r\n"))

    def test_signed_or_prefixed_chunk_sizes(self):
        for size in (b"-3", b"+3", b"0x3", b"1_0", b" ", b"g"):
            with self.subTest(size=size):
                self.respond(self.chunked(size + b"\r\nabc\r\n0\r\n\r\n"))

    def test_chunk_data_not_followed_by_crlf(self):
        self.respond(self.chunked(b"5\r\nhelloXX0\r\n\r\n"))

    def test_negative_or_signed_content_length(self):
        for value in (b"-1", b"+3", b"3 3", b"0x10", b""):
            with self.subTest(value=value):
                self.respond(b"HTTP/1.1 200 OK\r\nContent-Length: " + value + b"\r\n\r\nabc")

    def test_valid_chunked_with_extension_and_trailer(self):
        raw = self.chunked(b"3;ext=1\r\nabc\r\n2\r\nde\r\n0\r\nX-T: 1\r\n\r\n")
        body, complete = client._dechunk(raw.split(b"\r\n\r\n", 1)[1])
        self.assertEqual((body, complete), (b"abcde", True))

    def test_parser_terminates_on_every_prefix_of_hostile_input(self):
        data = b"-6\r\n" + b"7fffffff\r\n" + b"-1\r\n" * 50
        for cut in range(len(data) + 1):
            try:
                client._dechunk(data[:cut])
            except client.ResponseError:
                pass


if __name__ == "__main__":
    unittest.main()
