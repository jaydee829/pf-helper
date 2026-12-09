"""Which word of an entry's name a misspelt word was meant to be."""

from __future__ import annotations

import difflib
from collections.abc import Iterator, Mapping

# Shorter words are not corrected, and not corrected towards: one slip in three
# letters leaves too little to tell "fer" for "fear" from "fey", "fee" or "for".
MIN_LENGTH = 4

# How alike two words have to be, as `difflib.SequenceMatcher.ratio` measures it.
# One letter dropped, doubled, swapped with its neighbour or wrong passes in a
# word of five letters or more, and so does a dropped letter in a word of four.
# It is also what makes looking only at words that share a pair of letters exact:
# see `Speller.closest`.
_CUTOFF = 0.8


def _correctable(word: str) -> bool:
    # A number has no spelling: "2024" is not a slip for "2014".
    return len(word) >= MIN_LENGTH and not any(c.isdigit() for c in word)


def _pairs(word: str) -> Iterator[str]:
    return (word[i : i + 2] for i in range(len(word) - 1))


class Speller:
    """Finds the known word closest to one that is not known.

    Built once from the words of every name in the index and kept: at 15,000
    words that is about 2 MB, and building it costs more than using it.
    """

    def __init__(self, words: Mapping[str, int]) -> None:
        """Take the words to correct towards.

        Args:
            words: Each word, lower-cased as the index tokenizes it, with how
                many entries have it in a name. Words too short to correct
                towards, and numbers, are left out.
        """
        self._entries = {word: n for word, n in words.items() if _correctable(word)}
        self._by_pair: dict[str, list[str]] = {}
        for word in self._entries:
            for pair in set(_pairs(word)):
                self._by_pair.setdefault(pair, []).append(word)

    def closest(self, word: str) -> str | None:
        """Find the word that ``word`` most likely misspells.

        Args:
            word: A word, lower-cased as the index tokenizes it.

        Returns:
            The closest known word; of several equally close, the one that
            starts with the same letter, then the one more entries have. None
            when no known word is close, or ``word`` is too short or is a
            number.
        """
        if not _correctable(word):
            return None
        # Comparing against every known word takes tens of milliseconds, and
        # several times that on the small host the bot runs on. Two words of
        # `MIN_LENGTH` letters or more that are `_CUTOFF` alike always share
        # two adjacent letters, so the others need not be looked at: the same
        # answer for a third of the work.
        candidates: set[str] = set()
        for pair in _pairs(word):
            candidates.update(self._by_pair.get(pair, ()))
        matcher = difflib.SequenceMatcher(None, "", word)
        best: tuple[float, bool, int, str] | None = None
        for candidate in candidates:
            matcher.set_seq1(candidate)
            # The cheap upper bounds first, as `difflib.get_close_matches` does.
            if matcher.real_quick_ratio() < _CUTOFF or matcher.quick_ratio() < _CUTOFF:
                continue
            ratio = matcher.ratio()
            if ratio < _CUTOFF:
                continue
            # The word last, so that the choice does not depend on set order.
            key = (-ratio, candidate[0] != word[0], -self._entries[candidate], candidate)
            if best is None or key < best:
                best = key
        return None if best is None else best[3]
