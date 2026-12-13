# Engineering review

[Download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip) · [Four-page guide](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Guide.pdf) · [Local setup](../README.md#pick-a-starting-point)

**Start with the saved website session.** Extract the ZIP, open `Evidence/Review.html` and select **Live workflow**. You can inspect each decision without running code. For hands-on verification, [run the two graph tests](../README.md#run-the-graph) against a disposable database.

## What to review

| Question | Evidence |
| --- | --- |
| Can a request lead to a working change? | **Live workflow** shows the questions, confirmed criteria, three-file patch, test results, two signed decisions and smoke result. |
| How are work and decisions coordinated? | [Control flow](#control-flow) below, the [task graph](../workflow/src/main/java/dev/shortener/workflow/TaskGraph.java) and the [state store](../workflow/src/main/java/dev/shortener/workflow/RunStore.java). |
| How does behavior differ across scenarios? | [Three scenarios](#three-scenarios) links each plan to its execution trace. |
| What can I run myself? | [Local Workshop](../README.md#local-workshop), [graph](../README.md#run-the-graph) and [Spring analytics tests](../scenarios/analytics-v2/README.md). A [fresh connected run](SOURCE-DESK.md) requires a separately provisioned worker. |
| Where are the checks and limitations? | [Evidence boundaries](#what-the-evidence-proves), [recovery and timing](#recovery-and-timing) and the ZIP's `Engineering/README.md`. |

## Control flow

The Workshop handles short links and bounded rules. The source workflow builds a separate Java service. Keeping candidate execution on a Linux worker lets the shared site continue serving links during verification. The trade-off is an attended setup for fresh generation.

In the website session, the requester asked to check a URL before creating a link. The model asked four questions. The operator answered with permission and confirmed six acceptance criteria. One subsequent call generated the controller, tests and documentation together. The worker turned that proposal into dependent tasks. The Java scheduler controlled integration, verification and release.

```mermaid
flowchart TD
  A[Confirmed brief and generated files] --> B[Requirements]
  B --> C[Check baseline]
  B --> D[Design and plan]
  D --> E[Controller, tests, then documentation]
  E --> F[Integrate changes]
  C --> G[Build and test]
  F --> G
  G --> H[Security checks]
  G --> I[Change note]
  H --> J[Release evidence]
  I --> J
  J --> K[Technical and owner decisions]
  K --> L[Separate promotion to disposable Git]
  L --> M[Smoke test]
  M -->|Failure| N[Restore previous revision]
```

The diagram groups the 14 tasks and their decision points. Baseline checks and design overlapped. After testing, security checks and the change note overlapped. PostgreSQL stores dependencies, attempts, revisions and decisions. A changed revision needs fresh approval. [Policy checks](../workflow/src/main/java/dev/shortener/workflow/SecurityTask.java) restrict changed paths and scan for selected APIs. A passing scan cannot establish regulatory compliance.

## Three scenarios

These four recorded builds used predefined patches and simulated approvals. Each row links to the work breakdown and actual task results. Use **Three scenarios** in the ZIP for a readable timeline.

| Scenario | Engineering decision | Recorded validation |
| --- | --- | --- |
| [Greenfield](../scenarios/greenfield-shortener-core/replay/plan.json) | Build storage and the code generator independently. Join them in the creation and redirect API. | [16 tasks, 28 contract checks, 127 module tests](evidence/recorded-runs/greenfield/trace.json) |
| [Brownfield](../scenarios/brownfield-click-analytics/replay/impact-prediction.json) | Add recording and statistics in parallel after the schema change. Compare the impact prediction with the [actual changes](evidence/orchestration/brownfield/verifier-candidate.patch). | [18 tasks, 42 checks, 168 tests](evidence/recorded-runs/brownfield/trace.json) |
| [Ambiguous request, policy only](../scenarios/ambiguous-safer-links/replay/answers/policy-only/plan.json) | Clarify “safer” as restricting destinations while preserving valid links. | [16 tasks, 75 checks, 387 tests](evidence/recorded-runs/ambiguous-policy-only/trace.json) |
| [Same request with expiry](../scenarios/ambiguous-safer-links/replay/answers/policy-and-expiry/plan.json) | Add expiry. An expired link returns 410 without registering a click. | [17 tasks, 80 checks, 427 tests](evidence/recorded-runs/ambiguous-policy-and-expiry/trace.json) |

The brownfield prediction identified the existing files that changed but missed new names and the migration location. Recording clicks asynchronously protects redirect latency, but a crash can lose queued events. [Analytics v2](../scenarios/analytics-v2/README.md) corrects HEAD counting and referrer filtering. The historical traces describe the earlier behavior.

In a [separate replan](evidence/publication/replan-observed.json), the workflow kept the original request, added expiration, reran affected tasks and refused the old approval. The contract grew from 75 to 80 checks. This was a controlled replay with simulated decisions. The website session did not change scope after approval.

## Checks on this edition

The [revised hostname example](../evidence/revision-demo/README.md) uses new model output and a real isolated worker. It compares two generations from the same input, then changes the request before promotion. Unlike the replay above, this creates a linked run with a fresh plan and stops the earlier one. It used the operator tools directly. The recorded website session remains a separate example.

The [Spring launcher](../spring-demo/README.md) starts a local service, applies three migrations and exposes a health check. Three short loopback trials each sent 200 timed redirects using four clients. Each showed 201 recorded clicks including warm-up and retained the data after the application restarted. Measured p95 latency ranged from 3.53 to 4.19 ms. This tests a local setup, with no claim about production load or uptime.

The [manual CI workflow](../.github/workflows/reviewer-checks.yml) builds and tests the application. Its [security checks](../review-ci/README.md) cover selected Python rules, possible secrets in the exported source, packaged dependencies and the application image. The workflow requests a signed report after passing checks. These are separate from the per-change policy checks and from the historical signatures.

## Recovery and timing

- The website workflow completed 14 tasks on their first attempts. Time from the first model call through smoke testing was 13 minutes 16 seconds, including reviews.
- All four historical builds passed their smoke tests. Across 67 tasks there were zero retries and zero rollbacks. Two clarification waits explain the 69 attempts. Mean duration was 141.9 seconds with simulated waits.
- The [local exercise](../workflow/src/test/java/dev/shortener/workflow/OfflinePlannerGraphTest.java) demonstrates bounded retries and fallback. The scheduler stops when no valid path remains. A separate forced smoke failure took 35.803 seconds to recover. All four restoration checks passed. One recovery observation cannot establish production reliability.

## What the evidence proves

The worker reported 30 compatibility checks and 166 module tests for URL validation. A separate run repeated those checks with seven extra tests, for 173 module tests total. Those seven were prepared before generation. The endpoint validates syntax without visiting the destination or saving a link.

Codex reviewed the tested change. The owner signed in the browser and separately authorized the operator to promote the exact candidate to disposable Git. The endpoint exists only in that candidate. A new feature may require new independent tests.

The [verification commands](../README.md#verify-the-signed-result) check saved artifacts and the decisions bound to the revision. The demo keys establish key possession. Production use would require trusted enrollment and separate custody. The published summaries cannot reconstruct every raw test receipt or independently authenticate a later smoke result.

**Version note.** The recorded website run predates the single-read worker fix. The current [worker](../tools/engineering-workspace/source_worker.py) uses the [checked input](../tools/engineering-workspace/source_agent.py) directly. [Regression tests](../tools/engineering-workspace/test_source_agent.py) cover that handoff. The original signed run remains unchanged.

## Verify the earlier label runs

From the source root with Python 3.13 and `cryptography` installed, verify the original generation and the later browser rehearsal against their shared patch.

```bash
(
  set -e
  for record in source-proof desk-proof; do
    python3 -B tools/engineering-workspace/source_review.py verify \
      --record "docs/evidence/publication/$record.json" \
      --patch docs/evidence/publication/source-proof.patch
  done
)
```

The [original change](SOURCE-WORKFLOW.md) used an owner-authorized signature delegated to the operator. The [rehearsal](SOURCE-DESK.md) reused the saved proposal and simulated both decisions. Neither run deployed the label feature to the public shortener.
