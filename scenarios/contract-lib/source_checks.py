"""Extra checks registered only inside the trusted password verifier and smoke processes."""
import base64
import hashlib
import http.client
import re
import time
import uuid

import checks
from checks import check, CODE_RE, expect, expect_status, body_json
from client import Response


def _head(client, path):
    # A HEAD response can declare a Content-Length without sending that body.
    with client._socket(time.monotonic() + client.request_seconds) as sock:
        sock.sendall(f"HEAD {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
        with http.client.HTTPResponse(sock, method="HEAD") as response:
            response.begin()
            return Response(response.status, {k.lower(): v for k, v in response.getheaders()}, b"")


def _private_response(response, *hidden):
    """Inspect headers as well as bodies. Never include a test password in a failure reason."""
    headers = "\n".join(f"{key}: {value}" for key, value in response.headers.items()).encode()
    wire = headers + b"\n" + response.body
    expect(all(value.encode() not in wire for value in hidden), "protected response disclosed private data")
    expect(not re.search(rb'"(?:password(?:[_-]?(?:hash|digest|salt))?|hash|digest|salt)"\s*:',
                         response.body, re.I)
           and not re.search(rb"^(?:x-)?password(?:-?(?:hash|digest|salt))?:", headers, re.I | re.M),
           "protected response contains a credential field")


def _challenge(response, destination, password, attempted=None, status=401):
    expect_status(response, status, "protected access")
    _private_response(response, password, attempted or password, destination.rsplit("/", 1)[1])
    expect(response.header("Location") is None, "protected access returned a Location")
    if status == 401:
        expect("no-store" in (response.header("Cache-Control") or "").lower(), "protected access is cacheable")


def _protected(ctx, password=None):
    password = password or "Example-" + uuid.uuid4().hex
    url = "https://example.org/only/" + uuid.uuid4().hex
    created = ctx.client.post_json("/api/links", {"url": url, "password": password})
    expect_status(created, 201, "create with password")
    _private_response(created, password)
    code = body_json(created)["code"]
    expect(isinstance(code, str) and CODE_RE.fullmatch(code), "invalid protected code")
    return "/" + code, password, url


def _unlocked(response, password, url):
    expect_status(response, 303, "correct password")
    _private_response(response, password)
    expect(response.header("Location") == url, "wrong unlock destination")
    expect("no-store" in (response.header("Cache-Control") or "").lower(), "unlock is cacheable")


def _unlock(ctx, path, password, url):
    _unlocked(ctx.client.post_json(path + "/unlock", {"password": password}), password, url)


@check("s4.guarded_redirect", 4)
def _guarded(ctx):
    path, password, url = _protected(ctx)
    _challenge(ctx.client.get(path), url, password)
    _challenge(_head(ctx.client, path), url, password)
    _challenge(ctx.client.get("/api/links" + path), url, password)
    _challenge(ctx.client.post_json(path + "/unlock", {"password": password + "x"}), url, password)
    _unlock(ctx, path, password, url)
    _challenge(ctx.client.get(path), url, password)
    ctx.state["protected"] = (path, password, url)


def _password_storage(ctx, path, password):
    """Check for plaintext in any table, including bytea and base64 representations."""
    db = ctx.need_db()
    other, _, _ = _protected(ctx, password)
    db.grant_checker()
    expect(not db.rows_containing([password, password.encode().hex(), base64.b64encode(password.encode()).decode()]),
           "reversibly stored password found")
    # The example's binary format also permits a direct check of its salt and work factor.
    # Different storage layouts are permitted by the profile.
    values = db.json("""SELECT json_agg(to_jsonb(l)->>'password_digest') FROM public.links AS l
                         WHERE l.code IN (:'first', :'second')""",
                     variables={"first": path[1:], "second": other[1:]})
    expect(isinstance(values, list) and len(values) == 2, "missing distinct protected links")
    if all(isinstance(v, str) and re.fullmatch(r"\\x[0-9a-f]{96}", v) for v in values):
        digests = [bytes.fromhex(v[2:]) for v in values]
        expect(digests[0][:16] != digests[1][:16], "same password reused a salt")
        for digest in digests:
            expected = hashlib.pbkdf2_hmac("sha256", password.encode(), digest[:16], 600_000)
            expect(digest[16:] == expected, "unexpected password derivation for the example format")


@check("s4.password_bounds", 4)
def _bounds(ctx):
    for password in (None, False, 42, "", " " * 12, "a" * 11, "b" * 129):
        response = ctx.client.post_json("/api/links", {"url": "https://example.org/", "password": password})
        expect_status(response, 400, "invalid password")
        if isinstance(password, str) and password.strip():
            _private_response(response, password)
    for size in (12, 128):
        path, password, url = _protected(ctx, (uuid.uuid4().hex * 4)[:size])
        _challenge(ctx.client.get(path), url, password)
        _unlock(ctx, path, password, url)
    if ctx.db is not None:
        _password_storage(ctx, path, password)


@check("s4.attempt_limit", 4)
def _limit(ctx):
    path, password, url = _protected(ctx)
    first = time.monotonic()
    for _ in range(5):
        wrong = "not-the-password"
        _challenge(ctx.client.post_json(path + "/unlock", {"password": wrong}), url, password, wrong)
    last = time.monotonic()
    response = ctx.client.post_json(path + "/unlock", {"password": password})
    _challenge(response, url, password, status=429)
    ctx.state["limited"] = (path, password, url, first, last)


def _protected_restart(ctx):
    path, password, url, first, last = ctx.state["limited"]
    started = time.monotonic()
    response = ctx.client.post_json(path + "/unlock", {"password": password})
    # Bound the server's window using client timestamps. A slow restart can cross
    # the minute boundary, in which case either outcome must still be safe.
    if time.monotonic() < first + 60 or (started < last + 60 and response.status == 429):
        _challenge(response, url, password, status=429)
    else:
        _unlocked(response, password, url)
    path, password, url = ctx.state["protected"]
    _challenge(ctx.client.get(path), url, password)
    _unlock(ctx, path, password, url)


def register_restart():
    original = checks.restart_checks

    def with_passwords(stages):
        return [("s4.protected_restart", 4, _protected_restart), *original(stages)]

    checks.restart_checks = with_passwords
