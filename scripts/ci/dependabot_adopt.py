"""Turn a green Dependabot PR into an ordinary serial-integration ticket PR (#8743).

Dependabot PRs carry no ticket, label or PATCH, so the coordinator never took
them. The adopter re-creates the bump as one commit on current develop, on an
``sc/issue-N-dependabot-M`` branch with the ready label; the usual admission,
PATCH allocation and merge then apply. Only git objects are handled: no
candidate code is checked out or run. Owner decision, 2026-12-23.
"""
from __future__ import annotations

import json
import re

AUTHORS = {"app/dependabot", "dependabot[bot]"}
# Expected to fail on every PR that has no PATCH allocation yet.
UNALLOCATED_CHECK = "Fresh develop and release identity"
MANIFEST = re.compile(r"\.github/workflows/[^/]+\.ya?ml|pyproject\.toml|requirements[^/]*\.txt")
ADOPTED = re.compile(r"sc/issue-[1-9][0-9]*-dependabot-([1-9][0-9]*)")
FIELDS = ("number,title,author,baseRefName,headRefName,headRefOid,isCrossRepository,"
          "isDraft,files,commits,statusCheckRollup")


def green(rollup) -> bool:
    """Every check finished well, bar the one that needs a PATCH; at least one passed."""
    passed = False
    for check in rollup or []:
        if not isinstance(check, dict):
            return False
        if (check.get("name") or check.get("context")) == UNALLOCATED_CHECK:
            continue
        result = check.get("conclusion") or check.get("state")
        if result == "SUCCESS":
            passed = True
        elif result not in ("SKIPPED", "NEUTRAL"):
            return False
    return passed


def eligible(row: dict) -> bool:
    """A same-repository Dependabot bump of manifests only, untouched by anyone else."""
    files = [f.get("path", "") for f in row.get("files") or []]
    commits = row.get("commits") or []
    return bool(
        (row.get("author") or {}).get("login") in AUTHORS
        and row.get("baseRefName") == "develop"
        and row.get("isCrossRepository") is False
        and row.get("isDraft") is False
        and str(row.get("headRefName", "")).startswith("dependabot/")
        and files and all(MANIFEST.fullmatch(path) for path in files)
        # A push by anyone else must not ride in on Dependabot's name.
        and commits and all(
            c.get("authors") and all(a.get("login") in AUTHORS for a in c["authors"])
            for c in commits)
        and green(row.get("statusCheckRollup")))


def adopt(*, gh, git, merge_tree, commit_tree, repo: str, label: str, log=print) -> list[int]:
    """Adopt every eligible PR not adopted before; return the originals' numbers."""
    def read(*args):
        return json.loads(gh(*args, "--repo", repo) or "[]")

    candidates = [row for row in read("pr", "list", "--base", "develop", "--state", "open",
                                      "--author", "app/dependabot", "--limit", "30",
                                      "--json", FIELDS) if eligible(row)]
    if not candidates:
        return []
    done = {int(m[1]) for row in read("pr", "list", "--state", "all", "--limit", "200",
                                      "--search", "dependabot in:title,body",
                                      "--json", "headRefName")
            if (m := ADOPTED.fullmatch(row.get("headRefName", "")))}
    adopted = []
    for row in candidates:
        number = row["number"]
        if number in done:
            continue
        head = row["headRefOid"]
        git("fetch", "--no-tags", "origin", "+refs/heads/develop:refs/remotes/origin/develop",
            f"refs/pull/{number}/head")
        base = git("rev-parse", "origin/develop")
        try:
            tree = merge_tree(base, head)
        except RuntimeError as exc:  # a conflict; Dependabot rebases it itself
            log(f"Dependabot PR #{number}: not adopted; {exc}")
            continue
        title = f"deps: adopt Dependabot PR #{number}"
        # Reuse the ticket a half-finished earlier attempt left behind.
        found = read("issue", "list", "--state", "open", "--search", f'"{title}" in:title',
                     "--json", "number,title")
        issue = next((i["number"] for i in found if i.get("title") == title), None)
        if issue is None:
            url = gh("issue", "create", "--repo", repo, "--title", title, "--body",
                     f"{row['title']}\n\nOriginal: #{number}. Adopted automatically (#8743).")
            issue = int(url.strip().rsplit("/", 1)[-1])
        branch = f"sc/issue-{issue}-dependabot-{number}"
        commit = commit_tree(tree, [base],
                             f"{row['title']} (Refs #{issue})\n\nAdopted from #{number} at {head}.")
        git("push", "origin", f"{commit}:refs/heads/{branch}")
        gh("pr", "create", "--repo", repo, "--base", "develop", "--head", branch,
           "--title", f"{row['title']} (Refs #{issue})", "--label", label, "--body",
           f"Refs #{issue}\n\nDependabot PR #{number} (`{head}`) re-created for serial "
           "integration (dependabot). Its checks were green; the change is not otherwise reviewed.\n"
           "Dependabot closes the original once develop has the update.")
        log(f"Dependabot PR #{number}: adopted as ticket #{issue}")
        adopted.append(number)
    return adopted
