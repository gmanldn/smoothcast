"""What the TV board adds to a SuperQuiz room: reactions, fastest finger, awards.

Pure functions over a room's player records, so ``superquiz_rooms`` stays the only
place that holds a room. Nothing here reads or reveals an answer: callers decide
when a question is revealed and pass only what may be shown.
"""
from __future__ import annotations

from typing import Any

REACTIONS = ("👏", "😂", "🔥", "😮", "😭", "🎉", "🤔", "💪")
REACTION_GAP_SECONDS = 0.6      # one tap at a time from each phone
MAX_REACTIONS = 24              # kept per room; the board shows each once
PODIUM = 3


def fastest(players: dict[str, dict[str, Any]], index: int) -> dict[str, Any] | None:
    """Who answered this question correctly in the least time, or ``None``."""
    best: tuple[float, str] | None = None
    for player in players.values():
        record = player["answers"].get(index)
        if record and record.get("correct") and (best is None or record.get("seconds", 0.0) < best[0]):
            best = (float(record.get("seconds", 0.0)), player["name"])
    return None if best is None else {"name": best[1], "seconds": round(best[0], 1)}


def add_reaction(room: dict[str, Any], player_id: str, emoji: object, now: float) -> dict[str, Any]:
    """Record one reaction from a seated player; refuse anything off the list or too fast."""
    player = room["players"].get(player_id)
    if player is None:
        raise ValueError("Player is not in this room")
    if emoji not in REACTIONS:
        raise ValueError("Choose one of the reactions shown")
    last = room.setdefault("reaction_times", {}).get(player_id)
    if last is not None and now - last < REACTION_GAP_SECONDS:
        return {"accepted": False}
    room["reaction_times"][player_id] = now
    room["reaction_seq"] = room.get("reaction_seq", 0) + 1
    log = room.setdefault("reactions", [])
    log.append({"seq": room["reaction_seq"], "name": player["name"], "emoji": emoji})
    del log[:-MAX_REACTIONS]
    return {"accepted": True}


def awards(players: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """End-of-game call-outs. Each needs a clear single winner, or it is left out."""
    rows = list(players.values())

    def winner(score) -> str | None:
        ranked = sorted(((score(p), p["name"]) for p in rows if score(p) is not None), reverse=True)
        if not ranked or ranked[0][0] <= 0 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            return None
        return ranked[0][1]

    def accuracy(player) -> float | None:
        answered = len(player["answers"])
        return player["correct"] / answered if answered >= 3 else None

    def quickness(player) -> float | None:
        times = [a["seconds"] for a in player["answers"].values() if a.get("correct")]
        return 1.0 / (0.1 + sum(times) / len(times)) if len(times) >= 2 else None

    found = (("Hot streak", "Longest run of right answers", winner(lambda p: p["best_streak"] if p["best_streak"] >= 2 else None)),
             ("Sharpshooter", "Best share of answers right", winner(accuracy)),
             ("Quick draw", "Fastest right answers on average", winner(quickness)))
    return [{"title": title, "why": why, "name": name} for title, why, name in found if name]


def podium(players: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The top three by score, ties sharing a place."""
    ranked = sorted(players.values(), key=lambda p: (-p["score"], p["name"].lower()))
    out: list[dict[str, Any]] = []
    for player in ranked[:PODIUM]:
        place = 1 + sum(other["score"] > player["score"] for other in ranked)
        out.append({"place": place, "name": player["name"], "score": player["score"]})
    return out
