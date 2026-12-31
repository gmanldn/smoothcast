"""The sound work of preparing a song: take the voice out of the mix and follow its melody.

Runs only in the preparation child: numpy and onnxruntime come with the speech engine the host
installed and are imported on first use. Songs are read in blocks, so length costs no memory.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
import subprocess

RATE = 44100
VOICE_RATE = 16000
WINDOW, STEP, BLOCK, BINS = 4096, 1024, 512, 1024  # what the Spleeter models were trained on
CHANNELS = 2
THREADS = 2  # playback and its encoder come first

MELODY_STEP = 320  # 20 ms, the same grid as the words
MELODY_WINDOW = 1024
LOWEST, HIGHEST = 75.0, 1000.0
APERIODIC = 0.25  # above this a frame has no pitch
QUIET = 0.02  # of the voice's own loud level: what separation leaves between the lines
CANDIDATES = 4


def session(path: Path):
    import onnxruntime
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads, options.inter_op_num_threads = THREADS, 1
    options.enable_cpu_mem_arena = False  # hand memory back between blocks
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def blocks(ffmpeg: str, source: str) -> Iterator:
    """The song's first audio track as stereo blocks that overlap by one window."""
    import numpy as np
    child = subprocess.Popen(
        [ffmpeg, "-nostdin", "-v", "error", "-i", source, "-map", "0:a:0", "-vn", "-ac", str(CHANNELS),
         "-ar", str(RATE), "-f", "f32le", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert child.stdout is not None
    try:
        fresh = BLOCK * STEP
        held = np.zeros((WINDOW - STEP, CHANNELS), np.float32)
        while True:
            raw = child.stdout.read(fresh * CHANNELS * 4)
            got = np.frombuffer(raw[:len(raw) // (CHANNELS * 4) * CHANNELS * 4], "<f4").reshape(-1, CHANNELS)
            if not len(got):
                break
            padded = np.concatenate([held, got, np.zeros((fresh - len(got), CHANNELS), np.float32)])
            yield padded.T, len(got)
            held = padded[-(WINDOW - STEP):]
        if child.wait(timeout=30):
            raise RuntimeError("ffmpeg could not read this song's audio")
    finally:
        child.kill()
        child.wait()


def _writer(ffmpeg: str, channels: int, target: Path, *encode: str) -> subprocess.Popen:
    return subprocess.Popen(
        [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", str(channels), "-i", "-",
         *encode, str(target)],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def separate(ffmpeg: str, source: str, models: Path, target: Path, music: Path,
             report: Callable[[float], None]) -> float:
    """Write the voice as 16 kHz mono and the music without it; returns the seconds of song read."""
    import numpy as np
    window = np.hanning(WINDOW + 1)[:-1].astype(np.float32)
    frames = np.arange(WINDOW)[None] + STEP * np.arange(BLOCK)[:, None]
    voice, rest = session(models / "vocals.onnx"), session(models / "accompaniment.onnx")
    name = voice.get_inputs()[0].name
    outputs = (_writer(ffmpeg, 1, target, "-ar", str(VOICE_RATE), "-c:a", "pcm_s16le", "-f", "wav"),
               _writer(ffmpeg, CHANNELS, music, "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-f", "mp4"))
    read, wrote, late = 0, 0, WINDOW - STEP

    def keep(sung, whole) -> None:  # the last block is padded with silence: no longer than the song
        nonlocal wrote
        sung, whole = sung[:, :read - wrote], whole[:, :read - wrote]
        wrote += sung.shape[1]
        for output, sound in zip(outputs, (sung.mean(axis=0), (whole - sung).T)):
            assert output.stdin is not None
            output.stdin.write(sound.astype("<f4").tobytes())

    tail = np.zeros((CHANNELS, WINDOW - STEP), np.float32)
    end = tail
    try:
        for sound, count in blocks(ffmpeg, source):
            spectrum = np.fft.rfft(sound[:, frames] * window, axis=-1)[..., :BINS]
            loud = np.abs(spectrum).astype(np.float32)[:, None]
            sung, played = (model.run(None, {name: loud})[0][:, 0] for model in (voice, rest))
            mask = (sung ** 2 + 5e-11) / (sung ** 2 + played ** 2 + 1e-10)
            full = np.zeros((CHANNELS, BLOCK, WINDOW // 2 + 1), np.complex64)
            full[..., :BINS] = spectrum * mask
            parts = np.fft.irfft(full, axis=-1).astype(np.float32) * window / 1.5  # Hann squared, 4 deep
            clean = np.zeros((CHANNELS, BLOCK * STEP + WINDOW - STEP), np.float32)
            for index in range(BLOCK):
                clean[:, index * STEP:index * STEP + WINDOW] += parts[:, index]
            clean[:, :WINDOW - STEP] += tail
            tail, end = clean[:, BLOCK * STEP:].copy(), sound[:, BLOCK * STEP:].copy()
            read += count
            keep(clean[:, late:BLOCK * STEP], sound[:, late:BLOCK * STEP])  # the first window only fills the overlap
            late = 0
            report(read / RATE)
        keep(tail, end)
        for output in outputs:
            assert output.stdin is not None
            output.stdin.close()
        if any([output.wait(timeout=120) for output in outputs]) or not read:
            raise RuntimeError("the voice could not be written")
    finally:
        for output in outputs:
            output.kill()
            output.wait()
    return read / RATE


def load(path: Path):
    """The samples of the voice file as float32."""
    import wave

    import numpy as np
    with wave.open(str(path), "rb") as audio:
        return np.frombuffer(audio.readframes(audio.getnframes()), "<i2").astype(np.float32) / 32768.0


def _candidates(samples, loud: float):
    """Per frame: the best few pitches and how unlike a pitch each is (YIN)."""
    import numpy as np
    shortest, longest = int(VOICE_RATE / HIGHEST), int(VOICE_RATE / LOWEST) + 1
    span = MELODY_WINDOW - longest
    count = max(0, 1 + (len(samples) - MELODY_WINDOW) // MELODY_STEP)
    pitch = np.zeros((count, CANDIDATES), np.float32)
    cost = np.full((count, CANDIDATES), 1.0, np.float32)
    lags = np.arange(longest + 1)
    for first in range(0, count, 500):
        at = np.arange(first, min(first + 500, count))
        frame = samples[at[:, None] * MELODY_STEP + np.arange(MELODY_WINDOW)[None]].astype(np.float64)
        size = 2 * MELODY_WINDOW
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
        pitch[at] = VOICE_RATE / (lag + shift)
        cost[at] = score[rows, order]
        cost[at[np.sqrt((frame ** 2).mean(axis=1)) < loud * QUIET]] = 1.0
    return pitch, cost


def melody(samples) -> dict:
    """``{hop, hz, sure}``: the sung pitch every 20 ms, 0 where nobody sings, and its confidence."""
    import numpy as np
    level = np.sqrt((samples[:len(samples) // MELODY_STEP * MELODY_STEP].reshape(-1, MELODY_STEP) ** 2).mean(axis=1))
    loud = float(np.percentile(level, 95)) if len(level) else 0.0
    if loud < 1e-3:
        return {"hop": MELODY_STEP / VOICE_RATE, "hz": [], "sure": []}
    half = MELODY_WINDOW // 2  # so that a value belongs to the middle of what was listened to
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
    hz, sure = [0.0] * len(states), [0.0] * len(states)
    for at in range(len(states) - 1, -1, -1):
        if state < CANDIDATES and cost[at, state] < 1.0:
            hz[at] = round(float(pitch[at, state]), 1)
            sure[at] = round(float(max(0.0, 1.0 - cost[at, state])), 2)
        state = int(back[at, state])
    return {"hop": MELODY_STEP / VOICE_RATE, "hz": hz, "sure": sure}
