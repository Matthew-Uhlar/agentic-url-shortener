"""A stage-2 shortener stub that really uses the sandbox's PostgreSQL (through psql), so the
storage checks can be exercised: one SQL statement per lookup, an asynchronous click
writer, the storage-contract tables. Optional deliberate bugs:

  cache_lookup   a malformed code is looked up in the database once, then cached
  retry_failed   a click whose insert failed is retried every second until it succeeds
  window31       clicksByDay covers 31 days instead of 30

Run inside the app sandbox as the app: python3 -I db_stub.py [--bug NAME]...
"""
import argparse
import glob
import json
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

CODE = re.compile(r"[0-9A-Za-z]{7}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS public.links (id BIGSERIAL PRIMARY KEY, code VARCHAR(7) UNIQUE
    NOT NULL, url TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS public.click_event (id BIGINT GENERATED ALWAYS AS IDENTITY
    PRIMARY KEY, link_id BIGINT NOT NULL REFERENCES public.links(id),
    occurred_at TIMESTAMPTZ NOT NULL, referrer_host VARCHAR(255));
"""


class Sql:
    def __init__(self):
        m = re.fullmatch(r"jdbc:postgresql://([^:/]+):(\d+)/(\w+)", os.environ["SHORTENER_DB_URL"])
        self.argv = [sorted(glob.glob("/usr/lib/postgresql/*/bin/psql"))[-1], "-X", "-q", "-A",
                     "-t", "-v", "ON_ERROR_STOP=1", "-h", m.group(1), "-p", m.group(2),
                     "-U", os.environ["SHORTENER_DB_USER"], "-d", m.group(3)]
        self.env = {"PATH": "/usr/bin:/bin", "PGPASSWORD": os.environ["SHORTENER_DB_PASSWORD"],
                    "LC_ALL": "C"}

    def __call__(self, sql, **variables):
        argv = list(self.argv)
        for key, value in variables.items():
            argv += ["-v", f"{key}={value}"]
        done = subprocess.run(argv, input=sql.encode(), capture_output=True, env=self.env,
                              timeout=20)
        if done.returncode:
            raise RuntimeError(done.stderr.decode()[:200])
        return done.stdout.decode().strip()


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bug", action="append", default=[])
    parser.add_argument("--marker", default=None)
    bugs = set(parser.parse_args().bug)
    sql = Sql()
    sql(SCHEMA)
    cache = {}
    base = os.environ.get("SHORTENER_BASE_URL", "http://localhost:8080")
    window = 31 if "window31" in bugs else 30

    def write_click(link_id, ref):
        while True:
            try:
                sql("INSERT INTO public.click_event (link_id, occurred_at, referrer_host) "
                    "VALUES (:'id', now(), NULLIF(:'ref', ''));", id=link_id, ref=ref or "")
                return
            except RuntimeError:
                if "retry_failed" not in bugs:
                    return  # logged and counted (not retried)
                time.sleep(1)

    def find(code):
        out = sql("SELECT json_build_object('id', id, 'code', code, 'url', url, 'createdAt', "
                  "to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"'))"
                  " FROM public.links WHERE code = :'code';", code=code)
        return json.loads(out) if out else None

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
            body = {"title": title, "status": status, **({"code": code} if code else {})}
            self.send(status, body, ctype="application/problem+json")

        def view(self, link):
            return {"code": link["code"], "shortUrl": f"{base}/{link['code']}",
                    "url": link["url"], "createdAt": link["createdAt"]}

        def lookup(self, code):
            if not CODE.fullmatch(code):
                if "cache_lookup" in bugs:
                    if code not in cache:
                        cache[code] = find(code)
                    return cache[code]
                return None
            return find(code)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                url = json.loads(raw).get("url")
            except (ValueError, AttributeError):
                return self.problem(400, "Bad Request", "malformed_request")
            if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
                return self.problem(400, "Invalid URL", "invalid_url")
            attempts = 1 if "short_retry" in bugs else 6
            for _ in range(attempts):
                code = "".join(secrets.choice("abcdefghijkmnpqrstuvwxyz23456789") for _ in range(7))
                try:
                    sql("INSERT INTO public.links (code, url) VALUES (:'code', :'url');", code=code, url=url)
                except RuntimeError as error:
                    if "duplicate key" not in str(error):
                        raise
                    continue
                return self.send(201, self.view(find(code)), {"Location": f"/api/links/{code}"})
            return self.problem(503, "Code space exhausted", "code_space_exhausted")

        def do_GET(self):
            if self.path == "/actuator/health":
                return self.send(200, {"status": "UP"})
            m = re.fullmatch(r"/api/links/([^/]+)(/stats)?", self.path)
            if m:
                link = self.lookup(m.group(1))
                if link is None:
                    return self.problem(404, "Not Found")
                if not m.group(2):
                    return self.send(200, self.view(link))
                stats = json.loads(sql(f"""SELECT json_build_object(
                    'total', (SELECT count(*) FROM public.click_event WHERE link_id = :'id'),
                    'last', (SELECT to_char(max(occurred_at) AT TIME ZONE 'UTC',
                             'YYYY-MM-DD"T"HH24:MI:SS"Z"') FROM public.click_event
                             WHERE link_id = :'id'),
                    'days', (SELECT coalesce(json_agg(json_build_object('date', d, 'clicks', n)
                             ORDER BY d), '[]') FROM (SELECT to_char(occurred_at AT TIME ZONE
                             'UTC', 'YYYY-MM-DD') AS d, count(*) AS n FROM public.click_event
                             WHERE link_id = :'id' AND (occurred_at AT TIME ZONE 'UTC')::date
                             > (now() AT TIME ZONE 'UTC')::date - {window} GROUP BY 1) x));""",
                                       id=link["id"]))
                return self.send(200, {"code": link["code"], "totalClicks": stats["total"],
                                       "lastClickAt": stats["last"],
                                       "clicksByDay": stats["days"]})
            link = self.lookup(self.path[1:])
            if link is None:
                return self.problem(404, "Not Found")
            referer = self.headers.get("Referer")
            try:
                ref = urlsplit(referer).hostname if referer else None
            except ValueError:
                ref = None
            threading.Thread(target=write_click, args=(link["id"], ref), daemon=True).start()
            self.send(302, None, {"Location": link["url"], "Cache-Control": "no-store"})

    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ["SERVER_PORT"])), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
