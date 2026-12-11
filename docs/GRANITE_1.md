# Granite 1 — the SmoothCast quality engineering programme

Owner directive, 9 December 2026. Applies to **every** subsequent change,
not just the 2.8.0 release. Our competitive advantage is cumulative,
demonstrable reliability: build the test that describes the product
contract first, then implement the smallest solution that satisfies it.
A feature or optimisation is not finished until its protection is durable.
No finite suite proves absence of defects; perfect coverage and zero
regressions are engineering aspirations, never unsupported claims.

## Competitive-grade engineering is non-negotiable

Owner directive, 9 December 2026. SmoothCast aspires to be a serious
competitor in media playback and distributed media orchestration.
Exceptional software design is therefore a standing engineering
requirement, not discretionary polish or something to defer until the
product is established. Ambition is not evidence of competitive parity.

Human product judgement and agent engineering work in tandem. Every
agent must protect the established product contract, challenge weak
decisions with evidence and deliver improvements that remain valuable
after the original conversation is gone.

- Define the experience and acceptance oracle first. Apply the
  [contract-first cycle](#contract--red--green--mutate--qualify),
  including independent black-box regression protection and realistic
  mutations where they materially strengthen confidence.
- Prefer coherent, economical architecture: single authorities, explicit
  ownership, bounded resource use, isolation, recovery and measured
  performance. A feature that adds avoidable fragility is not progress.
- Make Live an exceptional first impression: intuitive, responsive,
  visually polished and truthful. Consider edge cases and the smallest
  recurring dogfooding irritations part of product quality.
- Treat regression, undocumented behavioural drift and unmeasured
  technical debt as engineering defects. Preserve proven guarantees and
  record remaining debt as specific, actionable work.
- Demonstrate competitive quality through repeatable evidence: correct
  media output, latency and resource budgets, reliability, compatibility
  and real user journeys. Do not infer superiority from feature count,
  development speed or token consumption.
- Keep rapid source integration and rolling deployment through focused
  verification, valid evidence reuse and the existing exact-SHA gates.
  Never trade away correctness for throughput or impose unnecessary
  ceremony. Apply the existing risk-weighted test requirements and
  report all evidence gaps honestly.

**Elite engineering is the baseline; excellence must be demonstrable.**
The existing Granite definition of done, invariant ratchets, test-impact
declarations and qualification authorities implement this standard.
No separate release gate or approval lane is created by this directive.

## Elegance before optimisation

Owner directive, 9 December 2026. Inspired by the Lotus engineering ethos,
adapted to software rather than presented as a literal quotation:

**Start with elegance. Refine through simplicity. Optimise with evidence.
Protect with Granite.**

This is a project-wide design principle, not a release-specific slogan.
Elegant design satisfies the entire product contract with the fewest
necessary concepts, moving parts and exceptional paths. Simplicity is
clarity of behaviour and ownership, not merely fewer lines of code.
Lightness means less unnecessary CPU, memory, I/O, traffic, dependency
weight, latency and engineering effort. Do not remove essential resilience,
security, compatibility, accessibility or observability to make a design
look simpler.

- Establish the independent behavioural contract and its tests first.
  Consider the simplest coherent design before introducing a workaround,
  service, cache, timer, thread, dependency, protocol or abstraction.
  Reuse an existing authority or mechanism when its contract fits.
- Design out unnecessary work: one owner for each mutable state, explicit
  lifetimes and cancellation, bounded queues, coalesced updates, efficient
  data paths and predictable recovery. Keep complexity local to the problem
  that genuinely requires it. Do not force unlike contracts into a single
  abstraction or introduce global coordination merely to reduce code.
- Make the correct, elegant implementation work before tuning it. Choose
  appropriate algorithms and resource bounds from the outset; do not defer
  obvious asymptotic or architectural defects as premature optimisation.
  Measure bottlenecks against a representative workload, choose the
  highest-value improvement and compare before/after results. Keep the
  simpler implementation if the additional complexity has no demonstrated
  benefit. Report unmeasured gains as hypotheses.
- In mesh and playback, prefer direct authorised data paths and independent
  responsive control; add caching, prediction, replication or concurrency
  only where the contract and evidence justify them. Preserve correctness
  under partitions, stale evidence, overload and failover. In UI design,
  make common actions obvious, advanced features accessible, state truthful
  and layout compact without clutter or redundant controls.
- Apply the same discipline to testing and agent work: small independent
  deterministic oracles, reusable fixtures, targeted fault injection and
  meaningful mutations, followed by the appropriate integration and
  qualification checks. Reuse valid exact-source evidence; minimise
  unnecessary tokens, repeated context retrieval and CPU work, not the
  strength of the evidence. Protect both correctness and efficiency with
  stable regression assertions and measured budgets.

Use the existing ticket, design review and test-impact declaration to
record material trade-offs, rejected complexity and the evidence for an
optimisation. No extra mandatory form, gate, blanket refactor or workflow
is created. Remove proven avoidable complexity in bounded protected
slices; preserve compatibility and rollback. Complexity is justified by
the problem and evidence, never by ambition alone.

## Prevent superficial fixes and false success

Owner directive, 9 December 2026. A ticket describes a desired outcome,
not permission to satisfy its literal wording while violating the wider
product contract. Diagnose the cause before choosing a fix. A plausible
looking patch or green test run is not enough if the underlying defect
remains. Treat misleading success and weakened protection as defects.

Before behavioural implementation, identify the intended user outcome,
affected authority, failure mechanism, preserved contracts and independent
oracle. Check related paths and prior decisions; if a proposed fix is a
shim, determine why the canonical mechanism cannot be corrected instead.
A workaround is exceptional: document the specific constraint, bounded
scope, failure behaviour, removal condition and debt ticket. Do not
introduce a second authority, unconditional success, silent fallback or
unbounded retry merely to make a ticket appear complete.

Before handoff, inspect the diff against the original acceptance contract.
Check that the test distinguishes a genuine successful outcome from a
no-op, fabricated acknowledgement, swallowed error or stale state.
Challenge the fix with adjacent behaviours and realistic failure injection.
Where the consequence is serious or the intended contract is ambiguous,
seek independent review of the relevant code and evidence; no blanket
second-agent requirement or competing integration process.

Use the [review tripwires](TEST_IMPACT.md#review-tripwires) to surface
common shortcut patterns in changed Python files. Resolve findings with
specific evidence, not boilerplate self-approval. A clean audit cannot
prove intent, semantic correctness or absence of shims; the black-box
contract and qualification remain authoritative.

**Fix the cause, not the symptom. Never manufacture success.**

## Definition of done

1. Read the current develop, ticket acceptance and affected invariants.
   Inspect history where an earlier working feature might have regressed.
   State changed and preserved behaviours before editing.
2. Write the failing test first for a defect or new behaviour. Prefer the
   smallest deterministic reproducer using actual shipped code and an
   independent oracle. Demonstrate red on the original implementation
   and green on the corrected one; document exceptions where the baseline
   cannot run or the assertion is already covered.
3. Exercise positive, negative, boundary, malformed, duplicate, stale,
   failure, restart, concurrency and cancellation paths as applicable.
   Preserve all existing contracts, not merely the new happy path.
4. Protect performance with stable operation counts, allocations, bytes,
   queue bounds and virtual-clock deadlines; complement with measured
   p50/p95/p99, CPU, memory and I/O benchmarks on controlled environments.
   Never claim production gains from an isolated count alone.
5. Add or update integration and smoke journeys for affected user-visible
   and installation behaviours. Cover direct/remux/transcode, subtitles,
   A/V timing, queue and receipt durability, receiver compatibility, mesh
   partitions and update continuity as applicable. Reuse virtual clocks,
   the existing fake receivers, loopback, synthetic media and device lab
   (#5123). Never touch live media, real receivers or the user's desktop.
6. Mutation-test important fences and performance contracts: remove a
   guard, reverse a condition, introduce a stale generation or restore
   redundant work and prove the corresponding regression detects it.
   Use the existing bounded curated harness, not an unrestricted mutant
   explosion. Add fuzz/property-based tests when useful.
7. Complete the PR test-impact declaration (#5219): named tests added,
   updated, existing sufficient (with rationale) or not applicable
   (nonbehavioural evidence); actual tested SHA, environment, commands,
   outcomes, baseline failures, skips and gaps. A checked box is not proof.
   Never report unexecuted tests or simulations as native/hardware proof.
8. Submit source-only via the canonical serial coordinator. Run risk-weighted
   checks: static checks plus the tests your change adds or edits; every
   other impacted test is owed to batch certification and test promotion and
   stays UNVERIFIED (owner direction 2026-12-11). Only exact-SHA
   qualification and applicable passing acceptance evidence permit promotion
   and closure under the existing rules. Do not hold a lease waiting for
   optional CI. No change to release authority.

## Contract → red → green → mutate → qualify

Owner directive, 9 December 2026. Establish what good looks like before
choosing its implementation. The acceptance oracle must be independent
of the production code it is intended to protect. For a new feature,
define observable behaviour, negative outcomes, measurable budgets and
preserved contracts; for a visual change, define the interaction, layout,
responsive states and accessibility expectations before changing styling.

1. **Contract:** record acceptance and preserved behaviour in the existing
   ticket; identify how an independent observer can distinguish correct
   from incorrect behaviour. Challenge an unclear or unsound requirement.
2. **Red:** write and preferably commit the contract tests before the
   implementation. Run them on the original source. A genuine regression
   should fail on the intended assertion, not on missing infrastructure.
   Existing sufficient coverage or an already-correct baseline is a
   legitimate exception; record it. Never manufacture a red result.
3. **Green:** implement the smallest coherent change, run the same tests
   without relaxing their oracle, and run adjacent preserved-behaviour
   checks. Refactor only while the contract remains protected.
4. **Mutate:** on a green baseline, deliberately reintroduce a realistic
   defect or remove a critical guard in a disposable worktree. Require the
   same selected cases and an assertion failure attributable to the changed
   behaviour. A surviving non-equivalent mutation means a protection gap:
   strengthen the oracle, not the production code merely to kill a mutant.
   Skips, collection errors, timeouts, crashes and missing evidence are
   invalid, not kills. Record equivalent or low-value mutants separately.
5. **Restore and qualify:** restore original source, retain the new tests
   and useful curated mutation, confirm the clean tree's green evidence
   (rerun after restoration if integrity or test state is uncertain), and
   submit the source-bound declaration. A source test is not qualification
   of the integrated candidate.

Use this order for behavioural work, with risk-weighted mutation selection:
critical ownership, authorisation, durability, playback, recovery and
historical regression fences should have realistic negative controls.
For ordinary low-risk changes, explain why a mutation adds no useful
coverage. Keep the sequence within the existing ticket and CI/CD protocol;
no parallel gate, duplicate full regression run or blanket mutation quota.
Do not delay an otherwise safe integration merely to run unrelated mutants.
Missing evidence is UNVERIFIED, and existing mandatory gates remain binding.
The existing runner can execute focused native evidence for reviewed merged
source when needed; never confuse this with release qualification.

**Define good. Prove the failure. Implement good. Try to break good.
Protect it forever.**

## Context discipline: quality must compound

Owner directive, 9 December 2026. High development velocity is valuable only
when engineering quality compounds faster than complexity. In a large,
rapidly evolving codebase, even a subtle loss of context, misunderstood
requirement or unsupported assumption can introduce a defect that appears
harmless in isolation. Left unchallenged, such defects accumulate, obscure
original decisions and create disproportionately expensive technical debt.
Neither human experience nor agent reasoning is infallible.

Our defences are executable tests, explicit rules, durable architectural
decisions, evidence-based qualification and a shared engineering doctrine.
Dogfood the product, scrutinise the smallest details, challenge assumptions
and turn each confirmed lesson into lasting protection.

- Keep sessions and implementation slices bounded by one ticket and a
  clear acceptance contract. Do not let an extended conversation gradually
  expand the scope or silently redefine a settled requirement.
- At each new slice, and after a context reset, interruption, handover or
  material source change, re-read the relevant owner decisions, ticket,
  current source and protecting tests. Resolve conflicting requirements
  against the authoritative record; do not infer missing intent from
  conversational momentum. If uncertainty affects correctness, preserve
  the work and escalate the specific decision.
- When context becomes unreliable, stop expanding the task. Record the
  exact base/source SHA, intended and preserved behaviour, verified facts,
  assumptions, actual evidence, gaps and next action in the existing
  ticket/PR handover. Resume from that durable record, not a long transcript.
  Revalidate assumptions rather than blindly repeating previous reasoning.
- Test the important assumptions, not just the implementation's happy path.
  Preserve existing regression tests and invariants; add negative, boundary,
  fault and targeted mutation checks where they reveal hidden weakness.
  Never manufacture evidence or equate a green declaration with execution.
- Keep qualification and rolling deployment fast through bounded checks,
  coalescing and valid evidence reuse, not by weakening safety guarantees.
  Use the existing admission and promotion authorities; the doctrine does
  not create a parallel approval process.

**Granite mantra: development velocity must compound engineering quality,
not accumulate fragility. Preserve what matters, prove what changes, and
never let lost context become silent technical debt.**

## Preserve our engineering knowledge

Owner directive, 9 December 2026: human product judgement and agent implementation
work in tandem. Challenge decisions (including existing ones) with specific
evidence and a better alternative; do not silently override owner decisions.
Dogfooding is an input to engineering, not a substitute for a regression test.
Treat even small UX irritations as opportunities to make quality cumulative.

- For a material architectural or product-contract decision, record its owner,
  date, issue, context, chosen design, alternatives rejected and why, affected
  invariants, trade-offs, migration/rollback and named verification. Extend the
  existing authoritative subsystem document or decision issue rather than
  duplicating the same contract in a new document. Superseding decisions link
  the old decision and explicitly identify what changed and what must remain.
- At handover, record exact source SHA, evidence actually run, preserved
  behaviour, outstanding checks, intentional exceptions and next action.
  Repository documents, issues and executable tests are authoritative;
  conversation summaries are useful context, not engineering evidence.
- For every defect or feature, consider whether the underlying design can be
  simplified. Record concrete technical debt with impact, ownership and
  acceptance; retire it in bounded slices rather than letting it silently
  accumulate. Do not equate lines changed, tokens consumed or feature counts
  with quality. Measure user-visible latency, resource use and reliability.
- For Live and other primary journeys, review the actual interaction, wording,
  focus order, responsive geometry and recovery states, not only component
  existence. Preserve explicit local/device ownership and consent. Compare
  competing designs against observable outcomes, not unverified superiority.
- Use the [test-impact declaration preflight](TEST_IMPACT.md) to structure
  test decisions. The test policy and the validation of evidence are different
  from qualification. The preflight is initially opt-in for rollout; the
  existing serial coordinator, identity checks, rolling activation and exact-SHA
  promotion rules are unchanged.

## The one-way ratchet

Never delete, weaken, skip, xfail, silently relax a limit, shrink a coverage
floor, or broaden an allowlist merely to make tests pass. Fix production
code or the actual faulty test. A changed product contract or legitimate
replacement test needs explicit reviewed rationale and equivalent or
stronger coverage; record removed IDs, replacement IDs and proof. Historical
tests whose implementation no longer exists must be migrated to the current
contract, not counted as passed. Retain baseline-red IDs separately and
never hide new reds behind them.

For durable invariant changes, extend [INVARIANTS.md](INVARIANTS.md) and
its guarding tests together. The existing fast CI checker rejects missing
links, literal-only assertion bodies, and explicit pytest/unittest
skip/xfail markers or calls on the registered guard. It is a syntactic
tripwire, not a semantic proof: alias/custom decorators, indirect skip,
unreachable assertions and vacuous helper behaviour need execution,
review and mutation. A valid AST does not establish that a test ran.

Use [testing guidance](agents/testing.md) and [workflow](agents/workflow.md)
for agent safety and evidence. Existing coverage, complexity, typing,
security, UI and source-text ratchets remain mandatory as configured.
Do not rebaseline downwards to accommodate ordinary regressions.

## Black-box regression protection

Owner directive, 9 December 2026: regressions are a primary engineering
enemy. Subtle regressions in established behaviour can survive apparently
successful changes, then compound into expensive technical debt. Test the
observable product contract independently of the implementation, especially
at critical boundaries. White-box unit tests are complementary, not a
substitute for black-box evidence.

- Playback: decode actual synthetic media and measure output frames, audio
  samples, timestamps, geometry, seekability and subtitle timing as applicable.
  A correct command string or successful process exit alone proves too little.
  Exercise all affected delivery paths (direct, remux, prepared and streaming);
  do not assume that fixing one protects another.
- Receiver ownership: exercise real protocol clients against isolated fake
  devices. Assert observable command journals, including the absence of
  unsolicited LOAD, PLAY, STOP, wake and input-selection effects.
- Storage and mesh: verify committed bytes, hashes, durable receipts and
  recovered state from independent client observations; inject interruption,
  restart, malformed traffic, stale messages, partition and resource failure.
- UI and rolling deployment: use served pages and isolated native lifecycle
  fixtures. Observe real user actions, output, continuity and recovery rather
  than internal flags or self-reported readiness alone.

Write the oracle from the established contract, not the current implementation.
Keep synthetic inputs small, deterministic and repeatable; use existing
fixtures and virtual-device infrastructure. A test must distinguish correct
behaviour from a realistic broken alternative. Never remove assertions to
accommodate a regression. Extend shared policy when parallel paths drift,
while preserving distinct safety and performance contracts.

Use focused private native verification via the existing authorised runner
workflow when local evidence is insufficient (see
[hosted verification guidance](agents/sandbox-network.md)). Keep private
evidence private, bind requests to reviewed merged source and do not duplicate
an active run. Private Linux checks do not replace public qualification.
Do not add a separate mandatory pipeline: retain risk-weighted test selection,
positive evidence reuse, rolling deployment safeguards and exact-SHA promotion.

## Mutation and smoke adoption

The existing `scripts/ci/reliability_mutations.py` (#5014) runs selected
tests in a disposable detached worktree; a green identical-case baseline
and assertion failure are required to kill a mutation. Survived, invalid,
skipped, timeout or crash are not kills. Run it manually on reviewed source
until the baseline is demonstrated. Grow curated mutations for high-risk
features, historical regressions and performance. A later reviewed slice
will integrate a bounded proven subset into existing qualification; do not
add a competing release workflow or silently change the current gates.

## Remaining enforcement work

- Validate structured test-impact declarations and explicit test
  retirement/replacement records in the existing integration process,
  with a compatible rollout for already queued PRs and exact evidence
  linked rather than trusting self-attestation.
- Extend invariant registration to current mesh/storage/update/playback
  architecture; audit historical/custom skip guards and replace obsolete
  tests with current executable behaviour.
- Establish an exact-SHA mutation baseline, expand the curated catalogue,
  then ratchet the killed set without counting invalid results. Establish
  coverage and smoke baselines by platform and subsystem, not just a
  global percentage. Record regressions and missing evidence as tickets.
- Measure suite time and resource usage; speed it up by avoiding duplicate
  work, not by deleting checks or treating missing results as green.

Release ledger #5056; declaration #5219; mutation harness #5014;
verification/cache #2314/#4790; virtual device lab #5123.
