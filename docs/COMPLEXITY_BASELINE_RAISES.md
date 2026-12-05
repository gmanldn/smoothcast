# Complexity baseline raises

Moved from `docs/agents/efficiency.md` (the handbook page must stay under the 9,000-character read cap). Ratchet rules: [efficiency](agents/efficiency.md#complexity-budget-516).

## Baseline raises (owner decision 2026-12-05, #3756)

Raised by hand, only these entries; each is feature growth, not drift. All five
are trim candidates for a follow-up ticket (extract helpers, then lower).

| Module | From | To | Why |
| --- | --- | --- | --- |
| `cast_receiver_port.py` | 233 | 300 | Headless web volume and mute with acknowledged state (#3764, #2007). |
| `entry_name.py` | 109 | 213 | Portless entry-name redirect, mDNS retry and bounded port recovery (#3733, #3816, #3846, #3858). |
| `portal_update_runner.py` | 80 | 235 | Headless daemon updater wiring and live-update authority (#3429, #3802, #3848). |
| `portal_update_status.py` | 77 | 128 | Update status, discovery cadence and deferred state for the web UI (#2285, #3802, #3832, #3848). |
| `headless_discovery.py` | 280 | 364 | Continuous Cast/DLNA discovery with a real mesh catalogue (#3849) and DLNA receiver selection (#3335). |
| `process_identity.py` | 173 | 237 | Scoped bounce tagging of core/media subprocesses (#3865); trim candidate: extract the tagging helpers, then lower. |
| `applied_identity.py` | 66 | 130 | Applied-version display and reconcile without a restart (#2970 added it at 66; #3894 added 64 lines); trim candidate: extract the reconcile helpers, then lower. |
| `portal_update_runner.py` | 235 | 299 | Updater growth since the 235 raise: persistent update checks (#3881), daemon update waits for in-flight link transfers (#588), idle service bounce with transfer admission fences (#3893, #3888), applied-version reconcile (#3894); trim candidate: extract the admission/bounce wiring, then lower. |

Open PRs (#3852, #3853, lane R's link-acquisition guard) may push
`portal_update_runner.py` and `link_acquisition.py` higher; each needs its own
justified bump, not a pre-raise here.
