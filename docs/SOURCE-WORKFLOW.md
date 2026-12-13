# From a request to a tested source change

For the website demonstration, [download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip) and select **Live workflow** in `Evidence/Review.html`. The owner signed the URL validation change in the browser. It went to disposable Git.

This guide follows the earlier label example. See [browser review](SOURCE-DESK.md) for the connected workflow and [project overview](../README.md) for downloads and checksums.

## Start with a fresh change

**“Let creators attach a short label to a link.”** The model asked about access, validation, compatibility and errors. With the requester’s permission, the operator chose the test scope, answered and confirmed six criteria. The signed-in Codex CLI used two turns to clarify the request and one to generate code.

| What to inspect | What happened |
|---|---|
| [Questions, answers and plan](evidence/publication/source-proof.json) | Four tasks. Storage came before the API. Tests and documentation could then run together. The adapter built the patch from the proposed files. |
| [Tested patch](evidence/publication/source-proof.patch) | The 14 files cover a nullable field, API handlers, tests and usage notes. Labels are optional and visible to anyone with the code. Redirects omit them. |
| [Independent contract](../scenarios/labeled-links/requirement.md) and [checks](../scenarios/contract-lib/label_checks.py) | A separate agent wrote the checks without the candidate. The isolated worker passed the module tests, 30 compatibility checks and five feature checks. The scheduler recorded a security scan and release readiness. |
| [Review and release](evidence/publication/source-proof.json) | The reviewer matched the reviewed and tested Git trees. Both gates rejected invalid signatures and stale evidence. Two signed decisions authorized isolated promotion. **All 15 tasks passed**, including smoke testing. |

Creators can set a public label of 1–40 Unicode code points after trimming. Invalid values return HTTP 400 before storage. Independent checks include 40 supplementary characters, duplicates, older clients and restart. For a summary, choose **View code and tests** in the Workshop.

### Verify the evidence offline

Run this local check from the repository root with Python 3 and `cryptography` installed.

```sh
python3 tools/engineering-workspace/source_review.py verify \
  --record docs/evidence/publication/source-proof.json \
  --patch docs/evidence/publication/source-proof.patch
```

The verifier checks the answers and recalculates hashes for the brief, plan, contract and patch. It verifies both Ed25519 decisions against the run, role, commit and test evidence.

A second AI agent performed technical review. The owner approved in chat and delegated signing. One operator held both demo keys. The signatures prove key possession. Production would require verified identities and separate custody. Model use and timing are operator records. See [what the evidence proves](REVIEW.md#what-the-evidence-proves) for limits on reproducing tests and verifying the later smoke result.

## Try the example without a model

Sign in to the [local Workshop](../README.md#local-workshop). Under **Engineering Access → View code and tests**, the [earlier examples](evidence/publication/source-workflow.json) show a saved password proposal (17 tasks, 34 checks) and a simulated model response (14 tasks, 30 checks). Both used a real worker, database and tests with simulated decisions. Both passed smoke testing after isolated promotion.

1. Select **Try password protection**. The recorded request is “Add password-protected short links.” Never enter an actual password.
2. To follow the tested plan, choose optional protection for new links, hidden metadata, one redirect per unlock and five attempts per minute with 12–128 characters. The four answers start blank. Other choices pause until a matching contract is available.
3. Review the request and checks. **Confirm and load recorded plan** opens six saved tasks without a model call. Hashing and migration can start together. The access layer needs both.
4. With a trusted worker, choose **Inspect execution and review gates**. Check the patch and results. The technical decision, owner decision and isolated promotion are simulations. Without a worker, the exercise ends at the plan.
5. **Change this scope** reopens the questions and links a new revision. The old submission stays in the history and can no longer be approved or promoted. Completed promotions remain on record.

For an example of replanning **within one persisted run**, choose **Compare two versions**. Add expiration after reviewing destination policy. The recorded run retains work, adds a task and rejects the old approval.

## Enter a different requirement

For fresh local generation, complete the [operator setup](#operator-setup) first. Choose **Plan a code change** with a synthetic request in the main field. The starting point is the stage 1 Java shortener. The adapter sends the request, prior answers and a source inventory to an operator-configured local model. The requester sees any follow-up questions before implementation. Each answer set updates the revision. Review the proposed scope and measurable criteria before **Confirm and generate with local AI** sends the confirmed brief and bounded project files for generation.

The adapter builds a patch from complete files and task dependencies. It rejects overlapping work, missing or circular dependencies, changes outside allowed paths, build or existing test edits, and missing tests or API documentation.

The workflow checks the brief, plan and task hashes, saves dependencies in PostgreSQL and integrates the changes. Only the isolated verifier builds and runs proposed code.

- The [password profile](../scenarios/protected-links/requirement.md) adds independent checks for protected reads, unlock, bounds, storage, attempt limits and restart.
- The [general profile](../scenarios/source-change/requirement.md) checks backward compatibility, migration, restart and the existing API. Generated feature tests run with the module. A reviewer must establish that the tests actually cover the new behavior. A new trusted acceptance profile is needed for independent verification of a different feature.
- A failed model request never substitutes an example. An unavailable model leaves guided intake available. It cannot generate a new patch. A declined or failed change can be revised for a fresh attempt. The adapter does not automatically retry a model call.

## Ask a requester directly from a terminal

The guided prompt combines `interpret`, `answer`, `select-contract` and `confirm` in one journal. Use a private folder outside the repository and a Codex CLI signed in through ChatGPT. Each turn uses the operator’s allowance. Enter synthetic data only.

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

These steps need a dedicated worker with the trusted launcher, restricted database and built workflow JAR. You can verify the published records without a worker.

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

The first test uses the saved password proposal. The second uses a simulated model response to a request to block a destination host. Both exercise the real worker. Neither measures model quality or grants production approval.
