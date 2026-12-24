from catalogue_maintenance import POLL_SECONDS, run


class Scope:
    def __init__(self, on_wait=lambda: None, passes=2):
        self.cancelled = False
        self.waits = []
        self.on_wait = on_wait
        self.passes = passes

    def wait(self, seconds):
        self.waits.append(seconds)
        self.on_wait()
        self.cancelled = len(self.waits) >= self.passes
        return self.cancelled


class Provider:
    def __init__(self):
        self.callbacks = []

    def maintain_public_catalogue(self, active):
        assert active()
        self.callbacks.append(active)


def test_maintenance_runs_without_a_query_and_cancels_inflight_authority():
    provider = Provider()
    scope = Scope()
    run(scope, lambda: provider)
    assert len(provider.callbacks) == 2
    assert scope.waits == [POLL_SECONDS, POLL_SECONDS]
    assert not any(active() for active in provider.callbacks)


def test_replacement_revokes_old_provider_and_uses_new_one():
    first, second = Provider(), Provider()
    current = [first]

    def replace():
        current[0] = second
        assert not first.callbacks[0]()

    scope = Scope(replace)
    run(scope, lambda: current[0])
    assert len(first.callbacks) == len(second.callbacks) == 1
    assert not second.callbacks[0]()


def test_absent_provider_can_become_available_later():
    provider = Provider()
    current = [None]
    scope = Scope(lambda: current.__setitem__(0, provider))
    run(scope, lambda: current[0])
    assert len(provider.callbacks) == 1


def test_cancelled_scope_never_starts_work():
    provider = Provider()
    scope = Scope()
    scope.cancelled = True
    run(scope, lambda: provider)
    assert not provider.callbacks and not scope.waits
