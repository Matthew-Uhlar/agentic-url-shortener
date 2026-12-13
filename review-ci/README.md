# Reviewer checks

Run these checks on a clean copy of the **public source**. They exercise the workflow and the Spring demo with disposable databases. They do not call a model, sign an owner decision, publish an image or deploy a service.

## Run locally

Use a dedicated, unprivileged Linux x86-64 account with few other processes and working user and network namespaces. Follow the [graph prerequisites](../README.md#run-the-graph). Use Git 2.45.1 or newer, JDK 21 at `/usr/lib/jvm/java-21-openjdk-amd64`, Python 3.13 with venv, Maven 3.9, PostgreSQL server and client tools, bubblewrap with `--size` support, libseccomp with `futex_waitv` support and util-linux. Set `PG_BINDIR` to the PostgreSQL binary directory if needed. Keep the virtual environment, results and application data outside the checkout.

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

With dependencies cached, append `--tests-only --offline-tests` to the Python check command for a test-only rehearsal without network access. Use a fresh report directory. Full validation downloads checksum-pinned scanners and current advisory data. The standard local command omits the Docker image. To include it, first run these steps as an account already authorized to use a disposable Docker daemon. Give the checker `--image "$work/app.tar"`.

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

A maintainer selects **Actions → Reviewer checks → Run workflow** on the default branch of the public repository. Pushes and pull requests do not start this workflow. It uses a [standard public Ubuntu runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), a 30-minute validation limit, a five-minute provenance limit and one concurrency group. The runner uses checksum-pinned Debian 12 builds of bubblewrap and libseccomp inside a private mount namespace for testing. This keeps both sandbox controls available on Ubuntu 22.04. The validation job checks the revision link and demo signatures. It has read access and no deployment credentials. It starts the Compose stack on the runner, checks the API, verifies the running image matches the scanned image and retains the two small report files for one day.

The [attestation](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations) job reads the successful report without checking out application code. It verifies the digest and source revision before requesting GitHub provenance for `review.json`. After extracting the artifact, verify it from that folder.

~~~bash
sha256sum --check SHA256SUMS.txt
gh attestation verify review.json --repo Matthew-Uhlar/agentic-url-shortener \
  --signer-workflow Matthew-Uhlar/agentic-url-shortener/.github/workflows/reviewer-checks.yml
~~~

If the [reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip) includes `Engineering/evidence/ci/`, run the same checks there. Add `--bundle attestation.jsonl` to the verification command to use the included signature bundle. Match the source revision in `review.json` to the release tag.

Check the reported revision and workflow run. Provenance applies only to this report. It cannot authenticate a historical reviewer, reproduce prior model calls, certify a deployment or prove the absence of defects.
