# Orphaned remote branches (#7062)

`agent.py prune` and `tidy` delete only local `sc/issue-*` branches. Serial
integration rewrites patches, so a head whose work landed is not an ancestor of
`develop`, and nothing deleted remote heads. Measured 2026-12-13: 217 heads, 88
not merged, 78 with patches missing by patch id, median age 8.1 days, oldest
12.1; 54 never had a PR.

```sh
python3 scripts/branch_sweep.py report          # counts, ages, RESCUE list
python3 scripts/branch_sweep.py report --json
python3 scripts/branch_sweep.py delete          # dry run
python3 scripts/branch_sweep.py delete --apply  # landed heads only
```

| Kind | Meaning | Action |
|---|---|---|
| merged | tip is an ancestor of develop | delete-safe |
| applied | every patch upstream by patch id | delete-safe |
| residue | only version-bump or merge commits differ | delete-safe |
| live | open PR, or moved in the last 6 h | keep |
| fresh-unique | authored patches missing, under 7 days | keep |
| stale-unique | authored patches missing, over 7 days, no open PR | rescue via the ship flow; never deleted |

Each removal is pinned to the classified SHA with `--force-with-lease`, so a
push in between survives. A stale-unique head is stranded work: reopen its ticket,
replay it through `agent.py start`/`ship`, then rerun `delete`.
