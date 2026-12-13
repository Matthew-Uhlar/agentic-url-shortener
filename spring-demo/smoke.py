"""Check a local Spring demo over HTTP. Never contact a redirect destination."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
from time import monotonic, sleep

HOST = "127.0.0.1"
DESTINATION = "https://example.org/spring-demo"
DEFAULT_REQUESTS = 200
DEFAULT_WORKERS = 4


class DemoError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise DemoError(message)


def request(conn, method, path, expected, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    conn.request(method, path, body=data, headers=headers)
    response = conn.getresponse()
    body = response.read(65537)
    require(len(body) <= 65536, "Unexpectedly large response from the local port.")
    require(response.status == expected, f"{method} {path}: expected {expected}, got {response.status}.")
    if expected == 302:
        require(response.getheader("Location") == DESTINATION, "Unexpected redirect destination.")
        if method == "HEAD":
            require(not body, "HEAD returned a body.")
        return None
    try:
        result = json.loads(body)
    except ValueError as exc:
        raise DemoError("Expected JSON from the local Spring demo.") from exc
    require(isinstance(result, dict), "Unexpected JSON from the local Spring demo.")
    return result


def call(port, method, path, expected=200, payload=None):
    conn = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        return request(conn, method, path, expected, payload)
    finally:
        conn.close()


def health(port):
    return call(port, "GET", "/actuator/health").get("status") == "UP"


def clicks(port, code, expected):
    # The writer is asynchronous. Bound the wait and detect dropped or extra events.
    deadline = monotonic() + 10
    while True:
        stats = call(port, "GET", f"/api/links/{code}/stats")
        count = stats.get("totalClicks")
        require(stats.get("code") == code and type(count) is int, "Unexpected click statistics.")
        if count == expected:
            return count
        require(count < expected and monotonic() < deadline,
                f"Expected {expected} recorded clicks but saw {count}.")
        sleep(0.05)


def percentile(ordered, probability):
    return round(ordered[math.ceil(probability * len(ordered)) - 1], 3)


def check(port, requests=DEFAULT_REQUESTS, workers=DEFAULT_WORKERS):
    require(1 <= port <= 65535, "Choose a local port between 1 and 65535.")
    require(1 <= workers <= 16 and workers <= requests <= 2000,
            "Use 1–16 workers and at least one request per worker, up to 2,000 requests.")
    require(health(port), "Spring health did not report UP.")
    error = call(port, "POST", "/api/links", 400, {"url": "not a URL"})
    require(error.get("code") == "invalid_url", "Unexpected invalid URL result.")
    link = call(port, "POST", "/api/links", 201, {"url": DESTINATION})
    code = link.get("code")
    require(isinstance(code, str) and len(code) == 7 and code.isascii() and code.isalnum(),
            "Expected a seven-character Spring short code.")
    require(link.get("shortUrl") == f"http://{HOST}:{port}/{code}", "Unexpected short URL.")
    path = "/" + code
    call(port, "HEAD", path, 302)
    clicks(port, code, 0)
    call(port, "GET", path, 302)
    clicks(port, code, 1)

    def batch(size):
        conn = http.client.HTTPConnection(HOST, port, timeout=5)
        times = []
        try:
            for _ in range(size):
                started = monotonic()
                request(conn, "GET", path, 302)
                times.append((monotonic() - started) * 1000)
            return times
        finally:
            conn.close()

    sizes = [requests // workers + (i < requests % workers) for i in range(workers)]
    start = monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        samples = [value for group in pool.map(batch, sizes) for value in group]
    elapsed = monotonic() - start
    samples.sort()
    total = clicks(port, code, requests + 1)
    require(health(port), "Spring did not remain healthy.")
    return code, {
        "health": "UP", "invalidUrlStatus": 400, "createStatus": 201,
        "headStatus": 302, "warmupGets": 1, "verifiedRedirects": len(samples),
        "workers": workers, "seconds": round(elapsed, 4),
        "redirectsPerSecond": round(len(samples) / elapsed, 1),
        "latencyMs": {f"p{p}": percentile(samples, p / 100) for p in (50, 95, 99)},
        "recordedClicks": total,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--requests", type=int, default=DEFAULT_REQUESTS)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.port, args.requests, args.workers)[1], indent=2))
    except (DemoError, OSError, http.client.HTTPException) as error:
        parser.exit(1, f"Local check failed. Verify the Spring demo is ready. {error}\n")
