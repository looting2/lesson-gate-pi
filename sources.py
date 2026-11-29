"""Checks that keep sourced passages and questions honest. Pure functions, no web or database code."""
import re
import unicodedata
from urllib.parse import urlparse

MIN_QUOTE_WORDS = 3
MAX_COPIED_WORDS = 20  # a passage "in Claude's words" may not copy this many words in a row


def words(text: str) -> list:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace("’", "'").replace("‘", "'")
    return re.findall(r"[a-z0-9']+", text)


def contains(needle: str, haystack: str, min_words: int = MIN_QUOTE_WORDS) -> bool:
    """True if needle appears in haystack, ignoring case, punctuation, spacing and formatting."""
    n = words(needle)
    if len(n) < min_words:
        return False
    return f" {' '.join(n)} " in f" {' '.join(words(haystack))} "


def copies_too_much(passage: str, source: str, run: int = MAX_COPIED_WORDS) -> bool:
    """True if the passage repeats `run` or more consecutive words from the source."""
    p, s = words(passage), words(source)
    if len(p) < run or len(s) < run:
        return False
    grams = {tuple(s[i:i + run]) for i in range(len(s) - run + 1)}
    return any(tuple(p[i:i + run]) in grams for i in range(len(p) - run + 1))


def host_allowed(url: str, domains) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return bool(host) and any(host == d or host.endswith("." + d) for d in domains)
