"""Browser routes for the one-click update (#711): ``GET/POST /api/update``.

Only the host's own browser (loopback) may start an update unless the app sets
``server.update_allow_remote``; everyone with a paired session may read the
status. A host-only ``action: stash_update`` stashes a dirty checkout's edits after
confirmation (#2889). Until the app attaches an ``UpdateRunner`` as ``server.update_runner``, GET answers
``state: "unavailable"`` (never "up to date") and POST is 503 (#3412).
"""
from __future__ import annotations

import pathlib

import portal_routing
from portal_errors import PortalRequestError


PATHS = {"/api/update"}


def _is_host(handler) -> bool:
    if getattr(handler.server, "update_allow_remote", False):
        return True
    import portal_host_session
    return (portal_host_session.is_host(handler)
            or handler.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1"))


def _config(handler) -> dict:
    """The saved profile (read-only); an unreadable one is an empty dict, never an error."""
    try:
        import config_persistence
        return config_persistence.load_config()
    except Exception:  # noqa: BLE001
        return {}


def route(handler, method: str, path: str) -> bool:
    if path not in PATHS or method not in ("GET", "POST"):
        return False
    policy = portal_routing.match(method, path)
    if policy is None:
        return False
    if policy.auth and not handler._authorized(path, method, csrf=policy.csrf):
        return True
    # POST is throttled below, once the body says whether it reads or changes (#9022).
    if method == "GET" and policy.throttle and handler._throttle(policy.throttle):
        return True
    handler._body_cache = {}
    if method == "POST" and handler.headers.get("Content-Type") == "application/octet-stream":
        import portal_plex_move          # a piece of the Plex database; it checks for the host before reading
        portal_plex_move.receive(handler)
        return True
    if method == "POST":
        try:
            handler._body_cache = handler._body()
        except PortalRequestError:
            if handler._throttle("mutation"):
                return True
            raise
        if handler._throttle(portal_routing.body_throttle(policy.handler, handler._body_cache), body_read=True):
            return True
    import portal_host_maintenance
    name = handler._body_cache.get("action")
    action = portal_host_maintenance.ACTIONS.get(name) if isinstance(name, str) else None
    if action is not None:
        getattr(portal_host_maintenance, action)(handler)
        return True
    runner = getattr(handler.server, "update_runner", None)
    if runner is None:
        if method == "GET":  # a definite answer, not an outage: no amber, no fake "up to date" (#3412)
            import portal_host_maintenance
            import portal_update_status
            handler._send(200, {"ok": True, "state": "unavailable", "can_update": False,
                                "can_start": False, "message": portal_update_status.UNAVAILABLE,
                                "notes": portal_host_maintenance.release_notes(),
                                "link_setup": portal_host_maintenance.link_setup_status(),
                                "home": portal_update_status.unavailable_home()})
            return True
        handler._error(503, "Updates are not available on this install")
        return True
    host = _is_host(handler)
    if method == "GET":
        import portal_host_maintenance
        import portal_update_install
        import portal_update_status
        import runtime_staleness
        import applied_identity
        import portal_update_details
        snapshot = runner.snapshot()
        portal_update_status.start_first_check(runner, snapshot)
        install = portal_update_install.install_status(
            _config(handler), pathlib.Path(__file__).resolve().parent.parent)
        install = portal_update_status.reconcile_install_status(install, snapshot)
        handler._send(200, {"ok": True, "can_start": host,
                            "notes": portal_host_maintenance.release_notes(),
                            "link_setup": portal_host_maintenance.link_setup_status(),
                            "home": portal_update_status.home_status(snapshot, can_start=host),
                            "install": install,
                            "runtime": runtime_staleness.status(),
                            "display_identity": (identity := applied_identity.public_identity()),
                            "details": portal_update_details.details(snapshot, identity=identity, can_start=host),
                            **snapshot})
        return True
    body = handler._body_cache
    if not host:
        handler._error(403, "Only the computer running SmoothCast can update it")
        return True
    if body.get("action") == "check":
        import portal_update_status
        admission = portal_update_status.request_check(runner, runner.snapshot(), manual=True)
        if admission in ("scheduled", "in_progress"):
            handler._send(202, {"ok": True, **runner.snapshot(), "check_admission": admission})
        else:
            message = {
                "overdue": "An earlier update check is overdue and still running; no duplicate was started.",
                "ineligible": "An update check cannot start in the current state.",
                "unavailable": "The update worker is unavailable. Check again shortly.",
            }.get(admission, "Update check was not scheduled. Check again shortly.")
            handler._send(503 if admission == "unavailable" else 409,
                          {**runner.snapshot(), "ok": False, "message": message,
                           "check_admission": admission})
        return True
    if body.get("action") == "stash_update":
        # Dirty checkout only (#2889): the runner re-checks it; without the flag it just asks.
        stash = getattr(runner, "stash_and_update", None)
        if stash is None:
            handler._error(409, "Stash-and-update is not available on this install")
            return True
        result = stash(confirmed=body.get("confirmed") is True, play_confirmed=body.get("play_confirmed") is True)
        asking = result.get("needs_stash_confirmation")
        handler._send(200 if result.get("ok") or asking else 409, result)
        return True
    result = runner.apply(confirmed=body.get("confirmed") is True)
    handler._send(200 if result.get("ok") or result.get("needs_confirmation") else 409, result)
    return True
