# Test-impact declaration and staged audit (#5239)

Granite 1: test decisions are mandatory engineering work; evidence must be
honest. This version provides an object-only **preflight validator** and a
bounded, non-gating audit of declarations in the existing serial coordinator.
It adds no required hosted check and does not change merge admission, PATCH
allocation, rolling activation or promotion.

## Serial coordinator audit

The coordinator reads the PR body and audits one `sc-test-impact-v1` block
against the exact source head and changed Git objects with trusted develop
code. It never executes PR code. Missing, malformed, stale or structurally
invalid declarations are reported per PR; a structurally valid declaration is
labelled as self-reported evidence, with UNVERIFIED or nonpassing kinds shown.
The report is cached by source head and declaration digest. Transient
coordinator failures remain INCOMPLETE and retry on a later sweep. This is
compatibility measurement only: it does not block a queued PR or qualify a
build, and it adds no CI lane.

## Select the right tests

| Change | Expected evidence |
| --- | --- |
| Defect | Failing regression before, same assertion passing after; adjacent preserved contracts |
| New behaviour | Unit tests for decision logic, boundaries and failure paths; regression/integration tests for the user contract |
| Safety, ownership, security, durability, update continuity | Negative and stale-generation tests; fault injection and targeted mutation where useful; representative smoke journey |
| Performance | Deterministic work-count/budget tests plus measured fixture performance when practical |
| UI | Real headless browser interaction, accessibility, responsive geometry and recovery; no real receiver |
| Refactoring | Existing equivalent or stronger tests; explicit inventory of retired/replaced tests; verify unchanged behaviour |
| Pure prose | Rationale for tests not applicable; executable code, scripts, CI and test changes are not prose exemptions |

For every affected component explicitly choose a disposition for unit,
regression, mutation and smoke. Add or update tests, identify sufficient
existing tests, or explain why a kind is not applicable. A high-risk fence
normally warrants a curated mutation; avoid exhaustive low-value mutants
and duplicate CI. A bug fix normally warrants red/green evidence. Explain
exceptions, not just N/A. Integration tests may be named under regression
or smoke as appropriate. A passing test declaration is not proof of execution.

## Red–green–mutate evidence

Follow the [Granite cycle](GRANITE_1.md#contract--red--green--mutate--qualify).
Use the existing PR narrative for acceptance oracle, tests-first revision (or
specific exception), baseline red/green results and mutation names/results.
Describe what each mutation is meant to break, whether it was killed,
survived, invalid or not run, and any remaining protection gaps. A historical
bug reintroduced as a mutant is particularly valuable. Retain useful mutants
in the curated catalogue and select them with the existing `--only` flag.
A survivor is not proof of a product defect; it is a test-quality concern
unless the mutant is equivalent or outside the stated contract. Record why.

No new receipt schema or integration admission rule is introduced by this
guidance; the structured declaration and staged rollout remain authoritative.

## Review tripwires

The serial coordinator also runs the trusted scanner automatically on the actual
base/candidate pair before publication, at most once per pair per process
(with bounded 128-entry cache and eight-second timeout). Inspect its journal:
findings are review signals, not qualification. Missing/failed/timeout audits
remain INCOMPLETE. This rollout adds no independent integration veto, does not
execute candidate code and does not replace the existing lease, identity or
qualification gates. Resolve signals with root-cause evidence; measure audit
coverage and false positives before making particular rules mandatory (#5321).


Use a cheap, source-bound audit before handoff when a native checkout is
available:

```sh
base=$(git merge-base origin/develop HEAD)
head=$(git rev-parse HEAD)
python3 scripts/ci/review_tripwires.py --base "$base" --head "$head"
```

The tool compares only changed Python files in the two immutable revisions.
It reports new or increased syntactic warning signals, including removed
test functions, reduced assertion/expected-exception counts, duplicate
test scopes, literal/self-comparison assertions, skip/xfail markers,
exception handlers returning apparent success, broad silent handlers,
returns in finally and replacing an existing function with constant success.
Unchanged historical signals are not charged to the ticket. It does not
import candidate code, access the network or scan the entire repository.
It uses the existing test-impact Git reader, at most 100 changed Python
files and 2 MiB per blob, with bounded Git subprocesses.

Default exit 0 means the audit completed, not that findings are approved.
Exit 2 is an incomplete audit; `--strict` also returns 1 on findings for
reviewers who want that mode. Read each finding in context: legitimate
idempotence, expected exceptions, reviewed test migration and intentional
fallbacks may be flagged. Record specific rationale and independent
behavioural evidence. Do not silence the tool by weakening tests.

This is initially an advisory audit, not a new mandatory CI job. Static
signals are approximate; nested functions, dynamic tests, aliases,
JavaScript, changed parameter cases, complex assertions and equivalent-count
test weakening can escape detection. Counts can also hide replacement of
one existing warning with another. A clean report cannot establish root
cause or semantic correctness. Combine with the contract-first cycle,
negative controls, mutation evidence and existing invariant checks.
Under #5239/#5317 audit actual queue compatibility before coordinator
admission changes, cache by exact source identity and keep unrelated
tickets moving.

## Version 1 format

Put one JSON block with fence language `sc-test-impact-v1` in the source PR
body. Keep it external to Git to avoid a self-referential SHA. The `base` is
the actual merge-base with develop and `head` is the final source-only SHA
before coordinator allocation. Refresh the declaration when source changes.
A coordinator-generated version commit is not the source being declared.
An integrated candidate needs its own independent qualification.

Illustrative values only (replace both SHAs, paths, tests and rationale with
actual ones):

```json
{
  "schema": 1,
  "base": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "head": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "preserved": "Local playback never controls a receiver.",
  "impact": [
    {
      "paths": ["src/player.py", "tests/test_player.py"],
      "behaviour": "Reject stale local media identity.",
      "checks": {
        "unit": {
          "disposition": "not_applicable",
          "rationale": "The regression exercises the same small decision function."
        },
        "regression": {
          "disposition": "added",
          "rationale": "Protect the generation boundary.",
          "tests": ["tests/test_player.py::test_stale_generation"],
          "evidence": {
            "status": "unverified",
            "reason": "Native checkout unavailable; focused CI evidence pending."
          }
        },
        "mutation": {
          "disposition": "existing",
          "rationale": "Existing guard-removal mutant protects the same fence.",
          "tests": ["tests/test_player.py::test_stale_generation"],
          "evidence": {
            "status": "unverified",
            "reason": "Mutation run not yet executed."
          }
        },
        "smoke": {
          "disposition": "not_applicable",
          "rationale": "No change to the user journey beyond the guarded internal boundary."
        }
      }
    }
  ],
  "retired_tests": {}
}
```

Allowed dispositions: `added`, `updated`, `existing`, `not_applicable`.
Each requires rationale. Applicable checks require named pytest selectors
and an evidence object. Evidence status is `passed`, `failed`, `skipped`
or `unverified`. A passing claim requires exact source `sha`, actual
`command`, `environment`, integer `passed` > 0, `failed` = 0,
`skipped` = 0. Record links/logs and baseline comparison in the PR text.
For nonpassing evidence, give a concrete `reason`; do not count it as green.
An applicable check with mixed pass/skip results is not a clean pass. Retain
actual counts and platform gaps in the human-readable evidence. The existing
rules still refuse new/unclassified failures in checked shipments.

Each changed path appears exactly once. For every deleted Python test file,
`retired_tests` maps its path to `{"reason":"...", "replacements":["tests/test_new.py"]}`.
A rename is deletion plus addition, not an excuse to lose coverage. The serial
audit also reads exact base/head test blobs as syntax trees, without importing
or executing them. It reports module-level `test_` functions, direct methods
on `Test*` classes, missing declared selectors, added or removed scopes,
changed `parametrize` syntax, new skip/xfail signals and reduced assertion
counts. A removed scope can be described in `retired_test_nodes`, for example
`{"tests/test_old.py::test_session":{"reason":"...","replacements":["tests/test_new.py::test_session"]}}`.
That mapping is self-reported and review-only; it does not authorize a test
contract change or block the current queue. Changes to named ratchet/budget
tests also produce review signals.

The static inventory does not collect parameterized pytest case IDs or prove
that a named test ran or protects the claimed behaviour. Per-case IDs remain
UNVERIFIED, as do dynamic test generation, indirect skips, arbitrary semantic
weakening and test execution. Human review, mutation and exact-SHA evidence
remain required. N/A rationale and self-reported counts need review.

## Use the gate

Save only the JSON content to a temporary file outside the checkout:

```sh
base=$(git merge-base origin/develop HEAD)
head=$(git rev-parse HEAD)
python3 scripts/ci/test_impact_gate.py --base "$base" --head "$head" < /tmp/impact.json
```

The validator reads immutable Git objects using merge-base, diff and tree
inventory; it does not check out or execute candidate code or contact the
network. Input is limited to 128 KiB; each Git subprocess has a bounded
timeout. Use trusted develop's validator in any coordinator-side audit,
never a proposed branch's version. Exit 1 refuses the declaration.
Exit 0 means structurally valid, not independently verified. Explicit
nonpassing/UNVERIFIED kinds remain visible in output.

## Rollout without slowing the pipeline

1. Preflight validator and documentation (earlier slice). Run on new source declarations;
   legacy PRs and current rolling deployments are not blocked.
2. Under #5239, use the coordinator's non-gating declaration and node audit to
   measure compatibility on the existing queue. Extend receipt production and
   revalidation only after the report identifies concrete gaps; retain exact
   source identity, bounded work and per-ticket diagnostics. No extra CI lane.
3. Complete per-case and ratchet checks, then establish compatibility before
   mandatory admission for new handoffs. Grandfather already queued heads
   explicitly; no blanket bypass for future changes, and no unverified result
   promoted to passing.
4. Keep exact-SHA qualification and actual acceptance evidence separate.
   Reuse positive dependency-keyed evidence under existing rules, coalesce
   superseded work, and run bounded mutations where the change warrants it.
   No duplicate full suite per commit; no change to owner-only main,
   existing develop-to-test authority, or safe installed develop activation.

Measure queue dwell time, integration throughput and audit overhead before
and after activation. Stop or roll back a defective new gate, not the
existing safety fences. See [Granite 1](GRANITE_1.md),
[release flow](RELEASE_FLOW.md), [workflow](agents/workflow.md).

## Retiring tests on purpose (#9462)

The retention guard (`scripts/ci/check_pr_identity.py`) refuses a PR whose changed test
files lose a test scope. When the owner has decided that the code under test is removed,
the tests go with it by owner approval only, in the same way as a change to the visual
oracle:

1. The refusal names a digest: `test scopes removed from changed test files (owner approval
   digest <64 hex>): <names>`. The digest is the SHA-256 of that exact list of names, so it
   approves this set of removals and no other.
2. The owner reviews the list and adds the digest to `SC_TEST_RETIREMENT_DIGESTS`
   (whitespace-separated) in the coordinator's environment, and to the repository variable
   of the same name for the hosted identity check.
3. The next sweep admits the PR. Removing one more test changes the list and the digest.

A comment, a label, the PR description or a `retired_tests` declaration grants nothing;
agents never set the variable. A malformed value refuses every PR rather than admitting
any. A type change or an unreadable test file is never excused. Remove a digest once its
PR has merged.
