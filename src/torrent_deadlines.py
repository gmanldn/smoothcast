"""Deadline-ordered piece demands with seek fencing and per-peer depth (#8192).

Pure scheduling core: no network, process or GTK. Each reader (decoder, probe, playback
window) states which pieces it needs and by when. A seek bumps that reader's generation, so
its earlier demands are dropped instead of competing with the new position. Pending demand is
capped so speculative work cannot grow memory without bound.
"""
from __future__ import annotations

MAX_DEMANDS = 256
MIN_DEPTH, MAX_DEPTH = 1, 32
BLOCK = 16 * 1024


class DemandBook:
    def __init__(self, limit: int = MAX_DEMANDS):
        self.limit = limit
        self._generation: dict[str, int] = {}
        self._demands: dict[tuple[str, int], tuple[float, int]] = {}  # (reader, piece) -> (deadline, generation)

    def generation(self, reader: str) -> int:
        return self._generation.get(reader, 0)

    def seek(self, reader: str) -> int:
        """Fence the reader: every earlier demand from it is stale and removed."""
        self._generation[reader] = self.generation(reader) + 1
        for key in [k for k in self._demands if k[0] == reader]:
            del self._demands[key]
        return self._generation[reader]

    def demand(self, reader: str, pieces, deadline: float, generation: int) -> int:
        """Record demands for ``generation``; stale generations and overflow are refused.

        Returns how many pieces were accepted. When full, only a demand with an earlier deadline
        than the latest pending one displaces it, so critical reads are never starved.
        """
        if generation != self.generation(reader):
            return 0
        accepted = 0
        for piece in pieces:
            key = (reader, piece)
            old = self._demands.get(key)
            if old is not None:
                if deadline < old[0]:
                    self._demands[key] = (deadline, generation)
                continue
            if len(self._demands) >= self.limit:
                worst = max(self._demands, key=lambda k: self._demands[k][0])
                if self._demands[worst][0] <= deadline:
                    continue
                del self._demands[worst]
            self._demands[key] = (deadline, generation)
            accepted += 1
        return accepted

    def next_pieces(self, have, count: int) -> list[int]:
        """Earliest-deadline pieces not yet verified, each piece once across readers."""
        order = sorted(self._demands.items(), key=lambda item: (item[1][0], item[0][1]))
        picked: list[int] = []
        for (_reader, piece), _meta in order:
            if piece not in picked and not have(piece):
                picked.append(piece)
                if len(picked) >= count:
                    break
        return picked

    def pending(self) -> int:
        return len(self._demands)


def peer_depth(rate_bps: float, rtt_s: float, stalled: bool = False) -> int:
    """Outstanding block requests for one peer: its bandwidth-delay product, bounded.

    A stalled or unmeasured peer gets the minimum so one slow peer holds few critical blocks.
    """
    if stalled or rate_bps <= 0 or rtt_s <= 0:
        return MIN_DEPTH
    return max(MIN_DEPTH, min(MAX_DEPTH, int(rate_bps * rtt_s / BLOCK) + 1))
