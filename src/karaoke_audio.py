"""The sound work of preparing a song: take the voice out of the mix.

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
# Sound and film files only: a "song" somebody uploaded may be a playlist that names other files.
FORMATS = "aac,ac3,aiff,ape,asf,avi,eac3,flac,flv,loas,m4v,matroska,mov,mp3,mpeg,mpegts,mpegvideo,ogg,wav,webm,wv"


def session(path: Path):
    import onnxruntime
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads, options.inter_op_num_threads = THREADS, 1
    options.enable_cpu_mem_arena = False  # hand memory back between blocks
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def reader(ffmpeg: str, source: str) -> list[str]:
    """Its first audio track as raw stereo, from this one file and nothing it may name."""
    return [ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", FORMATS,
            "-i", "file:" + source, "-map", "0:a:0", "-vn", "-ac", str(CHANNELS),
            "-ar", str(RATE), "-f", "f32le", "-"]


def blocks(ffmpeg: str, source: str) -> Iterator:
    """The song's first audio track as stereo blocks that overlap by one window."""
    import numpy as np
    child = subprocess.Popen(reader(ffmpeg, source), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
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
