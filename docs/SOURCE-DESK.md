# Review a connected source change

For a quick review, [verify the recorded label change](../README.md#verify-the-signed-result). It needs no operator connection or model access. The [browser test record](evidence/publication/desk-proof.json) shows a separate completed rehearsal with that same patch. A real browser and worker ran with synthetic decisions. Only the original run used human authorization. The optional workflow below is for an attended run.

| Mode | Input | What runs now |
| --- | --- | --- |
| Evidence viewer | [Recorded result](evidence/publication/source-proof.json) | Read the earlier run and check its signatures locally. |
| Connected rehearsal | [Saved proposal](../scenarios/labeled-links/example/response.json) | Confirm the original answers. A worker repeats the build, independent checks and reviews using new demo keys. No inference call. |
| Connected generation | A synthetic request and your answers | The operator authorizes model calls for interpretation and generation. You confirm the brief before generation. The same isolated verification and review steps follow. |

## Browser walkthrough

1. In **Engineering Access**, enter a requirement and select **Open connected workflow**. Only an administrator sees this control on a gateway explicitly started with the connection enabled. Check the operator status and the selected checks before sending the request.
2. For a rehearsal, choose **Use the link label example** and **Start recorded rehearsal**. Select **Fill recorded answers**, inspect each answer and submit them. Fresh generation allows other answers and follow-up questions. Keep personal information and secrets out of all requests and answers.
3. Review the scope, criteria and independent checks. Confirm only if they reflect your intent. General compatibility tests cannot establish every new business rule. The label and password profiles add dedicated checks. Stop the run if the coverage is insufficient.
4. Inspect the task dependencies, exact patch, test totals and review details. After the technical reviewer signs, the browser verifies the technical decision and evidence against the confirmed brief. Review the patch and choose a signed approval or rejection.
5. Only after both approvals, **Promote isolated change** applies this revision to a disposable Git target and runs a smoke test. The running shortener stays unchanged. Download the record and patch, inspect them for sensitive data and [verify the signatures](../README.md#verify-the-signed-result) with the downloaded paths.

Keep the original tab open and signed in. Its private Ed25519 key is non-extractable and remains in memory. Closing or refreshing the tab loses it. Stop and ask the operator for another connection if a new key is needed. Each connection handles one run. Stopping prevents further handoffs. A model call, build or check already dispatched can finish.

## Operator prerequisites

The connection is disabled by default. An attended run requires a Linux gateway, a separate trusted Linux worker, an independent technical reviewer and an administrator using an Ed25519-capable browser on a secure origin. These are demonstration keys. They do not establish production identities.

The gateway only coordinates data. The [worker and review protocol](SOURCE-WORKFLOW.md#worker-and-review-protocol) requires a built workflow JAR, restricted PostgreSQL role and a separately provisioned launcher. This source edition omits launcher installation and deployment configuration. Never pass a browser session, model credentials or reviewer private keys to the worker.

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
