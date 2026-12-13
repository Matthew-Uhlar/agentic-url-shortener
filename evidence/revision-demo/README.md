# Change a requirement after verification

The first request asked for a hostname preview before creating a link. After technical review, the requester added an HTTPS indicator. The worker stopped the first run. The new version needed its own plan, tests and approvals.

## Follow the evidence

1. **Compare two generations.** The [first record](revision-1/record.json) and [repeat](repeat/record.json) used the same confirmed prompt. Both touched the same three files, with the endpoint first. The [first patch](revision-1/candidate.patch) and [second patch](repeat/candidate.patch) differ. The repeat stopped before approval.
2. **Check the handoff.** The [retirement receipt](revision-1/superseded.json) links the first record to `brief.supersedes` in the [new record](revision-2/record.json). The old technical decision applies only to the first run.
3. **Review the [revised patch](revision-2/candidate.patch).** It returns only `hostname` and `https`. The operator answered four initial questions and five after the change. Each brief had six criteria.
4. **Compare the [test runs](generation-comparison.json).** The [independent tests](ReviewerHostnamePreviewTest.java) used the same revised patch with Spring MVC and PostgreSQL. They checked the URL scheme, privacy, errors, row counts, creation and redirects.

| Proposal | Compatibility checks | Module tests | Recorded outcome |
|---|---:|---:|---|
| First | 30/30 | 150/150 | Technical approval, then retired |
| Same prompt again | 30/30 | Count omitted | No decision |
| Revised | 30/30 | 154/154 | Both approvals, isolated promotion and smoke passed |
| Revised with nine independent tests | 30/30 | 163/163 | Separate verification only |

The 163 tests include the original 154. Two generations cannot establish a general success rate.

## Check locally

Run from the source root or the extracted ZIP’s `Engineering` folder.

```sh
python3 evidence/revision-demo/check.py
```

The checker compares prompts, patches, task dependencies, revisions, approvals and test summaries. It skips Ed25519 signatures unless Python’s `cryptography` package is installed. It never runs generated code or calls a model.

To repeat the extra tests, use a separate checkout. Copy the Java test to `scenarios/contract-lib/reviewer-tests/stage1/` and review the modified verifier before isolated execution.

## Scope of the demonstration

The operator reported eight Codex turns using synthetic data. Three covered the original request, one repeated generation with the same interpretation, and four covered the revised request.

A separate agent reviewed the patches. The owner authorized signing and promotion of the revised candidate to disposable Git. All 14 tasks passed, including the smoke test. The shared website and Java app stayed unchanged.

Both demo keys were managed on one workstation. They cannot establish production identities. The summaries include receipt hashes. Without private receipts, the checker cannot reproduce the tests or authenticate the totals.
