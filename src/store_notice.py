"""Start-up notice for records ``store`` set aside (#701): a catalogued failure for the banner."""
from __future__ import annotations

import errors
import store
from failure_boundary import UserFailure


def set_aside_failure() -> UserFailure | None:
    """Catalogued failure for set-aside files, or None when nothing was set aside.

    ``app.store_future_schema`` when any newer-schema file was set aside (alone or with corrupt
    ones); ``app.store_corrupt_set_aside`` when only corrupt files were.
    """
    if not (store.FUTURE_SET_ASIDE or store.QUARANTINED):
        return None
    code = "app.store_future_schema" if store.FUTURE_SET_ASIDE else "app.store_corrupt_set_aside"
    spec = errors.CATALOGUE[code]
    notice = store.set_aside_notice() or spec.message
    return UserFailure(notice, spec.steps, "", reviewed=True, code=spec.code)


def announce(window) -> None:
    """Tell the user once: the catalogued banner for ``.future``/``.corrupt`` set-asides."""
    failure = set_aside_failure()
    if failure:
        import error_banner_ui
        error_banner_ui.present(window, failure)
