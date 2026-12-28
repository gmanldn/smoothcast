"""Put a stand-in where ``CommandProvider._run`` starts a download worker, only if the two agree.

A stand-in with an older argument list fails inside the download job, which reports an ordinary
failed download (#10113). Checking the names here says so at once.
"""
from __future__ import annotations

import inspect

import link_acquisition


def _arguments(function) -> list[tuple[str, object]]:
    parameters = list(inspect.signature(function).parameters.values())
    if parameters[0].name == "self":
        del parameters[0]
    # The first, the tool to run, is always passed by position, so its name is free.
    return [(parameter.name.lstrip("_") if place else "", parameter.kind, parameter.default)
            for place, parameter in enumerate(parameters)]


def install(monkeypatch, provider, stand_in) -> None:
    """Use ``stand_in`` as ``provider._run``; it must take exactly the real function's arguments."""
    assert _arguments(stand_in) == _arguments(link_acquisition.CommandProvider._run), (
        "the stand-in takes different arguments from CommandProvider._run")
    monkeypatch.setattr(provider, "_run", stand_in)
