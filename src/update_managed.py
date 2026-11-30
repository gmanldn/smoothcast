"""Read-only view of a managed install's activation record (#579). GTK-free."""
from __future__ import annotations


def managed_facts(app_root) -> tuple[str | None, str | None, str | None]:
    """Compatibility view of the activation record."""
    active, previous, state, _target = managed_snapshot(app_root)
    return active, previous, state


def managed_snapshot(app_root) -> tuple[str | None, str | None, str | None, str | None]:
    """(active, previous, journal state, journal target) of a managed install.

    A generation or a flat installed process awaiting its first managed switch
    can observe the activation record; checkouts and unreadable records cannot.
    """
    from pathlib import Path
    app = Path(app_root)
    if app.parent.name == "releases":
        install = app.parent.parent
    elif not (app / ".git").exists() and (app / "src" / ".smoothcast-build").is_file():
        install = app
    else:
        return None, None, None, None
    setup = Path(__file__).resolve().parent.parent / "setup"
    try:
        ma = _load_setup_module(setup, "managed_activation", "managed_generations")
        ref = ma.read_active(install)
        journal = ma._load_journal(install)
        return (ref["current"], ref["previous"], journal["state"] if journal else None,
                journal["to"] if journal else None)
    except Exception:  # noqa: BLE001 - unreadable journal means unknown state
        return None, None, None, None


def _load_setup_module(setup, name: str, *deps: str):
    """Load ``setup/<name>.py`` (and sibling ``deps``) by path, without touching sys.path.

    Order-independent: a module that imports a not-yet-loaded sibling is retried
    after that sibling loads, so callers do not have to topologically sort
    ``deps``. Only modules named here (and their siblings named here) are made
    importable; nothing is added to ``sys.path``.
    """
    import importlib.util
    import sys
    pending = [*deps, name]
    progress = True
    while pending and progress:
        progress = False
        for mod in list(pending):
            if mod in sys.modules:
                pending.remove(mod)
                progress = True
                continue
            path = setup / f"{mod}.py"
            if not path.is_file():
                raise ModuleNotFoundError(f"no setup module named {mod!r}", name=mod)
            spec = importlib.util.spec_from_file_location(mod, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod] = module
            try:
                spec.loader.exec_module(module)
            except ModuleNotFoundError as exc:
                sys.modules.pop(mod, None)
                if exc.name in pending:  # a sibling loads earlier in a later pass
                    continue
                raise
            except BaseException:  # noqa: BLE001 - drop the half-loaded module then re-raise
                sys.modules.pop(mod, None)
                raise
            pending.remove(mod)
            progress = True
    if pending:
        raise ModuleNotFoundError(f"setup modules could not be loaded: {pending}")
    return sys.modules[name]
