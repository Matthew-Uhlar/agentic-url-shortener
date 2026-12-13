# Run the Spring shortener

Run the **Spring Boot API** from the repository root on Linux or WSL as a non-root user. For containers, skip to [Docker Compose](#docker-compose-option).

```bash
python3 -B spring-demo/run.py
```

The launcher starts the service on loopback with a temporary PostgreSQL database. The [builder](../scenarios/analytics-v2/build.py) verifies the recorded [policy and expiry scenario](../scenarios/analytics-v2/README.md), corrects click counting and uses Tomcat `11.0.30`. The Workshop and generated examples run separately.

**Requirements** — Python 3.10+, Git, JDK 21, Maven 3.9 and PostgreSQL 16 or 18 server and client tools. Maven needs dependency access on the first run.

- Set `PG_BINDIR` to the folder containing `initdb`, `postgres` and `psql` if detection fails.
- Use `--offline` with cached dependencies or `--port 0` to pick a free port.

When **Ready** appears, Flyway has applied all three migrations. Open the printed health URL or run these commands in a second terminal. Replace `8080` with the printed port. The root path has no UI.

```bash
curl -i http://127.0.0.1:8080/actuator/health
curl -i -H 'Content-Type: application/json' -d '{"url":"https://example.org/guide"}' http://127.0.0.1:8080/api/links
```

Expect `200` with `UP`, then `201` with a seven-character code. Run `curl -i` on the returned `shortUrl` to see the `302` redirect. Check `totalClicks` at `/api/links/{code}/stats`. Recording is asynchronous. A `HEAD` request redirects without adding a click. See the [API contract](../docs/shortener/API-CONTRACT.md).

**Ctrl+C** stops the service and discards the database. The launcher ignores existing database settings and creates a non-superuser app role. Use a trusted machine because this demo has no login.

## Verify and measure

Run the following instead of starting an interactive instance. No existing database or running server is required.

```bash
python3 -B spring-demo/run.py --check --port 0
```

The check exits with an error if any step fails.

1. Verify health, three migrations, URL rejection, creation and the redirect target.
2. Send one `HEAD`, a warm-up `GET` and 200 timed `GET` requests from four clients. Allow ten seconds for exactly 201 recorded clicks.
3. Restart Spring with the same database. Check the link and count again.

[Three native runs](measurements.json) used independent PostgreSQL 18.7 clusters on Linux under WSL. The timer includes worker startup and HTTP responses. It excludes compilation, application startup, warm-up, reconciliation and restart.

| Run | Verified redirects | Redirects/s | p95 latency | Clicks after restart |
| --- | ---: | ---: | ---: | ---: |
| 1 | 200 | 1,815.2 | 3.532 ms | 201 |
| 2 | 200 | 1,818.9 | 3.791 ms | 201 |
| 3 | 200 | 1,814.3 | 4.193 ms | 201 |

These brief loopback samples measure one frequently accessed link. They do not establish sustained throughput, production availability or crash durability. The asynchronous writer may lose queued events during a crash or overload.

For a running instance, use `python3 -B spring-demo/smoke.py --port 8080`. This creates one synthetic link, verifies redirects and checks the resulting count. It leaves the server running. Use `--workers` and `--requests` for a different bounded sample.

## Docker Compose option

Use a Linux container engine with Compose v2, support for local tmpfs volumes and port 8080 free. Building requires access to the images, package repositories and Maven dependencies.

```bash
docker compose -f spring-demo/compose.yaml up --build --wait
python3 -B spring-demo/smoke.py
docker compose -f spring-demo/compose.yaml down --volumes
```

Compose exposes only `127.0.0.1:8080`. PostgreSQL 16 uses a private network and temporary storage. Startup creates fresh passwords. The app can read only its own password. Stopping the database discards links and invalidates connection settings. Recreate the whole stack together.

If startup fails, run `docker compose -f spring-demo/compose.yaml ps` and inspect the logs before stopping the stack. The measurements above used the native launcher. [GitHub tested Compose separately](https://github.com/Matthew-Uhlar/agentic-url-shortener/actions/runs/49079226793).

## Additional checks

- `python3 -B -m unittest discover -s spring-demo -p 'test_*.py'` checks the launcher, workload bounds, cleanup and reconstruction from the Docker build inputs.
- `bash scenarios/analytics-v2/check.sh` runs the larger Spring test suites against all three variants using temporary databases. The quick launcher packages the service with Maven tests skipped.
- [Keep a runnable source tree](../scenarios/analytics-v2/README.md#keep-a-runnable-copy) to inspect the generated Spring application after the demo ends.
