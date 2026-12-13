# Change a requirement after verification

The first proposal would let a caller preview a destination's hostname before creating a link. After its technical review, the operator asked for an HTTPS flag too. The worker stopped the old run before the new interpretation. The replacement has its own plan, patch, tests and approval gates.

## Follow the evidence

1. Open [the first record](revision-1/record.json) and compare [its patch](revision-1/candidate.patch) with [the second generation from the same prompt](repeat/candidate.patch). Both proposals touched the same three files. Both put the endpoint before tests and documentation. Their response and patch hashes differ. [The repeat](repeat/record.json) stopped for technical review and was never approved.
2. Read [the retirement receipt](revision-1/superseded.json). The first record is the snapshot immediately before retirement. Its technical decision belongs to that run alone. The receipt links its digest to the next request. Find the same previous scope in `brief.supersedes` in [the new record](revision-2/record.json).
3. Inspect [the revised patch](revision-2/candidate.patch). The success response contains just `hostname` and `https`. The operator answered four initial questions and five on the updated request, including a follow-up about HTTP status. Each confirmed brief had six criteria.
4. Inspect [the independent tests](ReviewerHostnamePreviewTest.java) and [the comparison](generation-comparison.json). The separate test run used the exact revised candidate and patch. Spring MVC ran in process with PostgreSQL. The tests check scheme handling, response privacy, error cases, row counts and the existing creation and redirect routes.

| Proposal | Compatibility checks | Module tests | Recorded outcome |
|---|---:|---:|---|
| First | 30/30 | 150/150 | Technical approval, then retired |
| Same prompt again | 30/30 | Count omitted | No decision |
| Revised | 30/30 | 154/154 | Both approvals, isolated promotion and smoke passed |
| Revised with nine independent tests | 30/30 | 163/163 | Separate verification only |

The 163 tests include the 154 tests from the regular suite. The repeated prompt is a two-sample comparison. It does not establish a general success rate.

## Check locally

From the repository root or the extracted ZIP's `Engineering` folder, run the following command.

```sh
python3 evidence/revision-demo/check.py
```

This compares the recorded prompt hashes, patch bytes, dependency structure, linked scopes, approval fields and test summaries. With Python's `cryptography` package installed it also verifies Ed25519 signatures. Otherwise it reports that step as skipped. It never executes the patches or calls a model. To repeat the added tests in an isolated verifier, copy the Java file into `scenarios/contract-lib/reviewer-tests/stage1/` in a separate test checkout and review the changed verifier before use.

## Scope of the demonstration

This local exercise used the source adapter, a trusted worker and disposable Git. It used sample answers and eight Codex turns. Three covered the first brief and generation, one repeated generation using the same confirmed brief, and four covered the updated brief and generation. The repeat carries the original interpretation metadata. Model usage is operator-reported. All URLs, user information in URL examples and test data are synthetic.

A separate agent reviewed the patches. The owner explicitly authorized the operator to sign the revised candidate and promote it to disposable Git. All 14 tasks succeeded, including the smoke test. The temporary keys attest to decisions within the demo. Both roles were managed on one workstation. These records do not establish production identities. The summaries report worker results and receipt hashes. Raw private receipts are omitted, so the local check cannot reproduce the tests or authenticate the reported totals. The hosted shortener and the released Java application are unchanged by these proposals.
