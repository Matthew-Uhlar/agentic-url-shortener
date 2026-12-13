# Spring click analytics v2

This exercise checks the [Spring service](../../docs/shortener/API-CONTRACT.md) reconstructed from the [recorded development scenarios](../../README.md#three-development-scenarios). It runs locally and leaves the shared Workshop unchanged.

Only a successful `GET` redirect adds a click. A `HEAD` probe returns the same
redirect headers and leaves the count unchanged. A referrer with an IPv4 or IPv6
host still counts as a visit, with a null host. Hostnames can still identify people
or organizations. Existing records stay intact.

The builder checks the saved source before updating embedded Tomcat to `11.0.30` in the runnable copy. The original receipts and patches stay unchanged. All three test variants and the Spring demo use this update.

## Verify all three variants

Use a dedicated non-root test account. Run the following from the repository root.

```bash
bash scenarios/analytics-v2/check.sh
```

Use Linux or WSL with Git, Python 3, JDK 21, Maven and PostgreSQL server and client
tools. Run the command above once with dependency access. The Spring tests use additional dependencies beyond those cached by the workflow tests. For later offline runs, use `bash scenarios/analytics-v2/check.sh -o`. Each variant gets a temporary local database.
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
