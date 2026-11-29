"""Tiny seeded fantasy-name generator for regions, seas and places."""

from __future__ import annotations

import random

PREFIXES = [
    "Ash", "Bryn", "Cal", "Dun", "El", "Fen", "Gal", "Hol", "Ith", "Kel", "Lor",
    "Mor", "Nor", "Oak", "Pen", "Quel", "Rav", "Sil", "Thorn", "Ul", "Vel",
    "Wyn", "Yar", "Zan", "Brack", "Cor", "Dray", "Gil", "Har", "Mar",
]
SUFFIXES = [
    "more", "dale", "wick", "ford", "mere", "holt", "stead", "by", "ton",
    "wyn", "garth", "ley", "ridge", "fell", "haven", "brook",
]
TERRAIN_WORDS = {
    "forest": ["Wood", "Weald", "Forest", "Greenwood"],
    "pasture": ["Downs", "Meadows", "Leas", "Pastures"],
    "fields": ["Fields", "Acres", "Vale", "Furlongs"],
    "hills": ["Hills", "Tors", "Knolls", "Brickhills"],
    "mountains": ["Peaks", "Crags", "Spires", "Heights"],
    "desert": ["Waste", "Barrens", "Sands", "Dunes"],
}


class NameGenerator:
    """Generates unique names from a seeded random source."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.used: set[str] = set()

    def base(self) -> str:
        for _ in range(200):
            name = self.rng.choice(PREFIXES) + self.rng.choice(SUFFIXES)
            if name not in self.used:
                self.used.add(name)
                return name
        raise RuntimeError("Ran out of unique names — add more syllables.")

    def region(self, terrain: str) -> str:
        word = self.rng.choice(TERRAIN_WORDS.get(terrain, ["Lands"]))
        return f"{self.base()} {word}"

    def sea(self) -> str:
        return f"The {self.base()} Sea"
