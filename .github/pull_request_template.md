## Change summary
- Refs #
- What changed and why:
- Intended user outcome and cause (not merely symptom):
- Existing behaviours preserved:
- Workaround, if any: constraint, removal condition and debt reference:
- Review tripwire findings and specific disposition (or not run):
- Intentional behaviour changes (or none):

## Granite 1 — test impact
[Quality engineering contract](../blob/develop/docs/GRANITE_1.md).
Use the [structured declaration schema and preflight](../blob/develop/docs/TEST_IMPACT.md)
for new contributions. Include a single `sc-test-impact-v1` JSON code block
bound to the final source-only SHA and actual merge-base; record all four
test dispositions. Do not commit the receipt itself into the tree whose SHA
it declares. During the preflight rollout, legacy queued PRs remain eligible
under existing rules.
For each affected behaviour, choose one disposition and name the relevant test cases:

| Behaviour or changed component | Added / updated / existing sufficient / not applicable | Test IDs and rationale |
| --- | --- | --- |
| | | |

For bug fixes, identify the original failure and regression reproducer. Record whether the same assertion failed before and passed after. For unchanged tests, explain why they already cover the affected behaviour. For nonbehavioural changes, explain why testing is not applicable.

- Contract and independent acceptance oracle:
- Tests-first revision and baseline red/green evidence (or concrete exception):
- Critical mutation names, expected broken behaviour, verdicts and surviving gaps (or why not applicable):
- Smoke evidence (or why not applicable):
- Performance budget and operation-count evidence (or why not applicable):

## Verification evidence
- Verification class (focused, full or nonbehavioural; explain selection):
- Real device (applicable device/platform evidence or unverified):
- Isolated GTK (historical only; normally not applicable to the headless runtime):
- Tested source SHA:
- Environment and platform:
- Commands:
- Passed / failed / skipped / not run:
- Evidence links (if available):
- Remaining gaps or known baseline failures:

## Review
- [ ] Existing behaviours and safety boundaries remain intact, or intentional changes are explicitly documented.
- [ ] Tests removed, relaxed or skipped by this change are identified with justification, or none.
- [ ] Evidence reflects actual execution; skipped or unexecuted checks are not reported as passed.
- [ ] No real receiver or unrelated host operation was used for testing.

This declaration does not replace required CI qualification. Leave incomplete evidence explicitly unverified.
