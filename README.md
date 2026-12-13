# Agentic URL Shortener

**[Download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/download/reviewer-v2/Agentic-URL-Shortener-Reviewer.zip)** · [Four-page guide](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/download/reviewer-v2/Agentic-URL-Shortener-Guide.pdf) · [Release and checksums](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/tag/reviewer-v2)

The Workshop lets people create short links and describe changes in plain English. When a change needs code, an operator connects the model to an isolated engineering workflow. The owner reviews the tested revision before it can be promoted.

## Five-minute review

1. Extract **Agentic-URL-Shortener-Reviewer.zip** and open `START HERE.pdf`. The guide is included. GitHub’s automatic source archives contain only the repository snapshot.
2. Open `Evidence/Review.html` and select **Live workflow**. Expand the questions, code, tests and signed decisions. This recorded walkthrough works offline without a login or installation.
3. Compare **Three scenarios**, **Replanning** and **Recovery**. To try a change yourself, follow [Run locally](#pick-a-starting-point).

[Architecture and evidence](docs/REVIEW.md) · [API contract](docs/shortener/API-CONTRACT.md) · [Three scenarios](#three-development-scenarios)

**Development history is available on request.** I can provide access to the original private repository for reviewers who want to see the pull requests and technical reviews.

## Inspect a fresh AI-generated change

> Let me check whether a destination URL is acceptable before creating a short link.

Codex asked four questions. The operator answered on my behalf and confirmed six acceptance criteria. One generation call supplied a controller change, tests and documentation. The proposed `POST /api/links/validate` returns HTTP 204 for an acceptable destination without creating a link or contacting the host.

The workflow completed 14 tasks. The worker reported 30 passing compatibility checks and 166 passing module tests. A separate run on the same patch passed 173 module tests, including seven new tests written before generation.

I signed the tested revision in the Workshop and separately authorized promotion to disposable Git. The smoke test passed. The shared website kept its existing API.

### Verify the signed result

From the extracted **reviewer ZIP**, use Python 3.9 or later for file and record checks and JDK 21 for both signed decisions.

```sh
python3 Engineering/tools/check_submission.py
java Engineering/tools/VerifyLiveReview.java
```

The signatures bind the decisions to the same plan, patch, candidate and evidence digest. Both test summaries are unsigned. These commands check the saved evidence without rerunning the build. See [what the evidence proves](docs/REVIEW.md#what-the-evidence-proves).

## Compare the two completed runs

Two earlier runs added an optional label to a link. They used the [same patch](docs/evidence/publication/source-proof.patch). Each recorded 15 completed tasks, 35 passing checks and a successful smoke test.

| Earlier label run | Code and decisions |
| --- | --- |
| [Original generation](docs/evidence/publication/source-proof.json) | Codex generated a new proposal. A second AI agent reviewed it. The owner approved in chat and delegated signing. One operator held both demo keys. |
| [Browser rehearsal](docs/evidence/publication/desk-proof.json) | The worker tested the saved proposal again. Both decisions were simulated. |

[Verify both label records from source](docs/REVIEW.md#verify-the-earlier-label-runs).

## Follow a source change

In the [local Workshop](#local-workshop), choose **Engineering Access**. **See source verification** shows saved results. **Try password protection** asks questions and loads a recorded plan. **Explore two revisions** explains why an earlier approval expires.

For new code, see the [operator workflow](docs/SOURCE-WORKFLOW.md) and [browser guide](docs/SOURCE-DESK.md). A fresh end-to-end run needs a configured operator, an isolated worker and new approvals. The public source omits the trusted launcher installation. The two local exercises below run without that deployment.

## Pick a starting point

| Goal | Follow | Expected observation |
| --- | --- | --- |
| Try a rule without a model | [Local Workshop](#local-workshop) | Two visits redirect. The third receives HTTP 410. |
| Exercise the scheduler and verifier | [Run the graph](#run-the-graph) | A bounded retry, a fallback, a rejected stale decision and an isolated promotion. |
| Check the analytics correction | [Analytics v2](scenarios/analytics-v2/README.md) | HEAD preserves the count. A successful GET adds one. |

Use a dedicated unprivileged Linux x86-64 account, Bash, Git 2.45.1 or later, OpenJDK 21 at `/usr/lib/jvm/java-21-openjdk-amd64`, Python 3.13 with venv, bubblewrap, libseccomp and util-linux. User and network namespaces must work. The isolated verifier has a 64-process limit that counts threads across the account. Use an idle test account. On Ubuntu 26.04, the launcher also expects root-owned GNU env at `/usr/bin/gnuenv`.

Run this preflight from the repository root before testing generated code. Stop if isolation checks fail.

```bash
python3 -B runner/isolation/test-isolation.py
```

## Local Workshop

In the source directory, use a new environment and local data directory. The first install needs access to the Python package index or a compatible cache.

```bash
python3.13 -m venv "$HOME/.url-demo-env"
source "$HOME/.url-demo-env/bin/activate"
python -m pip install --require-hashes --no-deps -r tools/engineering-workspace/requirements.txt
python tools/engineering-workspace/server.py init --single-account --home "$HOME/.url-demo-data"
python tools/engineering-workspace/server.py serve --home "$HOME/.url-demo-data"
```

Choose a 3–32 character username starting with a letter and a 12–128 character password. Open the local address printed by the server. Sign in, choose **Engineering Access** and submit **Limit each short link to 2 clicks.** Inspect the plan, choose **Approve & run** and confirm the shared effect. Shorten a synthetic HTTPS destination and visit the new link three times. Two visits redirect. The third returns 410. The **Check redirect** action and `HEAD` requests consume no visits. Stop the server with Ctrl+C.

A passing replacement changes new links. **Restore launch state** is broader. It clears existing click limits, resumes paused links and disables pause controls. Existing deadlines and accumulated counts stay in place. New links return to 60 minutes and 1,024 slots. A restart clears in-memory links and counters. Use synthetic addresses only.

## Run the graph

This exercise also needs Maven and PostgreSQL server and client tools. Set `PG_BINDIR` if needed. Use a fresh checkout and a disposable database. First run a database-free test to cache the test runner. The script then starts a disposable PostgreSQL cluster and runs the two graph tests offline.

```bash
mvn -B -f workflow/pom.xml -Dtest=ContractsTest test
bash tools/review-graph.sh
```

Expect `PASS OfflinePlannerGraphTest` and `PASS RealVerifierTest`. Read [the test](workflow/src/test/java/dev/shortener/workflow/OfflinePlannerGraphTest.java) alongside `workflow/target/offline-planner-graph.json`. It samples the local custom-code rule and generates two Java implementations. The isolated verifier checks 1,072 cases per implementation. The exercise injects failures, demonstrates a bounded retry and fallback, rejects stale decisions and promotes the second revision once to a temporary Git target. Approval identities are simulated. No live service receives a change.

The [task graph](workflow/src/main/java/dev/shortener/workflow/TaskGraph.java) stores each dependency. [Task tests](workflow/src/test/java/dev/shortener/workflow/TaskGraphTest.java) verify parallel handlers and the join. The [metrics view](workflow/src/main/resources/db/migration/V9__retry_metrics.sql) distinguishes retries, repeated attempts and clarification waits. Only the original submitting OS account can resume a settled run with a recorded reason and the same mode. In demo mode include `--as owner`. Shared logins cannot establish individual accountability.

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
