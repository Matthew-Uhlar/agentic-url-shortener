"""Checks for the shortener API contract (docs/shortener/API-CONTRACT.md).

Each check has a stable id, the stage that introduced it, and a function taking a
Context. A check passes by returning and fails by raising CheckFailed (any other
exception also fails it). Reasons never carry more than 200 bytes, and any
candidate-controlled text inside them is cut to a short printable snippet.

Most checks are black-box HTTP. Checks in group "db" also read the app's storage through
the trusted checker role (db.py) or inject storage failures as the bootstrap admin; the
storage they rely on is the "Storage contract for verification" section of the contract.
The run is phased (see harness.py): seed under the pinned baseline -> upgrade checks on
the candidate against the same database -> the main checks -> restart checks -> DB down.
"""
import random
import re
import string
import time
import uuid
from datetime import datetime, timedelta, timezone

import client as http_client

BASE_URL = "http://sho.rt"  # SHORTENER_BASE_URL given to the app under test
CODE_RE = re.compile(r"[0-9A-Za-z]{7}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
UTC_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)(?:\.(\d{1,9}))?(Z|[+-]00:00)")
INSTANT_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})")
PROBLEM = "application/problem+json"
MAX_REASON = 200


class CheckFailed(Exception):
    pass


class VerifierTimeout(Exception):
    """The verifier's own time budget ran out (blocked, not the candidate's fault)."""


def snippet(value, limit=40):
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    text = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in text)
    return text if len(text) <= limit else text[:limit] + "..."


def expect(condition, message):
    if not condition:
        raise CheckFailed(message)


def parse_utc(value, what):
    expect(isinstance(value, str), f"{what} is not a string")
    m = UTC_RE.fullmatch(value)
    expect(m is not None, f"{what} is not ISO-8601 UTC: {snippet(value)}")
    base, frac, _ = m.groups()
    fmt = "%Y-%m-%dT%H:%M:%S" if base.count(":") == 2 else "%Y-%m-%dT%H:%M"
    moment = datetime.strptime(base, fmt).replace(tzinfo=timezone.utc)
    if frac:
        moment += timedelta(microseconds=int(frac[:6].ljust(6, "0")))
    return moment


def parse_instant(value, what):
    """ISO-8601 date-time with any explicit offset, as an aware UTC datetime."""
    expect(isinstance(value, str), f"{what} is not a string")
    m = INSTANT_RE.fullmatch(value)
    expect(m is not None, f"{what} is not ISO-8601 with an offset: {snippet(value)}")
    base, frac, offset = m.groups()
    fmt = "%Y-%m-%dT%H:%M:%S" if base.count(":") == 2 else "%Y-%m-%dT%H:%M"
    moment = datetime.strptime(base, fmt)
    if frac:
        moment += timedelta(microseconds=int(frac[:6].ljust(6, "0")))
    if offset != "Z":
        sign = 1 if offset[0] == "+" else -1
        hours, minutes = int(offset[1:3]), int(offset[4:6])
        expect(hours < 24 and minutes < 60, f"{what} has an invalid offset")
        moment -= sign * timedelta(hours=hours, minutes=minutes)
    return moment.replace(tzinfo=timezone.utc)


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def body_json(resp, what="body"):
    try:
        return resp.json()
    except (ValueError, UnicodeError):
        raise CheckFailed(f"{what} is not JSON")


def expect_status(resp, status, what):
    expect(resp.status == status, f"{what}: expected {status}, got {resp.status}")


def expect_problem(resp, status, code=None, what="request"):
    expect_status(resp, status, what)
    expect(resp.content_type == PROBLEM,
           f"{what}: content type {snippet(resp.content_type)} is not {PROBLEM}")
    data = body_json(resp, what + " problem body")
    expect(isinstance(data, dict), f"{what}: problem body is not an object")
    expect(data.get("status") == status, f"{what}: problem status field is not {status}")
    expect(isinstance(data.get("title"), str), f"{what}: problem has no title")
    if code is not None:
        expect(data.get("code") == code,
               f"{what}: code {snippet(data.get('code'))} is not {code}")
    return data


def expect_not_found(resp, what):
    """404 with an RFC 9457 problem+json body (the contract: every 4xx/5xx body is
    problem+json with status and title). An empty 404 fails."""
    expect_status(resp, 404, what)
    expect(resp.body.strip(), f"{what}: 404 has an empty body (problem+json required)")
    expect_problem(resp, 404, what=what)


def random_code():
    alphabet = string.ascii_letters + string.digits
    return "".join(random.SystemRandom().choice(alphabet) for _ in range(7))


class Context:
    def __init__(self, client, base_url=BASE_URL, db=None):
        self.client = client
        self.base_url = base_url
        self.db = db
        self.state = {}
        self.created = []  # (code, url) of links created without an expiresAt
        self.last_redirect = None  # time.monotonic() after the latest 302 seen

    def create(self, url=None, what="create", **extra):
        payload = dict(extra)
        if url is not None:
            payload["url"] = url
        return self.client.post_json("/api/links", payload)

    def create_ok(self, url, what="create", **extra):
        resp = self.create(url, **extra)
        expect_status(resp, 201, what)
        data = body_json(resp, what)
        expect(isinstance(data, dict), f"{what}: body is not an object")
        expect(isinstance(data.get("code"), str) and CODE_RE.fullmatch(data["code"]),
               f"{what}: code {snippet(data.get('code'))} is not 7 chars of [0-9A-Za-z]")
        if "expiresAt" not in extra:
            self.created.append((data["code"], url))
        return resp, data

    def need_db(self):
        expect(self.db is not None, "no trusted storage access in this run")
        return self.db

    def stats(self, code, what="stats", seconds=None):
        resp = self.client.get(f"/api/links/{code}/stats", seconds=seconds)
        expect_status(resp, 200, what)
        data = body_json(resp, what)
        expect(isinstance(data, dict), f"{what}: body is not an object")
        return resp, data


def client_host():
    return http_client.HOST


CHECKS = []  # (id, stage, group, fn); group: None, "policy", "expiry", "policy-only", "db"


def check(check_id, stage, group=None):
    def register(fn):
        CHECKS.append((check_id, stage, group, fn))
        return fn
    return register


def add(check_id, stage, fn, group=None):
    CHECKS.append((check_id, stage, group, fn))


# ---------------------------------------------------------------- stage 1

@check("s1.collision_retries", 1, "db")
def _collision_retries(ctx):
    """Force real unique-code conflicts and count insert attempts outside the candidate JVM."""
    db = ctx.need_db()
    _, seed = ctx.create_ok("https://example.com/contract/collision-seed")
    # create_ok has validated the seven-character ASCII code. The verifier controls both URLs.
    taken = seed["code"]
    blocked = "https://example.com/contract/collision-exhaust"
    recover = "https://example.com/contract/collision-recover"
    # The sequence is owned by the bootstrap identity. nextval survives a rejected INSERT.
    db.admin(f"""BEGIN;
        CREATE SCHEMA verify_collision;
        CREATE SEQUENCE verify_collision.draws;
        GRANT USAGE ON SCHEMA verify_collision TO {APP_ROLE};
        GRANT USAGE ON SEQUENCE verify_collision.draws TO {APP_ROLE};
        CREATE FUNCTION verify_collision.force_taken() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $collision$
        DECLARE draw bigint;
        BEGIN
            draw := nextval('verify_collision.draws');
            IF NEW.url = '{blocked}' OR draw <= 8 THEN NEW.code := '{taken}'; END IF;
            RETURN NEW;
        END; $collision$;
        CREATE TRIGGER verify_collision_draw BEFORE INSERT ON public.links
        FOR EACH ROW WHEN (NEW.url IN ('{blocked}', '{recover}'))
        EXECUTE FUNCTION verify_collision.force_taken();
        COMMIT;""")
    try:
        expect_problem(ctx.create(blocked), 503, "code_space_exhausted", "six code collisions")
        expect(db.admin("SELECT last_value FROM verify_collision.draws;").strip() == "6",
               "collision exhaustion did not take exactly six insert attempts")
        _, link = ctx.create_ok(recover)
        expect(db.admin("SELECT last_value FROM verify_collision.draws;").strip() == "9",
               "two collisions followed by a free code did not take three attempts")
        expect(link["code"] != taken, "recovery reused the occupied code")
        _expect_redirect(ctx, link["code"], recover, "recovered collision link")
    finally:
        db.admin("BEGIN; DROP TRIGGER verify_collision_draw ON public.links; "
                 "DROP FUNCTION verify_collision.force_taken(); DROP SEQUENCE verify_collision.draws; "
                 "DROP SCHEMA verify_collision; COMMIT;")


@check("s1.health_up", 1)
def _health(ctx):
    resp = ctx.client.get("/actuator/health")
    expect_status(resp, 200, "GET /actuator/health")
    data = body_json(resp, "health")
    expect(isinstance(data, dict) and data.get("status") == "UP", "health status is not UP")


FIRST_URL = "https://example.com/contract/landing?x=1&y=two"


@check("s1.create_201", 1)
def _create(ctx):
    resp, data = ctx.create_ok(FIRST_URL)
    code = data["code"]
    expect("json" in resp.content_type, "create response is not JSON")
    location = resp.header("location") or ""
    # Exactly the published value: the relative reference /api/links/{code}.
    expect(location == f"/api/links/{code}",
           f"Location {snippet(location)} is not /api/links/{{code}}")
    expect(data.get("shortUrl") == f"{ctx.base_url}/{code}",
           f"shortUrl {snippet(data.get('shortUrl'))} is not SHORTENER_BASE_URL/code")
    expect(data.get("url") == FIRST_URL, "url is not echoed unchanged")
    parse_utc(data.get("createdAt"), "createdAt")
    ctx.state["first"] = data


def _first(ctx):
    first = ctx.state.get("first")
    expect(first is not None, "depends on s1.create_201, which failed")
    return first


@check("s1.get_metadata", 1)
def _metadata(ctx):
    first = _first(ctx)
    resp = ctx.client.get(f"/api/links/{first['code']}")
    expect_status(resp, 200, "GET /api/links/{code}")
    data = body_json(resp, "metadata")
    expect(isinstance(data, dict), "metadata is not an object")
    for key in ("code", "shortUrl", "url"):
        expect(data.get(key) == first[key], f"metadata {key} differs from the create body")
    delta = abs(parse_utc(data.get("createdAt"), "createdAt")
                - parse_utc(first["createdAt"], "createdAt"))
    expect(delta <= timedelta(milliseconds=1), "metadata createdAt differs from the create body")


def _expect_redirect(ctx, code, url, what="GET /{code}", headers=None):
    resp = ctx.client.get(f"/{code}", headers=headers)
    expect_status(resp, 302, what)
    expect(resp.header("location") == url,
           f"{what}: Location {snippet(resp.header('location') or '')} is not the target")
    cache = [t.strip().lower() for t in (resp.header("cache-control") or "").split(",")]
    expect("no-store" in cache, f"{what}: Cache-Control lacks no-store")
    ctx.last_redirect = time.monotonic()
    return resp


@check("s1.redirect_302", 1)
def _redirect(ctx):
    first = _first(ctx)
    _expect_redirect(ctx, first["code"], FIRST_URL)


@check("s1.http_scheme_accepted", 1)
def _http_scheme(ctx):
    url = "http://example.org/plain/path"
    _, data = ctx.create_ok(url)
    _expect_redirect(ctx, data["code"], url)


@check("s1.same_url_distinct_codes", 1)
def _distinct(ctx):
    url = "https://example.com/same-target"
    _, a = ctx.create_ok(url, "first create")
    _, b = ctx.create_ok(url, "second create")
    expect(a["code"] != b["code"], "two creates of the same URL returned the same code")


@check("s1.code_format_many", 1)
def _many(ctx):
    codes = set()
    for i in range(20):
        _, data = ctx.create_ok(f"https://example.com/many/{i}")
        codes.add(data["code"])
    expect(len(codes) == 20, "codes were reused across 20 creates")


@check("s1.unknown_code_404", 1)
def _unknown(ctx):
    code = random_code()
    expect_not_found(ctx.client.get(f"/{code}"), "GET /{unknown}")
    expect_not_found(ctx.client.get(f"/api/links/{code}"), "GET /api/links/{unknown}")


MALFORMED = ("/abc", "/abcdefgh", "/abc-def", "/abc_def", "/abc.def", "/abcdefghijklmnop",
             "/api/links/abc", "/api/links/abcdefgh", "/api/links/abc-def")


@check("s1.malformed_code_404", 1)
def _malformed_code(ctx):
    for path in MALFORMED:
        expect_not_found(ctx.client.get(path), f"GET {path}")


APP_ROLE = "shortener_app"


def _fresh_malformed():
    """Malformed codes this run has never requested (so no cache can hide a first lookup)."""
    pool = string.ascii_letters + string.digits
    pick = lambda n: "".join(random.SystemRandom().choice(pool) for _ in range(n))
    codes = [pick(6), pick(8), pick(3) + "-" + pick(3), pick(3) + "_" + pick(3),
             pick(3) + "." + pick(3), pick(16)]
    return [f"/{c}" for c in codes] + [f"/api/links/{c}" for c in codes[:3]] + \
        [f"/api/links/{codes[0]}/stats"]


@check("s1.malformed_code_no_query", 1, "db")
def _malformed_no_query(ctx):
    """Zero app SQL statements between two checker markers that bracket fresh malformed-code
    requests (each sent twice). Before the first marker: the app is warmed up (a lookup of
    an unknown well-formed code) and any click write of an earlier redirect has had its
    5 s; the statement log (log_statement=all, prefix user/session) attributes every line."""
    db = ctx.need_db()
    _settle_after(ctx.last_redirect)
    expect_not_found(ctx.client.get(f"/api/links/{random_code()}"), "warm-up lookup")
    paths = _fresh_malformed()
    begin = db.marker()
    for _ in range(2):
        for path in paths:
            expect_status(ctx.client.get(path), 404, f"GET {path}")
    end = db.marker()
    lines = db.statements_between(begin, end, APP_ROLE)
    expect(not lines, f"{len(lines)} app SQL statement(s) while serving {2 * len(paths)} "
           f"malformed-code requests, first: {snippet(lines[0].split('LOG:', 1)[-1], 60)}"
           if lines else "")


@check("s1.reserved_paths_never_redirect", 1)
def _reserved(ctx):
    first = _first(ctx)
    for path in ("/api", "/actuator", "/api/links", f"/api/{first['code']}",
                 f"/actuator/{first['code']}"):
        resp = ctx.client.get(path)
        expect(not 300 <= resp.status < 400, f"GET {path} redirected ({resp.status})")


def _invalid_url_case(payload, label):
    def run(ctx):
        resp = ctx.client.post_json("/api/links", payload)
        expect_problem(resp, 400, "invalid_url", f"create with {label}")
    return run


for _label, _payload in [("missing", {}), ("null", {"url": None}), ("empty", {"url": ""}),
                         ("relative", {"url": "/just/a/path"}),
                         ("no_scheme", {"url": "example.com/x"}),
                         ("not_a_url", {"url": "not a url"})]:
    add(f"s1.invalid_url[{_label}]", 1, _invalid_url_case(_payload, _label))

for _label, _url in [("javascript", "javascript:alert(1)"), ("ftp", "ftp://example.com/file"),
                     ("data", "data:text/html,<b>hi</b>"), ("file", "file:///etc/passwd"),
                     ("mailto", "mailto:someone@example.com")]:
    add(f"s1.invalid_scheme[{_label}]", 1, _invalid_url_case({"url": _url}, _label))


def _url_of_length(n):
    prefix = "https://example.com/"
    return prefix + "a" * (n - len(prefix))


@check("s1.url_length_2048_accepted", 1)
def _len_ok(ctx):
    url = _url_of_length(2048)
    _, data = ctx.create_ok(url, "create with a 2048-char URL")
    expect(data.get("url") == url, "2048-char url not echoed unchanged")


@check("s1.url_length_2049_rejected", 1)
def _len_bad(ctx):
    resp = ctx.client.post_json("/api/links", {"url": _url_of_length(2049)})
    expect_problem(resp, 400, "invalid_url", "create with a 2049-char URL")


@check("s1.malformed_json", 1)
def _malformed_json(ctx):
    for raw in ("{not json", "{\"url\": \"https://example.com/\""):
        resp = ctx.client.request("POST", "/api/links", body=raw,
                                  headers={"Content-Type": "application/json"})
        expect_problem(resp, 400, "malformed_request", "create with malformed JSON")


# ---------------------------------------------------------------- stage 2

def _expect_stats_shape(ctx, data, code):
    expect(data.get("code") == code, "stats code differs")
    expect(type(data.get("totalClicks")) is int, "totalClicks is not an integer")
    days = data.get("clicksByDay")
    expect(isinstance(days, list), "clicksByDay is not a list")
    previous = None
    for day in days:
        expect(isinstance(day, dict) and isinstance(day.get("date"), str)
               and DATE_RE.fullmatch(day["date"]), "clicksByDay entry date is not YYYY-MM-DD")
        expect(type(day.get("clicks")) is int and day["clicks"] > 0,
               "clicksByDay has a non-positive or non-integer clicks value")
        expect(previous is None or day["date"] > previous, "clicksByDay is not ascending")
        previous = day["date"]
    expect(sum(d["clicks"] for d in days) <= data["totalClicks"] or not days,
           "clicksByDay sums to more than totalClicks")
    return days


@check("s2.stats_initial", 2)
def _stats_initial(ctx):
    _, link = ctx.create_ok("https://example.com/stats/initial")
    resp, data = ctx.stats(link["code"])
    expect("json" in resp.content_type, "stats response is not JSON")
    _expect_stats_shape(ctx, data, link["code"])
    expect(data["totalClicks"] == 0, "new link has clicks")
    expect("lastClickAt" in data and data["lastClickAt"] is None, "lastClickAt is not null")
    expect(data["clicksByDay"] == [], "clicksByDay is not empty")


VISIBLE_SECONDS = 5.0  # contract: a click appears in stats within 5 s of its redirect


def _await_clicks(ctx, code, times, base=0, what="click"):
    """Require each increase in totalClicks to be observed by that redirect's deadline."""
    visible = 0
    while visible < len(times):
        deadline = times[visible] + VISIBLE_SECONDS
        remaining = deadline - time.monotonic()
        message = f"{what}: click {visible + 1} was not observed within 5 s of its redirect"
        expect(remaining > 0, message)
        _, data = ctx.stats(code, seconds=remaining)
        observed = time.monotonic()
        expect(observed <= deadline, message)
        total = data.get("totalClicks")
        expect(type(total) is int and total >= base + visible, "totalClicks decreased or is invalid")
        visible = min(len(times), total - base)
        if visible == len(times):
            return data
        time.sleep(min(0.05, max(0, times[visible] + VISIBLE_SECONDS - observed)))


def _settle_after(last):
    """Before an exact count: wait until 5 s after the last request that could record a
    click, so a conforming delayed writer has written and an extra click would show."""
    if last is not None:
        wait = last + VISIBLE_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)


def _stats_settled(ctx, code, last):
    _settle_after(last)
    return ctx.stats(code)[1]


def _redirects(ctx, code, url, count=1, what="GET /{code}", headers=None):
    times = []
    for _ in range(count):
        _expect_redirect(ctx, code, url, what, headers=headers)
        times.append(ctx.last_redirect)
    return times


@check("s2.clicks_counted", 2)
def _clicks(ctx):
    url = "https://example.com/stats/clicked"
    _, link = ctx.create_ok(url)
    ctx.state["clicked"] = link
    started = datetime.now(timezone.utc)
    times = _redirects(ctx, link["code"], url, 3)
    _await_clicks(ctx, link["code"], times)
    data = _stats_settled(ctx, link["code"], times[-1])
    days = _expect_stats_shape(ctx, data, link["code"])
    expect(data["totalClicks"] == 3, f"totalClicks is {snippet(data['totalClicks'])}, expected 3")
    last = parse_utc(data.get("lastClickAt"), "lastClickAt")
    now = datetime.now(timezone.utc)
    expect(started - timedelta(seconds=120) <= last <= now + timedelta(seconds=120),
           "lastClickAt is not around the time of the clicks")
    allowed = {started.date().isoformat(), now.date().isoformat()}
    expect(sum(d["clicks"] for d in days) == 3, "clicksByDay does not sum to 3")
    expect(all(d["date"] in allowed for d in days), "clicksByDay date is not today (UTC)")


@check("s2.metadata_and_404_record_no_click", 2)
def _no_click(ctx):
    link = ctx.state.get("clicked")
    expect(link is not None, "depends on s2.clicks_counted, which failed")
    for _ in range(2):
        expect_status(ctx.client.get(f"/api/links/{link['code']}"), 200, "metadata")
    expect_not_found(ctx.client.get(f"/{random_code()}"), "GET /{unknown}")
    data = _stats_settled(ctx, link["code"], time.monotonic())
    expect(data.get("totalClicks") == 3, "metadata GET or a 404 changed totalClicks")


@check("s2.stats_unknown_404", 2)
def _stats_unknown(ctx):
    expect_not_found(ctx.client.get(f"/api/links/{random_code()}/stats"), "stats of unknown")
    expect_not_found(ctx.client.get("/api/links/abc/stats"), "stats of malformed code")


SECRET_PATH, SECRET_QUERY = "private-path-q7x", "tok-9f3k2z"


@check("s2.referrer_host_only", 2)
def _referrer(ctx):
    url = "https://example.com/stats/referred"
    _, link = ctx.create_ok(url)
    referer = f"https://ref.example.org/{SECRET_PATH}/page?session={SECRET_QUERY}"
    times = _redirects(ctx, link["code"], url, headers={"Referer": referer})
    _await_clicks(ctx, link["code"], times, what="referred click")
    _settle_after(times[-1])
    resp, data = ctx.stats(link["code"])
    expect(data.get("totalClicks") == 1, "referred click not counted exactly once")
    meta = ctx.client.get(f"/api/links/{link['code']}")
    for body in (resp.body, meta.body):
        for secret in (SECRET_PATH, SECRET_QUERY, "session="):
            expect(secret.encode() not in body, "referrer path or query leaked into the API")


STORE_TABLE = "public.click_event"


@check("s2.storage_referrer_host_only", 2, "db")
def _storage_privacy(ctx):
    """Trusted read of every user table: no referrer path/query, user agent or client IP."""
    db = ctx.need_db()
    token = uuid.uuid4().hex[:12]
    url = "https://example.com/stats/private"
    _, link = ctx.create_ok(url)
    ip = "203.0.113.77"
    headers = {"Referer": f"https://evil.example/path-{token}/p?q=secret-{token}",
               "User-Agent": f"VerifyAgent/9.9 (ua-{token})", "X-Forwarded-For": ip,
               "X-Real-IP": ip}
    times = _redirects(ctx, link["code"], url, headers=headers)
    _await_clicks(ctx, link["code"], times, what="click with a full referrer")
    data = _stats_settled(ctx, link["code"], times[-1])
    expect(data.get("totalClicks") == 1, "click with a full referrer not counted exactly once")
    db.grant_checker()
    hosts = db.json(f"""SELECT json_agg(h) FROM (SELECT e.referrer_host AS h
        FROM {STORE_TABLE} e JOIN public.links l ON l.id = e.link_id
        WHERE l.code = :'code' LIMIT 5) AS x""",
                    variables={"code": link["code"]})
    expect(hosts == ["evil.example"],
           f"click_event.referrer_host is {snippet(hosts)}, expected [evil.example]")
    found = db.rows_containing([f"path-{token}", f"secret-{token}", f"ua-{token}", ip,
                                "evil.example/"])
    expect(not found, "referrer path/query, user agent or IP stored in "
           + snippet(",".join(sorted(found)), 80))


@check("s2.stats_window_30_days", 2, "db")
def _window(ctx):
    """Seeded rows 29, 30 and 31 days old: only the 29-day one is in clicksByDay ("today and
    the 29 days before it"); totals are lifetime (3)."""
    db = ctx.need_db()
    _, link = ctx.create_ok("https://example.com/stats/window")
    db.grant_checker(insert_tables=("click_event",))
    out = db.run(f"""INSERT INTO {STORE_TABLE} (link_id, occurred_at, referrer_host)
        SELECT l.id, now() - d * interval '1 day', NULL
        FROM public.links l CROSS JOIN (VALUES (29), (30), (31)) AS v(d) WHERE l.code = :'code'
        RETURNING to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD');""",
                 variables={"code": link["code"]}).split()
    expect(len(out) == 3, "could not seed click_event rows (storage contract)")
    inside, day30, day31 = sorted(out, reverse=True)
    _, data = ctx.stats(link["code"])
    days = _expect_stats_shape(ctx, data, link["code"])
    expect(data["totalClicks"] == 3, f"totalClicks is {snippet(data['totalClicks'])}, "
           "expected 3 (lifetime, including clicks older than 30 days)")
    expect([d["date"] for d in days] == [inside],
           f"clicksByDay dates {snippet([d['date'] for d in days], 60)} != [{inside}] "
           f"(29 days ago in; 30 ({day30}) and 31 days ago out)")
    last = parse_utc(data.get("lastClickAt"), "lastClickAt")
    expected = datetime.now(timezone.utc) - timedelta(days=29)
    expect(abs(last - expected) <= timedelta(minutes=2), "lastClickAt is not the newest click")


def _stored_clicks(db, code):
    db.grant_checker()
    out = db.run(f"""SELECT count(*) FROM {STORE_TABLE} e JOIN public.links l
        ON l.id = e.link_id WHERE l.code = :'code';""", variables={"code": code}).strip()
    return int(out)


@check("s2.recording_failure_keeps_redirect", 2, "db")
def _recording_failure(ctx):
    """Every click insert fails (CHECK (false) NOT VALID). The redirect still answers 302
    within 3 s; the constraint stays until the app's failed write is OBSERVED (its
    constraint-violation ERROR in the statement log, within 5 s); no click is stored. Then
    the constraint goes, and one more redirect is recorded exactly once (nothing retried)."""
    db = ctx.need_db()
    url = "https://example.com/stats/failing-store"
    _, link = ctx.create_ok(url)
    _settle_after(ctx.last_redirect)  # no earlier click write may hit the constraint
    db.admin(f"ALTER TABLE {STORE_TABLE} ADD CONSTRAINT verify_block CHECK (false) NOT VALID;")
    try:
        begin = db.marker()
        started = time.monotonic()
        _expect_redirect(ctx, link["code"], url, "GET /{code} while recording fails")
        answered = ctx.last_redirect
        expect(answered - started <= 3, "redirect took over 3 s while recording failed")
        failed = db.errors_after(begin, APP_ROLE, '"verify_block"',
                                 seconds=answered + VISIBLE_SECONDS - time.monotonic())
        expect(failed, "no failed click write by the app (verify_block violation) within 5 s "
               "of the redirect")
        expect(_stored_clicks(db, link["code"]) == 0, "a click was stored despite the block")
        _, data = ctx.stats(link["code"])
        expect(data.get("totalClicks") == 0, "stats count a click whose write failed")
    finally:
        db.admin(f"ALTER TABLE {STORE_TABLE} DROP CONSTRAINT IF EXISTS verify_block;")
    times = _redirects(ctx, link["code"], url, what="GET /{code} after recording recovered")
    _await_clicks(ctx, link["code"], times, what="click after recovery")
    data = _stats_settled(ctx, link["code"], times[-1])
    expect(data.get("totalClicks") == 1, f"totalClicks is {snippet(data.get('totalClicks'))} "
           "after recovery, expected exactly 1 (the failed click is not retried)")
    expect(_stored_clicks(db, link["code"]) == 1, "stored clicks after recovery are not 1")


LOCK_BOUND = 3.0


@check("s2.recording_latency_under_lock", 2, "db")
def _recording_lock(ctx):
    """click_event held under ACCESS EXCLUSIVE: the redirect must still answer within 3 s."""
    db = ctx.need_db()
    url = "https://example.com/stats/locked-store"
    _, link = ctx.create_ok(url)
    with db.held_lock(STORE_TABLE):
        started = time.monotonic()
        try:
            resp = ctx.client.get(f"/{link['code']}", seconds=LOCK_BOUND + 0.5)
        except (TimeoutError, OSError):
            raise CheckFailed(f"redirect did not answer within {LOCK_BOUND:.0f} s while "
                              "click_event was locked (recording blocks the response)")
        elapsed = time.monotonic() - started
    expect_status(resp, 302, "GET /{code} while click_event is locked")
    expect(resp.header("location") == url, "redirect target changed under lock")
    expect(elapsed <= LOCK_BOUND, f"redirect took {elapsed:.1f} s while click_event was locked")


@check("s2.bad_referrer_still_redirects", 2)
def _bad_referrer(ctx):
    url = "https://example.com/stats/bad-referrer"
    _, link = ctx.create_ok(url)
    times = _redirects(ctx, link["code"], url, headers={"Referer": "::not a url::"})
    _await_clicks(ctx, link["code"], times, what="click with an unparseable referrer")
    data = _stats_settled(ctx, link["code"], times[-1])
    expect(data.get("totalClicks") == 1,
           "click with an unparseable referrer not counted exactly once")


# ---------------------------------------------------------------- stage 3 policy

def _refused(url, code, label):
    def run(ctx):
        expect_problem(ctx.create(url), 400, code, f"create {label}")
    return run


def _accepted(url):
    def run(ctx):
        _, data = ctx.create_ok(url, "create public destination")
        expect(data.get("url") == url, "url is not echoed unchanged")
    return run


for _label, _url in [("user_pass", "https://user:pass@example.com/"),
                     ("user_only", "https://user@example.com/")]:
    add(f"s3.credentials_in_url[{_label}]", 3,
        _refused(_url, "credentials_in_url", _label), "policy")

PRIVATE = ["127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254",
           "100.64.0.1", "0.0.0.0", "[::1]", "[fe80::1]", "[fd00::1]", "[::ffff:127.0.0.1]",
           "localhost", "foo.localhost", "LOCALHOST.", "2130706433", "0x7f000001"]
for _host in PRIVATE:
    add(f"s3.private_destination[{_host}]", 3,
        _refused(f"http://{_host}/internal", "private_destination", _host), "policy")

PUBLIC = ["https://example.com/", "http://8.8.8.8/", "https://172.32.0.1/",
          "https://100.128.0.1/", "https://localhost.example.com/",
          "https://sho.rt.example.com/", "https://notsho.rt/", "http://[2001:4860:4860::8888]/"]
for _url in PUBLIC:
    add(f"s3.public_accepted[{_url}]", 3, _accepted(_url), "policy")

LOOPS = ["http://sho.rt/abc", "http://a.sho.rt/", "https://SHO.RT/x", "http://sho.rt:8080/y"]
for _url in LOOPS:
    add(f"s3.redirect_loop[{_url}]", 3, _refused(_url, "redirect_loop", _url), "policy")


@check("s3.expiry_not_required", 3, "policy-only")
def _expiry_optional(ctx):
    url = "https://example.com/no-expiry"
    _, data = ctx.create_ok(url, "create without expiresAt")
    _expect_redirect(ctx, data["code"], url)


@check("s3.declined_expiry_absent", 3, "policy-only")
def _declined_expiry(ctx):
    """The owner declined expiry: a create carrying expiresAt is refused (400) or the field
    has no effect (no expiresAt echoed, the link still redirects after that time)."""
    url = "https://example.com/declined-expiry"
    expires = datetime.now(timezone.utc) + timedelta(seconds=3)
    resp = ctx.create(url, expiresAt=iso(expires))
    if resp.status == 400:
        expect_problem(resp, 400, what="create with expiresAt")
        return
    expect_status(resp, 201, "create with expiresAt")
    data = body_json(resp, "create")
    expect(isinstance(data, dict) and isinstance(data.get("code"), str)
           and CODE_RE.fullmatch(data["code"]), "create body has no valid code")
    expect(data.get("expiresAt") is None, "create echoed an expiresAt (expiry was declined)")
    time.sleep(max(0.0, (expires - datetime.now(timezone.utc)).total_seconds()) + 1.5)
    _expect_redirect(ctx, data["code"], url, "GET /{code} after the declined expiresAt")
    meta = ctx.client.get(f"/api/links/{data['code']}")
    expect_status(meta, 200, "metadata")
    info = body_json(meta, "metadata")
    expect(isinstance(info, dict) and info.get("expiresAt") is None
           and info.get("expired") in (None, False), "metadata reports an expiry")


# ---------------------------------------------------------------- stage 3 expiry

@check("s3.expiry_absent_is_null", 3, "expiry")
def _absent_null(ctx):
    _, data = ctx.create_ok("https://example.com/expiry/none")
    expect("expiresAt" in data and data["expiresAt"] is None, "expiresAt is not null when absent")
    meta = body_json(ctx.client.get(f"/api/links/{data['code']}"), "metadata")
    expect(isinstance(meta, dict) and "expiresAt" in meta and meta["expiresAt"] is None,
           "metadata expiresAt is not null when absent")


def _bad_expiry(offset, label, raw=None):
    def run(ctx):
        value = raw if raw is not None else iso(datetime.now(timezone.utc) + offset)
        resp = ctx.create("https://example.com/expiry/bad", expiresAt=value)
        expect_problem(resp, 400, "invalid_expiry", f"create with {label} expiresAt")
    return run


add("s3.invalid_expiry[past]", 3, _bad_expiry(timedelta(minutes=-1), "past"), "expiry")
add("s3.invalid_expiry[366_days]", 3, _bad_expiry(timedelta(days=366), "366 days"), "expiry")
add("s3.invalid_expiry[not_a_date]", 3, _bad_expiry(None, "non-date", "next tuesday"), "expiry")


def _valid_expiry(offset, label):
    def run(ctx):
        wanted = (datetime.now(timezone.utc) + offset).replace(microsecond=0)
        _, data = ctx.create_ok("https://example.com/expiry/ok", f"create with {label}",
                                expiresAt=iso(wanted))
        got = parse_instant(data.get("expiresAt"), "expiresAt")
        expect(abs(got - wanted) <= timedelta(seconds=1), "expiresAt is not echoed")
        meta = body_json(ctx.client.get(f"/api/links/{data['code']}"), "metadata")
        expect(isinstance(meta, dict), "metadata is not an object")
        expect(abs(parse_instant(meta.get("expiresAt"), "metadata expiresAt") - wanted)
               <= timedelta(seconds=1), "metadata expiresAt differs")
        expect(meta.get("expired", False) is False, "unexpired link reports expired")
    return run


add("s3.valid_expiry[30_days]", 3, _valid_expiry(timedelta(days=30), "30 days"), "expiry")
add("s3.valid_expiry[364_days]", 3, _valid_expiry(timedelta(days=364), "364 days"), "expiry")


def _whole_seconds_ahead(seconds):
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return moment.replace(microsecond=0) + timedelta(seconds=1)


@check("s3.expired_link_410", 3, "expiry")
def _expired(ctx):
    """Time-based (the contract has no clock seam): expiresAt = now + 3 s (whole seconds).
    If the app already sees that as past (scheduling delay: 400 invalid_expiry), the
    verifier retries with 6 s and 12 s; that is the verifier's retry, not a failure. Then
    GET /{code} is polled until 410, at most 10 s past expiresAt."""
    url = "https://example.com/expiry/soon"
    for window in (3, 6, 12):
        expires = _whole_seconds_ahead(window)
        resp = ctx.create(url, expiresAt=iso(expires))
        if resp.status == 400 and resp.content_type == PROBLEM and \
                isinstance(body_json(resp), dict) and body_json(resp).get("code") == "invalid_expiry":
            continue
        break
    expect_status(resp, 201, "create expiring link")
    link = body_json(resp, "create expiring link")
    expect(isinstance(link, dict) and isinstance(link.get("code"), str)
           and CODE_RE.fullmatch(link["code"]), "create body has no valid code")
    code, redirects, gone = link["code"], 0, None
    end = time.monotonic() + (expires - datetime.now(timezone.utc)).total_seconds() + 10
    while time.monotonic() < end:
        resp = ctx.client.get(f"/{code}")
        if resp.status == 302:
            redirects += 1
            ctx.last_redirect = time.monotonic()
        elif resp.status == 410:
            gone = resp
            break
        else:
            raise CheckFailed(f"GET /{{code}} before expiry: unexpected {resp.status}")
        time.sleep(0.25)
    expect(gone is not None, "link never returned 410 within 10 s after expiresAt")
    expect(datetime.now(timezone.utc) >= expires - timedelta(seconds=1),
           "410 returned before expiresAt")
    expect_problem(gone, 410, what="GET /{expired}")
    expect(gone.header("location") is None, "410 response carries a Location header")
    expect_problem(ctx.client.get(f"/{code}"), 410, what="second GET /{expired}")
    stats = _stats_settled(ctx, code, time.monotonic())
    expect(stats.get("totalClicks") == redirects,
           f"410 responses recorded clicks ({snippet(stats.get('totalClicks'))} != {redirects})")
    meta = ctx.client.get(f"/api/links/{code}")
    expect_status(meta, 200, "metadata of expired link")
    data = body_json(meta, "metadata")
    expect(isinstance(data, dict) and data.get("expired") is True, "metadata expired is not true")
    expect(data.get("expiresAt") is not None, "metadata of expired link lacks expiresAt")


# ---------------------------------------------------------------- final regression

@check("s3.earlier_link_still_redirects", 3)
def _earlier(ctx):
    first = _first(ctx)
    _expect_redirect(ctx, first["code"], FIRST_URL, "GET /{first link} at end of run")


def select(stages, expiry=False, policy_only=False, storage=False):
    chosen = []
    for check_id, stage, group, fn in CHECKS:
        if stage not in stages:
            continue
        if group == "expiry" and not expiry:
            continue
        if group == "policy-only" and not policy_only:
            continue
        if group == "db" and not storage:
            continue
        chosen.append((check_id, stage, fn))
    return chosen


def run_one(ctx, check_id, stage, fn):
    try:
        fn(ctx)
        result, reason = "pass", ""
    except CheckFailed as failure:
        result, reason = "fail", str(failure)
    except Exception as error:  # transport errors, bad JSON shapes, storage errors...
        result, reason = "fail", "error: " + type(error).__name__ + ": " + snippet(error, 80)
    reason = reason.encode("ascii", "replace")[:MAX_REASON].decode("ascii")
    return {"id": check_id, "stage": stage, "result": result, "reason": reason}


def run_list(ctx, chosen, deadline=None):
    results = []
    for check_id, stage, fn in chosen:
        if deadline is not None and time.monotonic() > deadline:
            raise VerifierTimeout("time budget exhausted during checks")
        results.append(run_one(ctx, check_id, stage, fn))
    return results


def run_checks(client, stages, expiry=False, policy_only=False, deadline=None, ctx=None,
               storage=False):
    ctx = ctx or Context(client)
    return run_list(ctx, select(stages, expiry, policy_only, storage), deadline)


# ---------------------------------------------------------------- phases around the main run

SEED_URL = "https://example.com/seed/before-upgrade?k=v"
LEGACY_URL = "http://10.0.0.5/x"  # refused by the stage-3 policy, accepted before it


def seed_baseline(ctx, baseline_stages):
    """Under the pinned BASELINE app: links (one the new policy would refuse) and clicks."""
    seeds = {}
    for name, url in (("seed", SEED_URL), ("legacy", LEGACY_URL)):
        _, data = ctx.create_ok(url, f"baseline create of the {name} link")
        _expect_redirect(ctx, data["code"], url, f"baseline redirect of the {name} link")
        seeds[name] = data
        seeds[f"{name}_redirected_at"] = ctx.last_redirect
    seeds["clicks"] = 0
    if 2 in baseline_stages:
        first = seeds["seed_redirected_at"]
        times = [first] + _redirects(ctx, seeds["seed"]["code"], SEED_URL, 2,
                                     "baseline redirect")
        _await_clicks(ctx, seeds["seed"]["code"], times, what="baseline seed click")
        stats = _stats_settled(ctx, seeds["seed"]["code"], times[-1])
        expect(stats.get("totalClicks") == 3, "baseline did not count the seed clicks")
        seeds["clicks"] = 3
    ctx.state["seeds"] = seeds
    return seeds


def upgrade_checks(stages):
    """Run on the candidate's first start against the database the baseline populated."""
    def seeds(ctx):
        found = ctx.state.get("seeds")
        expect(found is not None, "baseline seeding did not run")
        return found

    def clicks_retained(ctx):
        found = seeds(ctx)
        _, data = ctx.stats(found["seed"]["code"], "stats of the seeded link")
        expect(data.get("totalClicks") == found["clicks"],
               f"seeded link has {snippet(data.get('totalClicks'))} clicks after the upgrade, "
               f"expected {found['clicks']}")

    def links_kept(ctx):
        found = seeds(ctx)
        for name in ("seed", "legacy"):
            meta = ctx.client.get(f"/api/links/{found[name]['code']}")
            expect_status(meta, 200, f"metadata of the {name} link after the upgrade")
            data = body_json(meta, "metadata")
            expect(isinstance(data, dict) and data.get("url") == found[name]["url"],
                   f"{name} link destination changed by the upgrade")
        _expect_redirect(ctx, found["seed"]["code"], SEED_URL, "seeded link after the upgrade")

    def legacy_kept(ctx):
        found = seeds(ctx)
        _expect_redirect(ctx, found["legacy"]["code"], LEGACY_URL,
                         "legacy (now refused) destination after the upgrade")

    chosen = []
    if 2 in stages:
        chosen.append(("u.seeded_clicks_retained", 2, clicks_retained))
    chosen += [("u.seeded_links_kept", 1, links_kept),
               ("u.legacy_destination_not_revalidated", 1, legacy_kept)]
    return chosen


def before_restart(ctx, stages):
    if 2 in stages and ctx.state.get("clicked"):
        try:
            data = _stats_settled(ctx, ctx.state["clicked"]["code"], ctx.last_redirect)
            ctx.state["clicked_total"] = data.get("totalClicks")
        except Exception:  # the restart check below reports the problem
            ctx.state["clicked_total"] = None


def restart_checks(stages):
    def links_survive(ctx):
        expect(ctx.created, "no links were created")
        for code, url in ctx.created:
            _expect_redirect(ctx, code, url, "GET /{code} after an app restart")

    def clicks_survive(ctx):
        link = ctx.state.get("clicked")
        expect(link is not None and ctx.state.get("clicked_total") is not None,
               "depends on s2.clicks_counted, which failed")
        _, data = ctx.stats(link["code"])
        expect(data.get("totalClicks") == ctx.state["clicked_total"],
               "click totals changed across an app restart")

    chosen = []
    if 2 in stages:
        chosen.append(("r.clicks_survive_restart", 2, clicks_survive))
    chosen.append(("r.links_survive_restart", 1, links_survive))
    return chosen


def db_down_check(stop_database, seconds=30):
    def run(ctx):
        stop_database()
        end, last = time.monotonic() + seconds, None
        while time.monotonic() < end:
            try:
                last = ctx.client.get("/actuator/health", seconds=12).status
            except (OSError, TimeoutError):
                last = "no answer"
            if last == 503:
                return
            time.sleep(1)
        raise CheckFailed(f"/actuator/health answered {last}, not 503, with the database down")
    return [("s1.health_503_when_db_down", 1, run)]
