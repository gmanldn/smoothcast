"""Start-up notice for records ``store`` set aside (#701): a catalogued failure for the banner."""
from __future__ import annotations

import errors
import store
from failure_boundary import UserFailure


def set_aside_failure() -> UserFailure | None:
    """Catalogued ``app.store_future_schema`` failure when a newer-schema file was set aside.

    Corrupt-only set-asides have no catalogue entry and stay a plain toast text (``None`` here).
    """
    if not store.FUTURE_SET_ASIDE:
        return None
    spec = errors.CATALOGUE["app.store_future_schema"]
    notice = store.set_aside_notice() or spec.message
    return UserFailure(notice, spec.steps, "", reviewed=True, code=spec.code)
