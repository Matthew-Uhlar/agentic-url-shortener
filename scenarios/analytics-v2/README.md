# Spring click analytics v2

Only a successful `GET` redirect adds a click. A `HEAD` probe returns the same
redirect headers and leaves the count unchanged. A referrer with an IPv4 or IPv6
host still counts as a visit, with a null host. Hostnames can still identify people
or organizations. Existing records stay intact.

## Verify all three variants

From the repository root, run

```bash
bash scenarios/analytics-v2/check.sh
```

Use Linux or WSL with Git, Python 3, JDK 21, Maven and PostgreSQL server and client
tools. Maven needs its dependencies locally or access to download them. Add `-o`
to use a populated local cache. Each variant gets a temporary local database.
The script ignores existing application and workflow database URLs.

The [tests](analytics.patch) wait for the asynchronous writer, compare the API
and stored counts, and inspect the saved hosts. The [expiry test](expiry-test.patch)
checks that both methods return 410 with no click. Missing regression tests or
skipped tests fail the check.

## Keep a runnable copy

```bash
python3 scenarios/analytics-v2/build.py policy-and-expiry ./review-shortener
```

Choose `brownfield`, `policy-only` or `policy-and-expiry` and a new output directory.
Open `review-shortener/docs/shortener/README.md` for the build and run commands.

The [builder](build.py) replays the recorded task patches from an empty directory.
It checks each original patch digest and the resulting files against the
[recorded receipts](../../docs/evidence/scenarios-observed) before applying the
correction. This keeps the earlier runs reproducible. The v2 checks
are local Spring tests, separate from those historical verifier receipts.
