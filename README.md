# Agentic URL Shortener

Build a short link, propose a rule in plain English and check the result on the same form. The local Workshop handles a bounded set of rules. A separate PostgreSQL workflow builds and verifies source changes, records dependencies, gates releases and exercises recovery. Use synthetic requests and a fresh local database. The recorded walkthrough needs no model key.

**Development history is available on request.** I can provide access to the original private repository for reviewers who want to inspect the development history, pull requests and technical reviews.

## Inspect a fresh AI-generated change

**“Let creators attach a short label to a link.”** The model asked four questions before generating code. At the requester’s direction, the operator answered on their behalf, covering creation, visibility, validation and compatibility. Inspect the [request, answers and run record](docs/evidence/publication/source-proof.json), the [generated patch](docs/evidence/publication/source-proof.patch) and the [independent acceptance criteria](scenarios/labeled-links/requirement.md).

The PostgreSQL workflow completed 15 tasks and passed 35 independent checks. A second AI agent reviewed the patch and the owner approved the tested revision. The workflow rejected invalid signatures and stale evidence, accepted two signed decisions and promoted the change in a disposable Git repository. **The smoke test passed.** The signatures verify possession of demo keys. They do not establish production identities or authorize a live release. The operator recorded the model calls separately from the worker’s contract checks.

### Verify the signed result

From the repository root, run the following in a Python 3.13 environment with the `cryptography` package installed. Verification is local and needs no signing key, model request or database.

```bash
python3 -B tools/engineering-workspace/source_review.py verify \
  --record docs/evidence/publication/source-proof.json \
  --patch docs/evidence/publication/source-proof.patch
```

To [try a new request in the terminal](docs/SOURCE-WORKFLOW.md#ask-a-requester-directly-from-a-terminal), use an authenticated Codex CLI. Each turn sends the request or project context to the model and uses the signed-in account’s allowance.

## Compare the two completed runs

| Evidence | Generation | Owner decision |
| --- | --- | --- |
| [Original label change](docs/evidence/publication/source-proof.json) | A signed-in model generated a fresh implementation after clarification. | The owner authorized the disposable promotion in chat. The operator used both demo keys on one machine. |
| [Connected browser rehearsal](docs/evidence/publication/desk-proof.json) | The browser used the saved answers and proposal. A separate worker retested the [same patch](docs/evidence/publication/source-proof.patch). | An automated browser exercised the owner controls with a temporary key. Both review decisions were synthetic. No new human approval or model call occurred. |

To verify the second run, substitute `docs/evidence/publication/desk-proof.json` for the record path in the command above. Keep the same patch path.

With the [optional operator connection](docs/SOURCE-DESK.md), an administrator can answer questions in the browser, confirm the brief, inspect the independently tested patch and sign the owner decision. Promotion is a separate step. The gateway accepts no generated code for execution.

This mode is off by default. It requires an operator and a separately provisioned trusted Linux worker. A rehearsal uses the [saved label proposal](scenarios/labeled-links/example/response.json) and repeats the checks and reviews. Fresh generation requires operator consent and uses the operator’s Codex allowance.

## Follow a source change

Start the [local Workshop](#local-workshop). In **Engineering Access**, choose **See source verification** to see the label change and two earlier runs, or **Try password protection** to answer the open questions yourself. Confirm the interpreted request to inspect six dependent tasks. Choose **Explore two revisions** to see how a scope change invalidated a prior approval.

The [source walkthrough](docs/SOURCE-WORKFLOW.md) identifies exactly which steps ran, how the proposals were produced and where simulation was used. Both [earlier runs](docs/evidence/publication/source-workflow.json) used a real PostgreSQL workflow, simulated technical and owner decisions, and isolated Git targets. The password run used a saved proposal. The host restriction used a simulated model response.

The Workshop can ask a separately provisioned local model to interpret and generate a change. Without a model, guided questions and recorded examples remain available. Full service verification and isolated promotion require a separate trusted worker. The [graph exercises](#run-the-graph) run independently of that worker.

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

Choose a local username and password. Open [the loopback server](http://127.0.0.1:8765/). Sign in, choose **Engineering Access** and submit **Limit each short link to 2 clicks.** Inspect the plan, choose **Approve & run** and confirm the shared effect. Shorten `https://example.org/guide` and visit the new link three times. Check redirect and HEAD requests consume no visits. Stop the server with Ctrl+C.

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

I chose the scope, user experience and release controls. Codex and Claude contributed implementation, tests, documentation and code reviews. This edition omits internal handoffs, deployment automation, credentials and hosted inference. Its database uses a pseudonymous initial owner. Use a fresh database for this edition.
