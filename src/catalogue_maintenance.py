"""Room-scoped, query-independent magnet upkeep: the daily check, tracker measurements and this computer's Prowlarr."""
from typing import Callable

POLL_SECONDS = 300
PROWLARR_POLLS = 3   # every 15 minutes, or at every poll while it is not running


def run(scope, current_provider: Callable, report: Callable):
    """Keep no network worker occupied between sweeps; stop on room revocation.

    The provider owns qualification, host policy and bounded refresh admission.
    A replaced provider loses authority even if its submitted work is still live.
    """
    polls = 0
    while not scope.cancelled:
        provider = current_provider()
        maintain = getattr(provider, "maintain_public_catalogue", None)
        if callable(maintain):
            def active(candidate=provider):
                return not scope.cancelled and current_provider() is candidate

            if active():
                try:
                    maintain(active)
                except Exception as exc:  # noqa: BLE001 - retry on the next maintenance tick
                    report("Catalogue maintenance failed: " + type(exc).__name__)
        if not scope.cancelled and getattr(provider, "kinds", ()):
            try:
                import prowlarr_local
                prowlarr_local.tick(polls % PROWLARR_POLLS == 0)
            except Exception as exc:  # noqa: BLE001 - optional; Settings looks again, and the text could hold a key
                report("Looking for Prowlarr failed: " + type(exc).__name__)
        polls += 1
        if scope.wait(POLL_SECONDS):
            return
