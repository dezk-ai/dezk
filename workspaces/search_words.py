"""The one word match of the member's conversation search and of the agent's history search (ADR 0204,
proposed amendment of 2026-12-28).

A text matches when it holds every word of the search, in any order, without regard to case or accents.
Text in double quotes is found as written together. A word of one letter only narrows: it must start a
word of the text, and it is not marked in the snippet. A word of two letters must also start a word of the text,
and stays in the search.
This is a pure function of the search and the text. It keeps no index and no copy of a text.
"""
import bisect
import re
import unicodedata
from collections import Counter
from typing import NamedTuple

# Letters that Unicode does not split into a base letter and an accent, and the typed apostrophe.
_LETTERS = str.maketrans({'ł': 'l', 'đ': 'd', 'ø': 'o', 'ħ': 'h', 'ŧ': 't', 'ı': 'i', 'æ': 'ae', 'œ': 'oe', '’': "'"})
_QUOTES = str.maketrans(dict.fromkeys('“”„‟«»', '"'))
_TERM = re.compile(r'"([^"]*)"|([^\s"]+)')
_LEADING = "([{'\u2018"
_ENDING = ",.;:!?…)]}'"
_WORD_START = r'(?<![^\W_])'
SHORT = 3
# Words this close together show in one snippet of either search.
NEAR = 180
# The points of the weakest word, by where it stands: inside a word, at the start of one, or as a whole word.
_PLACE = (1, 3, 4)
BEST = _PLACE[2] + 2


class _Fold(dict):
    """Each character without its case and accents; it can give no character or more than one."""

    KEPT = 65_536

    def __missing__(self, code):
        plain = unicodedata.normalize('NFD', chr(code).casefold())
        bare = ''.join(character for character in plain if not '\u0300' <= character <= '\u036f')
        # Only an accent splits a character: a Hangul syllable stays whole.
        value = (bare if bare != plain else chr(code).casefold()).translate(_LETTERS)
        if len(self) < self.KEPT:
            self[code] = value
        return value


_FOLD = _Fold()


def fold(text):
    return text.casefold() if text.isascii() else text.translate(_FOLD)


class Match(NamedTuple):
    """Where one text holds the words: ``spans`` are (begin, end, word) places in the folded text, in order."""
    text: str
    spans: list
    run: tuple
    found: tuple
    complete: bool
    points: int

    def snippet(self, before, size):
        """At most ``size`` characters of the text around the closest words, with an ellipsis where it is cut, the
        [offset, length] of each word in it, and the offset of its first character in the text. No more than
        ``before`` characters come before the first of those words, so a page that shows a few lines shows it."""
        place = _places(self.text)
        begin = place(self.run[0], False)
        low = max(0, begin - before)
        high = min(len(self.text), low + size)
        lead = '…' if low else ''
        shown = lead + self.text[low:high] + ('…' if high < len(self.text) else '')
        marks = []
        for first, last, _ in self.spans:
            first, last = max(low, place(first, False)), min(high, place(last, True))
            if first >= last:
                continue
            if marks and first <= marks[-1][1]:
                marks[-1][1] = max(marks[-1][1], last)
            else:
                marks.append([first, last])
        return shown, [[first - low + len(lead), last - first] for first, last in marks], low


def _places(text):
    """The function from a place in the folded text to the place of its character in ``text``."""
    if text.isascii():
        return lambda position, ending: position
    starts, total = [], 0
    for character in text:
        starts.append(total)
        total += len(_FOLD[ord(character)])
    starts.append(total)

    def place(position, ending):
        # The last of the characters that start here: the ones before it are accents of the letter before.
        index = bisect.bisect_right(starts, position) - 1
        # A match can end inside a character that folds to two (ß to ss).
        return index + 1 if ending and starts[index] < position else index
    return place


def _closest(spans):
    """(begin, end, words) of the places at most NEAR apart that hold the most different words, then the shortest."""
    best, inside, left = None, Counter(), 0
    for begin, end, word in spans:
        inside[word] += 1
        while (spans[left][0] < begin and end - spans[left][0] > NEAR) or inside[spans[left][2]] > 1:
            removed = spans[left][2]
            inside[removed] -= 1
            if not inside[removed]:
                del inside[removed]
            left += 1
        words = len(inside)
        rank = (-words, end - spans[left][0])
        if best is None or rank < best[0]:
            best = rank, (spans[left][0], end, words)
    return best[1]


class SearchWords:
    """The words of one search, ready to match many texts."""

    def __init__(self, query):
        words, short = {}, {}
        for phrase, word in _TERM.findall(query.translate(_QUOTES)):
            key = ' '.join(fold(phrase).split()) or fold(word).lstrip(_LEADING).rstrip(_ENDING)
            if not any(character.isalnum() for character in key):
                continue
            # A script with no letter case, such as Chinese or Arabic, has whole words of one or two letters.
            brief = not phrase and len(key) < SHORT and all(unicodedata.category(letter) != 'Lo' for letter in key)
            # Only single-letter words merely narrow; 2-character tokens (AI, Q3, HR) keep the word-start check
            # without being dropped from highlighting, centering, or the some-words fallback.
            (short if brief and len(key) == 1 else words)[key] = brief
        if not words:
            # Only short words, or only signs: then they are the search.
            words, short = short or {' '.join(fold(query).split()) or query: False}, {}
        self.words = [self._term(key, brief) for key, brief in words.items()]
        self.short = [self._term(key, brief) for key, brief in short.items()]
        # The words count as written together with room for a comma between them.
        self.together = sum(len(key) + 2 for key in (*words, *short))

    @staticmethod
    def _term(key, brief):
        parts = key.split()
        # The longest part is a fast check before the pattern.
        return max(parts, key=len), re.compile((_WORD_START if brief else '') + r'\s+'.join(map(re.escape, parts)))

    def match(self, text, *, every=True):
        """The Match of this text, or None. With ``every`` False a text with only some of the words matches too, and
        its Match is not ``complete``; a short word alone never matches."""
        folded, found, spans = fold(text), [], []
        for index, (probe, pattern) in enumerate(self.words):
            hits = [(*hit.span(), index) for hit in pattern.finditer(folded)] if probe in folded else ()
            if hits:
                found.append(index)
                spans.extend(hits)
            elif every:
                return None
        complete = len(found) == len(self.words) and all(
            probe in folded and pattern.search(folded) for probe, pattern in self.short)
        if not found or every and not complete:
            return None
        spans.sort()
        run = _closest(spans)
        places = dict.fromkeys(found, 0)
        for begin, end, index in spans:
            if not begin or not (folded[begin - 1].isalnum() and folded[begin].isalnum()):
                whole = end == len(folded) or not (folded[end].isalnum() and folded[end - 1].isalnum())
                places[index] = max(places[index], 2 if whole else 1)
        near = 0 if run[2] < len(found) else 1 if run[1] - run[0] > self.together else 2
        return Match(text, spans, run, tuple(found), complete, _PLACE[min(places.values())] + near)
