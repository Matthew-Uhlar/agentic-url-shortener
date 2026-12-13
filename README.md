# Agentic URL Shortener

**[Download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip)** · [Four-page guide](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Guide.pdf) · [Release and checksums](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest)

This project takes a request from plain English to a tested code change. The Workshop asks for clarification, an isolated worker builds and tests the change, and the owner decides whether it can move forward.

## Five-minute review

1. **Start offline.** Extract the reviewer ZIP and open `START HERE.pdf`. The walkthrough needs no account or installation. GitHub’s automatic source archives omit it.
2. **Follow a real request.** In `Evidence/Review.html`, choose **Live workflow**. Expand the questions, code, tests and signed decisions.
3. **Explore a change.** Select **Changed requirement** to see why a new request needed fresh approval. **Three scenarios**, **Replanning** and **Recovery** cover the earlier exercises.

[Architecture and evidence](docs/REVIEW.md) · [API contract](docs/shortener/API-CONTRACT.md) · [Three scenarios](#three-development-scenarios) · [Verified release checks](https://github.com/Matthew-Uhlar/agentic-url-shortener/actions/runs/49079226793)

**Development history is available on request.** I can give reviewers access to the original private repository, including pull requests and technical reviews.

## Try it yourself

| Goal | Where to start |
| --- | --- |
| Read a test result | Run `bash web/run.sh` with Bash and JDK 21. Open the printed address and choose **Tests → Rule checks → Run checks**. |
| Change a rule without a model | Try the [local Workshop](#local-workshop). Limit each link to two visits and check the third. |
| Run the current Spring API | Follow [Spring setup](spring-demo/README.md) for Linux, WSL or Docker Compose. [Three local samples](spring-demo/measurements.json) show click counts after restart. |
| Test the workflow | [Run the graph](#run-the-graph) to see retries, fallback and rejection of an outdated approval. |
| Inspect release checks | See [manual CI](review-ci/README.md) for Python, Java, PostgreSQL and security checks. [Analytics tests](scenarios/analytics-v2/README.md) cover three Spring variants. |

The Workshop and Spring API run separately. The AI-generated features below were tested in disposable Git repositories. Neither service includes them.

### How to read the Tests screen

- **Rule checks** runs 25 examples on a separate shortener. Expand a group to compare **Expected** and **Actual**, or filter for failures.
- **Test your URLs** checks your own addresses. A working redirect can still fall outside the allowed test domain.
- **All results** combines both sets. The standalone tool remembers links in the current tab. Stop the server with Ctrl+C.

The Workshop also offers **Add to Tests** for signed-in links and **Run history** for the last six rule runs. Review tests for a proposed change under **Engineering Access**. Sample checks never change the active rule.

## Inspect a fresh AI-generated change

> Let me check whether a destination URL is acceptable before creating a short link.

Codex asked four questions. The operator answered on my behalf and confirmed six criteria. One call generated the controller, tests and documentation. The proposed `POST /api/links/validate` returns HTTP 204 for a valid URL without saving a link or contacting its destination.

All **14 tasks** finished. The worker reported 30 compatibility checks and 166 module tests passing. A rerun of the same patch passed 173 module tests, including seven independent tests written before generation.

I signed the tested revision in the Workshop, then authorized promotion to disposable Git. The smoke test passed.

### Verify the signed result

From the **extracted reviewer ZIP**, use Python 3.9+ and JDK 21.

```sh
python3 Engineering/tools/check_submission.py
java Engineering/tools/VerifyLiveReview.java
```

The signatures link both decisions to the same plan, patch, commit and evidence. The summaries are unsigned. These commands check [saved records](docs/REVIEW.md#what-the-evidence-proves) without rebuilding the change.

## What happens if the requirement changes?

In a [separate local exercise](evidence/revision-demo/README.md), the requester added an HTTPS indicator to a hostname preview after technical review. The worker stopped the original run. Five new questions led to a revised plan, fresh tests and new decisions.

The revision passed 30 compatibility checks and 154 module tests. A separate run passed 163 including nine independent cases. The owner delegated signing and promotion of that exact revision. All 14 tasks finished, including the smoke test.

We also repeated the initial prompt. Both proposals changed the same three files and passed 30 checks, but the patches differed. Two samples cannot establish a success rate. Run `python3 evidence/revision-demo/check.py` from source to check the records. Install `cryptography` to verify the signatures too.

## Compare the earlier label runs

Two earlier runs added an optional label to a link. They used the [same patch](docs/evidence/publication/source-proof.patch). Each recorded 15 completed tasks, 35 passing checks and a successful smoke test.

| Earlier label run | Code and decisions |
| --- | --- |
| [Original generation](docs/evidence/publication/source-proof.json) | Codex generated a new proposal. A second AI agent reviewed it. The owner approved in chat and delegated signing. One operator held both demo keys. |
| [Browser rehearsal](docs/evidence/publication/desk-proof.json) | The worker tested the saved proposal again. Both decisions were simulated. |

[Verify both label records from source](docs/REVIEW.md#verify-the-earlier-label-runs).

## Follow a source change

In **Engineering Access**, choose **View code and tests** for saved results, **Try password protection** for a recorded plan or **Compare two versions** to see why approval expires.

Generating new code needs an [operator](docs/SOURCE-WORKFLOW.md), an isolated worker and [fresh approvals](docs/SOURCE-DESK.md). The public source omits the trusted launcher installation.

## Pick a starting point

The [Workshop](#local-workshop) and [graph](#run-the-graph) exercises below run without a model. Run commands from the source root. For the standalone Tests page or Spring API, use [the shorter setup](#try-it-yourself).

- Use an idle, unprivileged Linux x86-64 account. The verifier’s 64-process limit includes all threads under that account.
- Install Bash, Git 2.45.1+, Python 3.13 with venv and OpenJDK 21 at `/usr/lib/jvm/java-21-openjdk-amd64`.
- Check that user and network namespaces work. You’ll need util-linux, bubblewrap with `--size` and libseccomp with `futex_waitv`. Ubuntu 26.04 also needs root-owned GNU env at `/usr/bin/gnuenv`.

Check isolation before testing generated code. Stop if this fails.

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

1. Choose a 3–32 character username starting with a letter and a 12–128 character password. Open the printed address and sign in.
2. In **Engineering Access**, submit **Limit each short link to 2 clicks.** Review the plan, choose **Approve & run** and confirm the shared change.
3. Shorten a synthetic HTTPS URL. Two visits redirect. The third returns HTTP 410. **Check redirect** and `HEAD` requests use no visits.

A passing rule applies to new links. **Restore launch state** resets new links to 60 minutes and 1,024 slots. It also clears existing click limits, resumes paused links and disables pausing, preserving deadlines and counts. Stop with Ctrl+C. Restarting clears links and counters.

## Run the graph

Complete the [isolation check](#pick-a-starting-point) first. Use a fresh checkout with Maven and PostgreSQL server and client tools. Set `PG_BINDIR` if needed. The first command caches the test runner. The second runs two offline tests against a temporary database.

```bash
mvn -B -f workflow/pom.xml -Dtest=ContractsTest test
bash tools/review-graph.sh
```

Look for `PASS OfflinePlannerGraphTest` and `PASS RealVerifierTest`. Compare [the test](workflow/src/test/java/dev/shortener/workflow/OfflinePlannerGraphTest.java) with `workflow/target/offline-planner-graph.json`.

- The test reads the local custom-code rule and generates two Java implementations. The isolated verifier runs 1,072 cases on each.
- Injected failures trigger a limited retry and a fallback. The workflow rejects outdated decisions and promotes the second revision once to a temporary Git repository. Approvals are simulated. No live service changes.

The [task graph](workflow/src/main/java/dev/shortener/workflow/TaskGraph.java) stores each dependency. [Task tests](workflow/src/test/java/dev/shortener/workflow/TaskGraphTest.java) verify parallel handlers and the join. The [metrics view](workflow/src/main/resources/db/migration/V9__retry_metrics.sql) distinguishes retries, repeated attempts and clarification waits. Only the original submitting OS account can resume a settled run with a recorded reason and the same mode. In demo mode include `--as owner`. Shared logins cannot establish individual accountability.

## Three development scenarios

| Starting point | Work and decision | Evidence to inspect |
| --- | --- | --- |
| Empty application | Build the schema and code generator before joining them in the API. | [Core plan](scenarios/greenfield-shortener-core/replay/plan.json) |
| Existing links | Predict affected files, add click storage, then implement recording and statistics in parallel. | [Impact prediction](scenarios/brownfield-click-analytics/replay/impact-prediction.json) and [actual patch](docs/evidence/orchestration/brownfield/verifier-candidate.patch) |
| “Make our short links safer” | Clarify destination policy first. Decide whether expiry belongs in scope. | [Policy only](scenarios/ambiguous-safer-links/replay/answers/policy-only/plan.json) and [policy plus expiry](scenarios/ambiguous-safer-links/replay/answers/policy-and-expiry/plan.json) |

These exercises used predefined patches and simulated approvals. The original analytics counted HEAD and could store referrer IP literals. The [versioned correction](scenarios/analytics-v2/) rebuilds the recorded sources, verifies their hashes and applies the fix. Frozen baseline READMEs describe earlier behavior. Use the [current API contract](docs/shortener/API-CONTRACT.md) for the corrected service. Queued analytics can be lost on a crash.

## Source history

The [reviewer-v3 release](https://github.com/Matthew-Uhlar/agentic-url-shortener/tree/reviewer-v3) pins the tested source. The default branch includes later documentation edits.

I chose the scope, user experience and release controls. Codex and Claude contributed implementation, tests, documentation and code reviews. The public edition includes a local stack and manual CI. It omits hosted deployment access, credentials and the trusted model service. Its database uses a pseudonymous initial owner. Use a fresh database for this edition.
