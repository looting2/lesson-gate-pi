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
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

import questions as qlib
import sources
import facts_bank
import hub_link
import school
import words_bank
import measurement_bank
import switch_control
import visuals
from scripts import virtual_keyboard

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

KINDS = ("math", "typing", "spelling", "reading", "science", "measurement", "facts")
PASSAGE_KINDS = ("reading", "science")  # rounds built around a passage or Learn card
NEW_SUBJECTS = {  # off until a parent switches them on; days are Python weekdays (Mon=0)
    "reading": ("Reading", "024"),
    "science": ("Science", "13"),
    "measurement": ("Time & Measurement", "0123456"),
    "facts": ("Times Tables", "01234"),
}
NEW_SUBJECT_ROUNDS = {"facts": (10, 9)}  # (questions per round, right answers needed): a quick drill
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
        create table if not exists word_answers(
            week text, word text, choice text, right integer, ts text, primary key(week, word));
        create table if not exists star_goals(
            id integer primary key, name text not null, cost integer not null, status text default 'open',
            again integer default 0, created_at text, asked_at text, given_at text);
        create table if not exists newsletters(
            id integer primary key, url text, title text, week_of text, status text default 'review',
            extracted text, created_at text, saved_at text);
        create table if not exists school_items(
            id integer primary key, newsletter_id integer, kind text, day text, end_day text default '',
            time_text text default '', title text, details text default '', for_child integer default 0,
            for_parent integer default 1, child_text text default '', emoji text default '', remind integer default 0,
            done_at text, reminded_at text, created_at text);
        create table if not exists word_queue(
            day text primary key, word text, meaning text, sentence text, newsletter_id integer);
        create table if not exists hub_events(
            id integer primary key, uid text, title text, location text default '', notes text default '',
            start text, end text, all_day integer default 0, repeat_days text default '', repeat_until text,
            status text, source text default '', source_ref text default '', people text default '[]',
            no_screens integer default 0, updated_at text, deleted_at text);
        create table if not exists mission_config(
            kind text primary key, title text, active integer default 1,
            required integer default 1, prompt text, answer text,
            hint text default '', explanation text default '', sort_order integer default 0);
        """
    )
    add_column(c, "questions", "list_tag", "text")
    add_column(c, "questions", "image", "text default ''")  # a picture the parent uploaded (data/question-images)
    add_column(c, "passages", "image", "text default ''")   # the story's picture (its page's, or the parent's)
    add_column(c, "games", "pause_key", "text default ''")
    add_column(c, "questions", "passage_id", "integer")
    add_column(c, "questions", "evidence", "text default ''")
    add_column(c, "questions", "source_url", "text default ''")
    add_column(c, "rounds", "passage_id", "integer")
    add_column(c, "manager_suggestions", "origin", "text default ''")   # 'home': from the Today tab's Claude
    add_column(c, "manager_suggestions", "payload", "text default ''")  # a proposed settings change (JSON)
    add_column(c, "websites", "scope", "text default 'domain'")
    add_column(c, "reward_sessions", "app_id", "text default ''")
    add_column(c, "reward_sessions", "game_asked", "real")   # when the gaming PC was asked to start the game
    add_column(c, "reward_sessions", "game_seen", "real")    # last time the PC said the game was running
    add_column(c, "reward_sessions", "game_gone", "real")    # first check that found it gone after it had run
    add_column(c, "reward_sessions", "gone_checks", "integer default 0")  # checks in a row that found it gone
    # Family Hub keeps the school dates (hub_school): each dated item's ref there, and how its copy is doing:
    # '' (never queued), 'pending', 'synced', 'duplicate' (the hub already had it: hub_dup_id), 'error' (the hub
    # turned it down: hub_error says why) or 'delete-pending' (removed here, still to come off the hub)
    add_column(c, "school_items", "hub_ref", "text default ''")
    add_column(c, "school_items", "hub_state", "text default ''")
    add_column(c, "school_items", "hub_error", "text default ''")
    add_column(c, "school_items", "hub_dup_id", "integer")
    # Retire the removed handwriting mission type.
    c.execute("delete from missions where kind='handwriting'")
    legacy = {r["key"]: r["value"] for r in c.execute("select key, value from settings")}
    add_column(c, "mission_config", "days", f"text default '{EVERY_DAY}'")
    add_column(c, "mission_config", "round_size", "integer")  # questions per round; empty: the general setting
    add_column(c, "mission_config", "round_pass", "integer")  # right answers needed; empty: the general setting
    for order, kind in enumerate(KINDS):
        if kind in NEW_SUBJECTS:
            title, days = NEW_SUBJECTS[kind]
            size, needed = NEW_SUBJECT_ROUNDS.get(kind, (None, None))
            c.execute("insert or ignore into mission_config(kind, title, active, required, prompt, answer, "
                      "sort_order, days, round_size, round_pass) values(?,?,0,1,'','',?,?,?,?)",
                      (kind, title, order, days, size, needed))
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
    if not get_setting(c, "bank_seeded_facts"):  # all 100 times-table facts, 1 x 1 to 10 x 10 (3.OA.C.7)
        for raw in facts_bank.questions():
            add_question(c, "facts", raw, "approved", source="seed")
        set_setting(c, "bank_seeded_facts", "1")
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
    assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", column)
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


def grounded(c) -> bool:
    """Grounded Mode is on now (it may have an end day that has passed)."""
    until = get_setting(c, "grounded_until", "")
    return get_setting(c, "rewards_locked") == "1" and (not until or today() <= until)


def gate(c) -> dict:
    missions = today_missions(c)
    required = [m for m in missions if m["required"]]
    complete = bool(required) and all(m["status"] == "complete" for m in required)
    until = get_setting(c, "grounded_until", "")
    locked = grounded(c)
    override = get_setting(c, "override_day") == today()
    night = in_night(c)
    no_screens = hub_no_screens(c)  # Family Hub: a no-screen day; today's unlock still opens rewards
    hub_closed = bool(no_screens) and not override
    unlocked = (not locked) and (not night) and (not hub_closed) and (complete or override)
    if unlocked:
        note_rewards_open(c)
    return {
        "missions": missions,
        "night": night,  # bedtime: rewards stay closed and his screen shows the night screen
        "complete": complete,
        "locked": locked,  # Grounded Mode: missions still work, rewards stay closed
        "grounded_until": until if locked else "",
        "rewards_back": rewards_back(until) if locked else "",
        "override": override,
        "no_screens": no_screens,  # why, from Family Hub ("Soccer tournament"), even when today's unlock wins
        "hub_closed": hub_closed,  # ...and it closes his rewards now
        "unlocked": unlocked,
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


def nice_date(value) -> str:
    """A date as the dashboard writes it ('Tue Dec 1'; 'Tue Dec 1, 2027' in another year), for dates that come in
    as 2026-12-01 (what Claude found in a newsletter). Anything that isn't a date is shown as it is."""
    try:
        day = date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return str(value or "")
    return f"{day:%a %b} {day.day}" + (f", {day.year}" if day.year != date.fromisoformat(today()).year else "")


templates.env.filters["nice_date"] = nice_date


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


EMOJI_CHECK_SECONDS = 600
_emoji_font = {"at": 0.0, "missing": False}


def emoji_font_missing() -> bool:
    """True when this machine (the Pi) can't draw emoji, so 📚 shows as an empty box on his screen. Raspberry Pi OS
    has no colour emoji font until fonts-noto-color-emoji is installed. Checked with fc-list, at most every 10
    minutes; where fc-list isn't there (not a Linux desktop), nothing is said."""
    now = time.monotonic()
    if _emoji_font["at"] and now - _emoji_font["at"] < EMOJI_CHECK_SECONDS:
        return _emoji_font["missing"]
    missing = False
    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            found = subprocess.run([fc_list, ":charset=1f4da", "family"], capture_output=True, text=True, timeout=5)
            missing = found.returncode == 0 and not found.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            missing = False
    _emoji_font.update(at=now, missing=missing)
    return missing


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
    return (day_budget_minutes(c, today(), minutes) + time_bank(c)["left"]) * 60


def day_budget_minutes(c, day: str, minutes: int) -> int:
    """That day's own reward minutes: the daily amount, a parent's "+ minutes" (kept for the latest day only)
    and minutes earned with routines. Without the weekend time bank."""
    bonus = int(get_setting(c, "bonus_minutes", "0") or 0) if get_setting(c, "bonus_day") == day else 0
    return minutes + bonus + earned_minutes(c, day)


# --------------------------------------------------------------------------
# Weekend time bank: reward minutes he didn't use on school days (Mon-Fri) carry over to Saturday and Sunday
# --------------------------------------------------------------------------
def time_bank_settings(c) -> dict:
    try:
        cap = max(0, min(600, int(get_setting(c, "time_bank_cap", "60") or 0)))
    except ValueError:
        cap = 60
    return {"enabled": get_setting(c, "time_bank", "0") == "1", "cap": cap}


def note_rewards_open(c) -> None:
    """Remember that his rewards were open today (only those days' unused minutes go in the bank)."""
    key = f"rewards_open_{today()}"
    if not get_setting(c, key):
        set_setting(c, key, "1")


def used_on(c, day: str) -> float:
    return c.execute("select coalesce(sum(seconds), 0) from reward_sessions where day=?", (day,)).fetchone()[0]


def time_bank(c) -> dict:
    """{'saved': minutes saved from this week's school days so far (up to the cap), 'left': what he can still use
    of them today (Saturday: all; Sunday: what Saturday didn't use; other days 0), 'weekend': True on Sat/Sun}."""
    settings = time_bank_settings(c)
    minutes = int(get_setting(c, "reward_minutes", "45") or 0)
    d = date.fromisoformat(today())
    weekend = d.weekday() >= 5
    if not settings["enabled"] or minutes <= 0:
        return {"saved": 0, "left": 0, "weekend": weekend, **settings}
    monday = d - timedelta(days=d.weekday())
    saved = 0
    for k in range(5):
        day = (monday + timedelta(days=k)).isoformat()
        if day >= today() or not get_setting(c, f"rewards_open_{day}"):
            continue  # today isn't over yet; and days his rewards never opened don't count
        saved += max(0, day_budget_minutes(c, day, minutes) - int(used_on(c, day) // 60))
    saved = min(saved, settings["cap"])
    left = 0
    if d.weekday() == 5:
        left = saved
    elif d.weekday() == 6:
        saturday = (d - timedelta(days=1)).isoformat()
        over = max(0, int(used_on(c, saturday) // 60) - day_budget_minutes(c, saturday, minutes))
        left = max(0, saved - over)
    return {"saved": saved, "left": left, "weekend": weekend, **settings}


@app.post("/parent/time-bank", dependencies=[Depends(parent_post)])
def save_time_bank(request: Request, enabled: str = Form(""), cap: int = Form(60), return_to: str = Form("")):
    if not 0 <= cap <= 600:
        raise HTTPException(400, "The most he can save is between 0 and 600 minutes")
    with database() as c:
        set_setting(c, "time_bank", "1" if enabled else "0")
        set_setting(c, "time_bank_cap", str(cap))
        log(c, f"Weekend time bank {'on' if enabled else 'off'} (up to {cap} minutes)")
    return back("rewards", return_to, request=request,
                flash=f"Weekend time bank on: saves up to {cap} minutes." if enabled else "Weekend time bank off.")


@app.post("/parent/word-of-day", dependencies=[Depends(parent_post)])
def save_word_of_day(request: Request, enabled: str = Form("")):
    with database() as c:
        set_setting(c, "word_of_day", "1" if enabled else "0")
    return back("missions", request=request, flash="Word of the day on." if enabled else "Word of the day off.")


def earned_minutes(c, day: str) -> int:
    """Reward minutes he earned for that day (finished routines)."""
    try:
        return max(0, int(get_setting(c, f"earned_minutes_{day}", "0") or 0))
    except ValueError:
        return 0


def earn_minutes(c, day: str, minutes: int) -> None:
    set_setting(c, f"earned_minutes_{day}", str(min(earned_minutes(c, day) + minutes, 240)))


# --------------------------------------------------------------------------
# Stars, streaks and trophies: his progress, shown on his screen
# --------------------------------------------------------------------------
STAR_MILESTONES = (50, 100, 250, 500, 1000, 2500, 5000)
STREAK_MILESTONES = (3, 7, 14, 30, 60, 100)


SKILL_ORDER = {"Needs practice": 0, "Practicing": 1, "Not started": 2, "Mastered": 3}


def skills_map(c) -> list:
    """His approved questions grouped by Common Core standard (or by subject when a question has none), with how
    he does on them: questions, seen, right first time, mastered, and a plain status."""
    skills = {}
    for row in c.execute("""select q.subject, q.payload, s.box, s.seen, s.right_first, s.misses, s.last_result
                            from questions q left join question_stats s on s.question_id = q.id
                            where q.status = 'approved'"""):
        standard = str(json.loads(row["payload"]).get("standard") or "").strip()
        code, _, about = standard.partition(" ")
        if not re.match(r"\d", code):
            code, about = row["subject"].capitalize(), ""
        skill = skills.setdefault(code, {"code": code, "about": about, "subject": row["subject"], "questions": 0,
                                         "seen": 0, "tries": 0, "right_first": 0, "mastered": 0, "struggling": 0})
        skill["about"] = skill["about"] or about
        skill["questions"] += 1
        if row["seen"]:
            skill["seen"] += 1
            skill["tries"] += row["seen"]
            skill["right_first"] += row["right_first"] or 0
            skill["mastered"] += (row["box"] or 0) >= MASTERED_BOX
            skill["struggling"] += bool(row["misses"]) and row["last_result"] != "first"
    for skill in skills.values():
        rate = skill["right_first"] / skill["tries"] if skill["tries"] else None
        skill["rate"] = None if rate is None else round(rate * 100)
        if not skill["seen"]:
            skill["status"] = "Not started"
        elif skill["mastered"] >= 0.8 * skill["questions"]:
            skill["status"] = "Mastered"
        elif rate < 0.6 or skill["struggling"] >= 2:
            skill["status"] = "Needs practice"
        else:
            skill["status"] = "Practicing"
    return sorted(skills.values(), key=lambda s: (SKILL_ORDER[s["status"]], s["code"]))


FACT_STATES = {"known": "Knows it", "learning": "Learning", "missed": "Needs practice", "new": "Not yet"}


def facts_grid(c) -> dict:
    """The times-table grid: rows 1-10 by columns 1-10, each fact 'known' (right first time on its last two
    tries or more), 'learning', 'missed' (last try not right first time) or 'new'. Never the answers."""
    state = {}
    for row in c.execute("""select q.prompt, s.box, s.seen, s.last_result from questions q
                            left join question_stats s on s.question_id = q.id
                            where q.subject='facts' and q.status='approved'"""):
        fact = facts_bank.fact_of(row["prompt"])
        if not fact:
            continue
        if not row["seen"]:
            value = "new"
        elif row["last_result"] != "first":
            value = "missed"
        elif (row["box"] or 0) >= 2:
            value = "known"
        else:
            value = "learning"
        state[fact] = value
    size = facts_bank.SIZE
    rows = [[{"a": a, "b": b, "state": state.get((a, b), "new")} for b in range(1, size + 1)]
            for a in range(1, size + 1)]
    counts = {k: sum(cell["state"] == k for r in rows for cell in r) for k in FACT_STATES}
    return {"rows": rows, "counts": counts, "total": size * size, "labels": FACT_STATES}


def mission_days(c) -> dict:
    """{day: True if every mission that day was completed} for days with missions."""
    days = {}
    for row in c.execute("select day, min(status = 'complete') as done from missions group by day"):
        days[row["day"]] = bool(row["done"])
    return days


def progress_summary(c) -> dict:
    """Stars (1 per first-try answer, 5 per finished mission, 3 per finished routine), the current and best
    streak of days with every mission done, and the trophies those have earned."""
    first = c.execute("select count(*) from answer_log where result='first'").fetchone()[0]
    missions = c.execute("select count(*) from missions where status='complete'").fetchone()[0]
    routines = c.execute("select count(*) from settings where key like 'routine\\_%\\_finished\\_%' escape '\\'"
                         ).fetchone()[0]
    words = c.execute("select count(*) from word_answers where right=1").fetchone()[0]
    stars = first + 5 * missions + 3 * routines + words
    days = mission_days(c)
    streak = best = run = 0
    previous = None
    for day in sorted(days):
        current = date.fromisoformat(day)
        if not days[day]:
            run = 0
        elif run and previous and (current - previous).days == 1:
            run += 1  # the day after a finished day
        else:
            run = 1
        best = max(best, run)
        previous = current
    # The current streak ends today if today is done, otherwise yesterday (today can still be finished).
    check = date.fromisoformat(today())
    if not days.get(check.isoformat()):
        check -= timedelta(days=1)
    while days.get(check.isoformat()):
        streak += 1
        check -= timedelta(days=1)
    trophies = [f"{n} stars" for n in STAR_MILESTONES if stars >= n] + \
               [f"{n}-day streak" for n in STREAK_MILESTONES if best >= n]
    spent = c.execute("select coalesce(sum(cost), 0) from star_goals where status='given'").fetchone()[0]
    return {"stars": stars, "available": max(0, stars - spent), "spent": spent, "streak": streak,
            "best_streak": best, "trophies": trophies}


# --------------------------------------------------------------------------
# Star goals: something he saves his stars for ("Pizza night: 200 stars"); a parent gives it when he gets there
# --------------------------------------------------------------------------
MAX_GOALS = 12


def star_goals(c) -> list:
    return [dict(r) for r in c.execute(
        "select id, name, cost, status, again from star_goals where status in ('open', 'asked') order by cost, id")]


def goal_state(c, progress: dict = None):
    """His chosen goal with how far he is, or None."""
    progress = progress or progress_summary(c)
    goal_id = get_setting(c, "goal_id")
    row = c.execute("select id, name, cost, status from star_goals where id=? and status in ('open','asked')",
                    (goal_id or -1,)).fetchone()
    if not row:
        return None
    have = progress["available"]
    return {**dict(row), "have": min(have, row["cost"]), "percent": min(100, round(100 * have / row["cost"])),
            "reached": have >= row["cost"], "asked": row["status"] == "asked"}


@app.post("/goal/choose")
async def goal_choose(request: Request):
    if not is_local(request):
        raise HTTPException(403)
    try:
        goal_id = (await request.json()).get("id")
    except (ValueError, AttributeError):
        goal_id = None
    if not isinstance(goal_id, int) or isinstance(goal_id, bool):
        raise HTTPException(400)
    with database() as c:
        current = goal_state(c)
        if current and current["asked"]:
            raise HTTPException(409, "A parent is still answering about your goal")
        if not c.execute("select 1 from star_goals where id=? and status='open'", (goal_id,)).fetchone():
            raise HTTPException(404)
        set_setting(c, "goal_id", str(goal_id))
    return {"ok": True}


@app.post("/goal/ask")
def goal_ask(request: Request):
    if not is_local(request):
        raise HTTPException(403)
    with database() as c:
        goal = goal_state(c)
        if not goal or not goal["reached"]:
            raise HTTPException(409, "Keep going! You don't have enough stars yet")
        if goal["asked"]:
            return {"message": "A parent knows. Let's wait!"}
        c.execute("update star_goals set status='asked', asked_at=? where id=?",
                  (datetime.now().isoformat(timespec="seconds"), goal["id"]))
        log(c, f"He reached his star goal: {goal['name']} ({goal['cost']} stars)")
        alert(c, "goal", "Star goal reached", f"He saved {goal['cost']} stars for: {goal['name']}. "
                                                "Open Lesson Gate to give it.")
    return {"message": "Yay! A parent will give it to you soon."}


@app.post("/parent/goals", dependencies=[Depends(parent_post)])
def add_goal(request: Request, name: str = Form(...), cost: int = Form(...), again: str = Form(""),
             return_to: str = Form("")):
    name = clean(name, 60)
    if not name:
        raise HTTPException(400, "Write what the goal is")
    if not 1 <= cost <= 100000:
        raise HTTPException(400, "Stars must be between 1 and 100000")
    with database() as c:
        if len(star_goals(c)) >= MAX_GOALS:
            raise HTTPException(400, f"Up to {MAX_GOALS} goals at a time")
        c.execute("insert into star_goals(name, cost, again, created_at) values(?,?,?,?)",
                  (name, cost, int(bool(again)), datetime.now().isoformat(timespec="seconds")))
        log(c, f"Star goal added: {name} ({cost} stars)")
    return back("today", return_to, request=request, flash=f"Star goal added: {name}.")


@app.post("/parent/goals/{goal_id}/delete", dependencies=[Depends(parent_post)])
def delete_goal(request: Request, goal_id: int, return_to: str = Form("")):
    with database() as c:
        row = c.execute("select name from star_goals where id=? and status in ('open','asked')", (goal_id,)).fetchone()
        c.execute("update star_goals set status='removed' where id=? and status in ('open','asked')", (goal_id,))
        if get_setting(c, "goal_id") == str(goal_id):
            set_setting(c, "goal_id", "")
    return back("today", return_to, request=request,
                flash=f"Star goal removed: {row['name']}. His stars stay." if row else "")


@app.post("/parent/goals/{goal_id}/answer", dependencies=[Depends(parent_post)])
def answer_goal(request: Request, goal_id: int, answer: str = Form(...)):
    if answer not in ("give", "later"):
        raise HTTPException(400)
    with database() as c:
        row = c.execute("select * from star_goals where id=? and status='asked'", (goal_id,)).fetchone()
        if not row:
            raise HTTPException(409, "That goal isn't waiting")
        if answer == "later":
            c.execute("update star_goals set status='open', asked_at=null where id=?", (goal_id,))
            log(c, f"Star goal not given yet: {row['name']}")
            return back("today", request=request, flash=f"Not yet: he keeps his stars for {row['name']}.")
        if progress_summary(c)["available"] < row["cost"]:
            raise HTTPException(409, "He doesn't have enough stars for it any more")
        c.execute("update star_goals set status='given', given_at=? where id=?",
                  (datetime.now().isoformat(timespec="seconds"), goal_id))
        set_setting(c, "goal_id", "")
        if row["again"]:  # one he can save up for again
            c.execute("insert into star_goals(name, cost, again, created_at) values(?,?,1,?)",
                      (row["name"], row["cost"], datetime.now().isoformat(timespec="seconds")))
        log(c, f"Star goal given: {row['name']} ({row['cost']} stars spent)")
    return back("today", request=request, flash=f"Given: {row['name']} ({row['cost']} stars spent).")


def used_seconds(c) -> float:
    """Reward time used today (time moved to his Nintendo Switch is a closed 'switch' row, so it counts too)."""
    return c.execute("select coalesce(sum(seconds), 0) from reward_sessions where day=?", (today(),)).fetchone()[0]


# --------------------------------------------------------------------------
# Nintendo Switch: he can move some of his reward time to his Switch, where it becomes extra play time for
# today on top of the Switch's own daily allotment (which Lesson Gate never changes). switch_control.py does
# the talking to Nintendo.
# --------------------------------------------------------------------------
SWITCH_CHOICES = (15, 30, 60)
SWITCH_MAX_GRANT = 180  # one move at most 3 hours, when there is no daily budget to limit it
_switch_lock = threading.Lock()


def switch_settings(c) -> dict:
    token = get_setting(c, "switch_token")
    try:
        status = json.loads(get_setting(c, "switch_status") or "{}")
        consoles = json.loads(get_setting(c, "switch_devices") or "[]")
    except ValueError:
        status, consoles = {}, []
    if isinstance(status, dict) and status.get("at"):
        status["when"] = datetime.fromtimestamp(float(status["at"])).strftime("%H:%M")
    return {"enabled": get_setting(c, "switch_enabled") == "1", "connected": bool(token), "token": token,
            "device": get_setting(c, "switch_device"), "devices": consoles if isinstance(consoles, list) else [],
            "timezone": get_setting(c, "switch_timezone") or local_timezone(),
            "status": status if isinstance(status, dict) else {},
            "login_started": now_ts() - float(get_setting(c, "switch_login_at", "0") or 0) < 15 * 60,
            "login_url": get_setting(c, "switch_login_url")}


def switch_ready(c) -> bool:
    s = switch_settings(c)
    return s["enabled"] and s["connected"] and bool(s["device"])


def switch_given_today(c) -> int:
    return int(c.execute("select coalesce(sum(seconds), 0) from reward_sessions where day=? and service='switch'",
                         (today(),)).fetchone()[0] // 60)


def switch_choices(c) -> list:
    """The minute amounts he may move right now: 15/30/60 that fit his time left, plus all he has left."""
    remaining = remaining_seconds(c)
    if remaining is None:
        return list(SWITCH_CHOICES)
    left = int(remaining // 60)
    return [m for m in SWITCH_CHOICES if m < left] + ([left] if left > 0 else [])


def local_timezone() -> str:
    """The Pi's time zone name (like America/Chicago), which Nintendo needs to know which day it is."""
    try:
        name = Path("/etc/timezone").read_text().strip()
        if name:
            return name
    except OSError:
        pass
    try:
        return str(Path("/etc/localtime").resolve()).split("zoneinfo/", 1)[1]
    except (OSError, IndexError):
        return "America/New_York"


def save_switch_status(c, status: dict) -> None:
    old = switch_settings(c)["status"]
    set_setting(c, "switch_status", json.dumps({"at": now_ts(), **status}))
    if status.get("error") and status["error"] != old.get("error"):
        log(c, f"Nintendo Switch: {status['error']}")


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


# --------------------------------------------------------------------------
# Morning and evening routines: a checklist on his screen at set times, ticked off by him
# --------------------------------------------------------------------------
ROUTINE_REWARD = 5  # default bonus minutes for finishing a routine (morning: today; evening: tomorrow)
ROUTINES = {
    "morning": {"title": "Morning routine", "start": "06:00", "end": "08:00",
                "items": ["Get dressed", "Eat breakfast", "Brush your teeth", "Pack your backpack"]},
    "evening": {"title": "Evening routine", "start": "20:00", "end": "21:00",
                "items": ["Put on pajamas", "Brush your teeth", "Pack your backpack for tomorrow", "Tidy your room"]},
}


def routine_day() -> str:
    """Today's date by the same clock as the routine times (ticks reset every day)."""
    return datetime.fromtimestamp(now_ts()).date().isoformat()


def routine_settings(c, name: str) -> dict:
    default = ROUTINES[name]
    items = [line.strip() for line in get_setting(c, f"routine_{name}_items", "\n".join(default["items"])).splitlines()
             if line.strip()]
    try:
        reward = max(0, min(60, int(get_setting(c, f"routine_{name}_reward", str(ROUTINE_REWARD)))))
    except ValueError:
        reward = ROUTINE_REWARD
    return {"name": name, "title": default["title"], "enabled": get_setting(c, f"routine_{name}_enabled", "1") == "1",
            "reward": reward,
            "start": get_setting(c, f"routine_{name}_start", default["start"]),
            "end": get_setting(c, f"routine_{name}_end", default["end"]), "items": items}


def routine_done(c, name: str) -> list:
    """The tasks he has ticked today (reset every day)."""
    try:
        done = json.loads(get_setting(c, f"routine_{name}_done_{routine_day()}") or "[]")
    except ValueError:
        done = []
    return [item for item in done if isinstance(item, str)]


def routine_status(c, name: str) -> dict:
    r = routine_settings(c, name)
    done = [item for item in routine_done(c, name) if item in r["items"]]
    start, end = parse_clock_time(r["start"]), parse_clock_time(r["end"])
    moment = datetime.fromtimestamp(now_ts())
    now = (moment.hour, moment.minute)
    is_open = bool(r["enabled"] and r["items"] and start and end and start <= now < end)
    return {**r, "done": done, "complete": len(done) == len(r["items"]) and bool(r["items"]), "open": is_open,
            "finished_at": get_setting(c, f"routine_{name}_finished_{routine_day()}")}


def active_routine(c):
    """The routine whose time it is now and that he hasn't finished: his screen shows it (not in maintenance)."""
    if in_maintenance(c):
        return None
    for name in ROUTINES:
        status = routine_status(c, name)
        if status["open"] and not status["complete"]:
            return status
    return None


def screen_sleep_minutes(c) -> int:
    """Minutes without keyboard or mouse before the Pi's screen sleeps (0 = never). Default 30."""
    try:
        return max(0, min(240, int(get_setting(c, "screen_sleep_minutes", "30"))))
    except ValueError:
        return 30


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


def night_override_mode(c) -> str:
    """"on" or "off" while a parent's "Start night mode now" / "Turn off until the morning" still applies; "" otherwise."""
    try:
        override = json.loads(get_setting(c, "night_override") or "{}")
    except ValueError:
        override = {}
    if isinstance(override, dict) and float(override.get("until") or 0) > now_ts():
        return "on" if override.get("mode") == "on" else "off"
    return ""


def in_night(c) -> bool:
    """Night mode is on now: by the schedule, or because a parent started or skipped it (until the morning).
    Never during maintenance mode."""
    if in_maintenance(c):
        return False
    override = night_override_mode(c)
    if override:
        return override == "on"
    return night_scheduled(night_settings(c), datetime.fromtimestamp(now_ts()))


BEDTIME_WARNING = 10  # minutes before night time starts: "Ten minutes until bedtime."


def bedtime_warning(c) -> str:
    """The spoken warning, once per night, in the 10 minutes before night time starts by the schedule
    (not when a parent has switched tonight off, and not in maintenance mode). "" otherwise."""
    night = night_settings(c)
    start = parse_clock_time(night["start"])
    if not night["enabled"] or not start or in_maintenance(c) or in_night(c):
        return ""
    moment = datetime.fromtimestamp(now_ts())
    begins = moment.replace(hour=start[0], minute=start[1], second=0, microsecond=0)
    if begins <= moment:
        begins += timedelta(days=1)
    if (begins - moment).total_seconds() > BEDTIME_WARNING * 60:
        return ""
    try:
        override = json.loads(get_setting(c, "night_override") or "{}")
    except ValueError:
        override = {}
    if isinstance(override, dict) and override.get("mode") == "off" and float(override.get("until") or 0) > begins.timestamp():
        return ""
    key = str(int(begins.timestamp()))
    if get_setting(c, "bedtime_warned") == key:
        return ""
    set_setting(c, "bedtime_warned", key)
    return "Ten minutes until bedtime."


def night_soon(c) -> bool:
    """Night time starts by the schedule within BEDTIME_WARNING minutes (and tonight isn't switched off): the
    browser may load the night player a little early, so it's ready the moment night starts."""
    night = night_settings(c)
    start = parse_clock_time(night["start"])
    if not night["enabled"] or not start or in_maintenance(c) or in_night(c) or night_override_mode(c) == "off":
        return False
    moment = datetime.fromtimestamp(now_ts())
    begins = moment.replace(hour=start[0], minute=start[1], second=0, microsecond=0)
    if begins <= moment:
        begins += timedelta(days=1)
    return (begins - moment).total_seconds() <= BEDTIME_WARNING * 60


POLICY_SETTLE = 12  # seconds Chromium takes to notice a changed policy file (it waits for the file to settle)


def policy_wait(c) -> float:
    """Seconds until the browser has surely read the last policy change (0 when it has, or there's no policy).
    The night player waits this long, so it isn't blocked by the day's rules."""
    if not policy_installed():
        return 0.0
    written = float(get_setting(c, "policy_written_at", "0") or 0)
    return max(0.0, round(written + POLICY_SETTLE - now_ts(), 1))


def night_key(c) -> str:
    """Names tonight (by its morning), so his "video off" choice lasts until the morning and no longer."""
    return str(int(next_morning_ts(c, datetime.fromtimestamp(now_ts()))))


def night_video_on(c) -> bool:
    return get_setting(c, "night_video_off") != night_key(c)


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


def night_label(line: str) -> str:
    """A name typed before the link ("Ocean waves https://youtu.be/..."), or ""."""
    match = re.search(r"https?://|\b(?:www\.)?youtu", line or "")
    label = (line[:match.start()] if match else "").strip(" \t-:|–—")
    return re.sub(r"\s+", " ", label)[:60]


def night_titles(c) -> dict:
    """Titles and pictures YouTube gave for the night list's links, saved when the list was saved."""
    try:
        saved = json.loads(get_setting(c, "night_titles", "{}") or "{}")
    except ValueError:
        return {}
    return saved if isinstance(saved, dict) else {}


def night_thumb(kind: str, item: str, info: dict) -> str:
    """The card's picture: YouTube's own thumbnail (i.ytimg.com, which the night browser may open)."""
    if kind == "video":
        return f"https://i.ytimg.com/vi/{item}/hqdefault.jpg"
    thumb = str(info.get("thumb") or "")
    return thumb if re.fullmatch(r"https://i\.ytimg\.com/[A-Za-z0-9_\-/.]{1,200}", thumb) else ""


def night_cards(c, text: str = None) -> list:
    """One card per video or playlist in the night list, in the parent's order: {kind, id, title, thumb}. The
    title is the name typed before the link, else YouTube's title, else "Video 2"."""
    text = night_settings(c)["playlist"] if text is None else text
    titles, cards, seen = night_titles(c), [], set()
    for line in (text or "").splitlines():
        entry = night_entry(line)
        if not entry or entry in seen:
            continue
        seen.add(entry)
        kind, item = entry
        info = titles.get(item) if isinstance(titles.get(item), dict) else {}
        title = night_label(line) or str(info.get("title") or "")[:80] or \
            f"{'Video' if kind == 'video' else 'Playlist'} {len(cards) + 1}"
        cards.append({"kind": kind, "id": item, "title": title, "thumb": night_thumb(kind, item, info)})
    return cards


def youtube_oembed(kind: str, item: str) -> dict:
    """YouTube's title (and, for a playlist, its picture) for one night-list link; {} if YouTube doesn't answer."""
    link = (f"https://www.youtube.com/watch?v={item}" if kind == "video"
            else f"https://www.youtube.com/playlist?list={item}")
    try:
        data, _ = fetch_limited("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(link, safe=""),
                                50_000, timeout=6)
        info = json.loads(data.decode("utf-8", "replace"))
    except (OSError, ValueError):
        return {}
    if not isinstance(info, dict) or not isinstance(info.get("title"), str):
        return {}
    title = re.sub(r"\s+", " ", info["title"]).strip()[:80]
    thumb = info.get("thumbnail_url") if isinstance(info.get("thumbnail_url"), str) else ""
    return {"title": title, "thumb": thumb[:250]} if title else {}


def night_look_up_titles(text: str, known: dict) -> dict:
    """Titles for the night list's links that have no name typed and aren't known yet (a few at a time, from the
    Pi, when the list is saved). Links YouTube doesn't answer for just get "Video 2"."""
    wanted = []
    for line in (text or "").splitlines():
        entry = night_entry(line)
        if entry and not night_label(line) and entry[1] not in known and entry not in wanted:
            wanted.append(entry)
    if not wanted:
        return {}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        found = list(pool.map(lambda e: youtube_oembed(*e), wanted[:50]))
    return {item: info for (_kind, item), info in zip(wanted, found) if info}


def night_pick(c):
    """His pick from the cards tonight: ("video" or "playlist", id), while it's still in the list; else None."""
    parts = get_setting(c, "night_pick", "").split("|")
    if len(parts) != 3 or parts[0] != night_key(c):
        return None
    entry = (parts[1], parts[2])
    return entry if entry in night_entries(night_settings(c)["playlist"]) else None


def night_embed_url(text: str, first=None) -> str:
    """The night player for the parent's list (one YouTube link per line), chosen at random each time his screen
    switches to night (or the one he picked from the cards): a playlist line plays that playlist; otherwise that
    video, then every other one, shuffled, back to back, in a loop. Privacy-enhanced player; "" when the list is
    empty."""
    entries = night_entries(text)
    if not entries:
        return ""
    first = first if first in entries else random.choice(entries)  # his pick from the cards, else a random one
    if first[0] == "playlist":
        return (f"https://www.youtube-nocookie.com/embed/videoseries?list={first[1]}"
                "&autoplay=1&loop=1&rel=0&playsinline=1&controls=0&disablekb=1&fs=0&iv_load_policy=3&modestbranding=1"
                "&enablejsapi=1")
    videos = list(dict.fromkeys(vid for kind, vid in entries if kind == "video"))
    random.shuffle(videos)
    order = [first[1]] + [v for v in videos if v != first[1]]
    return (f"https://www.youtube-nocookie.com/embed/{order[0]}?autoplay=1&loop=1&playlist={','.join(order)}"
            "&rel=0&playsinline=1&controls=0&disablekb=1&fs=0&iv_load_policy=3&modestbranding=1"
            "&enablejsapi=1")  # no controls, keyboard or full-screen button: he can't change it


STOP_WORDS = {"grounded": "Grounded Mode is on, so rewards are off for now. You can still do your missions.",
              "no screens": "No screen-time rewards today. You can still do your missions.",
              "bedtime": "It's bedtime. Time to relax. Good night!"}


def reward_paused_reason(c, session) -> str:
    """Why an open reward must close now even though time is left: the parent locked rewards (or the
    day's unlock ended), or switched that service off."""
    if in_night(c):
        return "bedtime"
    state = gate(c)
    if not state["unlocked"]:
        return "grounded" if state["locked"] else "no screens" if state["hub_closed"] else "rewards locked"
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
        reply = {"active": False, "action": "none", "steamlink_process": steamlink_process_name(),
                 # The screen may sleep only on the Lesson Gate screen: no reward open (a controller or a video
                 # shows no keyboard or mouse use), not night time (its videos), not maintenance mode.
                 "screen_sleep_after": screen_sleep_minutes(c) * 60,
                 "screen_sleep_ok": not (in_maintenance(c) or open_session(c) or active_routine(c)
                                         or (in_night(c) and night_video_on(c)))}
        maintenance = in_maintenance(c)
        if maintenance:  # the guard closes the kiosk browser; kiosk.sh waits instead of reopening it
            cancel_app = end_session(c, "maintenance")
            reply["action"] = "maintenance"
        session = None if maintenance else open_session(c)
        if session and session["service"] == "games" and not steam_running \
                and now_ts() - session["started_ts"] > STEAM_START_GRACE:
            cancel_app = end_session(c, "closed")  # he quit Steam Link (perhaps before the game even started)
            session = None
        announce = bedtime_warning(c)
        if announce:
            reply["announce"] = announce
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
                if not paused and once_today(c, "time_up"):
                    alert(c, "time_up", "Time is up", "Today's reward time is used up.")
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
    if night_embed_url(night_settings(c)["playlist"]):
        if in_night(c):
            allowed = sorted(set(LESSON_GATE_HOSTS + NIGHT_HOSTS))  # the night player and nothing else
        elif night_soon(c):  # the player's sites from a few minutes before, so it isn't blocked at the switch
            allowed = sorted(set(allowed + NIGHT_HOSTS))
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
    set_setting(c, "policy_written_at", str(now_ts()))  # the night player waits for Chromium to read it


# --------------------------------------------------------------------------
# Word of the day, and a word quiz from Friday to Sunday on that week's Monday-Thursday words
# --------------------------------------------------------------------------
QUIZ_DAYS = (4, 5, 6)  # Friday, Saturday, Sunday


def words_on(c) -> bool:
    return get_setting(c, "word_of_day", "1") == "1"


def week_start(day: str) -> str:
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def word_of_day(c, day: str) -> dict:
    """A word from the class newsletter when one was chosen for that day, else the built-in list's."""
    row = c.execute("select word, meaning, sentence from word_queue where day=?", (day,)).fetchone()
    return {**dict(row), "index": -1} if row else words_bank.word_for(day)


def quiz_words(c) -> list:
    """This week's Monday-Thursday words, on Friday to Sunday (empty on other days)."""
    d = date.fromisoformat(today())
    if d.weekday() not in QUIZ_DAYS:
        return []
    monday = d - timedelta(days=d.weekday())
    return [word_of_day(c, (monday + timedelta(days=k)).isoformat()) for k in range(4)]


def word_quiz_state(c) -> dict:
    """{'words': this quiz's words, 'answered': {word: right}, 'left': words not answered yet}."""
    words = quiz_words(c)
    week = week_start(today())
    answered = {r["word"]: bool(r["right"]) for r in c.execute(
        "select word, right from word_answers where week=?", (week,))}
    return {"words": words, "answered": answered, "week": week,
            "left": [w for w in words if w["word"] not in answered],
            "right": sum(answered.get(w["word"], False) for w in words)}


def word_card(c):
    """What his screen shows for words: today's word (never on quiz days' second view: the quiz is its own page)."""
    if not words_on(c):
        return None
    quiz = word_quiz_state(c)
    return {**word_of_day(c, today()), "quiz_left": len(quiz["left"]), "quiz_total": len(quiz["words"]),
            "quiz_right": quiz["right"]}


def quiz_choices(word: dict) -> list:
    """The right meaning and two others, in an order that doesn't give the answer away (fixed for the week, so
    reloading the page doesn't help)."""
    others = words_bank.meanings_except(word["word"])
    rng = random.Random(f"{word['word']}:{len(others)}")
    choices = [word["meaning"]] + rng.sample(others, 2)
    rng.shuffle(choices)
    return choices


@app.get("/word/speak")
def word_speak():
    """Today's word, read aloud: the word, what it means, and the example sentence."""
    with database() as c:
        if not words_on(c):
            raise HTTPException(404)
        w = word_of_day(c, today())
    if not speech_available():
        raise HTTPException(404)
    return speech_response(f"{w['word']}. {w['word']} means {w['meaning']}. {w['sentence']}", slow=False)


@app.get("/word/quiz")
def word_quiz_next():
    """The next quiz word with three meanings to choose from (which one is right stays on the Pi)."""
    with database() as c:
        if not words_on(c) or in_night(c):
            raise HTTPException(404)
        quiz = word_quiz_state(c)
    if not quiz["left"]:
        return {"done": True, "right": quiz["right"], "total": len(quiz["words"])}
    word = quiz["left"][0]
    return {"done": False, "word": word["word"], "choices": quiz_choices(word),
            "number": len(quiz["words"]) - len(quiz["left"]) + 1, "total": len(quiz["words"])}


@app.post("/word/quiz")
async def word_quiz_answer(request: Request):
    try:
        body = await request.json()
        word, choice = str(body.get("word", "")), str(body.get("choice", ""))
    except (ValueError, AttributeError):
        raise HTTPException(400)
    with database() as c:
        if not words_on(c) or in_night(c):
            raise HTTPException(404)
        quiz = word_quiz_state(c)
        entry = next((w for w in quiz["left"] if w["word"] == word), None)
        if entry is None:
            raise HTTPException(409, "That word is already done")
        right = choice == entry["meaning"]
        c.execute("insert or ignore into word_answers(week, word, choice, right, ts) values(?,?,?,?,?)",
                  (quiz["week"], word, choice[:200], int(right), datetime.now().isoformat(timespec="seconds")))
        if len(quiz["left"]) == 1:
            log(c, f"Word quiz done: {quiz['right'] + right} of {len(quiz['words'])} right")
    return {"right": right, "meaning": entry["meaning"], "sentence": entry["sentence"]}


# (passage read-aloud route is defined with the round routes below)
# --------------------------------------------------------------------------
# Child routes
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def child(request: Request, m: str = "", practice: str = "", month: str = ""):
    with database() as c:
        session = open_session(c)
        if session and session["service"] != "games" and is_local(request):
            end_session(c, "returned")  # the kiosk is back on Lesson Gate
        state = gate(c)
        name = get_setting(c, "child_name", "Buddy")
        remaining = remaining_seconds(c)
        sync_url_policy(c)
        routine = active_routine(c)
        if routine or state["night"]:
            state_key = child_state_key(c)
        school_today = todays_school(c) if routine and routine["name"] == "morning" else []
        if state["night"]:
            night = night_settings(c)
            video_on = night_video_on(c)
            pick = night_pick(c)
            cards = night_cards(c) if get_setting(c, "night_cards", "1") == "1" else []
            player_wait = policy_wait(c)  # the day's rules were only just replaced: give Chromium a moment
    if routine:  # his morning or evening checklist comes first (before the night screen)
        response = templates.TemplateResponse(request, "routine.html", {
            "child_name": name, "routine": routine, "state_key": state_key, "school_today": school_today})
        response.headers["Cache-Control"] = "no-store"
        return response
    if state["night"]:
        response = templates.TemplateResponse(request, "night.html", {
            "child_name": name, "embed": night_embed_url(night["playlist"], pick), "ends": night["end"],
            "state_key": state_key, "video_on": video_on, "cards": cards, "player_wait": player_wait,
            "picked": f"{pick[0]}:{pick[1]}" if pick else ""})
        response.headers["Cache-Control"] = "no-store"
        return response
    missions = state["missions"]
    pending = [x for x in missions if x["status"] != "complete"]
    selected = None
    if practice == "1":  # a finished mission, again just for practice (it changes nothing about today)
        selected = next((x for x in missions if x["kind"] == m and x["status"] == "complete"), None)
    if not selected and not state["unlocked"] and pending and m not in ("words", "goals", "calendar"):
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
        progress = progress_summary(c)
        settings = alert_settings(c)
        can_ask = settings["enabled"] and bool(settings["topic"]) and "request" in settings["kinds"]
        request_state = time_request(c).get("status", "")
        switch_on = state["unlocked"] and not time_up and switch_ready(c)
        switch_options = switch_choices(c) if switch_on and m == "switch" else []
        facts = facts_grid(c) if selected and selected["kind"] == "facts" else None
        word = word_card(c)
        goal = goal_state(c, progress)
        bank = time_bank(c)
        goals = star_goals(c)
        coming_up = child_coming_up(c)
        calendar = child_calendar(c, month) if m == "calendar" else None
    response = templates.TemplateResponse(
        request,
        "child.html",
        {"child_name": name, "missions": missions, "selected": selected, "state": state,
         "show_games": show_games, "games": games, "sites": sites, "practicing": practicing,
         "progress": progress, "can_ask": can_ask, "time_request": request_state, "switch_on": switch_on,
         "show_switch": switch_on and m == "switch", "switch_options": switch_options,
         "facts": facts, "word": word, "show_words": bool(word and m == "words" and word["quiz_total"]),
         "goal": goal, "goals": goals, "show_goals": m == "goals" and bool(goals), "bank": bank,
         "coming_up": coming_up, "calendar": calendar,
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
                                "can_speak": speech_available(), "has_image": bool(p["image"])}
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
                if gate(c)["complete"] and once_today(c, "done"):
                    alert(c, "done", "Missions done", "All of today's missions are done.")
                hub_kick()  # the wall shows his missions
                reply.update(complete=True, message=f"Mission complete! You got {right} of {total}.")
            else:
                c.execute("delete from rounds where mission_id=?", (mission["id"],))
                log(c, f"{kind} round not passed ({right}/{total}); new set offered")
                fails = int(get_setting(c, f"fails_{kind}_{today()}", "0") or 0) + 1
                set_setting(c, f"fails_{kind}_{today()}", str(fails))
                if fails >= 2 and once_today(c, f"stuck_{kind}"):
                    alert(c, "stuck", "Stuck on a mission", f"He has not passed {kind} after {fails} tries today. "
                                                            "He might like some help.")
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
def short_day(day: str) -> str:
    """'2026-11-24' as 'Tue Nov 24'."""
    d = date.fromisoformat(day)
    return f"{d:%a %b} {d.day}"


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
            "label": short_day(day),  # 'Tue Nov 24', for the dashboard's table
            "assigned": len(day_rows),
            "completed": sum(r["status"] == "complete" for r in day_rows),
            "average": round(sum(scores) / len(scores)) if scores else 0,
            "reward_minutes": int(reward_minutes),
        })
    scores = [r["score"] for r in rows if r["status"] == "complete" and r["score"] > 0]
    return {
        "period": f"{start.isoformat()} to {today()}",
        "period_label": f"{short_day(start.isoformat())} – {short_day(today())}",
        "period_from": short_day(start.isoformat()), "period_to": short_day(today()),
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
        # when it started, for the dashboard's "Right now" tile
        "session": {**dict(session),
                    "started": datetime.fromtimestamp(session["started_ts"] or now_ts()).strftime("%H:%M")}
        if session else None,
        "guard_ok": now_ts() - seen < 120,
        "guard_old": now_ts() - seen < 120 and setting_number(c, "guard_version", 1) < GUARD_VERSION,
        "guard_seen": datetime.fromtimestamp(seen).isoformat(timespec="minutes") if seen else "never",
    }


def activity_when(created_at: str) -> str:
    """A log time in few words for Today's 'Latest activity': '15:42', 'Yesterday 15:42' or 'Mon Nov 30, 15:42'."""
    try:
        moment = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return created_at or ""
    days = (date.fromisoformat(today()) - moment.date()).days
    if days == 0:
        return moment.strftime("%H:%M")
    if days == 1:
        return moment.strftime("Yesterday %H:%M")
    return f"{moment:%a %b} {moment.day}, {moment:%H:%M}"


# The Activity page's filter chips, read from how each log message starts (or what it mentions). The first match
# wins, so a Claude draft about games is "claude"; anything not matched is a parent change.
ACTIVITY_KINDS = (
    ("claude", ("Claude", "Applied Claude", "Couldn't draft")),
    ("screenshot", ("Parent viewed a screenshot",)),
    ("switch", ("Nintendo", "He moved")),
    ("games", ("Game ", "Gaming PC", "Steam Link", "The game", "New gaming PC", "Back to Lesson Gate when")),
    ("him", ("He ", "Website opened", "YouTube opened", "Word quiz", "Reward time used up")),
    # his reward closed because of something a parent set (Grounded Mode, night time, maintenance): not his doing
    ("parent", ("Reward closed",)),
    ("system", ("Piper voice failed",)),
)
# What he did, read from the end of a line: a round's result, a routine he finished ("Morning routine done", also
# with its bonus: "... done (+5 minutes of reward time today!)"), or something he turned off himself.
HIS_RESULTS = re.compile(r"(completed|practice round|round not passed) \(\d+/\d+\)|^\S.* done(?: \(.+\))?$| by him$")


def activity_kind(message: str) -> str:
    """Which Activity chip a log line belongs to: claude, screenshot, switch, games, him (what he did), parent, or
    system (the Pi's own notes, shown under All only)."""
    for kind, starts in ACTIVITY_KINDS:
        if message.startswith(starts):
            return kind
    if "Nintendo Switch" in message:
        return "switch"
    return "him" if HIS_RESULTS.search(message) else "parent"


def activity_days(rows) -> list:
    """The activity log grouped by day, newest first: [{'label': 'Today', 'entries': [...]}, ...], each entry with
    its local time (HH:MM) and its chip kind."""
    days = []
    now = date.fromisoformat(today())
    for row in rows:
        entry = dict(row)
        entry["kind"] = activity_kind(entry["message"] or "")
        try:
            moment = datetime.fromisoformat(entry["created_at"])
        except (TypeError, ValueError):
            moment = None
        entry["time"] = moment.strftime("%H:%M") if moment else ""
        if moment is None:
            label = "Earlier"
        elif moment.date() == now:
            label = "Today"
        elif moment.date() == now - timedelta(days=1):
            label = "Yesterday"
        else:
            label = f"{moment:%a %b} {moment.day}" + (f", {moment.year}" if moment.year != now.year else "")
        if not days or days[-1]["label"] != label:
            days.append({"label": label, "entries": []})
        days[-1]["entries"].append(entry)
    return days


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
        batches = dict(sorted(batches.items(), key=lambda kv: kv[0] or 0, reverse=True))  # Review: newest first
        counts = {k: sum(1 for q in bank if q["subject"] == k and q["status"] == "approved") for k in KINDS}
        needs_practice = [dict(r) for r in c.execute(
            """select q.id, q.subject, q.prompt, q.qtype, q.payload, s.misses, s.right_first, s.last_day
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
            "draft_sets": {k: sum(1 for items in batches.values() if any(q["subject"] == k for q in items))
                           for k in KINDS},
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
                "select * from manager_suggestions where subject=? and status='pending' and coalesce(origin, '') != ? "
                "order by id", (k, HOME))] for k in KINDS},
            "claude_cap": claude_cap(c),
            "home_chat": [dict(r) for r in c.execute(
                "select role, display from manager_messages where subject=? and conversation=? and display != '' "
                "order by id", (HOME, manager_conversation(c, HOME)))],
            "home_cards": home_suggestions(c),
            "school": school_view(c),
            "draft_total": sum(1 for q in drafts),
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
            "screen_sleep": screen_sleep_minutes(c),
            "updates": update_status(c),
            "nintendo": {**switch_settings(c), "token": ""},  # never into the page
            "routines": [routine_status(c, name) for name in ROUTINES],
            "progress": progress_summary(c),
            "goals": star_goals(c), "goal": goal_state(c),
            "time_bank": time_bank(c), "word_of_day": words_on(c), "word_today": word_of_day(c, today()),
            "skills": skills_map(c),
            "facts": facts_grid(c),
            "alerts": alert_settings(c), "alert_kinds": ALERT_KINDS, "time_request": time_request(c),
            "night": {**night_settings(c), "on": in_night(c),
                      "playable": bool(night_embed_url(night_settings(c)["playlist"])),
                      "cards_on": get_setting(c, "night_cards", "1") == "1", "cards": night_cards(c)},
            "kinds": KINDS,
            "todays_passages": todays_passages(c),
            "type_labels": qlib.TYPE_LABELS,
            "picture_labels": visuals.LABELS,
            "picture_examples": visuals.EXAMPLES,
            "subject_types": qlib.SUBJECT_TYPES,
            "activity_days": activity_days(c.execute("select * from activity order by id desc limit 200")),
            "recent_activity": [{**dict(r), "when": activity_when(r["created_at"])} for r in c.execute(
                "select * from activity where message != 'Parent signed in' order by id desc limit 5")],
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
            "emoji_missing": emoji_font_missing(),
            "ai_enabled": bool(anthropic_key()),
            "claude": claude_settings_summary(c),
            "hub": hub_summary(c),
            "hub_typed_url": request.session.pop("hub_typed_url", ""),
            "theme": parent_theme(request),
            # the one-time "Things moved" note about the new layout, until it is closed (lg_moved, set by parent.js)
            "show_moved": request.cookies.get("lg_moved") != "1",
            "today_label": f"{date.today():%A}, {date.today():%b} {date.today().day}",
        }
    return templates.TemplateResponse(request, "parent.html", context)


def parent_theme(request: Request) -> str:
    """The dashboard's colours, from the lg_theme cookie the theme switch sets. Read here so the page is drawn in
    the right colours from the start (no flash of the wrong theme); anything unexpected means 'follow the device'."""
    theme = request.cookies.get("lg_theme", "")
    return theme if theme in ("light", "dark") else "auto"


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


# Every page a parent form may send the browser back to: the sidebar's pages. The old names (settings, services,
# skills, reports, history) are only aliases in parent.js, for old links and bookmarks; nothing here sends the parent
# to one, so a back("settings") left over from before the redesign fails loudly in debug mode.
TABS = frozenset({
    "today", "school", "questions", "review", "missions", "progress", "rewards", "games", "websites", "bedtime",
    "claude", "alerts", "hub", "kiosk", "activity",
})


def debug_checks() -> bool:
    """LESSON_GATE_DEBUG=1 (the tests set it): mistakes in the code itself fail loudly instead of being smoothed over."""
    return os.environ.get("LESSON_GATE_DEBUG", "") == "1"


def back(tab: str, return_to: str = "", *, request: Optional[Request] = None, flash: str = "") -> RedirectResponse:
    """Back to the dashboard page a form lives on. A form shown on two pages also posts return_to, so the parent
    lands where they were; it only counts when it names one of TABS (never a link somewhere else). With request and
    flash, a short "done" message shows over the page there (a toast), so the parent sees the change worked."""
    if request is not None and flash:
        request.session["flash"] = flash
    if tab not in TABS and debug_checks():  # a typo here would quietly drop the parent on Today
        raise RuntimeError(f"back({tab!r}): not a dashboard page; add it to TABS or fix the name")
    with database() as c:  # every parent change may change what the browser may open
        sync_url_policy(c)
    hub_kick()  # ...and what Family Hub shows of his day
    tab = return_to if return_to in TABS else tab if tab in TABS else "today"
    return RedirectResponse(f"/parent#{tab}", 303)


def clean(value: str, limit: int) -> str:
    return value.strip()[:limit]


# The general settings, each with its default. The dashboard saves them a few at a time from the page each one
# belongs to (fields="reward_minutes"), so only what the form names changes; the old one-form-for-all post still
# works (no fields), with these defaults for anything it leaves out.
GENERAL_SETTINGS = {"child_name": os.getenv("CHILD_NAME", "Buddy"), "typing_accuracy": "90", "round_size": "5", "round_pass": "4", "typing_strict": "",
                    "reward_minutes": "45", "claude_monthly_cap": "0", "youtube_url": ""}


@app.post("/parent/settings", dependencies=[Depends(parent_post)])
def save_settings(
    request: Request,
    child_name: Optional[str] = Form(None),
    typing_accuracy: Optional[int] = Form(None),
    round_size: Optional[int] = Form(None),
    round_pass: Optional[int] = Form(None),
    typing_strict: str = Form(""),
    reward_minutes: Optional[int] = Form(None),
    claude_monthly_cap: Optional[float] = Form(None),
    youtube_url: Optional[str] = Form(None),
    fields: str = Form(""),
    return_to: str = Form(""),
):
    posted = {"child_name": child_name, "typing_accuracy": typing_accuracy, "round_size": round_size,
              "round_pass": round_pass, "reward_minutes": reward_minutes, "claude_monthly_cap": claude_monthly_cap,
              "youtube_url": youtube_url}
    names = [name.strip() for name in fields.split(",") if name.strip()]
    for name in names:
        if name not in GENERAL_SETTINGS:
            raise HTTPException(400, f"Unknown setting: {name[:40]}")
        if name != "typing_strict" and posted[name] is None and name != "youtube_url":
            raise HTTPException(400, "Fill in every box before saving")
    with database() as c:
        if names:  # only these change: everything else keeps what is saved now
            values = {key: get_setting(c, key, default) for key, default in GENERAL_SETTINGS.items()}
            values["typing_strict"] = "1" if values["typing_strict"] == "1" else ""
            for name in names:
                values[name] = typing_strict if name == "typing_strict" else posted[name]
                if name == "youtube_url" and values[name] is None:
                    values[name] = ""
        else:  # the whole form: name and typing accuracy must be there, the rest falls back to the defaults
            if child_name is None or typing_accuracy is None:
                raise HTTPException(400, "Fill in his name and the typing accuracy")
            values = {**{key: default for key, default in GENERAL_SETTINGS.items()},
                      **{key: value for key, value in posted.items() if value is not None}, "typing_strict": typing_strict}
        # A partial save checks only what it posts (and the round pair together, since one limits the other):
        # a stored value it doesn't touch can't become wrong here, and mustn't block another card's Save.
        checked = set(names) if names else set(GENERAL_SETTINGS)
        if checked & {"round_size", "round_pass"}:
            checked |= {"round_size", "round_pass"}
        clean_values = {}
        try:
            if "round_size" in checked:
                clean_values["round_size"], clean_values["round_pass"] = int(values["round_size"]), int(values["round_pass"])
            if "typing_accuracy" in checked:
                clean_values["typing_accuracy"] = int(values["typing_accuracy"])
            if "reward_minutes" in checked:
                clean_values["reward_minutes"] = int(values["reward_minutes"])
            if "claude_monthly_cap" in checked:
                clean_values["claude_monthly_cap"] = float(values["claude_monthly_cap"] or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, "Those settings must be numbers")
        if "child_name" in checked:
            clean_values["child_name"] = clean(str(values["child_name"]), 40)
            if not clean_values["child_name"]:
                raise HTTPException(400, "Child name is required")
        if "typing_strict" in checked:
            clean_values["typing_strict"] = "1" if values["typing_strict"] else "0"
        if "typing_accuracy" in checked and not 1 <= clean_values["typing_accuracy"] <= 100:
            raise HTTPException(400, "Typing accuracy must be 1 to 100")
        if "claude_monthly_cap" in checked:
            if not 0 <= clean_values["claude_monthly_cap"] <= 1000:
                raise HTTPException(400, "The monthly Claude cap must be between $0 (no cap) and $1000")
            clean_values["claude_monthly_cap"] = f"{clean_values['claude_monthly_cap']:.2f}"
        if "reward_minutes" in checked and not 0 <= clean_values["reward_minutes"] <= 600:
            raise HTTPException(400, "Daily reward minutes must be 0 to 600 (0 means no limit)")
        if "round_size" in checked:
            size, needed = clean_values["round_size"], clean_values["round_pass"]
            if not (1 <= size <= 10 and 1 <= needed <= size):
                raise HTTPException(400, "Questions per mission must be 1 to 10, and the pass mark cannot exceed it")
        if "youtube_url" in checked:
            clean_values["youtube_url"] = clean(str(values["youtube_url"] or ""), 500)
            if clean_values["youtube_url"] and not valid_url(clean_values["youtube_url"]):
                raise HTTPException(400, "The YouTube address must start with http:// or https://")
        for key, value in clean_values.items():
            if not names or key in names:
                set_setting(c, key, str(value))
        log(c, "Settings saved")
    return back("kiosk", return_to, request=request, flash="Saved.")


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
def save_night(request: Request, enabled: str = Form(""), start: str = Form(...), end: str = Form(...),
               playlist: str = Form(""), cards: str = Form(""), return_to: str = Form("")):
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
        known = night_titles(c)
    found = night_look_up_titles(playlist, known)  # the cards' names, from YouTube (outside the database)
    with database() as c:
        keep = {item for _kind, item in night_entries(playlist)}
        titles = {item: info for item, info in {**known, **found}.items() if item in keep}
        for key, value in (("night_enabled", "1" if enabled else "0"), ("night_start", start.strip()),
                           ("night_end", end.strip()), ("night_playlist", playlist),
                           ("night_cards", "1" if cards else "0"), ("night_titles", json.dumps(titles))):
            set_setting(c, key, value)
        log(c, f"Night mode {'on' if enabled else 'off'}: {start.strip()} to {end.strip()}")
        override = night_override_mode(c)  # tonight's manual start or skip outlasts a schedule change
    flash = f"Night time saved: {start.strip()} to {end.strip()}." if enabled else "Night time is off."
    if override:
        flash += (" Night mode you started stays on until the morning" if override == "on"
                  else " Tonight stays off until the morning") + "; use Follow the schedule on Today to drop it."
    return back("bedtime", return_to, request=request, flash=flash)


@app.post("/routine/{name}/check")
async def routine_check(name: str, request: Request):
    """He ticks (or unticks) one task of the routine on his screen."""
    if not is_local(request):
        raise HTTPException(403)
    if name not in ROUTINES:
        raise HTTPException(404)
    try:
        data = await request.json()
        item, done = str(data["item"]), data.get("done") is True
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400)
    with database() as c:
        status = routine_status(c, name)
        if item not in status["items"]:
            raise HTTPException(400, "Unknown task")
        ticked = [i for i in status["done"] if i != item] + ([item] if done else [])
        set_setting(c, f"routine_{name}_done_{routine_day()}", json.dumps(ticked))
        complete = len(ticked) == len(status["items"])
        reward = ""
        if complete and not status["complete"] and not get_setting(c, f"routine_{name}_finished_{routine_day()}"):
            set_setting(c, f"routine_{name}_finished_{routine_day()}", datetime.fromtimestamp(now_ts()).strftime("%H:%M"))
            if status["reward"]:  # bonus reward time: the morning's for today, the evening's for tomorrow
                day = date.fromisoformat(routine_day())
                when = day if name == "morning" else day + timedelta(days=1)
                earn_minutes(c, when.isoformat(), status["reward"])
                reward = f"+{status['reward']} minutes of reward time {'today' if name == 'morning' else 'tomorrow'}!"
            log(c, f"{status['title']} done" + (f" ({reward})" if reward else ""))
            alert(c, "routine", f"{status['title']} done", f"He finished his {status['title'].lower()}.")
    return {"done": ticked, "complete": complete, "reward": reward}


@app.post("/parent/routine/{name}", dependencies=[Depends(parent_post)])
def save_routine(request: Request, name: str, enabled: str = Form(""), start: str = Form(...), end: str = Form(...),
                 items: str = Form(""), reward: int = Form(ROUTINE_REWARD), return_to: str = Form("")):
    if name not in ROUTINES:
        raise HTTPException(404)
    begin, finish = parse_clock_time(start), parse_clock_time(end)
    if not begin or not finish:
        raise HTTPException(400, "Choose a start and an end time, like 06:00 and 08:00")
    if begin >= finish:
        raise HTTPException(400, "The routine must end after it starts, on the same day (like 20:00 to 21:00)")
    if not 0 <= reward <= 60:
        raise HTTPException(400, "Bonus minutes must be 0 to 60")
    tasks = list(dict.fromkeys(clean(line, 60) for line in items.splitlines() if clean(line, 60)))
    if not 1 <= len(tasks) <= 12:
        raise HTTPException(400, "Give the routine 1 to 12 tasks, one per line")
    with database() as c:
        for key, value in (("enabled", "1" if enabled else "0"), ("start", start.strip()), ("end", end.strip()),
                           ("items", "\n".join(tasks)), ("reward", str(reward))):
            set_setting(c, f"routine_{name}_{key}", value)
        log(c, f"{ROUTINES[name]['title']} saved: {start.strip()} to {end.strip()}, {len(tasks)} tasks")
    return back("bedtime", return_to, request=request,
                flash=f"{ROUTINES[name]['title']} saved." + ("" if enabled else " It's off for now."))


@app.post("/night/pick")
async def night_pick_video(request: Request):
    """He tapped a card on the night screen: that video (or playlist) plays now, then the rest of the list as
    usual. Only the parent's list, only at night, only on the Pi, and only while the cards are switched on."""
    if not is_local(request):
        raise HTTPException(403)
    try:
        body = await request.json()
        entry = (str(body.get("kind")), str(body.get("id")))
    except (ValueError, AttributeError):
        raise HTTPException(400)
    with database() as c:
        if not in_night(c):
            raise HTTPException(409, "It isn't night time")
        if get_setting(c, "night_cards", "1") != "1":
            raise HTTPException(403, "Picking videos is turned off")
        playlist = night_settings(c)["playlist"]
        cards = {(card["kind"], card["id"]): card for card in night_cards(c, playlist)}
        if entry not in cards:
            raise HTTPException(404, "That video isn't on the list")
        set_setting(c, "night_pick", f"{night_key(c)}|{entry[0]}|{entry[1]}")
        set_setting(c, "night_video_off", "")  # picking one turns the video on
        log(c, f"At night he picked {cards[entry]['title']}")
    return {"embed": night_embed_url(playlist, entry)}


@app.post("/night/video")
async def night_video(request: Request):
    """His own button on the night screen: video off (until the morning, or until he turns it back on) or on."""
    if not is_local(request):
        raise HTTPException(403)
    try:
        on = (await request.json()).get("on") is True
    except (ValueError, AttributeError):
        raise HTTPException(400)
    with database() as c:
        if not in_night(c):
            raise HTTPException(409, "It isn't night time")
        set_setting(c, "night_video_off", "" if on else night_key(c))
        log(c, "Night video turned " + ("back on" if on else "off") + " by him")
    return {"on": on}


@app.post("/parent/switch/login/start", dependencies=[Depends(parent_post)])
def switch_login_start(request: Request):
    """Step 1: a Nintendo sign-in link for the parent to open."""
    try:
        url, verifier = switch_control.start_login()
    except switch_control.SwitchError as error:
        raise HTTPException(502, str(error))
    with database() as c:
        set_setting(c, "switch_login_verifier", verifier)
        set_setting(c, "switch_login_url", url)
        set_setting(c, "switch_login_at", str(now_ts()))
    request.session["flash"] = "Open the Nintendo sign-in link below, then paste back the link it gives you."
    return back("rewards")


@app.post("/parent/switch/login/finish", dependencies=[Depends(parent_post)])
def switch_login_finish(request: Request, link: str = Form(...)):
    """Step 2: the "Select this person" link the parent copied, traded for a login kept on the Pi."""
    link = link.strip()
    if not link.startswith("npf54789befb391a838://auth"):
        raise HTTPException(400, "Paste the link from the red \"Select this person\" button (it starts with npf54789befb391a838://auth)")
    with database() as c:
        s = switch_settings(c)
        verifier = get_setting(c, "switch_login_verifier")
    if not (verifier and s["login_started"]):
        raise HTTPException(400, "Start the Nintendo sign-in again (the link is only good for 15 minutes)")
    try:
        token = switch_control.finish_login(verifier, link)
        consoles = switch_control.devices(token, s["timezone"])
    except switch_control.SwitchError as error:
        raise HTTPException(502, str(error))
    with database() as c:
        set_setting(c, "switch_token", token)
        for key in ("switch_login_verifier", "switch_login_url", "switch_login_at"):
            set_setting(c, key, "")
        set_setting(c, "switch_devices", json.dumps([{"id": d["id"], "name": d["name"], "model": d["model"]}
                                                     for d in consoles]))
        if len(consoles) == 1:
            set_setting(c, "switch_device", consoles[0]["id"])
        log(c, f"Nintendo account connected ({len(consoles)} console{'' if len(consoles) == 1 else 's'})")
    request.session["flash"] = (f"Connected. Found {len(consoles)} console{'' if len(consoles) == 1 else 's'}. "
                                "Choose his Switch and switch it on below.")
    return back("rewards")


@app.post("/parent/switch/settings", dependencies=[Depends(parent_post)])
def switch_save(enabled: str = Form(""), device: str = Form(""), timezone: str = Form("")):
    with database() as c:
        s = switch_settings(c)
        if device and device not in {d["id"] for d in s["devices"]}:
            raise HTTPException(400, "Choose one of the consoles on the account")
        timezone = timezone.strip()
        if timezone and not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}", timezone):
            raise HTTPException(400, "Write the time zone like America/Chicago")
        set_setting(c, "switch_enabled", "1" if enabled else "0")
        if device:
            set_setting(c, "switch_device", device)
        set_setting(c, "switch_timezone", timezone)
        log(c, f"Nintendo Switch reward {'on' if enabled else 'off'}")
    return back("rewards")


@app.post("/parent/switch/check", dependencies=[Depends(parent_post)])
def switch_check(request: Request):
    """Read his Switch's day from Nintendo (played, its own limit, extra time) without changing anything."""
    with database() as c:
        s = switch_settings(c)
    if not (s["connected"] and s["device"]):
        raise HTTPException(409, "Connect the Nintendo account and choose his Switch first")
    try:
        consoles = {d["id"]: d for d in switch_control.devices(s["token"], s["timezone"])}
        console = consoles.get(s["device"])
        if console is None:
            raise switch_control.SwitchError("That Switch is no longer on the Nintendo account. Choose it again.")
        status = {"played": console["played"], "limit": console["limit"], "extra": console["extra"], "error": ""}
        message = (f"{console['name']}: played {console['played']} min today, its own limit "
                   f"{'none' if console['limit'] is None else str(console['limit']) + ' min'}, "
                   f"extra time {console['extra']} min.")
    except switch_control.SwitchError as error:
        status, message = {"error": str(error)}, str(error)
    with database() as c:
        save_switch_status(c, status)
    # a problem goes in the red message, which stays on screen until it's closed
    request.session["flash_error" if status["error"] else "flash"] = "Nintendo Switch: " + message
    return back("rewards")


@app.post("/switch/grant")
async def switch_grant(request: Request):
    """His choice on the Switch tile: move some of his reward time to the Switch as extra play time today."""
    if not is_local(request):
        raise HTTPException(403)
    try:
        minutes = (await request.json()).get("minutes")
    except (ValueError, AttributeError):
        minutes = None
    if not isinstance(minutes, int) or isinstance(minutes, bool):
        raise HTTPException(400, "Pick how many minutes")
    return await run_in_threadpool(grant_switch_time, minutes)


def grant_switch_time(minutes: int) -> dict:
    with _switch_lock:  # one move at a time, so a double tap can't give the time twice
        with database() as c:
            require_reward_access(c, "switch")
            if not switch_ready(c):
                raise HTTPException(409, "The Switch isn't set up")
            remaining = remaining_seconds(c)
            most = SWITCH_MAX_GRANT if remaining is None else int(remaining // 60)
            if minutes < 1 or minutes > most:
                raise HTTPException(400, "You don't have that much time left")
            s = switch_settings(c)
        try:
            state = switch_control.grant(s["token"], s["timezone"], s["device"], minutes)
        except switch_control.SwitchError as error:
            with database() as c:
                save_switch_status(c, {"error": str(error)})
            raise HTTPException(502, "The Switch didn't answer. Ask a parent for help.")
        with database() as c:
            c.execute("insert into reward_sessions(day, service, label, started_ts, last_seen, seconds, ended_at, "
                      "end_reason) values(?,?,?,?,?,?,?,?)",
                      (today(), "switch", state.get("name") or "Nintendo Switch", now_ts(), now_ts(), minutes * 60,
                       datetime.now().isoformat(timespec="seconds"), "moved to the Switch"))
            save_switch_status(c, {"played": state["played"], "limit": state["limit"], "extra": state["extra"],
                                   "error": ""})
            log(c, f"He moved {minutes} minutes of reward time to his Nintendo Switch")
            alert(c, "switch", "Switch time", f"He moved {minutes} minutes of his reward time to his Nintendo Switch.")
    return {"minutes": minutes,
            "message": f"Done! Your Switch has {minutes} more minute{'' if minutes == 1 else 's'} to play today."}


@app.post("/parent/switch/disconnect", dependencies=[Depends(parent_post)])
def switch_disconnect():
    with database() as c:
        for key in ("switch_token", "switch_device", "switch_devices", "switch_status", "switch_enabled"):
            set_setting(c, key, "")
        log(c, "Nintendo account disconnected")
    return back("rewards")


# --------------------------------------------------------------------------
# Updates from the dashboard: the Update button writes a one-word request; scripts/run_update.py (started by
# the lesson-gate-update systemd path unit, installed once with scripts/install_updater.sh) does the work in
# its own service, so restarting Lesson Gate can't cut it off, and goes back to the old version if needed.
# --------------------------------------------------------------------------
UPDATE_CHECK_EVERY = 3600
UPDATER_UNIT = Path("/etc/systemd/system/lesson-gate-update.path")
UPDATE_RUN_LIMIT = 45 * 60  # a "running" status older than this is treated as finished (the job was stopped)


def update_dir() -> Path:
    """Where the updater's request, status and log live (always the app's own data folder: the path unit
    watches a fixed place)."""
    return Path(os.getenv("LESSON_GATE_UPDATE_DIR") or ROOT / "data")


def update_branch() -> str:
    return os.getenv("LESSON_GATE_BRANCH", "main")


def updater_installed() -> bool:
    return UPDATER_UNIT.exists()


UPDATE_START_GRACE = 120  # seconds the updater has to pick up a request before the card stops waiting for it


def updater_running():
    """Is the updater's service (lesson-gate-update.service) running right now? True / False, or None when
    systemd can't be asked (not a Pi, or no systemctl). Asking needs no password."""
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return None
    try:
        state = subprocess.run([systemctl, "is-active", "lesson-gate-update.service"], capture_output=True,
                               text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return state in ("active", "activating", "reloading")


def git_output(*args: str, timeout: float = 30) -> str:
    """Run git in the app folder. Raises RuntimeError with git's own words when it fails."""
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(str(error)) from error
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout).strip()[:300] or f"git {args[0]} failed")
    return done.stdout.strip()


_version = {}


def current_version() -> dict:
    """The commit Lesson Gate is running. It only changes with a restart (every update restarts it), so it is
    looked up once."""
    if not _version:
        try:
            sha, when, subject = git_output("log", "-1", "--format=%h%x09%cs%x09%s").split("\t", 2)
            _version.update(sha=sha, date=when, subject=subject)
        except Exception:  # noqa: BLE001 - not a Git clone, or git missing: the card says "unknown version"
            return {}
    return dict(_version)


def check_for_updates() -> dict:
    """Ask GitHub what's new on the branch. Saves and returns {'new': [{'sha','subject'}], 'error', 'at'}."""
    branch = update_branch()
    try:
        git_output("fetch", "--quiet", "origin", branch, timeout=60)
        lines = git_output("log", "--format=%h%x09%s", "-30", f"HEAD..origin/{branch}").splitlines()
        result = {"new": [dict(zip(("sha", "subject"), line.split("\t", 1))) for line in lines if "\t" in line],
                  "error": ""}
    except RuntimeError as error:
        result = {"new": [], "error": str(error)}
    result["at"] = now_ts()
    with database() as c:
        set_setting(c, "update_check", json.dumps(result))
    return result


def update_check_loop() -> None:
    while True:
        try:
            check_for_updates()
        except Exception:  # noqa: BLE001 - try again later
            pass
        time.sleep(UPDATE_CHECK_EVERY)


@app.on_event("startup")
def start_update_checks() -> None:
    threading.Thread(target=update_check_loop, daemon=True, name="update-check").start()


def update_status(c=None) -> dict:
    """What the dashboard shows: version, what's new, the last update's result, and whether one is under way."""
    if c is None:
        with database() as own:
            return update_status(own)
    try:
        last = json.loads((update_dir() / "update-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    if not isinstance(last, dict):
        last = {}
    request = update_dir() / "update-request"
    waiting = request.exists()
    running = last.get("state") == "running" and now_ts() - float(last.get("at") or 0) < UPDATE_RUN_LIMIT
    stuck = ""
    if waiting or running:
        alive = updater_running()  # None: can't tell, so trust the files as before
        try:
            asked = request.stat().st_mtime if waiting else 0.0
        except OSError:
            asked, waiting = 0.0, False
        if waiting and alive is False and time.time() - asked > UPDATE_START_GRACE:  # a file's age: real time
            stuck = "start"     # the request sat there and the updater never picked it up
            waiting = False
        if running and alive is False and now_ts() - float(last.get("at") or 0) > 20:
            stuck = "stopped"   # it said "running" but isn't any more: it was stopped part-way
            running = False
            last["state"] = "stopped"
    busy = waiting or running
    if last.get("at"):
        last["when"] = datetime.fromtimestamp(float(last["at"])).strftime("%a %b %d, %H:%M")
    try:
        check = json.loads(get_setting(c, "update_check") or "{}")
    except ValueError:
        check = {}
    if check.get("at"):
        check["when"] = datetime.fromtimestamp(float(check["at"])).strftime("%H:%M")
    return {"installed": updater_installed(), "version": current_version(), "check": check, "last": last,
            "busy": busy, "waiting": waiting, "stuck": stuck, "branch": update_branch()}


def request_update(action: str) -> None:
    folder = update_dir()
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "update-request.tmp"
    tmp.write_text(action, encoding="utf-8")
    tmp.replace(folder / "update-request")  # whole, so the updater never reads half a word


@app.post("/parent/update/check", dependencies=[Depends(parent_post)])
def update_check_now(request: Request):
    result = check_for_updates()
    if result["error"]:
        request.session["flash_error"] = f"Couldn't reach GitHub: {result['error']}"
    else:
        request.session["flash"] = (f"{len(result['new'])} new change{'' if len(result['new']) == 1 else 's'} on GitHub."
                                    if result["new"] else "You're up to date.")
    return back("kiosk")


@app.post("/parent/update/start", dependencies=[Depends(parent_post)])
def update_start(request: Request, action: str = Form("update")):
    if action not in ("update", "reboot"):
        raise HTTPException(400)
    if not updater_installed():
        raise HTTPException(409, "Run the one-time setup on the Pi first: sudo ./scripts/install_updater.sh")
    if update_status()["busy"]:
        raise HTTPException(409, "An update is already under way")
    request_update(action)
    with database() as c:
        log(c, "Parent started an update from GitHub" if action == "update" else "Parent restarted the Pi")
    request.session["flash"] = ("Updating. His screen may blink for a moment; this page shows the result."
                                if action == "update" else "Restarting the Pi. It's back in about a minute.")
    return back("kiosk")


@app.get("/parent/update/status")
def update_status_json(request: Request):
    if not is_parent(request):
        raise HTTPException(403)
    s = update_status()
    return {"busy": s["busy"], "state": s["last"].get("state", ""), "at": s["last"].get("at")}


@app.get("/parent/update/log", response_class=Response)
def update_log(request: Request):
    if not is_parent(request):
        raise HTTPException(403)
    try:
        text = (update_dir() / "update.log").read_text(encoding="utf-8", errors="replace")[-200_000:]
    except OSError:
        text = "No update has run yet."
    return Response(text or "The log is empty.", media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


@app.post("/parent/screen-sleep", dependencies=[Depends(parent_post)])
def save_screen_sleep(request: Request, minutes: int = Form(30)):
    if not 0 <= minutes <= 240:
        raise HTTPException(400, "Choose 0 (never) to 240 minutes")
    with database() as c:
        set_setting(c, "screen_sleep_minutes", str(minutes))
        log(c, f"Screen sleep: {'never' if not minutes else f'after {minutes} minutes'}")
    return back("kiosk", request=request,
                flash="Saved: his screen never sleeps." if not minutes else f"Saved: his screen sleeps after {minutes} minutes.")


@app.post("/parent/night/now", dependencies=[Depends(parent_post)])
def night_now(request: Request, action: str = Form(...), return_to: str = Form("")):
    """Start night mode now, or skip it, until the next morning; or go back to the schedule."""
    if action not in ("start", "skip", "schedule"):
        raise HTTPException(400)
    with database() as c:
        until = next_morning_ts(c, datetime.fromtimestamp(now_ts()))
        override = {"start": {"mode": "on", "until": until}, "skip": {"mode": "off", "until": until}}.get(action)
        set_setting(c, "night_override", json.dumps(override) if override else "")
        log(c, {"start": "Night mode started by a parent", "skip": "Night mode turned off until the morning",
                "schedule": "Night mode back on its schedule"}[action])
    return back("today", return_to, request=request, flash={
        "start": "Night mode is on until the morning.", "skip": "Night mode is off until the morning.",
        "schedule": "Night mode follows its schedule again."}[action])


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
def rewards_control(request: Request, action: str = Form(...), days: str = Form(""), return_to: str = Form("")):
    with database() as c:
        if action in ("ground", "lock"):
            if days not in GROUNDED_DAYS:
                raise HTTPException(400, "Choose how long Grounded Mode lasts")
            until = (date.fromisoformat(today()) + timedelta(days=int(days) - 1)).isoformat() if days else ""
            set_setting(c, "rewards_locked", "1")
            set_setting(c, "grounded_until", until)
            action = f"Grounded Mode on ({GROUNDED_DAYS[days].lower()})"
            done = "Grounded Mode is on. " + (f"Rewards come back {rewards_back(until)}." if until
                                               else "Rewards stay closed until you end it.")
        elif action in ("unground", "unlock"):
            set_setting(c, "rewards_locked", "0")
            set_setting(c, "grounded_until", "")
            action = "Grounded Mode off"
            done = "Grounded Mode ended."
        elif action == "override":
            if grounded(c):  # the button is greyed out then too: Grounded Mode wins over an unlock
                raise HTTPException(409, "Grounded Mode keeps rewards closed, so unlocking waits until it ends.")
            set_setting(c, "override_day", today())
            done = ("Unlocked for today, but night mode keeps rewards closed until the morning." if in_night(c)
                    else "Rewards unlocked for today.")
        elif action == "clear_override":
            set_setting(c, "override_day", "")
            done = "Today's unlock is cancelled."
        else:
            raise HTTPException(400, "Unknown action")
        log(c, action if action.startswith("Grounded") else f"Rewards control: {action}")
    return back("today", return_to, request=request, flash=done)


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


BONUS_MAX = 600  # extra minutes a day, at most
BONUS_FULL = f"His extra time today is already at the {BONUS_MAX}-minute maximum."


def add_bonus_minutes(c, minutes: int) -> int:
    """Adds extra reward time for today, up to BONUS_MAX; returns the minutes really added (0 at the maximum),
    so the toast and the log say what happened."""
    current = int(get_setting(c, "bonus_minutes", "0") or 0) if get_setting(c, "bonus_day") == today() else 0
    total = min(current + minutes, BONUS_MAX)
    set_setting(c, "bonus_day", today())
    set_setting(c, "bonus_minutes", str(total))
    return max(total - current, 0)


@app.post("/parent/time/add", dependencies=[Depends(parent_post)])
def add_time(request: Request, minutes: int = Form(15), return_to: str = Form("")):
    if not 1 <= minutes <= 120:
        raise HTTPException(400, "Add between 1 and 120 minutes")
    with database() as c:
        added = add_bonus_minutes(c, minutes)
        if not added:
            log(c, f"Parent tried to add {minutes} minutes of reward time, but today's extra time is at the maximum")
            return back("today", return_to, request=request, flash=BONUS_FULL)
        log(c, f"Parent added {added} minutes of reward time"
               + ("" if added == minutes else f" (of {minutes}: today's extra time reached the maximum)"))
        left = screen_time_summary(c)["remaining"]
    return back("today", return_to, request=request,
                flash=f"Added {added} minutes" + (": no daily limit today." if left is None else f": {left} left today."))


# --------------------------------------------------------------------------
# Phone alerts (ntfy) and his "more time?" requests
# --------------------------------------------------------------------------
ALERT_KINDS = {"done": "All missions done", "time_up": "Reward time used up", "routine": "Routine finished",
               "stuck": "He's stuck on a mission", "request": "He asks for more time",
               "switch": "He moves time to his Switch", "goal": "He reaches a star goal",
               "school": "School reminders (the evening before)"}
MORE_TIME = 15            # minutes he can ask for
REQUEST_GAP = 30 * 60     # seconds between his requests


def alert_settings(c) -> dict:
    kinds = set((get_setting(c, "alert_kinds", ",".join(ALERT_KINDS)) or "").split(","))
    key = get_setting(c, "bird_key")
    return {"enabled": get_setting(c, "alerts_enabled") == "1",
            "method": "bird" if get_setting(c, "alert_method") == "bird" else "ntfy",
            "server": (get_setting(c, "ntfy_server", "https://ntfy.sh") or "https://ntfy.sh").rstrip("/"),
            "topic": get_setting(c, "ntfy_topic"), "kinds": kinds & set(ALERT_KINDS),
            "dashboard": get_setting(c, "dashboard_url"),
            "bird_from": get_setting(c, "bird_from"),
            "bird_key": key, "bird_key_hint": ("…" + key[-4:]) if len(key) >= 12 else ("set" if key else ""),
            "phones": [n for n in (get_setting(c, "alert_phones") or "").split(",") if n]}


def phone_number(text: str):
    """A phone number in the international form Bird needs (+15551234567); US numbers may leave out +1."""
    digits = re.sub(r"\D", "", text or "")
    if (text or "").strip().startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits[0] == "1":
        return "+" + digits
    return None


def alerts_ready(settings: dict) -> bool:
    if settings["method"] == "bird":
        return bool(settings["bird_key"].startswith("bk_") and settings["bird_from"] and settings["phones"])
    return bool(settings["topic"])


def bird_base(key: str) -> str:
    """Bird's SMS API host for this key: keys name their region (bk_us1_..., bk_eu1_...)."""
    region = re.match(r"bk_([a-z]+[0-9]+)_", key or "")
    return os.getenv("BIRD_SMS_URL", f"https://{region.group(1) if region else 'us1'}.platform.bird.com").rstrip("/")


def bird_problem(status: int, data, raw: str) -> str:
    """Bird's error in plain words (the same cases as the parent's other app, where Bird texting works)."""
    error = data.get("error", data) if isinstance(data, dict) else {}
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    why = (str(error.get("message") or code) if isinstance(error, dict) else "") or raw.strip()[:200]
    if status in (401, 403):
        return f"the API key wasn't accepted ({why}). Create a new key in Bird and paste it again."
    if status == 402:
        return "your Bird wallet has no balance. Add funds in Bird."
    if code == "SMSDestinationNotEnabled":
        return "texts to this country are switched off in Bird. Turn it on under SMS > Destinations in Bird."
    if code == "SMSDestinationDailySpendExceeded":
        return "today's spending limit for this country in Bird has been reached (SMS > Destinations)."
    if code.startswith("SMSSender") or code == "SMSAlphaNotSupported":
        return f"Bird doesn't accept the From number ({why}). Use the number your Bird workspace owns."
    return why or f"Bird answered {status}"


def send_bird_sms(key: str, sender: str, phones: list, text: str) -> tuple:
    """Text each phone from the parent's Bird number: POST {region}.platform.bird.com/v1/sms/messages with
    to, from, text and category (Bird answers 202 Accepted). Returns (ok, what went wrong). The key goes only
    in the Authorization header, only to Bird. Never raises."""
    if not (key.startswith("bk_") and sender and phones):
        return False, "Bird is not set up"
    problems = []
    for phone in phones:
        body = {"to": phone, "from": sender, "text": text[:640], "category": "transactional"}
        request = urllib.request.Request(bird_base(key) + "/v1/sms/messages", data=json.dumps(body).encode(),
                                         method="POST", headers={
                                             "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                             "Accept": "application/json", "Idempotency-Key": secrets.token_hex(16)})
        try:
            with urllib.request.urlopen(request, timeout=15):
                pass
        except urllib.error.HTTPError as error:
            try:
                raw = error.read(2000).decode(errors="replace")
                data = json.loads(raw) if raw.strip().startswith("{") else {}
            except (OSError, ValueError):
                raw, data = "", {}
            problems.append(f"{phone}: Bird error: {bird_problem(error.code, data, raw)}")
        except (OSError, ValueError, http.client.HTTPException) as error:
            problems.append(f"{phone}: {error}")
    return not problems, "; ".join(problems)


def send_phone_alert(server: str, topic: str, title: str, message: str, click: str = "") -> bool:
    """POST one notification to ntfy. Never raises."""
    headers = {"Title": title.encode("ascii", "replace").decode(), "Tags": "school_satchel"}
    if click:
        headers["Click"] = click
    try:
        request = urllib.request.Request(f"{server}/{topic}", data=message.encode(), method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=10):
            return True
    except (OSError, ValueError, http.client.HTTPException):
        return False


def alert(c, kind: str, title: str, message: str) -> None:
    """A phone alert of this kind, if a parent turned it on (sent in the background): a text message through
    the parent's Bird number, or the ntfy app. Never his name."""
    settings = alert_settings(c)
    if not (settings["enabled"] and alerts_ready(settings) and kind in settings["kinds"]):
        return
    click = (settings["dashboard"] + "parent#today") if settings["dashboard"] else ""
    if settings["method"] == "bird":
        text = f"Lesson Gate: {title}. {message}" + (f" {click}" if click else "")
        threading.Thread(target=send_bird_sms, daemon=True, args=(
            settings["bird_key"], settings["bird_from"], settings["phones"], text)).start()
        return
    threading.Thread(target=send_phone_alert, args=(settings["server"], settings["topic"], title, message, click),
                     daemon=True).start()


def once_today(c, key: str) -> bool:
    """True the first time it's asked for this key today."""
    if get_setting(c, f"alerted_{key}_{today()}"):
        return False
    set_setting(c, f"alerted_{key}_{today()}", "1")
    return True


def time_request(c) -> dict:
    try:
        data = json.loads(get_setting(c, "time_request") or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) and data.get("day") == today() else {}


@app.post("/request-time")
def request_time(request: Request):
    """His "Ask for 15 more minutes" button on the time's-up screen: a phone alert to the parent."""
    if not is_local(request):
        raise HTTPException(403)
    with database() as c:
        settings = alert_settings(c)
        if in_night(c) or not settings["enabled"] or not alerts_ready(settings) or "request" not in settings["kinds"]:
            raise HTTPException(409, "Not now")
        current = time_request(c)
        if current.get("status") == "pending" or now_ts() - float(current.get("at") or 0) < REQUEST_GAP:
            return {"status": current.get("status", "pending"), "message": "You already asked. Let's wait."}
        set_setting(c, "time_request", json.dumps({"day": today(), "at": now_ts(), "status": "pending"}))
        log(c, f"He asked for {MORE_TIME} more minutes")
        alert(c, "request", "More time?", f"He's asking for {MORE_TIME} more minutes of reward time. "
                                          "Open Lesson Gate to say yes or no.")
    return {"status": "pending", "message": "Asked! Let's wait for a parent."}


@app.post("/parent/time-request", dependencies=[Depends(parent_post)])
def answer_time_request(request: Request, answer: str = Form(...)):
    if answer not in ("yes", "no"):
        raise HTTPException(400)
    with database() as c:
        current = time_request(c)
        if current.get("status") != "pending":
            raise HTTPException(409, "There is no request waiting")
        added = add_bonus_minutes(c, MORE_TIME) if answer == "yes" else 0
        set_setting(c, "time_request", json.dumps({**current, "status": "approved" if answer == "yes" else "denied"}))
        if answer == "no":
            log(c, f"Parent said no to his request for {MORE_TIME} more minutes")
            flash = "No sent. His screen tells him."
        elif added:
            log(c, f"Parent approved his request for {MORE_TIME} more minutes"
                   + ("" if added == MORE_TIME else f" ({added} added: today's extra time reached the maximum)"))
            flash = f"Yes sent: he has {added} more minutes."
        else:
            log(c, f"Parent approved his request for {MORE_TIME} more minutes, but today's extra time is at the maximum")
            flash = "Yes sent. " + BONUS_FULL
    return back("today", request=request, flash=flash)


@app.post("/parent/alerts", dependencies=[Depends(parent_post)])
def save_alerts(request: Request, enabled: str = Form(""), server: str = Form("https://ntfy.sh"),
                kinds: list[str] = Form(default=[]), new_topic: str = Form(""), method: str = Form("ntfy"),
                bird_from: str = Form(""), bird_key: str = Form(""), phones: str = Form(""),
                return_to: str = Form("")):
    server = server.strip().rstrip("/") or "https://ntfy.sh"
    if not valid_url(server):
        raise HTTPException(400, "The ntfy server must be a web address like https://ntfy.sh")
    if method not in ("ntfy", "bird"):
        raise HTTPException(400)
    numbers = []
    for raw in re.split(r"[,\n]", phones):
        if not raw.strip():
            continue
        number = phone_number(raw)
        if not number:
            raise HTTPException(400, f"That phone number doesn't look right: {raw.strip()[:20]} (like +15551234567)")
        numbers.append(number)
    sender = phone_number(bird_from) if bird_from.strip() else ""
    if bird_from.strip() and not sender:
        raise HTTPException(400, "Write your Bird number like +18885550123")
    if bird_key.strip() and not bird_key.strip().startswith("bk_"):
        raise HTTPException(400, "Bird API keys start with bk_ (create one in Bird and paste it here)")
    with database() as c:
        set_setting(c, "alert_method", method)
        set_setting(c, "bird_from", sender)
        if bird_key.strip():  # an empty box keeps the saved key
            set_setting(c, "bird_key", bird_key.strip())
        set_setting(c, "alert_phones", ",".join(dict.fromkeys(numbers[:5])))
        if new_topic or not get_setting(c, "ntfy_topic"):
            set_setting(c, "ntfy_topic", "lessongate-" + secrets.token_hex(12))
        set_setting(c, "alerts_enabled", "1" if enabled else "0")
        set_setting(c, "ntfy_server", server)
        set_setting(c, "alert_kinds", ",".join(k for k in kinds if k in ALERT_KINDS))
        set_setting(c, "dashboard_url", str(request.base_url))  # the address this phone or computer used
        log(c, f"Phone alerts {'on' if enabled else 'off'}")
    return back("alerts", return_to, request=request,
                flash="Phone alerts saved." + ("" if enabled else " They're off for now."))


@app.post("/parent/alerts/test", dependencies=[Depends(parent_post)])
def test_alert(request: Request, return_to: str = Form("")):
    with database() as c:
        settings = alert_settings(c)
    if not alerts_ready(settings):
        raise HTTPException(400, "Fill in and save the phone alert settings first")
    detail = ""
    if settings["method"] == "bird":
        ok, detail = send_bird_sms(settings["bird_key"], settings["bird_from"], settings["phones"],
                                   "Lesson Gate: text alerts work. You'll get these when something needs you.")
    else:
        ok = send_phone_alert(settings["server"], settings["topic"], "Lesson Gate test",
                              "Phone alerts work. You'll get these when something needs you.",
                              (settings["dashboard"] + "parent#today") if settings["dashboard"] else "")
    if ok:
        request.session["flash"] = "Test alert sent. It should be on your phone now."
    else:
        request.session["flash_error"] = ("The test alert could not be sent" + (f": {detail}" if detail else
                                                                                ". Check the Pi's internet connection."))
    return back("alerts", return_to)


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
    return back("games" if service == "games" else "websites")


@app.post("/parent/websites", dependencies=[Depends(parent_post)])
def add_website(request: Request, name: str = Form(...), url: str = Form(...), scope: str = Form("domain")):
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
    return back("websites", request=request, flash=f"Website added: {name}.")


@app.post("/parent/browser-lock", dependencies=[Depends(parent_post)])
def browser_lock_settings(request: Request, enforce: str = Form(""), google_signin: str = Form(""),
                          extra_hosts: str = Form("")):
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
    return back("websites", request=request, flash="Browser lock saved.")


@app.post("/parent/websites/{site_id}/toggle", dependencies=[Depends(parent_post)])
def toggle_website(request: Request, site_id: int):
    with database() as c:
        row = c.execute("select name, enabled from websites where id=?", (site_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        c.execute("update websites set enabled=? where id=?", (0 if row["enabled"] else 1, site_id))
        log(c, f"Website {'disabled' if row['enabled'] else 'enabled'}: {row['name']}")
    return back("websites", request=request,
                flash=f"{row['name']} is {'off' if row['enabled'] else 'on'} on his screen.")


@app.post("/parent/websites/{site_id}/delete", dependencies=[Depends(parent_post)])
def delete_website(request: Request, site_id: int):
    with database() as c:
        row = c.execute("select name from websites where id=?", (site_id,)).fetchone()
        if row:
            c.execute("delete from websites where id=?", (site_id,))
            log(c, f"Website removed: {row['name']}")
    return back("websites", request=request, flash=f"Website removed: {row['name']}." if row else "")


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
        raise HTTPException(400, "Add your Claude API key under Claude key & spending")
    with database() as c:
        if cap_reached(c):
            raise HTTPException(403, f"This month's Claude cap (${claude_cap(c):.2f}) has been reached. "
                                     "Raise it under Claude key & spending, or wait until next month.")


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
    return back("review")


# --------------------------------------------------------------------------
# This week at school: the class newsletter becomes a draft set for each subject it touches
# --------------------------------------------------------------------------
def call_claude_week_topics(text: str, subjects: list) -> dict:
    """{subject: what the class is doing in it this week} from a school newsletter; only subjects it mentions."""
    schema = {"type": "object", "properties": {"subjects": {"type": "array", "items": {
        "type": "object", "properties": {"subject": {"type": "string", "enum": list(subjects)},
                                         "topics": {"type": "string"}},
        "required": ["subject", "topics"], "additionalProperties": False}}},
        "required": ["subjects"], "additionalProperties": False}
    prompt = (f"Here is what a 3rd grade class is doing at school this week (a newsletter or teacher's note):\n"
              f"<week>\n{text}\n</week>\n\nFor each of these subjects: {', '.join(subjects)}, say briefly (one or "
              "two sentences) what skills or topics the class is working on this week, using only what the text "
              "says ('measurement' is time, measuring, volume, mass, graphs, area, perimeter and money; 'typing' "
              "can practice this week's vocabulary or topics). Leave out a subject the text says nothing about. "
              "Never include names or personal details. Return only the requested schema.")
    message = claude_create("school-week", max_tokens=1500,
                            output_config={"format": {"type": "json_schema", "schema": schema}},
                            messages=[{"role": "user", "content": prompt}])
    found = {}
    for item in response_json(message).get("subjects", []):
        if isinstance(item, dict) and item.get("subject") in subjects and str(item.get("topics") or "").strip():
            found[item["subject"]] = clean(str(item["topics"]), 400)
    return found


@app.post("/parent/school-week", dependencies=[Depends(parent_post)])
def school_week(request: Request, text: str = Form(...), count: int = Form(5)):
    """Paste the class newsletter: Claude drafts this week's questions for each of his active subjects it
    mentions. Every set is a draft for review."""
    text = (text or "").strip()[:CHAT_LIMIT]
    if len(text) < 20:
        raise HTTPException(400, "Paste the newsletter or a few lines about this week at school")
    if not 3 <= count <= 8:
        raise HTTPException(400, "Choose 3 to 8 questions per subject")
    require_claude()
    with database() as c:
        subjects = [r["kind"] for r in c.execute(
            "select kind from mission_config where active=1 order by sort_order") if r["kind"] in KINDS]
    if not subjects:
        raise HTTPException(400, "Turn on at least one mission first")
    try:
        topics = call_claude_week_topics(text, subjects)
    except Exception:
        raise HTTPException(502, "Claude could not read this week's topics. Try again.")
    if not topics:
        raise HTTPException(400, "Claude found nothing in the text for his subjects. Add more detail and try again.")
    made = []
    for subject, about in topics.items():
        try:
            raw_questions = call_claude_batch(subject, f"This week at school the class is working on: {about}", [], count)
        except Exception:
            continue
        with database() as c:
            batch_id = c.execute("select coalesce(max(batch_id), 0) + 1 from questions").fetchone()[0]
            saved = 0
            for raw in raw_questions[:count]:
                try:
                    add_question(c, subject, raw, "draft", source="claude", batch_id=batch_id)
                    saved += 1
                except (ValueError, AttributeError, TypeError):
                    continue
            if saved:
                log(c, f"Claude drafted {saved} {subject} questions for this week at school ({about[:80]})")
                made.append(f"{saved} {subject}")
    if not made:
        raise HTTPException(502, "Claude's questions did not pass the checks. Try again.")
    claude_finished(request, "Claude finished this week's questions: " + ", ".join(made) + ". Review them below.")
    return back("review")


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


def set_question_image(c, question_id: int, data: bytes, table: str = "questions") -> None:
    """Store a picture for the question (or, with table="passages", the story; b"" removes it) and delete the
    one it replaces."""
    assert table in ("questions", "passages")
    row = c.execute(f"select image from {table} where id=?", (question_id,)).fetchone()
    name = ""
    if data:
        name = secrets.token_hex(12) + ".img"
        path = question_image_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    c.execute(f"update {table} set image=? where id=?", (name, question_id))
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
def upload_question_image(question_id: int, image: UploadFile = File(None), return_to: str = Form("")):
    data = read_image_upload(image)
    if not data:
        raise HTTPException(400, "Choose a picture first")
    with database() as c:
        question_row(c, question_id)
        set_question_image(c, question_id, data)
        log(c, "Picture added to a question")
    return back("questions", return_to)  # a draft's picture tools are on Review


@app.post("/parent/questions/{question_id}/image/remove", dependencies=[Depends(parent_post)])
def remove_question_image(question_id: int, return_to: str = Form("")):
    with database() as c:
        question_row(c, question_id)
        set_question_image(c, question_id, b"")
        log(c, "Picture removed from a question")
    return back("questions", return_to)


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


@app.post("/parent/passages/{passage_id}/image", dependencies=[Depends(parent_post)])
def upload_passage_image(passage_id: int, image: UploadFile = File(None), return_to: str = Form("")):
    data = read_image_upload(image)
    if not data:
        raise HTTPException(400, "Choose a picture first")
    with database() as c:
        if not c.execute("select 1 from passages where id=?", (passage_id,)).fetchone():
            raise HTTPException(404)
        set_question_image(c, passage_id, data, "passages")
        log(c, "Picture added to a story")
    return back("questions", return_to)


@app.post("/parent/passages/{passage_id}/image/remove", dependencies=[Depends(parent_post)])
def remove_passage_image(passage_id: int, return_to: str = Form("")):
    with database() as c:
        if not c.execute("select 1 from passages where id=?", (passage_id,)).fetchone():
            raise HTTPException(404)
        set_question_image(c, passage_id, b"", "passages")
        log(c, "Picture removed from a story")
    return back("questions", return_to)


@app.get("/parent/passages/{passage_id}/image")
def parent_passage_image(request: Request, passage_id: int):
    if not is_parent(request):
        raise HTTPException(403)
    with database() as c:
        row = c.execute("select image from passages where id=?", (passage_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    return image_response(row["image"])


@app.get("/round/{kind}/passage-image")
def round_passage_image(kind: str, practice: str = ""):
    """The picture of the story on his screen."""
    if kind not in PASSAGE_KINDS:
        raise HTTPException(404)
    with database() as c:
        mission = active_mission(c, kind)
        rnd = get_round(c, mission["id"], kind) if mission and (mission["status"] != "complete" or practice == "1") \
            else None
        row = c.execute("select image from passages where id=?", (rnd["passage_id"],)).fetchone() \
            if rnd and rnd["passage_id"] else None
    if not row:
        raise HTTPException(404)
    return image_response(row["image"])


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
def approve_question(question_id: int, return_to: str = Form("")):
    with database() as c:
        row = question_row(c, question_id)
        c.execute("update questions set status='approved' where id=?", (question_id,))
        if row["passage_id"]:
            c.execute("update passages set status='approved' where id=? and status='draft'", (row["passage_id"],))
        reopen_mission(c, row["subject"])
        log(c, f"{row['subject']} question approved and published")
    return back("questions", return_to)  # a draft on Review, or Bring back in the question bank


@app.post("/parent/questions/{question_id}/retire", dependencies=[Depends(parent_post)])
def retire_question(question_id: int):
    with database() as c:
        question_row(c, question_id)
        c.execute("update questions set status='retired' where id=?", (question_id,))
        log(c, "Question retired")
    return back("questions")


@app.post("/parent/questions/{question_id}/delete", dependencies=[Depends(parent_post)])
def delete_question(question_id: int, return_to: str = Form("")):
    with database() as c:
        question_row(c, question_id)
        set_question_image(c, question_id, b"")
        c.execute("delete from questions where id=?", (question_id,))
        log(c, "Question deleted")
    return back("questions", return_to)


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
    return back("review")


@app.post("/parent/batches/{batch_id}/discard", dependencies=[Depends(parent_post)])
def discard_batch(batch_id: int):
    with database() as c:
        c.execute("delete from questions where batch_id=? and status='draft'", (batch_id,))
        c.execute("delete from passages where batch_id=? and status='draft'", (batch_id,))
        log(c, "Draft question set discarded")
    return back("review")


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
    return back("review")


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
    return back("review")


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
    return back("review")


@app.post("/parent/passages/{passage_id}/{action}", dependencies=[Depends(parent_post)])
def passage_action(passage_id: int, action: str):
    if action not in ("retire", "restore", "delete"):
        raise HTTPException(404)
    with database() as c:
        row = c.execute("select subject from passages where id=?", (passage_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        if action == "delete":
            set_question_image(c, passage_id, b"", "passages")
            for q in c.execute("select id from questions where passage_id=?", (passage_id,)).fetchall():
                set_question_image(c, q["id"], b"")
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


def fetch_limited(url: str, limit: int, timeout: float = 15) -> tuple:
    """(bytes, final address) of a page or picture, at most `limit` bytes. Raises OSError/ValueError."""
    request = urllib.request.Request(url, headers={"User-Agent": "LessonGate/1.0 (home learning kiosk)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("too large")
        return data, response.geturl()


def find_story_picture(page_url: str, passage: str, domains: list) -> bytes:
    """The illustration printed with a public-domain story on its page, if there is one: fetched by the Pi, only
    from the approved public-domain sites, only a real picture under 5 MB. b"" otherwise (never an error)."""
    try:
        html, final = fetch_limited(page_url, 4_000_000)
        if not sources.host_allowed(final, domains):
            return b""
        for url in sources.story_pictures(html.decode("utf-8", errors="replace"), final, passage)[:3]:
            if not (url.startswith("https://") or url.startswith("http://")) or not sources.host_allowed(url, domains):
                continue
            try:
                data, where = fetch_limited(url, MAX_IMAGE_BYTES)
            except (OSError, ValueError, http.client.HTTPException):
                continue
            if sources.host_allowed(where, domains) and image_type(data):
                return data
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return b""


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
            batch_id, saved, dropped = save_passage_set(
                c, subject, mode, str(result.get("title") or topic or "Passage"), passage, title, url,
                raw_questions, {u: p["text"] for u, p in pages.items()}, count)
            log(c, f"Claude drafted a {subject} passage from {url} with {saved} questions "
                   f"({dropped} dropped by the source checks)")
    except ValueError as error:
        raise ValueError(f"The draft did not pass the source checks: {error}. Try again.")
    picture = find_story_picture(url, passage, public_domains) if mode == "public_domain" else b""
    if picture:  # the story's own illustration from its page
        with database() as c:
            row = c.execute("select id from passages where batch_id=? order by id desc limit 1", (batch_id,)).fetchone()
            if row:
                set_question_image(c, row["id"], picture, "passages")
    return (f"Drafted '{result.get('title') or topic}' from {url}: {saved} questions kept, {dropped} dropped by checks"
            + (", with its picture." if picture else "."))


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
    return back("review")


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
CHAT_LIMIT = 20000  # characters per message: room for a whole pasted newsletter
MANAGER_SYSTEM = """You manage the {subject} questions in Lesson Gate, a learning app for a 3rd grade student \
(about 8 years old). You are talking with the student's parent.

You can look at the question bank and the student's answer history with your tools, create new questions as a \
DRAFT set (the parent reviews and approves drafts on the Review page before the student ever sees them), and \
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
    "facts": "Times Tables holds one multiplication fact per question, 'entry' type, written exactly like "
             "'7 × 8 = ?' (1 to 10 times 1 to 10, Common Core 3.OA.C.7); all 100 are already there, so suggest "
             "retiring or reviewing rather than adding.",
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


def run_manager_tool(subject: str, name: str, args: dict, activity: list, origin: str = "") -> str:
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
                           "note": "Saved as a draft set; the parent reviews it on the Review page."})
    if name == "suggest_retire":
        reason = clean(str(args.get("reason", "")), 300)
        with database() as c:
            ids = [r["id"] for r in c.execute(
                f"select id from questions where subject=? and status='approved' and id in "
                f"({','.join('?' * len(args.get('question_ids') or [0]))})",
                (subject, *[int(i) for i in (args.get("question_ids") or [0])]))]
            if ids:
                c.execute("insert into manager_suggestions(subject, kind, question_ids, reason, origin, created_at) "
                          "values(?,?,?,?,?,?)", (subject, "retire", json.dumps(ids), reason, origin,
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
        name_free_system = HOME_SYSTEM if subject == HOME else \
            MANAGER_SYSTEM.format(subject=subject, subject_notes=SUBJECT_NOTES.get(subject, ""))
    tools = home_tools() if subject == HOME else manager_tools(subject)
    user_turn = [{"type": "text", "text": text}]
    save_manager_message(subject, "user", user_turn, text)
    messages = history + [{"role": "user", "content": user_turn}]
    activity, reply = [], ""
    for _ in range(MANAGER_MAX_STEPS):
        try:
            response = claude_create("manager", max_tokens=8000, system=name_free_system,
                                     tools=tools, messages=messages,
                                     cache_control={"type": "ephemeral"})
        except ClaudeCapReached:
            reply = "This month's Claude cap has been reached, so I stopped. You can raise it under Claude key & spending."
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
                    output = (run_home_tool if subject == HOME else run_manager_tool)(
                        subject, block["name"], block.get("input") or {}, activity)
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
    if subject not in KINDS and subject != HOME:
        raise HTTPException(404)
    try:
        text = clean(str((await request.json())["message"]), CHAT_LIMIT)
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
        if subject == HOME:
            result["drafts"] = c.execute("select count(*) from questions where status='draft'").fetchone()[0]
            result["suggestions"] = c.execute("select count(*) from manager_suggestions where origin='home' and "
                                              "status='pending'").fetchone()[0]
        else:
            result["drafts"] = c.execute("select count(*) from questions where subject=? and status='draft'",
                                         (subject,)).fetchone()[0]
            result["suggestions"] = c.execute("select count(*) from manager_suggestions where subject=? and "
                                              "status='pending' and coalesce(origin, '') != ?",
                                              (subject, HOME)).fetchone()[0]
    return result


@app.post("/parent/manager/{subject}/new", dependencies=[Depends(parent_post)])
def manager_new_conversation(subject: str):
    if subject not in KINDS and subject != HOME:
        raise HTTPException(404)
    with database() as c:
        set_setting(c, f"manager_conversation_{subject}", str(manager_conversation(c, subject) + 1))
    return back("today" if subject == HOME else "questions")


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
        if action == "apply" and row["kind"] == "setting":
            change = json.loads(row["payload"] or "{}")
            check_change(c, change)  # checked again: things may have changed since Claude proposed it
            apply_change(c, change)
            log(c, f"Applied Claude's suggestion: {describe_change(c, change)}")
        c.execute("update manager_suggestions set status=? where id=?",
                  ("applied" if action == "apply" else "dismissed", suggestion_id))
    return back("today" if row["origin"] == HOME else "review")


# --------------------------------------------------------------------------
# The Today tab's Claude: one conversation for every subject and the mission schedule. It can look at
# everything and draft questions for any subject (drafts wait for the parent, as with the subject managers).
# Changes to missions, reward minutes and night time are only PROPOSED: each becomes a card the parent applies
# or dismisses, worded by Lesson Gate itself (describe_change), and checked again when applied.
# --------------------------------------------------------------------------
HOME = "home"
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
HOME_SYSTEM = """You are the parent's assistant for Lesson Gate, a learning app for a 3rd grade student (about 8 \
years old). His daily missions (short rounds of questions in math, typing, spelling, reading, science, time & \
measurement and times tables) unlock his reward time. You are talking with the student's parent.

With your tools you can look at every subject, his results and the mission schedule; draft new questions for any \
subject (saved as a DRAFT set the parent approves on the Review page); suggest retiring questions; \
and PROPOSE changes to a mission (on/off, required, days, questions per round, right answers needed), the daily \
reward minutes, and the night-time schedule. A proposal is only a card the parent applies or dismisses: you \
cannot change anything yourself, so never say that you did; say you've put it up for them to approve.

When the parent gives a Smore newsletter link, use read_newsletter_link: it puts the dates, to-dos and topics \
on the School tab for them to check, so tell them to look there (and don't draft questions for those topics \
yourself: the School tab offers that). When the parent pastes a newsletter's text instead, pick out what the class is doing in each subject, \
draft a few practice questions per subject on exactly those topics (spelling words: 'letters' questions with a \
clue that never contains the word), and say what you drafted where. Leave out names and personal details.

Look at the data with your tools before describing how he is doing; never guess numbers. Call him "the student" \
or "he". Keep replies short and practical for a busy parent. Keep questions original, accurate and right for a \
3rd grader, each with a kind hint and a short explanation."""


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


def home_tools() -> list:
    subject_prop = {"type": "string", "enum": list(KINDS)}
    allowed = "; ".join(f"{k}: {', '.join(qlib.SUBJECT_TYPES[k])}" for k in KINDS)
    return [
        {"name": "get_school_overview", "strict": True,
         "description": "Everything at a glance: each mission's settings (on/off, required, days, questions per "
                        "round, right answers needed), today's mission status, each subject's question counts, "
                        "mastered and struggling questions and the last 14 days of answers, his stars and streak, "
                        "the daily reward minutes and the night-time schedule.",
         "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
        {"name": "list_questions", "strict": True,
         "description": "List one subject's questions with answers and his stats (times seen, right first time, "
                        "misses, mastery box 0-4, last result). Max 60.",
         "input_schema": {"type": "object", "properties": {
             "subject": subject_prop,
             "status": {"type": "string", "enum": ["approved", "draft", "retired", "all"]},
             "search": {"type": "string", "description": "Optional text to match in the question; empty for all."}},
             "required": ["subject", "status", "search"], "additionalProperties": False}},
        {"name": "get_answer_history", "strict": True,
         "description": "Every answer he gave in one subject over the last N days (max 60), per question.",
         "input_schema": {"type": "object", "properties": {"subject": subject_prop, "days": {"type": "integer"}},
                          "required": ["subject", "days"], "additionalProperties": False}},
        {"name": "create_draft_questions", "strict": True,
         "description": "Create new questions for ONE subject as one draft set for the parent to review (call it "
                        "once per subject). Allowed types per subject: " + allowed + ". 'letters' (spelling): the "
                        "answer is the word and the prompt a clue that never contains it. 'entry': a typed answer. "
                        "'choice': answer plus 2-4 wrong_choices. Times tables are written exactly like '7 × 8 = ?'.",
         "input_schema": {"type": "object", "properties": {
             "subject": subject_prop, "questions": {"type": "array", "items": dict(QUESTION_SCHEMA)}},
             "required": ["subject", "questions"], "additionalProperties": False}},
        {"name": "suggest_retire", "strict": True,
         "description": "Suggest retiring approved questions in one subject (mastered, duplicate or confusing). "
                        "Only a suggestion; the parent decides.",
         "input_schema": {"type": "object", "properties": {
             "subject": subject_prop, "question_ids": {"type": "array", "items": {"type": "integer"}},
             "reason": {"type": "string"}},
             "required": ["subject", "question_ids", "reason"], "additionalProperties": False}},
        {"name": "propose_mission_change", "strict": True,
         "description": "Propose changing one mission. Use null for anything that stays as it is. days: the days "
                        "it runs (at least one). round_size: questions per round (1-20); round_pass: right "
                        "answers needed (at most round_size). The parent sees a card to apply or dismiss.",
         "input_schema": {"type": "object", "properties": {
             "mission": subject_prop,
             "active": _nullable({"type": "boolean"}),
             "required": _nullable({"type": "boolean"}),
             "days": _nullable({"type": "array", "items": {"type": "string", "enum": list(DAY_NAMES)}}),
             "round_size": _nullable({"type": "integer"}),
             "round_pass": _nullable({"type": "integer"}),
             "reason": {"type": "string"}},
             "required": ["mission", "active", "required", "days", "round_size", "round_pass", "reason"],
             "additionalProperties": False}},
        {"name": "read_newsletter_link", "strict": True,
         "description": "Read a class newsletter from its Smore link (https://app.smore.com/n/...). The Pi fetches "
                        "the page and pulls out dates, to-dos, topics, spelling words and vocabulary; they wait on the "
                        "School tab for the parent to check and save. Returns what was found.",
         "input_schema": {"type": "object", "properties": {"url": {"type": "string"}},
                          "required": ["url"], "additionalProperties": False}},
        {"name": "propose_reward_minutes", "strict": True,
         "description": "Propose a new daily reward time in minutes (0-600; 0 means no limit).",
         "input_schema": {"type": "object", "properties": {"minutes": {"type": "integer"}, "reason": {"type": "string"}},
                          "required": ["minutes", "reason"], "additionalProperties": False}},
        {"name": "propose_night_schedule", "strict": True,
         "description": "Propose the night-time schedule: on/off and start/end times in 24-hour HH:MM (for "
                        "example 20:00 to 07:00). The playlist stays as it is.",
         "input_schema": {"type": "object", "properties": {
             "enabled": {"type": "boolean"}, "start": {"type": "string"}, "end": {"type": "string"},
             "reason": {"type": "string"}},
             "required": ["enabled", "start", "end", "reason"], "additionalProperties": False}},
    ]


def home_overview(c) -> dict:
    general = (int(get_setting(c, "round_size", "5")), int(get_setting(c, "round_pass", "4")))
    today_status = {m["kind"]: m["status"] for m in today_missions(c)}
    since = (date.fromisoformat(today()) - timedelta(days=13)).isoformat()
    missions = []
    for cfg in c.execute("select * from mission_config order by sort_order"):
        kind = cfg["kind"]
        counts = dict(c.execute("select status, count(*) from questions where subject=? group by status",
                                (kind,)).fetchall())
        stats = c.execute("""select sum(s.box >= ?), sum(s.box <= 1 and s.misses > 0)
                             from question_stats s join questions q on q.id = s.question_id
                             where q.subject=? and q.status='approved'""", (MASTERED_BOX, kind)).fetchone()
        answers = c.execute("""select count(*), sum(result='first'), sum(result='missed') from answer_log
                               where subject=? and day>=?""", (kind, since)).fetchone()
        missions.append({
            "mission": kind, "title": cfg["title"], "active": bool(cfg["active"]), "required": bool(cfg["required"]),
            "days": [DAY_NAMES[int(d)] for d in (cfg["days"] or "")],
            "round_size": cfg["round_size"] or general[0], "round_pass": cfg["round_pass"] or general[1],
            "uses_general_round_setting": not (cfg["round_size"] and cfg["round_pass"]),
            "today": today_status.get(kind, "not scheduled today"),
            "questions_by_status": counts, "mastered": stats[0] or 0, "struggling": stats[1] or 0,
            "last_14_days": {"answers": answers[0], "right_first_try": answers[1] or 0, "missed": answers[2] or 0}})
    night = night_settings(c)
    progress = progress_summary(c)
    return {"today": today(), "weekday": DAY_NAMES[date.fromisoformat(today()).weekday()], "missions": missions,
            "daily_reward_minutes": int(get_setting(c, "reward_minutes", "45") or 0),
            "night": {"enabled": night["enabled"], "start": night["start"], "end": night["end"]},
            "stars": progress["stars"], "streak_days": progress["streak"]}


def check_change(c, change: dict) -> None:
    """Raises HTTPException with a plain reason when a proposed change can't be applied as it stands."""
    kind = change.get("type")
    if kind == "mission":
        if change.get("mission") not in KINDS:
            raise HTTPException(400, "Unknown mission")
        if all(change.get(k) is None for k in ("active", "required", "days", "round_size", "round_pass")):
            raise HTTPException(400, "The change doesn't change anything")
        days = change.get("days")
        if days is not None and (not days or any(d not in EVERY_DAY for d in days)):
            raise HTTPException(400, "Pick at least one day")
        size, needed = mission_rules_after(c, change)
        if not 1 <= size <= MAX_ROUND_SIZE:
            raise HTTPException(400, f"Questions per round must be between 1 and {MAX_ROUND_SIZE}")
        if not 1 <= needed <= size:
            raise HTTPException(400, "Right answers needed must be at least 1 and no more than the questions per round")
    elif kind == "reward_minutes":
        if not isinstance(change.get("minutes"), int) or not 0 <= change["minutes"] <= 600:
            raise HTTPException(400, "Daily reward minutes must be 0 to 600 (0 means no limit)")
    elif kind == "night":
        start, end = parse_clock_time(str(change.get("start", ""))), parse_clock_time(str(change.get("end", "")))
        if not start or not end:
            raise HTTPException(400, "Night time needs a start and an end like 20:00 and 07:00")
        if start == end:
            raise HTTPException(400, "The start and end times must be different")
    else:
        raise HTTPException(400, "Unknown change")


def mission_rules_after(c, change: dict) -> tuple:
    """(questions per round, right answers needed) the mission would have after this change."""
    cfg = c.execute("select round_size, round_pass from mission_config where kind=?", (change["mission"],)).fetchone()
    general = (int(get_setting(c, "round_size", "5")), int(get_setting(c, "round_pass", "4")))
    size = change.get("round_size") or (cfg["round_size"] if cfg and cfg["round_size"] else general[0])
    needed = change.get("round_pass")
    if needed is None:
        current = (cfg["round_pass"] if cfg and cfg["round_pass"] else general[1])
        old_size = (cfg["round_size"] if cfg and cfg["round_size"] else general[0])
        # a new round size keeps the same share (4 of 5 -> 8 of 10); the same size keeps its pass mark
        needed = current if size == old_size else min(size, max(1, round(size * current / old_size)))
    return int(size), int(needed)


def apply_change(c, change: dict) -> None:
    kind = change["type"]
    if kind == "mission":
        mission = change["mission"]
        if change.get("active") is not None:
            c.execute("update mission_config set active=? where kind=?", (int(change["active"]), mission))
        if change.get("required") is not None:
            c.execute("update mission_config set required=? where kind=?", (int(change["required"]), mission))
        if change.get("days") is not None:
            c.execute("update mission_config set days=? where kind=?", ("".join(sorted(set(change["days"]))), mission))
        if change.get("round_size") is not None or change.get("round_pass") is not None:
            c.execute("update mission_config set round_size=?, round_pass=? where kind=?",
                      (*mission_rules_after(c, change), mission))
    elif kind == "reward_minutes":
        set_setting(c, "reward_minutes", str(change["minutes"]))
    elif kind == "night":
        set_setting(c, "night_enabled", "1" if change["enabled"] else "0")
        set_setting(c, "night_start", change["start"])
        set_setting(c, "night_end", change["end"])


def describe_change(c, change: dict) -> str:
    """The card's wording, made here (not by Claude) so it says exactly what Apply will do."""
    kind = change.get("type")
    if kind == "mission":
        row = c.execute("select title from mission_config where kind=?", (change["mission"],)).fetchone()
        parts = []
        if change.get("active") is not None:
            parts.append("turn it on" if change["active"] else "turn it off")
        if change.get("required") is not None:
            parts.append("required for rewards" if change["required"] else "optional (not needed for rewards)")
        if change.get("days") is not None:
            parts.append("days: " + ", ".join(DAY_NAMES[int(d)] for d in sorted(set(change["days"]))))
        if change.get("round_size") is not None or change.get("round_pass") is not None:
            size, needed = mission_rules_after(c, change)
            parts.append(f"{size} questions per round, {needed} right to pass")
        return f"{row['title'] if row else change['mission']} mission: " + "; ".join(parts)
    if kind == "reward_minutes":
        return ("Daily reward time: no limit" if change["minutes"] == 0
                else f"Daily reward time: {change['minutes']} minutes")
    if kind == "night":
        return (f"Night time: on, {change['start']} to {change['end']}" if change["enabled"]
                else f"Night time: off (times kept as {change['start']} to {change['end']})")
    return "Unknown change"


def propose(change: dict, reason: str, activity: list) -> str:
    with database() as c:
        try:
            check_change(c, change)
        except HTTPException as error:
            return json.dumps({"error": f"Not proposed: {error.detail}"})
        summary = describe_change(c, change)
        c.execute("insert into manager_suggestions(subject, kind, question_ids, reason, origin, payload, created_at) "
                  "values(?,?,?,?,?,?,?)", (HOME, "setting", "[]", clean(reason, 300), HOME, json.dumps(change),
                                            datetime.now().isoformat(timespec="seconds")))
    activity.append("Proposed: " + summary)
    return json.dumps({"proposed": summary, "note": "The parent sees a card with Apply and Dismiss."})


def run_home_tool(_subject: str, name: str, args: dict, activity: list) -> str:
    """Execute one of the Today tab Claude's tools on the Pi. Returns JSON text for the tool_result."""
    if name == "get_school_overview":
        with database() as c:
            overview = home_overview(c)
        activity.append("Looked at all subjects and missions")
        return json.dumps(overview)
    if name in ("list_questions", "get_answer_history", "create_draft_questions", "suggest_retire"):
        subject = args.get("subject")
        if subject not in KINDS:
            return json.dumps({"error": "unknown subject"})
        return run_manager_tool(subject, name, {k: v for k, v in args.items() if k != "subject"}, activity,
                                origin=HOME)
    if name == "propose_mission_change":
        days = args.get("days")
        change = {"type": "mission", "mission": args.get("mission"), "active": args.get("active"),
                  "required": args.get("required"),
                  "days": None if days is None else [str(DAY_NAMES.index(d)) for d in days if d in DAY_NAMES],
                  "round_size": args.get("round_size"), "round_pass": args.get("round_pass")}
        return propose(change, str(args.get("reason", "")), activity)
    if name == "read_newsletter_link":
        try:
            newsletter_id = import_newsletter(str(args.get("url", "")))
        except ValueError as error:
            return json.dumps({"error": str(error)})
        with database() as c:
            found = json.loads(c.execute("select extracted from newsletters where id=?",
                                         (newsletter_id,)).fetchone()[0])
        activity.append("Read the newsletter: it's waiting on the School tab for you to check")
        return json.dumps({"found": found, "note": "Saved for review on the School tab; nothing reaches his screen "
                                                   "until the parent presses Save there."})
    if name == "propose_reward_minutes":
        return propose({"type": "reward_minutes", "minutes": args.get("minutes")}, str(args.get("reason", "")),
                       activity)
    if name == "propose_night_schedule":
        return propose({"type": "night", "enabled": bool(args.get("enabled")), "start": str(args.get("start", "")).strip(),
                        "end": str(args.get("end", "")).strip()}, str(args.get("reason", "")), activity)
    return json.dumps({"error": f"unknown tool {name}"})


def home_suggestions(c) -> list:
    """The Today tab's cards: proposed changes, and retire suggestions made from there."""
    cards = []
    for r in c.execute("select * from manager_suggestions where origin=? and status='pending' order by id", (HOME,)):
        card = {"id": r["id"], "kind": r["kind"], "reason": r["reason"]}
        if r["kind"] == "setting":
            card["summary"] = describe_change(c, json.loads(r["payload"] or "{}"))
        else:
            ids = json.loads(r["question_ids"])
            card["subject"] = r["subject"]
            card["prompts"] = [q["prompt"] for q in c.execute(
                f"select prompt from questions where id in ({','.join('?' * len(ids))})", ids)]
        cards.append(card)
    return cards


# --------------------------------------------------------------------------
# School: the class newsletter (a Smore link) read by Claude into dates, to-dos and this week's topics. The
# parent reviews everything before it reaches his screen. His calendar shows the dates meant for him; the
# parent's School tab shows all of it, and a phone alert goes out the evening before.
# --------------------------------------------------------------------------
EVENT_KINDS = ("event", "no_school", "early_release", "spirit_day", "test", "party", "trip", "special", "other")
SCHOOL_REMIND_HOUR = 18  # reminders for tomorrow go out from 6 pm
NEWSLETTER_LIMIT = 30000  # characters of newsletter text sent to Claude
NEWSLETTER_PICTURE_BYTES = 3_750_000  # under Claude's 5 MB per picture once base64-encoded
NEWSLETTER_PICTURES_TOTAL = 15_000_000
NEWSLETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "week_of": {"type": "string", "description": "ISO date the newsletter is for, or empty"},
        "summary": {"type": "string"},
        "events": {"type": "array", "items": {"type": "object", "properties": {
            "date": {"type": "string"}, "end_date": {"type": "string"}, "time": {"type": "string"},
            "title": {"type": "string"}, "details": {"type": "string"},
            "kind": {"type": "string", "enum": list(EVENT_KINDS)},
            "for_child": {"type": "boolean"}, "child_text": {"type": "string"}, "emoji": {"type": "string"}},
            "required": ["date", "end_date", "time", "title", "details", "kind", "for_child", "child_text", "emoji"],
            "additionalProperties": False}},
        "todos": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"}, "details": {"type": "string"}, "due_date": {"type": "string"}},
            "required": ["title", "details", "due_date"], "additionalProperties": False}},
        "topics": {"type": "array", "items": {"type": "object", "properties": {
            "subject": {"type": "string", "enum": list(KINDS)}, "about": {"type": "string"}},
            "required": ["subject", "about"], "additionalProperties": False}},
        "spelling_words": {"type": "array", "items": {"type": "string"}},
        "vocabulary": {"type": "array", "items": {"type": "object", "properties": {
            "word": {"type": "string"}, "meaning": {"type": "string"}, "sentence": {"type": "string"}},
            "required": ["word", "meaning", "sentence"], "additionalProperties": False}},
    },
    "required": ["week_of", "summary", "events", "todos", "topics", "spelling_words", "vocabulary"],
    "additionalProperties": False,
}


def call_claude_newsletter(text: str, pictures: list) -> dict:
    """Read a class newsletter (text plus the teacher's uploaded pictures) into structured items."""
    now = date.fromisoformat(today())
    content = [{"type": "image", "source": {"type": "base64", "media_type": media,
                                            "data": base64.b64encode(raw).decode()}} for raw, media in pictures]
    content.append({"type": "text", "text": (
        f"Today is {now.strftime('%A')} {now.isoformat()}. Below is a 3rd grade class newsletter from the "
        "child's teacher" + (" (the attached pictures are from it: flyers often carry dates)" if pictures else "")
        + ". Read it for the child's parent and return:\n"
        "- events: every dated event. Use ISO dates (YYYY-MM-DD), working out the year from today's date; a range "
        "like 'December 23rd-January 5th' is date + end_date; an event on several dates ('December 2nd, 9th & "
        "16th') is one event per date. time only if given. for_child is true for things an 8-year-old should know "
        "or look forward to (no school, early release, spirit/dress-up days, parties, field trips, tests, library "
        "day, assemblies, specials) and false for adult-only things (PTO meeting, fundraisers, deadlines). "
        "child_text: one short, cheerful sentence an 8-year-old reads, e.g. 'Pajama Day! Wear your PJs to "
        "school.' (empty when for_child is false). emoji: one fitting emoji.\n"
        "- todos: things the PARENT has to do (forms, RSVPs, payments, sign-ups, things to send or bring, "
        "nightly homework routines) with due_date as an ISO date when one is given, else empty.\n"
        "- topics: for each subject the class is working on now, one or two sentences on the skills, only for "
        f"these subjects: {', '.join(KINDS)} ('measurement' is time, measuring, graphs, area, perimeter, money; "
        "'facts' is multiplication facts; reading includes read-alouds and reading skills).\n"
        "- spelling_words: this week's spelling words if the newsletter lists them, else empty.\n"
        "- vocabulary: up to 5 words from it worth learning (a word of the month, read-aloud vocabulary), each "
        "with a meaning and an example sentence an 8-year-old understands.\n"
        "- summary: two or three sentences for the parent. week_of: the week the newsletter is for (ISO) or "
        "empty.\nNever include anyone's contact details. Return only the requested schema.\n\n"
        f"<newsletter>\n{text[:NEWSLETTER_LIMIT]}\n</newsletter>")})
    message = claude_create("newsletter", max_tokens=16000,
                            output_config={"format": {"type": "json_schema", "schema": NEWSLETTER_SCHEMA}},
                            messages=[{"role": "user", "content": content}])
    if message.stop_reason == "max_tokens":
        raise ValueError("That newsletter was too long for Claude to finish reading. Try again.")
    return response_json(message)


def fetch_newsletter(url: str) -> dict:
    """The newsletter page (title, text, pictures as (bytes, type)). Raises ValueError with a reason to show."""
    url = url.strip()
    if not school.is_smore_link(url):
        raise ValueError("Paste the newsletter's Smore link (it starts with https://app.smore.com/ or "
                         "https://www.smore.com/). For other newsletters, paste the text into Claude on the Today tab.")
    try:
        raw, final = fetch_limited(url, 4_000_000, timeout=25)
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise ValueError(f"The Pi couldn't open that link ({error}). Check the link and try again.") from error
    if not school.is_smore_link(final):
        raise ValueError("That link led away from Smore, so it wasn't read.")
    page = school.newsletter_page(raw.decode("utf-8", errors="replace"), final)
    if len(page["text"]) < 200:
        raise ValueError("That page has almost no text. Is it the newsletter itself (not a sign-in page)?")
    pictures, total = [], 0
    for picture in page["pictures"]:
        try:
            data, where = fetch_limited(picture, NEWSLETTER_PICTURE_BYTES, timeout=15)
        except (OSError, ValueError, http.client.HTTPException):
            continue  # a picture that won't load (or is too big) is skipped; the text still counts
        kind = image_type(data)
        if kind and school.is_picture_link(where) and total + len(data) <= NEWSLETTER_PICTURES_TOTAL:
            pictures.append((data, kind))
            total += len(data)
    return {**page, "url": final, "pictures": pictures}


def clean_newsletter(found: dict) -> dict:
    """Claude's reading of a newsletter, checked: real dates near now, short texts, known subjects."""
    now = date.fromisoformat(today())
    events, dropped = [], 0
    for e in found.get("events") or []:
        day = school.checked_date(e.get("date"), now, ahead=400)
        if not str(e.get("title", "")).strip():
            continue
        if not day:
            dropped += 1
            continue
        end = school.checked_date(e.get("end_date"), now, ahead=400)
        events.append({"date": day, "end_date": end if end and end > day else "", "time": clean(str(e.get("time", "")), 40),
                       "title": clean(str(e["title"]), 120), "details": clean(str(e.get("details", "")), 400),
                       "kind": e.get("kind") if e.get("kind") in EVENT_KINDS else "other",
                       "for_child": bool(e.get("for_child")), "child_text": clean(str(e.get("child_text", "")), 160),
                       "emoji": clean(str(e.get("emoji", "")), 8)})
    events.sort(key=lambda e: e["date"])
    todos = [{"title": clean(str(x.get("title", "")), 160), "details": clean(str(x.get("details", "")), 400),
              "due_date": school.checked_date(x.get("due_date"), now, ahead=400)}
             for x in found.get("todos") or [] if str(x.get("title", "")).strip()]
    by_subject = {}  # one topic (and one Claude call) per subject
    for x in found.get("topics") or []:
        if x.get("subject") in KINDS and str(x.get("about", "")).strip():
            by_subject.setdefault(x["subject"], []).append(str(x["about"]).strip())
    topics = [{"subject": s, "about": clean(" ".join(about), 400)} for s, about in by_subject.items()]
    spelling, skipped, seen = [], [], set()
    for raw in found.get("spelling_words") or []:  # only plain words, as written: never 'can't' -> 'cant'
        word = str(raw).strip().lower()
        if re.fullmatch(r"[a-z]{2,15}", word):
            if word not in seen:
                seen.add(word)
                spelling.append(word)
        elif word:
            skipped.append(clean(str(raw), 30))
    vocab = [{"word": clean(str(v.get("word", "")), 30), "meaning": clean(str(v.get("meaning", "")), 160),
              "sentence": clean(str(v.get("sentence", "")), 200)}
             for v in found.get("vocabulary") or [] if str(v.get("word", "")).strip() and str(v.get("meaning", "")).strip()][:5]
    return {"week_of": school.checked_date(found.get("week_of"), now), "summary": clean(str(found.get("summary", "")), 800),
            "events": events, "todos": todos[:20], "topics": topics, "spelling_words": spelling[:25],
            "spelling_skipped": skipped[:10], "vocabulary": vocab, "dates_dropped": dropped}


def import_newsletter(url: str) -> int:
    """Read a newsletter link into a newsletter waiting for the parent's review. Returns its id.
    Raises ValueError with a reason to show the parent."""
    page = fetch_newsletter(url)
    with database() as c:  # the same link already waiting for review: use that one (no second Claude call)
        waiting = c.execute("select id from newsletters where url=? and status='review' order by id desc limit 1",
                            (page["url"],)).fetchone()
        if waiting:
            return waiting["id"]
    try:
        try:
            found = call_claude_newsletter(page["text"], page["pictures"])
        except Exception as error:  # noqa: BLE001 - a picture Claude refuses must not block the dates in the text
            if not page["pictures"] or isinstance(error, (ClaudeCapReached, ValueError)):
                raise
            found = call_claude_newsletter(page["text"], [])
        found = clean_newsletter(found)
    except ClaudeCapReached:
        raise ValueError("This month's Claude cap has been reached. You can raise it under Claude key & spending.")
    except ValueError as error:
        raise ValueError(str(error) if "too long" in str(error) or "declined" in str(error)
                         else "Claude's answer came back incomplete. Try again.") from error
    except Exception as error:  # noqa: BLE001
        raise ValueError(f"Claude couldn't read the newsletter right now ({type(error).__name__}). Try again.") from error
    with database() as c:
        cur = c.execute("insert into newsletters(url, title, week_of, status, extracted, created_at) values(?,?,?,?,?,?)",
                        (page["url"], page["title"] or "Class newsletter", found["week_of"], "review", json.dumps(found),
                         datetime.now().isoformat(timespec="seconds")))
        log(c, f"Newsletter read: {page['title'] or 'class newsletter'} ({len(found['events'])} dates, "
               f"{len(found['todos'])} to-dos)")
        return cur.lastrowid


@app.post("/parent/school/newsletter", dependencies=[Depends(parent_post)])
async def school_newsletter(request: Request, url: str = Form(...)):
    require_claude()
    try:
        await run_in_threadpool(import_newsletter, url)
    except ValueError as error:
        raise HTTPException(400, str(error))
    request.session["flash"] = "Newsletter read. Check what Claude found below, then press Save."
    return back("school")


def draft_topic_questions(topics: list, count: int) -> None:
    """Draft practice questions for this week's topics, in the background (one Claude call per subject)."""
    for topic in topics:
        try:
            raw_questions = call_claude_batch(topic["subject"], f"This week at school the class is working on: "
                                                                f"{topic['about']}", [], count)
        except ClaudeCapReached:
            with database() as c:
                log(c, f"Couldn't draft {topic['subject']} questions from the newsletter: this month's Claude cap was reached")
            continue
        except Exception as error:  # noqa: BLE001 - the others can still be drafted
            with database() as c:
                log(c, f"Couldn't draft {topic['subject']} questions from the newsletter ({type(error).__name__})")
            continue
        with database() as c:
            batch_id = c.execute("select coalesce(max(batch_id), 0) + 1 from questions").fetchone()[0]
            saved = 0
            for raw in raw_questions[:count]:
                try:
                    add_question(c, topic["subject"], raw, "draft", source="newsletter", batch_id=batch_id)
                    saved += 1
                except (ValueError, AttributeError, TypeError):
                    continue
            if saved:
                log(c, f"Claude drafted {saved} {topic['subject']} questions from the newsletter")
            else:
                log(c, f"Claude's {topic['subject']} questions from the newsletter didn't pass the checks")


def already_saved(c, kind: str, day: str, end_day: str, title: str) -> bool:
    # a date the parent removed (kept only until it comes off Family Hub) doesn't count: a newsletter may bring it back
    return bool(c.execute("select 1 from school_items where kind=? and coalesce(day,'')=? and coalesce(end_day,'')=? "
                          "and lower(title)=lower(?) and coalesce(hub_state, '') != 'delete-pending'",
                          (kind, day or "", end_day or "", title)).fetchone())


def next_school_days(start: date, count: int) -> list:
    days, day = [], start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    return days


@app.post("/parent/school/newsletter/{newsletter_id}/save", dependencies=[Depends(parent_post)])
async def save_newsletter(request: Request, newsletter_id: int):
    form = await request.form()
    with database() as c:
        row = c.execute("select * from newsletters where id=? and status='review'", (newsletter_id,)).fetchone()
        if not row:
            raise HTTPException(404, "That newsletter was already saved or dismissed")
        found = json.loads(row["extracted"] or "{}")
        now = datetime.now().isoformat(timespec="seconds")
        added = {"his": 0, "mine": 0, "todos": 0, "repeats": 0}
        for i, e in enumerate(found.get("events") or []):
            use = form.get(f"event{i}")
            if use not in ("both", "mine"):
                continue
            if already_saved(c, e["kind"], e["date"], e.get("end_date", ""), e["title"]):
                added["repeats"] += 1  # the same date from an earlier newsletter
                continue
            child_text = clean(str(form.get(f"event{i}_text", e["child_text"])), 160) or e["title"]
            cur = c.execute("insert into school_items(newsletter_id, kind, day, end_day, time_text, title, details, "
                            "for_child, for_parent, child_text, emoji, remind, created_at) "
                            "values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (newsletter_id, e["kind"], e["date"], e.get("end_date", ""), e.get("time", ""),
                             e["title"], e.get("details", ""), int(use == "both"), 1,
                             child_text if use == "both" else "", e.get("emoji", ""),
                             int(bool(form.get(f"event{i}_remind"))), now))
            hub_queue_item(c, cur.lastrowid)  # Family Hub keeps the school dates: it goes there at the next sync
            added["his" if use == "both" else "mine"] += 1
        for i, todo in enumerate(found.get("todos") or []):
            if form.get(f"todo{i}"):
                if already_saved(c, "todo", todo.get("due_date", ""), "", todo["title"]):
                    added["repeats"] += 1
                    continue
                c.execute("insert into school_items(newsletter_id, kind, day, title, details, for_child, for_parent, "
                          "remind, created_at) values(?,?,?,?,?,0,1,?,?)",
                          (newsletter_id, "todo", todo.get("due_date", ""), todo["title"], todo.get("details", ""),
                           int(bool(todo.get("due_date"))), now))
                added["todos"] += 1
        topics = [x for i, x in enumerate(found.get("topics") or []) if form.get(f"topic{i}")]
        claude_ok = bool(anthropic_key()) and not cap_reached(c)
        spelling = found.get("spelling_words") or []
        if spelling and form.get("spelling"):
            tag = f"list-{now}-{secrets.token_hex(3)}"
            if form.get("retire_old"):
                retire_old_lists(c, tag)
            have = {json.loads(r["payload"]).get("word") for r in c.execute(
                "select payload from questions where subject='spelling' and status='approved'")}
            for word in (w for w in spelling if w not in have):
                add_question(c, "spelling", {"qtype": "letters", "prompt": LISTEN_PROMPT, "answer": word},
                             "approved", source="newsletter", list_tag=tag)
            reopen_mission(c, "spelling")
        vocab = found.get("vocabulary") or []
        if vocab and form.get("vocabulary"):
            free = [d for d in next_school_days(date.fromisoformat(today()) + timedelta(days=1), 30)
                    if not c.execute("select 1 from word_queue where day=?", (d,)).fetchone()]
            for day, v in zip(free, vocab):
                c.execute("insert into word_queue(day, word, meaning, sentence, newsletter_id) values(?,?,?,?,?)",
                          (day, v["word"], v["meaning"], v["sentence"], newsletter_id))
        c.execute("update newsletters set status='saved', saved_at=? where id=?", (now, newsletter_id))
        log(c, f"Newsletter saved: {added['his']} dates on his calendar, {added['mine']} on yours, "
               f"{added['todos']} to-dos")
    try:
        count = max(3, min(int(form.get("count") or 5), 8))
    except ValueError:
        count = 5
    if topics and claude_ok:
        threading.Thread(target=draft_topic_questions, args=(topics, count), daemon=True).start()
    parts = [f"{added['his']} date{'s' if added['his'] != 1 else ''} on his calendar",
             f"{added['mine'] + added['his']} on yours", f"{added['todos']} to-do{'s' if added['todos'] != 1 else ''}"]
    if added["repeats"]:
        parts.append(f"{added['repeats']} already saved from an earlier newsletter (skipped)")
    if topics and not claude_ok:  # a problem: its own red message, which stays until it's closed
        request.session["flash_error"] = ("Practice questions weren't drafted: add your Claude key or raise this "
                                          "month's cap under Claude key & spending.")
    elif topics:
        parts.append("Claude is drafting questions for " + ", ".join(x["subject"] for x in topics)
                     + " (they appear in Review in a minute or two)")
    request.session["flash"] = "Saved: " + "; ".join(parts) + "."
    return back("school")


@app.post("/parent/school/newsletter/{newsletter_id}/dismiss", dependencies=[Depends(parent_post)])
def dismiss_newsletter(request: Request, newsletter_id: int):
    with database() as c:
        c.execute("update newsletters set status='dismissed' where id=? and status='review'", (newsletter_id,))
    return back("school", request=request, flash="Newsletter dismissed. Nothing from it was saved.")


@app.post("/parent/school/items", dependencies=[Depends(parent_post)])
def add_school_item(day: str = Form(...), title: str = Form(...), kind: str = Form("event"),
                    for_child: str = Form(""), child_text: str = Form(""), remind: str = Form(""),
                    emoji: str = Form("")):
    title = clean(title, 120)
    when = school.checked_date(day, date.fromisoformat(today()), back=0, ahead=400)
    if kind == "todo" and not day.strip():
        when = ""
    elif not when:
        raise HTTPException(400, "Choose a date from today on")
    if not title:
        raise HTTPException(400, "Write what it is")
    with database() as c:
        cur = c.execute("insert into school_items(kind, day, title, for_child, for_parent, child_text, emoji, remind, "
                        "created_at) values(?,?,?,?,1,?,?,?,?)",
                        ("todo" if kind == "todo" else "event", when, title, int(bool(for_child) and kind != "todo"),
                         clean(child_text, 160) if for_child else "", clean(emoji, 8),
                         int(bool(remind) and bool(when)), datetime.now().isoformat(timespec="seconds")))
        hub_queue_item(c, cur.lastrowid)  # a date (not a to-do) goes to Family Hub when it keeps the school dates
    return back("school")


@app.post("/parent/school/items/{item_id}/{action}", dependencies=[Depends(parent_post)])
def school_item_action(request: Request, item_id: int, action: str):
    if action not in ("done", "undo", "delete"):
        raise HTTPException(404)
    with database() as c:
        if action == "delete":
            row = c.execute("select * from school_items where id=?", (item_id,)).fetchone()
            problem = hub_remove_item(c, row) if row else ""
            if problem:
                request.session["flash_error"] = problem
        else:
            c.execute("update school_items set done_at=? where id=?",
                      (datetime.now().isoformat(timespec="seconds") if action == "done" else None, item_id))
    return back("school")


def item_view(row, now: date) -> dict:
    item = dict(row)
    item["overdue"] = bool(item["day"]) and item["day"] < now.isoformat() and item.get("kind") == "todo" \
        and not item.get("done_at")
    if item["day"]:
        item["when"] = school.when_words(item["day"], now) if item["day"] >= now.isoformat() else \
            ("Overdue" if item["overdue"] else "ongoing")
        item["date_label"] = date.fromisoformat(item["day"]).strftime("%a %b %-d")
        if item.get("end_day"):
            item["date_label"] += " – " + date.fromisoformat(item["end_day"]).strftime("%a %b %-d")
    return item


def school_view(c) -> dict:
    """The parent's School tab: newsletters to review, what's coming up, to-dos and this week in class. With Family
    Hub keeping the school dates, "Coming up" is the hub's calendar for him and the family, plus our own dates."""
    now = date.fromisoformat(today())
    mode = hub_calendar_mode(c)
    adults = hub_adults(c) if mode["school"] else []
    reviews = []
    for r in c.execute("select * from newsletters where status='review' order by id"):
        found = json.loads(r["extracted"] or "{}")
        for e in found.get("events") or []:
            e["saved"] = already_saved(c, e["kind"], e["date"], e.get("end_date", ""), e["title"])
            # on the hub already (from the hub's own newsletter reading, or ours sent earlier): say so, saved or not
            e["on_hub"] = bool(mode["school"]) and \
                bool(hub_already_has(c, e["title"], e["date"], [mode["person"], *adults]))
            e["date_label"] = item_view({"day": e["date"], "end_day": e.get("end_date", ""), "kind": e["kind"],
                                         "done_at": None}, now).get("date_label", e["date"])
        for todo in found.get("todos") or []:
            todo["saved"] = already_saved(c, "todo", todo.get("due_date", ""), "", todo["title"])
        reviews.append({**dict(r), "found": found})
    if mode["school"]:
        upcoming = [item_view(e, now) for e in
                    school_dates(c, now, now + timedelta(days=366), child=False, each_repeat=False)[:60]]
    else:
        upcoming = [item_view(r, now) for r in c.execute(
            "select * from school_items where kind != 'todo' and (day >= ? or end_day >= ?) "
            "and coalesce(hub_state, '') != 'delete-pending' order by day, id limit 60",  # removed, still to come off
            (now.isoformat(), now.isoformat()))]
    todos = [item_view(r, now) for r in c.execute(
        "select * from school_items where kind='todo' and (done_at is null or done_at >= ?) "
        "order by done_at is not null, day = '', day, id", ((now - timedelta(days=3)).isoformat(),))]
    latest = c.execute("select * from newsletters where status='saved' order by id desc limit 1").fetchone()
    last_read = c.execute("select max(created_at) from newsletters").fetchone()[0]
    # the week the newest newsletter read is for (not a dismissed one), for the School page's top bar
    week = c.execute("select week_of from newsletters where status != 'dismissed' and coalesce(week_of, '') != '' "
                     "order by created_at desc, id desc limit 1").fetchone()
    try:
        last_read = f"{datetime.fromisoformat(last_read):%a %b} {datetime.fromisoformat(last_read).day}"
    except (TypeError, ValueError):
        last_read = ""
    # Today's "Coming up at school": dates and open to-dos in one list by day (a range under way counts as today)
    soon = sorted([{**e, "is_todo": False} for e in upcoming] +
                  [{**t, "is_todo": True} for t in todos if t["day"] and not t["done_at"]],
                  key=lambda item: (max(item["day"], now.isoformat()) if not item["is_todo"] else item["day"],
                                    item["is_todo"]))[:5]
    return {"reviews": reviews, "upcoming": upcoming, "todos": todos, "subjects": KINDS, "soon": soon,
            "upcoming_count": len(upcoming),  # the chip counts the list as shown: his, the family's and ours
            "reminders_on": reminders_ready(c), "last_read": last_read,
            "week_of": nice_date(week["week_of"]) if week else "",
            "his_preview": child_coming_up(c),  # the School page's "His calendar": what his screen shows
            "hub_on": mode["school"],  # Family Hub keeps the school dates
            # "only you" dates go to the hub's adults; with none listed there, to the whole family
            "hub_no_adults": mode["school"] and hub_people_loaded(c) and not adults,
            "latest": {**dict(latest), "found": json.loads(latest["extracted"] or "{}")} if latest else None}


def child_coming_up(c, days: int = 14, limit: int = 5) -> list:
    """The dates on his calendar in the next two weeks, for the 'Coming up' card on his screen."""
    now = date.fromisoformat(today())
    mode = hub_calendar_mode(c)
    if mode["school"] or mode["events"]:  # from Family Hub's calendar (title, time and place only)
        # a weekly event once, at its next day, so one practice can't fill the card
        rows = school_dates(c, now, now + timedelta(days=days), child=True, each_repeat=False)[:limit]
    else:
        rows = c.execute("""select * from school_items where for_child=1 and kind != 'todo'
                        and coalesce(hub_state, '') != 'delete-pending'
                        and (day >= ? or end_day >= ?) and day <= ? order by day, id limit ?""",
                         (now.isoformat(), now.isoformat(), (now + timedelta(days=days)).isoformat(), limit))
    out = []
    for r in rows:
        item = item_view(r, now)
        if item["day"] < now.isoformat():
            item["when"] = "Now"  # a range that has started (winter break)
        out.append(item)
    return out


def child_calendar(c, month: str = "") -> dict:
    """A month grid of the dates on his calendar (Monday first)."""
    now = date.fromisoformat(today())
    try:
        first = date.fromisoformat((month or now.isoformat())[:7] + "-01")
        if abs(first.year - now.year) > 5:
            raise ValueError
    except ValueError:
        first = now.replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    grid_start = first - timedelta(days=first.weekday())
    last = following - timedelta(days=1)
    grid_end = last + timedelta(days=6 - last.weekday())
    items = {}
    mode = hub_calendar_mode(c)
    if mode["school"] or mode["events"]:  # from Family Hub's calendar (title, time and place only)
        rows = school_dates(c, grid_start, grid_end, child=True)
    else:
        rows = c.execute("""select * from school_items where for_child=1 and kind != 'todo'
                            and coalesce(hub_state, '') != 'delete-pending'
                            and day <= ? and (day >= ? or end_day >= ?) order by day, id""",
                         (grid_end.isoformat(), grid_start.isoformat(), grid_start.isoformat()))
    for r in rows:
        start = date.fromisoformat(r["day"])
        end = date.fromisoformat(r["end_day"]) if r["end_day"] else start
        day = max(start, grid_start)
        while day <= min(end, grid_end):
            item = {"emoji": r["emoji"], "text": r["child_text"] or r["title"]}
            if isinstance(r, dict) and r.get("at"):
                item["at"] = r["at"]
            items.setdefault(day.isoformat(), []).append(item)
            day += timedelta(days=1)
    weeks, day = [], first - timedelta(days=first.weekday())
    while day < following or day.weekday() != 0:
        if day.weekday() == 0:
            weeks.append([])
        weeks[-1].append({"day": day.day, "iso": day.isoformat(), "in_month": day.month == first.month,
                          "today": day == now, "items": items.get(day.isoformat(), [])})
        day += timedelta(days=1)
    previous = (first - timedelta(days=1)).replace(day=1)
    return {"title": first.strftime("%B %Y"), "weeks": weeks, "prev": previous.isoformat()[:7],
            "next": following.isoformat()[:7]}


def todays_school(c) -> list:
    """His calendar's items for today (shown on his morning checklist)."""
    now = today()
    mode = hub_calendar_mode(c)
    if mode["school"] or mode["events"]:  # from Family Hub's calendar (title, time and place only)
        return [{"emoji": e["emoji"], "child_text": e["child_text"], "title": e["title"], "at": e["at"]}
                for e in school_dates(c, date.fromisoformat(now), date.fromisoformat(now), child=True)]
    return [dict(r) for r in c.execute(
        "select emoji, child_text, title from school_items where for_child=1 and kind != 'todo' "
        "and coalesce(hub_state, '') != 'delete-pending' "
        "and (day = ? or (day <= ? and end_day >= ?)) order by id", (now, now, now))]


def reminders_ready(c) -> bool:
    """Phone alerts are set up and School reminders are ticked, so a reminder would really go out."""
    s = alert_settings(c)
    return s["enabled"] and alerts_ready(s) and "school" in s["kinds"]


def school_reminders(c, moment: datetime = None) -> int:
    """From 6 pm, one phone alert listing tomorrow's dates and to-dos marked 'remind me'; before 9 am, a catch-up
    for today's when last evening's didn't go out (the Pi was off). Only marked sent when it really goes out.
    Returns how many."""
    moment = moment or datetime.fromtimestamp(now_ts())
    if moment.hour >= SCHOOL_REMIND_HOUR:
        day, title = (date.fromisoformat(today()) + timedelta(days=1)).isoformat(), "Tomorrow at school"
    elif moment.hour < 9:
        day, title = today(), "Today at school"
    else:
        return 0
    if not reminders_ready(c):
        return 0  # left unmarked, so turning reminders on still covers them
    rows = c.execute("select * from school_items where remind=1 and reminded_at is null and done_at is null "
                     "and day=? and coalesce(hub_state, '') != 'delete-pending'", (day,)).fetchall()  # removed
    if not rows:
        return 0
    lines = [("To do: " if r["kind"] == "todo" else "") + r["title"] + (f" ({r['time_text']})" if r["time_text"] else "")
             for r in rows]
    alert(c, "school", title, "; ".join(lines))
    c.execute(f"update school_items set reminded_at=? where id in ({','.join('?' * len(rows))})",
              (datetime.now().isoformat(timespec="seconds"), *[r["id"] for r in rows]))
    return len(rows)


def school_reminder_loop() -> None:
    while True:
        try:
            with database() as c:
                school_reminders(c)
        except Exception:  # noqa: BLE001 - try again later
            pass
        time.sleep(300)


@app.on_event("startup")
def start_school_reminders() -> None:
    threading.Thread(target=school_reminder_loop, daemon=True, name="school-reminders").start()


# --------------------------------------------------------------------------
# Family Hub (hub_link.py): the family's central scheduler. Off unless HUB_URL and HUB_KEY are in .env; then Lesson
# Gate reports his day to the hub (the wall shows it), follows its no-screen days and keeps a copy of its events.
# Without them, or with a switch off here, Lesson Gate works exactly as it does on its own. The key is only ever
# sent to the hub in a header: never shown, logged or put in a link.
# --------------------------------------------------------------------------
HUB_EVERY = 300       # seconds between syncs
HUB_MAX_PAGES = 20    # pages of the changes feed in one sync (500 events each); the rest come next time
HUB_REF = "lg-school-"  # our school dates on the hub: lg-school-<school_items id>
HUB_TURNED_DOWN = (400, 404, 409, 413, 422)  # the hub answered "no" to a date: it waits, with why, for Retry
HUB_WAIT_PEOPLE = "waiting for Family Hub's people list"  # an "only you" date, until the hub says who the adults are
HUB_BUSY = "A sync is already running; try again in a minute."
HUB_KICK_DELAY = 5    # after a change, wait this long, so a burst of changes makes one sync
HUB_SWITCHES = {      # setting: (label, what it does); all start on
    "hub_report": ("Show his Family Hub status on the wall",
                   "Every few minutes, and soon after a change, the hub gets his missions done, reward time left, "
                   "stars and streak."),
    "hub_screen_rules": ("Follow no-screen days",
                         "On a day the hub marks “No screen-time rewards”, his rewards stay closed. Missions "
                         "and practice still work, and Unlock for today on Today still opens them."),
    "hub_school": ("Family Hub keeps the school dates",
                   "School dates you save here go to the hub, and his calendars show the hub's dates."),
    "hub_show_events": ("Show his hub events on his screen",
                        "His Coming up card and calendar show his events and the family's from the hub (never their "
                        "notes)."),
}
_hub_kick = threading.Event()
_hub_lock = threading.Lock()


def hub_key_file() -> Path:
    """The Family Hub key saved on the Family Hub page: a file only the app's user can read, like the Claude key
    (never in the settings table, so never in a database backup or a page)."""
    return data_dir() / "hub_api_key"


def hub_saved_key() -> str:
    try:
        return hub_key_file().read_text().strip()
    except OSError:
        return ""


def hub_config(c) -> dict:
    """Family Hub settings: the address and key saved on the Family Hub page, else HUB_URL and HUB_KEY in .env, and
    who he is there (chosen on the Family Hub page, else HUB_PERSON). 'configured' needs a usable address and a key;
    'problem' says what is wrong."""
    saved_url, saved_key = get_setting(c, "hub_url", "").strip(), hub_saved_key()
    raw = saved_url or os.getenv("HUB_URL", "").strip()
    key = saved_key or os.getenv("HUB_KEY", "").strip()
    url = problem = ""
    if raw:
        try:
            url = hub_link.base_url(raw)
        except hub_link.HubError as exc:
            problem = str(exc)
    env_person = os.getenv("HUB_PERSON", "").strip().lower()
    if env_person and not hub_link.valid_person(env_person):
        problem = problem or "HUB_PERSON should be his name on the hub as it appears in links, like tyler."
        env_person = ""
    chosen = get_setting(c, "hub_person", "")
    person = chosen if hub_link.valid_person(chosen) else env_person
    return {"url": url, "key": key, "person": person, "env_person": env_person, "problem": problem,
            "url_set": bool(raw), "key_set": bool(key), "configured": bool(url and key),
            "url_from": "page" if saved_url else (".env" if raw else ""),
            "key_from": "page" if saved_key else (".env" if key else "")}


def hub_switch(c, name: str) -> bool:
    """A Family Hub switch is on, and the hub is set up (with it not set up, nothing changes)."""
    return get_setting(c, name, "1") == "1" and hub_config(c)["configured"]


def hub_no_screens(c) -> str:
    """Today's no-screen rule from Family Hub, as the reasons to show ("Soccer tournament"), or "" for none.
    Only the hub's last answer about today, for him, counts: one from yesterday, or no answer (the hub is down),
    never closes his rewards."""
    if not hub_switch(c, "hub_screen_rules"):
        return ""
    rule, cfg = hub_cached_rule(c), hub_config(c)
    if not rule or (rule["date"], rule["person"], rule.get("hub")) != (today(), cfg["person"], cfg["url"]) \
            or not rule["no_rewards"]:
        return ""
    return ", ".join(rule["reasons"]) or "a family event"


def hub_cached_rule(c):
    try:
        rule = json.loads(get_setting(c, "hub_rules", "") or "null")
    except ValueError:
        return None
    if not isinstance(rule, dict) or not all(k in rule for k in ("date", "person", "no_rewards", "reasons")):
        return None
    return rule


def hub_people_loaded(c) -> bool:
    """This hub's list of people has come in at least once (it may be empty). Until then, nobody knows who its
    adults are."""
    return get_setting(c, "hub_people_hub", "") == hub_config(c)["url"] != ""


def hub_people(c) -> list:
    """The hub's people, as the last sync saw them ([{slug, name, role}]); [] before this hub's list came in."""
    if not hub_people_loaded(c):
        return []
    try:
        people = json.loads(get_setting(c, "hub_people", "") or "[]")
    except ValueError:
        return []
    return [p for p in people if isinstance(p, dict) and hub_link.valid_person(p.get("slug"))] \
        if isinstance(people, list) else []


def hub_reset(c) -> None:
    """He is someone else on the hub now, or it's another hub: forget what the old one said."""
    for key in ("hub_rules", "hub_cursor", "hub_skipped"):
        c.execute("delete from settings where key=?", (key,))
    c.execute("delete from hub_events")


def hub_call(c, cfg: dict, method: str, path: str, **kwargs):
    c.commit()  # never hold the database while waiting for the network (his screen writes to it)
    return hub_link.call(cfg["url"], cfg["key"], method, path, **kwargs)


def hub_need_person(cfg: dict) -> str:
    if not cfg["person"]:
        raise hub_link.HubError("Choose who he is on Family Hub (on the Family Hub page).")
    return cfg["person"]


def hub_status_body(c, now: datetime) -> dict:
    """What the wall shows for him: scalars only (the hub keeps up to 20 of them)."""
    state = gate(c)
    remaining = remaining_seconds(c)
    progress = progress_summary(c)
    return {
        "missions_done": sum(1 for m in state["missions"] if m["status"] == "complete"),
        "missions_total": len(state["missions"]), "complete": state["complete"],
        # rewards open now: unlocked, and time left to use (all used up, they're closed like any other way)
        "grounded": state["locked"], "unlocked": state["unlocked"] and (remaining is None or remaining > 0),
        "night": state["night"],
        "rewards_open": state["unlocked"] and (remaining is None or remaining > 0),  # the first hub link's name
        "reward_minutes_left": None if remaining is None else int((remaining + 59) // 60),
        "stars": progress["available"], "streak": progress["streak"], "updated": now.strftime("%H:%M"),
    }


def hub_step_people(c, cfg: dict, now: datetime) -> str:
    set_setting(c, "hub_people", json.dumps(hub_link.clean_people(hub_call(c, cfg, "GET", "/api/people"))))
    set_setting(c, "hub_people_hub", cfg["url"])  # which hub the list is from (another hub's people aren't these)
    return "people"


def hub_step_rules(c, cfg: dict, now: datetime) -> str:
    if get_setting(c, "hub_screen_rules", "1") != "1":
        return ""
    person, day = hub_need_person(cfg), today()
    rule = hub_link.clean_screen_rules(
        hub_call(c, cfg, "GET", "/api/screen-rules", query={"person": person, "date": day}), day)
    set_setting(c, "hub_rules", json.dumps({**rule, "person": person, "hub": cfg["url"]}))
    return "rules"


def hub_status_cleared(now: datetime) -> dict:
    """What the wall shows for someone he no longer is: nothing (no missions, no badge)."""
    return {"missions_done": 0, "missions_total": 0, "complete": False, "grounded": False, "unlocked": False,
            "night": False, "reward_minutes_left": None, "stars": 0, "streak": 0, "updated": now.strftime("%H:%M")}


def hub_step_old_status(c, cfg: dict, now: datetime) -> str:
    """He was someone else on this hub before (hub_status_clear: "<hub> <slug>"): blank that person's status, so
    their wall column doesn't keep his missions for the rest of the day. The hub has no delete, so this is it."""
    old = get_setting(c, "hub_status_clear", "")
    url, _, slug = old.partition(" ")
    if not old:
        return ""
    if url == cfg["url"] and slug != cfg["person"] and hub_link.valid_person(slug):
        try:
            hub_call(c, cfg, "POST", "/api/status/" + slug, body=hub_status_cleared(now))
        except hub_link.HubError as exc:
            if exc.status < 400 or exc.status >= 500 or exc.status in (401, 403):
                raise  # try again next time; a 4xx for that person means there's nothing to blank
    c.execute("delete from settings where key='hub_status_clear'")
    return ""  # housekeeping: not one of the steps the parent sees


def hub_step_status(c, cfg: dict, now: datetime) -> str:
    if get_setting(c, "hub_report", "1") != "1":
        return ""
    person = hub_need_person(cfg)
    hub_call(c, cfg, "POST", "/api/status/" + person, body=hub_status_body(c, now))
    return "status"


def hub_step_events(c, cfg: dict, now: datetime) -> str:
    """Bring the copy of the hub's calendar (hub_events) up to date from its changes feed, a page at a time from the
    saved cursor. Deleted and unconfirmed events are kept, but never shown. Skipped while nothing here shows them."""
    if get_setting(c, "hub_school", "1") != "1" and get_setting(c, "hub_show_events", "1") != "1":
        return ""
    cursor = get_setting(c, "hub_cursor", "")
    skipped = 0
    for _page in range(HUB_MAX_PAGES):
        cursor, more, events, bad = hub_link.clean_changes_counted(
            hub_call(c, cfg, "GET", "/api/changes", query={"since": cursor} if cursor else None), cursor)
        skipped += bad
        for event in events:
            try:
                hub_cache_event(c, event)
            except (OverflowError, ValueError, TypeError, sqlite3.Error):  # never let one event hold the cursor
                skipped += 1
                continue
            hub_removed_there(c, event)
        if skipped:  # said on the Family Hub page, so a parent knows something from the hub isn't showing. Saved with
            # each page's cursor: once the cursor is past them, a later page failing mustn't lose the count
            set_setting(c, "hub_skipped", str(int(get_setting(c, "hub_skipped", "0") or 0) + skipped))
            skipped = 0
        set_setting(c, "hub_cursor", cursor)
        if not more:
            break
    return "events"


def hub_removed_there(c, e: dict) -> None:
    """One of our school dates was removed on Family Hub: the hub decides, so it goes here too. Otherwise sending
    the dates again (another person, the switch back on) would put back a date the parent took off the hub."""
    source = get_setting(c, "hub_source", "")
    if not e["deleted_at"] or not source or e["source"] != source or not e["source_ref"].startswith(HUB_REF):
        return
    # only a date that is on the hub as that event: a 'pending' one may be a new date that got a removed date's
    # number again, about to be sent (which puts the event back)
    row = c.execute("select * from school_items where hub_ref=? and kind != 'todo' "
                    "and hub_state in ('synced', 'delete-pending')", (e["source_ref"],)).fetchone()
    if row:
        c.execute("delete from school_items where id=?", (row["id"],))
        if row["hub_state"] != "delete-pending":  # removed here first: the parent knows already
            log(c, f"Family Hub: {row['title']} was removed there, so it's gone here too")


def hub_step_school(c, cfg: dict, now: datetime) -> str:
    """School dates waiting to reach the hub go now (PUT by their ref), and removed ones come off it. A date the hub
    turns down waits on the Family Hub page with the reason (Retry sends it again); not reaching the hub stops here,
    and everything waiting is tried again next time."""
    school_on = get_setting(c, "hub_school", "1") == "1"
    if school_on:
        hub_queue_existing(c, cfg)
    rows = c.execute("select * from school_items where hub_state in ('pending', 'delete-pending') "
                     "and kind != 'todo' order by id").fetchall()
    rows = [r for r in rows if r["hub_state"] == "delete-pending" or school_on]
    if not rows:
        return ""
    first_problem = None
    for row in rows:
        try:
            if row["hub_state"] == "delete-pending":
                hub_call(c, cfg, "DELETE", hub_ref_path(row))
                hub_forget(c, row)
            else:
                hub_push(c, cfg, row)
        except hub_link.HubError as exc:
            if exc.unreachable:
                raise  # no hub to talk to: everything waiting is tried again next time
            # this one stays waiting, with why (tried again next time); the others still go
            c.execute("update school_items set hub_error=? where id=? and hub_state in ('pending', 'delete-pending')",
                      (str(exc), row["id"]))
            first_problem = first_problem or exc
    if first_problem:
        raise first_problem
    return "school"


# One sync, in this order: the people (for the dropdown and the adults), today's screen rule, the hub's calendar,
# then school dates waiting to go (after the calendar, so a date the hub already has is seen and skipped), and last
# his status (which says whether his rewards are open, so it goes after the rule). Each step is on its own: one
# failing doesn't stop the others.
HUB_STEPS = [("people", hub_step_people), ("rules", hub_step_rules), ("events", hub_step_events),
             ("school", hub_step_school), ("status", hub_step_status), ("old status", hub_step_old_status)]


# --------------------------------------------------------------------------
# Family Hub keeps the school dates (hub_school). Each dated school item goes to the hub as its own ref,
# lg-school-<id>, so sending it again updates it rather than adding a second one. The local row stays as Lesson
# Gate's record of what it sent (and keeps "remind me" working). To-dos stay here: the hub has no to-dos.
# --------------------------------------------------------------------------
def hub_cache_event(c, e: dict) -> None:
    c.execute("insert or replace into hub_events(id, uid, title, location, notes, start, end, all_day, repeat_days, "
              "repeat_until, status, source, source_ref, people, no_screens, updated_at, deleted_at) "
              "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (e["id"], e["uid"], e["title"], e["location"], e["notes"], e["start"], e["end"], int(e["all_day"]),
               e["repeat_days"], e["repeat_until"], e["status"], e["source"], e["source_ref"],
               json.dumps(e["people"]), int(e["no_screens"]), e["updated_at"], e["deleted_at"]))


def hub_cached_events(c) -> list:
    """The hub's confirmed, not deleted events, from the copy the last sync kept."""
    out = []
    for r in c.execute("select * from hub_events where deleted_at is null and status='confirmed' order by start, id"):
        e = dict(r)
        try:
            people = json.loads(e["people"] or "[]")
        except ValueError:
            people = []
        e["people"] = [p for p in people if hub_link.valid_person(p)] if isinstance(people, list) else []
        e["source_ref"], e["source"] = e["source_ref"] or "", e["source"] or ""
        out.append(e)
    return out


def hub_ref_path(row) -> str:
    return "/api/events/ref/" + urllib.parse.quote(row["hub_ref"] or f"{HUB_REF}{row['id']}", safe="")


def hub_adults(c) -> list:
    return [p["slug"] for p in hub_people(c) if p.get("role") == "adult"]


def hub_targets(c, cfg: dict, row) -> list:
    """Who a school date is for on the hub: him ("his calendar"), or the adults ("only you"; with none listed on
    the hub, the whole family, which is [])."""
    return [hub_need_person(cfg)] if row["for_child"] else hub_adults(c)


def hub_already_has(c, title: str, day: str, people: list, skip_ref: str = ""):
    """The hub's event that is the same as this date (same day, same title as the hub compares them) for one of
    these people or the whole family, or None. Stops a second Pajama Day when the hub read the newsletter too."""
    try:
        when = date.fromisoformat(day)
    except (TypeError, ValueError):
        return None
    key = hub_link.same_event(title, day)
    for e in hub_cached_events(c):
        if skip_ref and e["source_ref"] == skip_ref or (e["people"] and not set(e["people"]) & set(people)):
            continue
        if any(hub_link.same_event(e["title"], start) == key for start, _end in hub_link.expand(e, when, when)):
            return e
    return None


def hub_push(c, cfg: dict, row) -> None:
    row = c.execute("select * from school_items where id=? and hub_state='pending'", (row["id"],)).fetchone()
    if not row:
        return  # removed (or sent) since this sync started
    ref = row["hub_ref"] or f"{HUB_REF}{row['id']}"
    if not row["for_child"] and not hub_people_loaded(c):  # who the adults are isn't known yet: never guess
        c.execute("update school_items set hub_ref=?, hub_error=? where id=? and hub_state='pending'",
                  (ref, HUB_WAIT_PEOPLE, row["id"]))
        return
    people = hub_targets(c, cfg, row)
    twin = hub_already_has(c, row["title"], row["day"], people, skip_ref=ref)
    if twin:  # already on the hub: link to it instead of adding it again
        c.execute("update school_items set hub_ref=?, hub_state='duplicate', hub_dup_id=?, hub_error='' "
                  "where id=? and hub_state='pending'", (ref, twin["id"], row["id"]))
        return
    body = {"title": f"{row['emoji'] or ''} {row['title']}".strip()[:120], "date": row["day"], "people": people,
            "notes": " · ".join(x for x in (row["time_text"], row["details"]) if x)[:4000]}
    if row["end_day"] and row["end_day"] > row["day"]:
        body["end_date"] = row["end_day"]
    try:
        answer = hub_call(c, cfg, "PUT", hub_ref_path(row), body=body)
    except hub_link.HubError as exc:
        if exc.status not in HUB_TURNED_DOWN:
            raise  # not reached, or the key: try again next time
        c.execute("update school_items set hub_ref=?, hub_state='error', hub_error=? "
                  "where id=? and hub_state='pending'", (ref, str(exc), row["id"]))
        return
    event = hub_link.clean_event(answer)
    if event:  # shows straight away, before the next changes feed
        hub_cache_event(c, event)
        if event["source"]:
            set_setting(c, "hub_source", event["source"])  # the key's name on the hub: how it marks our events
    # only if it's still waiting: removed meanwhile, it stays 'delete-pending' and comes off at the next sync
    c.execute("update school_items set hub_ref=?, hub_state='synced', hub_dup_id=null, hub_error='' "
              "where id=? and hub_state='pending'", (ref, row["id"]))


def hub_forget(c, row) -> None:
    """One of our dates is off the hub: remove it here, and from the copy of the hub's calendar."""
    c.execute("delete from school_items where id=?", (row["id"],))
    c.execute("update hub_events set deleted_at=? where source_ref=? and deleted_at is null",
              (datetime.now().isoformat(timespec="seconds"), row["hub_ref"] or f"{HUB_REF}{row['id']}"))


def hub_queue_existing(c, cfg: dict) -> None:
    """Once per hub and person: the dates already here (from today on) join the queue, so a newly connected hub
    has them too. Sending one again only updates it there."""
    identity = f"{cfg['url']} {cfg['person']}"
    before = get_setting(c, "hub_school_for", "")
    day = today()
    if before == identity:  # same hub: only dates saved while it wasn't set up (never sent) still need to go
        c.execute("update school_items set hub_ref='" + HUB_REF + "' || id, hub_state='pending', hub_error='', "
                  "hub_dup_id=null where kind != 'todo' and coalesce(day, '') != '' and coalesce(hub_state, '') = '' "
                  "and (day >= ? or end_day >= ?)", (day, day))
        return
    if before and before.split(" ")[0] != cfg["url"]:  # removals still waiting were for the old hub
        c.execute("delete from school_items where hub_state='delete-pending'")
    day = today()
    c.execute("update school_items set hub_ref='" + HUB_REF + "' || id, hub_state='pending', hub_error='', "
              "hub_dup_id=null where kind != 'todo' and coalesce(day, '') != '' and hub_state != 'delete-pending' "
              "and (day >= ? or end_day >= ?)", (day, day))
    set_setting(c, "hub_school_for", identity)


def hub_queue_item(c, item_id: int) -> None:
    """A new school date: it goes to the hub at the next sync (soon), when the hub keeps the school dates."""
    if hub_switch(c, "hub_school"):
        c.execute("update school_items set hub_ref=?, hub_state='pending', hub_error='' "
                  "where id=? and kind != 'todo' and coalesce(day, '') != ''", (f"{HUB_REF}{item_id}", item_id))


def hub_remove_item(c, row) -> str:
    """Remove one of our dates: off the hub first, then here. Returns a problem to show, or "". With the hub not
    reached it waits as 'delete-pending' (hidden everywhere) and goes at the next sync."""
    cfg = hub_config(c)
    if not row["hub_ref"] or row["hub_state"] in ("", "duplicate"):
        c.execute("delete from school_items where id=?", (row["id"],))  # never on the hub as ours
        return ""
    c.execute("update school_items set hub_state='delete-pending', hub_error='' where id=?", (row["id"],))
    if not cfg["configured"]:  # it was sent to the hub: it comes off there once the hub is set up again
        return ""
    if not _hub_lock.acquire(blocking=False):
        return ""  # a sync is running: it goes in a moment, with the next one (back() asks for it)
    try:
        hub_call(c, cfg, "DELETE", hub_ref_path(row))
        hub_forget(c, row)
    except hub_link.HubError as exc:
        c.execute("update school_items set hub_error=? where id=?", (str(exc), row["id"]))
        return "Removed here. Family Hub couldn't be reached, so it comes off there at the next sync."
    finally:
        _hub_lock.release()
    return ""


def hub_calendar_mode(c) -> dict:
    """Where the calendars read from: 'school' when the hub keeps the school dates, 'events' when his screen shows
    his hub events too. Both False when the hub isn't set up: then everything is local, exactly as before."""
    cfg = hub_config(c)
    on = cfg["configured"]
    return {"school": on and get_setting(c, "hub_school", "1") == "1",
            "events": on and get_setting(c, "hub_show_events", "1") == "1", "person": cfg["person"]}


def hub_time_words(start: str, end: str) -> str:
    """'3:30 pm', or '3:30 pm–5 pm' for a timed event; '' for an all-day one."""
    def words(hhmm: str) -> str:
        hour, minute = int(hhmm[:2]), hhmm[3:5]
        return f"{hour % 12 or 12}{'' if minute == '00' else ':' + minute} {'am' if hour < 12 else 'pm'}"
    if "T" not in start:
        return ""
    if "T" in (end or "") and end[:10] == start[:10] and end[11:16] > start[11:16]:
        return f"{words(start[11:16])}–{words(end[11:16])}"
    return words(start[11:16])


def hub_repeat_words(e: dict) -> str:
    if not e.get("repeat_days"):
        return ""
    names = {"MO": "Mon", "TU": "Tue", "WE": "Wed", "TH": "Thu", "FR": "Fri", "SA": "Sat", "SU": "Sun"}
    days = [names[d] for d in e["repeat_days"].split(",") if d in names]
    words = "every " + (", ".join(days[:-1]) + " and " + days[-1] if len(days) > 1 else days[0])
    return words + (f" until {date.fromisoformat(e['repeat_until']):%b} {date.fromisoformat(e['repeat_until']).day}"
                    if e.get("repeat_until") else "")


def school_dates(c, first: date, last: date, *, child: bool, each_repeat: bool = True) -> list:
    """The dates between first and last when Family Hub is set up, one per day they happen (each_repeat=False: a
    weekly event once, at its next day). Read from the copy of the hub's calendar, with our dates still waiting to
    reach it merged in (so nothing disappears between saving and the next sync).

    child=True is what his screen shows: his events and the family's, school dates only when they're on his
    calendar, and only the title, time and place (never notes). Otherwise it's the parent's School page: everything
    for him and the family, plus our own dates, with notes and where each came from."""
    mode = hub_calendar_mode(c)
    rows = [dict(r) for r in c.execute("select * from school_items where kind != 'todo' and coalesce(day, '') != '' "
                                       "order by day, id")]
    source = get_setting(c, "hub_source", "")
    by_ref = {r["hub_ref"]: r for r in rows if r["hub_ref"]}
    by_twin = {r["hub_dup_id"]: r for r in rows if r["hub_state"] == "duplicate" and r["hub_dup_id"]}
    if mode["school"]:  # a date still to send that the hub already has shows as the hub's, as it will after the sync
        adults = hub_adults(c)
        for r in rows:
            if r["hub_state"] in ("", "pending"):
                twin = hub_already_has(c, r["title"], r["day"], [mode["person"]] if r["for_child"] else adults,
                                       skip_ref=r["hub_ref"] or f"{HUB_REF}{r['id']}")
                if twin and twin["id"] not in by_twin:
                    by_twin[twin["id"]] = r
    covered, out = set(), []
    for e in hub_cached_events(c) if mode["school"] or mode["events"] else []:
        ours = by_ref.get(e["source_ref"]) if e["source_ref"].startswith(HUB_REF) and \
            (not source or e["source"] == source) else None
        twin = None if ours else by_twin.get(e["id"])
        row = ours or twin
        for_him = not e["people"] or mode["person"] in e["people"]
        if row:
            if not mode["school"] or row["hub_state"] == "delete-pending":
                continue  # the local row shows it as before (or it's being removed)
            covered.add(row["id"])
            if child and not (row["for_child"] or (twin and mode["events"] and for_him)):
                continue
        elif not for_him or not (mode["events"] if child else mode["school"]):
            continue
        times = list(hub_link.expand(e, first, last))
        for start, end in times if each_repeat else times[:1]:
            out.append(hub_date(e, start, end, row if ours else None, twin, child, for_him and mode["events"]))
    for r in rows:
        if r["id"] in covered or r["hub_state"] == "delete-pending" or (child and not r["for_child"]):
            continue
        if mode["school"] and r["hub_state"] in ("synced", "duplicate"):
            continue  # the hub has it (or had it, and it was removed there: the hub decides)
        end = r["end_day"] or r["day"]
        if r["day"] > last.isoformat() or end < first.isoformat():
            continue
        out.append(local_date(r, child, waiting=mode["school"] and r["hub_state"] in ("", "pending", "error")))
    out.sort(key=lambda x: (x["day"], x["sort"]))
    return out


def hub_date(e: dict, start: str, end: str, ours, twin, child: bool, his_screen: bool) -> dict:
    """One time an event from the hub happens. his_screen: a hub event his screen shows (his or the family's)."""
    row = ours or twin
    item = {"day": start[:10], "end_day": end[:10] if end[:10] > start[:10] else "", "sort": start,
            "kind": "event", "done_at": None, "at": hub_time_words(start, end), "where": e["location"],
            "emoji": row["emoji"] if row and child and row["for_child"] else "",
            "child_text": (row["child_text"] or row["title"]) if row and child and row["for_child"] else e["title"]}
    if child:  # his screen: the title, time and place, never the notes
        item["title"] = item["child_text"]
        return item
    item.update({
        "id": ours["id"] if ours else None, "title": e["title"], "details": e["notes"], "time_text": item["at"],
        # ours: on his screen only when we marked it so. A twin (our date the hub already had) or the hub's own
        # event: on his screen when the hub event is his or the family's, even if our copy said "only you".
        "for_child": bool(ours["for_child"]) if ours else bool(twin and twin["for_child"]) or his_screen,
        "remind": row["remind"] if row else 0,
        "hub": True, "family": not e["people"], "repeat": hub_repeat_words(e), "can_remove": bool(ours),
        "from": "the newsletter" if row and row["newsletter_id"] else "you" if ours else "Family Hub",
        "twin": bool(twin), "waiting": False,
        "child_text": (row["child_text"] or row["title"]) if row and row["for_child"] else e["title"]})
    return item


def local_date(r: dict, child: bool, waiting: bool = False) -> dict:
    item = {"day": r["day"], "end_day": r["end_day"] or "", "sort": r["day"], "kind": "event", "done_at": None,
            "emoji": r["emoji"], "child_text": r["child_text"] or r["title"], "at": "", "where": ""}
    if child:
        item["title"] = item["child_text"]
        return item
    item.update({"id": r["id"], "title": r["title"], "details": r["details"], "time_text": r["time_text"],
                 "for_child": bool(r["for_child"]), "child_text": r["child_text"], "remind": r["remind"],
                 "hub": False, "family": False, "repeat": "", "can_remove": True, "twin": False,
                 "from": "the newsletter" if r["newsletter_id"] else "you", "waiting": waiting,
                 "hub_error": r["hub_error"] if r["hub_state"] == "error" else "",
                 # why it hasn't reached the hub, in words on the page (a tooltip alone is easy to miss)
                 "hub_why": hub_why(r) if waiting and (r["hub_state"] == "error" or r["hub_error"]) else ""})
    return item


def hub_why(r) -> str:
    """Where a school date stands with the hub, in words: 'Family Hub didn't take it: Title is too long.'"""
    why = (r["hub_error"] or "").removeprefix("Family Hub said: ")
    if r["hub_state"] == "error":
        return "Family Hub didn't take it" + (f": {why}" if why else "")
    if r["hub_state"] == "delete-pending":
        return "Waiting to come off Family Hub" + (f": {why}" if why else "")
    if why.startswith("waiting for"):
        return why[0].upper() + why[1:]
    return "Waiting to send" + (f": {why}" if why else "")


def hub_waiting(c) -> list:
    """School dates still to reach the hub (or come off it), for the Family Hub page."""
    now = date.fromisoformat(today())
    out = []
    for r in c.execute("select * from school_items where hub_state in ('pending', 'error', 'delete-pending') "
                       "order by day, id"):
        item = item_view(r, now)
        item["state"] = hub_why(r)
        out.append(item)
    return out


def hub_sync(c, now: datetime = None, wait: float = None) -> dict:
    """Sync with Family Hub once. Returns {"ok", "done": [steps that worked], "errors": [messages]} and saves when it
    ran (hub_last_sync_at), when it last fully worked (hub_last_ok_at) and the first problem (hub_last_error: a
    message for the parent, never the key; hub_last_trouble: what kind, for the badge, see hub_trouble).
    wait: give up after this many seconds when another sync is running (then "busy" is True and nothing ran)."""
    now = now or datetime.fromtimestamp(now_ts())
    cfg = hub_config(c)
    if not cfg["configured"]:
        return {"ok": False, "done": [], "errors": [cfg["problem"] or "Family Hub isn't set up."]}
    if not _hub_lock.acquire(timeout=-1 if wait is None else wait):
        return {"ok": False, "done": [], "errors": [HUB_BUSY], "busy": True}
    try:
        return hub_sync_locked(c, cfg, now)
    finally:
        _hub_lock.release()


def hub_sync_locked(c, cfg: dict, now: datetime) -> dict:
    """hub_sync's work, with the sync lock held."""
    identity = f"{cfg['url']} {cfg['person']}"
    if get_setting(c, "hub_identity") != identity:
        hub_reset(c)
        set_setting(c, "hub_identity", identity)
    old = hub_cached_rule(c)
    if old and old["date"] != today():  # yesterday's answer means nothing today, hub reached or not
        c.execute("delete from settings where key='hub_rules'")
    done, errors, troubles = [], [], []
    for _name, step in HUB_STEPS:
        try:
            result = step(c, cfg, now)
            if result:
                done.append(result)
        except hub_link.HubError as exc:
            if str(exc) not in errors:  # the same problem from two steps: say it once
                errors.append(str(exc))
                troubles.append(hub_trouble(exc))
            if exc.unreachable:
                break  # no answer at all: don't wait for it again, step after step (the next sync tries)
        except Exception:  # noqa: BLE001 - a bug in one step mustn't stop the others (the tests see it)
            if debug_checks():
                raise
            errors.append("Something went wrong while syncing with Family Hub.")
            troubles.append("other")
    stamp = now.isoformat(timespec="seconds")
    set_setting(c, "hub_last_sync_at", stamp)
    set_setting(c, "hub_last_error", errors[0] if errors else "")
    set_setting(c, "hub_last_trouble", troubles[0] if troubles else "")
    if not errors:
        set_setting(c, "hub_last_ok_at", stamp)
    sync_url_policy(c)  # a no-screen day (or its end) reaches his browser now, not at the next page he opens
    c.commit()
    return {"ok": not errors, "done": done, "errors": errors}


def hub_trouble(exc: "hub_link.HubError") -> str:
    """What kind of problem, for the badge: 'reach' (no answer: down or a wrong address), 'key' (the hub answered,
    but turned the key down) or 'other' (it answered, but something else needs a look)."""
    if exc.status in (401, 403):
        return "key"
    return "reach" if exc.unreachable else "other"


HUB_TROUBLE_WORDS = {"reach": "Can't reach", "key": "Key not accepted", "other": "Needs attention"}


def hub_kick() -> None:
    """Something changed that the hub shows (his missions, his rewards, a parent's change): sync soon."""
    if hub_saved_key() or (os.getenv("HUB_URL", "").strip() and os.getenv("HUB_KEY", "").strip()):
        _hub_kick.set()  # (a key saved on the Family Hub page only exists once it's connected there)


def hub_sync_loop() -> None:
    _hub_kick.set()  # the first sync soon after starting
    while True:
        if _hub_kick.wait(HUB_EVERY):
            time.sleep(HUB_KICK_DELAY)  # let a burst of changes settle into one sync
        _hub_kick.clear()
        try:
            with database() as c:
                if hub_config(c)["configured"]:
                    hub_sync(c)
        except Exception:  # noqa: BLE001 - try again next time
            pass


@app.on_event("startup")
def start_hub_sync() -> None:
    threading.Thread(target=hub_sync_loop, daemon=True, name="family-hub").start()


def hub_counts(c) -> dict:
    """For the status strip: events in the copy of the hub's calendar, and school dates waiting to reach the hub."""
    events = c.execute("select count(*) from hub_events where deleted_at is null and status='confirmed'").fetchone()[0]
    waiting = c.execute("select count(*) from school_items "
                        "where hub_state in ('pending', 'error', 'delete-pending')").fetchone()[0]
    return {"events": events, "waiting": waiting}


def hub_summary(c) -> dict:
    """The Family Hub page. Never the key: only whether one is set."""
    cfg = hub_config(c)
    people = hub_people(c)
    names = {p["slug"]: p["name"] for p in people}
    error = get_setting(c, "hub_last_error", "")
    ok_at, sync_at = get_setting(c, "hub_last_ok_at", ""), get_setting(c, "hub_last_sync_at", "")
    if not cfg["configured"]:
        status = "off"
    elif error:
        status = "error"
    elif ok_at:
        status = "ok"
    else:
        status = "waiting"
    rule = hub_cached_rule(c)
    return {
        "configured": cfg["configured"], "status": status, "problem": cfg["problem"], "url": cfg["url"],
        "url_set": cfg["url_set"], "key_set": cfg["key_set"], "person": cfg["person"],
        "url_from": cfg["url_from"], "key_from": cfg["key_from"],
        "person_name": names.get(cfg["person"], cfg["person"]), "env_person": cfg["env_person"],
        "people": people, "person_known": not people or cfg["person"] in names,
        "error": error, "last_sync": hub_clock(sync_at), "last_ok": hub_clock(ok_at),
        "trouble": HUB_TROUBLE_WORDS.get(get_setting(c, "hub_last_trouble", ""), "Needs attention") if error else "",
        "trouble_kind": get_setting(c, "hub_last_trouble", "") or "other" if error else "",
        "rule": rule if rule and (rule["date"], rule["person"], rule.get("hub")) == (today(), cfg["person"], cfg["url"])
        else None,
        "no_screens": hub_no_screens(c), "rules_on": get_setting(c, "hub_screen_rules", "1") == "1",
        "switches": [{"key": key, "label": label, "hint": hint, "on": get_setting(c, key, "1") == "1"}
                     for key, (label, hint) in HUB_SWITCHES.items()],
        "school_on": get_setting(c, "hub_school", "1") == "1", "waiting_items": hub_waiting(c),
        "skipped": int(get_setting(c, "hub_skipped", "0") or 0),  # events from the hub that didn't check out
        **hub_counts(c),
    }


def hub_clock(stamp: str) -> str:
    """'14:05' today, 'Mon 14:05' on another day, '' for never."""
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return ""
    return f"{moment:%H:%M}" if moment.date().isoformat() == today() else f"{moment:%a %H:%M}"


@app.post("/parent/hub/sync", dependencies=[Depends(parent_post)])
def hub_sync_now(request: Request):
    with database() as c:
        if not hub_config(c)["configured"]:
            request.session["flash_error"] = "Family Hub isn't connected yet: enter its address and key above."
            return back("hub")
        report = hub_sync(c, wait=1)  # never keep the page waiting behind a sync that's stuck on a slow hub
    if report.get("busy"):
        return back("hub", request=request, flash=HUB_BUSY)
    if report["ok"]:
        return back("hub", request=request, flash="Synced with Family Hub.")
    request.session["flash_error"] = "Couldn't finish syncing: " + report["errors"][0]
    return back("hub")


@app.post("/parent/hub/retry", dependencies=[Depends(parent_post)])
def hub_retry(request: Request):
    """Send the waiting school dates again now, the ones the hub turned down too."""
    with database() as c:
        if not hub_config(c)["configured"]:
            request.session["flash_error"] = "Family Hub isn't connected yet: enter its address and key above."
            return back("hub")
        c.execute("update school_items set hub_state='pending', hub_error='' where hub_state='error'")
        report = hub_sync(c, wait=1)
        left = hub_counts(c)["waiting"]
    if report.get("busy"):  # they're waiting again: the running sync or the next one sends them
        return back("hub", request=request, flash=HUB_BUSY)
    if report["ok"] and not left:
        return back("hub", request=request, flash="Sent. Nothing is waiting for Family Hub now.")
    request.session["flash_error"] = (report["errors"][0] if report["errors"] else
                                      f"{left} date{'' if left == 1 else 's'} still waiting: see why below.")
    return back("hub")


HUB_KEY_RE = re.compile(r"[\x21-\x7e]{8,300}")  # one line of printable characters, no spaces


@app.post("/parent/hub/connect", dependencies=[Depends(parent_post)])
def hub_connect(request: Request, url: str = Form(""), key: str = Form("")):
    """Connect Family Hub from the Family Hub page: the address and the lessongate key. Saved only once the hub
    answers with that key. A new address always needs the key typed again, so a saved key never goes to another
    machine without the parent entering it."""
    key = key.strip()
    request.session["hub_typed_url"] = url.strip()[:300]  # kept in the form if something's wrong (never the key)
    try:
        base = hub_link.base_url(url)
    except hub_link.HubError as exc:
        request.session["flash_error"] = str(exc)
        return back("hub")
    with database() as c:
        cfg = hub_config(c)
    if not key:
        if base != cfg["url"] or not cfg["key"]:
            request.session["flash_error"] = "Paste the Lesson Gate key too (the part after lessongate: in Family Hub's API keys)."
            return back("hub")
        key = cfg["key"]  # the same address again: check it with the key already in use
    elif not HUB_KEY_RE.fullmatch(key):
        request.session["flash_error"] = "That key doesn't look right: paste only the part after lessongate:, with no spaces."
        return back("hub")
    try:
        people = hub_link.clean_people(hub_link.call(base, key, "GET", "/api/people"))
    except hub_link.HubError as exc:
        request.session["flash_error"] = f"Not connected: {exc}"
        return back("hub")
    with database() as c:
        if key != hub_saved_key():
            path = hub_key_file()
            path.write_text(key + "\n")
            path.chmod(0o600)
        set_setting(c, "hub_url", base)
        set_setting(c, "hub_people", json.dumps(people))
        set_setting(c, "hub_people_hub", base)
        for name in ("hub_last_error", "hub_last_trouble"):
            c.execute("delete from settings where key=?", (name,))
        slugs = {p["slug"] for p in people}
        cfg = hub_config(c)
        if cfg["person"] not in slugs:  # pick him when it's clear who he is: HUB_PERSON, or the only child
            children = [p["slug"] for p in people if p.get("role") == "child"]
            pick = cfg["env_person"] if cfg["env_person"] in slugs else (children[0] if len(children) == 1 else "")
            if pick:
                set_setting(c, "hub_person", pick)
            elif get_setting(c, "hub_person", ""):
                c.execute("delete from settings where key='hub_person'")
        cfg = hub_config(c)
        log(c, f"Parent connected Family Hub at {urllib.parse.urlsplit(base).netloc}")
        if cfg["person"] in slugs:
            hub_sync(c, wait=1)  # the first sync now, so the page shows what the hub has straight away
    request.session.pop("hub_typed_url", None)
    return back("hub", request=request, flash="Connected to Family Hub." + (
        "" if cfg["person"] in slugs else " Now choose who he is below."))


@app.post("/parent/hub/disconnect", dependencies=[Depends(parent_post)])
def hub_disconnect(request: Request):
    """Forget the address and key saved here. His screen goes back to Lesson Gate's own dates; the school dates
    saved here stay. HUB_URL and HUB_KEY in .env, if there, are used again."""
    hub_key_file().unlink(missing_ok=True)
    with database() as c:
        for name in ("hub_url", "hub_people", "hub_people_hub", "hub_last_error", "hub_last_trouble",
                     "hub_last_ok_at", "hub_last_sync_at", "hub_identity"):
            c.execute("delete from settings where key=?", (name,))
        hub_reset(c)
        log(c, "Parent disconnected Family Hub")
        still = hub_config(c)["configured"]
    return back("hub", request=request, flash="Disconnected from Family Hub." + (
        " HUB_URL and HUB_KEY in .env are still set, so those are used now." if still else ""))


@app.post("/parent/hub/person", dependencies=[Depends(parent_post)])
def hub_choose_person(request: Request, person: str = Form("")):
    person = person.strip().lower()
    with database() as c:
        people = {p["slug"]: p["name"] for p in hub_people(c)}
        if not hub_link.valid_person(person) or (people and person not in people):
            raise HTTPException(400, "Choose him from the list")
        cfg = hub_config(c)
        if person != cfg["person"]:
            hub_reset(c)  # the old person's no-screen rule and events aren't his
            if cfg["person"] and cfg["url"]:  # and his status comes off the old person's column on the wall
                set_setting(c, "hub_status_clear", f"{cfg['url']} {cfg['person']}")
        set_setting(c, "hub_person", person)
        log(c, f"Family Hub: he is {people.get(person, person)} there")
        name = people.get(person, person)
    return back("hub", request=request, flash=f"Saved. He is {name} on Family Hub.")


@app.post("/parent/hub/toggle/{name}", dependencies=[Depends(parent_post)])
def hub_toggle(request: Request, name: str):
    if name not in HUB_SWITCHES:
        raise HTTPException(404)
    label = HUB_SWITCHES[name][0]
    with database() as c:
        now = get_setting(c, name, "1") != "1"
        set_setting(c, name, "1" if now else "0")
        if name == "hub_school" and now:
            set_setting(c, "hub_school_for", "")  # dates saved while it was off go to the hub at the next sync
        log(c, f"Family Hub: {label.lower()} turned {'on' if now else 'off'}")
    return back("hub", request=request, flash=f"{label}: {'on' if now else 'off'}.")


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
# Claude API key and model (Claude key & spending). The key is kept in data/anthropic_api_key (mode 600),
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
def save_claude_settings(request: Request, api_key: str = Form(""), model: str = Form("claude-sonnet-5-5"),
                         return_to: str = Form("")):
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
    return back("claude", return_to)


@app.post("/parent/claude/remove-key", dependencies=[Depends(parent_post)])
def remove_claude_key(request: Request, return_to: str = Form("")):
    key_file().unlink(missing_ok=True)
    with database() as c:
        log(c, "Claude API key removed from Settings")
    request.session["flash"] = ("API key removed." + (" The .env key is still used." if anthropic_key() else
                                                     " Claude features are off until a key is added."))
    return back("claude", return_to)


@app.post("/parent/claude/test", dependencies=[Depends(parent_post)])
def test_claude_key(request: Request, return_to: str = Form("")):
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
    works = message.startswith("The key works, and")  # anything else is a problem: the red message, kept on screen
    request.session["flash" if works else "flash_error"] = message
    return back("claude", return_to)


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
def start_maintenance(request: Request, minutes: int = Form(60), return_to: str = Form("")):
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
    return back("today", return_to)


@app.post("/parent/maintenance/end", dependencies=[Depends(parent_post)])
def stop_maintenance(request: Request, return_to: str = Form("")):
    with database() as c:
        end_maintenance(c, "dashboard")
    request.session["flash"] = "Maintenance mode ended. The kiosk will reopen within a few seconds."
    return back("today", return_to)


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
    text = (text or "").strip()[:CHAT_LIMIT]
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
    return back("kiosk")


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
    routine = active_routine(c)
    parts = [state["unlocked"], state["locked"], state["night"], routine and routine["name"], state["hub_closed"],
             time_request(c).get("status", ""),
             remaining is not None and remaining <= 0,
             service_on(c, "games"), service_on(c, "youtube"), in_maintenance(c),
             [(m["kind"], m["status"]) for m in state["missions"]],
             [r[0] for r in c.execute("select id from websites where enabled=1 order by id")],
             get_setting(c, "child_name")]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:16]


@app.get("/child/state")
def child_state():
    with database() as c:
        state = gate(c)
        routine = active_routine(c)
        return {"key": child_state_key(c), "unlocked": state["unlocked"], "night": state["night"],
                "routine": routine["name"] if routine else ""}
