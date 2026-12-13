# Shortener API contract

This contract describes the Spring API built by the [three scenarios](../../scenarios/). The [current build](../../scenarios/analytics-v2/README.md) verifies the original files before correcting analytics. The earlier [contract checks](../../scenarios/contract-lib/) cover the original behavior.

The [reviewer site](../../tools/engineering-workspace/WorkspaceProduct.java) is a separate app with eight-character codes, in-memory links and different routes.

- **Stack** — Java 21, Spring Boot 4.1.3, PostgreSQL 16, Flyway and JDBC (`JdbcClient`).
- **Maven module** — `shortener/`, artifact `shortener`, base package `dev.shortener.app`.
- **Built service** — `shortener/target/shortener-0.1.0-SNAPSHOT.jar`.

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

All 4xx and 5xx responses, including `404`, require an RFC 9457 `application/problem+json` body with `status` and `title`. Validation errors also include the endpoint’s `code`. Only `HEAD` omits the body.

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
- Creating the same URL twice returns two different codes.
- `{code}` paths that do not match `[0-9A-Za-z]{7}` return `404` without a DB query.
- Reserved first segments (`api`, `actuator`) never route to a redirect.

### Internal seam the reviewer-owned tests rely on

The verifier copies JUnit tests from `scenarios/contract-lib/reviewer-tests/` to `shortener/src/test/java/dev/shortener/reviewer/`. Candidates cannot edit that directory. All tests must pass.

- `dev.shortener.app.ShortenerApplication` starts the app with `@SpringBootApplication`. Tests use `spring-boot-starter-test` and a random web port (`RANDOM_PORT`).
- `dev.shortener.app.code.CodeGenerator` provides `String next()`. Creation must call the single bean once per attempt, including retries. This lets a test force collisions with `@MockitoBean`.

## Stage 2: brownfield `brownfield-click-analytics` (adds to stage 1, changes nothing above)

- Only a successful `GET /{code}` redirect records a click. A `HEAD` probe returns
  the same redirect status and headers without a body or a click.
- Each click stores a link ID, UTC timestamp and optional lowercase HTTP(S) referrer
  hostname. Discard user info, port, path, query and fragment before queuing. Use
  `NULL` for missing or unusable referrers and IP literals, including bracketed IPv6.
  The recorder never collects the visitor's address, cookies or user agent. A hostname
  can still identify an organization or individual.
- Redirects must complete within 3 seconds even if recording fails or blocks. Log and count failures without retrying them.
- Each recorded click must appear in statistics within 5 seconds of its redirect. The verifier checks exact counts after that window to catch duplicates.
- Count clicks dropped on queue overflow or shutdown without retrying them. A crash loses events still in memory, so they cannot be counted.
- `GET /api/links/{code}/stats` -> `200 {"code","totalClicks","lastClickAt","clicksByDay":[{"date":"YYYY-MM-DD","clicks":n}]}`.
  `totalClicks` and `lastClickAt` cover the link’s lifetime. Without clicks, `lastClickAt` is `null`.
  `clicksByDay` covers today and the previous 29 UTC days in ascending order, skipping days with no clicks. An unknown code returns `404`.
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
  Only `GET` includes an error body. The verifier creates a link that expires after about 3 seconds and polls in real time for `410`.
  `GET /api/links/{code}` still returns `200` with `expiresAt` and `"expired": true`.
- Existing links created before stage 3 keep working (no expiry, not re-validated).

## Storage contract for verification

The verifier reads these tables in the `public` schema to check privacy, the 30-day window, failure handling and persistence. Flyway creates them in `V1__links.sql` and `V2__click_events.sql`.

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
