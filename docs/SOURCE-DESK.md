# Review a connected source change

**Watch the completed website run.** [Download the reviewer ZIP](https://github.com/Matthew-Uhlar/agentic-url-shortener/releases/latest/download/Agentic-URL-Shortener-Reviewer.zip), extract it and open `Evidence/Review.html` → **Live workflow**. You can inspect the URL-validation request, four clarifications, exact patch and approval without a live session. The owner signed the tested revision in the browser. The operator promoted it to disposable Git at the owner’s direction. The shared shortener stayed unchanged.

**Compare the earlier label runs.** [Verify both records locally](../README.md#verify-the-signed-result). The [original run](evidence/publication/source-proof.json) used fresh model output and an owner-authorized signature delegated in chat. The [browser rehearsal](evidence/publication/desk-proof.json) used the saved proposal and two synthetic decisions. Each run had its own verification and promotion.

| Mode | Input | What runs now |
| --- | --- | --- |
| Evidence viewer | Saved records | Inspect the recorded checks and decisions. Verification uses the [local commands](../README.md#verify-the-signed-result). |
| Connected rehearsal | [Saved label proposal](../scenarios/labeled-links/example/response.json) | Confirm the original answers. The worker repeats the build and independent checks. Both review roles decide again. No model call is made. |
| Connected generation | A synthetic request and your answers | The operator authorizes model calls for interpretation and generation. You confirm the brief before generation. The same isolated verification and review steps follow. |

## Browser walkthrough

Have the operator and reviewers ready before starting. Browser polling does not extend the 30-minute idle timeout. A connection lasts at most one hour from operator attachment. Both versions share a time and attempt limit. A replacement does not reset the clock.

These steps require a configured gateway, an administrator and an available operator. For setup, see [operator prerequisites](#operator-prerequisites).

1. In **Engineering Access**, select **Open connected workflow**. Check the operator status and mode before sending anything. For a fresh request, enter the requirement in the main field, choose the applicable acceptance checks and select **Send requirement to operator**.
2. For a rehearsal, choose **Use the link label example** and **Start recorded rehearsal**. Select **Fill recorded answers**, inspect each answer and submit them. Fresh generation allows other answers and follow-up questions. Keep personal information and secrets out of all requests and answers.
3. Review the scope, criteria and independent checks. Confirm only if they reflect your intent. General compatibility tests cannot establish every new business rule. The label and password profiles add dedicated checks. Stop the run if the coverage is insufficient.
4. Inspect the task dependencies, exact patch, test totals and review details. After the technical reviewer signs, the browser verifies the technical decision and evidence against the confirmed brief. Review the patch and choose a signed approval or rejection.
5. Only after both approvals, **Promote isolated change** applies this revision to a disposable Git target and runs a smoke test. The running shortener stays unchanged. Download the record and patch, inspect them for sensitive data and [verify the signatures](../README.md#verify-the-signed-result) using the downloaded `record.json` and `candidate.patch` as the `--record` and `--patch` inputs to `source_review.py verify`.

Keep the original tab open and signed in. Its private Ed25519 key is non-extractable and remains in memory. Closing or refreshing the tab loses it. Stop and ask the operator for another connection if a new key is needed. Each connection handles one request and up to one scope revision. Stopping prevents further handoffs. A model call, build or check already dispatched can finish.

## Change the requirement before promotion

On a gateway and worker running this source revision, use **Replace this request** once during owner review or after owner approval. Describe the complete new scope and choose the acceptance checks. This option requires a fresh operator session. It is unavailable during recorded rehearsals.

The worker retires the earlier run before requesting a new interpretation. The same browser session keeps the history. The replacement uses a separate graph because the original input and plan are immutable. Earlier decisions cannot authorize promotion. Check the new questions, compare criteria and file paths, then confirm the revised brief. The worker rebuilds from the trusted baseline, reruns checks and requires both decisions again. A stopped or failed replacement leaves the old run retired.

Read the [hostname and HTTPS exercise](../evidence/revision-demo/README.md) for the exact before and after patches, an independent test suite and a second generation from the same prompt. This local exercise used the operator adapter and worker directly.

## Operator prerequisites

The connection is disabled by default. An attended run requires a Linux gateway, a separate trusted Linux worker, an independent technical reviewer and an administrator using an Ed25519-capable browser on a secure origin. These are demonstration keys. They do not establish production identities.

The gateway coordinates data for source changes. The worker reads and validates the candidate in one pass before materializing its files. The published website session predates this reader update. The [worker and review protocol](SOURCE-WORKFLOW.md#worker-and-review-protocol) requires a built workflow JAR, restricted PostgreSQL role and a separately provisioned launcher. This source edition omits launcher installation and deployment configuration. Never pass a browser session, model credentials or reviewer private keys to the worker.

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
