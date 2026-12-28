# Test permit queue (owner decisions, 2026-12-14)

Problem: the dev host is one laptop (about 7.8 GB RAM). Several agents run pytest at once, load passes the
gate of 12, and an agent session waits only 90 s (`pytest_permit.AGENT_WAIT`) before exiting 3 with
`UNVERIFIED: no test permit`. Checks are deferred or skipped, which masks real reds. The owner wants no
timeouts and no masking, without new hardware.

## Decisions

1. **Queue fairly, no timeout.** The FIFO ticket queue in `process_budget` already exists and survives
   crashed waiters. The only timeout for agents is the 90 s `AGENT_WAIT`. Remove it: the default wait is
   unbounded. A run reports "queued, position N of M, held by ...", and never reports pass or skip for a
   run that did not execute. Agents start long pytest runs in the background so waiting never blocks them.
2. **Memory and load aware admission.** A heavy run is admitted when its budget fits current
   `MemAvailable` (reserve `WORKER_MIB` per weight unit plus headroom) and load1 is under the gate.
   Otherwise it stays queued; it is never run anyway and never failed. Light micro-lane runs keep going
   in parallel. Slot counts come from measured numbers, not a fixed 2.
3. **Agent cap of 3** (amended 2026-12-23: 2 under #8746, now **6** under #8755, two sessions of 3 agents;
   the value is `MAX_LIVE_CLAIMS` in `scripts/agent.py`, and ship-phase claims do not count). `agent.py start` refuses a claim beyond the cap, names the holders and
   their age, and exits non-zero. Stale claims (expired lease) do not count.
4. **Heavy lanes run on hosted CI before merge.** Browser, daemon and end-to-end lanes run on each PR in
   Actions, so the laptop runs quick checks only. This also closes the gap where browser tests ran only at
   qualify (the cause of layered reds).
5. **Visibility.** `python3 scripts/ci/pytest_permit.py status` prints holders (pid, age, command),
   the queue with positions, load1 and free memory, and the agent claims against the cap.

## Order of work (small PRs, each with tests)

1. `status` command plus tests (read-only, no behaviour change).
2. Remove the agent timeout; add queue position output; tests for a long wait and for no pass on a skip.
3. Memory-aware admission in `process_budget.acquire`, with fake-meminfo tests.
4. `agent.py start` cap with tests (shared guard, owner approved the approach).
5. Pre-merge hosted browser/daemon lanes (workflow change, separate design note).

## Non-goals

No `SMOOTHCAST_PYTEST_PERMIT=0` or TMPDIR override, no lock removal, no timeout that turns into a pass.
