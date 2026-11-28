# Changelog — publication contract

The root [CHANGELOG.md](../CHANGELOG.md) is the readable commit journal, not a substitute for Git history, issue handovers or release qualification.

- One entry per actual commit, newest UTC date first, with blank lines and daily separators.
- Use clear conventional commit subjects (feature, fix, performance, refactor, tests, CI, documentation or maintenance). Include issue references; avoid secrets and raw logs.
- Historical entries use exact Git committer UTC time and immutable SHA links. The current commit's SHA cannot appear inside its own hashed tree; a single provisional row uses the planned UTC time and subject. The next shipment resolves it to actual Git history.
- The initial backfill is 300 commits. Later entries accumulate, including merge and release commits. Older history is accessible in Git.
- Never manually edit or lease the generated changelog during implementation. Native `ship` generates it on the private ticket branch after PATCH allocation. On a rebase or publication race, it regenerates from the latest develop base.
- The anchor is the latest actual history SHA recorded, not a release number. Both transports check its ancestry and read all missing commits. A missing/incomplete history or malformed log is an explicit error, never permission to discard entries.
- A generated changelog failure is recorded and does not block publishing valid source code. Version-history integrity remains mandatory.
- Ticket PRs include generated changelog data when generation succeeds; hosted connector agents use the ticket branch and PR route.
- Changelog refresh commits are themselves recorded provisionally and resolved in the next refresh. No self-referential commit hash or fabricated verification.

Manual develop commits should be followed by the normal agent shipment so the generated log can catch up the actual history. Do not rewrite shared history to fix old commit messages.
