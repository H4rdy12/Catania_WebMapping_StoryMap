"""Synthesise simple looping placeholder tracks into web/public/music/.

These are only there so the music system can be tested before real tracks
exist: each key gets its own chord, tempo and texture so you can hear the
switch. Replace the MP3s with real music using the same file names.

Needs numpy and ffmpeg (brew install ffmpeg). Usage:
    python scripts/make_placeholder_music.py
"""

from __future__ import annotations

import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "public" / "music"
RATE = 22050
LOOP_S = 16  # every frequency is snapped to a whole number of cycles per loop -> seamless loop

# name: (root Hz, chord semitones, plucks per loop, pluck brightness, drone level, noise level)
TRACKS = {
    "overview":   (196.0, [0, 4, 7, 11], 16, 0.6, 0.35, 0.00),  # G major 7, stately
    "sea":        (146.8, [0, 7, 12, 14], 6, 0.3, 0.30, 0.10),  # open fifths and surf noise
    "world_edge": (110.0, [0, 1, 6, 10], 3, 0.2, 0.45, 0.04),   # dissonant, eerie
    "forest":     (220.0, [0, 3, 7, 10], 12, 0.5, 0.25, 0.02),  # A minor 7, gentle
    "pasture":    (261.6, [0, 4, 7, 9], 24, 0.7, 0.20, 0.00),   # C6, bright and pastoral
    "fields":     (293.7, [0, 4, 7, 12], 32, 0.8, 0.20, 0.00),  # D major, busy
    "hills":      (174.6, [0, 5, 7, 10], 20, 0.6, 0.25, 0.00),  # F sus, rolling
    "mountains":  (130.8, [0, 7, 12, 19], 8, 0.4, 0.40, 0.03),  # wide C fifths, grand
    "desert":     (164.8, [0, 1, 5, 7], 10, 0.5, 0.30, 0.02),   # E Phrygian flavour
}


def snap(freq: float) -> float:
    return round(freq * LOOP_S) / LOOP_S


def render(root: float, chord: list[int], plucks: int, bright: float, drone_lvl: float, noise_lvl: float,
           rng: np.random.Generator) -> np.ndarray:
    n = RATE * LOOP_S
    t = np.arange(n) / RATE
    out = np.zeros(n)

    # Drone: chord tones an octave down, with slow swelling (whole cycles per loop).
    for i, semi in enumerate(chord):
        f = snap(root / 2 * 2 ** (semi / 12))
        swell = 0.6 + 0.4 * np.sin(2 * np.pi * (i + 1) / LOOP_S * t + i)
        out += drone_lvl * swell * np.sin(2 * np.pi * f * t) / len(chord)

    # Plucked arpeggio: decaying notes on an even grid, all finished before the loop ends.
    step = n // plucks
    for k in range(plucks):
        semi = chord[rng.integers(len(chord))] + 12 * rng.integers(0, 2)
        f = snap(root * 2 ** (semi / 12))
        length = min(step * 2, n - k * step)
        tt = np.arange(length) / RATE
        env = np.exp(-tt * (3 + 6 * (1 - bright)))
        note = np.sin(2 * np.pi * f * tt) + bright * 0.3 * np.sin(2 * np.pi * 2 * f * tt)
        out[k * step:k * step + length] += 0.25 * env * note

    # Optional "surf/wind" noise, smoothed and swelling.
    if noise_lvl:
        noise = np.convolve(rng.standard_normal(n), np.ones(40) / 40, mode="same")
        out += noise_lvl * noise * (0.5 + 0.5 * np.sin(2 * np.pi * 2 / LOOP_S * t)) * 6

    return out / (np.max(np.abs(out)) + 1e-9) * 0.8


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7)
    for name, params in TRACKS.items():
        pcm = (render(*params, rng=rng) * 32767).astype(np.int16)
        with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
            with wave.open(tmp.name, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(pcm.tobytes())
            mp3 = OUT / f"{name}.mp3"
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", tmp.name, "-codec:a", "libmp3lame", "-b:a", "64k", str(mp3)],
                check=True,
            )
        print(f"wrote {mp3.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
