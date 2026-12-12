# Shortener API contract

The three [engineering scenarios](../../scenarios/) build this Spring Boot service.
For the corrected analytics behavior, use the [v2 build and tests](../../scenarios/analytics-v2/README.md).
They replay the original tasks, compare the results with the recorded receipts and apply
the correction. The original [contract checks](../../scenarios/contract-lib/)
and their receipts cover the earlier version.
The [reviewer site](../../tools/engineering-workspace/WorkspaceProduct.java) runs a separate
Java product with eight-character codes, process-local links and different API routes.

Stack: Java 21, Spring Boot 4.1.3, PostgreSQL 16, Flyway, plain JDBC (`JdbcClient`).
Module: `shortener/` (its own Maven project, artifact `shortener`, jar
`shortener/target/shortener-0.1.0-SNAPSHOT.jar`, base package `dev.shortener.app`).

## Configuration (environment variables)

| Variable | Meaning | Default |
|---|---|---|
| `SHORTENER_DB_URL` | JDBC URL | required |
| `SHORTENER_DB_USER` / `SHORTENER_DB_PASSWORD` | credentials | `postgres` / empty |
| `SHORTENER_BASE_URL` | public base for `shortUrl` (no trailing slash) | `http://localhost:8080` |
| `SERVER_PORT` | HTTP port | `8080` |

Flyway owns the schema (`shortener/src/main/resources/db/migration`). The app must start
against an empty database.

## Errors

Except for bodyless `HEAD` responses, every 4xx/5xx response, `404` included,
has an RFC 9457 `application/problem+json` body
with at least `status`, `title`, and for validation failures a machine-readable `code`
(listed per endpoint). An empty error body does not conform.

## Stage 1: greenfield `greenfield-shortener-core`

| Method, path | Success | Errors |
|---|---|---|
| `POST /api/links` body `{"url": "<absolute URL>"}` | `201`, `Location: /api/links/{code}` (exactly this relative value), body `{"code","shortUrl","url","createdAt"}` | `400 code=invalid_url` (missing, not absolute, not http/https, longer than 2048 chars); `400 code=malformed_request` (not JSON) |
| `GET /api/links/{code}` | `200` same body as create | `404` unknown code |
| `GET /{code}` | `302 Found`, `Location: <url>`, `Cache-Control: no-store` | `404` unknown code |
| `GET /actuator/health` | `200 {"status":"UP"}` including a DB check | `503` when the DB is down |

- `code`: 7 characters from `[0-9A-Za-z]`, generated with `SecureRandom`, unique (DB unique
  constraint; retry on collision at most 5 times, then `503 code=code_space_exhausted`).
- `shortUrl` = `SHORTENER_BASE_URL + "/" + code`. `createdAt` is ISO-8601 UTC.
- Creating the same URL twice returns two different codes (no dedup; documented trade-off).
- `{code}` paths that do not match `[0-9A-Za-z]{7}` return `404` without a DB query.
- Reserved first segments (`api`, `actuator`) never route to a redirect.

### Internal seam the reviewer-owned tests rely on

The verifier adds its own JUnit tests (`scenarios/contract-lib/reviewer-tests/`) to the
module at `shortener/src/test/java/dev/shortener/reviewer/` (a path candidates may not
write) and requires them to pass. They use only:

- `dev.shortener.app.ShortenerApplication`, the `@SpringBootApplication` class;
- `dev.shortener.app.code.CodeGenerator`, an interface `String next()` that is the only
  source of candidate codes: link creation calls the single `CodeGenerator` bean once per
  attempt (the first try and each retry), so a test can replace the bean
  (`@MockitoBean`) to force collisions; the app must start with the test classpath
  (`spring-boot-starter-test`) and a web server on a random port (`RANDOM_PORT`).

## Stage 2: brownfield `brownfield-click-analytics` (adds to stage 1, changes nothing above)

- Only a successful `GET /{code}` redirect records a click. A `HEAD` probe returns
  the same redirect status and headers without a body or a click.
- Each click stores a link ID, UTC timestamp and optional lowercase HTTP(S) referrer
  hostname. Discard user info, port, path, query and fragment before queuing. Use
  `NULL` for missing or unusable referrers and IP literals, including bracketed IPv6.
  The recorder never collects the visitor's address, cookies or user agent. A hostname
  can still identify an organization or individual.
- A failure to record a click must not fail the redirect (logged and counted instead, not
  retried later), and a slow or blocked click store must not delay it noticeably (the
  verifier allows 3 s).
- Recording may be asynchronous: a click must appear in stats within 5 s of its redirect
  (each click, measured from its own redirect); the verifier reads exact counts only after
  those 5 s, so a late extra or retried click is caught.
  Clicks dropped on queue overflow or at shutdown are counted, not retried. Clicks still
  queued when the process crashes are lost and not counted: the queue is in memory, and
  durable crash-loss accounting is out of scope (documented trade-off).
- `GET /api/links/{code}/stats` -> `200 {"code","totalClicks","lastClickAt","clicksByDay":[{"date":"YYYY-MM-DD","clicks":n}]}`.
  `totalClicks` and `lastClickAt` cover **all** recorded clicks (lifetime); only
  `clicksByDay` is windowed, to the last 30 UTC days (today and the 29 days before it; a
  click 30 days before today is outside),
  days with zero clicks omitted, ascending by date. `lastClickAt` is `null` with no clicks.
  `404` unknown code.
- Unknown or malformed codes, metadata requests and stats reads record no clicks.

**Version history.** The [original replay](../evidence/orchestration/)
counted successful `HEAD` probes and retained IP literals supplied as referrer hosts.
The [analytics correction](../../scenarios/analytics-v2/analytics.patch) applies to new
requests across all three analytics variants. Existing rows and totals remain unchanged.

## Stage 3: ambiguous `ambiguous-safer-links` (normalized form; see the scenario's clarification record)

- Destination policy on create, each refusal `400` with the listed `code`:
  - scheme other than `http`/`https` -> `invalid_url` (unchanged)
  - user info in the URL (`https://user:pass@host/`) -> `credentials_in_url`
  - host is `localhost`, a `*.localhost` name, or an IP literal in loopback, private
    (RFC 1918), link-local, unique-local, unspecified or CGNAT ranges -> `private_destination`
  - host equal to or a subdomain of the service's own host (`SHORTENER_BASE_URL`) -> `redirect_loop`
- Optional `expiresAt` (ISO-8601, must be in the future, at most 365 days ahead, else
  `400 code=invalid_expiry`). Returned in the body (`null` when absent).
- Expired links return `410 Gone` on both `GET` and `HEAD`, without a redirect or click.
  Only `GET` has a problem body. (There is
  no clock seam: the verifier checks this in real time, with a link that expires ~3 s
  after creation, polling until it answers 410.)
  `GET /api/links/{code}` still returns `200` with `expiresAt` and `"expired": true`.
- Existing links created before stage 3 keep working (no expiry, not re-validated).

## Storage contract for verification

The parent-owned verifier also checks storage directly (privacy, the 30-day window, failure
isolation, durability across restart and upgrade), so these tables are part of the contract.
They are what the stage 1 and 2 Flyway migrations (`V1__links.sql`, `V2__click_events.sql`)
create, in schema `public`:

| Table | Columns the verifier relies on |
|---|---|
| `links` (stage 1) | `id BIGINT` primary key, `code VARCHAR(7)` unique, `url TEXT` |
| `click_event` (stage 2) | `link_id BIGINT` referencing `links(id)`, `occurred_at TIMESTAMPTZ`, `referrer_host VARCHAR(255)` (null when there is no usable referrer); one row per recorded click, identity `id` |

- The app connects as `SHORTENER_DB_USER`, a non-superuser role that owns the app's database
  (no CREATEDB/CREATEROLE); migrations must work with that.
- A row the verifier inserts into `click_event` (`link_id`, `occurred_at`, `referrer_host`)
  counts exactly like a recorded click.
- No column of any table may hold a referrer path or query, a user agent or a client IP.
- The verifier makes recording fail (a `NOT VALID CHECK (false)` constraint on `click_event`)
  and slow (an `ACCESS EXCLUSIVE` lock held on `click_event`); redirects must still answer
  `302` within 3 s. While the constraint is in place the app's insert must actually be
  attempted (the verifier waits for that constraint-violation error from the app's role,
  within 5 s), nothing is stored, and the failed click is not retried after recovery.
- A malformed `{code}` causes no SQL statement at all from the app's role, not even a
  first lookup that is cached afterwards.
- Links and clicks persist across an app restart and across an upgrade from the previous
  stage's app against the same database.
