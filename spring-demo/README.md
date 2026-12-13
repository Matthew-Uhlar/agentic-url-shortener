# Run the Spring shortener

From the repository root on Linux or WSL, run this as a non-root user.

```bash
python3 -B spring-demo/run.py
```

This starts the **Java 21 Spring Boot API** on loopback with a fresh PostgreSQL database. It runs the [policy and expiry scenario](../scenarios/analytics-v2/README.md) with corrected click analytics. The [builder](../scenarios/analytics-v2/build.py) checks the recorded patch and file hashes, then applies the analytics correction and sets embedded Tomcat to `11.0.30`. The Workshop, workflow engine and separately demonstrated source patches are independent of this API.

Use Python 3.10+, Git, JDK 21, Maven 3.9 and PostgreSQL 16 or 18 server and client tools. The first Maven build needs public dependency access. Use `--offline` with a populated Spring cache. If discovery fails, set `PG_BINDIR` to the directory containing `initdb`, `postgres` and `psql`. Use `--port 0` to choose a free local port.

Wait for **Ready**. Flyway has applied the link, click and expiry migrations. The root path has no UI. Open the printed health URL or try these requests in a second terminal. Replace `8080` if you selected another port.

```bash
curl -i http://127.0.0.1:8080/actuator/health
curl -i -H 'Content-Type: application/json' -d '{"url":"https://example.org/guide"}' http://127.0.0.1:8080/api/links
```

Expect `200` with `UP`, then `201` with a seven-character code. Use the returned `shortUrl` with `curl -i` to see a `302` without following it. Fetch `/api/links/{code}/stats` to check `totalClicks`. Recording is asynchronous. `HEAD` returns the same redirect without counting a visit. See the [API contract](../docs/shortener/API-CONTRACT.md).

Press **Ctrl+C** to stop and discard the demo. The launcher creates a temporary cluster, uses a separate non-superuser application role and ignores existing database environment settings. Keep the process on a trusted machine. The demo API is unauthenticated.

## Verify and measure

Run the following instead of starting an interactive instance. No existing database or running server is required.

```bash
python3 -B spring-demo/run.py --check --port 0
```

The check requires health, three successful migrations, rejection of malformed URLs, successful creation and the expected redirect destination. It sends one `HEAD`, one warm-up `GET` and 200 timed `GET` requests. Four clients reuse their connections to the same link. It allows up to ten seconds for the recorded count to reach exactly 201. It then restarts Spring against the same cluster and checks the link and click count again. A failed check returns a nonzero exit status.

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

Compose publishes only the API on `127.0.0.1:8080`. PostgreSQL 16 has a private network and in-memory data. Its startup script generates new passwords. The application can read only the application role’s password. Recreate the stack together after stopping the database. A database stop discards links and invalidates the previous connection settings.

If startup fails, use `docker compose -f spring-demo/compose.yaml ps` and inspect the relevant container logs before bringing down the stack. The recorded measurements above used the native launcher. Container startup was not exercised on the measurement host.

## Additional checks

- `python3 -B -m unittest discover -s spring-demo -p 'test_*.py'` checks the launcher, workload bounds, cleanup and reconstruction from the Docker build inputs.
- `bash scenarios/analytics-v2/check.sh` runs the larger Spring test suites against all three variants using temporary databases. The quick launcher packages the service with Maven tests skipped.
- [Keep a runnable source tree](../scenarios/analytics-v2/README.md#keep-a-runnable-copy) to inspect the generated Spring application after the demo ends.
