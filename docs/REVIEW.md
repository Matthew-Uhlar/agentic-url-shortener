# Engineering review

[Download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip) · [Four-page guide](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Guide.pdf) · [Local setup](../README.md#pick-a-starting-point)

**Start with the website recording.** Extract the ZIP, open `Evidence/Review.html` and choose **Live workflow**. To exercise the scheduler yourself, [run the two graph tests](../README.md#run-the-graph) with a temporary database.

## What to review

| Question | Evidence |
| --- | --- |
| Can a request lead to a working change? | **Live workflow** shows the questions, confirmed criteria, three-file patch, test results, two signed decisions and smoke result. |
| How are work and decisions coordinated? | [Control flow](#control-flow) below, the [task graph](../workflow/src/main/java/dev/shortener/workflow/TaskGraph.java) and the [state store](../workflow/src/main/java/dev/shortener/workflow/RunStore.java). |
| How does behavior differ across scenarios? | [Three scenarios](#three-scenarios) links each plan to its execution trace. |
| What can I run myself? | [Local Workshop](../README.md#local-workshop), [graph](../README.md#run-the-graph) and [Spring analytics tests](../scenarios/analytics-v2/README.md). A [fresh connected run](SOURCE-DESK.md) requires a separately provisioned worker. |
| Where are the checks and limitations? | [Evidence boundaries](#what-the-evidence-proves), [recovery and timing](#recovery-and-timing) and the ZIP's `Engineering/README.md`. |

## Control flow

The Workshop creates short links and applies rules. A separate Linux worker builds proposed Java changes so the website can keep serving links. A new model run needs an operator.

In the website example, the user wanted to check a URL before saving a link. The operator answered four questions on the user’s behalf and confirmed six requirements. One model call produced the controller, tests and documentation. The Java scheduler coordinated the tasks below.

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

The **14 tasks** included two pairs that ran in parallel. Design ran alongside the initial checks. Security checks ran alongside the change note. PostgreSQL stores dependencies, attempts, revisions and decisions. Each new revision needs fresh approval.

[Policy checks](../workflow/src/main/java/dev/shortener/workflow/SecurityTask.java) restrict file paths and flag selected APIs. They cannot establish regulatory compliance.

## Three scenarios

The three scenarios produced four builds because “safer” had two interpretations. These runs used predefined patches and simulated approvals. Open **Three scenarios** in the ZIP for the timeline.

| Scenario | Engineering decision | Recorded validation |
| --- | --- | --- |
| [Greenfield](../scenarios/greenfield-shortener-core/replay/plan.json) | Build storage and the code generator independently. Join them in the creation and redirect API. | [16 tasks, 28 contract checks, 127 module tests](evidence/recorded-runs/greenfield/trace.json) |
| [Brownfield](../scenarios/brownfield-click-analytics/replay/impact-prediction.json) | Add recording and statistics in parallel after the schema change. Compare the impact prediction with the [actual changes](evidence/orchestration/brownfield/verifier-candidate.patch). | [18 tasks, 42 checks, 168 tests](evidence/recorded-runs/brownfield/trace.json) |
| [Ambiguous request, policy only](../scenarios/ambiguous-safer-links/replay/answers/policy-only/plan.json) | Clarify “safer” as restricting destinations while preserving valid links. | [16 tasks, 75 checks, 387 tests](evidence/recorded-runs/ambiguous-policy-only/trace.json) |
| [Same request with expiry](../scenarios/ambiguous-safer-links/replay/answers/policy-and-expiry/plan.json) | Add expiry. An expired link returns 410 without registering a click. | [17 tasks, 80 checks, 427 tests](evidence/recorded-runs/ambiguous-policy-and-expiry/trace.json) |

The brownfield prediction identified the existing files that changed but missed new names and the migration location. Recording clicks asynchronously protects redirect latency, but a crash can lose queued events. [Analytics v2](../scenarios/analytics-v2/README.md) corrects HEAD counting and referrer filtering. The historical traces describe the earlier behavior.

In a [separate replan](evidence/publication/replan-observed.json), the workflow kept the original request, added expiration, reran affected tasks and refused the old approval. The contract grew from 75 to 80 checks. This was a controlled replay with simulated decisions. The website session did not change scope after approval.

## Checks on this edition

The [hostname example](../evidence/revision-demo/README.md) used Codex through a local operator and an isolated worker. Two generations from the same brief produced different patches. When the request changed, the worker stopped the original run and linked it to a new plan. This exercise ran separately from the website session.

The [Spring launcher](../spring-demo/README.md) applies three migrations and checks service health. In [three local trials](../spring-demo/measurements.json), four clients sent 200 timed requests per trial. Each restart preserved 201 clicks including warm-up. The 95th percentile for redirect latency ranged from 3.53 to 4.19 ms. These short trials cannot predict production performance.

The [release checks](https://github.com/Matthew-Uhlar/agentic-url-shortener/actions/runs/49079226793) passed on [reviewer-v3](https://github.com/Matthew-Uhlar/agentic-url-shortener/tree/reviewer-v3). The [manual workflow](../.github/workflows/reviewer-checks.yml) tested the app and scanned code, dependencies and the application image. The image had no critical or high findings. See the [scan scope](../review-ci/README.md) and the signed report under `Engineering/evidence/ci/` in the ZIP.

## Recovery and timing

- The website workflow completed 14 tasks on their first attempts. Time from the first model call through smoke testing was 13 minutes 16 seconds, including reviews.
- All four historical builds passed their smoke tests. Across 67 tasks there were zero retries and zero rollbacks. Two clarification waits explain the 69 attempts. Mean duration was 141.9 seconds with simulated waits.
- The [local exercise](../workflow/src/test/java/dev/shortener/workflow/OfflinePlannerGraphTest.java) demonstrates bounded retries and fallback. The scheduler stops when no valid path remains. A separate forced smoke failure took 35.803 seconds to recover. All four restoration checks passed. One recovery observation cannot establish production reliability.

## What the evidence proves

The worker reported 30 compatibility checks and 166 module tests for URL validation. A separate run repeated those checks with seven extra tests, for 173 module tests total. Those seven were prepared before generation. The endpoint validates syntax without visiting the destination or saving a link.

Codex reviewed the tested change. The owner signed in the browser and separately authorized the operator to promote the exact candidate to disposable Git. The endpoint exists only in that candidate. A new feature may require new independent tests.

The [verification commands](../README.md#verify-the-signed-result) confirm that both demo keys signed the same revision. They cannot establish the signers’ identities, reconstruct every test receipt or authenticate the later smoke test. Production use would require separate key custody and trusted enrollment.

**Version note.** The recorded session predates the [worker fix](../tools/engineering-workspace/source_worker.py). The worker now uses the [checked input](../tools/engineering-workspace/source_agent.py) without reopening it. [Regression tests](../tools/engineering-workspace/test_source_agent.py) cover this change.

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
