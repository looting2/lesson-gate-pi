"""Lesson Gate: a parent-managed learning gate for a Raspberry Pi kiosk.

Application logic lives here; presentation lives in templates/ and static/.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import random
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

import questions as qlib
import sources
import measurement_bank
import visuals
from scripts import virtual_keyboard

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

KINDS = ("math", "typing", "spelling", "reading", "science", "measurement")
PASSAGE_KINDS = ("reading", "science")  # rounds built around a passage or Learn card
NEW_SUBJECTS = {  # off until a parent switches them on; days are Python weekdays (Mon=0)
    "reading": ("Reading", "024"),
    "science": ("Science", "13"),
    "measurement": ("Time & Measurement", "0123456"),
}
EVERY_DAY = "0123456"
DEFAULT_YOUTUBE_URL = "https://families.youtube.com/"
WEAK_SECRETS = {"", "change-this", "replace-with-long-random-value"}
DEFAULT_MISSIONS = {
    "math": ("Math", "38 + 25 = ?", "63", "Add the ones first, then the tens."),
    "typing": (
        "Typing",
        "The little green frog jumped over the rock.",
        "The little green frog jumped over the rock.",
        "Go slowly and check each word.",
    ),
    "spelling": ("Spelling", "A place where you learn", "school", "Sound it out one part at a time."),
}
MAX_IMAGE_BYTES = 5_000_000


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------
def data_dir() -> Path:
    path = Path(os.getenv("LESSON_GATE_DATA", ROOT / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def today() -> str:
    return date.today().isoformat()


_ready_paths = set()


def open_db() -> sqlite3.Connection:
    path = data_dir() / "lesson_gate.db"
    c = sqlite3.connect(path, timeout=10)
    c.row_factory = sqlite3.Row
    if str(path) not in _ready_paths:
        init_schema(c)
        _ready_paths.add(str(path))
    return c


@contextmanager
def database():
    c = open_db()
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_schema(c: sqlite3.Connection) -> None:
    """Idempotent schema creation and migration. Never drops existing data."""
    c.executescript(
        """
        create table if not exists settings(key text primary key, value text);
        create table if not exists missions(
            id integer primary key, day text, kind text, title text,
            status text default 'pending', score real default 0);
        create table if not exists activity(id integer primary key, message text, created_at text);
        create table if not exists ai_drafts(
            id integer primary key, subject text, topic text, content text,
            status text default 'draft', created_at text);
        create table if not exists games(
            id integer primary key, name text not null, app_id text not null unique,
            enabled integer default 1, sort_order integer default 0);
        create table if not exists websites(
            id integer primary key, name text not null, url text not null,
            enabled integer default 1, sort_order integer default 0);
        create table if not exists questions(
            id integer primary key, subject text not null, qtype text not null, prompt text not null,
            payload text not null, hint text default '', explanation text default '',
            status text default 'draft', source text default 'parent', batch_id integer,
            last_used_day text, created_at text);
        create table if not exists passages(
            id integer primary key, subject text not null, title text, body text not null,
            kind text not null, source_title text default '', source_url text default '',
            status text default 'draft', batch_id integer, last_used_day text, created_at text);
        create table if not exists api_usage(
            id integer primary key, ts text, month text, feature text, model text,
            input_tokens integer, output_tokens integer, cache_read integer, cache_write integer,
            web_searches integer, cost real);
        create table if not exists answer_log(
            id integer primary key, question_id integer, subject text, day text, result text, ts text);
        create table if not exists manager_messages(
            id integer primary key, subject text, conversation integer, role text, content text,
            display text, created_at text);
        create table if not exists manager_suggestions(
            id integer primary key, subject text, kind text, question_ids text, reason text,
            status text default 'pending', created_at text);
        create table if not exists question_stats(
            question_id integer primary key, box integer default 0, due_day text,
            seen integer default 0, right_first integer default 0, misses integer default 0,
            last_result text, last_day text);
        create table if not exists reward_sessions(
            id integer primary key, day text, service text, label text, pause_key text default '',
            started_ts real, last_seen real, seconds real default 0, warned integer default 0,
            ended_at text, end_reason text);
        create table if not exists rounds(
            mission_id integer primary key, question_ids text not null, position integer default 0,
            results text default '[]', misses integer default 0);
        create table if not exists mission_config(
            kind text primary key, title text, active integer default 1,
            required integer default 1, prompt text, answer text,
            hint text default '', explanation text default '', sort_order integer default 0);
        """
    )
    add_column(c, "questions", "list_tag", "text")
    add_column(c, "questions", "image", "text default ''")  # a picture the parent uploaded (data/question-images)
    add_column(c, "games", "pause_key", "text default ''")
    add_column(c, "questions", "passage_id", "integer")
    add_column(c, "questions", "evidence", "text default ''")
    add_column(c, "questions", "source_url", "text default ''")
    add_column(c, "rounds", "passage_id", "integer")
    add_column(c, "websites", "scope", "text default 'domain'")
    add_column(c, "reward_sessions", "app_id", "text default ''")
    add_column(c, "reward_sessions", "game_asked", "real")   # when the gaming PC was asked to start the game
    add_column(c, "reward_sessions", "game_seen", "real")    # last time the PC said the game was running
    add_column(c, "reward_sessions", "game_gone", "real")    # first check that found it gone after it had run
    add_column(c, "reward_sessions", "gone_checks", "integer default 0")  # checks in a row that found it gone
    # Retire the removed handwriting mission type.
    c.execute("delete from missions where kind='handwriting'")
    legacy = {r["key"]: r["value"] for r in c.execute("select key, value from settings")}
    add_column(c, "mission_config", "days", f"text default '{EVERY_DAY}'")
    add_column(c, "mission_config", "round_size", "integer")  # questions per round; empty: the general setting
    add_column(c, "mission_config", "round_pass", "integer")  # right answers needed; empty: the general setting
    for order, kind in enumerate(KINDS):
        if kind in NEW_SUBJECTS:
            title, days = NEW_SUBJECTS[kind]
            c.execute("insert or ignore into mission_config(kind, title, active, required, prompt, answer, "
                      "sort_order, days) values(?,?,0,1,'','',?,?)", (kind, title, order, days))
            continue
        title, prompt, answer, hint = DEFAULT_MISSIONS[kind]
        # Carry forward a question published before mission_config existed.
        prompt = legacy.get(kind + "_prompt", prompt)
        answer = legacy.get(kind + "_answer", answer)
        if kind == "typing":
            answer = prompt
        c.execute(
            "insert or ignore into mission_config(kind,title,prompt,answer,hint,sort_order) values(?,?,?,?,?,?)",
            (kind, title, prompt, answer, hint, order),
        )
    defaults = {
        "child_name": os.getenv("CHILD_NAME", "Buddy"),
        "typing_accuracy": "90",
        "round_size": "5",
        "round_pass": "4",
        "reward_minutes": "45",
    }
    for key, value in defaults.items():
        c.execute("insert or ignore into settings values(?,?)", (key, value))
    seed_question_bank(c)
    c.commit()


def seed_question_bank(c) -> None:
    """One-time carry-over of the older single question per subject, and of old Claude drafts."""
    if not get_setting(c, "bank_seeded_measurement"):  # a ready-made set for Time & Measurement (Common Core 3.MD)
        for raw in measurement_bank.questions():
            try:
                add_question(c, "measurement", raw, "approved", source="seed")
            except ValueError:
                continue
        set_setting(c, "bank_seeded_measurement", "1")
    for kind in KINDS:
        if get_setting(c, "bank_seeded_" + kind) or kind in NEW_SUBJECTS:
            continue
        cfg = c.execute("select * from mission_config where kind=?", (kind,)).fetchone()
        raw = {"prompt": cfg["prompt"], "answer": cfg["answer"], "hint": cfg["hint"], "explanation": cfg["explanation"]}
        for qtype in (("letters",) if kind == "spelling" else ()) + ("entry",):
            try:
                add_question(c, kind, {**raw, "qtype": qtype}, "approved", source="seed")
                break
            except ValueError:
                continue
        set_setting(c, "bank_seeded_" + kind, "1")
    if not get_setting(c, "drafts_migrated"):
        for row in c.execute("select * from ai_drafts where status='draft'").fetchall():
            try:
                d = json.loads(row["content"])
                add_question(c, row["subject"], {"prompt": d["prompt"], "answer": d["answer"],
                                                 "hint": d.get("hint"), "explanation": d.get("explanation")},
                             "draft", source="claude")
            except (ValueError, KeyError):
                continue
        set_setting(c, "drafts_migrated", "1")


def add_column(c, table: str, column: str, decl: str) -> None:
    """Add a column to an existing table if an older database lacks it."""
    if column not in {r["name"] for r in c.execute(f"pragma table_info({table})")}:
        c.execute(f"alter table {table} add column {column} {decl}")


def init_db() -> None:
    """Entry point for update.sh: create or migrate the schema."""
    with database():
        pass


def get_setting(c, key, default=""):
    row = c.execute("select value from settings where key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(c, key, value):
    c.execute("insert or replace into settings values(?,?)", (key, value))


def log(c, message: str) -> None:
    c.execute(
        "insert into activity(message, created_at) values(?,?)",
        (message, datetime.now().isoformat(timespec="seconds")),
    )


# --------------------------------------------------------------------------
# Missions and the daily gate
# --------------------------------------------------------------------------
def weekday() -> str:
    return str(date.fromisoformat(today()).weekday())


def ensure_today(c) -> None:
    """Create today's mission rows for every active mission scheduled today (handles midnight rollover)."""
    for cfg in c.execute("select kind, title from mission_config where active=1 and instr(days, ?) > 0",
                         (weekday(),)).fetchall():
        exists = c.execute("select 1 from missions where day=? and kind=?", (today(), cfg["kind"])).fetchone()
        if not exists:
            c.execute("insert into missions(day,kind,title) values(?,?,?)", (today(), cfg["kind"], cfg["title"]))


def today_missions(c) -> list:
    """Child-safe mission data: never includes answers, hints or explanations."""
    ensure_today(c)
    rows = c.execute(
        """select m.id, m.kind, m.status, m.score, g.title, g.required
           from missions m join mission_config g on g.kind = m.kind
           where m.day=? and g.active=1 and instr(g.days, ?) > 0 order by g.sort_order, m.id""",
        (today(), weekday()),
    )
    return [dict(r) for r in rows]


def gate(c) -> dict:
    missions = today_missions(c)
    required = [m for m in missions if m["required"]]
    complete = bool(required) and all(m["status"] == "complete" for m in required)
    until = get_setting(c, "grounded_until", "")
    locked = get_setting(c, "rewards_locked") == "1" and (not until or today() <= until)
    override = get_setting(c, "override_day") == today()
    night = in_night(c)
    return {
        "missions": missions,
        "night": night,  # bedtime: rewards stay closed and his screen shows the night screen
        "complete": complete,
        "locked": locked,  # Grounded Mode: missions still work, rewards stay closed
        "grounded_until": until if locked else "",
        "rewards_back": rewards_back(until) if locked else "",
        "override": override,
        "unlocked": (not locked) and (not night) and (complete or override),
    }


GROUNDED_DAYS = {"": "Until I turn it off", "1": "Today only", "2": "Today and tomorrow",
                 "3": "3 days", "7": "1 week"}


def rewards_back(until: str) -> str:
    """When rewards return after Grounded Mode, in words an 8-year-old reads: 'tomorrow', 'on Friday'."""
    if not until:
        return ""
    back = date.fromisoformat(until) + timedelta(days=1)
    days = (back - date.fromisoformat(today())).days
    if days <= 1:
        return "tomorrow"
    if days < 7:
        return "on " + back.strftime("%A")
    return "on " + back.strftime("%A, %B ") + str(back.day)


def add_question(c, subject, raw, status, source="parent", batch_id=None, list_tag=None,
                 passage_id=None, evidence="", source_url="") -> int:
    """Validate and store one question. Raises ValueError for unusable input."""
    qtype, payload, prompt, hint, explanation = qlib.normalize(subject, raw)
    cursor = c.execute(
        """insert into questions(subject, qtype, prompt, payload, hint, explanation, status, source,
                                 batch_id, list_tag, passage_id, evidence, source_url, created_at)
           values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (subject, qtype, prompt, json.dumps(payload), hint, explanation, status, source, batch_id, list_tag,
         passage_id, evidence, source_url, datetime.now().isoformat(timespec="seconds")),
    )
    return cursor.lastrowid


def reopen_mission(c, kind: str) -> None:
    """Reset today's mission and its round (used when a parent publishes or reopens)."""
    c.execute(
        "delete from rounds where mission_id in (select id from missions where day=? and kind=?)", (today(), kind))
    c.execute("update missions set status='pending', score=0 where day=? and kind=?", (today(), kind))


def service_on(c, key: str) -> bool:
    """Parent on/off switch for a built-in reward service ('games' or 'youtube')."""
    return get_setting(c, "service_" + key, "1") == "1"


def youtube_destination(c) -> str:
    for candidate in (get_setting(c, "youtube_url"), os.getenv("YOUTUBE_DESTINATION_URL", "")):
        if valid_url(candidate):
            return candidate
    return DEFAULT_YOUTUBE_URL


def valid_url(value: str) -> bool:
    if not value or len(value) > 500:
        return False
    try:
        parsed = urlparse(value)
        parsed.port  # raises ValueError for a malformed port
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.hostname) and not parsed.username


# --------------------------------------------------------------------------
# App, sessions and parent authentication
# --------------------------------------------------------------------------
def load_secret() -> str:
    env = os.getenv("SECRET_KEY", "")
    if env not in WEAK_SECRETS:
        return env
    path = data_dir() / "secret_key"  # generated once, kept out of Git
    if path.exists():
        return path.read_text().strip()
    value = secrets.token_urlsafe(48)
    path.write_text(value)
    path.chmod(0o600)
    return value


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware, secret_key=load_secret(), session_cookie="lesson_gate", max_age=31 * 24 * 3600,
    same_site="lax"
)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")


def asset_version() -> str:
    """A short fingerprint of the static files, added to their URLs (?v=...) so the kiosk browser
    fetches fresh CSS and JavaScript after every update instead of reusing stale cached copies."""
    digest = hashlib.sha256()
    for path in sorted((ROOT / "static").rglob("*")):
        if path.is_file():
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


templates.env.globals["v"] = asset_version()


from fastapi.exception_handlers import http_exception_handler  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402


@app.exception_handler(StarletteHTTPException)
async def friendly_form_errors(request: Request, exc: StarletteHTTPException):
    """A parent's browser form that fails gets the dashboard back with a red message instead of a raw
    error page. Scripts and tests (which don't ask for HTML) still get the normal JSON error."""
    browser_form = request.method == "POST" and "text/html" in request.headers.get("accept", "")
    if browser_form and is_parent(request):
        request.session["flash_error"] = str(exc.detail)
        return RedirectResponse("/parent", status_code=303)
    return await http_exception_handler(request, exc)


SIGN_IN_TTL = {"kiosk": 15 * 60, "normal": 8 * 3600, "remember": 30 * 24 * 3600}  # idle time allowed


def is_parent(request: Request) -> bool:
    """Signed in and not idle too long. Each visit extends the sign-in (sliding expiry)."""
    if not request.session.get("parent"):
        return False
    now = time.time()
    if request.session.get("expires", 0) < now:
        request.session.clear()
        return False
    request.session["expires"] = now + SIGN_IN_TTL.get(request.session.get("ttl"), SIGN_IN_TTL["normal"])
    return True


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


def parent_post(request: Request, csrf: str = Form("", alias="csrf_token")) -> None:
    """Dependency for every state-changing parent route."""
    if not is_parent(request):
        raise HTTPException(403, "Parent login required")
    expected = request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(csrf, expected):  # an empty token never matches
        raise HTTPException(403, "Invalid form token. Reload the page and try again.")


def hash_password(password: str, iterations: int = 240_000) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), iterations).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def password_ok(given: str) -> bool:
    stored = os.getenv("PARENT_PASSWORD_HASH", "")
    if stored:
        try:
            _, iterations, salt, digest = stored.split("$")
            check = hashlib.pbkdf2_hmac("sha256", given.encode(), bytes.fromhex(salt), int(iterations)).hex()
            return hmac.compare_digest(check, digest)
        except ValueError:
            return False
    plain = os.getenv("PARENT_PASSWORD", "change-me-now")
    return hmac.compare_digest(given.encode(), plain.encode())


def pin_ok(given: str) -> bool:
    return hmac.compare_digest(given.encode(), os.getenv("PARENT_PIN", "2468").encode())


def using_default_credentials() -> bool:
    plain_default = not os.getenv("PARENT_PASSWORD_HASH") and os.getenv("PARENT_PASSWORD", "change-me-now") == "change-me-now"
    return plain_default or os.getenv("PARENT_PIN", "2468") == "2468"


_failed_logins = {}  # ip -> (count, locked_until)


def throttled(ip: str) -> bool:
    count, until = _failed_logins.get(ip, (0, 0))
    return count >= 5 and time.time() < until


def record_login(ip: str, success: bool) -> None:
    if success:
        _failed_logins.pop(ip, None)
        return
    count, _ = _failed_logins.get(ip, (0, 0))
    _failed_logins[ip] = (count + 1, time.time() + 60)


def login_page(request: Request, error: str = "", status: int = 200):
    return templates.TemplateResponse(request, "login.html", {"error": error, "on_pi": is_local(request)},
                                      status_code=status)


# --------------------------------------------------------------------------
# Screen time: one shared daily budget, counted from the kiosk guard's heartbeats
# --------------------------------------------------------------------------
HEARTBEAT_CAP = 30      # seconds credited per heartbeat at most (guard sends one every 15 s)
WARN_SECONDS = 300      # spoken warning at 5 minutes left
STEAM_START_GRACE = 30  # seconds to let Steam Link start before treating "not running" as closed
PAUSE_KEYS = {"": "No pause key", "esc": "Esc", "p": "P", "space": "Space", "enter": "Enter", "pause": "Pause"}


def now_ts() -> float:
    return time.time()


def is_local(request: Request) -> bool:
    """True only for requests from the Pi itself (the kiosk browser and the guard)."""
    return bool(request.client) and request.client.host in ("127.0.0.1", "::1")


def budget_seconds(c):
    minutes = int(get_setting(c, "reward_minutes", "45"))
    if minutes <= 0:
        return None  # no limit
    bonus = int(get_setting(c, "bonus_minutes", "0") or 0) if get_setting(c, "bonus_day") == today() else 0
    return (minutes + bonus) * 60


def used_seconds(c) -> float:
    return c.execute("select coalesce(sum(seconds), 0) from reward_sessions where day=?", (today(),)).fetchone()[0]


def remaining_seconds(c):
    budget = budget_seconds(c)
    return None if budget is None else max(0, budget - used_seconds(c))


def time_left(c) -> bool:
    remaining = remaining_seconds(c)
    return remaining is None or remaining > 0


def open_session(c):
    return c.execute("select * from reward_sessions where ended_at is null order by id desc limit 1").fetchone()


def end_session(c, reason: str) -> str:
    """End the open reward session. Returns its Steam game's App ID when it was a game ("" otherwise), so the
    caller can tell the gaming PC once this is saved (cancel_launch_later)."""
    session = open_session(c)
    c.execute("update reward_sessions set ended_at=?, end_reason=? where ended_at is null",
              (datetime.now().isoformat(timespec="seconds"), reason))
    return (session["app_id"] or "") if session and session["service"] == "games" else ""


def start_session(c, service: str, label: str, pause_key: str = "", app_id: str = "") -> str:
    """app_id: the Steam game the gaming PC was just asked to start (its start time is game_asked).
    Returns the game of the session this one replaces, as end_session does."""
    ended = end_session(c, "switched")
    c.execute("insert into reward_sessions(day, service, label, pause_key, started_ts, last_seen, app_id, game_asked) "
              "values(?,?,?,?,?,?,?,?)",
              (today(), service, label, pause_key, now_ts(), now_ts(), app_id, now_ts() if app_id else None))
    return ended


def require_reward_access(c, service: str) -> None:
    if in_night(c):
        raise HTTPException(403, "It's bedtime")
    if not gate(c)["unlocked"]:
        raise HTTPException(403, "Complete all learning missions first")
    if service in ("games", "youtube") and not service_on(c, service):
        raise HTTPException(403, "That is turned off right now")
    if not time_left(c):
        raise HTTPException(403, "Time's up for today")


def steamlink_process_name() -> str:
    """The configured Steam Link program's name (the guard matches it against command lines, so not cut short)."""
    command = shlex.split(os.getenv("STEAMLINK_COMMAND", "steamlink")) or ["steamlink"]
    return os.path.basename(command[0])


def gaming_pc() -> dict:
    """Gaming-PC settings from the parent dashboard, falling back to the older .env values."""
    with database() as c:
        url = get_setting(c, "steam_host_url") or os.getenv("STEAM_HOST_URL", "")
        token = get_setting(c, "steam_host_token") or os.getenv("STEAM_HOST_TOKEN", "")
        flag = get_setting(c, "steam_launch_enabled")
    enabled = flag == "1" if flag in ("0", "1") else os.getenv("ALLOW_STEAM_LAUNCH", "false").lower() == "true"
    return {"url": url.rstrip("/"), "token": token, "enabled": enabled}


def call_gaming_pc(path: str, body: dict, timeout: float) -> dict:
    """POST to the helper on the gaming PC. The token is sent in a header and never leaves the server."""
    pc = gaming_pc()
    if not valid_url(pc["url"]) or not pc["token"]:
        raise ValueError("The gaming PC address or token is not set")
    request = urllib.request.Request(
        pc["url"] + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + pc["token"]})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            try:
                return json.load(response)
            except ValueError:
                return {}
    except http.client.HTTPException as error:  # a cut-off or garbled reply: same as no answer
        raise urllib.error.URLError(error)


def pause_game_on_pc(key: str) -> None:
    """Ask the gaming-PC helper to press the game's pause key. Best effort."""
    if key not in PAUSE_KEYS or not key:
        return
    try:
        call_gaming_pc("/pause", {"key": key}, 5)
    except (ValueError, urllib.error.URLError, OSError):
        pass


def maintenance_until(c) -> float:
    try:
        return float(get_setting(c, "maintenance_until", "0") or 0)
    except ValueError:
        return 0.0


def in_maintenance(c) -> bool:
    return maintenance_until(c) > now_ts()


# --------------------------------------------------------------------------
# Night mode: at the time a parent chooses, rewards close and his screen plays a calm playlist until morning
# --------------------------------------------------------------------------
NIGHT_HOSTS = ["youtube-nocookie.com", "googlevideo.com", "ytimg.com", "ggpht.com", "gstatic.com"]  # the player only


def parse_clock_time(text: str):
    """'20:30' -> (20, 30); None if it isn't a time."""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (text or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def night_settings(c) -> dict:
    return {"enabled": get_setting(c, "night_enabled") == "1", "start": get_setting(c, "night_start", "20:00"),
            "end": get_setting(c, "night_end", "07:00"), "playlist": get_setting(c, "night_playlist")}


def night_scheduled(settings: dict, moment: datetime) -> bool:
    start, end = parse_clock_time(settings["start"]), parse_clock_time(settings["end"])
    if not (settings["enabled"] and start and end) or start == end:
        return False
    now = (moment.hour, moment.minute)
    return start <= now < end if start < end else now >= start or now < end


def next_morning_ts(c, moment: datetime) -> float:
    """When the night that is on now (or tonight's) ends: the next end time."""
    end = parse_clock_time(night_settings(c)["end"]) or (7, 0)
    stop = moment.replace(hour=end[0], minute=end[1], second=0, microsecond=0)
    if stop <= moment:
        stop += timedelta(days=1)
    return stop.timestamp()


def in_night(c) -> bool:
    """Night mode is on now: by the schedule, or because a parent started or skipped it (until the morning).
    Never during maintenance mode."""
    if in_maintenance(c):
        return False
    moment = datetime.fromtimestamp(now_ts())
    try:
        override = json.loads(get_setting(c, "night_override") or "{}")
    except ValueError:
        override = {}
    if isinstance(override, dict) and float(override.get("until") or 0) > now_ts():
        return override.get("mode") == "on"
    return night_scheduled(night_settings(c), moment)


def night_entry(line: str):
    """One line of the night list: ("playlist", id) or ("video", id); None if it isn't a YouTube link."""
    line = (line or "").strip()
    playlist = re.search(r"[?&]list=([A-Za-z0-9_-]{10,64})", line) or re.fullmatch(r"(PL[A-Za-z0-9_-]{10,62})", line)
    video = re.search(r"(?:[?&]v=|youtu\.be/|/embed/|/shorts/|/live/)([A-Za-z0-9_-]{11})", line) \
        or re.fullmatch(r"([A-Za-z0-9_-]{11})", line)
    if video and "watch" in line or video and not playlist:
        return "video", video.group(1)  # a video link (even one opened from a playlist) is that video
    if playlist:
        return "playlist", playlist.group(1)
    return None


def night_entries(text: str) -> list:
    return [e for e in (night_entry(line) for line in (text or "").splitlines()) if e]


def night_embed_url(text: str) -> str:
    """The night player for the parent's list (one YouTube link per line), chosen at random each time his screen
    switches to night: a playlist line plays that playlist; otherwise every video, shuffled, back to back, in a
    loop (so when one ends another random one starts). Privacy-enhanced player; "" when the list is empty."""
    entries = night_entries(text)
    if not entries:
        return ""
    first = random.choice(entries)
    if first[0] == "playlist":
        return (f"https://www.youtube-nocookie.com/embed/videoseries?list={first[1]}"
                "&autoplay=1&loop=1&rel=0&playsinline=1")
    videos = list(dict.fromkeys(vid for kind, vid in entries if kind == "video"))
    random.shuffle(videos)
    order = [first[1]] + [v for v in videos if v != first[1]]
    return (f"https://www.youtube-nocookie.com/embed/{order[0]}?autoplay=1&loop=1&playlist={','.join(order)}"
            "&rel=0&playsinline=1")


STOP_WORDS = {"grounded": "Grounded Mode is on, so rewards are off for now. You can still do your missions.",
              "bedtime": "It's bedtime. Time to relax. Good night!"}


def reward_paused_reason(c, session) -> str:
    """Why an open reward must close now even though time is left: the parent locked rewards (or the
    day's unlock ended), or switched that service off."""
    if in_night(c):
        return "bedtime"
    if not gate(c)["unlocked"]:
        return "grounded" if gate(c)["locked"] else "rewards locked"
    service = {"games": "games", "youtube": "youtube"}.get(session["service"])
    if service and not service_on(c, service):
        return f"{service} turned off"
    return ""


@app.post("/kiosk/heartbeat")
async def kiosk_heartbeat(request: Request):
    """Called every 15 s by scripts/reward_guard.py on the Pi. Counts reward time and says when to stop."""
    if not is_local(request):
        raise HTTPException(403)
    try:
        data = await request.json()
    except ValueError:
        data = {}
    steam_running = bool(isinstance(data, dict) and data.get("steamlink_running"))
    pause_key = cancel_app = ""
    with database() as c:
        set_setting(c, "guard_seen", str(int(now_ts())))
        guard = data.get("guard") if isinstance(data, dict) else None
        set_setting(c, "guard_version", str(guard if isinstance(guard, int) and not isinstance(guard, bool) else 1))
        reply = {"active": False, "action": "none", "steamlink_process": steamlink_process_name()}
        maintenance = in_maintenance(c)
        if maintenance:  # the guard closes the kiosk browser; kiosk.sh waits instead of reopening it
            cancel_app = end_session(c, "maintenance")
            reply["action"] = "maintenance"
        session = None if maintenance else open_session(c)
        if session and session["service"] == "games" and not steam_running \
                and now_ts() - session["started_ts"] > STEAM_START_GRACE:
            cancel_app = end_session(c, "closed")  # he quit Steam Link (perhaps before the game even started)
            session = None
        if steam_running and not maintenance and not (session and session["service"] == "games"):
            # No game is open (it ended, or a close was missed): Steam Link must not keep streaming behind the
            # kiosk. Outside maintenance mode only, so a parent can still use it on the desktop.
            reply["close_steamlink"] = True
        if session:
            gap = min(max(0.0, now_ts() - session["last_seen"]), HEARTBEAT_CAP)
            c.execute("update reward_sessions set seconds=seconds+?, last_seen=? where id=?",
                      (gap, now_ts(), session["id"]))
            remaining = remaining_seconds(c)
            reply.update(active=True, service=session["service"], remaining=remaining)
            paused = reward_paused_reason(c, session)
            if paused or (remaining is not None and remaining <= 0):
                cancel_app = end_session(c, "parent_paused" if paused else "time_up")
                log(c, f"Reward closed: {paused} ({session['label']})" if paused
                    else f"Reward time used up ({session['label']})")
                pause_key = session["pause_key"] if session["service"] == "games" else ""
                reply.update(action="stop", delay=2 if pause_key else 0,
                             say=STOP_WORDS.get(paused, "Rewards are paused by a parent.") if paused
                             else "Time is up. Great job today!")
            elif remaining is not None and remaining <= WARN_SECONDS and not session["warned"]:
                c.execute("update reward_sessions set warned=1 where id=?", (session["id"],))
                reply["action"] = "warn"
            if session["service"] == "games" and reply["action"] != "stop":
                reply["hide_kiosk"] = True
        sync_url_policy(c)
    if pause_key:
        pause_game_on_pc(pause_key)  # outside the database transaction; may take a few seconds
    cancel_launch_later(cancel_app)
    return reply


# --------------------------------------------------------------------------
# Browser allow-list: a Chromium policy file that Lesson Gate keeps in sync
# --------------------------------------------------------------------------
LESSON_GATE_HOSTS = ["127.0.0.1", "localhost"]
YOUTUBE_HOSTS = ["youtube.com", "youtubekids.com", "youtube-nocookie.com", "googlevideo.com", "ytimg.com", "ggpht.com"]
GOOGLE_SIGNIN_HOSTS = [".accounts.google.com", ".accounts.youtube.com", "gstatic.com"]
TWO_PART_SUFFIXES = {"co", "com", "org", "net", "gov", "ac", "edu"}
BROWSER_LOCKDOWN = {
    "DeveloperToolsAvailability": 2,   # no developer tools
    "IncognitoModeAvailability": 1,    # no incognito windows
    "BrowserGuestModeEnabled": False,
    "BrowserAddPersonEnabled": False,
    "DownloadRestrictions": 3,         # no downloads
}


def policy_path() -> Path:
    return Path(os.getenv("CHROMIUM_URL_POLICY", "/etc/chromium/policies/managed/lesson-gate-urls.json"))


def policy_installed() -> bool:
    path = policy_path()
    return path.is_file() and os.access(path, os.W_OK)


def site_pattern(url: str, scope: str) -> str:
    """Chromium URL filter: 'example.org' covers subdomains, '.example.org' is that host only."""
    host = (urlparse(url).hostname or "").lower()
    if scope == "host":
        return "." + host
    labels = host.removeprefix("www.").split(".")
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in TWO_PART_SUFFIXES else 2
    return ".".join(labels[-keep:])


def allowed_patterns(c, rewards_open: bool) -> list:
    patterns = list(LESSON_GATE_HOSTS)
    if rewards_open:
        if service_on(c, "youtube"):
            patterns += [site_pattern(youtube_destination(c), "domain")] + YOUTUBE_HOSTS
            if get_setting(c, "allow_google_signin", "1") == "1":
                patterns += GOOGLE_SIGNIN_HOSTS
        for site in c.execute("select url, scope from websites where enabled=1"):
            if valid_url(site["url"]):
                patterns.append(site_pattern(site["url"], site["scope"] or "domain"))
        patterns += [h for h in (get_setting(c, "extra_hosts") or "").split()]
    return sorted(set(p for p in patterns if p and p != "."))


def rewards_open(c) -> bool:
    return gate(c)["unlocked"] and time_left(c)


def policy_document(c) -> dict:
    if in_maintenance(c):
        return {}  # a parent is using the desktop; the lock returns when maintenance ends
    if get_setting(c, "enforce_allowlist", "1") != "1":
        return dict(BROWSER_LOCKDOWN)
    allowed = allowed_patterns(c, rewards_open(c))
    if in_night(c) and night_embed_url(night_settings(c)["playlist"]):
        allowed = sorted(set(LESSON_GATE_HOSTS + NIGHT_HOSTS))  # the night player and nothing else
    return {**BROWSER_LOCKDOWN, "URLBlocklist": ["*", "chrome://*"], "URLAllowlist": allowed}


def sync_url_policy(c) -> None:
    """Rewrite the policy file when what the child may open has changed. Chromium watches the file."""
    if not policy_installed():
        return
    text = json.dumps(policy_document(c), indent=2, sort_keys=True)
    digest = hashlib.sha256(text.encode()).hexdigest()
    if get_setting(c, "policy_hash") == digest:
        return
    try:
        policy_path().write_text(text + "\n")
    except OSError:
        return
    set_setting(c, "policy_hash", digest)


# (passage read-aloud route is defined with the round routes below)
# --------------------------------------------------------------------------
# Child routes
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def child(request: Request, m: str = "", practice: str = ""):
    with database() as c:
        session = open_session(c)
        if session and session["service"] != "games" and is_local(request):
            end_session(c, "returned")  # the kiosk is back on Lesson Gate
        state = gate(c)
        name = get_setting(c, "child_name", "Buddy")
        remaining = remaining_seconds(c)
        sync_url_policy(c)
        if state["night"]:
            night = night_settings(c)
            state_key = child_state_key(c)
    if state["night"]:
        response = templates.TemplateResponse(request, "night.html", {
            "child_name": name, "embed": night_embed_url(night["playlist"]), "ends": night["end"],
            "state_key": state_key})
        response.headers["Cache-Control"] = "no-store"
        return response
    missions = state["missions"]
    pending = [x for x in missions if x["status"] != "complete"]
    selected = None
    if practice == "1":  # a finished mission, again just for practice (it changes nothing about today)
        selected = next((x for x in missions if x["kind"] == m and x["status"] == "complete"), None)
    if not selected and not state["unlocked"] and pending:
        selected = next((x for x in pending if x["kind"] == m), pending[0])
    practicing = bool(selected and selected["status"] == "complete")
    games, sites = [], []
    with database() as c:
        games_on, youtube_on = service_on(c, "games"), service_on(c, "youtube")
        if state["unlocked"]:
            sites = [dict(r) for r in c.execute(
                "select id, name from websites where enabled=1 order by sort_order, id")]
            if games_on and m == "games":
                games = [dict(r) for r in c.execute(
                    "select id, name from games where enabled=1 order by sort_order, id")]
    time_up = remaining is not None and remaining <= 0
    show_games = state["unlocked"] and games_on and m == "games" and not time_up
    with database() as c:
        state_key = child_state_key(c)
    response = templates.TemplateResponse(
        request,
        "child.html",
        {"child_name": name, "missions": missions, "selected": selected, "state": state,
         "show_games": show_games, "games": games, "sites": sites, "practicing": practicing,
         "games_on": games_on, "youtube_on": youtube_on, "time_up": time_up,
         "minutes_left": None if remaining is None else int((remaining + 59) // 60), "state_key": state_key},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


# --------------------------------------------------------------------------
# Rounds: a mission is a short round of questions, scored on the server
# --------------------------------------------------------------------------
def active_mission(c, kind: str):
    ensure_today(c)
    return c.execute(
        """select m.id, m.status from missions m join mission_config g on g.kind = m.kind
           where m.day=? and m.kind=? and g.active=1 and instr(g.days, ?) > 0""",
        (today(), kind, weekday()),
    ).fetchone()


def get_round(c, mission_id: int, kind: str):
    """Return the mission's round, creating one from the approved bank if needed."""
    row = c.execute("select * from rounds where mission_id=?", (mission_id,)).fetchone()
    if row:
        ids = json.loads(row["question_ids"])
        marks = ",".join("?" * len(ids))
        live = {r["id"] for r in c.execute(
            f"select id from questions where status='approved' and subject=? and id in ({marks})", (kind, *ids))}
        passage_ok = not row["passage_id"] or c.execute(
            "select 1 from passages where id=? and status='approved'", (row["passage_id"],)).fetchone()
        if ids and live == set(ids) and passage_ok:
            return row
        c.execute("delete from rounds where mission_id=?", (mission_id,))  # something was retired mid-round
    size = round_rules(c, kind)[0]
    if kind in PASSAGE_KINDS:
        passage = pick_passage(c, kind)
        if passage:
            picked = [r["id"] for r in c.execute(
                """select q.id from questions q left join question_stats s on s.question_id = q.id
                   where q.passage_id=? and q.status='approved'
                   order by coalesce(s.due_day, '') <= ? desc, random() limit ?""",
                (passage["id"], today(), size))]
            c.execute("update passages set last_used_day=? where id=?", (today(), passage["id"]))
            for qid in picked:
                c.execute("update questions set last_used_day=? where id=?", (today(), qid))
            c.execute("insert into rounds(mission_id, question_ids, passage_id) values(?,?,?)",
                      (mission_id, json.dumps(picked), passage["id"]))
            return c.execute("select * from rounds where mission_id=?", (mission_id,)).fetchone()
    # Up to two questions that are due for review (missed before, or due again), then the rest:
    # least recently used first, mastered questions last.
    due = [r["id"] for r in c.execute(
        """select q.id from questions q join question_stats s on s.question_id = q.id
           where q.subject=? and q.status='approved' and q.passage_id is null and s.due_day <= ?
           order by s.due_day, random() limit ?""", (kind, today(), min(REVIEW_PER_ROUND, size)))]
    marks = ",".join("?" * len(due)) or "-1"  # "not in (null)" would match nothing
    rest = [r["id"] for r in c.execute(
        f"""select q.id from questions q left join question_stats s on s.question_id = q.id
            where q.subject=? and q.status='approved' and q.passage_id is null and q.id not in ({marks})
            order by coalesce(s.box, 0) >= ?, coalesce(q.last_used_day, ''), random() limit ?""",
        (kind, *due, MASTERED_BOX, size - len(due)))]
    picked = due + rest
    random.shuffle(picked)
    if not picked:
        return None
    for qid in picked:
        c.execute("update questions set last_used_day=? where id=?", (today(), qid))
    c.execute("insert into rounds(mission_id, question_ids) values(?,?)", (mission_id, json.dumps(picked)))
    return c.execute("select * from rounds where mission_id=?", (mission_id,)).fetchone()


REVIEW_PER_ROUND = 2
MAX_ROUND_SIZE = 20
MASTERED_BOX = 4
REVIEW_DAYS = {1: 3, 2: 7, 3: 14}  # days until the next review after each first-try success


def record_result(c, question_id: int, result: str) -> None:
    """Spaced review: anything not right first time comes back tomorrow; first-try successes spread out."""
    row = c.execute("select * from question_stats where question_id=?", (question_id,)).fetchone()
    box = row["box"] if row else 0
    if result == "first":
        box += 1
        wait = REVIEW_DAYS.get(box, 30)
    else:
        box, wait = 1, 1
    due = (date.fromisoformat(today()) + timedelta(days=wait)).isoformat()
    c.execute(
        """insert into question_stats(question_id, box, due_day, seen, right_first, misses, last_result, last_day)
           values(?,?,?,1,?,?,?,?)
           on conflict(question_id) do update set box=excluded.box, due_day=excluded.due_day,
               seen=seen+1, right_first=right_first+excluded.right_first, misses=misses+excluded.misses,
               last_result=excluded.last_result, last_day=excluded.last_day""",
        (question_id, box, due, int(result == "first"), int(result != "first"), result, today()),
    )


USABLE_PASSAGE = """select p.* from passages p where p.subject=? and p.status='approved'
    and exists(select 1 from questions q where q.passage_id=p.id and q.status='approved')"""


def pick_passage(c, kind: str):
    """Today's story (reading) or Learn card (science): one per day, the same for every round that day (a retry
    gets the same story). Each new day takes the one he hasn't had for the longest, so they all come round
    before any repeats."""
    saved = get_setting(c, f"passage_of_day_{kind}")
    day, _, passage_id = saved.partition(":")
    if day == today() and passage_id.isdigit():
        row = c.execute(USABLE_PASSAGE + " and p.id=?", (kind, int(passage_id))).fetchone()
        if row:
            return row
    row = c.execute(USABLE_PASSAGE + " order by coalesce(p.last_used_day, ''), p.id limit 1", (kind,)).fetchone()
    if row:
        set_setting(c, f"passage_of_day_{kind}", f"{today()}:{row['id']}")
    return row


def todays_passages(c) -> dict:
    """{subject: title} of the story / Learn card chosen for today, for the parent's Today tab."""
    found = {}
    for kind in PASSAGE_KINDS:
        day, _, passage_id = get_setting(c, f"passage_of_day_{kind}").partition(":")
        if day == today() and passage_id.isdigit():
            row = c.execute("select title from passages where id=?", (int(passage_id),)).fetchone()
            if row:
                found[kind] = row["title"] or "Untitled"
    return found


def round_rules(c, kind: str) -> tuple:
    """(questions per round, right answers needed) for this mission: its own, or else the general setting."""
    row = c.execute("select round_size, round_pass from mission_config where kind=?", (kind,)).fetchone()
    if row and row["round_size"] and row["round_pass"]:
        return int(row["round_size"]), int(row["round_pass"])
    return int(get_setting(c, "round_size", "5")), int(get_setting(c, "round_pass", "4"))


def pass_mark(c, total: int, kind: str) -> int:
    """Correct answers needed: the mission's ratio (default 4 of 5) applied to the round's real size."""
    size, wanted = round_rules(c, kind)
    return min(total, max(1, int(total * wanted / size + 0.5)))


def round_progress(rnd) -> dict:
    return {"position": rnd["position"], "total": len(json.loads(rnd["question_ids"])),
            "results": json.loads(rnd["results"])}


def current_question(c, rnd):
    return c.execute("select * from questions where id=?",
                     (json.loads(rnd["question_ids"])[rnd["position"]],)).fetchone()


@app.get("/round/{kind}")
def round_current(kind: str, practice: str = ""):
    """The child's current question. Never includes the correct answer. With practice=1, a mission that is
    already complete gets a practice round."""
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        mission = active_mission(c, kind)
        if not mission:
            raise HTTPException(404, "Mission not assigned")
        if mission["status"] == "complete" and practice != "1":
            return JSONResponse({"state": "complete"}, status_code=409)
        rnd = get_round(c, mission["id"], kind)
        if not rnd:
            return {"state": "empty"}
        q = current_question(c, rnd)
        payload = json.loads(q["payload"])
        question = {"id": q["id"], "qtype": q["qtype"], "prompt": q["prompt"], "has_image": bool(q["image"]),
                    "can_speak": q["qtype"] == "letters" and speech_available(),
                    "strict": kind == "typing" and get_setting(c, "typing_strict") == "1",
                    **qlib.client_view(q["qtype"], payload)}
        reply = {"state": "question", **round_progress(rnd), "question": question}
        if rnd["passage_id"]:
            p = c.execute("select * from passages where id=?", (rnd["passage_id"],)).fetchone()
            reply["passage"] = {"title": p["title"] or "", "body": p["body"], "credit": p["source_title"] or "",
                                "can_speak": speech_available()}
        return reply


@app.post("/round/{kind}/answer")
async def round_answer(kind: str, request: Request, practice: str = ""):
    if kind not in KINDS:
        raise HTTPException(404)
    try:
        data = await request.json()
        question_id, submitted = int(data["question_id"]), data["answer"]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Invalid answer")
    if isinstance(submitted, str):
        submitted = submitted[:500]
    elif isinstance(submitted, list):
        submitted = [[str(x[0])[:100], x[1]] if isinstance(x, list) and len(x) == 2 else str(x)[:100]
                     for x in submitted[:12]]
    else:
        raise HTTPException(400, "Invalid answer")
    with database() as c:
        mission = active_mission(c, kind)
        if not mission:
            raise HTTPException(404, "Mission not assigned")
        practicing = mission["status"] == "complete"  # a practice round: today's mission is already done
        if practicing and practice != "1":
            return JSONResponse({"correct": False, "message": "You already finished this mission."}, status_code=409)
        rnd = get_round(c, mission["id"], kind)
        if not rnd:
            raise HTTPException(409, "No questions yet")
        q = current_question(c, rnd)
        if q["id"] != question_id:
            raise HTTPException(409, "That question is no longer current. Reload the page.")
        payload = json.loads(q["payload"])
        accuracy = int(get_setting(c, "typing_accuracy", "90"))
        ok, score = qlib.check(kind, q["qtype"], payload, q["prompt"], submitted, accuracy)
        misses = rnd["misses"]
        reply = {"correct": ok, "advance": False, "complete": False, "round_failed": False}
        if not ok:
            misses += 1
            if misses < 3:
                if misses == 1:
                    reply["message"] = "Not quite. You can do it, try again!"
                    reply["hint"] = q["hint"] or "Look closely and try once more."
                else:
                    reply["message"] = "Almost! Here is some help."
                    reply["explanation"] = q["explanation"] or q["hint"] or "Take your time and try again."
                if kind == "typing":
                    reply["message"] += f" Accuracy {score}%, you need {accuracy}%."
                    words = qlib.missed_words(q["prompt"], submitted)
                    if words:
                        reply["message"] += " Check: " + ", ".join(words) + "."
                c.execute("update rounds set misses=? where mission_id=?", (misses, mission["id"]))
                reply.update(round_progress(rnd))
                return reply
            result = "missed"
            reply["revealed"] = qlib.describe_solution(q["qtype"], payload, q["prompt"], kind)
            reply["message"] = "That one was tricky. Here is the answer. On to the next one!"
        else:
            result = ("first", "second", "third")[misses]
            reply["message"] = "Great job!" if misses == 0 else "You got it!"
        record_result(c, q["id"], result)
        c.execute("insert into answer_log(question_id, subject, day, result, ts) values(?,?,?,?,?)",
                  (q["id"], kind, today(), result, datetime.now().isoformat(timespec="seconds")))
        results = json.loads(rnd["results"]) + [result]
        position = rnd["position"] + 1
        total = len(json.loads(rnd["question_ids"]))
        reply["advance"] = True
        if position < total:
            c.execute("update rounds set position=?, results=?, misses=0 where mission_id=?",
                      (position, json.dumps(results), mission["id"]))
        else:
            right = sum(r in ("first", "second") for r in results)
            needed = pass_mark(c, total, kind)
            if practicing:  # nothing about today's mission or rewards changes
                c.execute("delete from rounds where mission_id=?", (mission["id"],))
                log(c, f"{kind} practice round ({right}/{total})")
                reply.update(complete=True, practice=True,
                             message=f"Practice done! You got {right} of {total}. Great job keeping your brain strong!")
            elif right >= needed:
                pct = round(right / total * 100)
                c.execute("update missions set status='complete', score=? where id=?", (pct, mission["id"]))
                c.execute("delete from rounds where mission_id=?", (mission["id"],))
                log(c, f"{kind} completed ({right}/{total})")
                sync_url_policy(c)  # rewards may now be open
                reply.update(complete=True, message=f"Mission complete! You got {right} of {total}.")
            else:
                c.execute("delete from rounds where mission_id=?", (mission["id"],))
                log(c, f"{kind} round not passed ({right}/{total}); new set offered")
                reply.update(round_failed=True, message=f"You got {right} of {total}. Let's try a fresh set!")
        reply.update({"position": position, "total": total, "results": results})
        return reply


SVG_HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}


def picture_response(payload: dict) -> Response:
    if not payload.get("visual"):
        raise HTTPException(404)
    return Response(visuals.render(payload["visual"]), media_type="image/svg+xml", headers=SVG_HEADERS)


@app.get("/round/{kind}/visual.svg")
def round_picture(kind: str, practice: str = ""):
    """The current question's picture, drawn on the Pi from its numbers (shown as an image)."""
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        mission = active_mission(c, kind)
        rnd = get_round(c, mission["id"], kind) if mission and (mission["status"] != "complete" or practice == "1") \
            else None
        q = current_question(c, rnd) if rnd else None
    if not q:
        raise HTTPException(404)
    return picture_response(json.loads(q["payload"]))


@app.get("/parent/questions/{question_id}/visual.svg")
def parent_question_picture(request: Request, question_id: int):
    if not is_parent(request):
        raise HTTPException(403)
    with database() as c:
        row = c.execute("select payload from questions where id=?", (question_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    return picture_response(json.loads(row["payload"]))


@app.get("/round/{kind}/speak-passage")
def round_speak_passage(kind: str, practice: str = ""):
    """Read the current passage aloud on the Pi."""
    if kind not in PASSAGE_KINDS:
        raise HTTPException(404)
    with database() as c:
        mission = active_mission(c, kind)
        rnd = get_round(c, mission["id"], kind) if mission and (mission["status"] != "complete" or practice == "1") \
            else None
        passage = c.execute("select body from passages where id=?", (rnd["passage_id"],)).fetchone() \
            if rnd and rnd["passage_id"] else None
    if not (passage and speech_available()):
        raise HTTPException(404)
    return speech_response(passage["body"][:4000], slow=False)


@app.get("/round/{kind}/speak")
def round_speak(kind: str, practice: str = ""):
    """Say the current spelling word aloud on the server, so the word is never sent as text."""
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        mission = active_mission(c, kind)
        rnd = get_round(c, mission["id"], kind) if mission and (mission["status"] != "complete" or practice == "1") \
            else None
        q = current_question(c, rnd) if rnd else None
    if not (q and q["qtype"] == "letters" and speech_available()):
        raise HTTPException(404)
    return speech_response(json.loads(q["payload"])["word"], slow=True)


def speech_response(text: str, slow: bool) -> Response:
    try:
        audio = synthesize(text, slow=slow)
    except ValueError:
        raise HTTPException(503, "Speech is not available")
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.get("/youtube-kids")
def youtube_kids():
    with database() as c:
        require_reward_access(c, "youtube")
        ended = start_session(c, "youtube", "YouTube")
        log(c, "YouTube opened")
        destination = youtube_destination(c)
    cancel_launch_later(ended)  # it replaced a game session
    return RedirectResponse(destination, status_code=302)


@app.get("/site/{site_id}")
def open_site(site_id: int):
    """Parent-approved website reward. The address never appears in the child page."""
    with database() as c:
        require_reward_access(c, "websites")
        site = c.execute("select * from websites where id=? and enabled=1", (site_id,)).fetchone()
        if not site or not valid_url(site["url"]):
            raise HTTPException(404, "That website is not available.")
        ended = start_session(c, "website", site["name"])
        log(c, f"Website opened: {site['name']}")
        url = site["url"]
    cancel_launch_later(ended)  # it replaced a game session
    return RedirectResponse(url, status_code=302)


_steamlink_process = None


def notify_gaming_pc(app_id: str) -> None:
    """Ask the helper on the gaming PC to start one Steam game. Helper version 3 waits until Steam Link has
    connected, so the game opens on top of Big Picture (which Steam opens for the stream) rather than under it;
    older helpers ignore after_stream and start the game at once."""
    try:
        call_gaming_pc("/launch", {"app_id": app_id, "after_stream": True}, 8)
    except ValueError:
        raise HTTPException(500, "The gaming PC needs a parent's attention.")
    except (urllib.error.URLError, OSError):
        raise HTTPException(502, "Could not reach the gaming PC. Is it on, and do the address and token match?")


def kiosk_profile_dir() -> str:
    return os.getenv("LESSON_GATE_PROFILE", str(Path.home() / ".config" / "lesson-gate-chromium"))


def close_kiosk_browser() -> None:
    """Close only the kiosk browser (identified by its own profile), so a game window is not covered.
    scripts/kiosk.sh reopens it when the game session ends."""
    try:
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={kiosk_profile_dir()}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
    except (subprocess.SubprocessError, OSError):
        pass


def guard_active(c) -> bool:
    return now_ts() - int(get_setting(c, "guard_seen", "0") or 0) < 60


def steamlink_log() -> Path:
    return data_dir() / "steamlink.log"


@app.get("/kiosk/launch")
def kiosk_launch_request(request: Request):
    """Polled every second by the guard: hands over a pending 'start Steam Link' request, once. Pi only."""
    if not is_local(request):
        raise HTTPException(403)
    with database() as c:
        raw = get_setting(c, "steamlink_launch")
        if not raw:
            return {}
        set_setting(c, "steamlink_launch", "")
    pending = json.loads(raw)
    if now_ts() - float(pending.get("ts", 0)) > 60:
        return {}  # stale: the child has moved on
    return {"launch": True, "autostart": bool(pending.get("autostart")), "delay": int(pending.get("delay", 6))}


# --------------------------------------------------------------------------
# Back to Lesson Gate when the game ends: the guard asks every 5 seconds, and Lesson Gate asks the
# gaming-PC helper whether that game is still running (helper version 2 or later; 3 is the current one).
# --------------------------------------------------------------------------
HELPER_VERSION = 3          # current helper: waits for Steam Link, keeps the game in front, reads Steam's logs
GAME_GONE_SECONDS = 10      # the game must stay closed this long...
GAME_GONE_CHECKS = 3        # ...over this many checks in a row (5 s apart) before Steam Link closes
GAME_START_TIMEOUT = 240    # close if the game never starts (only when the helper is sure; an update restarts it)
GAME_UPDATE_LIMIT = 600     # but don't keep him waiting longer than this for Steam to update the game
GUARD_VERSION = 2           # reward_guard.py's version; an older one still running needs the Pi restarted


def game_status_on_pc(app_id: str):
    """What the gaming-PC helper says about this game, or None when it can't tell (an older helper, a PC that
    isn't Windows, or no answer). None never closes anything."""
    try:
        reply = call_gaming_pc("/status", {"app_id": app_id}, 4)
    except (ValueError, urllib.error.URLError, OSError):  # HTTPError (e.g. 404 from an older helper) included
        return None
    if not isinstance(reply, dict) or not reply.get("known"):
        return None
    try:
        version = int(reply.get("version") or 2)
    except (TypeError, ValueError, OverflowError):
        version = 2
    return {"running": bool(reply.get("running")), "updating": bool(reply.get("updating")),
            # Helper 3 says not_started only when every sign agrees: it started the game, Steam logged no process
            # for it since, the registry doesn't say it runs, and Big Picture or the desktop is in front.
            "sure_not_started": version >= 3 and reply.get("not_started") is True
            and str(reply.get("running_app_id") or "").lstrip("0") != app_id.lstrip("0"),
            # Steam started a process for it since the request (it may have closed again right away)
            "started": reply.get("started") is True,
            "steam_running": reply.get("steam_running") if isinstance(reply.get("steam_running"), bool) else None,
            "other_game": bool(reply.get("other_game")),
            "stream": reply.get("stream") if isinstance(reply.get("stream"), bool) else None,
            "launch": str(reply.get("launch") or "")[:200]}


def cancel_launch_on_pc(app_id: str) -> None:
    """A game session ended: ask the helper (3+) not to start that game any more if it still waits for Steam
    Link, and to stop putting it in front of Big Picture. A game that is running is left alone."""
    try:
        call_gaming_pc("/cancel", {"app_id": app_id}, 4)
    except (ValueError, urllib.error.URLError, OSError):
        pass


def cancel_launch_later(app_id: str) -> None:
    """cancel_launch_on_pc in the background, called once the session's end is saved. For every games
    session that ends, except one replaced by play(): its /launch has already replaced the helper's job, and
    for the same game a cancel would stop the new one."""
    if app_id:
        threading.Thread(target=cancel_launch_on_pc, args=(app_id,), daemon=True).start()


def game_exit_return_on(c) -> bool:
    return get_setting(c, "game_exit_return", "1") == "1"


def game_exit_return_setting() -> bool:
    with database() as c:
        return game_exit_return_on(c)


@app.get("/kiosk/game-check")
def kiosk_game_check(request: Request):
    """Polled by the guard every 5 seconds. Pi only. Answers {"action": "close"} once the game has ended on
    the PC (or never started), after ending the session, so the kiosk comes back."""
    if not is_local(request):
        raise HTTPException(403)
    with database() as c:
        session = open_session(c)
        if not (session and session["service"] == "games" and session["app_id"] and session["game_asked"]
                and game_exit_return_on(c)):
            return {"action": "none"}
        session_id, app_id = session["id"], session["app_id"]
    status = game_status_on_pc(app_id)  # outside the database transaction; may take a few seconds
    reply = game_check_answer(session_id, status)
    if reply["action"] == "close":
        cancel_launch_later(app_id)  # the session has ended: the PC can stop waiting for or watching the game
    return reply


def game_check_answer(session_id: int, status) -> dict:
    """kiosk_game_check's answer for this session, given what the gaming PC said (None: it can't tell)."""
    now = now_ts()
    with database() as c:
        session = open_session(c)
        if not session or session["id"] != session_id:
            return {"action": "none"}
        if status is None:  # can't tell: only checks in a row that find the game gone may close it
            c.execute("update reward_sessions set game_gone=null, gone_checks=0 where id=?", (session_id,))
            return {"action": "none", "game": "unknown",
                    "note": "its helper can't tell whether the game is running (an older helper, or no answer)"}
        launch = f" ({status['launch']})" if status["launch"] else ""
        stream = {"stream": status["stream"]}  # has the PC seen Steam Link connect? (the guard then won't press Enter)
        if status["running"]:
            c.execute("update reward_sessions set game_seen=?, game_gone=null, gone_checks=0 where id=?",
                      (now, session_id))
            return {"action": "none", "game": "running", "note": "the game is running" + launch, **stream}
        seen = bool(session["game_seen"])
        if not seen and status["updating"]:  # Steam is updating the game first: wait for it, but not forever
            if now - session["started_ts"] >= GAME_UPDATE_LIMIT:
                end_session(c, "game_updating")
                log(c, f"The game was still updating on the PC; back to Lesson Gate ({session['label']})")
                return {"action": "close", "service": "games", "game": "updating",
                        "say": "The game is still updating on the gaming PC. Pick something else, or try it later.",
                        "reason": "the game was still updating", "note": "the game is still updating, so Steam Link closes"}
            c.execute("update reward_sessions set game_asked=? where id=?", (now, session_id))
            return {"action": "none", "game": "updating", "note": "Steam is updating the game first", **stream}
        if seen or status["started"]:  # it ran (perhaps only between two checks) and is gone now
            if not seen:
                c.execute("update reward_sessions set game_seen=? where id=?", (now, session_id))
            gone_since, checks = session["game_gone"] or now, (session["gone_checks"] or 0) + 1
            c.execute("update reward_sessions set game_gone=?, gone_checks=? where id=?",
                      (gone_since, checks, session_id))
            if checks < GAME_GONE_CHECKS or now - gone_since < GAME_GONE_SECONDS:
                return {"action": "none", "game": "closing", "note": "the game has closed; making sure", **stream}
            end_session(c, "game_closed")
            log(c, f"Game closed on the PC; back to Lesson Gate ({session['label']})")
            return {"action": "close", "service": "games", "say": "", "game": "closed",
                    "reason": "the game closed on the PC", "note": "the game closed, so Steam Link closes"}
        if not status["sure_not_started"] or now - session["game_asked"] < GAME_START_TIMEOUT:
            return {"action": "none", "game": "starting", "note": "waiting for the game to start" + launch, **stream}
        end_session(c, "game_not_started")
        log(c, f"The game did not start on the PC; back to Lesson Gate ({session['label']}"
               + (f"; the PC said: {status['launch']}" if status["launch"] else "") + ")")
        if status["steam_running"] is False:
            say = "Steam isn't running on the gaming PC. Ask a parent for help."
        elif status["other_game"]:
            say = "Another game is still open on the gaming PC, so this one couldn't start. Ask a parent for help."
        else:
            say = "The game didn't start. Pick something else, or ask a parent for help."
        return {"action": "close", "service": "games", "say": say, "game": "not started",
                "reason": "the game did not start on the PC", "note": "the game never started, so Steam Link closes"}


@app.get("/parent/steamlink-log", response_class=Response)
def parent_steamlink_log(request: Request):
    """The last lines Steam Link printed, to see why it closed."""
    if not is_parent(request):
        raise HTTPException(403)
    try:
        lines = steamlink_log().read_text(errors="replace").splitlines()[-80:]
    except OSError:
        lines = ["No Steam Link log yet. It is written when Steam Link is started for a game."]
    return Response("\n".join(lines) + "\n", media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


def steamlink_running() -> bool:
    return bool(_steamlink_process and _steamlink_process.poll() is None)


def open_steam_link() -> bool:
    """Start the Steam Link client once; argument list, no shell. Returns True if it was just started."""
    global _steamlink_process
    if steamlink_running():
        return False
    command = shlex.split(os.getenv("STEAMLINK_COMMAND", "steamlink"))
    if not command or not shutil.which(command[0]):
        raise HTTPException(500, "Steam Link is not installed on this Pi.")
    _steamlink_process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          env=desktop_env())
    return True


def press_start_playing(delay: float) -> bool:
    """Press Enter in Steam Link (its 'Start Playing' button is highlighted when it opens), so the stream
    starts without the child pressing it. Only presses while the Steam Link we started is still running.
    A real Enter key from a virtual keyboard: wtype's Enter reaches Steam Link as Escape, which closes it."""
    time.sleep(delay)
    if not steamlink_running():
        return False
    return virtual_keyboard.press_enter() == ""


def schedule_start_playing(delay: float) -> None:
    threading.Thread(target=press_start_playing, args=(delay,), daemon=True).start()


def steamlink_autostart() -> tuple:
    """(enabled, delay in seconds). On by default."""
    with database() as c:
        enabled = get_setting(c, "steamlink_autostart", "1") == "1"
        try:
            delay = max(3, min(int(get_setting(c, "steamlink_autostart_delay", "6") or 6), 30))
        except ValueError:
            delay = 6
    return enabled, delay


def desktop_env() -> dict:
    """Environment that puts a program on the Pi's monitor. Lesson Gate runs as a background service
    with no display of its own, so point programs at the desktop session (Wayland, plus Xwayland)."""
    runtime, display = wayland_session()
    env = {**os.environ, "XDG_RUNTIME_DIR": runtime}
    if display:
        env["WAYLAND_DISPLAY"] = display
    env.setdefault("DISPLAY", ":0")
    return env


def steam_app_id(value: str):
    """Accept a numeric App ID or a store.steampowered.com/app/<id> link."""
    value = (value or "").strip()
    match = re.fullmatch(r"\d{1,10}", value) or re.search(r"steampowered\.com/app/(\d{1,10})", value)
    # '0440' is App ID 440 (Steam's logs and the gaming PC's helper write it without leading zeros)
    return str(int(match.group(1) if match.groups() else match.group(0))) if match else None


@app.post("/play/{game_id}")
def play(game_id: int):
    with database() as c:
        require_reward_access(c, "games")
        game = c.execute("select * from games where id=? and enabled=1", (game_id,)).fetchone()
        if not game:
            raise HTTPException(404, "That game is not available.")
        if not gaming_pc()["enabled"]:
            return {"message": "Safe test mode. A parent can turn on game launching in the settings file."}
        notify_gaming_pc(game["app_id"])
        enabled, delay = steamlink_autostart()
        if guard_active(c):
            # Steam Link needs the desktop session's environment, so the guard (which runs inside the
            # desktop) starts it and presses Start Playing; it checks for this request every second.
            set_setting(c, "steamlink_launch", json.dumps({"ts": now_ts(), "autostart": enabled, "delay": delay}))
        elif open_steam_link() and enabled:  # fallback when the guard isn't running
            schedule_start_playing(delay)
        # No cancel for a game session this replaces: the /launch above already replaced the PC's job.
        start_session(c, "games", game["name"], game["pause_key"] or "", app_id=game["app_id"])
        log(c, f"Game started: {game['name']}")
    close_kiosk_browser()  # Steam Link must be the only window; the kiosk returns when the game ends
    return {"message": f"Starting {game['name']}..."}


# --------------------------------------------------------------------------
# Parent routes
# --------------------------------------------------------------------------
def weekly_report(c) -> dict:
    start = date.fromisoformat(today()) - timedelta(days=6)
    rows = c.execute("select day, status, score from missions where day>=?", (start.isoformat(),)).fetchall()
    days = []
    for offset in range(7):
        day = (start + timedelta(days=offset)).isoformat()
        day_rows = [r for r in rows if r["day"] == day]
        reward_minutes = c.execute("select coalesce(sum(seconds), 0) from reward_sessions where day=?",
                                   (day,)).fetchone()[0] // 60
        scores = [r["score"] for r in day_rows if r["status"] == "complete"]
        days.append({
            "day": day,
            "assigned": len(day_rows),
            "completed": sum(r["status"] == "complete" for r in day_rows),
            "average": round(sum(scores) / len(scores)) if scores else 0,
            "reward_minutes": int(reward_minutes),
        })
    scores = [r["score"] for r in rows if r["status"] == "complete" and r["score"] > 0]
    return {
        "period": f"{start.isoformat()} to {today()}",
        "assigned": len(rows),
        "completed": sum(r["status"] == "complete" for r in rows),
        "average": round(sum(scores) / len(scores), 1) if scores else 0,
        "days": days,
        "mastered": c.execute(
            "select count(*) from question_stats s join questions q on q.id=s.question_id "
            "where q.status='approved' and s.box >= ?", (MASTERED_BOX,)).fetchone()[0],
        "struggling": c.execute(
            "select count(*) from question_stats s join questions q on q.id=s.question_id "
            "where q.status='approved' and s.box <= 1 and s.misses > 0").fetchone()[0],
    }


def setting_number(c, key: str, default: int) -> int:
    try:
        return int(get_setting(c, key, str(default)) or default)
    except ValueError:
        return default


def screen_time_summary(c) -> dict:
    remaining = remaining_seconds(c)
    seen = int(get_setting(c, "guard_seen", "0") or 0)
    session = open_session(c)
    return {
        "used": int(used_seconds(c) // 60),
        "remaining": None if remaining is None else int((remaining + 59) // 60),
        "session": dict(session) if session else None,
        "guard_ok": now_ts() - seen < 120,
        "guard_old": now_ts() - seen < 120 and setting_number(c, "guard_version", 1) < GUARD_VERSION,
        "guard_seen": datetime.fromtimestamp(seen).isoformat(timespec="minutes") if seen else "never",
    }


@app.get("/parent", response_class=HTMLResponse)
def parent(request: Request):
    if not is_parent(request):
        return login_page(request)
    with database() as c:
        state = gate(c)
        configs = [dict(r) for r in c.execute("select * from mission_config order by sort_order")]
        status = {m["kind"]: m for m in state["missions"]}
        bank = []
        for row in c.execute("select * from questions order by subject, id desc limit 600"):
            item = dict(row)
            payload = json.loads(row["payload"])
            item["flag"] = payload.get("flag", "")
            item["type_label"] = qlib.TYPE_LABELS.get(row["qtype"], row["qtype"])
            item["answer_text"] = qlib.describe_solution(row["qtype"], payload, row["prompt"], row["subject"])
            item["wrong_text"] = ", ".join(payload.get("choices", [])[1:])
            item["standard"] = payload.get("standard", "")
            item["has_visual"] = bool(payload.get("visual"))
            bank.append(item)
        drafts = [q for q in bank if q["status"] == "draft"]
        passages = [dict(r) for r in c.execute("select * from passages order by id desc limit 200")]
        batch_passages = {p["batch_id"]: p for p in passages if p["status"] == "draft"}
        batches = {}
        for q in drafts:
            batches.setdefault(q["batch_id"], []).append(q)
        counts = {k: sum(1 for q in bank if q["subject"] == k and q["status"] == "approved") for k in KINDS}
        needs_practice = [dict(r) for r in c.execute(
            """select q.subject, q.prompt, q.qtype, q.payload, s.misses, s.right_first, s.last_day
               from question_stats s join questions q on q.id = s.question_id
               where q.status='approved' and s.box <= 1 and s.misses > 0
               order by s.misses desc, s.last_day desc limit 15""")]
        for item in needs_practice:
            item["answer_text"] = qlib.describe_solution(
                item["qtype"], json.loads(item.pop("payload")), item["prompt"], item["subject"])
        context = {
            "csrf": csrf_token(request),
            "state": state,
            "configs": configs,
            "status": status,
            "bank": [q for q in bank if q["status"] != "draft"],
            "batches": batches,
            "batch_passages": batch_passages,
            "passages": [p for p in passages if p["status"] != "draft"],
            "passage_kinds": PASSAGE_KINDS,
            "science_domains": " ".join(domain_list(c, "science_domains")),
            "public_domain_domains": " ".join(domain_list(c, "public_domain_domains")),
            "counts": counts,
            "draft_counts": {k: sum(1 for q in drafts if q["subject"] == k) for k in KINDS},
            "day_names": [("0", "Mon"), ("1", "Tue"), ("2", "Wed"), ("3", "Thu"), ("4", "Fri"), ("5", "Sat"),
                          ("6", "Sun")],
            "needs_practice": needs_practice,
            "speech_available": bool(speech_engine(c)),
            "pause_keys": PAUSE_KEYS, "grounded_days": GROUNDED_DAYS,
            "claude_spend": round(month_spend(c), 2),
            "manager_chats": {k: [dict(r) for r in c.execute(
                "select role, display from manager_messages where subject=? and conversation=? and display != '' "
                "order by id", (k, manager_conversation(c, k)))] for k in KINDS},
            "suggestions": {k: [{**dict(r), "prompts": [q["prompt"] for q in c.execute(
                f"select prompt from questions where id in ({','.join('?' * len(json.loads(r['question_ids'])))})",
                json.loads(r["question_ids"]))]} for r in c.execute(
                "select * from manager_suggestions where subject=? and status='pending' order by id", (k,))]
                for k in KINDS},
            "claude_cap": claude_cap(c),
            "browser": {
                "installed": policy_installed(),
                "path": str(policy_path()),
                "enforce": get_setting(c, "enforce_allowlist", "1") == "1",
                "google_signin": get_setting(c, "allow_google_signin", "1") == "1",
                "extra_hosts": get_setting(c, "extra_hosts"),
                "now": allowed_patterns(c, rewards_open(c)),
                "rewards": allowed_patterns(c, True),
            },
            "screen": screen_time_summary(c),
            "night": {**night_settings(c), "on": in_night(c),
                      "playable": bool(night_embed_url(night_settings(c)["playlist"]))},
            "kinds": KINDS,
            "todays_passages": todays_passages(c),
            "type_labels": qlib.TYPE_LABELS,
            "picture_labels": visuals.LABELS,
            "picture_examples": visuals.EXAMPLES,
            "subject_types": qlib.SUBJECT_TYPES,
            "activity": [dict(r) for r in c.execute("select * from activity order by id desc limit 200")],
            "report": weekly_report(c),
            "s": {
                "child_name": get_setting(c, "child_name"),
                "typing_accuracy": get_setting(c, "typing_accuracy", "90"),
                "round_size": get_setting(c, "round_size", "5"),
                "round_pass": get_setting(c, "round_pass", "4"),
                "typing_strict": get_setting(c, "typing_strict") == "1",
                "reward_minutes": get_setting(c, "reward_minutes", "45"),
                "claude_monthly_cap": get_setting(c, "claude_monthly_cap", "0"),
                "youtube_url": get_setting(c, "youtube_url"),
            },
            "youtube_effective": youtube_destination(c),
            "games": [dict(r) for r in c.execute("select * from games order by sort_order, id")],
            "websites": [dict(r) for r in c.execute("select * from websites order by sort_order, id")],
            "games_on": service_on(c, "games"),
            "youtube_on": service_on(c, "youtube"),
            "pc": gaming_pc_summary(),
            "flash": request.session.pop("flash", ""),
            "new_token": request.session.pop("new_token", ""),
            "pc_test": request.session.pop("pc_test", None),
            "flash_error": request.session.pop("flash_error", ""),
            "on_pi": is_local(request),
            "maintenance": maintenance_summary(c),
            "voice": voice_summary(c),
            "scroll_review": request.session.pop("scroll_review", False),
            "default_credentials": using_default_credentials(),
            "ai_enabled": bool(anthropic_key()),
            "claude": claude_settings_summary(c),
        }
    return templates.TemplateResponse(request, "parent.html", context)


@app.post("/login")
def login(request: Request, password: str = Form(""), pin: str = Form(""), remember: str = Form("")):
    ip = request.client.host if request.client else "unknown"
    if throttled(ip):
        return login_page(request, "Too many attempts. Wait a minute and try again.", 429)
    if (password and password_ok(password)) or (pin and pin_ok(pin)):
        record_login(ip, True)
        request.session.clear()
        request.session["parent"] = True
        # On the Pi itself (which the child uses) a sign-in is always short; elsewhere it can be remembered.
        ttl = "kiosk" if is_local(request) else ("remember" if remember else "normal")
        request.session["ttl"] = ttl
        request.session["expires"] = time.time() + SIGN_IN_TTL[ttl]
        with database() as c:
            log(c, "Parent signed in")
        return RedirectResponse("/parent", 303)
    record_login(ip, False)
    return login_page(request, "That password or PIN was not correct.", 401)


@app.post("/logout")
def logout(request: Request, sign_out: str = Form("")):
    """'Child screen': on the Pi this always signs the parent out (the child uses it); on a parent's own
    device it just shows the child screen, and 'Sign out' signs out."""
    if sign_out or is_local(request):
        request.session.clear()
    return RedirectResponse("/", 303)


def claude_finished(request: Request, message: str) -> None:
    """Tell the parent a Claude job is done, and bring the new draft set into view on the next page."""
    request.session["flash"] = message
    request.session["scroll_review"] = True


def back(tab: str) -> RedirectResponse:
    with database() as c:  # every parent change may change what the browser may open
        sync_url_policy(c)
    return RedirectResponse(f"/parent#{tab}", 303)


def clean(value: str, limit: int) -> str:
    return value.strip()[:limit]


@app.post("/parent/settings", dependencies=[Depends(parent_post)])
def save_settings(
    child_name: str = Form(...),
    typing_accuracy: int = Form(...),
    round_size: int = Form(5),
    round_pass: int = Form(4),
    typing_strict: str = Form(""),
    reward_minutes: int = Form(45),
    claude_monthly_cap: float = Form(0),
    youtube_url: str = Form(""),
):
    child_name, youtube_url = clean(child_name, 40), clean(youtube_url, 500)
    if not child_name:
        raise HTTPException(400, "Child name is required")
    if not 1 <= typing_accuracy <= 100:
        raise HTTPException(400, "Typing accuracy must be 1 to 100")
    if not 0 <= claude_monthly_cap <= 1000:
        raise HTTPException(400, "The monthly Claude cap must be between $0 (no cap) and $1000")
    if not 0 <= reward_minutes <= 600:
        raise HTTPException(400, "Daily reward minutes must be 0 to 600 (0 means no limit)")
    if not (1 <= round_size <= 10 and 1 <= round_pass <= round_size):
        raise HTTPException(400, "Questions per mission must be 1 to 10, and the pass mark cannot exceed it")
    if youtube_url and not valid_url(youtube_url):
        raise HTTPException(400, "The YouTube address must start with http:// or https://")
    with database() as c:
        for key, value in {
            "child_name": child_name, "typing_accuracy": typing_accuracy, "round_size": round_size,
            "round_pass": round_pass, "typing_strict": "1" if typing_strict else "0", "reward_minutes": reward_minutes,
            "claude_monthly_cap": f"{claude_monthly_cap:.2f}",
            "youtube_url": youtube_url,
        }.items():
            set_setting(c, key, str(value))
        log(c, "Settings saved")
    return back("settings")


def mission_round_rules(size_text: str, pass_text: str) -> tuple:
    """A mission's own (questions per round, right answers needed) from the form; (None, None) when both are
    empty (the general setting). One empty box gets a default; a clear message says what is wrong otherwise."""
    size_text, pass_text = size_text.strip(), pass_text.strip()
    if not size_text and not pass_text:
        return None, None
    with database() as c:
        general_size, general_pass = int(get_setting(c, "round_size", "5")), int(get_setting(c, "round_pass", "4"))
    numbers = []
    for text, name in ((size_text, "Questions per round"), (pass_text, "Right answers needed")):
        if text and not text.isdigit():
            raise HTTPException(400, f"{name} must be a whole number (you entered \"{text[:10]}\").")
        numbers.append(int(text) if text else None)
    size, needed = numbers
    if size is None:
        size = general_size
    if not 1 <= size <= MAX_ROUND_SIZE:
        raise HTTPException(400, f"Questions per round must be between 1 and {MAX_ROUND_SIZE} (you entered {size}).")
    if needed is None:  # the same share as the general setting, e.g. 4 of 5 -> 8 of 10
        needed = min(size, max(1, round(size * general_pass / general_size)))
    if needed < 1:
        raise HTTPException(400, "Right answers needed must be at least 1.")
    if needed > size:
        raise HTTPException(400, f"Right answers needed ({needed}) can't be more than the questions per round "
                                 f"({size}). For example: 10 questions per round, 8 right answers needed.")
    return size, needed


@app.post("/parent/night", dependencies=[Depends(parent_post)])
def save_night(enabled: str = Form(""), start: str = Form(...), end: str = Form(...), playlist: str = Form("")):
    if not parse_clock_time(start) or not parse_clock_time(end):
        raise HTTPException(400, "Choose a start and an end time, like 20:00 and 07:00")
    if parse_clock_time(start) == parse_clock_time(end):
        raise HTTPException(400, "The start and end times must be different")
    lines = [line.strip() for line in playlist.splitlines() if line.strip()]
    if len(lines) > 50:
        raise HTTPException(400, "Up to 50 links, please")
    for number, line in enumerate(lines, 1):
        if not night_entry(line):
            raise HTTPException(400, f"Line {number} isn't a YouTube video or playlist link: {line[:80]}")
    playlist = "\n".join(line[:300] for line in lines)
    with database() as c:
        for key, value in (("night_enabled", "1" if enabled else "0"), ("night_start", start.strip()),
                           ("night_end", end.strip()), ("night_playlist", playlist)):
            set_setting(c, key, value)
        log(c, f"Night mode {'on' if enabled else 'off'}: {start.strip()} to {end.strip()}")
    return back("settings")


@app.post("/parent/night/now", dependencies=[Depends(parent_post)])
def night_now(action: str = Form(...)):
    """Start night mode now, or skip it, until the next morning; or go back to the schedule."""
    if action not in ("start", "skip", "schedule"):
        raise HTTPException(400)
    with database() as c:
        until = next_morning_ts(c, datetime.fromtimestamp(now_ts()))
        override = {"start": {"mode": "on", "until": until}, "skip": {"mode": "off", "until": until}}.get(action)
        set_setting(c, "night_override", json.dumps(override) if override else "")
        log(c, {"start": "Night mode started by a parent", "skip": "Night mode turned off until the morning",
                "schedule": "Night mode back on its schedule"}[action])
    return back("today")


@app.post("/parent/mission/{kind}", dependencies=[Depends(parent_post)])
def save_mission(kind: str, title: str = Form(...), active: str = Form(""), required: str = Form(""),
                 days: list[str] = Form(default=[]), days_present: str = Form(""),
                 round_size: str = Form(""), round_pass: str = Form(""), rules_present: str = Form("")):
    if kind not in KINDS:
        raise HTTPException(404)
    title = clean(title, 40)
    if not title:
        raise HTTPException(400, "A title is required")
    rules = None
    if rules_present:
        rules = mission_round_rules(round_size, round_pass)
    with database() as c:
        if rules:
            c.execute("update mission_config set round_size=?, round_pass=? where kind=?", (*rules, kind))
        c.execute("update mission_config set title=?, active=?, required=? where kind=?",
                  (title, int(bool(active)), int(bool(required)), kind))
        if days_present:
            chosen = "".join(sorted({d for d in days if d in EVERY_DAY and len(d) == 1}))
            if not chosen:
                raise HTTPException(400, "Pick at least one day (or untick Active to turn the mission off)")
            c.execute("update mission_config set days=? where kind=?", (chosen, kind))
        log(c, f"{kind} mission settings saved")
    return back("missions")


@app.post("/parent/mission/{kind}/toggle", dependencies=[Depends(parent_post)])
def toggle_mission(kind: str):
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        row = c.execute("select active from mission_config where kind=?", (kind,)).fetchone()
        c.execute("update mission_config set active=? where kind=?", (0 if row["active"] else 1, kind))
        log(c, f"{kind} mission turned {'off' if row['active'] else 'on'}")
    return back("missions")


@app.post("/parent/mission/{kind}/reset", dependencies=[Depends(parent_post)])
def reset_mission(kind: str):
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        reopen_mission(c, kind)
        log(c, f"{kind} mission reopened by parent")
    return back("today")


@app.post("/parent/rewards", dependencies=[Depends(parent_post)])
def rewards_control(action: str = Form(...), days: str = Form("")):
    with database() as c:
        if action in ("ground", "lock"):
            if days not in GROUNDED_DAYS:
                raise HTTPException(400, "Choose how long Grounded Mode lasts")
            until = (date.fromisoformat(today()) + timedelta(days=int(days) - 1)).isoformat() if days else ""
            set_setting(c, "rewards_locked", "1")
            set_setting(c, "grounded_until", until)
            action = f"Grounded Mode on ({GROUNDED_DAYS[days].lower()})"
        elif action in ("unground", "unlock"):
            set_setting(c, "rewards_locked", "0")
            set_setting(c, "grounded_until", "")
            action = "Grounded Mode off"
        elif action == "override":
            set_setting(c, "override_day", today())
        elif action == "clear_override":
            set_setting(c, "override_day", "")
        else:
            raise HTTPException(400, "Unknown action")
        log(c, action if action.startswith("Grounded") else f"Rewards control: {action}")
    return back("today")


# --------------------------------------------------------------------------
# Game pictures: each game's Steam store picture, saved on the Pi (the kiosk browser only loads Lesson Gate)
# --------------------------------------------------------------------------
STEAM_ART_HOSTS = (".steamstatic.com", ".steampowered.com")
GAME_ART_MAX = 2_000_000       # bytes
GAME_ART_RETRY = 3600          # seconds before trying a missing picture again
_art_tries: dict = {}
_art_lock = threading.Lock()


def game_art_path(app_id: str) -> Path:
    return data_dir() / "game-art" / f"{app_id}.img"


def steam_art_url(app_id: str) -> str:
    """The store picture's address from Steam's store API (newer games use addresses with a code in them);
    the usual address when the API doesn't answer."""
    try:
        with urllib.request.urlopen(f"https://store.steampowered.com/api/appdetails?appids={app_id}",
                                    timeout=10) as response:
            url = json.load(response)[app_id]["data"]["header_image"]
        if isinstance(url, str):
            return url
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        pass
    return f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg"


def steam_art_host(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").endswith(STEAM_ART_HOSTS)


def fetch_game_art(app_id: str) -> bool:
    """Download one game's picture from Steam (at most once an hour per game). Only Steam's own image servers,
    only a JPEG or PNG under 2 MB; it is kept as data, never opened as anything else."""
    if not re.fullmatch(r"\d{1,10}", app_id or ""):
        return False
    with _art_lock:
        if time.time() - _art_tries.get(app_id, 0) < GAME_ART_RETRY:
            return False
        _art_tries[app_id] = time.time()
    url = steam_art_url(app_id)
    if not steam_art_host(url):
        return False
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            if not steam_art_host(response.geturl()):  # redirected elsewhere
                return False
            data = response.read(GAME_ART_MAX + 1)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    if len(data) > GAME_ART_MAX or not data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        return False
    path = game_art_path(app_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_bytes(data)
    part.replace(path)
    return True


def fetch_game_art_later(app_id: str) -> None:
    threading.Thread(target=fetch_game_art, args=(app_id,), daemon=True).start()


@app.get("/game-art/{game_id}")
def game_art(game_id: int):
    """A game's picture for the game buttons (by Lesson Gate's game number, so no App ID is in the page)."""
    with database() as c:
        row = c.execute("select app_id from games where id=?", (game_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    path = game_art_path(row["app_id"])
    if not path.exists():
        fetch_game_art_later(row["app_id"])  # e.g. a game added before pictures existed, or no internet then
        raise HTTPException(404)
    data = path.read_bytes()
    return Response(data, media_type="image/png" if data.startswith(b"\x89PNG") else "image/jpeg",
                    headers={"Cache-Control": "max-age=3600", "X-Content-Type-Options": "nosniff"})


@app.post("/parent/games", dependencies=[Depends(parent_post)])
def add_game(name: str = Form(...), app_id: str = Form(...), pause_key: str = Form("")):
    name, parsed = clean(name, 60), steam_app_id(app_id)
    if pause_key not in PAUSE_KEYS:
        raise HTTPException(400, "Unknown pause key")
    if not name or not parsed:
        raise HTTPException(400, "Enter a game name and a Steam App ID (or a store.steampowered.com/app/... link)")
    with database() as c:
        if c.execute("select 1 from games where app_id=?", (parsed,)).fetchone():
            raise HTTPException(409, "That game is already in the list")
        order = c.execute("select coalesce(max(sort_order), 0) + 1 from games").fetchone()[0]
        c.execute("insert into games(name, app_id, sort_order, pause_key) values(?,?,?,?)",
                  (name, parsed, order, pause_key))
        log(c, f"Game added: {name}")
    fetch_game_art_later(parsed)  # its picture from Steam, in the background
    return back("games")


@app.post("/parent/games/{game_id}/pause-key", dependencies=[Depends(parent_post)])
def set_pause_key(game_id: int, pause_key: str = Form("")):
    if pause_key not in PAUSE_KEYS:
        raise HTTPException(400, "Unknown pause key")
    with database() as c:
        c.execute("update games set pause_key=? where id=?", (pause_key, game_id))
    return back("games")


@app.post("/parent/time/add", dependencies=[Depends(parent_post)])
def add_time(minutes: int = Form(15)):
    if not 1 <= minutes <= 120:
        raise HTTPException(400, "Add between 1 and 120 minutes")
    with database() as c:
        current = int(get_setting(c, "bonus_minutes", "0") or 0) if get_setting(c, "bonus_day") == today() else 0
        set_setting(c, "bonus_day", today())
        set_setting(c, "bonus_minutes", str(min(current + minutes, 600)))
        log(c, f"Parent added {minutes} minutes of reward time")
    return back("today")


@app.post("/parent/games/{game_id}/toggle", dependencies=[Depends(parent_post)])
def toggle_game(game_id: int):
    with database() as c:
        row = c.execute("select name, enabled from games where id=?", (game_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        c.execute("update games set enabled=? where id=?", (0 if row["enabled"] else 1, game_id))
        log(c, f"Game {'disabled' if row['enabled'] else 'enabled'}: {row['name']}")
    return back("games")


@app.post("/parent/games/{game_id}/delete", dependencies=[Depends(parent_post)])
def delete_game(game_id: int):
    with database() as c:
        row = c.execute("select name from games where id=?", (game_id,)).fetchone()
        if row:
            c.execute("delete from games where id=?", (game_id,))
            log(c, f"Game removed: {row['name']}")
    return back("games")


@app.post("/parent/services/{service}/toggle", dependencies=[Depends(parent_post)])
def toggle_service(service: str):
    if service not in ("games", "youtube"):
        raise HTTPException(404)
    with database() as c:
        now = not service_on(c, service)
        set_setting(c, "service_" + service, "1" if now else "0")
        log(c, f"Service {service} turned {'on' if now else 'off'}")
    return back("services")


@app.post("/parent/websites", dependencies=[Depends(parent_post)])
def add_website(name: str = Form(...), url: str = Form(...), scope: str = Form("domain")):
    if scope not in ("domain", "host"):
        raise HTTPException(400, "Unknown scope")
    name, url = clean(name, 30), clean(url, 500)
    if url and "://" not in url and not re.match(r"[^/:@]+(:\d+)?(/|$)", url):
        raise HTTPException(400, "Enter a website address like https://example.org")
    if url and "://" not in url:
        url = "https://" + url
    if not name or not valid_url(url):
        raise HTTPException(400, "Enter a name and a website address (https://...)")
    with database() as c:
        if c.execute("select 1 from websites where url=?", (url,)).fetchone():
            raise HTTPException(409, "That website is already in the list")
        order = c.execute("select coalesce(max(sort_order), 0) + 1 from websites").fetchone()[0]
        c.execute("insert into websites(name, url, sort_order, scope) values(?,?,?,?)", (name, url, order, scope))
        log(c, f"Website added: {name}")
    return back("services")


@app.post("/parent/browser-lock", dependencies=[Depends(parent_post)])
def browser_lock_settings(enforce: str = Form(""), google_signin: str = Form(""), extra_hosts: str = Form("")):
    hosts = []
    for item in extra_hosts.replace(",", " ").split():
        item = item.strip().lower()
        if "://" in item:
            item = urlparse(item).hostname or ""
        if not re.fullmatch(r"\.?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", item):
            raise HTTPException(400, f"Not a website address: {item[:60]}")
        hosts.append(item)
    if len(hosts) > 40:
        raise HTTPException(400, "Use at most 40 extra addresses")
    with database() as c:
        set_setting(c, "enforce_allowlist", "1" if enforce else "0")
        set_setting(c, "allow_google_signin", "1" if google_signin else "0")
        set_setting(c, "extra_hosts", " ".join(hosts))
        log(c, "Browser lock settings saved")
    return back("services")


@app.post("/parent/websites/{site_id}/toggle", dependencies=[Depends(parent_post)])
def toggle_website(site_id: int):
    with database() as c:
        row = c.execute("select name, enabled from websites where id=?", (site_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        c.execute("update websites set enabled=? where id=?", (0 if row["enabled"] else 1, site_id))
        log(c, f"Website {'disabled' if row['enabled'] else 'enabled'}: {row['name']}")
    return back("services")


@app.post("/parent/websites/{site_id}/delete", dependencies=[Depends(parent_post)])
def delete_website(site_id: int):
    with database() as c:
        row = c.execute("select name from websites where id=?", (site_id,)).fetchone()
        if row:
            c.execute("delete from websites where id=?", (site_id,))
            log(c, f"Website removed: {row['name']}")
    return back("services")


# --------------------------------------------------------------------------
# Question bank and Claude-curated homework sets (parent approves before the child sees them)
# --------------------------------------------------------------------------
QUESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "qtype": {"type": "string", "enum": list(qlib.TYPE_LABELS)},
        "prompt": {"type": "string"},
        "answer": {"type": "string"},
        "wrong_choices": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": {"type": "string"}},
        "groups": {"type": "array", "items": {"type": "string"}},
        "visual_json": {"type": "string"},
        "standard": {"type": "string"},
        "sort_items": {"type": "array", "items": {
            "type": "object", "properties": {"text": {"type": "string"}, "group": {"type": "integer"}},
            "required": ["text", "group"], "additionalProperties": False}},
        "hint": {"type": "string"},
        "explanation": {"type": "string"},
    },
    "required": ["qtype", "prompt", "answer", "wrong_choices", "items", "groups", "sort_items", "visual_json",
                 "standard", "hint", "explanation"],
    "additionalProperties": False,
}
BATCH_SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": QUESTION_SCHEMA}},
    "required": ["questions"],
    "additionalProperties": False,
}
TYPE_RULES = {
    "entry": "entry: the child types a short answer. 'answer' is that answer.",
    "choice": "choice: multiple choice. 'answer' is the correct option; 'wrong_choices' has 3 plausible wrong options.",
    "letters": "letters: the child builds a word from scrambled letters. 'prompt' is a clue (never the word itself); 'answer' is one lowercase word of letters only.",
    "order": "order: the child puts 3 to 6 items in order. 'items' lists them in the correct order; 'prompt' says how to order them.",
    "sort": "sort: the child sorts 4 to 8 items into two groups. 'groups' has the two group names; 'sort_items' lists each item with its group (0 or 1).",
    "set_clock": "set_clock: the child drags the hands of a clock. 'prompt' says what to show (e.g. 'Show 4:30 on the clock'); 'answer' is the time like 4:30, in 5-minute steps.",
    "shade_fraction": "shade_fraction: the child clicks parts of a picture to shade a fraction. 'answer' is the fraction like 3/4; 'visual_json' may give {\"shape\": \"bar\" or \"circle\", \"parts\": N} (N must split evenly into the fraction).",
}
PICTURE_RULES = (
    "Any 'entry' or 'choice' math, time & measurement or science question may show a picture: put ONE JSON object in "
    "'visual_json' (or an empty string for no picture). Lesson Gate draws it exactly and checks your answer "
    "against it, so the answer must be what the picture shows. Picture types: "
    '{"type":"clock","hour":1-12,"minute":0-59}; '
    '{"type":"fraction","shape":"bar"|"circle","parts":2-12,"shaded":0-parts}; '
    '{"type":"array","rows":1-10,"cols":1-10,"item":"dot"|"star"|"square"|"apple"}; '
    '{"type":"number_line","start":0-100,"end":start+1..start+20,"ticks_per_unit":1-8,"mark":tick index}; '
    '{"type":"bar_graph","style":"bar"|"picture","scale":1|2|5|10,"title":"...","categories":[{"label":"...","value":0-50}, 2-6 of them]}; '
    '{"type":"area"|"perimeter","rects":[[x,y,width,height], 1-3 touching rectangles on a 12x12 grid]}; '
    '{"type":"money","coins":{"quarter":n,"dime":n,"nickel":n,"penny":n},"bills":{"one":n,"five":n}}; '
    '{"type":"base_ten","hundreds":0-9,"tens":0-9,"ones":0-9}. '
    "Never write the answer inside the prompt. In 'standard', give the Common Core Grade 3 standard code the "
    "question practices (e.g. 3.MD.A.1), aligned to the 3rd grade curriculum."
)
MAX_IMAGES = 5


# Estimated prices in dollars per million tokens: (input, output, cache read). Cache writes cost 1.25x input.
# From Anthropic's published pricing; unknown models are priced at the highest rate listed so the cap errs safe.
MODEL_PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-fable-5-2": (8.00, 40.00, 0.20),
}
WEB_SEARCH_PRICE = 0.01  # dollars per search


class ClaudeCapReached(Exception):
    pass


def this_month() -> str:
    return today()[:7]


def month_spend(c) -> float:
    return c.execute("select coalesce(sum(cost), 0) from api_usage where month=?", (this_month(),)).fetchone()[0]


def claude_cap(c) -> float:
    try:
        return float(get_setting(c, "claude_monthly_cap", "0") or 0)
    except ValueError:
        return 0.0


def cap_reached(c) -> bool:
    cap = claude_cap(c)
    return cap > 0 and month_spend(c) >= cap


def require_claude(feature: str = "") -> None:
    """Route guard for every Claude feature: a key must be set and the monthly cap not reached."""
    if not anthropic_key():
        raise HTTPException(400, "Add your Claude API key in Settings > Claude")
    with database() as c:
        if cap_reached(c):
            raise HTTPException(403, f"This month's Claude cap (${claude_cap(c):.2f}) has been reached. "
                                     "Raise it in Settings, or wait until next month.")


def estimate_cost(model: str, usage) -> float:
    price_in, price_out, price_cached = MODEL_PRICES.get(model, max(MODEL_PRICES.values()))
    get = lambda name: int(getattr(usage, name, 0) or 0)  # noqa: E731
    searches = int(getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0)
    dollars = (get("input_tokens") * price_in + get("output_tokens") * price_out
               + get("cache_read_input_tokens") * price_cached
               + get("cache_creation_input_tokens") * price_in * 1.25) / 1_000_000
    return dollars + searches * WEB_SEARCH_PRICE


def key_file() -> Path:
    return data_dir() / "anthropic_api_key"


def anthropic_key() -> str:
    """The Claude API key saved in Settings (a file only the app's user can read), else the .env value."""
    try:
        saved = key_file().read_text().strip()
    except OSError:
        saved = ""
    return saved or os.getenv("ANTHROPIC_API_KEY", "")


def claude_model() -> str:
    with database() as c:
        return get_setting(c, "claude_model") or os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")


def claude_client():
    from anthropic import Anthropic  # imported lazily so the app starts without the key
    return Anthropic(api_key=anthropic_key())


def claude_create(feature: str, **kwargs):
    """Every Claude request goes through here: it checks the monthly cap first and records the cost."""
    model = kwargs.pop("model", None) or claude_model()
    with database() as c:
        if cap_reached(c):
            raise ClaudeCapReached("monthly cap reached")
    response = claude_client().messages.create(model=model, **kwargs)
    usage = getattr(response, "usage", None)
    with database() as c:
        g = lambda name: int(getattr(usage, name, 0) or 0)  # noqa: E731
        c.execute(
            """insert into api_usage(ts, month, feature, model, input_tokens, output_tokens, cache_read,
                                     cache_write, web_searches, cost) values(?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now().isoformat(timespec="seconds"), this_month(), feature, model, g("input_tokens"),
             g("output_tokens"), g("cache_read_input_tokens"), g("cache_creation_input_tokens"),
             int(getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0),
             estimate_cost(model, usage)))
    return response


def response_json(message) -> dict:
    """The JSON answer from a structured-output reply. With thinking on, the first block may be a
    thinking block, so find the text block instead of assuming it comes first."""
    if message.stop_reason == "refusal":
        raise ValueError("Claude declined this request")
    text = next((b.text for b in message.content if getattr(b, "type", "") == "text"), None)
    if text is None:
        raise ValueError("no text in Claude's reply")
    return json.loads(text)


def image_media_type(raw: bytes):
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def call_claude_batch(subject: str, notes: str, images: list, count: int) -> list:
    """Ask Claude for a set of original practice questions. images: [(bytes, media_type)]."""
    content = [{"type": "image", "source": {
        "type": "base64", "media_type": media, "data": base64.b64encode(raw).decode()}} for raw, media in images]
    rules = question_rules(subject)
    content.append({"type": "text", "text": (
        f"You write {subject} practice for a 3rd grade child (about 8 years old). "
        + ("The attached photos are the child's homework or class material. " if images else "")
        + (f"Parent's note: {notes}\n" if notes else "")
        + f"Create {count} original questions practicing the same skills and topics, at 3rd grade level, "
        "friendly and clear. Do NOT copy any question from the photos word for word, and do not include "
        "any names or personal details. Mix question types where sensible. Allowed types:\n"
        + rules + "\nFor every question give a short, kind hint and a one or two sentence explanation. "
        "Unused fields must be empty (empty string or empty list). "
        + ("For typing, 'prompt' is the sentence to copy and 'answer' repeats it. " if subject == "typing" else "")
        + "Return only the requested schema.")})
    message = claude_create(
        "homework",
        max_tokens=4000,
        output_config={"format": {"type": "json_schema", "schema": BATCH_SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    return response_json(message)["questions"]


@app.post("/ai/homework", dependencies=[Depends(parent_post)])
async def ai_homework(
    request: Request,
    subject: str = Form(...),
    notes: str = Form(""),
    count: int = Form(8),
    files: list[UploadFile] = File(default=[]),
):
    notes = clean(notes, 500)
    if subject not in KINDS or not 3 <= count <= 12:
        raise HTTPException(400, "Choose a subject and 3 to 12 questions")
    require_claude()
    images = []
    for upload in files:
        if not upload.filename:
            continue
        raw = await upload.read()
        media = image_media_type(raw)
        if not media or len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(400, "Use JPG or PNG images under 5 MB")
        images.append((raw, media))
    if len(images) > MAX_IMAGES:
        raise HTTPException(400, f"Upload at most {MAX_IMAGES} photos at a time")
    if not images and not notes:
        raise HTTPException(400, "Add a homework photo or describe what your child is learning")
    try:
        raw_questions = call_claude_batch(subject, notes, images, count)
    except Exception:
        raise HTTPException(502, "Claude could not produce a question set. Try again.")
    with database() as c:
        batch_id = c.execute("select coalesce(max(batch_id), 0) + 1 from questions").fetchone()[0]
        saved = 0
        for raw in raw_questions[:count]:
            try:
                add_question(c, subject, raw, "draft", source="claude", batch_id=batch_id)
                saved += 1
            except (ValueError, AttributeError, TypeError):
                continue  # drop anything that fails validation
        if not saved:
            raise HTTPException(502, "Claude's questions did not pass validation. Try again.")
        log(c, f"Claude drafted {saved} {subject} questions for review")
    claude_finished(request, f"Claude finished: {saved} new {subject} question{'' if saved == 1 else 's'} "
                             "ready for review below.")
    return back("questions")


# --------------------------------------------------------------------------
# Pictures a parent uploads for a question (a science diagram, a map, a photo). Kept on the Pi only.
# --------------------------------------------------------------------------
IMAGE_TYPES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"),
               (b"GIF89a", "image/gif"))
IMAGE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'",
                 "Cache-Control": "no-store"}


def image_type(data: bytes) -> str:
    """The picture's type from its first bytes (PNG, JPEG, GIF or WebP); "" for anything else (SVG included)."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return next((kind for magic, kind in IMAGE_TYPES if data.startswith(magic)), "")


def read_image_upload(upload) -> bytes:
    """The uploaded picture's bytes, or b"" when no file was chosen. Raises 400 for anything else."""
    if upload is None or not getattr(upload, "filename", ""):
        return b""
    data = upload.file.read(MAX_IMAGE_BYTES + 1)
    if not data:
        return b""
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(400, "That picture is too big (5 MB at most)")
    if not image_type(data):
        raise HTTPException(400, "Choose a PNG, JPEG, GIF or WebP picture")
    return data


def question_image_path(name: str) -> Path:
    return data_dir() / "question-images" / name


def set_question_image(c, question_id: int, data: bytes) -> None:
    """Store a picture for the question (b"" removes it) and delete the one it replaces."""
    row = c.execute("select image from questions where id=?", (question_id,)).fetchone()
    name = ""
    if data:
        name = secrets.token_hex(12) + ".img"
        path = question_image_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    c.execute("update questions set image=? where id=?", (name, question_id))
    old = row["image"] if row else ""
    if old and re.fullmatch(r"[0-9a-f]{24}\.img", old):
        question_image_path(old).unlink(missing_ok=True)


def image_response(name: str) -> Response:
    path = question_image_path(name) if re.fullmatch(r"[0-9a-f]{24}\.img", name or "") else None
    if not path or not path.exists():
        raise HTTPException(404)
    data = path.read_bytes()
    return Response(data, media_type=image_type(data) or "application/octet-stream", headers=IMAGE_HEADERS)


@app.post("/parent/questions/{question_id}/image", dependencies=[Depends(parent_post)])
def upload_question_image(question_id: int, image: UploadFile = File(None)):
    data = read_image_upload(image)
    if not data:
        raise HTTPException(400, "Choose a picture first")
    with database() as c:
        question_row(c, question_id)
        set_question_image(c, question_id, data)
        log(c, "Picture added to a question")
    return back("questions")


@app.post("/parent/questions/{question_id}/image/remove", dependencies=[Depends(parent_post)])
def remove_question_image(question_id: int):
    with database() as c:
        question_row(c, question_id)
        set_question_image(c, question_id, b"")
        log(c, "Picture removed from a question")
    return back("questions")


@app.get("/parent/questions/{question_id}/image")
def parent_question_image(request: Request, question_id: int):
    if not is_parent(request):
        raise HTTPException(403)
    with database() as c:
        row = question_row(c, question_id)
    return image_response(row["image"])


@app.get("/round/{kind}/image")
def round_image(kind: str, practice: str = ""):
    """The current question's uploaded picture (like visual.svg, only ever the question on his screen)."""
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        mission = active_mission(c, kind)
        rnd = get_round(c, mission["id"], kind) if mission and (mission["status"] != "complete" or practice == "1") \
            else None
        q = current_question(c, rnd) if rnd else None
    if not q:
        raise HTTPException(404)
    return image_response(q["image"])


@app.post("/parent/questions", dependencies=[Depends(parent_post)])
def add_manual_question(
    subject: str = Form(...), qtype: str = Form("entry"), prompt: str = Form(...), answer: str = Form(""),
    wrong_choices: str = Form(""), items: str = Form(""), hint: str = Form(""), explanation: str = Form(""),
    group_a: str = Form(""), group_b: str = Form(""), items_a: str = Form(""), items_b: str = Form(""),
    picture_type: str = Form(""), picture_text: str = Form(""), parts: str = Form(""), shape: str = Form("bar"),
    image: UploadFile = File(None),
):
    raw = {"qtype": qtype, "prompt": prompt, "answer": answer, "wrong_choices": wrong_choices,
           "items": items, "hint": hint, "explanation": explanation,
           "group_a": group_a, "group_b": group_b, "items_a": items_a, "items_b": items_b,
           "parts": parts, "shape": shape}
    try:
        if picture_type and qtype not in ("set_clock", "shade_fraction"):
            raw["visual"] = visuals.from_text(picture_type, picture_text)
        qlib.normalize(subject, raw)
    except ValueError as error:
        raise HTTPException(400, str(error))
    picture = read_image_upload(image)
    with database() as c:
        question_id = add_question(c, subject, raw, "approved")
        if picture:
            set_question_image(c, question_id, picture)
        reopen_mission(c, subject)
        log(c, f"{subject} question added" + (" with a picture" if picture else ""))
    return back("questions")


def question_row(c, question_id: int):
    row = c.execute("select * from questions where id=?", (question_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    return row


@app.post("/parent/questions/{question_id}/approve", dependencies=[Depends(parent_post)])
def approve_question(question_id: int):
    with database() as c:
        row = question_row(c, question_id)
        c.execute("update questions set status='approved' where id=?", (question_id,))
        if row["passage_id"]:
            c.execute("update passages set status='approved' where id=? and status='draft'", (row["passage_id"],))
        reopen_mission(c, row["subject"])
        log(c, f"{row['subject']} question approved and published")
    return back("questions")


@app.post("/parent/questions/{question_id}/retire", dependencies=[Depends(parent_post)])
def retire_question(question_id: int):
    with database() as c:
        question_row(c, question_id)
        c.execute("update questions set status='retired' where id=?", (question_id,))
        log(c, "Question retired")
    return back("questions")


@app.post("/parent/questions/{question_id}/delete", dependencies=[Depends(parent_post)])
def delete_question(question_id: int):
    with database() as c:
        question_row(c, question_id)
        set_question_image(c, question_id, b"")
        c.execute("delete from questions where id=?", (question_id,))
        log(c, "Question deleted")
    return back("questions")


@app.post("/parent/batches/{batch_id}/approve", dependencies=[Depends(parent_post)])
def approve_batch(batch_id: int):
    with database() as c:
        subjects = {r["subject"] for r in c.execute(
            "select subject from questions where batch_id=? and status='draft'", (batch_id,))}
        tag = c.execute("select list_tag from questions where batch_id=? and list_tag is not null limit 1",
                        (batch_id,)).fetchone()
        if tag and get_setting(c, f"batch_{batch_id}_retire_lists") == "1":
            retire_old_lists(c, tag[0])
        c.execute("update questions set status='approved' where batch_id=? and status='draft'", (batch_id,))
        c.execute("update passages set status='approved' where batch_id=? and status='draft'", (batch_id,))
        for subject in subjects:
            reopen_mission(c, subject)
        log(c, f"Question set approved and published ({', '.join(sorted(subjects)) or 'nothing to approve'})")
    return back("questions")


@app.post("/parent/batches/{batch_id}/discard", dependencies=[Depends(parent_post)])
def discard_batch(batch_id: int):
    with database() as c:
        c.execute("delete from questions where batch_id=? and status='draft'", (batch_id,))
        c.execute("delete from passages where batch_id=? and status='draft'", (batch_id,))
        log(c, "Draft question set discarded")
    return back("questions")


# --------------------------------------------------------------------------
# Weekly spelling lists
# --------------------------------------------------------------------------
MAX_LIST_WORDS = 25
LISTEN_PROMPT = "Listen and spell the word."
SPELLING_SCHEMA = {
    "type": "object",
    "properties": {
        "words": {"type": "array", "items": {
            "type": "object",
            "properties": {"word": {"type": "string"}, "clue": {"type": "string"}, "hint": {"type": "string"}},
            "required": ["word", "clue", "hint"], "additionalProperties": False}},
        "typing_sentences": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["words", "typing_sentences"],
    "additionalProperties": False,
}


def parse_spelling_list(text: str) -> list:
    """Lines of 'word' or 'word: clue' (commas also separate plain words). Returns [(word, clue)]."""
    entries, bad, seen = [], [], set()
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")] if ":" not in line else [line]
        for part in parts:
            m = re.fullmatch(r"([A-Za-z]{2,15})\s*(?::\s*(.{1,200}))?", part)
            if not m:
                bad.append(part[:30])
                continue
            word = m.group(1).lower()
            if word not in seen:
                seen.add(word)
                entries.append((word, (m.group(2) or "").strip()))
    if bad:
        raise ValueError("These are not single words (letters only): " + ", ".join(bad[:8]))
    if not entries:
        raise ValueError("Enter at least one word")
    if len(entries) > MAX_LIST_WORDS:
        raise ValueError(f"Use at most {MAX_LIST_WORDS} words")
    return entries


def blank_word(clue: str, word: str) -> str:
    """Make sure a clue never gives the answer away."""
    return re.sub(rf"\b{re.escape(word)}\w*", "____", clue, flags=re.IGNORECASE)


def retire_old_lists(c, keep_tag: str) -> None:
    c.execute("update questions set status='retired' where list_tag is not null and list_tag != ? "
              "and status='approved'", (keep_tag,))


def call_claude_spelling(words: list) -> dict:
    text = (
        "You help a 3rd grade child (about 8 years old) practice this week's spelling words: "
        + ", ".join(words) + ".\n"
        "For EACH word give: 'clue', one short, friendly fill-in-the-blank sentence where the word is replaced "
        "by ____ (never write the word itself); and 'hint', a gentle hint that does not spell the word. "
        "Also give 'typing_sentences': 4 simple sentences of 6 to 12 words for typing practice, each using one or "
        "more of the words, with normal capitals and punctuation. No names or personal details. "
        "Return only the requested schema.")
    message = claude_create(
        "spelling-list",
        max_tokens=3000,
        output_config={"format": {"type": "json_schema", "schema": SPELLING_SCHEMA}},
        messages=[{"role": "user", "content": [{"type": "text", "text": text}]}],
    )
    return response_json(message)


@app.post("/parent/spelling-list", dependencies=[Depends(parent_post)])
def import_spelling_list(request: Request, words: str = Form(...), use_claude: str = Form(""),
                         retire_old: str = Form("")):
    try:
        entries = parse_spelling_list(words)
    except ValueError as error:
        raise HTTPException(400, str(error))
    tag = f"list-{datetime.now().isoformat(timespec='seconds')}-{secrets.token_hex(3)}"

    if not use_claude:
        with database() as c:
            if retire_old:
                retire_old_lists(c, tag)
            for word, clue in entries:
                add_question(c, "spelling", {"qtype": "letters", "prompt": blank_word(clue, word) or LISTEN_PROMPT,
                                             "answer": word}, "approved", source="spelling-list", list_tag=tag)
            reopen_mission(c, "spelling")
            log(c, f"Spelling list added ({len(entries)} words)")
        request.session["flash"] = f"Spelling list added: {len(entries)} words are ready for him."
        return back("questions")

    require_claude()
    try:
        result = call_claude_spelling([w for w, _ in entries])
        from_claude = {str(item["word"]).strip().lower(): item for item in result.get("words", [])}
        sentences = [str(x) for x in result.get("typing_sentences", [])][:6]
    except Exception:
        raise HTTPException(502, "Claude could not write the spelling practice. Try again, or untick 'Use Claude'.")
    with database() as c:
        batch_id = c.execute("select coalesce(max(batch_id), 0) + 1 from questions").fetchone()[0]
        for word, clue in entries:
            item = from_claude.get(word, {})
            prompt = blank_word(clue or str(item.get("clue", "")), word) or LISTEN_PROMPT
            hint = blank_word(str(item.get("hint", "")), word)
            add_question(c, "spelling", {"qtype": "letters", "prompt": prompt, "answer": word, "hint": hint},
                         "draft", source="spelling-list", batch_id=batch_id, list_tag=tag)
        for sentence in sentences:
            try:
                add_question(c, "typing", {"prompt": sentence}, "draft", source="spelling-list",
                             batch_id=batch_id, list_tag=tag)
            except ValueError:
                continue
        if retire_old:
            set_setting(c, f"batch_{batch_id}_retire_lists", "1")
        log(c, f"Claude drafted spelling practice for {len(entries)} words")
    claude_finished(request, f"Claude finished: spelling practice for {len(entries)} words is ready for review below.")
    return back("questions")


# --------------------------------------------------------------------------
# Passages: reading passages and science Learn cards with questions about them
# --------------------------------------------------------------------------
PASSAGE_LABELS = {"public_domain": "Real passage (public domain)", "in_my_words": "In Claude's words, from sources",
                  "parent": "Your own text", "story": "Original story (written by Claude)"}
SOURCED_QUESTION_SCHEMA = {
    "type": "object",
    "properties": {**QUESTION_SCHEMA["properties"],
                   "evidence": {"type": "string"}, "source_quote": {"type": "string"},
                   "source_url": {"type": "string"}},
    "required": QUESTION_SCHEMA["required"] + ["evidence", "source_quote", "source_url"],
    "additionalProperties": False,
}
PASSAGE_SET_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"}, "passage": {"type": "string"},
        "source_title": {"type": "string"}, "source_url": {"type": "string"},
        "questions": {"type": "array", "items": SOURCED_QUESTION_SCHEMA},
    },
    "required": ["title", "passage", "source_title", "source_url", "questions"],
    "additionalProperties": False,
}


def question_rules(subject: str) -> str:
    rules = "\n".join(TYPE_RULES[t] for t in qlib.SUBJECT_TYPES[subject])
    return rules + ("\n" + PICTURE_RULES if subject in qlib.PICTURE_SUBJECTS else "")


def save_passage_set(c, subject, kind, title, body, source_title, source_url, raw_questions, pages, count):
    """Store a draft passage and the questions that pass the checks. Returns (batch_id, saved, dropped).

    Every question's 'evidence' must appear in the passage the child reads. For passages written in
    Claude's words, its 'source_quote' must also appear on the fetched page it cites.
    """
    batch_id = c.execute("select coalesce(max(batch_id), 0) + 1 from questions").fetchone()[0]
    passage_id = c.execute(
        """insert into passages(subject, title, body, kind, source_title, source_url, status, batch_id, created_at)
           values(?,?,?,?,?,?,'draft',?,?)""",
        (subject, clean(title, 120), body, kind, clean(source_title, 120), source_url, batch_id,
         datetime.now().isoformat(timespec="seconds"))).lastrowid
    saved = dropped = 0
    for raw in raw_questions[:count]:
        try:
            evidence = clean(str(raw.get("evidence", "")), 400)
            url = str(raw.get("source_url") or source_url)
            if not sources.contains(evidence, body):
                raise ValueError("answer is not supported by the passage")
            if kind == "in_my_words":
                page = pages.get(url)
                if page is None or not sources.contains(str(raw.get("source_quote", "")), page):
                    raise ValueError("fact is not supported by the cited page")
            add_question(c, subject, raw, "draft", source="claude", batch_id=batch_id, passage_id=passage_id,
                         evidence=evidence, source_url=url if kind != "parent" else "")
            saved += 1
        except (ValueError, AttributeError, TypeError, KeyError):
            dropped += 1
    if not saved:
        raise ValueError("none of the questions passed the source checks")
    return batch_id, saved, dropped


def call_claude_passage_questions(subject: str, title: str, text: str, count: int) -> dict:
    """Questions about a passage the parent pasted (no web access)."""
    prompt = (
        f"Here is a {subject} passage for a 3rd grade child (about 8 years old), titled '{title}':\n\n"
        f"<passage>\n{text}\n</passage>\n\n"
        f"Write {count} questions about it that a child can answer by reading it. Allowed types:\n"
        + question_rules(subject) + "\n"
        "For each question, 'evidence' must be copied word for word from the passage (3 to 30 words) and "
        "support the answer. Leave 'source_quote' and 'source_url' empty, and leave the top-level 'title', "
        "'passage', 'source_title' and 'source_url' empty. Give a kind hint and a short explanation. "
        "Unused fields must be empty. Return only the requested schema.")
    message = claude_create(
        "passage-questions",
        max_tokens=8000,
        output_config={"format": {"type": "json_schema", "schema": PASSAGE_SET_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    return response_json(message)


def used_titles(subject: str) -> str:
    """The titles of this subject's passages (newest first), so Claude picks something new; "" if none."""
    with database() as c:
        titles = [r["title"] for r in c.execute(
            "select distinct title from passages where subject=? and title != '' order by id desc limit 40", (subject,))]
    return "; ".join(titles)


def call_claude_story(topic: str, count: int) -> dict:
    """An original short story for a 3rd grader with comprehension questions, like a class reading worksheet."""
    prompt = (
        "Write an ORIGINAL short story for a 3rd grade child (about 8 years old), like the short stories in a "
        "3rd grade reading comprehension worksheet: 150 to 280 words, a title, a main character with a small "
        "problem that gets solved, clear order of events, a few descriptive words, and simple dialogue. "
        "Kind and age-appropriate; no real people, brands or scary content. Do not retell a story that already "
        "exists." + (f" The story is about: {topic}." if topic else " Choose an everyday topic a child enjoys.")
        + (f" He already has these stories, so make this one clearly different: {used}." if (used := used_titles("reading")) else "")
        + f"\nPut the title in 'title' and the story in 'passage' (blank lines between paragraphs). Then write "
        f"{count} questions about it, mixed like a worksheet: the main idea, a character's feelings or why "
        "they did something, details, the meaning of a word in the story, and, if possible, one 'order' "
        "question putting 3 or 4 events in the order they happened. Most should be multiple choice; use typed "
        "answers only for one-word answers. Allowed types:\n" + question_rules("reading") + "\n"
        "For each question, 'evidence' must be copied word for word from YOUR story (3 to 30 words) and support "
        "the answer. Leave 'source_title', 'source_url', 'source_quote' and each question's 'source_url' empty. "
        "Give a kind hint and a short explanation. Unused fields must be empty. Return only the requested schema.")
    message = claude_create(
        "story-writing",
        max_tokens=8000,
        output_config={"format": {"type": "json_schema", "schema": PASSAGE_SET_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    return response_json(message)


@app.post("/parent/passages/story", dependencies=[Depends(parent_post)])
def passage_story(request: Request, topic: str = Form(""), count: int = Form(5)):
    """An original reading story with questions, drafted by Claude and checked like every passage."""
    if not 3 <= count <= 8:
        raise HTTPException(400, "Choose 3 to 8 questions")
    topic = clean(topic, 200)
    require_claude()
    try:
        result = call_claude_story(topic, count)
        story = str(result.get("passage") or "").strip()[:6000]
        title = clean(str(result.get("title") or ""), 120) or "A Short Story"
        raw_questions = [q for q in result.get("questions", []) if isinstance(q, dict)]
    except Exception:
        raise HTTPException(502, "Claude could not write a story. Try again.")
    if len(sources.words(story)) < 60:
        raise HTTPException(502, "Claude's story was too short. Try again.")
    try:
        with database() as c:
            _, saved, dropped = save_passage_set(c, "reading", "story", title, story, "", "", raw_questions, {}, count)
            log(c, f"Claude wrote the story '{title}' with {saved} questions ({dropped} dropped by checks)")
    except ValueError as error:
        raise HTTPException(502, f"Claude's questions did not pass the checks ({error}). Try again.")
    claude_finished(request, f"Claude finished: the story '{title}' and {saved} questions are ready for review below"
                             + (f" ({dropped} dropped by the checks)." if dropped else "."))
    return back("questions")


@app.post("/parent/passages/own-text", dependencies=[Depends(parent_post)])
def passage_from_own_text(request: Request, subject: str = Form(...), title: str = Form(""),
                          text: str = Form(...), count: int = Form(4)):
    text = (text or "").strip()[:6000]
    if subject not in PASSAGE_KINDS or not 3 <= count <= 8:
        raise HTTPException(400, "Choose reading or science and 3 to 8 questions")
    if len(sources.words(text)) < 30:
        raise HTTPException(400, "Paste a passage of at least a few sentences")
    require_claude()
    try:
        result = call_claude_passage_questions(subject, clean(title, 120) or "Passage", text, count)
        raw_questions = [q for q in result.get("questions", []) if isinstance(q, dict)]
    except Exception:
        raise HTTPException(502, "Claude could not write questions for this passage. Try again.")
    try:
        with database() as c:
            _, saved, dropped = save_passage_set(c, subject, "parent", title or "Passage", text, "", "",
                                                 raw_questions, {}, count)
            log(c, f"Claude drafted {saved} questions for your {subject} passage ({dropped} dropped by checks)")
    except ValueError as error:
        raise HTTPException(502, f"Claude's questions did not pass the checks ({error}). Try again.")
    claude_finished(request, f"Claude finished: {saved} questions for your passage are ready for review below"
                             + (f" ({dropped} dropped by the checks)." if dropped else "."))
    return back("questions")


@app.post("/parent/passages/{passage_id}/{action}", dependencies=[Depends(parent_post)])
def passage_action(passage_id: int, action: str):
    if action not in ("retire", "restore", "delete"):
        raise HTTPException(404)
    with database() as c:
        row = c.execute("select subject from passages where id=?", (passage_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        if action == "delete":
            c.execute("delete from questions where passage_id=?", (passage_id,))
            c.execute("delete from passages where id=?", (passage_id,))
        else:
            c.execute("update passages set status=? where id=?",
                      ("retired" if action == "retire" else "approved", passage_id))
        log(c, f"Passage {action}d")
    return back("questions")


# --------------------------------------------------------------------------
# Sourcing from approved websites (Claude's web search and web fetch tools)
# --------------------------------------------------------------------------
DEFAULT_SCIENCE_DOMAINS = "spaceplace.nasa.gov scijinks.gov usgs.gov si.edu amnh.org kids.nationalgeographic.com"
DEFAULT_PUBLIC_DOMAIN_DOMAINS = "gutenberg.org wikisource.org read.gov"
HOST_PATTERN = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+"


def domain_list(c, key: str) -> list:
    default = DEFAULT_SCIENCE_DOMAINS if key == "science_domains" else DEFAULT_PUBLIC_DOMAIN_DOMAINS
    return (get_setting(c, key) or default).split()


def fetched_pages(blocks, domains) -> dict:
    """Pull the text of every page web_fetch returned, keyed by URL. Only allowed domains are kept."""
    pages = {}
    for block in blocks:
        d = block.model_dump() if hasattr(block, "model_dump") else block
        if not isinstance(d, dict) or d.get("type") != "web_fetch_tool_result":
            continue
        result = d.get("content") or {}
        if not isinstance(result, dict) or result.get("type") != "web_fetch_result":
            continue  # an error result (blocked, too large, not found)
        url = result.get("url") or ""
        document = result.get("content") or {}
        source = document.get("source") or {}
        if source.get("type") == "text" and source.get("data") and sources.host_allowed(url, domains):
            pages[url] = {"title": document.get("title") or url, "text": source["data"]}
    return pages


def research_sources(goal: str, domains: list) -> dict:
    """Step 1: Claude searches and reads pages, but only on the allowed sites. Returns {url: page}."""
    tools = [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 4, "allowed_domains": domains},
        {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 3, "allowed_domains": domains,
         "max_content_tokens": 15000},
    ]
    messages = [{"role": "user", "content": goal + (
        "\nSearch the allowed sites, then use web_fetch to read the 1 to 3 best pages in full. "
        "When you have read them, reply with one line per page: its URL.")}]
    pages = {}
    for _ in range(4):  # a long server-side tool turn can pause; send it back to continue
        response = claude_create("passage-research", max_tokens=8000, tools=tools, messages=messages)
        pages.update(fetched_pages(response.content, domains))
        if response.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": response.content})
    return pages


def call_claude_sourced(subject: str, mode: str, topic: str, pages: dict, count: int, note: str = "") -> dict:
    """Step 2: write the passage and questions from the fetched pages only (structured output, no tools)."""
    source_text = "\n\n".join(
        f'<source url="{url}" title="{page["title"]}">\n{page["text"]}\n</source>' for url, page in pages.items())
    if mode == "public_domain":
        task = ("Choose ONE short, complete piece from the sources (a fable, poem, or story excerpt of 80 to 300 "
                "words) that suits a 3rd grade child" + (f", about: {topic}" if topic else "") + ". Copy it into "
                "'passage' EXACTLY, word for word, from the source text above, never from memory: choose a piece "
                "whose whole text is inside one source. Keep its spelling as printed; leave out page numbers, "
                "footnote marks and illustration captions. Set 'title', 'source_title' and 'source_url'. "
                "Leave each question's 'source_quote' empty." + (f"\n{note}" if note else ""))
    else:
        size = "60 to 150 words, a short 'Learn' card" if subject == "science" else "120 to 220 words"
        task = (f"Write an original passage of {size} about: {topic}, for a 3rd grade child, in your own "
                "simple words, using ONLY facts stated in the sources. Do not copy sentences from the sources. "
                "Set 'title', and 'source_title'/'source_url' to the main source. For each question, "
                "'source_quote' must be copied word for word (3 to 30 words) from the source page that states "
                "the fact, and 'source_url' must be that page's URL.")
    prompt = (
        f"{source_text}\n\n{task}\nThen write {count} questions a child can answer from the passage. "
        "Allowed types:\n" + question_rules(subject) + "\nFor each question, 'evidence' must be copied word "
        "for word (3 to 30 words) from YOUR passage and support the answer. Give a kind hint and a short "
        "explanation. Unused fields must be empty. Return only the requested schema.")
    message = claude_create(
        "passage-writing",
        max_tokens=8000,
        output_config={"format": {"type": "json_schema", "schema": PASSAGE_SET_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    return response_json(message)


def check_sourced_passage(mode: str, result: dict, pages: dict, public_domains: list) -> tuple:
    """Lesson Gate's own checks on Claude's passage. Returns (passage, source_url, source_title)."""
    passage = str(result.get("passage") or "").strip()
    url = str(result.get("source_url") or "")
    if not 40 <= len(sources.words(passage)) <= 600:
        raise ValueError("the passage is missing or the wrong length")
    if url not in pages:
        raise ValueError("the passage does not cite a page that was actually read")
    if mode == "public_domain":
        if not sources.host_allowed(url, public_domains):
            raise ValueError("a word-for-word passage must come from a public-domain site")
        if not sources.copied_from(passage, pages[url]["text"], str(result.get("title") or "")):
            raise ValueError("the passage is not word for word from its source")
    elif any(sources.copies_too_much(passage, page["text"]) for page in pages.values()):
        raise ValueError("the passage copies too much text from a source")
    return passage, url, str(result.get("source_title") or pages[url]["title"])


def create_sourced_passage(subject: str, mode: str, topic: str, count: int) -> str:
    """Research approved sites, write a passage set, run the source checks and save it as a draft.
    Returns a short summary. Raises ValueError with a parent-readable reason."""
    if subject == "science":
        mode = "in_my_words"
    with database() as c:
        public_domains = domain_list(c, "public_domain_domains")
        domains = public_domains if mode == "public_domain" else domain_list(c, "science_domains")
    used = used_titles(subject)
    goal = (f"Find public-domain children's reading (fables, poems or short stories) suitable for a 3rd grader"
            + (f" about: {topic}." if topic else ", any topic; pick something less well known than the usual first "
               "choices.") + (f" He already has these, so find a different one: {used}." if used else "")) \
        if mode == "public_domain" else \
           f"Find kid-friendly, accurate pages about: {topic} (for a 3rd grade {subject} lesson)."
    try:
        pages = research_sources(goal, domains)
    except Exception:
        raise ValueError("Claude could not search the approved sites. Try again later.")
    if not pages:
        raise ValueError("No usable pages were found on the approved sites. Try a different topic.")
    note = ""
    for attempt in (1, 2):  # a public-domain copy that fails the word-for-word check gets one more try
        try:
            result = call_claude_sourced(subject, mode, topic, pages, count, note)
            raw_questions = [q for q in result.get("questions", []) if isinstance(q, dict)]
        except Exception:
            raise ValueError("Claude could not write from the sources. Try again.")
        try:
            passage, url, title = check_sourced_passage(mode, result, pages, public_domains)
            break
        except ValueError as error:
            if attempt == 1 and mode == "public_domain":
                note = (f"Your previous passage failed Lesson Gate's check: {error}. This time copy it exactly from "
                        "one <source> above, a piece that is complete inside that source, changing nothing.")
                continue
            raise ValueError(f"The draft did not pass the source checks: {error}. Try again.")
    try:
        with database() as c:
            _, saved, dropped = save_passage_set(
                c, subject, mode, str(result.get("title") or topic or "Passage"), passage, title, url,
                raw_questions, {u: p["text"] for u, p in pages.items()}, count)
            log(c, f"Claude drafted a {subject} passage from {url} with {saved} questions "
                   f"({dropped} dropped by the source checks)")
    except ValueError as error:
        raise ValueError(f"The draft did not pass the source checks: {error}. Try again.")
    return f"Drafted '{result.get('title') or topic}' from {url}: {saved} questions kept, {dropped} dropped by checks."


@app.post("/parent/passages/sourced", dependencies=[Depends(parent_post)])
def passage_from_sources(request: Request, subject: str = Form(...), mode: str = Form("in_my_words"),
                         topic: str = Form(""), count: int = Form(4)):
    topic = clean(topic, 200)
    if subject not in PASSAGE_KINDS or mode not in ("public_domain", "in_my_words") or not 3 <= count <= 8:
        raise HTTPException(400, "Choose reading or science, a source type, and 3 to 8 questions")
    if (mode == "in_my_words" or subject == "science") and not topic:
        raise HTTPException(400, "Describe the topic")
    require_claude()
    try:
        summary = create_sourced_passage(subject, mode, topic, count)
    except ValueError as error:
        raise HTTPException(502, str(error))
    claude_finished(request, "Claude finished. " + summary + " It's ready for review below.")
    return back("questions")


@app.post("/parent/passages/domains", dependencies=[Depends(parent_post)])
def save_passage_domains(science_domains: str = Form(""), public_domain_domains: str = Form("")):
    lists = {}
    for key, value in (("science_domains", science_domains), ("public_domain_domains", public_domain_domains)):
        hosts = []
        for item in value.replace(",", " ").split():
            item = item.strip().lower()
            if "://" in item:
                item = urlparse(item).hostname or ""
            if not re.fullmatch(HOST_PATTERN, item):
                raise HTTPException(400, f"Not a website address: {item[:60]}")
            hosts.append(item)
        if not 1 <= len(hosts) <= 20:
            raise HTTPException(400, "Each list needs 1 to 20 sites")
        lists[key] = " ".join(dict.fromkeys(hosts))
    with database() as c:
        for key, value in lists.items():
            set_setting(c, key, value)
        log(c, "Approved source sites saved")
    return back("questions")


# --------------------------------------------------------------------------
# Claude manager: one assistant per subject, run from the Pi with tools over the local database.
# It can read the bank and his answer history, create DRAFT questions, and suggest retirements.
# It never publishes anything to the child; drafts and suggestions wait for the parent.
# --------------------------------------------------------------------------
MANAGER_MAX_STEPS = 8
MANAGER_SYSTEM = """You manage the {subject} questions in Lesson Gate, a learning app for a 3rd grade student \
(about 8 years old). You are talking with the student's parent.

You can look at the question bank and the student's answer history with your tools, create new questions as a \
DRAFT set (the parent reviews and approves drafts on the Questions page before the student ever sees them), and \
suggest questions to retire (the parent clicks Apply to accept a suggestion). You cannot publish questions or \
change what the student sees yourself, so never say that you did.

Look at the data with your tools before you describe how the student is doing; never guess numbers. Call the \
student "the student" or "he". Keep replies short and practical for a busy parent. When creating questions, keep \
them original, accurate and right for a 3rd grader, and give each a kind hint and a short explanation.
{subject_notes}"""
SUBJECT_NOTES = {
    "spelling": "For spelling words use the 'letters' type with a fill-in-the-blank clue that never contains the word.",
    "typing": "Typing questions are 'entry' type: the prompt is the sentence to copy (6 to 12 words).",
    "reading": "For a new reading passage use draft_passage_from_sites; standalone questions also work.",
    "science": "For a new science Learn card use draft_passage_from_sites; standalone questions also work.",
    "measurement": "Time & Measurement follows Common Core Grade 3 Measurement and Data (3.MD): telling time to the "
                   "minute and elapsed time, liquid volume and mass (liters, grams, kilograms), picture and bar "
                   "graphs, area and perimeter, and money review. Use pictures (clock, bar_graph, area, perimeter, "
                   "money) and set_clock questions often.",
}


def manager_tools(subject: str) -> list:
    question_item = dict(QUESTION_SCHEMA)
    tools = [
        {"name": "get_overview", "strict": True,
         "description": "Summary of this subject: question counts by status, mastered and struggling counts, "
                        "questions due for review, and the student's daily results for the last 14 days.",
         "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
        {"name": "list_questions", "strict": True,
         "description": "List questions in this subject with their answers and the student's stats "
                        "(times seen, right first time, misses, mastery box 0-4, last result). Max 60.",
         "input_schema": {"type": "object", "properties": {
             "status": {"type": "string", "enum": ["approved", "draft", "retired", "all"]},
             "search": {"type": "string", "description": "Optional text to match in the question; empty for all."}},
             "required": ["status", "search"], "additionalProperties": False}},
        {"name": "get_answer_history", "strict": True,
         "description": "Every answer the student gave in this subject over the last N days (max 60): per "
                        "question the sequence of results (first = right first try, second = right after a hint, "
                        "third = right after the explanation, missed).",
         "input_schema": {"type": "object", "properties": {"days": {"type": "integer"}},
                          "required": ["days"], "additionalProperties": False}},
        {"name": "create_draft_questions", "strict": True,
         "description": "Create new questions as ONE draft set for the parent to review. They do not reach the "
                        f"student until approved. Allowed types for {subject}: "
                        + ", ".join(qlib.SUBJECT_TYPES[subject]) + ". " + question_rules(subject).replace("\n", " "),
         "input_schema": {"type": "object", "properties": {
             "questions": {"type": "array", "items": question_item}},
             "required": ["questions"], "additionalProperties": False}},
        {"name": "suggest_retire", "strict": True,
         "description": "Suggest retiring approved questions (for example mastered, duplicate or confusing ones). "
                        "This only creates a suggestion; the parent decides.",
         "input_schema": {"type": "object", "properties": {
             "question_ids": {"type": "array", "items": {"type": "integer"}},
             "reason": {"type": "string"}},
             "required": ["question_ids", "reason"], "additionalProperties": False}},
    ]
    if subject in PASSAGE_KINDS:
        tools.append({"name": "draft_passage_from_sites", "strict": True,
                      "description": "Find a passage on the parent's approved websites and draft it with questions "
                                     "(runs the source checks; saved as a draft for review). mode 'public_domain' = a "
                                     "real story or poem word for word (reading only); 'in_my_words' = true nonfiction.",
                      "input_schema": {"type": "object", "properties": {
                          "topic": {"type": "string"},
                          "mode": {"type": "string", "enum": ["public_domain", "in_my_words"]},
                          "count": {"type": "integer"}},
                          "required": ["topic", "mode", "count"], "additionalProperties": False}})
    return tools


def question_brief(row, stats=None) -> dict:
    payload = json.loads(row["payload"])
    item = {"id": row["id"], "type": row["qtype"], "status": row["status"], "question": row["prompt"],
            "answer": qlib.describe_solution(row["qtype"], payload, row["prompt"], row["subject"])}
    if stats:
        item.update(seen=stats["seen"], right_first=stats["right_first"], misses=stats["misses"],
                    box=stats["box"], last_result=stats["last_result"], last_day=stats["last_day"])
    return item


def run_manager_tool(subject: str, name: str, args: dict, activity: list) -> str:
    """Execute one manager tool on the Pi. Returns JSON text for the tool_result."""
    if name == "get_overview":
        with database() as c:
            counts = dict(c.execute("select status, count(*) from questions where subject=? group by status",
                                    (subject,)).fetchall())
            stats = c.execute(
                """select sum(s.box >= ?), sum(s.box <= 1 and s.misses > 0), sum(s.due_day <= ?)
                   from question_stats s join questions q on q.id = s.question_id
                   where q.subject=? and q.status='approved'""", (MASTERED_BOX, today(), subject)).fetchone()
            since = (date.fromisoformat(today()) - timedelta(days=13)).isoformat()
            daily = [dict(r) for r in c.execute(
                """select day, count(*) as answers, sum(result='first') as first_try, sum(result='missed') as missed
                   from answer_log where subject=? and day>=? group by day order by day""", (subject, since))]
            passages = c.execute("select count(*) from passages where subject=? and status='approved'",
                                 (subject,)).fetchone()[0]
        activity.append("Looked at the overview")
        return json.dumps({"questions_by_status": counts, "mastered": stats[0] or 0, "struggling": stats[1] or 0,
                           "due_for_review": stats[2] or 0, "approved_passages": passages, "last_14_days": daily})
    if name == "list_questions":
        status, search = args.get("status", "approved"), clean(str(args.get("search", "")), 100)
        sql = "select * from questions where subject=?"
        params = [subject]
        if status != "all":
            sql, params = sql + " and status=?", params + [status]
        if search:
            sql, params = sql + " and prompt like ?", params + [f"%{search}%"]
        with database() as c:
            rows = c.execute(sql + " order by id desc limit 60", params).fetchall()
            stats = {r["question_id"]: r for r in c.execute("select * from question_stats")}
            items = [question_brief(r, stats.get(r["id"])) for r in rows]
        activity.append(f"Listed {len(items)} questions")
        return json.dumps(items)
    if name == "get_answer_history":
        days = max(1, min(int(args.get("days", 14)), 60))
        since = (date.fromisoformat(today()) - timedelta(days=days - 1)).isoformat()
        with database() as c:
            rows = c.execute(
                """select a.question_id, q.prompt, group_concat(a.result, ' ') as results, max(a.day) as last_day
                   from answer_log a join questions q on q.id = a.question_id
                   where a.subject=? and a.day>=? group by a.question_id order by last_day desc limit 80""",
                (subject, since)).fetchall()
        activity.append(f"Read {days} days of answers")
        return json.dumps([dict(r) for r in rows])
    if name == "create_draft_questions":
        saved, problems = 0, []
        with database() as c:
            batch_id = c.execute("select coalesce(max(batch_id), 0) + 1 from questions").fetchone()[0]
            for raw in (args.get("questions") or [])[:12]:
                try:
                    raw = dict(raw)
                    if raw.get("qtype") == "letters":
                        raw["prompt"] = blank_word(str(raw.get("prompt", "")), str(raw.get("answer", "")).lower())
                    add_question(c, subject, raw, "draft", source="manager", batch_id=batch_id)
                    saved += 1
                except (ValueError, TypeError, AttributeError) as error:
                    problems.append(f"{str(raw.get('prompt', ''))[:40]}: {error}")
            if saved:
                log(c, f"Claude manager drafted {saved} {subject} questions")
        activity.append(f"Drafted {saved} questions for your review")
        return json.dumps({"drafted": saved, "rejected": problems,
                           "note": "Saved as a draft set; the parent reviews it on the Questions page."})
    if name == "suggest_retire":
        reason = clean(str(args.get("reason", "")), 300)
        with database() as c:
            ids = [r["id"] for r in c.execute(
                f"select id from questions where subject=? and status='approved' and id in "
                f"({','.join('?' * len(args.get('question_ids') or [0]))})",
                (subject, *[int(i) for i in (args.get("question_ids") or [0])]))]
            if ids:
                c.execute("insert into manager_suggestions(subject, kind, question_ids, reason, created_at) "
                          "values(?,?,?,?,?)", (subject, "retire", json.dumps(ids), reason,
                                                datetime.now().isoformat(timespec="seconds")))
        activity.append(f"Suggested retiring {len(ids)} questions")
        return json.dumps({"suggested": ids, "note": "The parent will see an Apply button for this suggestion."})
    if name == "draft_passage_from_sites" and subject in PASSAGE_KINDS:
        try:
            summary = create_sourced_passage(subject, str(args.get("mode", "in_my_words")),
                                             clean(str(args.get("topic", "")), 200),
                                             max(3, min(int(args.get("count", 4)), 8)))
        except ValueError as error:
            summary = f"Not drafted: {error}"
        activity.append("Searched approved sites for a passage")
        return json.dumps({"result": summary})
    return json.dumps({"error": f"unknown tool {name}"})


def block_dict(block) -> dict:
    return block.model_dump(exclude_none=True) if hasattr(block, "model_dump") else dict(block)


def manager_conversation(c, subject: str) -> int:
    return int(get_setting(c, f"manager_conversation_{subject}", "1") or 1)


def manager_history(c, subject: str) -> list:
    rows = c.execute("select role, content from manager_messages where subject=? and conversation=? order by id",
                     (subject, manager_conversation(c, subject))).fetchall()
    return [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]


def save_manager_message(subject: str, role: str, content, display: str = "") -> None:
    with database() as c:
        c.execute("insert into manager_messages(subject, conversation, role, content, display, created_at) "
                  "values(?,?,?,?,?,?)", (subject, manager_conversation(c, subject), role, json.dumps(content),
                                          display, datetime.now().isoformat(timespec="seconds")))


def run_manager(subject: str, text: str) -> dict:
    """One parent message through the tool loop. The conversation is stored append-only, so earlier
    turns (including thinking blocks) are sent back exactly as they were received."""
    with database() as c:
        history = manager_history(c, subject)
        name_free_system = MANAGER_SYSTEM.format(subject=subject, subject_notes=SUBJECT_NOTES.get(subject, ""))
    user_turn = [{"type": "text", "text": text}]
    save_manager_message(subject, "user", user_turn, text)
    messages = history + [{"role": "user", "content": user_turn}]
    activity, reply = [], ""
    for _ in range(MANAGER_MAX_STEPS):
        try:
            response = claude_create("manager", max_tokens=8000, system=name_free_system,
                                     tools=manager_tools(subject), messages=messages,
                                     cache_control={"type": "ephemeral"})
        except ClaudeCapReached:
            reply = "This month's Claude cap has been reached, so I stopped. You can raise it in Settings."
            break
        content = [block_dict(b) for b in response.content]
        reply = "\n\n".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
        save_manager_message(subject, "assistant", content, reply)
        messages.append({"role": "assistant", "content": content})
        if response.stop_reason == "refusal":
            reply = reply or "Claude declined that request. Try asking another way."
            break
        if response.stop_reason != "tool_use":
            break
        results = []
        for block in content:
            if block.get("type") == "tool_use":
                try:
                    output = run_manager_tool(subject, block["name"], block.get("input") or {}, activity)
                except Exception as error:  # report the problem to Claude instead of failing the chat
                    output = json.dumps({"error": f"tool failed: {type(error).__name__}"})
                results.append({"type": "tool_result", "tool_use_id": block["id"], "content": output})
        save_manager_message(subject, "user", results)
        messages.append({"role": "user", "content": results})
    else:
        reply = reply or "I ran out of steps on that one. Try a smaller request."
    return {"reply": reply or "(no reply)", "activity": activity}


def require_parent_json(request: Request) -> None:
    if not is_parent(request):
        raise HTTPException(403, "Parent login required")
    token, expected = request.headers.get("X-CSRF-Token", ""), request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(403, "Invalid form token. Reload the page and try again.")


@app.post("/parent/manager/{subject}")
async def manager_message(subject: str, request: Request):
    require_parent_json(request)
    if subject not in KINDS:
        raise HTTPException(404)
    try:
        text = clean(str((await request.json())["message"]), 2000)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Type a message")
    if not text:
        raise HTTPException(400, "Type a message")
    require_claude()
    from starlette.concurrency import run_in_threadpool
    try:
        result = await run_in_threadpool(run_manager, subject, text)
    except Exception:
        raise HTTPException(502, "Claude could not answer right now. Try again.")
    with database() as c:
        result["spend"] = round(month_spend(c), 2)
        result["drafts"] = c.execute("select count(*) from questions where subject=? and status='draft'",
                                     (subject,)).fetchone()[0]
        result["suggestions"] = c.execute("select count(*) from manager_suggestions where subject=? and "
                                          "status='pending'", (subject,)).fetchone()[0]
    return result


@app.post("/parent/manager/{subject}/new", dependencies=[Depends(parent_post)])
def manager_new_conversation(subject: str):
    if subject not in KINDS:
        raise HTTPException(404)
    with database() as c:
        set_setting(c, f"manager_conversation_{subject}", str(manager_conversation(c, subject) + 1))
    return back("questions")


@app.post("/parent/suggestions/{suggestion_id}/{action}", dependencies=[Depends(parent_post)])
def suggestion_action(suggestion_id: int, action: str):
    if action not in ("apply", "dismiss"):
        raise HTTPException(404)
    with database() as c:
        row = c.execute("select * from manager_suggestions where id=? and status='pending'",
                        (suggestion_id,)).fetchone()
        if not row:
            raise HTTPException(404, "That suggestion was already handled")
        if action == "apply" and row["kind"] == "retire":
            ids = json.loads(row["question_ids"])
            c.execute(f"update questions set status='retired' where subject=? and id in ({','.join('?' * len(ids))})",
                      (row["subject"], *ids))
            log(c, f"Applied Claude manager suggestion: retired {len(ids)} {row['subject']} questions")
        c.execute("update manager_suggestions set status=? where id=?",
                  ("applied" if action == "apply" else "dismissed", suggestion_id))
    return back("questions")


# --------------------------------------------------------------------------
# Gaming PC settings (Games tab). The token is stored on the Pi and never shown back in full.
# The Steam Link command stays in .env: it is a program the Pi runs, so it is not editable from the web.
# --------------------------------------------------------------------------
def gaming_pc_summary() -> dict:
    pc = gaming_pc()
    return {
        "url": pc["url"],
        "enabled": pc["enabled"],
        "has_token": bool(pc["token"]),
        "token_hint": ("…" + pc["token"][-4:]) if len(pc["token"]) >= 12 else ("set" if pc["token"] else ""),
        "configured": valid_url(pc["url"]) and bool(pc["token"]),
        "steamlink_command": os.getenv("STEAMLINK_COMMAND", "steamlink"),
        "exit_return": game_exit_return_setting(),
        "autostart": steamlink_autostart()[0],
        "autostart_delay": steamlink_autostart()[1],
        "keyboard_ok": virtual_keyboard.available(),
        "steamlink_installed": bool(shutil.which((shlex.split(os.getenv("STEAMLINK_COMMAND", "steamlink"))
                                                  or ["steamlink"])[0])),
    }


@app.post("/parent/gaming-pc", dependencies=[Depends(parent_post)])
def save_gaming_pc(request: Request, url: str = Form(""), token: str = Form("")):
    url, token = clean(url, 300).rstrip("/"), token.strip()
    if url and "://" not in url:
        url = "http://" + url
    if url and not valid_url(url):
        raise HTTPException(400, "Enter the PC address like http://192.168.1.50:8765")
    if token and not re.fullmatch(r"[A-Za-z0-9_\-.~]{16,200}", token):
        raise HTTPException(400, "The token must be at least 16 letters, digits or - _ . ~")
    with database() as c:
        set_setting(c, "steam_host_url", url)
        if token:  # blank keeps the saved token
            set_setting(c, "steam_host_token", token)
        log(c, "Gaming PC settings saved")
    request.session["flash"] = "Gaming PC settings saved."
    return back("games")


@app.post("/parent/gaming-pc/autostart", dependencies=[Depends(parent_post)])
def save_steamlink_autostart_delay(delay: int = Form(6)):
    if not 3 <= delay <= 30:
        raise HTTPException(400, "The delay must be 3 to 30 seconds")
    with database() as c:
        set_setting(c, "steamlink_autostart_delay", str(delay))
        log(c, f"Steam Link auto-start delay set to {delay} seconds")
    return back("games")


@app.post("/parent/gaming-pc/autostart/toggle", dependencies=[Depends(parent_post)])
def toggle_steamlink_autostart():
    with database() as c:
        now = not steamlink_autostart()[0]
        set_setting(c, "steamlink_autostart", "1" if now else "0")
        log(c, f"Steam Link auto-start turned {'on' if now else 'off'}")
    return back("games")


@app.post("/parent/gaming-pc/exit-return/toggle", dependencies=[Depends(parent_post)])
def toggle_game_exit_return():
    with database() as c:
        now = not game_exit_return_on(c)
        set_setting(c, "game_exit_return", "1" if now else "0")
        log(c, f"Back to Lesson Gate when a game closes: {'on' if now else 'off'}")
    return back("games")


@app.post("/parent/gaming-pc/new-token", dependencies=[Depends(parent_post)])
def new_gaming_pc_token(request: Request):
    token = secrets.token_urlsafe(24)
    with database() as c:
        set_setting(c, "steam_host_token", token)
        log(c, "New gaming PC token generated")
    request.session["new_token"] = token  # shown once on the next page load
    return back("games")


@app.post("/parent/gaming-pc/toggle", dependencies=[Depends(parent_post)])
def toggle_game_launching():
    with database() as c:
        now = not gaming_pc()["enabled"]
        set_setting(c, "steam_launch_enabled", "1" if now else "0")
        log(c, f"Game launching turned {'on' if now else 'off'}")
    return back("games")


@app.post("/parent/gaming-pc/test", dependencies=[Depends(parent_post)])
def test_gaming_pc(request: Request):
    try:
        reply = call_gaming_pc("/ping", {}, 5)
        reply = reply if isinstance(reply, dict) else {}
        try:
            version = int(reply.get("version") or 1)
        except (TypeError, ValueError, OverflowError):
            version = 1
        message = ("Connected to the gaming PC" + (f" ({reply['computer']})" if reply.get("computer") else "")
                   + f", helper version {version}.")
        if version < HELPER_VERSION:
            message += (" That helper is older: it starts the game before Steam Link connects, and Lesson Gate may"
                        " not notice when the game closes. Copy the latest scripts/steam_host_helper.py to the PC"
                        " and restart the helper.")
    except ValueError as error:
        message = f"Not tested: {error}."
    except urllib.error.HTTPError as error:
        message = ("The gaming PC answered but refused: the token doesn't match, or its helper is an older "
                   "version. Copy the latest scripts/steam_host_helper.py and the token to the PC."
                   if error.code in (403, 404) else f"The gaming PC answered with an error ({error.code}).")
    except (urllib.error.URLError, OSError):
        message = "Could not reach the gaming PC. Is it on, is the helper running, and is the address right?"
    request.session["pc_test"] = {"message": message, "ok": message.startswith("Connected"),
                                  "at": datetime.now().strftime("%H:%M:%S")}
    return back("games")


# --------------------------------------------------------------------------
# Screenshot of the Pi's monitor for the parent (Wayland desktop via grim). Never stored on the Pi.
# --------------------------------------------------------------------------
def wayland_session():
    """The desktop's runtime dir and Wayland socket. The service runs as the desktop user, so it may use them."""
    runtime = os.getenv("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    display = os.getenv("WAYLAND_DISPLAY")
    if not display:
        sockets = sorted(p.name for p in Path(runtime).glob("wayland-*") if not p.name.endswith(".lock"))
        display = sockets[0] if sockets else None
    return runtime, display


def capture_screen() -> bytes:
    grim = shutil.which("grim")
    if not grim:
        raise ValueError("The screenshot tool is not installed. On the Pi run: sudo apt install -y grim")
    runtime, display = wayland_session()
    if not display:
        raise ValueError("The Pi's desktop does not seem to be running.")
    env = desktop_env()
    try:
        return subprocess.run([grim, "-t", "png", "-"], capture_output=True, timeout=15, env=env, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        raise ValueError("The screenshot failed. The desktop may be locked or restarting.")


@app.get("/parent/screen.png")
def parent_screenshot(request: Request):
    if not is_parent(request):
        raise HTTPException(403, "Parent login required")
    try:
        image = capture_screen()
    except ValueError as error:
        raise HTTPException(503, str(error))
    with database() as c:
        log(c, "Parent viewed a screenshot of the screen")
    return Response(image, media_type="image/png", headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------
# Claude API key and model (Settings > Claude). The key is kept in data/anthropic_api_key (mode 600),
# outside the database so it is not copied into database backups, and is never shown back in full.
# --------------------------------------------------------------------------
MODEL_LABELS = {
    "claude-sonnet-5-5": "Claude Sonnet 5.5 (recommended: good and affordable)",
    "claude-opus-5-5": "Claude Opus 5.5 (most capable, about twice the cost)",
    "claude-haiku-5-5": "Claude Haiku 5.5 (cheapest, simpler questions)",
}


def claude_settings_summary(c) -> dict:
    saved = key_file().exists()
    key = anthropic_key()
    return {
        "source": "settings" if saved else (".env" if key else ""),
        "hint": ("…" + key[-4:]) if len(key) >= 12 else "",
        "model": get_setting(c, "claude_model") or os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"),
        "models": MODEL_LABELS,
    }


@app.post("/parent/claude", dependencies=[Depends(parent_post)])
def save_claude_settings(request: Request, api_key: str = Form(""), model: str = Form("claude-sonnet-5-5")):
    api_key = api_key.strip()
    if model not in MODEL_LABELS:
        raise HTTPException(400, "Choose one of the listed models")
    if api_key and not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,300}", api_key):
        raise HTTPException(400, "That does not look like a Claude API key (they start with sk-ant-)")
    if api_key:  # blank keeps the saved key
        path = key_file()
        path.write_text(api_key + "\n")
        path.chmod(0o600)
    with database() as c:
        set_setting(c, "claude_model", model)
        log(c, "Claude settings saved" + (" (new API key)" if api_key else ""))
    request.session["flash"] = "Claude settings saved." + (" Use Test key to check it." if api_key else "")
    return back("settings")


@app.post("/parent/claude/remove-key", dependencies=[Depends(parent_post)])
def remove_claude_key(request: Request):
    key_file().unlink(missing_ok=True)
    with database() as c:
        log(c, "Claude API key removed from Settings")
    request.session["flash"] = ("API key removed." + (" The .env key is still used." if anthropic_key() else
                                                     " Claude features are off until a key is added."))
    return back("settings")


@app.post("/parent/claude/test", dependencies=[Depends(parent_post)])
def test_claude_key(request: Request):
    """Checks the key and model with a free model lookup (no tokens are used)."""
    import anthropic
    if not anthropic_key():
        message = "No API key is saved yet."
    else:
        model = claude_model()
        try:
            claude_client().models.retrieve(model)
            message = f"The key works, and {model} is available."
        except anthropic.AuthenticationError:
            message = "Anthropic rejected this key. Check it in the Anthropic Console and paste it again."
        except anthropic.PermissionDeniedError:
            message = "This key is not allowed to use the API. Check the key's permissions in the Console."
        except anthropic.NotFoundError:
            message = f"The key works, but {model} is not available to it. Choose another model."
        except anthropic.APIConnectionError:
            message = "Could not reach Anthropic. Check the Pi's internet connection."
        except anthropic.APIError as error:
            message = f"Anthropic returned an error: {getattr(error, 'message', 'unknown')}"
    request.session["flash"] = message
    return back("settings")


# --------------------------------------------------------------------------
# Maintenance mode: the kiosk steps aside so a parent can use the Pi's desktop. It always ends by
# itself after the chosen time; the "Start Lesson Gate" desktop shortcut or the dashboard ends it sooner.
# --------------------------------------------------------------------------
def maintenance_summary(c) -> dict:
    until = maintenance_until(c)
    active = until > now_ts()
    return {"active": active, "until": datetime.fromtimestamp(until).strftime("%H:%M") if active else "",
            "minutes_left": int((until - now_ts() + 59) // 60) if active else 0}


def end_maintenance(c, who: str) -> None:
    set_setting(c, "maintenance_until", "0")
    log(c, f"Maintenance mode ended ({who})")
    sync_url_policy(c)


@app.get("/kiosk/mode")
def kiosk_mode(request: Request):
    """Asked by scripts/kiosk.sh before it (re)opens the kiosk browser. Pi only."""
    if not is_local(request):
        raise HTTPException(403)
    with database() as c:
        if in_maintenance(c):
            return {"mode": "maintenance"}
        session = open_session(c)
        return {"mode": "game" if session and session["service"] == "games" else "kiosk"}


@app.post("/kiosk/resume")
def kiosk_resume(request: Request):
    """The desktop shortcut. It can only return to kiosk mode, so it is harmless if the child clicks it."""
    if not is_local(request):
        raise HTTPException(403)
    with database() as c:
        if in_maintenance(c):
            end_maintenance(c, "desktop shortcut")
    return {"mode": "kiosk"}


@app.post("/parent/maintenance", dependencies=[Depends(parent_post)])
def start_maintenance(request: Request, minutes: int = Form(60)):
    if not 5 <= minutes <= 480:
        raise HTTPException(400, "Choose 5 to 480 minutes")
    with database() as c:
        set_setting(c, "maintenance_until", str(now_ts() + minutes * 60))
        ended = end_session(c, "maintenance")
        log(c, f"Maintenance mode started for {minutes} minutes")
        sync_url_policy(c)
        until = maintenance_summary(c)["until"]
    cancel_launch_later(ended)  # a game he picked must not start on the PC now
    request.session["flash"] = (f"Maintenance mode is on until {until}. The kiosk closes within about 15 seconds. "
                                "Double-click 'Start Lesson Gate' on the Pi's desktop when you're done.")
    return back("today")


@app.post("/parent/maintenance/end", dependencies=[Depends(parent_post)])
def stop_maintenance(request: Request):
    with database() as c:
        end_maintenance(c, "dashboard")
    request.session["flash"] = "Maintenance mode ended. The kiosk will reopen within a few seconds."
    return back("today")


# --------------------------------------------------------------------------
# Voice: Piper (a local neural text-to-speech engine) when installed by scripts/install_piper.sh,
# otherwise the older espeak-ng voice. Everything runs on the Pi; audio is cached by a hash of the text.
# --------------------------------------------------------------------------
VOICES = {
    "en_US-lessac-medium": "Lessac: American English, woman, clear (recommended)",
    "en_US-amy-medium": "Amy: American English, woman",
    "en_US-ryan-medium": "Ryan: American English, man",
}
VOICE_SPEEDS = {"1.25": "Slower", "1.0": "Normal", "0.85": "Faster"}  # Piper length_scale
TTS_CACHE_FILES = 400


def piper_binary():
    """The current Piper (pip package, in Lesson Gate's venv) reads newer voices such as Amy and Ryan;
    the older standalone release in data/piper only reads older-format voices."""
    candidates = [os.getenv("LESSON_GATE_PIPER", ""), str(ROOT / ".venv" / "bin" / "piper"),
                  str(data_dir() / "piper" / "piper" / "piper")]
    for candidate in candidates:
        path = Path(candidate) if candidate else None
        if path and path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def voice_model(name: str) -> Path:
    return data_dir() / "piper" / "voices" / f"{name}.onnx"


def installed_voices() -> list:
    return [v for v in VOICES if voice_model(v).is_file() and voice_model(v).with_suffix(".onnx.json").is_file()]


def voice_settings(c) -> dict:
    voice = get_setting(c, "voice", "en_US-lessac-medium")
    speed = get_setting(c, "voice_speed", "1.0")
    return {"voice": voice if voice in VOICES else "en_US-lessac-medium",
            "speed": speed if speed in VOICE_SPEEDS else "1.0"}


def active_voice(c) -> str:
    """The chosen voice if it is downloaded, otherwise another downloaded natural voice."""
    chosen, available = voice_settings(c)["voice"], installed_voices()
    return chosen if chosen in available else (available[0] if available else "")


def speech_engine(c) -> str:
    return "piper" if piper_binary() and active_voice(c) else ("espeak" if shutil.which("espeak-ng") else "")


def record_piper_error(message: str) -> None:
    """Remember why Piper last failed (shown on the Voice card), so a silent fall-back is visible."""
    message = message.strip()[-500:]
    with database() as c:
        if message and get_setting(c, "piper_error") != message:
            log(c, "Piper voice failed; the robot voice was used instead")
        set_setting(c, "piper_error", message)


def speech_available() -> bool:
    with database() as c:
        return bool(speech_engine(c))


def synthesize(text: str, slow: bool = False, voice: str = None, speed: str = None) -> bytes:
    """Speak text into WAV bytes with the best voice available. Raises ValueError if there is none.
    voice/speed override the saved choice (used by the parent's 'Play a sample here')."""
    text = (text or "").strip()[:4000]
    if not text:
        raise ValueError("nothing to say")
    with database() as c:
        settings, engine, chosen = voice_settings(c), speech_engine(c), active_voice(c)
    if voice in installed_voices():
        chosen = voice
    settings = {"voice": chosen or settings["voice"], "speed": speed if speed in VOICE_SPEEDS else settings["speed"]}
    if not engine:
        raise ValueError("no speech engine installed")
    scale = float(settings["speed"]) * (1.15 if slow else 1.0)
    key = hashlib.sha256(f"{engine}|{settings['voice']}|{scale:.3f}|{text}".encode()).hexdigest()
    cache_dir = data_dir() / "tts-cache"
    cache_dir.mkdir(exist_ok=True)
    cached = cache_dir / f"{key}.wav"
    if cached.is_file():
        return cached.read_bytes()
    audio = None
    if engine == "piper":
        partial = cache_dir / f"{key}.part.wav"
        try:
            subprocess.run([str(piper_binary()), "--model", str(voice_model(settings["voice"])),
                            "--length_scale", f"{scale:.3f}", "--output_file", str(partial)],
                           input=text.encode(), capture_output=True, timeout=120, check=True)
            audio = partial.read_bytes()
            if not audio:
                raise OSError("Piper produced an empty file")
            record_piper_error("")
        except subprocess.CalledProcessError as error:
            record_piper_error(f"exit code {error.returncode}: " + (error.stderr or b"").decode(errors="replace"))
            audio = None  # fall back to espeak below
        except (subprocess.SubprocessError, OSError) as error:
            record_piper_error(f"{type(error).__name__}: {error}")
            audio = None
        finally:
            partial.unlink(missing_ok=True)
    if not audio:
        binary = shutil.which("espeak-ng")
        if not binary:
            raise ValueError("speech failed")
        try:
            audio = subprocess.run([binary, "-s", "130" if slow else "140", "--stdout", "--", text],
                                   capture_output=True, timeout=60, check=True).stdout
        except (subprocess.SubprocessError, OSError):
            raise ValueError("speech failed")
        if engine == "piper":
            return audio  # a fall-back: never cache robot audio under a natural voice's name
    cached.write_bytes(audio)
    old = sorted(cache_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime)
    for path in old[:-TTS_CACHE_FILES]:
        path.unlink(missing_ok=True)
    return audio


@app.get("/kiosk/say")
def kiosk_say(request: Request, text: str = ""):
    """Spoken warnings for the screen-time guard ('Five minutes left'), in the same voice. Pi only."""
    if not is_local(request):
        raise HTTPException(403)
    return speech_response(clean(text, 200), slow=False)


@app.post("/parent/voice", dependencies=[Depends(parent_post)])
def save_voice(request: Request, voice: str = Form(...), speed: str = Form("1.0")):
    if voice not in VOICES or speed not in VOICE_SPEEDS:
        raise HTTPException(400, "Choose one of the listed voices and speeds")
    with database() as c:
        set_setting(c, "voice", voice)
        set_setting(c, "voice_speed", speed)
        log(c, f"Voice set to {voice} ({VOICE_SPEEDS[speed].lower()})")
    note = "" if voice in installed_voices() else " That voice isn't downloaded yet, so the old voice is used for now."
    request.session["flash"] = "Voice saved." + note
    return back("settings")


@app.get("/parent/voice/sample.wav")
def voice_sample(request: Request, voice: str = "", speed: str = ""):
    """Plays the voice and speed currently selected on the page, even before Save."""
    if not is_parent(request):
        raise HTTPException(403, "Parent login required")
    if voice and voice not in VOICES or speed and speed not in VOICE_SPEEDS:
        raise HTTPException(400, "Unknown voice or speed")
    try:
        audio = synthesize("Hi! Let's practice. Spell the word: because. Great job!",
                           voice=voice or None, speed=speed or None)
    except ValueError:
        raise HTTPException(503, "Speech is not available")
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


def voice_summary(c) -> dict:
    return {**voice_settings(c), "engine": speech_engine(c), "installed": installed_voices(),
            "error": get_setting(c, "piper_error"), "piper_path": str(data_dir() / "piper"),
            "using": active_voice(c),
            "piper": bool(piper_binary()), "voices": VOICES, "speeds": VOICE_SPEEDS}


# --------------------------------------------------------------------------
# The child's screen refreshes itself when something a parent changed affects it (unlock, lock, time,
# services, missions). It asks every 10 seconds for a short fingerprint of what it should be showing.
# --------------------------------------------------------------------------
def child_state_key(c) -> str:
    state = gate(c)
    remaining = remaining_seconds(c)
    parts = [state["unlocked"], state["locked"], state["night"], remaining is not None and remaining <= 0,
             service_on(c, "games"), service_on(c, "youtube"), in_maintenance(c),
             [(m["kind"], m["status"]) for m in state["missions"]],
             [r[0] for r in c.execute("select id from websites where enabled=1 order by id")],
             get_setting(c, "child_name")]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:16]


@app.get("/child/state")
def child_state():
    with database() as c:
        state = gate(c)
        return {"key": child_state_key(c), "unlocked": state["unlocked"], "night": state["night"]}
