"""Minimal black-box HTTP/1.1 client over raw sockets. Never follows redirects.

Every request sends `Connection: close` and is bounded three ways: a per-read socket
timeout, an overall deadline for the whole request (connect, send, headers and body),
and a size cap on the headers and body. A response that keeps trickling bytes cannot hold
the verifier past the request deadline.
"""
import json
import socket
import time

MAX_HEADERS = 64 * 1024
MAX_BODY = 1024 * 1024
HOST = "localhost"


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers  # lower-case name -> last value
        self.body = body

    def header(self, name):
        return self.headers.get(name.lower())

    @property
    def content_type(self):
        return (self.header("content-type") or "").split(";")[0].strip().lower()

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class ResponseError(IOError):
    pass


HEX_DIGITS = frozenset(b"0123456789abcdefABCDEF")
MAX_CHUNK_LINE = 1024


def _dechunk(data):
    """(body, complete) for a chunked body; raises ResponseError if malformed.

    Strict RFC 9112 framing: the size is unsigned hex (no sign, prefix or separator), every
    chunk's data is followed by CRLF, and the cursor only ever moves forward."""
    out, pos = bytearray(), 0
    while True:
        end = data.find(b"\r\n", pos)
        if end < 0:
            if len(data) - pos > MAX_CHUNK_LINE:
                raise ResponseError("chunk size line too long")
            return bytes(out), False
        digits = data[pos:end].split(b";", 1)[0].rstrip(b" \t")
        if not digits or len(digits) > 8 or not all(c in HEX_DIGITS for c in digits):
            raise ResponseError("bad chunk size")
        size = int(digits, 16)
        start = end + 2
        if size == 0:
            # Optional trailer fields, then an empty line.
            if data[start:start + 2] == b"\r\n":
                return bytes(out), True
            return bytes(out), data.find(b"\r\n\r\n", end) >= 0
        if len(out) + size > MAX_BODY:
            raise ResponseError("response body too large")
        if len(data) < start + size + 2:
            return bytes(out), False
        if data[start + size:start + size + 2] != b"\r\n":
            raise ResponseError("chunk data not terminated by CRLF")
        out += data[start:start + size]
        assert start + size + 2 > pos
        pos = start + size + 2


def _parse(buf, eof):
    """Response once complete, else None."""
    split = buf.find(b"\r\n\r\n")
    if split < 0:
        if len(buf) > MAX_HEADERS:
            raise ResponseError("response headers too large")
        if eof:
            raise ResponseError("connection closed before headers ended")
        return None
    lines = buf[:split].decode("iso-8859-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/1.") or not parts[1].isdigit():
        raise ResponseError("bad status line")
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if not sep:
            raise ResponseError("bad header line")
        headers[name.strip().lower()] = value.strip()
    rest = buf[split + 4:]
    status = int(parts[1])
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body, complete = _dechunk(rest)
        if complete:
            return Response(status, headers, body)
        if eof:
            raise ResponseError("truncated chunked body")
        return None
    if "content-length" in headers:
        value = headers["content-length"]
        if not value or len(value) > 12 or not value.isascii() or not value.isdigit():
            raise ResponseError("bad content-length")
        length = int(value)
        if length > MAX_BODY:
            raise ResponseError("response body too large")
        if len(rest) >= length:
            return Response(status, headers, bytes(rest[:length]))
        if eof:
            raise ResponseError("truncated body")
        return None
    if status in (204, 304) or 100 <= status < 200:
        return Response(status, headers, b"")
    if len(rest) > MAX_BODY:
        raise ResponseError("response body too large")
    return Response(status, headers, bytes(rest)) if eof else None


class Client:
    def __init__(self, tcp=None, unix=None, timeout=10.0, request_seconds=20.0):
        if (tcp is None) == (unix is None):
            raise ValueError("exactly one of tcp or unix")
        self.tcp, self.unix = tcp, unix
        self.timeout, self.request_seconds = timeout, request_seconds

    def _socket(self, end):
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request deadline")
        if self.unix:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            target = self.unix
        else:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            target = tuple(self.tcp)
        try:
            sock.settimeout(min(self.timeout, remaining))
            sock.connect(target)
        except OSError:
            sock.close()
            raise
        return sock

    def request(self, method, path, body=None, headers=None, seconds=None):
        end = time.monotonic() + (seconds if seconds is not None else self.request_seconds)
        hdrs = {"Host": HOST, "Accept": "*/*", "Connection": "close"}
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif isinstance(body, str):
            body = body.encode("utf-8")
        hdrs.update(headers or {})
        if body is not None or method in ("POST", "PUT"):
            hdrs["Content-Length"] = str(len(body or b""))
        head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
        sock = self._socket(end)
        try:
            sock.sendall(head.encode("latin-1") + b"\r\n" + (body or b""))
            buf = bytearray()
            while True:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("request deadline")
                sock.settimeout(min(self.timeout, remaining))
                chunk = sock.recv(65536)
                buf += chunk
                if len(buf) > MAX_HEADERS + MAX_BODY + 65536:
                    raise ResponseError("response too large")
                done = _parse(buf, eof=not chunk)
                if done is not None:
                    return done
        finally:
            sock.close()

    def get(self, path, headers=None, seconds=None):
        return self.request("GET", path, headers=headers, seconds=seconds)

    def post_json(self, path, obj):
        return self.request("POST", path, body=obj)
