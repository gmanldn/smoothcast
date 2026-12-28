"""GTK-free update status model for Preferences and the room remote (#582).

One pure function turns what is *known* about an update (running build, channel,
candidate, signature, activation journal, playback) into plain words and the
actions that are safe right now. Core rule: fetching files never means an update
is running; "Running" is shown only when the running commit is the activated
generation, and a staged update never restarts the app during playback.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

CHANNELS = ("develop", "main")
_COMMIT = re.compile(r"[0-9a-f]{7,64}")
_EXACT_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
# Faults map to a civil sentence plus the ordered next step (docs/UX_COPY.md).
FAULTS = {
    "offline": "SmoothCast could not reach the update source. Check your network connection, then check again.",
    "timeout": "The update source did not answer in time. Check again on a steadier connection.",
    "bad_signature": "The update is not signed by a trusted key, so it was not installed. Keep the current version.",
    "verification_failed": "The downloaded update did not match its checksum and was discarded. Check again.",
    "disk_full": "There is not enough disk space to stage the update. Free some space, then retry.",
}
PHASES = ("idle", "checking", "downloaded", "verified", "staged")


@dataclass(frozen=True)
class UpdateFacts:
    running_version: str = ""
    running_commit: str | None = None
    channel: str = "develop"
    checks_enabled: bool = False
    require_signature: bool = True
    candidate: str | None = None          # commit found by the last check
    candidate_signed: bool | None = None  # None: not checked yet
    phase: str = "idle"                   # one of PHASES
    active_commit: str | None = None      # activation reference (managed install)
    previous_commit: str | None = None
    journal_state: str | None = None      # planned|probed|switched|acked|rolled_back|aborted
    playing: bool = False
    fault: str | None = None
    staged_commit: str | None = None      # independently verified staged generation
    pinned: bool = False                  # flat install staging the pinned exact develop SHA
    qualified: bool | None = None         # last exact-SHA verdict for a pinned stage
    journal_target: str | None = None     # exact target of the last activation transaction
    restart_scope: str | None = None      # advisory: 'none'|'core'|None (unknown, treat as core)
    candidate_label: str | None = None    # staged "Next" identity (patch/datetime/name) or None
    applied_commit: str | None = None     # equivalent generation confirmed for this loaded process
    applied_version: str | None = None


@dataclass(frozen=True)
class UpdateStatus:
    state: str
    headline: str
    detail: str
    running_line: str
    channel_line: str
    actions: tuple[str, ...] = field(default=())
    running_new_version: bool = False

    @property
    def accessible_label(self) -> str:
        return f"{self.headline}. {self.detail}"


def short(commit: str | None) -> str:
    text = commit.strip().lower() if isinstance(commit, str) else ""
    return text[:7] if _COMMIT.fullmatch(text) else "unknown"


def _exact(commit: str | None) -> str | None:
    """Only a complete object ID can establish build identity."""
    value = commit.strip().lower() if isinstance(commit, str) else ""
    return value if _EXACT_COMMIT.fullmatch(value) else None


def _channel(value: str) -> tuple[str, str]:
    if value == "main":
        return "main", "Channel: main (released builds only)"
    if value == "develop":
        return "develop", "Channel: develop (default)"
    return "develop", "Channel: develop (default); the saved channel was not recognised"


def describe(f: UpdateFacts) -> UpdateStatus:
    """Plain-language state and the safe actions for it."""
    channel, channel_line = _channel(f.channel)
    version = (f.running_version.strip() if isinstance(f.running_version, str) else "") or "unknown version"
    # Preferences is the operator's source of truth for the installed build;
    # keep the full validated identity visible for exact candidate comparison.
    running_sha = running_id = _exact(f.running_commit)
    running = f"SmoothCast {version} ({running_sha or 'unknown'}) on {channel}"
    active_id, candidate_id, previous_id, staged_id = (
        _exact(value) for value in
        (f.active_commit, f.candidate, f.previous_commit, f.staged_commit)
    )

    def make(state: str, headline: str, detail: str, *actions: str, new: bool = False) -> UpdateStatus:
        return UpdateStatus(state, headline, detail, running, channel_line, actions, new)

    if isinstance(f.fault, str) and f.fault in FAULTS:
        retry = ("check_now",) if f.fault == "bad_signature" else ("retry", "check_now")
        return make("fault", "Update not installed", FAULTS[f.fault], *retry)
    if (f.phase not in PHASES or f.journal_state not in
            (None, "planned", "probed", "switched", "awaiting_launch", "acked", "settled", "rolled_back", "aborted")):
        return make("unconfirmed", "Update status not confirmed",
                    "The saved update state was not recognised. Check again before restarting.", "check_now")
    journal_target = _exact(f.journal_target)
    if (f.journal_state in ("rolled_back", "aborted") and active_id is not None
            and _exact(f.applied_commit) == active_id and journal_target != active_id):
        running_id = active_id  # the last confirmed equivalent generation survived
        running += f"; equivalent applied build {short(active_id)}"
    same_failed_stage = (f.phase == "staged" and journal_target is not None
                         and journal_target == candidate_id == staged_id)
    if f.journal_state == "rolled_back" and (f.phase == "idle" or same_failed_stage):
        # active.json's previous is the pre-existing rollback reference,
        # not necessarily the generation that was just restored.
        detail = (
            (f"The previous applied build {short(running_id)} remains selected."
             if _exact(f.applied_commit) == running_id and running_id != running_sha
             else f"The previous build {short(running_id)} is running again.")
            if active_id is not None and active_id == running_id
            else "The previous generation was selected, but its running build is not confirmed."
        )
        if journal_target:
            detail = f"Build {short(journal_target)} did not activate. " + detail
        return make("rolled_back", "Update rolled back", detail, "check_now")
    if f.journal_state == "aborted" and f.phase == "idle":
        return make("aborted", "Update cancelled", "Nothing was changed. The current version keeps running.",
                    "check_now")
    if f.journal_state in {"planned", "probed"}:
        return make("preparing", "Preparing the switch…", "The current version keeps running until it is ready.",
                    "cancel")
    if f.journal_state == "awaiting_launch":
        detail = "The selected build has not confirmed startup yet. It is not a verified running update."
        if running_id is not None and journal_target is not None and running_id != journal_target:
            detail = (f"SmoothCast is still running build {short(running_id)}. "
                      f"Restart SmoothCast to apply build {short(journal_target)}.")
        return make("awaiting_launch", "Update installed, awaiting launch", detail)
    if f.journal_state == "switched":
        return make("confirming", "Waiting for the new version to confirm…",
                    "If it does not confirm, SmoothCast returns to the previous version.")
    if f.journal_state == "settled":
        applied_id = _exact(f.applied_commit)
        if active_id is None or journal_target != active_id or running_id is None:
            return make("unconfirmed", "Update status not confirmed",
                        "The settled generation could not be identified.", "check_now")
        if active_id != running_id:
            if applied_id != active_id:
                return make("unconfirmed", "Applied update not confirmed",
                            "Waiting for the running process's applied-build receipt.", "check_now")
            running += f"; equivalent applied build {short(applied_id)}"
            if isinstance(f.applied_version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", f.applied_version):
                running += f" (v{f.applied_version})"
            running_id = applied_id  # effective identity for comparisons only
        if f.phase == "idle" and candidate_id in (None, active_id):
            return make("current", "Update applied",
                        "The selected build is confirmed; no restart is needed.", "check_now", new=True)
    if f.journal_state == "acked":
        if active_id is None or running_id is None:
            return make("unconfirmed", "Update status not confirmed",
                        "The running and activated builds must both be identified.", "check_now")
        if active_id != running_id:
            return make("activation_mismatch", "Running build differs from the activated build",
                        "The activated generation is not the one reporting this status.", "check_now")
        # A durable terminal journal outlives its transaction; it must not
        # mask a newer check, download or staged candidate.
        if (f.phase == "idle" and candidate_id in (None, running_id)
                and active_id is not None and active_id == running_id
                and previous_id and previous_id != running_id):
            if f.playing:
                return make("running_new", "Updated",
                            f"SmoothCast is running {short(running_id)}. Rollback is unavailable during playback.",
                            "check_now", new=True)
            return make("running_new", "Updated",
                        f"SmoothCast is running {short(running_id)}.", "rollback", "check_now", new=True)
    if not f.checks_enabled:
        return make("off", "Update checks are off",
                    "SmoothCast will not look for updates until you turn checks on.", "enable_checks")
    if f.phase == "checking":
        return make("checking", "Checking for updates…", "This does not interrupt playback.", "cancel")
    # A relaxed read-only check policy never authorises an unsigned activation.
    # A pinned flat stage is trusted by its exact SHA, not by a commit signature.
    untrusted = ((not f.pinned) and (f.require_signature or f.phase == "staged")
                 and f.candidate and f.candidate_signed is not True)
    if untrusted and (f.phase != "idle" or f.candidate_signed is False):
        if f.candidate_signed is False:
            return make("untrusted", "Update not trusted", FAULTS["bad_signature"], "check_now")
        return make("verifying", "Verifying the update signature…", "It stays unused until it is trusted.", "cancel")
    if f.phase == "staged":
        # Staging never changes active.json. Bind the signature to the exact
        # independently verified staged generation, not the active reference.
        if (candidate_id is None or staged_id != candidate_id or running_id is None
                or (f.active_commit is not None and active_id is None)):
            return make("unconfirmed", "Staged update not confirmed",
                        "The candidate, staged generation and running build must be identified before restarting.",
                        "check_now")
        if active_id is not None and active_id != running_id:
            return make("activation_mismatch", "Running build differs from the activated build",
                        "The activated generation is not the one reporting this status.", "check_now")
        if staged_id == running_id:
            return make("current", "SmoothCast is running the staged build",
                        f"The running build is {short(running_id)}.", "check_now")
        if f.pinned and f.qualified is not True:
            detail = (
                "The new build is downloaded but its exact-build checks have not passed. "
                "SmoothCast keeps the current version until they do."
                if f.qualified is False else
                "The new build is downloaded; its exact-build checks have not finished. "
                "SmoothCast keeps the current version until they do."
            )
            return make("waiting_checks", "Verifying update",
                        detail, "check_now")
        # A stage-time none verdict is display evidence, not activation authority.
        # Do not ask the user to restart while the updater revalidates that proof.
        if f.restart_scope == "none":
            return make("settlement_pending", "Update staged · awaiting activation",
                        "The staged build was classified as restart-free. "
                        "The updater must confirm activation before it is reported as applied.",
                        "check_now")
        if f.playing:
            return make("awaiting_idle", "Update ready · after playback",
                        "Verified and ready. Playback stays uninterrupted.", "restart_when_idle")
        return make("ready", "Update ready",
                    "Restart to activate the new version.", "restart_now",
                    "restart_when_idle")
    if f.phase == "downloaded":
        return make("downloaded", "Update downloaded, not yet verified",
                    "It is not used until it has been verified.", "cancel")
    if f.phase == "verified":
        return make("verified", "Update verified, not yet staged",
                    "It will be prepared in the background. It is not running.", "cancel")
    if candidate_id is None or running_id is None:
        return make("unchecked", "Update status not confirmed",
                    "Check for updates to compare the running build with the selected channel.", "check_now")
    if candidate_id != running_id:
        return make("available", "Update available",
                    f"Build {short(candidate_id)} is available on {channel}. Nothing is installed yet.",
                    "check_now")
    return make("current", "SmoothCast is up to date", f"You are running the latest {channel} build.", "check_now")

