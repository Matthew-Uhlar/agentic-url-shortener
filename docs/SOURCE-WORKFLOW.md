# From a request to a tested source change

For the latest website demonstration, [download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/download/reviewer-v2/Agentic-URL-Shortener-Reviewer.zip) and open `Evidence/Review.html` → **Live workflow**. The model asked four questions about validating a URL before link creation. The owner signed the tested revision in the browser. The operator promoted it to disposable Git storage at the owner’s direction. The live API stayed unchanged.

This walkthrough covers the earlier label change and the local planning exercises. The [connected workflow](SOURCE-DESK.md) explains how a separate operator and worker participate in browser review. Return to the [project overview](../README.md) for the guide, release notes and checksums.

## Start with a fresh change

**“Let creators attach a short label to a link.”** The model asked four questions about access, validation, compatibility and failure handling. The requester asked the operator to choose the test scope. The operator sent the answers back, reviewed six acceptance criteria and confirmed the exact brief. Two interpretation calls and one generation call used Codex CLI with a signed-in ChatGPT session.

| What to inspect | What happened |
|---|---|
| [Questions, answers and plan](evidence/publication/source-proof.json) | The model proposed four tasks. Storage preceded the API. Tests and documentation could proceed together after the API. The adapter built the patch from full file contents. |
| [Exact tested patch](evidence/publication/source-proof.patch) | Fourteen files changed, including a nullable schema migration, API handlers, unit and integration tests, and usage notes. Clients can omit labels. A supplied label is public to anyone with the code and stays out of redirects. |
| [Independent contract](../scenarios/labeled-links/requirement.md) and [checks](../scenarios/contract-lib/label_checks.py) | A separate agent wrote the checks without the candidate. The isolated worker passed the module tests, 30 compatibility checks and five feature checks. The scheduler recorded a security scan and release readiness. |
| [Review and release](evidence/publication/source-proof.json) | The technical reviewer checked the implementation and verified that the reviewed and tested patches produce the same Git tree. **All 15 tasks completed.** Two signed decisions authorized promotion of the tested commit to a disposable Git target. The post-promotion smoke test passed. The worker refused invalid signatures and stale evidence at both gates. |

The test answers set a creation-only public field with 1–40 Unicode code points after trimming. Invalid values fail with HTTP 400 before storage. The independent verifier checks edge cases including 40 supplementary characters, duplicate labels, old clients and restart. In a local Workshop, choose **See source verification** for a shorter view of the run.

### Verify the evidence offline

From the repository root with Python 3 and the `cryptography` package installed, run the following command. It reads only local files.

```sh
python3 tools/engineering-workspace/source_review.py verify \
  --record docs/evidence/publication/source-proof.json \
  --patch docs/evidence/publication/source-proof.patch
```

The verifier recomputes the confirmed brief, plan, contract and patch digests, checks the displayed answers and verifies both recorded Ed25519 decisions against the run, role, candidate commit and test evidence. A second AI agent performed the technical review. The owner approved this exact candidate in chat and delegated the demo signature. One operator controlled both local demo keys. **The signatures demonstrate key possession in a disposable exercise.** Trusted identity enrollment and separate key custody would be required for production. Model usage and timestamps are operator records. The signatures bind an evidence digest. The exported record cannot independently reconstruct all test receipts or authenticate the later smoke result. See [verification limits](REVIEW.md#what-the-evidence-proves).

## Try the example without a model

Start the [local Workshop](../README.md#local-workshop), sign in with your new account, and open **Engineering Access**. Choose **See source verification**. Below the label result, the [two earlier examples](evidence/publication/source-workflow.json) show 17 completed tasks and 34 verified contract checks for password protection, then 14 tasks and 30 compatibility checks for a second requirement. Both reached isolated promotion and passed smoke testing. The first proposal was recorded and the second used a simulated model response. The worker, builds, database and verification were real. Both examples used simulated review decisions.

1. Select **Try password protection**. The recorded request is “Add password-protected short links.” Never enter an actual password.
2. Answer the four questions about coverage, visibility, unlocking and limits. No option is selected in advance. To follow the tested example, choose optional protection for new links, hidden metadata, one redirect per unlock and five attempts per minute with 12–128 characters. Different choices pause for a matching contract.
3. Read the interpreted request and acceptance checks. **Confirm and load recorded plan** loads a saved Codex proposal. It does not contact a model. Inspect the six tasks and their file ownership. Hashing and migration can start independently. The access layer waits for both.
4. With a trusted worker, open **Inspect execution and review gates**. Review the bound patch and contract results. The technical decision, owner decision and isolated promotion are separate simulations. The target is a disposable Git repository. The public shortener stays unchanged. Without a worker, the screen stops at a plan.
5. Choose **Change this scope** to reopen the questions. This retires the old submission and creates a linked revision. A superseded brief cannot be approved or promoted through the workspace. A completed isolated promotion remains a historical fact.

For an example of replanning **within one persisted run**, choose **Explore two revisions**. Add expiration after reviewing destination policy. The recorded run retains work, adds a task and rejects the old approval.

## Enter a different requirement

For fresh local generation, complete the [operator setup](#operator-setup) first. Choose **Plan a code change** with a synthetic request in the main field. The starting point is the stage 1 Java shortener. The adapter sends the request, prior answers and a source inventory to an operator-configured local model. The requester sees any follow-up questions before implementation. Each answer set updates the revision. Review the proposed scope and measurable criteria before **Confirm and generate with local AI** sends the confirmed brief and bounded project files for generation.

The adapter accepts full file text and task dependencies. It rejects overlapping ownership, missing dependencies, cycles, path escapes, build changes, existing test modifications, missing tests and missing API documentation. It computes the patch itself. The workflow checks the brief, plan and task digests, records the graph in PostgreSQL, integrates the patches and invokes the trusted verifier. Generated code is untrusted. Only the isolated verifier builds and runs the candidate.

- The [password profile](../scenarios/protected-links/requirement.md) adds independent checks for protected reads, unlock, bounds, storage, attempt limits and restart.
- The [general profile](../scenarios/source-change/requirement.md) checks backward compatibility, migration, restart and the existing API. Generated feature tests run with the module. A reviewer must establish that the tests actually cover the new behavior. A new trusted acceptance profile is needed for independent verification of a different feature.
- A failed model request never substitutes an example. An unavailable model leaves guided intake available. It cannot generate a new patch. A declined or failed change can be revised for a fresh attempt. The adapter does not automatically retry a model call.

## Ask a requester directly from a terminal

This is the interactive form of the operator adapter used for the label run. The recorded exercise used the separate commands `interpret`, `answer`, `select-contract` and `confirm` with the same journal. The guided prompt wraps those steps. Use a private directory outside the repository and a Codex CLI already signed in through ChatGPT. Each turn uses the operator’s allowance. Enter only synthetic requirements and answers.

```sh
umask 077
review_dir=$(mktemp -d)
python3 tools/engineering-workspace/source_agent.py guided "$review_dir/candidate.json"
```

1. Enter a request. The model sees the initial request and a file inventory. Answer any follow-up questions. Press Enter at an answer prompt to pause. Rerun the last command with the same journal to resume.
2. Review the interpreted scope and criteria. For the exact public label exercise, choose `labeled-links`. The general profile checks compatibility. Password questions have their own profile. If the supplied contract conflicts with the request, stop and revise the requirement or create an appropriate independent contract.
3. Type `GENERATE` only after confirming the displayed brief and contract. Only this step sends the bounded Java baseline for implementation. A changed baseline or unresolved question stops generation. A malformed response or a failed model call leaves the last saved turn in place. The CLI has no API-key fallback.
4. Inspect the generated plan. This terminal step ends at a data file. Running candidate code requires a separate trusted verifier. Never run an unreviewed candidate on the operator machine.

### Worker and review protocol

For a dedicated demo worker with the launcher, restricted database and built workflow JAR already installed, use the procedure below. These steps describe the protocol between the operator and worker. Reading and verifying the published evidence requires no worker.

- Each demo reviewer generates an Ed25519 pair with `python3 tools/engineering-workspace/source_review.py keygen --key PRIVATE_FILE` in a private directory outside the checkout. Pass only the printed public hex keys to the coordinator. Keep all signing keys and model credentials away from the execution environment.
- On the unprivileged worker, create a new owner-only directory outside the checkout. Put `candidate.json` and `reviewers.json` in it. The latter maps `technical` and `owner` to two distinct public keys. Use the dedicated loopback PostgreSQL instance and restricted workflow role. This source edition omits the trusted launcher installation. Run `python3 tools/engineering-workspace/source_worker.py EXCHANGE PRIVATE_WORKFLOW_HOME`. The worker revalidates the baseline and plan and requests isolated verification. The CLI needs a new directory per run.
- At each pause, return the current `record.json` and `candidate.patch` to the appropriate reviewer. Read the test results and compare all changes with the confirmed scope. On a separate reviewer machine, run `python3 tools/engineering-workspace/source_review.py sign --key PRIVATE_FILE --record record.json --patch candidate.patch --role technical --decision approve --evidence FULL_EVIDENCE_SHA256`. Use `reject` to decline. The owner uses the updated record and `--role owner` after technical approval.
- Deliver each decision atomically as `technical.json` or `owner.json` with string fields `decision` and `signature`. The worker exercises invalid signatures and stale evidence before submitting each actual decision. Rejection or a timeout stops the exercise. No decision is inferred.
- Only after both approvals, inspect the latest record and deliver `promote.json` with `run` from `trace.run` and `evidenceSha256` from `trace.binding`. Promotion and smoke testing target a disposable Git repository. Recheck the final record and patch with the offline verifier. The record contains the request and answers. Review every field before sharing.

## Operator setup

Follow the [local setup](../README.md#local-workshop). The checked-in sample works without a model. For fresh inference, provision a local-only Ollama server on loopback port 11434 with an installed coding model, block network egress and set `URL_SOURCE_MODEL` to its local name before starting the Workshop. The adapter uses the JSON generate operation, a 32K context and a 120-second read timeout. It cannot install models or configure the server. Do not expose provider keys to the worker. The hosted model service is absent from this edition.

Source journals are private to the signed-in session. Sign-out ends browser access to those drafts. Separate tabs sharing one login use revision checks to prevent stale submissions. The host retains private audit data. Use synthetic input and review exported evidence before sharing. Policy and restore controls affect everyone using the same local shortener.

## Reproduce the checks

Run these commands from the source root with the [Workshop dependencies](../README.md#local-workshop) installed. Run the database command in the subshell shown to keep existing database settings out of the test. Install `cryptography` separately to include the signature checks. The Maven command needs a disposable PostgreSQL instance and a populated cache or permission to download dependencies.

```sh
python3 -B tools/engineering-workspace/test_source_agent.py
python3 -B tools/engineering-workspace/test_source_flow.py
(
  unset WORKFLOW_DB_URL WORKFLOW_DB_USER WORKFLOW_DB_PASSWORD
  bash tools/with-postgres.sh mvn -B -f workflow/pom.xml verify
)
```

The following tests document the separate worker environment. For the source edition's runnable graph exercises, use [the graph walkthrough](../README.md#run-the-graph). These two additional tests require a dedicated, unprivileged Linux test worker, its trusted launcher and a migrated disposable database. Each creates an ephemeral account, uses simulated review decisions, checks refusal of a stale brief digest and promotes only to an isolated test target. Run them with separate workflow homes to retain both exports.

```sh
python3 -B tools/engineering-workspace/test_source_engine.py
TEST_SOURCE_GENERIC=1 python3 -B tools/engineering-workspace/test_source_engine.py
```

The first test uses the recorded password proposal. The second supplies a synthetic model response for an unrelated request about declining a destination host. Both use the actual worker. Neither measures live inference quality or constitutes a production authorization.
