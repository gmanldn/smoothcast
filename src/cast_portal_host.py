"""Desktop host controls for the shared room: eject a guest, end all access."""
from __future__ import annotations

from gi_lazy import Adw, Gtk  # desktop dialogs only, loaded on first use (#2007)

import error_log
import latency_stats
import paths
import library_folders
import settings
import shutdown_plan
import peer_discovery_ui
import portal_uploads
from ui_async import Async


class PortalHostController:
    """Composition replacement for PortalHostMixin (#691); state and widgets stay on the window."""

    def __init__(self, window) -> None:
        self.w = window
        self._activity_flight = None

    def _sync_host_setting_widgets(self, key: str, value: object) -> None:
        """Keep visible in-player controls in step with a web host setting."""
        w = self.w
        widgets = {
            "quality": ("quality_dropdown", "choice"),
            "audio": ("audio_dropdown", "choice"),
            "audio_loudness": ("loudness_dropdown", "choice"),
            "audio_gain": ("gain_spin", "number"),
            "music_autogain": ("music_autogain_switch", "boolean"),
            "rotation": ("rotation_dropdown", "choice"),
            "direct": ("direct_switch", "boolean"),
            "keep_streaming": ("keep_switch", "boolean"),
            "burn_subs": ("burn_switch", "boolean"),
            "subs": ("subs_dropdown", "choice"),
            "autonext": ("autonext_switch", "boolean"),
        }
        if key == "quality":
            w.cfg["quality_auto"] = False
        target = getattr(w, widgets.get(key, ("", ""))[0], None)
        if target is None:
            return
        kind = widgets[key][1]
        if key == "autonext":
            target.set_active(value)
            return
        old_syncing = getattr(w, "_syncing", False)
        w._syncing = True
        try:
            if kind == "boolean":
                target.set_active(value)
            elif kind == "number":
                target.set_value(float(value))
            else:
                import preference_choices
                target.set_selected(preference_choices.selected_index(key, value))
        finally:
            w._syncing = old_syncing

    def _attach_update_runner(self) -> None:
        """Give the portal and the front page one shared one-click updater (#711)."""
        w = self.w
        server = w._portal.server
        if getattr(server, "update_runner", None) is not None:
            return
        from pathlib import Path
        import owner_loop  # the state owner's timers (#2007)
        import update_action
        import version
        cfg = getattr(w, "cfg", {}) or {}
        channel = settings.UpdateSettings.from_config(cfg).channel

        def busy() -> bool:
            stream = getattr(w, "stream", None)
            return bool(getattr(w, "session", None) is not None
                        or (stream is not None and stream.get_playing()))

        def quit_app() -> None:
            app = w.get_application()
            if app is not None:
                owner_loop.idle_add(app.quit)

        root = Path(__file__).resolve().parents[1]

        import os
        import paths
        import restart_intent
        import update_managed
        intent = (lambda: restart_intent.write(paths.cache_dir(), os.getpid()),
                  lambda: restart_intent.clear(paths.cache_dir()))
        frozen = update_action.frozen_runner(channel)
        if frozen is not None:               # MSI build: a newer installer, never git (#533)
            server.update_runner = w.update_runner = frozen
            return
        if not (root / ".git").exists():     # installed copy: stage from GitHub, install on click (#138)
            # Load the updater's setup/ modules by path instead of mutating
            # sys.path (#690). The deps are auto_update's transitive sibling
            # imports; none runs code on import.
            try:
                auto_update = update_managed._load_setup_module(
                    root / "setup", "auto_update", "bootstrap", "checkout_refresh",
                    "install_location", "install_summary", "launch",
                    "managed_activation", "managed_archive", "managed_generations",
                    "managed_fetch", "managed_probe", "managed_source", "managed_startup", "native_runtime")
                import update_installed
                install_location = update_managed._load_setup_module(root / "setup", "install_location")
                # A loaded release directory is immutable. The scheduler and
                # manual update must lock and activate the same installation.
                install_root = version.installation_root(root)
                stage_root = paths.cache_dir() / "staged-develop"
                server.update_runner = w.update_runner = update_installed.InstalledRunner(
                    install_root, stage_root=stage_root,
                    channel=channel,
                    installed_rev=lambda _root: version.RUNNING_REVISION,
                    latest=lambda: auto_update.update_tip(install_root, stage_root, version.RUNNING_REVISION),
                    stage=auto_update.stage_installed, busy=busy, intent=intent, quit_app=quit_app,
                    transaction=lambda: install_location.update_lock(install_root),
                    outcome_path=paths.state_dir() / "last-manual-update.json",
                    preserve=lambda: auto_update.qualified_handoff(install_root),
                    qualified=lambda tip: auto_update.update_eligible(install_root, tip),
                    preflight=lambda tip: (
                        auto_update.validate_staged(stage_root / tip[:12], tip, version.RUNNING_REVISION)
                        and auto_update.health_probe(stage_root / tip[:12], installed=install_root)),
                    spawn_apply=lambda tip, pid: update_installed.spawn_apply(
                        install_root, tip, pid, code_root=root))
            except Exception:  # noqa: BLE001 - failed installed bootstrap must not fall back to checkout mutation
                server.update_runner = w.update_runner = update_action.UnavailableRunner(
                    channel, "The installed update service is unavailable. Reopen SmoothCast or repair the installation.")
            return
        repo, bounce = root, None

        def preserve() -> bool:
            import importlib.util
            spec = importlib.util.spec_from_file_location("sc_bounce", repo / "bounce.py")
            if spec is None or spec.loader is None:
                return False
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return bool(mod.qualified_handoff())

        server.update_runner = w.update_runner = update_action.UpdateRunner(
            repo, channel=channel,
            verify=settings.UpdateSettings.from_config(cfg).verify_updates, busy=busy, quit_app=quit_app,
            preserve=preserve, intent=intent, bounce=bounce)

    def _portal_timing(self) -> tuple[float | None, float]:
        """Position and total runtime for guests; external media uses the receiver's own length."""
        w = self.w
        if w.external:
            clock = getattr(w, "_external_display_clock", None)
            if clock is not None:
                return clock.value(), clock.duration
            return getattr(w, "_external_runtime", None) or (None, 0.0)
        return w.tracker.value(), w.tracker.duration or (w.media.duration if w.media else 0.0)

    def _shutdown_plan(self):
        """The one ordered, deadline-bounded shutdown plan for this window (#465)."""
        w = self.w
        plan = w.__dict__.get("_shutdown_plan_obj")
        if plan is None:
            plan = shutdown_plan.ShutdownPlan(
                log=lambda msg: error_log.log(msg, code="runtime.shutdown_slow"))
            w._shutdown_plan_obj = plan
        return plan

    def _finish_shutdown(self) -> None:
        """Record that this exit completed; the next start counts it as clean."""
        plan = self._shutdown_plan()
        report = plan.report()
        if not report["within_budget"]:
            error_log.log(f"Shutdown took {report['total_ms']:.0f} ms (budget "
                          f"{report['budget_ms']:.0f} ms); slow steps: {', '.join(report['overruns']) or 'none'}",
                          code="runtime.shutdown_slow")
        shutdown_plan.ShutdownLedger().end(report)
        try:
            latency_stats.record_shutdown(report, paths.ensure_private(paths.cache_dir()))
        except OSError:
            pass          # latency history is best-effort; never block exit

    def _stop_house_services(self, *, keep_fingerprint: bool = False) -> None:
        """Stop the library indexer and mesh-library threads; safe to call twice.

        A service bounce passes ``keep_fingerprint`` so the process-wide content
        key cache (used when casting and queueing) survives; only application
        exit closes it.
        """
        w = self.w
        mesh, w._mesh_library = getattr(w, "_mesh_library", None), None
        indexer, w._library_indexer = getattr(w, "_library_indexer", None), None
        if mesh is not None:
            mesh.stop()
        if indexer is not None:
            indexer.stop(0.3)
        if not keep_fingerprint:
            import fingerprint
            fingerprint.KEYS.close()

    def _ensure_library_indexer(self, folders=None) -> None:
        """Start the shared-library indexer once folders exist (#408)."""
        w = self.w
        import library_index_v2          # sqlite + search stack: only when folders exist (#463)
        import library_replication
        if not settings.PortalSettings.from_config(w.cfg).library_indexer:
            return
        folders = library_folders.load(w.cfg) if folders is None else folders
        indexer = getattr(w, "_library_indexer", None)
        if indexer is None and folders:
            try:
                indexer = library_index_v2.LibraryIndexer(
                    busy=lambda: bool(getattr(w, "session", None) and w.busy))
            except Exception:  # noqa: BLE001 - library indexing is optional; run without it
                return
            w._library_indexer = indexer
            indexer.start()
        if indexer is not None:
            indexer.set_folders(folders)
            current = getattr(w, "_portal", None)
            if current is not None:
                current.server.library_search = indexer.search
                self._ensure_mesh_library(indexer, current)
                if current.server.library_replication is None:
                    current.server.library_replication = library_replication.Replication(indexer)

    def _ensure_mesh_library(self, indexer, current) -> None:
        """House-wide search: replicas of peers' shared libraries (#411, #412)."""
        w = self.w
        import mesh_library
        mesh = getattr(w, "_mesh_library", None)
        if mesh is None:
            try:
                mesh = mesh_library.MeshLibrary(
                    indexer, busy=lambda: bool(getattr(w, "session", None) and w.busy))
            except Exception:  # noqa: BLE001 - mesh library is optional; run without it
                return
            w._mesh_library = mesh
            mesh.start()
        current.server.library_search = mesh.search_service.search
        current.server.library_search_stream = mesh.search_service.stream
        current.server.mesh_files = mesh.files
        current.server.library_browser = mesh

    def on_library_folders_changed(self, folders) -> None:
        self._ensure_library_indexer(folders)

    def _portal_revoke_selected(self, *_args) -> None:
        """Only the local desktop host may eject an identified room guest."""
        w = self.w
        current = getattr(w, "_portal", None)
        ids = getattr(w, "portal_guest_ids", ())
        dropdown = getattr(w, "portal_guest_dropdown", None)
        selected = dropdown.get_selected() if dropdown is not None else len(ids)
        if current is None or selected >= len(ids):
            w.toast("No guest is selected", error=True)
            return
        removed = current.revoke_guest(ids[selected])
        if removed:
            w.toast("Guest access revoked; playback continues")
            self._refresh_portal_activity()
        else:
            w.toast("That guest has already left")

    def _portal_confirm_end_access(self, *_args) -> None:
        """Confirmation prevents accidental all-room ejection."""
        w = self.w
        if getattr(w, "_portal", None) is None:
            w.toast("The shared room is not running", error=True)
            return
        dialog = Adw.MessageDialog.new(
            w, "Sign everyone out?",
            "Every connected browser will be signed out and the room PIN "
            "will change. The current film, queue and receiver keep playing.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("end", "Sign out")
        dialog.set_response_appearance("end", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect(
            "response", lambda _dialog, response:
            self._portal_end_guest_access() if response == "end" else None)
        dialog.present()

    def _portal_end_guest_access(self) -> None:
        w = self.w
        current = getattr(w, "_portal", None)
        if current is None:
            return
        w.portal_pin_label.set_text(current.end_guest_access())
        w.portal_guest_ids = ()
        self._refresh_portal_activity()
        w.toast("Everyone signed out. New room PIN ready; playback continues.")

    def _sync_room_lock(self) -> None:
        """Show the lock state on the host button; the policy read stays off GTK."""
        w = self.w
        button = getattr(w, "portal_lock_button", None)
        server = getattr(getattr(w, "_portal", None), "server", None)
        if button is None or server is None:
            return
        import portal_room_lock
        Async.run(lambda: portal_room_lock.is_locked(server),
                  done=lambda locked: self._show_room_lock(server, locked),
                  failed=lambda _message=None: None, domain="background")

    def _show_room_lock(self, server, locked) -> None:
        w = self.w
        button = getattr(w, "portal_lock_button", None)
        current = getattr(getattr(w, "_portal", None), "server", None)
        if button is None or current is not server or getattr(w, "_closing", False):
            return
        text = "Unlock room" if locked else "Lock room"
        if button.get_label() != text:
            button.set_label(text)

    def _portal_toggle_lock(self, *_args) -> None:
        """Host-only lock/unlock through the shared module, not HTTP (#2887, #2882)."""
        w = self.w
        server = getattr(getattr(w, "_portal", None), "server", None)
        button = getattr(w, "portal_lock_button", None)
        if server is None:
            w.toast("The shared room is not running", error=True)
            return
        import portal_room_lock
        if button is not None:
            button.set_sensitive(False)

        def done(locked):
            if button is not None:
                button.set_sensitive(True)
            self._show_room_lock(server, locked)
            w.toast("Room locked: new guests are refused" if locked
                    else "Room unlocked: new guests can join")

        def failed(_message=None):
            if button is not None:
                button.set_sensitive(True)
            w.toast("Could not change the room lock. Try again.", error=True)

        if not Async.run(lambda: portal_room_lock.toggle(server), done=done,
                         failed=failed, domain="background"):
            failed()

    def _sync_portal_guest_roster(self, participants) -> None:
        """Refresh labels without moving a selection to a different guest."""
        w = self.w
        dropdown = getattr(w, "portal_guest_dropdown", None)
        if dropdown is None:
            return
        roster = tuple((person["id"], str(person.get("name") or "Guest"))
                       for person in participants if isinstance(person, dict)
                       and isinstance(person.get("id"), str))
        online_names = tuple(str(person.get("name") or "Guest")
                             for person in participants if isinstance(person, dict)
                             and isinstance(person.get("id"), str)
                             and person.get("online", True) is True)
        ids = tuple(guest_id for guest_id, _ in roster)
        prior = getattr(w, "portal_guest_ids", ())
        if ids == prior and roster == getattr(w, "_portal_guest_roster", None):
            if online_names != getattr(w, "portal_guest_online_names", None):
                w.portal_guest_online_names = online_names
                update_glance = getattr(w, "_sync_room_glance", None)
                if callable(update_glance):
                    update_glance()
            return
        selected = dropdown.get_selected()
        chosen = prior[selected] if 0 <= selected < len(prior) else None
        w.portal_guest_ids = ids
        w._portal_guest_roster = roster
        w.portal_guest_online_names = online_names
        dropdown.set_model(Gtk.StringList.new(
            [name for _, name in roster] or ["No guests connected"]))
        # A departed selected guest must not silently select someone else.
        index = ids.index(chosen) if chosen in ids else (
            0 if not prior and ids else Gtk.INVALID_LIST_POSITION)
        dropdown.set_selected(index)
        dropdown.set_sensitive(bool(ids))
        w.portal_revoke_button.set_sensitive(bool(ids))
        update_glance = getattr(w, "_sync_room_glance", None)
        if callable(update_glance):
            update_glance()

    def _refresh_portal_activity(self) -> bool:
        """Show what LAN clients are sending or casting, refreshed every second."""
        w = self.w
        label = getattr(w, "portal_activity_label", None)
        if label is None or getattr(w, "_closing", False):
            w._portal_activity_timer = None
            return False
        refresh_qr = getattr(w, "_refresh_portal_qr", None)
        if refresh_qr is not None:
            refresh_qr()
        # A portal request may own any of these snapshot locks. Never wait
        # on them from GTK; keep the previous display while one read is pending.
        if self._activity_flight is not None:
            return True
        portal = getattr(w, "_portal", None)
        if portal is None:
            self._apply_portal_activity(([], {}, [], [], False))
            return True
        token = object()
        self._activity_flight = token

        def work():
            server = getattr(portal, "server", None)
            uploads = getattr(portal, "uploads", None)
            room = getattr(server, "room", None)
            screens = getattr(server, "screens", None)
            peers = getattr(portal, "peers", None)
            return (uploads.snapshot() if uploads is not None else [],
                    room.snapshot() if room is not None else {},
                    screens.snapshot() if screens is not None else [],
                    peers.snapshot() if peers is not None else [],
                    getattr(portal, "peer_discovery_available", False))

        def clear(_message=None):
            if self._activity_flight is token:
                self._activity_flight = None

        def done(result):
            if self._activity_flight is not token:
                return
            clear()
            if not getattr(w, "_closing", False) and getattr(w, "_portal", None) is portal:
                self._apply_portal_activity(result)

        # Use the bounded background domain, not receiver transport/status.
        # Rejection is explicit; retry on the next timer without losing state.
        if not Async.run(work, done=done, failed=clear, domain="background"):
            clear()
        return True

    def _apply_portal_activity(self, result) -> None:
        """Render detached observations on GTK, never read portal snapshots."""
        w = self.w
        label = getattr(w, "portal_activity_label", None)
        if label is None or getattr(w, "_closing", False):
            return
        activity, room_state, screen_rows, peer_list, available = result
        participants = room_state.get("participants", [])
        names = [person["name"] for person in participants if isinstance(person, dict)
                 and isinstance(person.get("name"), str)]
        roster = ", ".join(names[:4])
        if len(names) > 4:
            roster += f", +{len(names) - 4} more"
        self._sync_portal_guest_roster(participants)
        self._sync_room_lock()
        summary = portal_uploads.format_portal_activity(activity)
        presence = f"In room: {roster}" if roster else "No guests connected"
        ready = [f"{row['name']} ({row['state']})" for row in screen_rows[:3]
                 if isinstance(row, dict) and row.get("ready")]
        shown = f" · Screens: {', '.join(ready)}" if ready else ""
        room_name = room_state.get("name", "Your room")
        activity_text = f"{room_name} · {presence} · {summary}{shown}"
        if label.get_text() != activity_text:
            label.set_text(activity_text)
        peer_discovery_ui.refresh_peer_links(w, peer_list, available=available)
        if getattr(w, "_portal", None) is not None:
            w._portal.server.nodes_provider = lambda: peer_list
            self._attach_update_runner()
        mesh = getattr(w, "_mesh_library", None)
        if mesh is not None:
            Async.run(lambda: mesh.observe_peers(peer_list), domain="background")
        w._reconcile_portal_casts()
        import cast_mesh
        try:
            import mesh_ui
            mesh_ui.refresh(w)
        except Exception:  # noqa: BLE001 - UI refresh must not block mesh publication
            pass
        cast_mesh.push_clients(w, people=participants, screens=screen_rows)
