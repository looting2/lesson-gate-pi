"""Checks that keep sourced passages and questions honest. Pure functions, no web or database code."""
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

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


# Page numbers, illustration captions and footnote marks that public-domain pages put inside the text
MARKER_RE = re.compile(r"\[(?:pg\.?|page|p\.|illustration|footnote|sidenote|transcriber)[^\]]*\]|\[\d+\]|\{\d+\}", re.I)


def plain_words(text: str) -> list:
    """words() of a story as printed: without page/illustration/footnote marks, with hyphenated old spellings
    and words split across a line joined up ("to-day" and "today" are the same word here)."""
    text = MARKER_RE.sub(" ", text or "")
    text = re.sub(r"(?<=\w)-[ \t]*\r?\n\s*(?=\w)", "", text)
    text = re.sub(r"(?<=[A-Za-z])[-\u2010\u2011](?=[A-Za-z])", "", text)
    return words(text)


def copied_from(passage: str, source: str, title: str = "", min_words: int = 20) -> bool:
    """True if the passage is word for word a stretch of the source (ignoring case, punctuation, spacing,
    page/illustration/footnote marks and hyphenation; a title line on top of the passage is allowed)."""
    lines = (passage or "").strip().splitlines()
    if title and lines and words(lines[0]) == words(title):
        passage = "\n".join(lines[1:])
    p = plain_words(passage)
    if len(p) < min_words:
        return False
    return f" {' '.join(p)} " in f" {' '.join(plain_words(source))} "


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


class _PageReader(HTMLParser):
    """The words of a web page in order, and where its pictures sit among them."""

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base, self.words, self.pictures, self.skip = base_url, [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag == "img":
            a = dict(attrs)
            sizes = [a.get("width"), a.get("height")]
            small = any(s and str(s).isdigit() and int(s) < 100 for s in sizes)  # icons, buttons
            if a.get("src") and not small:
                self.pictures.append((len(self.words), urljoin(self.base, a["src"])))

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.words.extend(plain_words(data))


def story_pictures(html: str, page_url: str, passage: str, before: int = 150) -> list:
    """Addresses of the pictures printed with this story on its page: the nearest one just before the story's
    first words first, then those inside the story. [] when the story or a picture can't be found."""
    reader = _PageReader(page_url)
    try:
        reader.feed(html or "")
    except Exception:  # noqa: BLE001 - a broken page means no picture, nothing worse
        return []
    story = plain_words(passage)
    if len(story) < 8:
        return []
    opening, page = story[:8], reader.words
    start = next((i for i in range(len(page) - 7) if page[i:i + 8] == opening), None)
    if start is None:
        return []
    end = start + len(story)
    ahead = sorted((p for p in reader.pictures if start - before <= p[0] <= start), key=lambda p: start - p[0])
    inside = [p for p in reader.pictures if start < p[0] <= end]
    return list(dict.fromkeys(url for _, url in ahead + inside))
