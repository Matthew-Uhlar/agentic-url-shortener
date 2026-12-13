# Agentic URL Shortener

**[Download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/download/reviewer-v1/Agentic-URL-Shortener-Reviewer.zip)** · [Read the four-page PDF guide](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/download/reviewer-v1/Agentic-URL-Shortener-Guide.pdf) · [Release notes and SHA-256](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/tag/reviewer-v1)

**Five-minute review**

Extract the ZIP and open `START HERE.pdf`. Then open `Evidence/Review.html` and choose **Live workflow**. The walkthrough works offline without a login, installation or model call.

The Workshop lets you create short links and change rules in plain English. For source changes, a Java service tracks dependencies, tests and decisions in PostgreSQL. An isolated worker builds the candidate and promotes approved revisions to disposable Git.

[Inspect the change](#inspect-a-fresh-ai-generated-change) · [Compare scenarios](#three-development-scenarios) · [Run locally](#pick-a-starting-point)

**Development history is available on request.** I can provide access to the original private repository for reviewers who want to inspect the development history, pull requests and technical reviews.

## Inspect a fresh AI-generated change

> Let me check whether a destination URL is acceptable before creating a short link.

The website connected the requester to an operator running Codex. The model asked four questions. The operator supplied the answers on the requester’s behalf. Six criteria were confirmed before generation. The patch adds `POST /api/links/validate` to the sample Java service. A valid destination returns `204` without creating a link.

The worker passed 30 compatibility checks and 166 module tests. A separate rerun of the same candidate passed 173 module tests, including seven independent acceptance tests. The owner signed the reviewed revision in the browser and directed the operator to promote it. All 14 tasks finished, including the smoke test. **The shared website’s API stayed unchanged.**

### Verify the signed result

The ZIP contains the signed run, patch and two unsigned test summaries under `Engineering/docs/evidence/live/`. From the extracted ZIP root, use Python 3 to check the files and JDK 21 to verify both signatures.

```bash
python3 Engineering/tools/check_submission.py
java Engineering/tools/VerifyLiveReview.java
```

<details>
<summary>Verify the two earlier label runs from source</summary>

From the repository root, use Python 3.13 with the `cryptography` package installed. No model, database or signing key is required.

```bash
(for record in source-proof desk-proof; do
  python3 -B tools/engineering-workspace/source_review.py verify \
    --record "docs/evidence/publication/$record.json" \
    --patch docs/evidence/publication/source-proof.patch || exit 1
done)
```

</details>

## Compare the two completed runs

Two earlier runs addressed **“Let creators attach a short label to a link.”** Both used the [same patch](docs/evidence/publication/source-proof.patch), completed 15 tasks and passed 35 checks. Each had a separate isolated promotion and smoke test.

| Label run | How the code was produced | Who approved it |
| --- | --- | --- |
| [Original generation](docs/evidence/publication/source-proof.json) | Codex asked four questions. The operator answered under delegation and generated a new proposal. | A second AI agent reviewed the patch. The owner approved in chat and delegated the signature. One operator held both demo keys. |
| [Browser rehearsal](docs/evidence/publication/desk-proof.json) | The worker retested the [saved proposal](scenarios/labeled-links/example/response.json) without calling a model. | A test process and an automated browser supplied synthetic decisions. |

The signatures bind each decision to the tested revision. They establish possession of the demo keys. Production use would also need independently verified identities.

## Follow a source change

Start the [local Workshop](#local-workshop) and open **Engineering Access**.

- **See source verification** shows the original label result and [two earlier examples](docs/evidence/publication/source-workflow.json). The password example used saved code. The host restriction used a simulated model response. Both used simulated reviews.
- **Try password protection** asks four questions before loading a plan with six dependent tasks. **Explore two revisions** shows why a scope change invalidates a prior approval.
- For a fresh request, see the [local model and terminal walkthrough](docs/SOURCE-WORKFLOW.md) or the [connected browser workflow](docs/SOURCE-DESK.md). The connection is off by default. An attended run requires an operator and a separately provisioned trusted worker. Fresh Codex calls require operator consent and use the signed-in account’s allowance.

## Pick a starting point

| Goal | Start here | Expected result |
| --- | --- | --- |
| Try the shortener | [Local Workshop](#local-workshop) | Two visits redirect. The third returns 410. |
| Follow a generated change | [Run the graph](#run-the-graph) | Two Java validators, a rejected stale decision and a single isolated promotion. |
| Inspect the API | [Spring contract](docs/shortener/API-CONTRACT.md) | Creation, redirect, analytics and expiry. |
| Verify analytics | [Spring analytics v2](scenarios/analytics-v2/README.md) | A HEAD request preserves the count. A successful GET adds one. |

Use a new, dedicated, unprivileged Linux x86-64 account with Bash, Git, OpenJDK 21 at `/usr/lib/jvm/java-21-openjdk-amd64`, Python 3.13 with venv, bubblewrap, libseccomp, util-linux and working user and network namespaces. The checks need a small process count. Ubuntu 26.04 also needs the root-owned GNU env executable at `/usr/bin/gnuenv`. The database exercises use Maven and PostgreSQL server and client tools. Keep unrelated credentials and installations out of the test account.

## Local Workshop

In the source directory, use a new environment and local data directory. The first install needs access to the Python package index or a compatible cache.

```bash
python3.13 -m venv "$HOME/.url-demo-env"
source "$HOME/.url-demo-env/bin/activate"
python -m pip install --require-hashes --no-deps -r tools/engineering-workspace/requirements.txt
python tools/engineering-workspace/server.py init --single-account --home "$HOME/.url-demo-data"
python tools/engineering-workspace/server.py serve --home "$HOME/.url-demo-data"
```

Choose a local username and password. Open the local address printed by the server. Sign in, choose **Engineering Access** and submit **Limit each short link to 2 clicks.** Inspect the plan, choose **Approve & run** and confirm the shared effect. Shorten a synthetic HTTPS destination and visit the new link three times. Two visits redirect. The third returns 410. The **Check redirect** action and `HEAD` requests consume no visits. Stop the server with Ctrl+C.

A passing replacement changes new links. **Restore launch state** is broader. It clears existing click limits, resumes paused links and disables pause controls. Existing deadlines and accumulated counts stay in place. New links return to 60 minutes and 1,024 slots. A restart clears in-memory links and counters. Use synthetic addresses only.

## Run the graph

From the project root, cache Maven dependencies once. Then use the offline script with PostgreSQL binaries installed. Set `PG_BINDIR` if the binaries are outside the standard installation directories. Use disposable databases only. The sanitized initial migration is for a fresh database.

```bash
mvn -B -f workflow/pom.xml -DskipTests test
bash tools/review-graph.sh
```

Read [the test](workflow/src/test/java/dev/shortener/workflow/OfflinePlannerGraphTest.java) alongside `workflow/target/offline-planner-graph.json`. It samples the local custom-code rule and generates two Java implementations. The real isolated verifier checks 1,072 cases per implementation. The exercise injects failures, demonstrates a bounded retry and fallback, rejects stale decisions and promotes the second revision once to a temporary Git target. Approval identities are simulated. No live service receives a change.

The [task graph](workflow/src/main/java/dev/shortener/workflow/TaskGraph.java) stores each dependency. [Task tests](workflow/src/test/java/dev/shortener/workflow/TaskGraphTest.java) verify parallel handlers and the join. The [metrics view](workflow/src/main/resources/db/migration/V9__retry_metrics.sql) distinguishes retries, repeated attempts and clarification waits. Only the original submitting OS account can resume a settled run with a recorded reason and the same mode. Shared logins cannot establish individual accountability.

## Three development scenarios

| Starting point | Work and decision | Evidence to inspect |
| --- | --- | --- |
| Empty application | Build the schema and code generator before joining them in the API. | [Core plan](scenarios/greenfield-shortener-core/replay/plan.json) |
| Existing links | Predict affected files, add click storage, then implement recording and statistics in parallel. | [Impact prediction](scenarios/brownfield-click-analytics/replay/impact-prediction.json) and [actual patch](docs/evidence/orchestration/brownfield/verifier-candidate.patch) |
| “Make our short links safer” | Clarify destination policy first. Decide whether expiry belongs in scope. | [Policy only](scenarios/ambiguous-safer-links/replay/answers/policy-only/plan.json) and [policy plus expiry](scenarios/ambiguous-safer-links/replay/answers/policy-and-expiry/plan.json) |

These scenario inputs are recorded, authored examples. The original analytics counted HEAD and could store referrer IP literals. The [versioned correction](scenarios/analytics-v2/) rebuilds the recorded sources, verifies their hashes and applies the fix. Frozen baseline READMEs describe earlier behavior. Use the [current API contract](docs/shortener/API-CONTRACT.md) for the corrected service. Queued analytics can be lost on a crash.

## Source history

This repository is a reviewed source snapshot. The original project evolved from a simple link validator into a Workshop and a durable workflow with explicit decisions.

I chose the scope, user experience and release controls. Codex and Claude contributed implementation, tests, documentation and code reviews. The source edition omits deployment automation, credentials and the hosted model service. Its database uses a pseudonymous initial owner. Use a fresh database for this edition.
