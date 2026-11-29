"""Operation state is GTK-free and independent per owner."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from operation_state import OperationState


def test_operation_state_starts_idle_and_tracks_each_operation_independently():
    first = OperationState()
    second = OperationState()

    assert (first.busy, first.poll_busy, first.scan_busy) == (False, False, False)
    first.busy = True
    first.poll_busy = True
    assert (first.busy, first.poll_busy, first.scan_busy) == (True, True, False)
    assert (second.busy, second.poll_busy, second.scan_busy) == (False, False, False)
