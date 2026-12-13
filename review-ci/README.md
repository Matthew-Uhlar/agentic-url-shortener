# Reviewer checks

The [reviewer-v3 run](https://github.com/Matthew-Uhlar/agentic-url-shortener/actions/runs/49079226793) passed 1,083 test executions plus HTTP, restart and signature checks. The image scan found 212 medium, 41 low and 9 negligible matches. None were high or critical.

To repeat the checks, use a clean [public checkout](https://github.com/Matthew-Uhlar/agentic-url-shortener/tree/reviewer-v3). The tests use temporary databases. They make no model calls, sign no owner decisions and publish or deploy nothing.

## Run locally

1. Follow the [setup instructions](../README.md#pick-a-starting-point) for the [graph tests](../README.md#run-the-graph). Use an idle, unprivileged Linux x86-64 account with working user and network namespaces.
2. Install Maven 3.9 and PostgreSQL server and client tools. Set `PG_BINDIR` to the PostgreSQL binary folder if needed.
3. Keep the virtual environment, results and data outside the checkout.

From the root of the public Git checkout, use Bash.

~~~bash
set -euo pipefail
work=$(mktemp -d)
python3.13 -m venv "$work/env"
source "$work/env/bin/activate"
python -m pip install --no-deps --require-hashes \
  -r tools/engineering-workspace/requirements.txt -r review-ci/requirements.txt
python -m pip check
python -B review-ci/check.py --revision "$(git rev-parse HEAD)" --output "$work/report"
(cd "$work/report" && sha256sum --check SHA256SUMS.txt)
~~~

For an offline rehearsal, cache Maven dependencies first and append `--tests-only --offline-tests` to the Python command. Use a new results folder each time. Full scans download verified scanners and current advisory data.

**Optional image scan.** The local command skips Docker by default. To include it, build the image first with an authorized, disposable Docker daemon. Add `--image "$work/app.tar"` to the Python command.

~~~bash
docker compose -f spring-demo/compose.yaml config --quiet
docker build --check -f spring-demo/Dockerfile .
docker build --pull -f spring-demo/Dockerfile --iidfile "$work/image-id" .
image=$(cat "$work/image-id")
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = 10001:10001
docker image save "$image" > "$work/app.tar"
~~~

## What a pass means

| Stage | Evidence and limits |
|---|---|
| Intake | Tests cover clarification, operator consent, session controls, signed decisions and reading a single candidate snapshot. Model responses are fixtures. |
| Workflow | Focused JVM tests check contracts, ordering, policy and signatures. Isolation must pass before the real verifier and PostgreSQL graph run. Two more cases confirm that replacing a request retires it both before and after a simulated owner approval. A skipped test fails this check. |
| Application | Three [analytics variants](../scenarios/analytics-v2/README.md) run their test suites. The Spring check starts an independent local service and verifies HTTP behavior and restart. |
| Static checks | [Ruff](https://docs.astral.sh/ruff/rules/) checks selected Python rules for unsafe evaluation, loading data, shells, SQL and templating. Docker build checks validate the Spring Dockerfile. These checks have limited coverage. |
| Secrets | [Gitleaks](https://github.com/gitleaks/gitleaks) scans the exported snapshot. It flags generic patterns in historical receipt hashes and one synthetic test marker. [Reviewed matches](reviewed-matches.json) require the same file digest, line and generic rule. Any other match stops the run. History and external repositories are outside this review. |
| Dependencies | [Grype](https://oss.anchore.com/docs/usage/grype/) checks packaged workflow libraries, installed Python distributions and the optional application image. The database must refresh and be at most 72 hours old. Critical matches and high-severity matches with fixes block the report. Other matches remain visible by severity. This excludes build-only layers and the separate database image. |

The runner reports only counts and digests. If a stage fails, rerun the command in [check.py](check.py) or [audit.py](audit.py) locally to inspect details. Do not upload raw scanner output. Test counts, elapsed times and advisory results can change between runs.

## Public GitHub run

A maintainer selects **Actions → Reviewer checks → Run workflow** on the public default branch. Pushes and pull requests do not trigger it. Runs share a single concurrency group on [standard Ubuntu runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).

- **Validation (30 minutes).** The job checks linked revisions and demo signatures. It starts Compose, tests the API and confirms the scanned image matches the running one. It retains the two report files for one day. It has read access and no deployment credentials.
- **Isolation.** On Ubuntu 22.04, a private mount namespace supplies checksum-pinned Debian 12 versions of bubblewrap and libseccomp. This keeps both sandbox controls available.
- **[Report signing](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations) (5 minutes).** A separate job checks the report hash and source revision before requesting a GitHub attestation. It never checks out application code.

Run these commands in the extracted report folder.

~~~bash
sha256sum --check SHA256SUMS.txt
gh attestation verify review.json --repo Matthew-Uhlar/agentic-url-shortener \
  --signer-workflow Matthew-Uhlar/agentic-url-shortener/.github/workflows/reviewer-checks.yml
~~~

The [reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip) includes these files under `Engineering/evidence/ci/`. Add `--bundle attestation.jsonl` to use the included signature. Match `review.json` to the release tag and workflow run.

The signature covers the report alone. It cannot identify a historical reviewer, reproduce model calls, certify a deployment or prove the software is defect-free.
