"""Text rules for what a person reads (pure, no imports from the app): chat and Work titles made from a first message.
Page marks (¶) in source titles and snippets are cleaned in the browser only (web/src/lib/mdfix.ts), never on the server.

`plain_title` mirrors `plainLine` and `plainTitle` in web/src/lib/mdfix.ts: the same expressions, so a title reads the same on the
server and in the browser. Only the marks a title would show as raw symbols are removed; names such as C#, #123, my_file_name and
2 * 3 stay. Saved titles are never changed by these functions: they only make the text a person sees.
"""
from __future__ import annotations

import re
import unicodedata

_HEAD = re.compile(r"^#{1,6}\s+", re.M)
_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\s]+\)")
_OPEN_BEFORE = "([\"'"
_CLOSE_AFTER = ").,;:!?]\"'"
# Scripts written without spaces between words: a letter there is a word boundary (same ranges as web/src/lib/mdfix.ts).
BOUNDARY_RANGES = [
    (0x1000, 0x109F), (0x0E00, 0x0EFF), (0x1780, 0x17FF), (0x3040, 0x30FF), (0x31F0, 0x31FF), (0xFF66, 0xFF9D),
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x2FFFF),
]
_ATOM_NUMBER = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_ATOM_LETTER = re.compile(r"^[A-Za-zͰ-Ͽ]$")


def is_boundary_char(c: str) -> bool:
    cp = ord(c) if c else 0
    return any(lo <= cp <= hi for lo, hi in BOUNDARY_RANGES)


def _wordy(c: str) -> bool:
    return c != "" and unicodedata.category(c)[0] in "LN" and not is_boundary_char(c)


def _is_ws(c: str) -> bool:
    return c != "" and c.isspace()


def _blank(c: str) -> bool:
    return c == "" or c.isspace()


def _is_punct(c: str) -> bool:
    return c != "" and unicodedata.category(c)[0] in "PS"


def _is_digit(c: str) -> bool:
    return c != "" and c in "0123456789"


def is_atom(w: str) -> bool:
    """A whole neighbouring word that is only a number (decimals count) or a single ASCII or Greek letter."""
    return bool(_ATOM_NUMBER.match(w) or _ATOM_LETTER.match(w))


def _word_before(n: str, s: int) -> str:
    k = s
    while k > 0:
        c = n[k - 1]
        if _wordy(c):
            k -= 1
            continue
        if c == "." and k >= 2 and _is_digit(n[k - 2]) and _is_digit(n[k] if k < len(n) else ""):
            k -= 1
            continue
        break
    return n[k:s]


def _word_after(n: str, e: int) -> str:
    k = e
    while k < len(n):
        c = n[k]
        if _wordy(c):
            k += 1
            continue
        if c == "." and k > e and _is_digit(n[k - 1]) and _is_digit(n[k + 1] if k + 1 < len(n) else ""):
            k += 1
            continue
        break
    return n[e:k]


def scan_stars(n: str) -> tuple[list[tuple[int, int]], list[tuple[int, int, int]]]:
    """THE rule for every run of stars (web/src/lib/mdfix.ts scanStars, the same steps). Returns (hide, pairs): hide lists the
    (start, end) of inside runs that do not pair; pairs lists (open start, close start, length)."""
    runs: list[tuple[int, int, int, bool]] = []   # start, end, length, inside
    stack: list[int] = []                          # runs that could open and are not closed yet
    pairs: list[tuple[int, int, int]] = []
    paired: set[int] = set()
    i, n_len = 0, len(n)
    while i < n_len:
        if n[i] != "*":
            i += 1
            continue
        j = i
        while j < n_len and n[j] == "*":
            j += 1
        if i > 0 and n[i - 1] == "\\":
            i = j
            continue
        prev = n[i - 1] if i > 0 else ""
        nxt = n[j] if j < n_len else ""
        length = j - i
        inside = _wordy(prev) and _wordy(nxt)
        idx = len(runs)
        runs.append((i, j, length, inside))
        if not (prev == "/" and nxt == "/"):
            closed = False
            for k in range(len(stack) - 1, -1, -1):
                os_, oe, olen, _ = runs[stack[k]]
                if olen != length:
                    continue
                between = n[oe:i]
                if inside:
                    can_close = (between != "" and not any(ch.isspace() for ch in between) and "*" not in between) or not (
                        is_atom(_word_before(n, i)) and is_atom(_word_after(n, j)))
                else:
                    can_close = not _blank(prev) and (length > 1 or _wordy(prev))
                if can_close:
                    pairs.append((os_, i, length))
                    paired.add(stack[k])
                    paired.add(idx)
                    del stack[k]
                    closed = True
                break
            if not closed:
                if inside:
                    if length == 2 and not is_atom(_word_before(n, i)) and not is_atom(_word_after(n, j)):
                        stack.append(idx)
                elif not _blank(nxt) and (_blank(prev) or _is_punct(prev) or is_boundary_char(prev)) and (length > 1 or _wordy(nxt)):
                    stack.append(idx)
        i = j
    hide = [(r[0], r[1]) for k, r in enumerate(runs) if r[3] and k not in paired]
    return hide, pairs


def _strip_under(s: str) -> str:
    """__two words__ -> two words: only when the text between the marks has a space in it (a name such as __init__ is left alone)."""
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        if s.startswith("__", i) and (i == 0 or _is_ws(s[i - 1]) or s[i - 1] in _OPEN_BEFORE) and i + 2 < n and not _is_ws(s[i + 2]) and s[i + 2] not in "_\n":
            j = s.find("__", i + 2)
            if j > 0 and s[j - 1] != "_" and not _is_ws(s[j - 1]) and s[j + 2:j + 3] != "_":
                content, after = s[i + 2:j], s[j + 2:j + 3]
                if "_" not in content and "\n" not in content and any(_is_ws(c) for c in content) and (after == "" or _is_ws(after) or after in _CLOSE_AFTER):
                    out.append(content)
                    i = j + 2
                    continue
        out.append(s[i])
        i += 1
    return "".join(out)


def plain_line(s: str) -> str:
    """The text a person reads in a title: the marks of the paired star runs (scan_stars) and __two words__ pairs are removed.
    Mirrors plainLine in web/src/lib/mdfix.ts."""
    t = _HEAD.sub("", s)
    drop = [False] * len(t)
    for a, b, length in scan_stars(t)[1]:
        for k in range(length):
            drop[a + k] = True
            drop[b + k] = True
    t = "".join(ch for ch, d in zip(t, drop) if not d)
    return _strip_under(t)


def plain_title(s: str) -> str:
    """A title as a person reads it: Markdown marks and code ticks removed, links shown as their text. A title that would
    be empty keeps its original text."""
    raw = s or ""
    cleaned = plain_line(_LINK.sub(r"\1", _CODE.sub(r"\1", raw))).strip()   # the same order as plainTitle: code ticks, then links
    return cleaned or raw


def auto_title(text: str, words: int | None, limit: int, fallback: str = "") -> str:
    """A title made from the first message: its Markdown marks are removed first (so a cut never leaves a half bold run), then
    the first `words` words, cut to `limit` characters. Titles a person types are not made here."""
    head = " ".join(plain_title((text or "")[:400]).split())
    parts = head.split()
    if words is not None:
        parts = parts[:words]
    return (" ".join(parts)[:limit]) or fallback
