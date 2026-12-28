"""The windowless daemon's individual steps, kept GTK-free (#1232, #2007).

``sc_core_daemon.run`` composes these in order: build the owner and the local
API handler, claim the per-user singleton (refusing beside a GTK owner), claim
the profile (receivers and saved queue) when no other process owns it, then
tear everything down. Nothing here opens a receiver connection itself.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import app_supervisor
import command_trace
import daemon_launch
import headless_lifecycle
import headless_owner
import headless_restart
import headless_state
import local_api
import local_api_transport
import mpris_service
import owner_arbitration
import sc_core


def make_ports(stop, hosted: list | None = None) -> sc_core.CorePorts:
    """Core ports; with *hosted* (the daemon's room list) each tick keeps its mesh alive."""
    rooms = hosted if hosted is not None else []

    def ensure_mesh(address: str) -> None:
        for room in list(rooms):
            room.mesh.ensure(address)

    return sc_core.CorePorts(
        closing=stop.is_set,
        ensure_mesh=ensure_mesh,
        mesh_summary=lambda: sc_core._mesh_summary(rooms[0].mesh.service) if rooms else {},
        cast_summary=lambda: {},
    )


def make_handler(core: sc_core.ScCore, owner: headless_owner.HeadlessOwner | None = None,
                 on_change=None, checkpoint: headless_state.QueueCheckpoint | None = None):
    owner = owner if owner is not None else headless_owner.HeadlessOwner()

    def handle(command: str, args: dict) -> Any:
        if command == "status":
            room = owner.snapshot()
            if checkpoint is not None and checkpoint.offer:
                room["checkpoint"] = checkpoint.offer  # what the restart recovered
            return {**core.snapshot(), "room": room}
        if command == "restart":
            return headless_restart.restart(owner, args["scope"])
        if command in local_api.COMMANDS:
            with command_trace.scope("control_api", command):  # timed like the GTK control API
                reply = owner.handle(command, args)
            if on_change is not None:
                on_change()  # the portal's published status follows every operation
            return reply
        return {"accepted": False, "reason": "unknown_command", "command": "unknown"}
    return handle


def make_owner() -> headless_owner.HeadlessOwner:
    """The room owner; ``claim_profile`` attaches the receiver once the profile is ours.
    It watches the receiver's status (finish, failure, loss: #3369); ``bind_settings``
    gives it the portal's live config for auto-advance. The status feed is a supervised
    service (#692): a dead feed loop is restarted; ``shutdown`` stops the supervision."""
    supervision = app_supervisor.AppSupervision()
    owner = headless_owner.HeadlessOwner(
        spawn=headless_owner.run_in_thread,
        status=lambda on_event: _receiver_status(on_event, supervision))
    owner.supervision = supervision
    return owner


def _receiver_status(on_event, supervision: app_supervisor.AppSupervision | None = None):
    import receiver_watch  # engine imports stay out of a receiver-less daemon
    import receiver_status_supervised
    status = receiver_watch.ReceiverStatus(on_event)
    if supervision is not None:
        service = receiver_status_supervised.ReceiverStatusSupervised(status)
        supervision.adopt("receiver_status", service, restart=service.start)
    return status


def shutdown_supervision(owner) -> None:
    supervision = getattr(owner, "supervision", None)
    if supervision is not None:
        supervision.shutdown()


def bind_settings(owner: headless_owner.HeadlessOwner, portal_host) -> None:
    """The finish plan reads the same live config the portal's settings edit (autonext)."""
    owner.settings = lambda: portal_host.cfg


def make_receiver(receiver: str):
    """The named receiver's port; None when none is named. ``host:port`` is Cast (lazy, no
    I/O until the first LOAD); ``http://host:port/desc.xml`` is a DLNA renderer, whose
    description is fetched here. A malformed spec raises ``ValueError``."""
    if not receiver:
        return None
    import receiver_ports  # engine imports stay lazy inside it
    return receiver_ports.make_receiver_port(receiver)


class ProfileCheckpoint:
    """The profile's saved queue, read and written only while this core owns the profile.

    A core that finds another process (any runtime dir) owning the profile must never
    restore that owner's queue as its own or overwrite it with its own.
    """

    def __init__(self, inner: headless_state.QueueCheckpoint) -> None:
        self.inner = inner
        self.owned = False

    @property
    def offer(self) -> dict | None:
        return self.inner.offer if self.owned else None

    def restore(self) -> dict | None:
        if not self.owned:
            return None
        offer = self.inner.restore()
        # Until the portal binds, a save must keep the restored labels, not write none (#9687).
        self.inner._names_source = SimpleNamespace(_portal_queue_display_names=self.restored_names)
        return offer

    def resume_playback(self) -> bool:
        return self.inner.resume_playback() if self.owned else False

    @property
    def restored_names(self) -> dict[str, str]:
        """Labels of restored uploads; the portal needs them before its first publish."""
        return dict(self.inner._recovered_names) if self.owned else {}

    def save(self) -> bool:
        """The inner durability result; a core that does not own the profile owes no save."""
        return self.inner.save() if self.owned else True

    def note_youtube(self) -> None:
        if self.owned:
            self.inner.note_youtube()

    def bind_portal(self, portal_host) -> None:
        portal_host.queue_delivery_authorised = self.owned
        if self.owned:
            self.inner.bind_portal(portal_host)


def claim_profile(owner, receiver_port, checkpoint: ProfileCheckpoint) -> int | None:
    """After ``claim``: take the profile's owner lock, then attach the receiver and enable
    the checkpoint. Held elsewhere: say so and stay up owning nothing (play is refused
    ``no_receiver_owner``). Returns the lock fd to ``owner_arbitration.release`` at exit."""
    try:
        fd = owner_arbitration.claim_owner()
    except owner_arbitration.AlreadyRunning:
        print(f"smoothcast: {owner_arbitration.REFUSE_OWNER}", file=sys.stderr)
        return None
    checkpoint.owned = True
    if receiver_port is not None:
        owner.attach(receiver_port)
    return fd


def publisher(checkpoint, hosted):
    """The local API's on_change: save the queue, then republish every hosted portal."""
    def publish() -> None:
        checkpoint.save()
        for portal_host in hosted:
            portal_host.publish()
    return publish


def claim(server: local_api_transport.LocalApiServer, path) -> bool:
    """Take the per-user core singleton; False (after saying why) when another owner has it."""
    try:
        # Take the per-user singleton lock before the coordinator (and its
        # liveness beat) starts, so a refused duplicate never runs one.
        server.start()
    except local_api_transport.AlreadyRunning:
        print("smoothcast core is already running for this user", file=sys.stderr)
        return False
    # The core lock is held, so a GTK app that starts now sees it and refuses;
    # one already running keeps the receivers and this daemon steps aside.
    if owner_arbitration.gtk_owns(path):
        server.close()
        print(f"smoothcast: {owner_arbitration.REFUSE_CORE}", file=sys.stderr)
        return False
    return True


def sample_developer_commands() -> None:
    """Per-drain command-trace sampler for the activity recorder (#2173); gated in persist()."""
    import developer_command_telemetry
    import install_store

    developer_command_telemetry.persist(install_store.database_path())


def initialize_install_store(_scope=None) -> None:
    """Open the optional per-install database and start the activity recorder.

    Every primary launch records ``application_start`` and keeps cast/transcode events
    (#2402); storage failures never delay playback. The GTK app did this in
    ``do_startup`` until the cutover (#2007).
    """
    import daemon_telemetry
    if daemon_telemetry.started():
        return  # the daemon already counted this launch's start and runs the recorder: no second start row
    try:
        import install_store
        install_store.initialize()
        install_store.start_activity_recorder(after_drain=sample_developer_commands)
    except Exception as exc:  # noqa: BLE001 - the optional install database must never delay playback
        print(f"Install state database unavailable: {exc}", file=sys.stderr)


def start_install_store() -> None:
    """Primary only (after the socket claim): a refused second core records no start (#3349)."""
    import task_runtime
    runtime = task_runtime.shared()
    runtime.submit("disk", runtime.scope(deadline=300.0), initialize_install_store)


def wait_for_stop(stop, hosted, owner, owns_profile: bool, env) -> None:
    """Poll stop requests and service maintenance without growing the daemon entry."""
    import time

    import daemon_service
    import network_recovery

    next_service_check = 0.0
    next_network_check = 0.0
    migration = (network_recovery.MigrationMonitor()
                 if owns_profile and hosted and network_recovery.enabled(env)
                 else None)
    while not stop.wait(1.0):  # timed: an untimed wait is not interrupted by signals on Windows
        if daemon_service.consume_stop_request():  # graceful stop where no signal can arrive
            stop.set()
            continue
        tick = getattr(owner, "on_tick", None)
        if tick is not None:
            tick()
        now = time.monotonic()
        if migration is not None and now >= next_network_check:
            next_network_check = now + network_recovery.POLL_SECONDS
            if network_recovery.recover_if_idle(migration, hosted[0], owner, stop):
                continue
        if hosted and now >= next_service_check:
            next_service_check = now + 10.0
            runner = getattr(hosted[0].server, "update_runner", None)
            if getattr(runner, "service_owned", False):
                import portal_update_status
                portal_update_status.start_first_check(runner, runner.snapshot())

def _no_marker() -> None:
    pass


def shutdown(owner, hosted, server, core, checkpoint) -> None:
    """Signal exit: stop a live cast and save the queue, then drop the endpoint and stop
    MPRIS, portals, receiver, API and core."""
    shutdown_supervision(owner)  # no restart of the status feed while the room tears down
    # lifecycle_core's ordered exit with reason='signal' (owner ruling: SIGTERM/SIGINT stop a
    # live cast cleanly without asking). It saves the queue while the portal (its upload
    # pins) is still up.
    host = headless_lifecycle.shutdown(owner, save_state=checkpoint.save, stop_core=core.stop,
                                       defer_ledger=True)
    getattr(checkpoint, "note_youtube", _no_marker)()  # our own STOP may have followed the save
    daemon_launch.clear_endpoint()
    # These stages run after the ordered plan but inside the same exit budget:
    # time them under their own names so a slow exit says which one it was.
    measure = host._plan.measure
    measure("mpris", mpris_service.stop)
    measure("portals", lambda: [portal_host.close() for portal_host in hosted], deadline=1.5)
    # Do not race a LOAD or an outstanding STOP; an incomplete exit remains
    # unclean instead of claiming teardown or issuing a second receiver STOP.
    if host.complete:
        def detach() -> None:
            port = getattr(owner, "_port", None)
            owner.detach()
            if port is not None:
                close_idle = getattr(port, "close_idle", None)
                if close_idle is not None:
                    close_idle()
        measure("receiver_detach", detach, deadline=0.5)
    measure("core", core.stop, deadline=0.4)
    # Record the clean exit BEFORE releasing the per-user singleton: closing the server
    # frees the lock, and a successor (restart-for-update, service restart) that claims it
    # and calls begin() while this ledger still says 'running' would count this finished
    # exit as unclean, then have its own 'running' mark overwritten by our late 'clean'.
    host.record_clean()
    server.close()
