"""Small reproducible loopback workload. No remote target, real account or model."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import tempfile
import threading
from time import perf_counter

from test_workspace import Client, Platform, ROOT, passphrase


def batch(count, operation):
    def timed(i):
        start = perf_counter()
        result = operation(i)
        return 1000 * (perf_counter() - start), result

    start = perf_counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(timed, range(count)))
    elapsed = perf_counter() - start
    ms = sorted(t for t, _ in results)
    stats = {"requests": count, "requestsPerSecond": round(count / elapsed, 1),
             "p50Ms": round(ms[math.ceil(count * .50) - 1], 2),
             "p95Ms": round(ms[math.ceil(count * .95) - 1], 2)}
    return stats, [value for _, value in results]


def measure(server):
    password = passphrase()
    server.accounts.create("benchmark", password, "admin", initial=True, single_account=True)
    creator = Client(server)
    if creator.login("benchmark", password)[0] != 200:
        raise ValueError("Disposable sign-in failed")

    def create(i):
        destination = "https://example.org/item/" + str(i)
        status, headers, _ = creator.call("POST", "/api/links",
            dict(destination=destination, approvedHost="example.org"), form=True)
        if status != 201:
            raise ValueError(f"Create returned {status}")
        return headers["Location"], destination

    def visit(i, method="GET"):
        path, destination = links[i % len(links)]
        status, headers, _ = Client(server).call(method, path)
        if status != 302 or headers["Location"] != destination:
            raise ValueError("Incorrect redirect")

    def stats(_):
        status, _, data = creator.call("GET", "/api/links/stats")
        if status != 200:
            raise ValueError(f"Stats returned {status}")
        return json.loads(data)["redirects"]

    posts, links = batch(24, create)
    if len({p for p, _ in links}) != len(links):
        raise ValueError("Duplicate link")
    heads, _ = batch(24, lambda i: visit(i, "HEAD"))
    if stats(0) != 0:
        raise ValueError("HEAD was counted as a click")
    gets, _ = batch(192, visit)
    reads, observed = batch(40, stats)
    if set(observed) != {192}:
        raise ValueError("Incorrect creator count")
    return {"scope": "One loopback run, four clients per phase, fresh HTTP connections. "
                     "No TLS, external network, cloud capacity, PostgreSQL or availability target.",
            "create": posts, "head": heads, "redirect": gets, "creatorStats": reads,
            "clicksAfterHead": 0, "clicksAfterGet": observed[-1], "failedChecks": 0}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        app = Platform(ROOT, Path(home))
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            print(json.dumps(measure(app), indent=2))
        finally:
            app.shutdown()
            app.close()
            thread.join(5)
