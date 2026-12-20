"""Offline fact gathering for the Preferences update row (#579, #582). GTK-free."""
from __future__ import annotations

from pathlib import Path

from update_status import UpdateFacts


def _scope_verdict(data) -> str | None:
    """Defensive restart-scope read: None = unknown; anything malformed means 'core'."""
    scope = data.get("restart_scope") if isinstance(data, dict) else None
    if scope is None:
        return None
    if isinstance(scope, dict) and scope.get("scope") == "none":
        return "none"
    return "core"


_IDENTITY_MAX = 100
# Display-only: the same conservative charset the writer enforces. Anything
# else (markup, control bytes, multi-line, non-ASCII) is dropped, never shown.
_IDENTITY_ALLOWED = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ._:+-")


def _candidate_label(data) -> str | None:
    """Validated staged identity label, or None when absent or malformed."""
    label = data.get("candidate_identity") if isinstance(data, dict) else None
    if not isinstance(label, str) or not 0 < len(label) <= _IDENTITY_MAX:
        return None
    return label if set(label) <= _IDENTITY_ALLOWED else None


_MARKER_MAX = 65536


def _read_marker(stage_root):
    """The staged display marker as parsed JSON, or None when missing, oversized or corrupt."""
    import json
    try:
        with open(Path(stage_root) / "staged.json", "rb") as stream:
            raw = stream.read(_MARKER_MAX + 1)
        return json.loads(raw) if len(raw) <= _MARKER_MAX else None
    except (OSError, ValueError, RecursionError):
        return None


_PANE_KEY = __import__("re").compile(r"(?:\*|[A-Za-z0-9_]{1,32})\Z")
_PANE_HASH = __import__("re").compile(r"[0-9a-f]{12}\Z")


def candidate_panes_for(stage_root, commit: str) -> dict | None:
    """The staged build's published ``{schema, panes}`` for exactly ``commit``, else None.

    Display data for the not-joined page's silent roll; same bounds the writer enforces
    (at most 6 panes, 12-hex fingerprints). Malformed or foreign data is dropped, never fixed.
    """
    data = _read_marker(stage_root)
    if not isinstance(data, dict) or data.get("commit") != commit:
        return None
    found = data.get("candidate_panes")
    if not isinstance(found, dict):
        return None
    schema, panes = found.get("schema"), found.get("panes")
    if type(schema) is not int or not isinstance(panes, dict) or not 0 < len(panes) <= 6:
        return None
    if not all(isinstance(k, str) and _PANE_KEY.match(k) and isinstance(v, str) and _PANE_HASH.match(v)
               for k, v in panes.items()):
        return None
    return {"schema": schema, "panes": dict(panes)}


def candidate_label_for(stage_root, commit: str) -> str | None:
    """Staged candidate's identity label: the recorded marker, else composed from the checkout.

    Offline and never executes the staged tree; returns None when it cannot be
    determined rather than guessing.
    """
    data = _read_marker(stage_root)
    if isinstance(data, dict) and data.get("commit") == commit:
        label = _candidate_label(data)
        if label is not None:
            return label
    try:
        import auto_update
        return auto_update.candidate_identity(Path(stage_root) / commit[:12], commit)
    except Exception:  # noqa: BLE001 - an unreadable stage simply has no label
        return None


def _staged_candidate(stage_root) -> tuple[str | None, bool | None, str | None, str | None]:
    """The last staged flat build: commit, verdict, restart scope and identity label."""
    import re
    data = _read_marker(stage_root)
    commit = data.get("commit") if isinstance(data, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        return None, None, None, None
    if not (Path(stage_root) / commit[:12]).is_dir():
        return None, None, None, None
    qualified = data.get("qualified")
    return (commit, qualified if isinstance(qualified, bool) else None,
            _scope_verdict(data), _candidate_label(data))



def facts_for_preferences(cfg: dict, *, root, playing: bool = False,
                          stage_root=None) -> UpdateFacts:
    """Offline facts for the Preferences row: no network, Git, import or file writes.

    A staged flat build is read from the updater's owner-only display marker, so
    the row can say "staged, waiting for checks" without guessing. The marker is
    never activation authority; it only mirrors the last verdict.
    """
    import version
    from settings import UpdateSettings
    from update_managed import managed_snapshot
    prefs = UpdateSettings.from_config(cfg)
    app = Path(root)
    active, previous, journal_state, journal_target = managed_snapshot(app)
    running = version.RUNNING_REVISION
    import applied_identity
    applied = applied_identity.confirmed_identity(app) if journal_state is not None else None
    installed = not (app / ".git").exists()
    scheduled = installed and prefs.channel == "develop" and cfg.get("auto_update_installed") is True
    staged = qualified = None
    restart_scope = candidate_label = None
    if installed and prefs.channel == "develop":
        if stage_root is None:
            import paths
            stage_root = Path(paths.cache_dir()) / "staged-develop"
        staged, qualified, restart_scope, candidate_label = _staged_candidate(stage_root)
        if staged == running or (applied is not None and staged == applied["revision"]):
            staged = qualified = restart_scope = candidate_label = None  # a completed stage must not hide activation/rollback status
    return UpdateFacts(
        running_version=version.__version__,
        running_commit=running,
        active_commit=active, previous_commit=previous, journal_state=journal_state,
        journal_target=journal_target,
        channel=prefs.channel, checks_enabled=prefs.check_releases or scheduled,
        require_signature=prefs.verify_release,
        candidate=staged, staged_commit=staged, pinned=staged is not None, qualified=qualified,
        restart_scope=restart_scope, candidate_label=candidate_label,
        phase="staged" if staged else "idle",
        playing=bool(playing), applied_commit=applied["revision"] if applied else None,
        applied_version=applied["version"] if applied else None)


NOT_FOUND = ("No newer release was found on this channel, or this install cannot be "
             "checked from here (installed builds update through their installer).")


def check_now(cfg: dict, root) -> str:
    """Explicit user-requested read-only check; blocking, so call off the GTK thread.

    The click is the consent, so ``enabled`` does not depend on the startup
    preference. Never changes files; an unchecked/ineligible install is said so
    rather than reported as up to date.
    """
    import dataclasses
    import update_control
    import update_status
    from settings import UpdateSettings
    prefs = UpdateSettings.from_config(cfg)
    channel, verify = prefs.channel, prefs.verify_release
    try:
        found = update_control.find_candidate(root, enabled=True, verify=verify, channel=channel)
    except Exception:  # noqa: BLE001 - a failed update check becomes a user-facing message
        return "The update check failed. Check your network connection and try again."
    if found is None:
        return NOT_FOUND
    candidate, release, signed = found
    # An unsigned candidate is reported as untrusted, never as available.
    facts = dataclasses.replace(
        facts_for_preferences(cfg, root=root), channel=channel, checks_enabled=True,
        candidate=candidate, candidate_signed=signed, phase="idle",
        staged_commit=None, pinned=False, qualified=None, restart_scope=None, candidate_label=None)
    status = update_status.describe(facts)
    return f"{status.headline}. {status.detail} Version {release}. No files were changed."


def start_check(cfg: dict, root, on_done, scope=None) -> bool:
    """Run ``check_now`` on the bounded network pool; report whether it was accepted.

    Pass a ``scope`` from ``task_runtime`` to let the caller cancel; a cancelled
    check never calls ``on_done``.
    """
    import task_runtime
    rt = task_runtime.shared()
    future = rt.submit(
        "network", scope or rt.scope(deadline=60.0), lambda _s: check_now(cfg, root),
        lambda result, error: on_done(
            result if error is None else f"Update check failed: {error}"
        ),
    )
    return future is not None
