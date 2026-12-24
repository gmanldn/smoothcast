"""Room-scoped, query-independent maintenance of reviewed public catalogues."""
from typing import Callable

POLL_SECONDS = 300


def run(scope, current_provider: Callable):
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
                maintain(active)
        if scope.wait(POLL_SECONDS):
            return
