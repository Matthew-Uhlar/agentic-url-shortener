# Spring click analytics v2

This local exercise checks the [Spring API](../../docs/shortener/API-CONTRACT.md) from the [recorded scenarios](../../README.md#three-development-scenarios). It leaves the shared Workshop unchanged.

- A successful `GET` redirect adds one click. `HEAD` returns the same headers without adding a click.
- A visit with an IPv4 or IPv6 referrer still counts, but the stored host is null. Other hostnames can identify people or organizations.
- Existing records stay intact.

## Verify all three variants

Use a non-root Linux or WSL account with Git, Python 3, JDK 21, Maven and PostgreSQL server and client tools. Run from the source root.

```bash
bash scenarios/analytics-v2/check.sh
```

Allow Maven to download Spring dependencies on the first run. Add `-o` for later offline runs. Each variant gets its own temporary database. The script ignores existing database URLs.

The [tests](analytics.patch) wait for queued writes, compare API and stored counts and inspect saved hosts. The [expiry test](expiry-test.patch) expects HTTP 410 and no click for both methods. Missing regression tests or skipped tests fail the check.

## Keep a runnable copy

```bash
python3 scenarios/analytics-v2/build.py policy-and-expiry ./review-shortener
```

Choose `brownfield`, `policy-only` or `policy-and-expiry` and a new output directory. Follow `review-shortener/docs/shortener/README.md` to build and run the app.

The [builder](build.py) checks original patches and files against the [saved receipts](../../docs/evidence/scenarios-observed) before applying the analytics fix and Tomcat `11.0.30` update. The original records stay unchanged.
