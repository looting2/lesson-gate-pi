"""Lesson Gate: a parent-managed learning gate for a Raspberry Pi kiosk.

Application logic lives here; presentation lives in templates/ and static/.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

KINDS = ("math", "typing", "spelling")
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
        create table if not exists mission_config(
            kind text primary key, title text, active integer default 1,
            required integer default 1, prompt text, answer text,
            hint text default '', explanation text default '', sort_order integer default 0);
        """
    )
    # Retire the removed handwriting mission type.
    c.execute("delete from missions where kind='handwriting'")
    legacy = {r["key"]: r["value"] for r in c.execute("select key, value from settings")}
    for order, kind in enumerate(KINDS):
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
    }
    for key, value in defaults.items():
        c.execute("insert or ignore into settings values(?,?)", (key, value))
    c.commit()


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
def ensure_today(c) -> None:
    """Create today's mission rows for every active mission (also handles midnight rollover)."""
    for cfg in c.execute("select kind, title from mission_config where active=1").fetchall():
        exists = c.execute("select 1 from missions where day=? and kind=?", (today(), cfg["kind"])).fetchone()
        if not exists:
            c.execute("insert into missions(day,kind,title) values(?,?,?)", (today(), cfg["kind"], cfg["title"]))


def today_missions(c) -> list:
    """Child-safe mission data: never includes answers, hints or explanations."""
    ensure_today(c)
    rows = c.execute(
        """select m.id, m.kind, m.status, m.score, g.title, g.required, g.prompt
           from missions m join mission_config g on g.kind = m.kind
           where m.day=? and g.active=1 order by g.sort_order, m.id""",
        (today(),),
    )
    return [dict(r) for r in rows]


def gate(c) -> dict:
    missions = today_missions(c)
    required = [m for m in missions if m["required"]]
    complete = bool(required) and all(m["status"] == "complete" for m in required)
    locked = get_setting(c, "rewards_locked") == "1"
    override = get_setting(c, "override_day") == today()
    return {
        "missions": missions,
        "complete": complete,
        "locked": locked,
        "override": override,
        "unlocked": (not locked) and (complete or override),
    }


def grade(kind: str, cfg, submitted: str, accuracy: int):
    """Server-side scoring. Returns (passed, score)."""
    submitted = submitted.strip()
    expected = (cfg["answer"] or "").strip()
    if kind == "typing":
        target = (cfg["prompt"] or "").strip()
        good = sum(i < len(target) and ch == target[i] for i, ch in enumerate(submitted))
        score = round(good / max(len(target), len(submitted), 1) * 100)
        return score >= accuracy, score
    if submitted.lower() == expected.lower():
        return True, 100
    try:  # accept "63.0" for "63"
        if float(submitted) == float(expected):
            return True, 100
    except ValueError:
        pass
    return False, 0


def publish_question(c, kind, prompt, answer, hint="", explanation="") -> None:
    if kind == "typing":
        answer = prompt
    c.execute(
        "update mission_config set prompt=?, answer=?, hint=?, explanation=? where kind=?",
        (prompt, answer, hint, explanation, kind),
    )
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
    SessionMiddleware, secret_key=load_secret(), session_cookie="lesson_gate", max_age=8 * 3600, same_site="lax"
)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")


def is_parent(request: Request) -> bool:
    return bool(request.session.get("parent"))


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


def parent_post(request: Request, csrf: str = Form("", alias="csrf_token")) -> None:
    """Dependency for every state-changing parent route."""
    if not is_parent(request):
        raise HTTPException(403, "Parent login required")
    if not hmac.compare_digest(csrf, request.session.get("csrf", "")):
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
    return templates.TemplateResponse(request, "login.html", {"error": error}, status_code=status)


# --------------------------------------------------------------------------
# Child routes
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def child(request: Request, m: str = ""):
    with database() as c:
        state = gate(c)
        name = get_setting(c, "child_name", "Buddy")
    missions = state["missions"]
    pending = [x for x in missions if x["status"] != "complete"]
    selected = None
    if not state["unlocked"] and pending:
        selected = next((x for x in pending if x["kind"] == m), pending[0])
    games, sites = [], []
    with database() as c:
        games_on, youtube_on = service_on(c, "games"), service_on(c, "youtube")
        if state["unlocked"]:
            sites = [dict(r) for r in c.execute(
                "select id, name from websites where enabled=1 order by sort_order, id")]
            if games_on and m == "games":
                games = [dict(r) for r in c.execute(
                    "select id, name from games where enabled=1 order by sort_order, id")]
    show_games = state["unlocked"] and games_on and m == "games"
    response = templates.TemplateResponse(
        request,
        "child.html",
        {"child_name": name, "missions": missions, "selected": selected, "state": state,
         "show_games": show_games, "games": games, "sites": sites,
         "games_on": games_on, "youtube_on": youtube_on},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/answer/{kind}")
async def answer(kind: str, request: Request):
    if kind not in KINDS:
        raise HTTPException(404)
    try:
        data = await request.json()
        submitted = str(data["answer"])[:500]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Invalid answer")
    with database() as c:
        ensure_today(c)
        row = c.execute(
            """select m.id, m.status, g.* from missions m join mission_config g on g.kind=m.kind
               where m.day=? and m.kind=? and g.active=1""",
            (today(), kind),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Mission not assigned")
        if row["status"] == "complete":
            return JSONResponse({"ok": False, "message": "You already finished this mission."}, status_code=409)
        accuracy = int(get_setting(c, "typing_accuracy", "90"))
        passed, score = grade(kind, row, submitted, accuracy)
        if passed:
            c.execute("update missions set status='complete', score=? where id=?", (score, row["id"]))
            log(c, f"{kind} completed ({score}%)")
            return {"ok": True, "message": "Great job! Mission complete.", "score": score}
    message = "Not quite yet. You can do it, try again!"
    if kind == "typing":
        message = f"Good try! Accuracy {score}%. You need {accuracy}%. Try again!"
    return {"ok": False, "message": message, "hint": row["hint"] or ""}


@app.get("/youtube-kids")
def youtube_kids():
    with database() as c:
        if not gate(c)["unlocked"]:
            raise HTTPException(403, "Complete all learning missions first")
        if not service_on(c, "youtube"):
            raise HTTPException(403, "YouTube is turned off")
        log(c, "YouTube opened")
        return RedirectResponse(youtube_destination(c), status_code=302)


@app.get("/site/{site_id}")
def open_site(site_id: int):
    """Parent-approved website reward. The address never appears in the child page."""
    with database() as c:
        if not gate(c)["unlocked"]:
            raise HTTPException(403, "Complete all learning missions first")
        site = c.execute("select * from websites where id=? and enabled=1", (site_id,)).fetchone()
        if not site or not valid_url(site["url"]):
            raise HTTPException(404, "That website is not available.")
        log(c, f"Website opened: {site['name']}")
        return RedirectResponse(site["url"], status_code=302)


_steamlink_process = None


def notify_gaming_pc(app_id: str) -> None:
    """Ask the helper on the gaming PC to start one Steam game. Token stays server-side."""
    base = os.getenv("STEAM_HOST_URL", "").rstrip("/")
    if not valid_url(base):
        raise HTTPException(500, "The gaming PC address needs a parent's attention.")
    request = urllib.request.Request(
        base + "/launch",
        data=json.dumps({"app_id": app_id}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.getenv("STEAM_HOST_TOKEN", "")},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=8).close()
    except (urllib.error.URLError, OSError):
        raise HTTPException(502, "Could not reach the gaming PC. Is it on, and do the address and token match?")


def open_steam_link() -> None:
    """Start the Steam Link client once; argument list, no shell."""
    global _steamlink_process
    if _steamlink_process and _steamlink_process.poll() is None:
        return
    command = shlex.split(os.getenv("STEAMLINK_COMMAND", "steamlink"))
    if not command or not shutil.which(command[0]):
        raise HTTPException(500, "Steam Link is not installed on this Pi.")
    _steamlink_process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def steam_app_id(value: str):
    """Accept a numeric App ID or a store.steampowered.com/app/<id> link."""
    value = (value or "").strip()
    match = re.fullmatch(r"\d{1,10}", value) or re.search(r"steampowered\.com/app/(\d{1,10})", value)
    return (match.group(1) if match.groups() else match.group(0)) if match else None


@app.post("/play/{game_id}")
def play(game_id: int):
    with database() as c:
        if not gate(c)["unlocked"]:
            raise HTTPException(403, "Complete all learning missions first")
        if not service_on(c, "games"):
            raise HTTPException(403, "Games are turned off")
        game = c.execute("select * from games where id=? and enabled=1", (game_id,)).fetchone()
        if not game:
            raise HTTPException(404, "That game is not available.")
        if os.getenv("ALLOW_STEAM_LAUNCH", "false").lower() != "true":
            return {"message": "Safe test mode. A parent can turn on game launching in the settings file."}
        notify_gaming_pc(game["app_id"])
        open_steam_link()
        log(c, f"Game started: {game['name']}")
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
        scores = [r["score"] for r in day_rows if r["status"] == "complete"]
        days.append({
            "day": day,
            "assigned": len(day_rows),
            "completed": sum(r["status"] == "complete" for r in day_rows),
            "average": round(sum(scores) / len(scores)) if scores else 0,
        })
    scores = [r["score"] for r in rows if r["status"] == "complete" and r["score"] > 0]
    return {
        "period": f"{start.isoformat()} to {today()}",
        "assigned": len(rows),
        "completed": sum(r["status"] == "complete" for r in rows),
        "average": round(sum(scores) / len(scores), 1) if scores else 0,
        "days": days,
    }


@app.get("/parent", response_class=HTMLResponse)
def parent(request: Request):
    if not is_parent(request):
        return login_page(request)
    with database() as c:
        state = gate(c)
        configs = [dict(r) for r in c.execute("select * from mission_config order by sort_order")]
        status = {m["kind"]: m for m in state["missions"]}
        drafts = []
        for row in c.execute("select * from ai_drafts order by id desc limit 20"):
            item = dict(row)
            try:
                item["data"] = json.loads(row["content"])
            except ValueError:
                item["data"] = {}
            drafts.append(item)
        context = {
            "csrf": csrf_token(request),
            "state": state,
            "configs": configs,
            "status": status,
            "drafts": drafts,
            "activity": [dict(r) for r in c.execute("select * from activity order by id desc limit 200")],
            "report": weekly_report(c),
            "s": {
                "child_name": get_setting(c, "child_name"),
                "typing_accuracy": get_setting(c, "typing_accuracy", "90"),
                "youtube_url": get_setting(c, "youtube_url"),
            },
            "youtube_effective": youtube_destination(c),
            "games": [dict(r) for r in c.execute("select * from games order by sort_order, id")],
            "websites": [dict(r) for r in c.execute("select * from websites order by sort_order, id")],
            "games_on": service_on(c, "games"),
            "youtube_on": service_on(c, "youtube"),
            "steam_enabled": os.getenv("ALLOW_STEAM_LAUNCH", "false").lower() == "true",
            "steam_configured": valid_url(os.getenv("STEAM_HOST_URL", "")) and bool(os.getenv("STEAM_HOST_TOKEN")),
            "default_credentials": using_default_credentials(),
            "ai_enabled": bool(os.getenv("ANTHROPIC_API_KEY")),
        }
    return templates.TemplateResponse(request, "parent.html", context)


@app.post("/login")
def login(request: Request, password: str = Form(""), pin: str = Form("")):
    ip = request.client.host if request.client else "unknown"
    if throttled(ip):
        return login_page(request, "Too many attempts. Wait a minute and try again.", 429)
    if (password and password_ok(password)) or (pin and pin_ok(pin)):
        record_login(ip, True)
        request.session.clear()
        request.session["parent"] = True
        with database() as c:
            log(c, "Parent signed in")
        return RedirectResponse("/parent", 303)
    record_login(ip, False)
    return login_page(request, "That password or PIN was not correct.", 401)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", 303)


def back(tab: str) -> RedirectResponse:
    return RedirectResponse(f"/parent#{tab}", 303)


def clean(value: str, limit: int) -> str:
    return value.strip()[:limit]


@app.post("/parent/settings", dependencies=[Depends(parent_post)])
def save_settings(
    child_name: str = Form(...),
    typing_accuracy: int = Form(...),
    youtube_url: str = Form(""),
):
    child_name, youtube_url = clean(child_name, 40), clean(youtube_url, 500)
    if not child_name:
        raise HTTPException(400, "Child name is required")
    if not 1 <= typing_accuracy <= 100:
        raise HTTPException(400, "Typing accuracy must be 1 to 100")
    if youtube_url and not valid_url(youtube_url):
        raise HTTPException(400, "The YouTube address must start with http:// or https://")
    with database() as c:
        for key, value in {
            "child_name": child_name, "typing_accuracy": typing_accuracy, "youtube_url": youtube_url,
        }.items():
            set_setting(c, key, str(value))
        log(c, "Settings saved")
    return back("settings")


@app.post("/parent/mission/{kind}", dependencies=[Depends(parent_post)])
def save_mission(
    kind: str,
    title: str = Form(...),
    prompt: str = Form(...),
    answer: str = Form(""),
    hint: str = Form(""),
    explanation: str = Form(""),
    active: str = Form(""),
    required: str = Form(""),
):
    if kind not in KINDS:
        raise HTTPException(404)
    title, prompt, answer = clean(title, 40), clean(prompt, 300), clean(answer, 300)
    if kind == "typing":
        answer = prompt
    if not title or not prompt or not answer:
        raise HTTPException(400, "Title, question and answer are required")
    with database() as c:
        old = c.execute("select prompt, answer from mission_config where kind=?", (kind,)).fetchone()
        c.execute(
            "update mission_config set title=?, active=?, required=?, hint=?, explanation=? where kind=?",
            (title, int(bool(active)), int(bool(required)), clean(hint, 300), clean(explanation, 600), kind),
        )
        if (old["prompt"], old["answer"]) != (prompt, answer):
            publish_question(c, kind, prompt, answer, clean(hint, 300), clean(explanation, 600))
        log(c, f"{kind} mission settings saved")
    return back("missions")


@app.post("/parent/mission/{kind}/reset", dependencies=[Depends(parent_post)])
def reset_mission(kind: str):
    if kind not in KINDS:
        raise HTTPException(404)
    with database() as c:
        c.execute("update missions set status='pending', score=0 where day=? and kind=?", (today(), kind))
        log(c, f"{kind} mission reopened by parent")
    return back("today")


@app.post("/parent/rewards", dependencies=[Depends(parent_post)])
def rewards_control(action: str = Form(...)):
    with database() as c:
        if action == "lock":
            set_setting(c, "rewards_locked", "1")
        elif action == "unlock":
            set_setting(c, "rewards_locked", "0")
        elif action == "override":
            set_setting(c, "override_day", today())
        elif action == "clear_override":
            set_setting(c, "override_day", "")
        else:
            raise HTTPException(400, "Unknown action")
        log(c, f"Rewards control: {action}")
    return back("today")


@app.post("/parent/games", dependencies=[Depends(parent_post)])
def add_game(name: str = Form(...), app_id: str = Form(...)):
    name, parsed = clean(name, 60), steam_app_id(app_id)
    if not name or not parsed:
        raise HTTPException(400, "Enter a game name and a Steam App ID (or a store.steampowered.com/app/... link)")
    with database() as c:
        if c.execute("select 1 from games where app_id=?", (parsed,)).fetchone():
            raise HTTPException(409, "That game is already in the list")
        order = c.execute("select coalesce(max(sort_order), 0) + 1 from games").fetchone()[0]
        c.execute("insert into games(name, app_id, sort_order) values(?,?,?)", (name, parsed, order))
        log(c, f"Game added: {name}")
    return back("games")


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
def add_website(name: str = Form(...), url: str = Form(...)):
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
        c.execute("insert into websites(name, url, sort_order) values(?,?,?)", (name, url, order))
        log(c, f"Website added: {name}")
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
# Claude-generated question drafts (parent approves before the child sees them)
# --------------------------------------------------------------------------
DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string", "enum": list(KINDS)},
        "topic": {"type": "string"},
        "prompt": {"type": "string"},
        "answer": {"type": "string"},
        "hint": {"type": "string"},
        "explanation": {"type": "string"},
    },
    "required": ["subject", "topic", "prompt", "answer", "hint", "explanation"],
    "additionalProperties": False,
}


def image_media_type(raw: bytes):
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def call_claude(subject: str, topic: str, image: bytes = None, media_type: str = None) -> dict:
    from anthropic import Anthropic  # imported lazily so the app starts without the key

    content = []
    if image:
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": media_type, "data": base64.b64encode(image).decode()}})
    content.append({"type": "text", "text": (
        f"Create one original, age-appropriate {subject} practice item for a young child studying: {topic}. "
        "Do not copy a photographed worksheet. For typing, prompt and answer must be the same sentence. "
        "Provide a short hint and a short explanation. Return only the requested schema.")})
    message = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY", "")).messages.create(
        model=os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"),
        max_tokens=1200,
        output_config={"format": {"type": "json_schema", "schema": DRAFT_SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    return json.loads(message.content[0].text)


@app.post("/ai/generate", dependencies=[Depends(parent_post)])
async def ai_generate(subject: str = Form(...), topic: str = Form(...), file: UploadFile = File(None)):
    topic = clean(topic, 500)
    if subject not in KINDS or not topic:
        raise HTTPException(400, "Choose a subject and describe the topic")
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise HTTPException(400, "Add ANTHROPIC_API_KEY to .env and restart the service")
    image = media_type = None
    if file and file.filename:
        image = await file.read()
        media_type = image_media_type(image)
        if not media_type or len(image) > MAX_IMAGE_BYTES:
            raise HTTPException(400, "Use a JPG or PNG image under 5 MB")
    try:
        result = call_claude(subject, topic, image, media_type)
        draft = {k: clean(str(result[k]), 600) for k in DRAFT_SCHEMA["required"]}
        if draft["subject"] not in KINDS or not draft["prompt"] or not draft["answer"]:
            raise ValueError("incomplete draft")
    except Exception:
        raise HTTPException(502, "Claude could not produce a usable draft. Try again.")
    draft["subject"] = subject
    if subject == "typing":
        draft["answer"] = draft["prompt"]
    with database() as c:
        c.execute(
            "insert into ai_drafts(subject,topic,content,created_at) values(?,?,?,?)",
            (subject, topic, json.dumps(draft, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")),
        )
        log(c, "Claude question draft generated")
    return back("ai")


@app.post("/ai/approve/{draft_id}", dependencies=[Depends(parent_post)])
def ai_approve(draft_id: int):
    with database() as c:
        row = c.execute("select * from ai_drafts where id=?", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        if row["status"] != "draft":
            raise HTTPException(409, "This draft was already handled")
        d = json.loads(row["content"])
        publish_question(c, d["subject"], d["prompt"], d["answer"], d.get("hint", ""), d.get("explanation", ""))
        c.execute("update ai_drafts set status='approved' where id=?", (draft_id,))
        log(c, f"Claude {d['subject']} question approved and published")
    return back("ai")


@app.post("/ai/discard/{draft_id}", dependencies=[Depends(parent_post)])
def ai_discard(draft_id: int):
    with database() as c:
        c.execute("update ai_drafts set status='discarded' where id=? and status='draft'", (draft_id,))
        log(c, "Claude draft discarded")
    return back("ai")
