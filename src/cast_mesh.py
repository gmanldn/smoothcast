"""Thin, failure-proof hook that runs the mesh next to the LAN portal (#405).

Called by ``cast_portal`` when the portal starts/stops and from its 1 s activity
timer, and by the always-on ``sc_core`` coordinator. The mesh is on by default
on a private LAN (VISION: trusted home LAN, discovery is membership); setting
``mesh_enabled`` false turns it off and then nothing here opens a socket or
starts a thread. Any failure is swallowed so the portal, playback and GTK are
never affected. No GTK imports.
"""
from __future__ import annotations

import entry_name
import mesh_acquisition_app
import mesh_discovery
import mesh_share_app
import mesh_service
import task_runtime
from version import __version__


def _follow_primary(window: object, service: object, entry: "entry_name.EntryName"):
    """Primary listener for the mesh loop thread: never waits on mDNS registration."""
    def listener(change) -> None:
        if getattr(window, "_mesh", None) is service:
            entry.follow(change.new == service.node_id)  # type: ignore[attr-defined]
    return listener


def _metadata_cache(window: object):
    """The room's own durable catalogue cache; None when this process keeps none."""
    external = getattr(getattr(window, "owner", None), "external", None)
    path = getattr(getattr(external, "duration_cache", None), "path", None)
    if path is None:
        return None
    from external_metadata_cache import MetadataCache
    return MetadataCache(path)


def _metadata_consent() -> bool:
    """The owner's existing switch for catalogue look-ups also covers asking the mesh."""
    import config_read
    from settings import ExternalLookupSettings
    raw = config_read.read_config(mesh_service.config_path())
    return ExternalLookupSettings.from_config(raw if isinstance(raw, dict) else {}).title


def start(window: object, address: str) -> None:
    """(Re)start the mesh on *address* in the background; never raises."""
    try:
        window._mesh_address = address               # type: ignore[attr-defined]
        settings = mesh_service.load_settings()
        stop(window)
        if not settings["enabled"]:
            return
        portal = getattr(window, "_portal", None)
        jobs = getattr(getattr(portal, "server", None), "link_jobs", None)
        if jobs is None and settings.get("remote_acquisition"):
            # No local worker here: still let mesh workers serve the owner-enabled kinds.
            jobs = mesh_acquisition_app.ensure_jobs(portal, getattr(window, "cfg", None) or {})
        capabilities = jobs.capabilities() if jobs is not None else {}
        sources = tuple(kind for kind in ("youtube", "magnet") if capabilities.get(kind) is True)
        remote = None
        if settings.get("remote_acquisition") or settings.get("accept_acquisition"):
            remote = _remote_acquisition(settings, address, jobs)
        share_node = None
        if portal is not None and getattr(getattr(portal, "server", None), "uploads", None) is not None:
            try:
                share_node = mesh_share_app.ShareNode(portal.server, address)
            except (OSError, ValueError):
                share_node = None
        config = mesh_service.MeshConfig(
            bind_ip=address, name=getattr(portal, "name", "") or "SmoothCast",
            version=__version__, room_port=getattr(portal, "port", None),
            strict=settings["strict"], seeds=settings["seeds"],
            link_acquisition_sources=sources,
            link_activity=(lambda: remote.activity(jobs.snapshot() if jobs is not None else []))
            if remote is not None else getattr(jobs, "snapshot", lambda: []),
            acquisition_worker=getattr(remote, "worker", None),
            acquisition_accept=lambda: bool(mesh_service.load_settings()["accept_acquisition"]),
            acquisition_attach=remote.attach if remote is not None else None,
            share_worker=getattr(share_node, "worker", None),
            share_attach=share_node.attach if share_node is not None else None,
            metadata_cache=lambda: _metadata_cache(window), metadata_consent=_metadata_consent,
            background_diagnostics=getattr(getattr(remote, "server", None), "diagnostics", None))
        adapter = mesh_discovery.DiscoveryAdapter()
        config.discovery = adapter.snapshot
        window._mesh_discovery = adapter             # type: ignore[attr-defined]
        window._mesh_scan_sig = None                 # type: ignore[attr-defined]
        service = mesh_service.MeshService(config)
        service.state = "starting"
        # A clone takes a fresh identity by rebuilding: the pane must follow the new feed (#9317).
        service.on_rebuilt = lambda: _attach_feed(window, service, portal)
        sender = getattr(remote, "server", None)
        if sender is not None:
            sender.set_control_pressure(service.control_pressure)
        window._mesh_remote = remote                 # type: ignore[attr-defined]
        window._mesh_share = share_node             # type: ignore[attr-defined]
        if remote is not None and jobs is not None and settings.get("remote_acquisition"):
            # Mesh workers become one more provider for the room's own LinkJobs.
            remote.original_provider = jobs.provider
            jobs.provider = mesh_acquisition_app.CompositeProvider(jobs.provider, remote)
            remote.jobs = jobs
        entry = getattr(window, "_entry_name", None)
        if entry is None:
            # No app-owned stable address: create one and remember we must release it.
            entry = entry_name.EntryName(address, int(getattr(portal, "port", 0) or 0))
            window._mesh_entry_owned = True       # type: ignore[attr-defined]
        else:
            window._mesh_entry_owned = False      # type: ignore[attr-defined]
        window._entry_name = entry                # type: ignore[attr-defined]
        service.primary_listeners.append(_follow_primary(window, service, entry))
        window._mesh = service                       # type: ignore[attr-defined]
        window._mesh_sig = None                      # type: ignore[attr-defined]

        def run(scope: task_runtime.Scope) -> None:
            if scope.cancelled or getattr(window, "_mesh", None) is not service:
                return
            started = service.start()
            if scope.cancelled or getattr(window, "_mesh", None) is not service:
                return
            if started and remote is not None:
                try:
                    remote.reconcile()  # stop-or-confirm workers a previous run may have left running
                except Exception:  # noqa: BLE001 - best-effort reconcile of leftover workers
                    pass
            if started and not scope.cancelled:
                _attach_feed(window, service, portal)
                if getattr(window, "_mesh", None) is service:
                    import app_supervisor
                    import mesh_supervised
                    app_supervisor.adopt(window, "mesh", mesh_supervised.MeshSupervised(service))

        runtime = task_runtime.shared()
        scope = runtime.scope(deadline=30.0)
        window._mesh_start_scope = scope        # type: ignore[attr-defined]
        if runtime.spawn_daemon("mesh-start", scope, run,
                                thread_name="smoothcast-mesh-start") is None:
            scope.cancel()
            stop(window)
    except Exception:  # noqa: BLE001 - mesh start must never break the app
        return


def _attach_feed(window: object, service: mesh_service.MeshService, portal: object) -> None:
    """Rebind only the current owner's portal after starting a new generation."""
    if (getattr(window, "_mesh", None) is not service
            or getattr(window, "_portal", None) is not portal
            or getattr(window, "_closing", False)):
        return
    window._mesh_sig = None  # type: ignore[attr-defined]
    if portal is not None:
        server = portal.server  # type: ignore[attr-defined]
        server.mesh_feed = service.feed
        server.mesh_heartbeat = service.heartbeat_snapshot
        server.mesh_acquisition_activity = service.acquisition_activity
        server.mesh_background_snapshot = service.background_snapshot
        # If stop won the race, remove only our own stale feed.
        if getattr(window, "_mesh", None) is not service and server.mesh_feed is service.feed:
            server.mesh_feed = server.mesh_heartbeat = server.mesh_acquisition_activity = None
            server.mesh_background_snapshot = None


def recover(window: object, service: mesh_service.MeshService) -> bool:
    """Reuse the service owner; do not replace the portal, receiver or playback."""
    if getattr(window, "_mesh", None) is not service or getattr(window, "_closing", False):
        return False
    portal = getattr(window, "_portal", None)
    return service.request_recovery(lambda: _attach_feed(window, service, portal))


ACQUISITION_KEYS = {"remote_acquisition": "mesh_remote_acquisition",
                    "accept_acquisition": "mesh_accept_acquisition"}


def set_acquisition(window: object, name: str, value: object, *, save=None, flush=None) -> bool:
    """Persist one remote-acquisition opt-in and restart the mesh so it takes effect.

    Both switches are on by default (``config_defaults``; ``mesh_service.load_settings``
    retires the legacy default-off values once) and are changed only by an explicit
    user action. Never raises; returns whether it was applied.
    """
    key = ACQUISITION_KEYS.get(name) if isinstance(name, str) else None
    cfg = getattr(window, "cfg", None)
    if key is None or type(value) is not bool or not isinstance(cfg, dict):
        return False
    try:
        if save is None or flush is None:
            import config_persistence
            save, flush = save or config_persistence.save_config, flush or config_persistence.flush_config
        cfg[key] = value
        save(cfg)
        flush()  # start() reads the file, so it must be on disk first
        address = getattr(window, "_mesh_address", None)
        if address:
            start(window, address)
        return True
    except Exception:  # noqa: BLE001 - mesh toggle failure reports False
        return False


def _remote_acquisition(settings: dict, address: str, jobs: object):
    """Build the opt-in remote acquisition glue; None when it cannot be made safely."""
    try:
        import pathlib
        local = getattr(jobs, "provider", None)
        local = getattr(local, "local", local)  # never wrap a wrapper
        base = pathlib.Path(mesh_service.config_path().parent) / "mesh-acquisition"
        return mesh_acquisition_app.RemoteAcquisition(
            base, bind_ip=address, local_provider=local,
            use_workers=lambda: bool(mesh_service.load_settings()["remote_acquisition"]),
            accept_work=lambda: bool(mesh_service.load_settings()["accept_acquisition"]))
    except Exception:  # noqa: BLE001 - mesh construction failure means no mesh
        return None


def stop(window: object, *, graceful: bool | None = None) -> None:
    """Stop the mesh if running; never raises. ``graceful=False`` skips the goodbye so
    peers keep this node through a bounce and see it return, not leave. ``None`` decides
    from a live restart intent naming this process."""
    if graceful is None:
        try:
            import os
            import paths
            import restart_intent
            graceful = not restart_intent.pending(paths.cache_dir(), os.getpid())
        except Exception:  # noqa: BLE001 - unknown means the normal goodbye
            graceful = True
    try:
        import app_supervisor
        app_supervisor.release(window, "mesh")   # deliberate stop: not a failure to recover
        start_scope = getattr(window, "_mesh_start_scope", None)
        if start_scope is not None:
            start_scope.cancel()
            window._mesh_start_scope = None        # type: ignore[attr-defined]
        service = getattr(window, "_mesh", None)
        if service is not None:
            service.retire()
        window._mesh = None                          # type: ignore[attr-defined]
        remote = getattr(window, "_mesh_remote", None)
        window._mesh_remote = None                   # type: ignore[attr-defined]
        share_node = getattr(window, "_mesh_share", None)
        window._mesh_share = None                    # type: ignore[attr-defined]
        if remote is not None:
            if getattr(remote, "jobs", None) is not None and getattr(remote, "original_provider", None):
                remote.jobs.provider = remote.original_provider
        entry = getattr(window, "_entry_name", None)
        owned = bool(getattr(window, "_mesh_entry_owned", False))
        window._mesh_entry_owned = False             # type: ignore[attr-defined]
        if owned:
            # Only release an address this hook created; an app-owned entry
            # survives mesh restarts and is closed by the portal.
            window._entry_name = None                # type: ignore[attr-defined]
        if service is None:
            if remote is not None or share_node is not None or (owned and entry is not None):
                _submit_mesh_cleanup(window, remote, share_node, entry if owned else None, None, graceful)
            return
        portal = getattr(window, "_portal", None)
        if portal is not None:
            portal.server.mesh_feed = None
            portal.server.mesh_heartbeat = None
            portal.server.mesh_acquisition_activity = None
            portal.server.mesh_background_snapshot = None
        _submit_mesh_cleanup(window, remote, share_node, entry if owned else None, service, graceful)
    except Exception:  # noqa: BLE001 - mesh stop must never break the app
        return


def _submit_mesh_cleanup(window: object, remote: object, share_node: object, entry: object,
                         service: object, graceful: bool) -> None:
    """Run independent cleanup even if ordinary network workers are saturated."""
    import supervisor
    runtime = task_runtime.shared()
    scope = runtime.scope(deadline=10.0)
    window._mesh_cleanup_scope = scope            # type: ignore[attr-defined]
    steps = []
    if remote is not None:
        steps.append(("mesh-acquisition-stop", remote.close))
    if share_node is not None:
        steps.append(("mesh-share-stop", share_node.close))
    if entry is not None:
        steps.append(("mesh-entry-stop", entry.close))
    if service is not None:
        steps.append(("mesh-stop", lambda: service.stop(graceful=graceful)))
    for name, close in steps:
        def run(*, name=name, close=close) -> None:
            try:
                close()
            except Exception as exc:  # noqa: BLE001 - independent cleanup must continue
                runtime.errors.append((name, exc))

        # Essential cleanup cannot be dropped on pool saturation or cancellation.
        # Reuse the supervisor fallback if the shared runtime is already closed.
        supervisor._spawn(name, run, scope)


def push_clients(window: object, *, people=None, screens=None, discovered=None) -> None:
    """Publish changed roster/screens; GTK refresh supplies detached observations.

    *discovered* is an explicit ``(cast, dlna)`` scan snapshot (the daemon's receiver
    directory); None reads the window's ``devices``/``dlna_devices`` as the desktop does.
    """
    service = getattr(window, "_mesh", None)
    portal = getattr(window, "_portal", None)
    if service is None or portal is None or service.state != "running":
        return
    try:
        _feed_discovery(window, service, discovered)
        if people is None:
            people = portal.room.snapshot().get("participants", [])
        if screens is None:
            screens = portal.server.screens.snapshot()
        signature = (tuple((p.get("id"), p.get("name"), p.get("online")) for p in people),
                     tuple((s.get("id"), s.get("name"), s.get("ready"), s.get("state"))
                           for s in screens))
        if signature != getattr(window, "_mesh_sig", None):
            window._mesh_sig = signature             # type: ignore[attr-defined]
            service.set_clients(people, screens)
    except Exception:  # noqa: BLE001 - client sync is best-effort
        return


def _feed_discovery(window: object, service: object, discovered=None) -> None:
    """Hand the app's latest Cast/DLNA scan lists to the mesh when they change."""
    adapter = getattr(window, "_mesh_discovery", None)
    if adapter is None:
        return
    if discovered is None:
        discovered = (getattr(window, "devices", None), getattr(window, "dlna_devices", None))
    cast, dlna = (list(found or []) for found in discovered)
    signature = (tuple(mesh_discovery.cast_id(d) + str(getattr(d, "name", "")) for d in cast),
                 tuple(mesh_discovery.dlna_id(d) + str(getattr(d, "name", "")) for d in dlna))
    if signature != getattr(window, "_mesh_scan_sig", None):
        window._mesh_scan_sig = signature            # type: ignore[attr-defined]
        adapter.update(cast, dlna)
        service.discovery_changed()                  # type: ignore[attr-defined]
