"""Vectorised gradient (Perlin-style) noise in numpy.

Fast enough for multi-million-pixel grids without extra dependencies.
All functions take coordinate arrays (any shape) and return arrays of the same shape.
"""

from __future__ import annotations

import numpy as np


class Noise:
    """Seeded 2D gradient noise with fractal (fBm) and ridged variants."""

    def __init__(self, seed: int, table_size: int = 256) -> None:
        rng = np.random.default_rng(seed)
        self.size = table_size
        self.perm = np.concatenate([rng.permutation(table_size)] * 2)
        angles = rng.uniform(0, 2 * np.pi, table_size)
        self.grad = np.stack([np.cos(angles), np.sin(angles)], axis=1).astype(np.float32)

    def _hash(self, xi: np.ndarray, yi: np.ndarray) -> np.ndarray:
        return self.perm[self.perm[xi % self.size] + yi % self.size]

    def noise2(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Single octave in roughly [-1, 1], lattice spacing 1."""
        x = np.asarray(x, dtype=np.float32)
        y = np.asarray(y, dtype=np.float32)
        x0 = np.floor(x).astype(np.int64)
        y0 = np.floor(y).astype(np.int64)
        fx = x - x0
        fy = y - y0
        u = fx * fx * fx * (fx * (fx * 6 - 15) + 10)  # quintic fade
        v = fy * fy * fy * (fy * (fy * 6 - 15) + 10)

        def dot(ix, iy, dx, dy):
            g = self.grad[self._hash(ix, iy)]
            return g[..., 0] * dx + g[..., 1] * dy

        n00 = dot(x0, y0, fx, fy)
        n10 = dot(x0 + 1, y0, fx - 1, fy)
        n01 = dot(x0, y0 + 1, fx, fy - 1)
        n11 = dot(x0 + 1, y0 + 1, fx - 1, fy - 1)
        nx0 = n00 + u * (n10 - n00)
        nx1 = n01 + u * (n11 - n01)
        return (nx0 + v * (nx1 - nx0)) * 1.41

    def fbm(self, x, y, octaves: int = 5, lacunarity: float = 2.0, gain: float = 0.5) -> np.ndarray:
        """Fractal noise: broad shapes plus finer and finer detail. Roughly [-1, 1]."""
        total = np.zeros(np.shape(x), dtype=np.float32)
        amp, freq, norm = 1.0, 1.0, 0.0
        for i in range(octaves):
            # Offset each octave so they don't line up at the origin.
            total += amp * self.noise2(x * freq + i * 17.3, y * freq - i * 9.1)
            norm += amp
            amp *= gain
            freq *= lacunarity
        return total / norm

    def ridged(self, x, y, octaves: int = 5, lacunarity: float = 2.0, gain: float = 0.5) -> np.ndarray:
        """Ridged noise: sharp crests and valleys, for mountains. Roughly [0, 1]."""
        total = np.zeros(np.shape(x), dtype=np.float32)
        amp, freq, norm = 1.0, 1.0, 0.0
        for i in range(octaves):
            n = 1.0 - np.abs(self.noise2(x * freq + i * 31.7, y * freq + i * 12.9))
            total += amp * n * n
            norm += amp
            amp *= gain
            freq *= lacunarity
        return total / norm

    def soft_ridged(self, x, y, octaves: int = 3, lacunarity: float = 2.0, gain: float = 0.4,
                    softness: float = 0.25) -> np.ndarray:
        """Ridged noise with rounded crests (no knife-edge creases). Roughly [0, 1]."""
        total = np.zeros(np.shape(x), dtype=np.float32)
        amp, freq, norm = 1.0, 1.0, 0.0
        for i in range(octaves):
            n = self.noise2(x * freq + i * 31.7, y * freq + i * 12.9)
            crest = 1.0 - np.sqrt(n * n + softness * softness) + softness  # |n| with a rounded bottom
            total += amp * crest * crest
            norm += amp
            amp *= gain
            freq *= lacunarity
        return total / norm
