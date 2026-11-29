"""Read-only view of a managed install's activation record (#579). GTK-free."""
from __future__ import annotations


def managed_facts(app_root) -> tuple[str | None, str | None, str | None]:
    """(active, previous, journal state) of a managed install, else all None.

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
        return None, None, None
    setup = Path(__file__).resolve().parent.parent / "setup"
    try:
        ma = _load_setup_module(setup, "managed_activation", "managed_generations")
        ref = ma.read_active(install)
        journal = ma._load_journal(install)
        return ref["current"], ref["previous"], journal["state"] if journal else None
    except Exception:  # noqa: BLE001 - unreadable journal means unknown state
        return None, None, None


def _load_setup_module(setup, name: str, *deps: str):
    """Load ``setup/<name>.py`` (and its sibling ``deps``) by path, without touching sys.path."""
    import importlib.util
    import sys
    for mod in (*deps, name):
        if mod in sys.modules:
            continue
        spec = importlib.util.spec_from_file_location(mod, setup / f"{mod}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:  # noqa: BLE001 - drop the half-loaded module then re-raise
            sys.modules.pop(mod, None)
            raise
    return sys.modules[name]
