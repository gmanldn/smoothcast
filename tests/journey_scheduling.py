"""Keep stateful daemon journeys intact across distributed pytest workers (#3604)."""
from __future__ import annotations

WORKER_KEY = "smoothcast_journey_loadgroup"


def configure_distribution(config):
    """Unmarked tests keep load scheduling; marked journeys remain together.

    xdist workers parse the original CLI, then reset dist to "no" before
    configure. The controller must communicate its effective grouping mode.
    """
    worker = getattr(config, "workerinput", None)
    if worker is not None:
        if worker.get(WORKER_KEY) is True:
            config.option.loadgroup = True
        return
    if getattr(config.option, "dist", None) in {"load", "worksteal"}:
        config.option.dist = "loadgroup"


def configure_worker(node):
    """Carry the controller's effective mode before the worker collects tests."""
    node.workerinput[WORKER_KEY] = node.config.option.dist == "loadgroup"
