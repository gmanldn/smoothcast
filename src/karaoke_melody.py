"""The melody of the separated voice: a trained model names the notes, plain arithmetic checks them.

On songs whose melody people had written down the model (RMVPE) is right far more often than the
arithmetic (YIN). Where the two do not agree the model is often wrong as well, so their agreement tells which
lines a singer can be judged by. Runs only in the preparation child, like ``karaoke_audio``.
"""
from __future__ import annotations

from karaoke_audio import VOICE_RATE as RATE
from karaoke_document import MELODY

STEP = 320  # 20 ms, the same grid as the words
WINDOW = 1024
LOWEST, HIGHEST = 75.0, 1000.0
APERIODIC = 0.25  # above this a frame has no pitch
QUIET = 0.02  # of the voice's own loud level: what separation leaves between the lines
CANDIDATES = 4

HEARD = 0.5  # the model's own confidence from which a note counts
FRAME = 160  # the model answers every 10 ms, 20 cents to a bin from 31.7 Hz
LOWEST_BIN, BINS_AN_OCTAVE = 31.7, 60
PART, OVERLAP = 30 * RATE, 2 * RATE  # of the song in one go
SAME = 50  # cents


def _candidates(samples, loud: float):
    """Per frame: the best few pitches and how unlike a pitch each is (YIN)."""
    import numpy as np
    shortest, longest = int(RATE / HIGHEST), int(RATE / LOWEST) + 1
    span = WINDOW - longest
    count = max(0, 1 + (len(samples) - WINDOW) // STEP)
    pitch = np.zeros((count, CANDIDATES), np.float32)
    cost = np.full((count, CANDIDATES), 1.0, np.float32)
    lags = np.arange(longest + 1)
    for first in range(0, count, 500):
        at = np.arange(first, min(first + 500, count))
        frame = samples[at[:, None] * STEP + np.arange(WINDOW)[None]].astype(np.float64)
        size = 2 * WINDOW
        head = np.fft.rfft(frame[:, :span], size)
        cross = np.fft.irfft(np.conj(head) * np.fft.rfft(frame, size), size)[:, :longest + 1]
        power = np.concatenate([np.zeros((len(at), 1)), np.cumsum(frame ** 2, axis=1)], axis=1)
        moved = power[:, lags + span] - power[:, lags]
        gap = np.maximum(moved[:, :1] + moved - 2 * cross, 0)
        gap[:, 0] = 0
        even = np.ones_like(gap)
        even[:, 1:] = gap[:, 1:] * lags[1:] / np.maximum(np.cumsum(gap[:, 1:], axis=1), 1e-12)
        inner = even[:, shortest:longest]
        dip = (inner < even[:, shortest - 1:longest - 1]) & (inner <= even[:, shortest + 1:longest + 1])
        score = np.where(dip, inner, 1.0)
        # A longer period repeats every shorter one, so equal dips mean the shorter is the note.
        order = np.argsort(score + 0.05 * np.log2(lags[shortest:longest] / shortest), axis=1)[:, :CANDIDATES]
        rows = np.arange(len(at))[:, None]
        lag = order + shortest
        before, here, after = even[rows, lag - 1], even[rows, lag], even[rows, lag + 1]
        bend = before - 2 * here + after
        shift = np.where(bend > 1e-9, np.clip(0.5 * (before - after) / np.maximum(bend, 1e-9), -0.5, 0.5), 0)
        pitch[at] = RATE / (lag + shift)
        cost[at] = score[rows, order]
        cost[at[np.sqrt((frame ** 2).mean(axis=1)) < loud * QUIET]] = 1.0
    return pitch, cost


def plain(samples):
    """The pitch every 20 ms by arithmetic alone, 0 where nobody sings."""
    import numpy as np
    level = np.sqrt((samples[:len(samples) // STEP * STEP].reshape(-1, STEP) ** 2).mean(axis=1))
    loud = float(np.percentile(level, 95)) if len(level) else 0.0
    if loud < 1e-3:
        return np.zeros(0)
    half = WINDOW // 2  # so that a value belongs to the middle of what was listened to
    pitch, cost = _candidates(np.pad(samples, (half, half)), loud)
    note = np.log2(np.maximum(pitch, 1.0))
    # The cheapest path; the last state is "no pitch". Jumps cost more than small steps.
    states = np.concatenate([cost, np.full((len(cost), 1), APERIODIC, np.float32)], axis=1)
    total, back = states[:1].copy()[0], np.zeros(states.shape, np.int8)
    for at in range(1, len(states)):
        move = np.full((CANDIDATES + 1, CANDIDATES + 1), 0.12)
        move[:-1, :-1] = np.minimum(np.abs(note[at - 1][:, None] - note[at][None]) * 1.5, 0.6)
        move[-1, -1] = 0.0
        reach = total[:, None] + move
        back[at] = reach.argmin(axis=0)
        total = reach.min(axis=0) + states[at]
    state = int(total.argmin()) if len(states) else 0
    hz = np.zeros(len(states))
    for at in range(len(states) - 1, -1, -1):
        if state < CANDIDATES and cost[at, state] < 1.0:
            hz[at] = pitch[at, state]
        state = int(back[at, state])
    return hz


def notes(model, samples):
    """``(hz, sure)`` every 20 ms as the trained model hears them. ``model`` is its session."""
    import numpy as np
    kept = []
    for start in range(0, max(1, len(samples) - 2 * OVERLAP), PART - 2 * OVERLAP):
        part = samples[start:start + PART]
        heard = model.run(None, {"audio": np.pad(part, (0, max(0, RATE - len(part))))[None]})[0][0][:len(part) // FRAME + 1]
        first = OVERLAP // FRAME if start else 0
        last = (PART - OVERLAP) // FRAME if start + PART < len(samples) else len(heard)
        kept.append(_named(heard[first:last]))
    hz, sure = (np.concatenate(both)[::STEP // FRAME] for both in zip(*kept))
    return hz, sure


def _named(heard):
    """The pitch between the bins around each frame's loudest one."""
    import numpy as np
    best = heard.argmax(axis=1)
    bins = np.clip(best[:, None] + np.arange(-4, 5), 0, heard.shape[1] - 1)
    weight = np.take_along_axis(heard, bins, axis=1)
    middle = (weight * bins).sum(axis=1) / np.maximum(weight.sum(axis=1), 1e-9)
    return LOWEST_BIN * 2 ** (middle / BINS_AN_OCTAVE), heard.max(axis=1)


def melody(model, samples) -> dict:
    """``{by, hop, hz, same}``: the note every 20 ms, 0 where nobody sings, and whether both ways agree on it."""
    import numpy as np
    hz, sure = notes(model, samples)
    check = plain(samples)
    count = min(len(hz), len(check))
    hz, sure, check = hz[:count], sure[:count], check[:count]
    hz = np.where(sure >= HEARD, hz, 0.0)
    both = (hz > 0) & (check > 0)
    apart = 1200 * np.log2(np.where(both, hz, 1.0) / np.where(both, check, 1.0))
    same = both & (np.abs((apart + 600) % 1200 - 600) <= SAME)  # whatever the octave, like the score
    return {"by": MELODY, "hop": STEP / RATE, "hz": np.round(hz, 1).tolist(), "same": same.astype(int).tolist()}
