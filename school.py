"""Class newsletters (Smore): reading the page the teacher shares. Pure functions, no web or database code.

A Smore newsletter link (app.smore.com/n/<id>, secure.smore.com/..., smore.com/...) serves the whole newsletter as
plain HTML, so the Pi reads it without a browser. newsletter_page() turns that HTML into readable text with line
breaks, the page title, and the addresses of the pictures the teacher uploaded (flyers often carry dates).
"""
import re
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

SMORE_HOST = "smore.com"
PICTURE_HOST = "cdn.smore.com"
MAX_PICTURES = 6
BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article",
              "header", "footer", "table", "blockquote"}
SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}
# Smore's own page furniture (icon font names and buttons), not the teacher's words
CHROME_WORDS = {"share", "share share", "accessibility_new accessibility", "accessibility_new", "accessibility",
                "zoom_out_map", "zoom_out_map show in original size", "show in original size", "insert_drive_file",
                "remove_red_eye", "download", "pdf"}


EMAIL_RE = re.compile(r"[\w.+-]+\s*(@|\[at\]|\(at\))\s*[\w-]+(\.[\w-]+)+")
PHONE_RE = re.compile(r"(\+?1[\s.-]?)?\(?\b\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}\b|\b\d{10}\b|\b\d{3}-\d{4}\b")


def is_smore_link(url: str) -> bool:
    """A https link on smore.com or one of its subdomains (app., secure., www.)."""
    try:
        parts = urlparse(url.strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host == SMORE_HOST or host.endswith("." + SMORE_HOST)) and not parts.username


def is_picture_link(url: str) -> bool:
    """A picture a teacher uploaded to Smore (cdn.smore.com/u/...): not Smore's logo or page backgrounds."""
    parts = urlparse(url)
    return parts.scheme == "https" and parts.hostname == PICTURE_HOST and parts.path.startswith("/u/")


class _Reader(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.skip, self.parts, self.pictures, self.title = base, 0, [], [], ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag == "meta" and a.get("property") == "og:title" and a.get("content"):
            self.title = a["content"].strip()
        elif tag == "img":
            src = urljoin(self.base, a.get("src") or a.get("data-src") or "")
            if is_picture_link(src) and src not in self.pictures:
                self.pictures.append(src)
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_title and not self.title:
            self.title = data.strip()
        if not self.skip and not self.in_title:
            self.parts.append(data)


def newsletter_page(html: str, url: str) -> dict:
    """{'title', 'text', 'pictures'} from a newsletter page's HTML."""
    reader = _Reader(url)
    reader.feed(html)
    lines = []
    for line in "".join(reader.parts).splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if re.search(r"is using Smore to create", line, re.I):
            break  # Smore's own footer from here on
        line = EMAIL_RE.sub("[email]", PHONE_RE.sub("[phone]", line))
        if line and line.lower() not in CHROME_WORDS and not re.fullmatch(r"[\d.]+ (KB|MB)|remove_red_eye \d+", line):
            if not lines or lines[-1] != line:
                lines.append(line)
    title = re.sub(r"\s*\|\s*Smore.*$", "", reader.title).strip()
    return {"title": title[:120], "text": "\n".join(lines), "pictures": reader.pictures[:MAX_PICTURES]}


def checked_date(value, today: date, back: int = 31, ahead: int = 270):
    """An ISO date from Claude, if it's real and plausibly about this school year ('' otherwise)."""
    try:
        day = date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return ""
    return day.isoformat() if today - timedelta(days=back) <= day <= today + timedelta(days=ahead) else ""


def days_until(day: str, today: date) -> int:
    return (date.fromisoformat(day) - today).days


def when_words(day: str, today: date) -> str:
    """How a child reads the distance to a date: 'Today!', 'Tomorrow', 'in 3 days', 'Friday'."""
    n = days_until(day, today)
    if n == 0:
        return "Today!"
    if n == 1:
        return "Tomorrow"
    if n < 7:
        return date.fromisoformat(day).strftime("%A")
    return f"in {n} days"
