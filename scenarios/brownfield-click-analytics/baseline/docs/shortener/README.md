# Shortener

A small URL shortener: `POST` a long URL, get back a 7-character code, and `GET /{code}`
redirects to the original URL. Java 21, Spring Boot 4.1.3 (Spring MVC), PostgreSQL 16, Flyway
and plain JDBC (`JdbcClient`).

The HTTP contract (paths, status codes, error codes, body shapes) is specified in
[API-CONTRACT.md](API-CONTRACT.md). This document covers building, running and the design.

## Build and test

```bash
# Unit tests only; database-backed tests are reported as skipped.
mvn -B -f shortener/pom.xml verify

# Everything, against a throwaway local PostgreSQL cluster.
bash tools/with-postgres.sh mvn -B -f shortener/pom.xml verify
```

Integration tests read `SHORTENER_DB_URL` / `SHORTENER_DB_USER` / `SHORTENER_DB_PASSWORD`
and fall back to the `WORKFLOW_DB_*` variables that `tools/with-postgres.sh` exports. When
neither URL is set they are skipped before Spring starts, so a machine without PostgreSQL
still gets a clean unit-test run.

## Run

```bash
mvn -B -f shortener/pom.xml package -DskipTests
SHORTENER_DB_URL=jdbc:postgresql://localhost:5432/shortener \
SHORTENER_DB_USER=shortener SHORTENER_DB_PASSWORD=secret \
SHORTENER_BASE_URL=https://sho.rt \
java -jar shortener/target/shortener-0.1.0-SNAPSHOT.jar
```

Flyway creates or upgrades the schema at startup (`shortener/src/main/resources/db/migration`),
so an empty database is enough.

```bash
curl -s -X POST localhost:8080/api/links -H 'Content-Type: application/json' \
     -d '{"url":"https://example.com/some/long/path"}'
# {"code":"aZ3kQ9x","shortUrl":"https://sho.rt/aZ3kQ9x","url":"https://example.com/some/long/path","createdAt":"..."}
curl -si localhost:8080/aZ3kQ9x     # 302, Location: https://example.com/some/long/path
```

### Configuration

| Variable | Meaning | Default |
|---|---|---|
| `SHORTENER_DB_URL` | JDBC URL | required (startup fails without it) |
| `SHORTENER_DB_USER` / `SHORTENER_DB_PASSWORD` | credentials | `postgres` / empty |
| `SHORTENER_BASE_URL` | public base used to build `shortUrl` (a trailing slash is ignored) | `http://localhost:8080` |
| `SERVER_PORT` | HTTP port | `8080` |

## Endpoints

| Method, path | Purpose |
|---|---|
| `POST /api/links` | create a link; `201` with `Location: /api/links/{code}` |
| `GET /api/links/{code}` | read a link |
| `GET /{code}` | `302` redirect with `Cache-Control: no-store` |
| `GET /actuator/health` | liveness including a database check (`503` when the DB is down) |

Every error is `application/problem+json` (RFC 9457) with `status`, `title`, `detail` and a
machine-readable `code`: `invalid_url`, `malformed_request`, `request_too_large` (`413`),
`not_found`, `code_space_exhausted` (`503`), `service_unavailable` (`503`, storage down).

## Code layout

| Package | Responsibility |
|---|---|
| `dev.shortener.app.code` | code format and the `SecureRandom` generator; plain Java, no Spring |
| `dev.shortener.app.link` | domain: validation, creation with collision retry, lookup, JDBC repository |
| `dev.shortener.app.web` | HTTP: controllers, bounded JSON body reading, problem responses |

## Design decisions and trade-offs

**Random codes, not sequential ids.** Codes are 7 characters drawn uniformly from
`[0-9A-Za-z]` with `SecureRandom` (62^7, about 3.5 * 10^12 codes). Sequential or hashed-id
codes would avoid collisions entirely, but they leak volume and creation order and let anyone
enumerate every link by counting. Random codes are unguessable; the cost is a possible
collision, which the database's unique constraint detects. The service retries with a fresh
code up to 5 times (6 attempts in total) and then answers `503 code_space_exhausted`. At a
million links the chance of even one collision on an insert is about 3 * 10^-7, so the retry
path is effectively an alarm that the code space is filling, not a normal path.

**No deduplication.** Posting the same URL twice yields two codes. Deduplication would need a
lookup (and an index) on a 2 KB text column, would make one creator's link observable to
another, and would conflate links that later need separate analytics or expiry. Storage per
link is small, so the simpler model wins.

**Plain JDBC instead of JPA.** The data model is one table with two queries, so an ORM adds
startup cost, proxies and implicit behaviour without removing real work. `JdbcClient` keeps
every SQL statement visible, and Flyway owns the schema explicitly (including `CHECK`
constraints that back up the application's validation of code format and URL length).

**Validation is syntactic only.** A destination must be an absolute `http`/`https` URL with a
host and at most 2048 characters. The service never fetches destinations, which keeps creation
fast and avoids turning the shortener into a request proxy.

**Bounded input.** Request bodies over 16 KiB are refused with `413` before parsing; the body
is read by the service itself so any non-JSON body, whatever its declared content type, gets a
single `400 malformed_request`.

**Cheap rejection of junk paths.** `GET /{code}` and `GET /api/links/{code}` reject anything
that is not exactly 7 alphanumerics with `404` before touching the database, and the reserved
first segments `api` and `actuator` never resolve as codes.

**Logging.** Only short codes are logged at `INFO`; destination URLs (whose query strings can
carry tokens or personal data) are never logged.
