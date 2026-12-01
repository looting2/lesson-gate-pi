"""Family Hub client: talks to the family's central scheduler (Family Hub's JSON API) and checks what comes back.

No FastAPI here: app.py decides when to call (hub_sync) and what to show. Everything the hub sends is treated as
untrusted: checked for type, length and date format before Lesson Gate keeps it, and only ever shown through
templates that escape it.

The key (HUB_KEY) goes only in the Authorization: Bearer header, to HUB_URL's host. Redirects are refused (one could
carry the key to another host), no proxy is used, and the key never appears in an error message.

Tests swap `transport` for a stand-in, so they never touch the network.
"""
import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

TIMEOUT = 10             # seconds per request
DEADLINE = 20            # seconds for a whole answer: a hub that sends a trickle can't hold a sync up for long
MAX_BYTES = 2_000_000    # a bigger answer is refused
MAX_ID = 2 ** 62         # a hub id bigger than this (or below 1) isn't one: it wouldn't fit the local copy
DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]  # Family Hub's repeat days, Monday first (like date.weekday())
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")  # a person on the hub: "tyler", "mom", "big-sis"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}(T([01]\d|2[0-3]):[0-5]\d)?$")
STATUSES = ("confirmed", "pending", "rejected")


class HubError(Exception):
    """Something went wrong talking to Family Hub. str() is a short message for the parent (never the key).
    status: the hub's HTTP answer (0: none). unreachable: no answer at all (down, wrong address, network)."""

    def __init__(self, message: str, status: int = 0, unreachable: bool = False):
        super().__init__(message)
        self.status = status
        self.unreachable = unreachable


# --------------------------------------------------------------------------
# Settings from .env
# --------------------------------------------------------------------------
def base_url(value: str) -> str:
    """HUB_URL, checked: http or https, a host, no user name or password in it, no query. Trailing / removed."""
    value = (value or "").strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port  # raises on a port that isn't a number
    except ValueError:
        raise HubError("HUB_URL isn't a web address. Use one like http://192.168.1.20:8089")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HubError("HUB_URL must start with http:// or https:// and name the hub, like http://192.168.1.20:8089")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise HubError("HUB_URL must not have a user name or password in it. The key goes in HUB_KEY.")
    if parts.query or parts.fragment or port == 0:
        raise HubError("HUB_URL should be just the hub's address, like http://192.168.1.20:8089")
    return value


def valid_person(slug) -> bool:
    return isinstance(slug, str) and bool(SLUG.match(slug))


# --------------------------------------------------------------------------
# Requests
# --------------------------------------------------------------------------
class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the request would go somewhere else with the key. urllib then raises HTTPError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# No proxy either: the key goes straight to the hub on the home network, and nowhere else.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects)


TOO_SLOW = "Family Hub is taking too long to answer. Is it running, and is HUB_URL right?"


def _read_capped(response, deadline: float, limit: int = MAX_BYTES, refuse: bool = True) -> bytes:
    """The answer, a piece at a time, so a hub that sends a trickle is given up on at the deadline. More than
    `limit` bytes is refused (refuse=False: cut off there, for an error message where only the start matters)."""
    parts, size = [], 0
    # read1: whatever one socket read brings. A plain read() on a real answer waits for the whole piece, so a hub
    # sending a byte a second would never be checked against the deadline.
    read = getattr(response, "read1", None) or response.read
    sock = _socket_of(response)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise HubError(TOO_SLOW, unreachable=True)
        if sock is not None:  # one stalled read can't run past the deadline either
            try:
                sock.settimeout(min(sock.gettimeout() or left, left))
            except OSError:
                pass
        try:
            chunk = read(min(65_536, limit + 1 - size))
        except socket.timeout:
            if time.monotonic() >= deadline - 0.05:  # the deadline, not the hub going quiet for TIMEOUT
                raise HubError(TOO_SLOW, unreachable=True) from None
            raise
        if not chunk:
            missing = getattr(response, "length", None)  # read1 doesn't notice an answer cut short; read() would
            if isinstance(missing, int) and missing > 0:
                raise http.client.IncompleteRead(b"".join(parts), missing)
            break
        parts.append(chunk)
        size += len(chunk)
        if size > limit:
            if refuse:
                raise HubError("Family Hub sent more than Lesson Gate reads at once.")
            break
    return b"".join(parts)[:limit]


def _socket_of(response):
    """The socket under a real answer (http.client.HTTPResponse, or the HTTPError around one), else None."""
    obj = response
    for _ in range(4):
        raw = getattr(obj, "raw", None)
        sock = getattr(raw, "_sock", None) if raw is not None else None
        if sock is not None and hasattr(sock, "settimeout"):
            return sock
        obj = getattr(obj, "fp", None)
        if obj is None:
            return None
    return None


def transport(method: str, url: str, headers: dict, body, timeout: float) -> tuple:
    """Send one request and return (status, raw body), within DEADLINE seconds in all. The tests replace this."""
    deadline = time.monotonic() + DEADLINE
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _opener.open(request, timeout=timeout) as response:
            return response.status, _read_capped(response, deadline)
    except urllib.error.HTTPError as exc:
        try:
            raw = _read_capped(exc, deadline, 20_000, refuse=False)
        except HubError:
            raise
        except Exception:  # noqa: BLE001 - only the status matters then
            raw = b""
        finally:
            exc.close()
        return exc.code, raw
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        # HTTPException: an answer cut off part-way (IncompleteRead), a garbled status line, and the like
        raise HubError("Can't reach Family Hub. Is it running, and is HUB_URL right?", unreachable=True) from exc


PERSON_PATHS = ("/api/screen-rules", "/api/status/")  # a 404 from these means the person, not the address


def call(base: str, key: str, method: str, path: str, *, query: dict = None, body=None):
    """One JSON request to the hub. Returns the decoded JSON; raises HubError with a message for the parent."""
    url = base + path + ("?" + urllib.parse.urlencode(query) if query else "")
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "LessonGate"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    status, raw = transport(method, url, headers, data, TIMEOUT)
    if len(raw or b"") > MAX_BYTES:
        raise HubError("Family Hub sent more than Lesson Gate reads at once.")
    if 300 <= status < 400:
        raise HubError("Family Hub answered with a redirect, so nothing was sent. Set HUB_URL to the hub's exact "
                       "address (http or https, as the hub uses).", status)
    if status == 401 or status == 403:
        raise HubError("Family Hub didn't accept the key. Check it's the lessongate key from the hub's API keys.", status)
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError, RecursionError):  # RecursionError: JSON nested thousands deep
        payload = None
        if status < 400:
            raise HubError("Family Hub sent an answer Lesson Gate can't read. Is HUB_URL the hub's address?", status)
    if status >= 400:
        said = payload.get("error") if isinstance(payload, dict) else None
        said = _scrub(said if isinstance(said, str) else "", key)
        if status == 404 and path.startswith(PERSON_PATHS):
            raise HubError("Family Hub doesn't know that person. Choose him again on the Family Hub page.", status)
        if status == 404:
            raise HubError("Family Hub doesn't have that page. Check HUB_URL is the hub's address.", status)
        raise HubError(f"Family Hub said: {said}" if said else f"Family Hub had a problem (error {status}).", status)
    return payload


def _scrub(text: str, key: str) -> str:
    """A message from the hub, made safe to show: one short line, never the key. The key comes out first, while
    it is still whole: cut to 200 characters first, a key near the end would leave its start behind."""
    text = str(text)
    if key:
        text = text.replace(key, "…")
    return " ".join(text.split())[:200]


# --------------------------------------------------------------------------
# What comes back, checked
# --------------------------------------------------------------------------
def _text(value, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def clean_people(raw) -> list:
    """GET /api/people: [{slug, name, role}], only well-formed people, at most 50."""
    if not isinstance(raw, list):
        raise HubError("Family Hub's list of people didn't look right.")
    people, seen = [], set()
    for p in raw[:50]:
        if not isinstance(p, dict) or not valid_person(p.get("slug")) or p["slug"] in seen:
            continue
        seen.add(p["slug"])
        role = "adult" if p.get("role") == "adult" else "child"
        people.append({"slug": p["slug"], "name": _text(p.get("name"), 60) or p["slug"], "role": role})
    return people


def clean_screen_rules(raw, day: str) -> dict:
    """GET /api/screen-rules: {date, no_rewards, reasons}. Must be about the day asked."""
    if not isinstance(raw, dict) or raw.get("date") != day or not isinstance(raw.get("no_rewards"), bool):
        raise HubError("Family Hub's screen rules didn't look right.")
    reasons = raw.get("reasons") if isinstance(raw.get("reasons"), list) else []
    reasons = [t for t in (_text(r, 120) for r in reasons[:10]) if t]
    return {"date": day, "no_rewards": raw["no_rewards"], "reasons": reasons}


def _day_ok(value) -> bool:
    if not isinstance(value, str) or not _DAY.match(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _moment_ok(value) -> bool:
    return isinstance(value, str) and bool(_MOMENT.match(value)) and _day_ok(value[:10])


def clean_event(raw):
    """One event from GET /api/changes, checked, or None when it isn't usable. Notes are kept for the parent's
    pages only: the child's pages never show them."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), int) or isinstance(raw.get("id"), bool) or \
            not 1 <= raw["id"] <= MAX_ID:
        return None
    start, end = raw.get("start"), raw.get("end") or raw.get("start")
    if not _moment_ok(start) or not _moment_ok(end) or end[:10] < start[:10]:
        return None
    repeat = raw.get("repeat_days") or ""
    if not isinstance(repeat, str) or any(d not in DAYS for d in repeat.split(",") if d) or \
            (repeat and not all(repeat.split(","))):
        return None
    until = raw.get("repeat_until")
    if until is not None and not _day_ok(until):
        return None
    people = raw.get("people") if isinstance(raw.get("people"), list) else []
    status = raw.get("status") if raw.get("status") in STATUSES else "pending"
    deleted = raw.get("deleted_at")
    return {
        "id": raw["id"], "uid": _text(raw.get("uid"), 200), "title": _text(raw.get("title"), 120) or "(no title)",
        "location": _text(raw.get("location"), 200), "notes": (raw.get("notes") or "")[:4000]
        if isinstance(raw.get("notes"), str) else "",
        "start": start, "end": end, "all_day": bool(raw.get("all_day")) if "T" not in start else False,
        "repeat_days": repeat, "repeat_until": until if repeat else None, "status": status,
        "source": _text(raw.get("source"), 60), "source_ref": _text(raw.get("source_ref"), 120),
        "people": sorted({p for p in people[:20] if valid_person(p)}),
        "no_screens": raw.get("no_screens") is True,
        "updated_at": _text(raw.get("updated_at"), 40), "deleted_at": _text(deleted, 40) if deleted else None,
    }


def clean_changes(raw, since: str) -> tuple:
    """GET /api/changes: (next cursor, more?, [checked events]). See clean_changes_counted."""
    return clean_changes_counted(raw, since)[:3]


def clean_changes_counted(raw, since: str) -> tuple:
    """GET /api/changes: (next cursor, more?, [checked events], how many were skipped). An event that doesn't
    check out is skipped (and counted), never retried, so one bad event can't hold the cursor back. A cursor that
    doesn't look like one (or goes backwards) stops paging rather than asking for the same page again."""
    if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
        raise HubError("Family Hub's list of changes didn't look right.")
    cursor = raw.get("cursor")
    if not isinstance(cursor, str) or len(cursor) > 64 or cursor < (since or ""):
        raise HubError("Family Hub's list of changes didn't look right.")
    events = [clean_event(x) for x in raw["events"][:1000]]
    good = [e for e in events if e]
    return cursor, raw.get("more") is True and cursor != (since or ""), good, len(events) - len(good)


# --------------------------------------------------------------------------
# Pure helpers for showing events
# --------------------------------------------------------------------------
def expand(event: dict, first: date, last: date):
    """Each (start, end) of an event between first and last, inclusive: weekly repeats on its days (MO..SU) until
    repeat_until, like Family Hub's own events._expand. Times stay as the event has them ("2026-12-04T15:30")."""
    s0 = date.fromisoformat(event["start"][:10])
    end_value = event.get("end") or event["start"]
    if not event.get("repeat_days"):
        if s0 <= last and date.fromisoformat(end_value[:10]) >= first:
            yield event["start"], end_value
        return
    wanted = {DAYS.index(d) for d in event["repeat_days"].split(",") if d in DAYS}
    until = date.fromisoformat(event["repeat_until"]) if event.get("repeat_until") else last
    d = max(first, s0)
    stop = min(last, until)
    while d <= stop:
        if d.weekday() in wanted:
            ds = d.isoformat()
            yield ds + event["start"][10:], ds + end_value[10:]
        d += timedelta(days=1)


def title_key(title: str) -> str:
    """A title as Family Hub compares them: lowercase, letters and digits only ("Pajama Day!" -> "pajamaday")."""
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())


def same_event(title: str, day: str) -> tuple:
    """What makes two events the same one, as Family Hub's find_duplicate sees it: the day and the title_key.
    Two events match when their same_event(...) values are equal."""
    return (str(day or "")[:10], title_key(title))
