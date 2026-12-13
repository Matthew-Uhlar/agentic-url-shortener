# Review a connected source change

**Review the website recording.** [Download the ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip) and open **Live workflow** in `Evidence/Review.html`. Follow four questions through the URL validation patch and owner signature. The operator promoted that revision to disposable Git. The shared service stayed unchanged.

**Compare the label runs.** The [original run](evidence/publication/source-proof.json) used new model output and a delegated signature. The [browser rehearsal](evidence/publication/desk-proof.json) used a saved proposal and simulated decisions. [Verify both runs locally](REVIEW.md#verify-the-earlier-label-runs).

| Mode | Input | What runs now |
| --- | --- | --- |
| Evidence viewer | Saved records | Inspect the recorded checks and decisions. Verification uses the [local commands](../README.md#verify-the-signed-result). |
| Connected rehearsal | [Saved label proposal](../scenarios/labeled-links/example/response.json) | Confirm the original answers. The worker repeats the build and independent checks. Both review roles decide again. No model call is made. |
| Connected generation | A synthetic request and your answers | The operator authorizes model calls for interpretation and generation. You confirm the brief before generation. The same isolated verification and review steps follow. |

## Browser walkthrough

Have the operator and reviewers ready. The 30-minute idle timeout still applies while the browser polls. Both versions share the same attempt limits and one hour from operator connection.

You need a configured gateway, administrator and available operator. See [operator prerequisites](#operator-prerequisites).

1. Select **Engineering Access → Open connected workflow**. Check the mode and operator status. Use synthetic data only.
2. Choose a path.
   - **New request** — Enter the requirement, select the checks and choose **Send requirement to operator**. Answer any follow-up questions.
   - **Rehearsal** — Choose **Use the link label example → Start recorded rehearsal → Fill recorded answers**. Review and submit those answers.
3. Confirm the scope and criteria only if the checks cover your request. General checks cover compatibility. The label and password examples add feature tests. Stop if coverage is insufficient.
4. Inspect the tasks, dependencies, patch and test results. The browser verifies the technical reviewer’s signature against your confirmed request and evidence. Sign approval or rejection.
5. With both approvals, **Promote isolated change** sends the revision to disposable Git and runs a smoke test. Download the record and patch. Check for sensitive data. Follow the [verification example](SOURCE-WORKFLOW.md#verify-the-evidence-offline) with your `record.json` and `candidate.patch`.

**Keep the original tab open and signed in.** Closing or refreshing loses the temporary Ed25519 key and requires a new connection. Each connection handles one request and one optional revision. Stopping prevents further handoffs. Work already underway can finish.

## Change the requirement before promotion

For a fresh request, choose **Replace this request** once before promotion. You can do this during owner review or after signing. Describe the full revised request and select the checks. This requires a live operator session. Recorded rehearsals lack this option.

1. The worker stops the original run. Its plan and decisions stay in the history. They cannot authorize the replacement.
2. Answer the new questions. Compare the criteria and affected files, then confirm the revised request.
3. The worker creates a linked plan, rebuilds from the original source and repeats the checks. Both reviewers must decide again. Stopping the replacement leaves the old run closed.

The [hostname and HTTPS example](../evidence/revision-demo/README.md) compares both patches, the independent tests and a repeated prompt. It used the local operator and worker directly.

## Operator prerequisites

The connection is disabled by default. An attended run requires a Linux gateway, a separate trusted Linux worker, an independent technical reviewer and an administrator using an Ed25519-capable browser on a secure origin. These are demonstration keys. They do not establish production identities.

The gateway coordinates the request. The worker now validates a single copy of the proposed files. The website recording predates this fix. The [worker](SOURCE-WORKFLOW.md#worker-and-review-protocol) needs a built workflow JAR, restricted PostgreSQL role and trusted launcher. This edition omits launcher installation and deployment settings. Never send the worker a session, model credentials or signing keys.

For a local rehearsal on a provisioned setup, use the [Workshop environment](../README.md#local-workshop) with the Python `cryptography` package installed. Start the gateway with the option below in place of the usual serve command. Keep its data directory private.

```bash
python3 -B tools/engineering-workspace/server.py serve --home "$HOME/.url-demo-data" --source-desk
```

The technical reviewer supplies only their public Ed25519 key. Keep the signing key outside the exchange. Use a new empty private exchange and a new worker home outside the checkout. Run `umask 077` in each environment. The account running each process must own its exchange directory and files. Directories must have mode `0700`, and files should have mode `0600`. The local rehearsal below assumes the operator and isolated worker share only that exchange through a restricted mount with matching user IDs. Supply the absolute paths and public key in the variables shown.

```bash
# Dedicated worker environment
python3 -B tools/engineering-workspace/source_worker.py "$EXCHANGE" "$WORKER_HOME" --await-candidate
```

```bash
# Operator on the local gateway account
python3 -B tools/engineering-workspace/source_operator.py \
  --socket "$HOME/.url-demo-data/source-desk.sock" \
  --exchange "$EXCHANGE" --technical-public "$TECHNICAL_PUBLIC" --recorded
```

The technical reviewer independently checks `record.json` and `candidate.patch` before supplying `technical.json`. Follow the [signing protocol](SOURCE-WORKFLOW.md#worker-and-review-protocol) for that role only. The owner signs in the original browser tab. The connected operator relays the owner's decision and any later promotion request.

For a fresh request, omit `--recorded` only on an operator machine with a signed-in Codex CLI and an approved data-sharing arrangement. Each turn uses the operator’s account allowance. Interpretation sends the request, prior answers and file inventory. Generation sends the confirmed brief and sample project. The operator approves each transfer separately.

## Check the coordinator locally

With the Workshop dependencies and `cryptography` installed on Linux, run the focused tests from the source root. The tests use synthetic accounts and model responses. They cover session ownership, explicit consent, the confirmation digest, disconnection and refusal of late results.

```bash
(cd tools/engineering-workspace && python3 -B -m unittest test_source_desk)
```

## Inspect the implementation

- [Gateway coordination and session checks](../tools/engineering-workspace/source_desk.py)
- [Operator consent and worker exchange](../tools/engineering-workspace/source_operator.py)
- [Verification and gated promotion](../tools/engineering-workspace/source_worker.py)
- [Review message, signing and verification](../tools/engineering-workspace/source_review.py)
- [Browser controls and signature checks](../tools/engineering-workspace/ui/platform.js)
