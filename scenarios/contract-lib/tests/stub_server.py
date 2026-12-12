"""Minimal in-memory stand-in for the shortener API, for testing the checks only.

It implements the published contract (stages 1-3) closely enough that every check
should pass, with optional deliberate bugs. It is NOT a reference implementation and
is never used to judge candidates.

Run standalone: SERVER_PORT=8080 python3 stub_server.py [--stage N] [--bug NAME]
"""
import argparse
import ipaddress
import json
import os
import re
import secrets
import socket
import string
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BASE = "http://sho.rt"
ALPHABET = string.ascii_letters + string.digits
CODE = re.compile(r"/([0-9A-Za-z]{7})")
CGNAT = ipaddress.ip_network("100.64.0.0/10")
RFC1918 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
ULA = ipaddress.ip_network("fc00::/7")


def now():
    return datetime.now(timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def iso_offset(moment):
    """The same instant written with a +02:00 offset (contract: any ISO-8601 offset)."""
    return moment.astimezone(timezone(timedelta(hours=2))).isoformat()


def parse_iso(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError
    return datetime.fromisoformat(value[:-1] + "+00:00")


def private_host(host):
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[0-9a-fx.]+", host):
            return False
        try:
            ip = ipaddress.ip_address(socket.inet_aton(host))
        except OSError:
            return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip in CGNAT
            or any(ip in n for n in RFC1918) or (ip.version == 6 and ip in ULA))


class Store:
    def __init__(self, stage, bugs):
        self.stage, self.bugs = stage, set(bugs)
        self.links, self.clicks = {}, {}
        self.lock = threading.Lock()


def record(store, code, click):
    """Synchronous by default; 'slow_clicks' writes each click 3 s later (inside the 5 s
    the contract allows); 'double_click' writes it, then a duplicate 2 s later."""
    def later(seconds):
        time.sleep(seconds)
        with store.lock:
            store.clicks[code].append(click)
    if "slow_clicks" in store.bugs:
        threading.Thread(target=later, args=(3,), daemon=True).start()
        return
    with store.lock:
        store.clicks[code].append(click)
    if "double_click" in store.bugs:
        threading.Thread(target=later, args=(2,), daemon=True).start()


def make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body=None, headers=None, ctype="application/json"):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", ctype)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def problem(self, status, title, code=None):
            body = {"type": "about:blank", "title": title, "status": status}
            if code:
                body["code"] = code
            ctype = "application/problem+json"
            if status == 404 and "text_404" in store.bugs:
                ctype = "text/plain"
            if status == 404 and "empty_404" in store.bugs:
                return self.send(404)
            self.send(status, body, ctype=ctype)

        def expiry_on(self):
            return store.stage >= 3 and "no_expiry" not in store.bugs

        def view(self, link):
            body = {k: link[k] for k in ("code", "shortUrl", "url", "createdAt")}
            if self.expiry_on():
                exp = link.get("expiresAt")
                fmt = iso_offset if "offset_expiry" in store.bugs else iso
                body["expiresAt"] = fmt(exp) if exp else None
                body["expired"] = bool(exp and exp <= now())
            return body

        def do_POST(self):
            if self.path != "/api/links":
                return self.problem(404, "Not Found")
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                req = json.loads(raw)
                if not isinstance(req, dict):
                    raise ValueError
            except ValueError:
                return self.problem(400, "Bad Request", "malformed_request")
            url = req.get("url")
            if not isinstance(url, str) or len(url) > 2048:
                return self.problem(400, "Invalid URL", "invalid_url")
            try:
                parts = urlsplit(url)
                host = parts.hostname
            except ValueError:
                return self.problem(400, "Invalid URL", "invalid_url")
            if parts.scheme.lower() not in ("http", "https") or not host:
                return self.problem(400, "Invalid URL", "invalid_url")
            expires = None
            if store.stage >= 3:
                if parts.username is not None or parts.password is not None:
                    return self.problem(400, "Credentials", "credentials_in_url")
                if private_host(host):
                    return self.problem(400, "Private", "private_destination")
                bare = host.rstrip(".")
                if bare == "sho.rt" or bare.endswith(".sho.rt"):
                    return self.problem(400, "Loop", "redirect_loop")
                if self.expiry_on() and req.get("expiresAt") is not None:
                    try:
                        expires = parse_iso(req["expiresAt"])
                    except ValueError:
                        return self.problem(400, "Expiry", "invalid_expiry")
                    if not now() < expires <= now() + timedelta(days=365):
                        return self.problem(400, "Expiry", "invalid_expiry")
            code = "".join(secrets.choice(ALPHABET) for _ in range(7))
            link = {"code": code, "shortUrl": f"{BASE}/{code}", "url": url,
                    "createdAt": iso(now()), "expiresAt": expires}
            with store.lock:
                store.links[code] = link
                store.clicks[code] = []
            location = f"/api/links/{code}"
            if "foreign_location" in store.bugs:
                location = "http://evil.example" + location
            if "absolute_location" in store.bugs:
                location = BASE + location
            self.send(201, self.view(link), {"Location": location})

        def do_GET(self):
            path = self.path
            if path == "/actuator/health":
                return self.send(200, {"status": "UP"})
            if "hang" in store.bugs:
                time.sleep(300)
            m = re.fullmatch(r"/api/links/([^/]+)(/stats)?", path)
            if m:
                link = store.links.get(m.group(1)) if re.fullmatch(r"[0-9A-Za-z]{7}", m.group(1)) else None
                if link is None:
                    return self.problem(404, "Not Found")
                if "count_metadata" in store.bugs and not m.group(2):
                    store.clicks[link["code"]].append((now(), None))
                if not m.group(2):
                    return self.send(200, self.view(link))
                clicks = store.clicks[link["code"]] if store.stage >= 2 else []
                days = {}
                for at, _ in clicks:
                    days[at.date().isoformat()] = days.get(at.date().isoformat(), 0) + 1
                return self.send(200, {
                    "code": link["code"], "totalClicks": len(clicks),
                    "lastClickAt": iso(clicks[-1][0]) if clicks else None,
                    "clicksByDay": [{"date": d, "clicks": n} for d, n in sorted(days.items())]})
            m = CODE.fullmatch(path)
            link = store.links.get(m.group(1)) if m else None
            if link is None:
                return self.problem(404, "Not Found")
            exp = link.get("expiresAt")
            if self.expiry_on() and exp and exp <= now():
                return self.problem(410, "Gone")
            referer = self.headers.get("Referer")
            try:
                ref_host = urlsplit(referer).hostname if referer else None
            except ValueError:
                ref_host = None
            record(store, link["code"], (now(), ref_host))
            headers = {"Location": link["url"]}
            if "no_cache_control" not in store.bugs:
                headers["Cache-Control"] = "no-store"
            self.send(302, None, headers)

    return Handler


def start(stage=3, bugs=(), port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Store(stage, bugs)))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", type=int, default=3)
    parser.add_argument("--bug", action="append", default=[])
    parser.add_argument("--marker", default=None)  # lets tests find this process
    a = parser.parse_args()
    if "hog" in a.bug:  # grows without bound before it ever listens
        hoard = []
        while True:
            hoard.append(bytearray(32 << 20))
    srv = ThreadingHTTPServer(("127.0.0.1", int(os.environ["SERVER_PORT"])),
                              make_handler(Store(a.stage, a.bug)))
    srv.serve_forever()
