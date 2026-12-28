"""Room-scoped, query-independent magnet upkeep: the daily check and tracker measurements."""
from typing import Callable

POLL_SECONDS = 300


def run(scope, current_provider: Callable, report: Callable):
    """Keep no network worker occupied between sweeps; stop on room revocation.

    The provider owns qualification, host policy and bounded refresh admission.
    A replaced provider loses authority even if its submitted work is still live.
    """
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
        if scope.wait(POLL_SECONDS):
            return
