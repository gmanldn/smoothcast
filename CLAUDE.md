<!--
Maintainers: Claude Code reads this file INSTEAD of AGENTS.md when both exist,
so the import below keeps one source of truth. Put rules every agent needs in
AGENTS.md (hard limit: 3,500 characters, enforced by tests). Put only
Claude-Code-specific guidance here. Keep this file short; review both files
with `/doctor prompt-audit`. Block comments like this one are not loaded.
-->
@AGENTS.md

## Claude Code

- **Hook enforces the GUI rule.** `.claude/settings.json` runs
  `scripts/claude_hooks/block_gui_launch.py` before every Bash call and refuses
  commands that would open the real window. Do not work around it; use
  `python3 scripts/test_gui_isolated.py`.
- **`gh issue …` may fail with HTTP 403 in web sessions** (GraphQL is blocked;
  `scripts/ticket_digest.py` falls back to REST). For other issue actions use
  [REST cheat sheet](docs/agents/efficiency.md#github-cli-in-claude-code-web-sessions).
- **Plan first** (plan mode) before changing receiver or stream ownership:
  `src/cast_session.py`, `src/streamer.py`, `src/startup_cleanup.py`,
  `src/dlna.py`.
- **Interactive Sonnet lane (owner-approved):** at most three subagent
  launches per ticket, no nested delegation. Start with zero; delegate only
  distinct bounded investigations or tests with a named scope and deliverable.
  Parent owns the claim, worktree, source edits and shipment; helpers report
  evidence, never claim or ship. Use only one local test process at a time.
  Stop or resume existing helpers instead of starting replacements. Do not
  use Opus or agent teams automatically. Unattended cycles remain single-agent.
- The separate Codex/Sol medium diagnostics lane owns a different ticket;
  hand off by exact SHA and failing test, not by duplicating investigation.
  See [efficiency](docs/agents/efficiency.md).
- Personal preferences go in `CLAUDE.local.md` (gitignored).
