"""Tell speaking voices apart inside the speech child (#9950).

Voices are separated, never named: each cue gets a number in the order the voices
were first heard. Embeddings live in this process's memory only; they are never
written, printed or sent.

The model is WeSpeaker's ResNet34-LM trained on VoxCeleb2, licensed CC BY 4.0
(https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM; WeSpeaker's
pretrained models follow their dataset's licence, and its model card says the
same). It is fetched only by the host's install control, at a pinned revision,
and used only while its SHA-256 matches.

Imported by the child process only: numpy and onnxruntime load on first use.
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

REPO = "Wespeaker/wespeaker-voxceleb-resnet34-LM"
REVISION = "f0c48c298fd835726c27956a5d617bad7115627e"
FILE = "voxceleb_resnet34_LM.onnx"
SHA256 = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"

RATE = 16000
# Cosine similarity, tuned on LibriSpeech dev-clean. Between NEW and JOIN is "unsure".
JOIN = 0.40
NEW = 0.28
MATCH_MARGIN = 0.08  # conservative abstention margin; real-audio calibration is still required
MIN_SECONDS = 1.2  # shorter cues say too little about a voice
NEW_SECONDS = 2.0  # only a cue this long may introduce or refine a voice
MAX_VOICES = 8
MAX_SECONDS = 4.0  # the middle of a longer cue says enough and keeps the cost bounded


def _digest(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(folder: str) -> None:
    """Fetch the pinned model into ``folder`` and try it; keeps nothing that fails."""
    from huggingface_hub import hf_hub_download
    fetched = pathlib.Path(hf_hub_download(REPO, FILE, revision=REVISION, local_dir=folder))
    try:
        if _digest(fetched) != SHA256:
            raise ValueError("voice model does not match its pinned SHA-256")
        load_embedder(str(fetched))([0.0] * RATE)
    except Exception:  # noqa: BLE001 - whatever failed, drop the file and re-raise
        fetched.unlink(missing_ok=True)
        raise


class Voices:
    """Numbers the voices of one job in the order first heard; memory only."""

    def __init__(self, embed) -> None:
        self._embed = embed
        self._sums: list = []  # one summed embedding per voice

    def label(self, samples) -> "int | None":
        """The voice speaking in ``samples``, or None when unsure."""
        seconds = len(samples) / RATE
        if self._embed is None or seconds < MIN_SECONDS:
            return None
        try:
            vector = self._embed(samples)
        except Exception as exc:  # noqa: BLE001 - colours are optional, the transcript is not
            self._embed = None
            print(f"voice separation stopped: {type(exc).__name__}", file=sys.stderr)
            return None
        # Malformed model output is not evidence of a new speaker. Normalise
        # before matching so magnitude cannot bias the threshold or centroid.
        import numpy as np
        try:
            vector = np.asarray(vector, dtype=np.float64)
            if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
                return None
            magnitude = float(np.linalg.norm(vector))
            if not np.isfinite(magnitude) or magnitude <= 1e-9:
                return None
            if self._sums and vector.shape != self._sums[0].shape:
                return None
            vector = vector / magnitude
        except (TypeError, ValueError, OverflowError):
            return None
        scores = [float(vector @ total) / max(float(total @ total) ** 0.5, 1e-9) for total in self._sums]
        best = max(range(len(scores)), key=scores.__getitem__, default=None)
        if best is not None and scores[best] >= JOIN:
            runner_up = max((score for i, score in enumerate(scores) if i != best), default=-1.0)
            if scores[best] - runner_up < MATCH_MARGIN:
                return None  # ambiguous speech must not refine either centroid
            if seconds >= NEW_SECONDS:
                self._sums[best] = self._sums[best] + vector
            return best
        if (best is None or scores[best] < NEW) and seconds >= NEW_SECONDS and len(self._sums) < MAX_VOICES:
            self._sums.append(vector)
            return len(self._sums) - 1
        return None


def open_voices(folder: str) -> "Voices | None":
    """A labeller if the pinned model is installed and intact, else None."""
    path = pathlib.Path(folder) / FILE
    try:
        if not path.is_file() or _digest(path) != SHA256:
            return None
        return Voices(load_embedder(str(path)))
    except Exception as exc:  # noqa: BLE001 - transcribe without colours
        print(f"voice separation unavailable: {type(exc).__name__}", file=sys.stderr)
        return None


def features(samples):
    """Kaldi-style 80-bin filter banks as the model was trained on them, mean removed."""
    import numpy as np
    wave = np.asarray(samples, dtype=np.float32) * 32768.0
    count = 1 + (len(wave) - 400) // 160
    frames = wave[np.arange(400)[None, :] + 160 * np.arange(count)[:, None]]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames = frames - 0.97 * np.concatenate([frames[:, :1], frames[:, :-1]], axis=1)
    power = np.abs(np.fft.rfft(frames * np.hamming(400).astype(np.float32), 512)) ** 2

    def mel(hz):
        return 1127.0 * np.log1p(hz / 700.0)

    edges = np.linspace(mel(20.0), mel(RATE / 2), 82)
    bins = mel(np.arange(257) * RATE / 512)[None, :]
    rise = (bins - edges[:-2, None]) / (edges[1:-1] - edges[:-2])[:, None]
    fall = (edges[2:, None] - bins) / (edges[2:] - edges[1:-1])[:, None]
    banks = np.maximum(0.0, np.minimum(rise, fall)).astype(np.float32)
    energies = np.log(np.maximum(power @ banks.T, np.finfo(np.float32).eps))
    return (energies - energies.mean(axis=0)).astype(np.float32)


def load_embedder(path: str):
    """A function from 16 kHz float samples to a unit-length voice embedding."""
    import numpy as np
    import onnxruntime
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1  # playback comes first
    options.inter_op_num_threads = 1
    session = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def embed(samples):
        most = int(MAX_SECONDS * RATE)
        if len(samples) > most:
            first = (len(samples) - most) // 2
            samples = samples[first:first + most]
        vector = session.run(None, {name: features(samples)[None]})[0][0]
        return vector / max(float(np.linalg.norm(vector)), 1e-9)

    return embed
