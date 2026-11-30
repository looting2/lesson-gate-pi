"""Gaming-PC helper for Lesson Gate. Run this on the PC that runs Steam (Windows or Linux).

It starts one Steam game when the Pi asks, tells the Pi whether that game is still running
(so the Pi can close Steam Link and go back to Lesson Gate when the game ends), and presses a
game's pause key when reward time runs out (Windows built in; Linux needs xdotool). It only ever
opens steam://rungameid/<digits>, and only for requests carrying the shared token. Run it inside
the logged-in desktop session (for example a Startup shortcut), not as a background service, or
Steam cannot show the game.

On Windows it also waits for Steam Link to connect before it starts the game, so the game opens
on top of Steam's Big Picture screen instead of underneath it, and for two minutes after the game's
window appears, and after each connection, puts the game back in front if Big Picture covers it
(Remote Play streams the window that is in front). For this it reads Steam's own logs (<Steam>\\logs) and registry values; it never changes
them. What it did is noted in steam_host_helper.log next to this file.

    set STEAM_HOST_TOKEN=<long random value>      (Windows)
    export STEAM_HOST_TOKEN=<long random value>   (Linux)
    python steam_host_helper.py [port]            (default 8765)

Uses plain HTTP, so keep it on your home network and never forward its port.
"""
import hmac
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

TOKEN = os.environ.get("STEAM_HOST_TOKEN", "")
# 2: /status. 3: waits for Steam Link before starting the game, keeps the game in front, reads Steam's
# process log, /cancel. The Pi's dashboard shows the version after "Test connection".
VERSION = 3
WINDOWS = sys.platform.startswith("win")
STREAM_WAIT = 90        # seconds to wait for Steam Link to connect before starting the game anyway
BIG_PICTURE_WAIT = 10   # then up to this long for Big Picture, which Steam opens for the stream...
SETTLE = 2.5            # ...plus this, so the game opens on top of it
FRONT_WATCH = 120       # after the game shows up, and after each new connection: put it back in front...
FRONT_FIXES = 3         # ...at most this many times...
FRONT_POLL = 3          # ...checking this often (seconds)
SHOW_WAIT = 15 * 60     # how long to keep looking for a game window that hasn't appeared (Steam may update it first)
JOB_LIFETIME = 6 * 3600  # a launch stops watching after this long
BIND_WAIT = 300         # at start, how long to keep trying for a port that is still taken (see listen())
LOG_PATH = Path(__file__).resolve().with_name("steam_host_helper.log")
_log_lock = threading.Lock()


def note(text: str) -> None:
    """One line in steam_host_helper.log (kept under about 256 KB). Never raises."""
    with _log_lock:
        try:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > 256_000:
                LOG_PATH.write_text(LOG_PATH.read_text(encoding="utf-8", errors="replace")[-64_000:],
                                    encoding="utf-8")
            with open(LOG_PATH, "a", encoding="utf-8") as log:
                log.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
        except OSError:
            pass


def start_game(app_id: str) -> None:
    url = f"steam://rungameid/{app_id}"
    if WINDOWS:
        os.startfile(url)  # noqa: S606 - url is built from validated digits only
    elif sys.platform == "darwin":
        subprocess.Popen(["open", url])
    else:
        subprocess.Popen(["xdg-open", url])


# --------------------------------------------------------------------------
# Steam's registry values for the signed-in user (Windows)
# --------------------------------------------------------------------------
STEAM_KEY = r"Software\Valve\Steam"


def reg_value(path: str, name: str, default=None):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return default


def reg_number(path: str, name: str) -> int:
    try:
        return int(reg_value(path, name, 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def steam_logs() -> Path:
    """<Steam>\\logs. SteamPath is stored with forward slashes, e.g. c:/program files (x86)/steam."""
    return Path(reg_value(STEAM_KEY, "SteamPath", "") or r"C:\Program Files (x86)\Steam") / "logs"


# --------------------------------------------------------------------------
# Windows: processes and windows (ctypes, with argument types declared for 64-bit Python)
# --------------------------------------------------------------------------
_win = None


def win32():
    global _win
    if _win is None:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        dword_p = ctypes.POINTER(wintypes.DWORD)
        signatures = {
            (user32, "EnumWindows"): ([enum_proc, wintypes.LPARAM], wintypes.BOOL),
            (user32, "IsWindowVisible"): ([wintypes.HWND], wintypes.BOOL),
            (user32, "IsIconic"): ([wintypes.HWND], wintypes.BOOL),
            (user32, "GetWindowThreadProcessId"): ([wintypes.HWND, dword_p], wintypes.DWORD),
            (user32, "GetWindowTextW"): ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            (user32, "GetClassNameW"): ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            (user32, "GetForegroundWindow"): ([], wintypes.HWND),
            (user32, "SetForegroundWindow"): ([wintypes.HWND], wintypes.BOOL),
            (user32, "BringWindowToTop"): ([wintypes.HWND], wintypes.BOOL),
            (user32, "ShowWindow"): ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            (user32, "AttachThreadInput"): ([wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
            (user32, "keybd_event"): ([ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_size_t], None),
            (kernel32, "OpenProcess"): ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            (kernel32, "GetExitCodeProcess"): ([wintypes.HANDLE, dword_p], wintypes.BOOL),
            (kernel32, "QueryFullProcessImageNameW"): ([wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, dword_p],
                                                       wintypes.BOOL),
            (kernel32, "CloseHandle"): ([wintypes.HANDLE], wintypes.BOOL),
            (kernel32, "GetCurrentThreadId"): ([], wintypes.DWORD),
        }
        for (dll, name), (args, result) in signatures.items():
            function = getattr(dll, name)
            function.argtypes, function.restype = args, result
        _win = SimpleNamespace(ctypes=ctypes, wintypes=wintypes, user32=user32, kernel32=kernel32,
                               enum_proc=enum_proc)
    return _win


def image_name(pid: int) -> str:
    """Program file of a live process; '?' if it is alive but can't be read (e.g. anti-cheat); '' if gone."""
    w = win32()
    handle = w.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return "?" if w.ctypes.get_last_error() == 5 else ""  # 5: access denied
    try:
        code = w.wintypes.DWORD()
        if not w.kernel32.GetExitCodeProcess(handle, w.ctypes.byref(code)):
            return "?"
        if code.value != 259:  # not STILL_ACTIVE: it has exited
            return ""
        buffer = w.ctypes.create_unicode_buffer(1024)
        size = w.wintypes.DWORD(len(buffer))
        if not w.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, w.ctypes.byref(size)):
            return "?"
        return buffer.value
    finally:
        w.kernel32.CloseHandle(handle)


def file_name(path: str) -> str:
    """'C:\\Games\\Foo\\foo.exe' -> 'foo.exe'."""
    return re.split(r"[\\/]", path)[-1].lower()


def windows() -> list:
    """Visible top-level windows as (hwnd, pid, class name, title)."""
    w = win32()
    found = []

    def each(hwnd, _):
        try:
            if w.user32.IsWindowVisible(hwnd):
                pid = w.wintypes.DWORD()
                w.user32.GetWindowThreadProcessId(hwnd, w.ctypes.byref(pid))
                cls = w.ctypes.create_unicode_buffer(256)
                title = w.ctypes.create_unicode_buffer(512)
                w.user32.GetClassNameW(hwnd, cls, 256)
                w.user32.GetWindowTextW(hwnd, title, 512)
                found.append((hwnd, pid.value, cls.value, title.value))
        except Exception:  # noqa: BLE001 - an error here would stop the enumeration
            pass
        return True

    w.user32.EnumWindows(w.enum_proc(each), 0)
    return found


def foreground() -> tuple:
    """(window, process id) in front, or (None, 0)."""
    w = win32()
    hwnd = w.user32.GetForegroundWindow()
    if not hwnd:
        return None, 0
    pid = w.wintypes.DWORD()
    w.user32.GetWindowThreadProcessId(hwnd, w.ctypes.byref(pid))
    return hwnd, pid.value


def big_picture_open() -> bool:
    """Steam's Big Picture window ('Steam Big Picture Mode', class SDL_app) is on screen."""
    return any(cls == "SDL_app" and "Big Picture" in title for _, _, cls, title in windows())


def bring_to_front(hwnd) -> bool:
    w = win32()
    user32 = w.user32
    if user32.GetForegroundWindow() == hwnd:
        return True  # already in front: send nothing
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE: games in exclusive full screen minimize when they lose focus
    if user32.SetForegroundWindow(hwnd):
        return True
    # Windows lets a background program put another window in front only right after an input event,
    # so tap Alt (the usual way); otherwise share the front window's input queue for a moment.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    if user32.SetForegroundWindow(hwnd):
        return True
    front = user32.GetForegroundWindow()
    theirs = user32.GetWindowThreadProcessId(front, None) if front else 0
    mine = w.kernel32.GetCurrentThreadId()
    if not theirs or theirs == mine:
        return False
    user32.AttachThreadInput(mine, theirs, True)
    try:
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        user32.AttachThreadInput(mine, theirs, False)


STEAM_UI = {"steam.exe", "steamwebhelper.exe"}  # Steam and Big Picture


def front_kind(game_pids: list) -> str:
    """What is in front: 'game', 'steam' (Steam or Big Picture), 'desktop', 'other', or '' (nothing)."""
    hwnd, pid = foreground()
    if not hwnd:
        return ""
    if pid in game_pids:
        return "game"
    name = file_name(image_name(pid))
    return "steam" if name in STEAM_UI else "desktop" if name == "explorer.exe" else "other"


# --------------------------------------------------------------------------
# Steam's own logs (<Steam>\logs). Steam moves a log to <name>.previous.txt at about 1 MB.
# --------------------------------------------------------------------------
# Steam writes the command line after the PID when it has one; some builds leave it out.
ADD_RE = re.compile(r'AppID (\d+) adding PID (\d+) as a tracked process(?: "?(.*?)"?)?\s*$')
GONE_RE = re.compile(r"AppID (\d+) no longer tracking PID (\d+)|Game (\d+) going away.*?PID (\d+)")
# Programs Steam also tracks under a game's AppID that can outlive the game: crash reporters, driver updaters.
HELPER_PROGRAM_RE = re.compile(r"steamerrorreporter|crashhandler|crashreport|crashpad|nvngx_update|werfault", re.I)
STATE_RE = re.compile(r"AppID (\d+) state changed : (.*),")
STREAM_START_RE = re.compile(r"Streaming started to .+ at .+, audio channels")


def read_log(logs: Path, name: str, tail: int = 512 * 1024) -> str:
    """The end of <name>.txt, preceded by the end of <name>.previous.txt when the current file is short
    (so the text is always one continuous piece of the log)."""
    current = logs / f"{name}.txt"
    try:
        size = current.stat().st_size
    except OSError:
        size = 0
    parts = [current] if size >= tail else [logs / f"{name}.previous.txt", current]
    text = ""
    for part in parts:
        try:
            with open(part, "rb") as log:
                log.seek(0, 2)
                log.seek(max(0, log.tell() - tail))
                text += log.read().decode("utf-8", errors="replace") + "\n"
        except OSError:
            pass
    return text


def program_name(command: str) -> str:
    """The program at the start of a logged command line ('"C:\\a b\\x.exe" -y' or 'C:\\a b\\x.exe -y'). An .exe
    that only comes after an option ('javaw -jar a.jar b.exe') is an argument: then the first word is taken."""
    command = command.strip().lstrip('"')
    match = re.match(r'(.*?\.exe)(?=[\s"]|$)', command, re.I)
    if match and not re.search(r'\s[-/]\w', match.group(1)):
        return file_name(match.group(1))
    return file_name((command.split() or [""])[0])


def tracked(text: str) -> tuple:
    """From gameprocess_log: ({app_id: {pid: command line or ''}} Steam still tracks, app ids it mentions,
    whether it has the expected 'adding PID' lines at all)."""
    apps, owner, mentioned, format_ok = {}, {}, set(), False
    for line in text.splitlines():
        added = ADD_RE.search(line)
        if added:
            format_ok = True
            app, pid = added.group(1), int(added.group(2))
            mentioned.add(app)
            apps.setdefault(app, {})[pid] = (added.group(3) or "").strip('"')
            owner[pid] = app
            continue
        gone = GONE_RE.search(line)
        if gone:
            app, pid = gone.group(1) or gone.group(3), int(gone.group(2) or gone.group(4))
            mentioned.add(app)
            apps.get(owner.pop(pid, app), {}).pop(pid, None)
    return apps, mentioned, format_ok


def tracked_pids(text: str, app_id: str) -> tuple:
    """(this game appears in the log, {pid: command} still tracked for it, the log has 'adding PID' lines)."""
    apps, mentioned, format_ok = tracked(text)
    return app_id in mentioned, apps.get(app_id, {}), format_ok


def content_state(text: str, app_id: str) -> str:
    """The last 'state changed' line for this game in content_log: 'running', 'updating' or 'stopped'."""
    state = "stopped"
    for match in STATE_RE.finditer(text):
        if match.group(1) == app_id:
            flags = match.group(2)
            state = ("running" if "App Running" in flags
                     else "updating" if "Update Running" in flags or "Update Started" in flags else "stopped")
    return state


class LogTail:
    """Whole lines added to one Steam log since this object was made (follows the move to .previous.txt)."""

    def __init__(self, path: Path):
        self.path = path
        self.offset = self._size()
        self.partial = ""  # a line Steam has not finished writing yet

    def _size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def new_text(self) -> str:
        text = ""
        if self._size() < self.offset:  # moved aside: finish the old file, then read the new one from the start
            text, _ = self._read(self.path.with_name(self.path.stem + ".previous.txt"), self.offset)
            self.offset = 0
        added, self.offset = self._read(self.path, self.offset)
        text = self.partial + text + added
        cut = text.rfind("\n") + 1
        self.partial = text[cut:]
        return text[:cut]

    @staticmethod
    def _read(path: Path, start: int) -> tuple:
        try:
            with open(path, "rb") as log:
                log.seek(start)
                data = log.read()
            return data.decode("utf-8", errors="replace"), start + len(data)
        except OSError:
            return "", start


def names_program(command: str, exe: str) -> bool:
    """Does Steam's logged command line run this program file? When it starts with an .exe program, that
    program must be this one, so steam.exe never counts for a game in 'D:\\Steam Library\\...'. A command
    without one ('javaw -jar game.jar', or an unquoted 'C:\\Program Files\\Java\\bin\\javaw -jar game.jar') must
    name it as a whole word at a path or word boundary, so '...\\steamapps\\...' or '-steam' don't count."""
    stem = re.sub(r"\.exe$", "", file_name(exe))
    if not stem:
        return False
    program = program_name(command)
    if program.endswith(".exe"):
        return re.sub(r"\.exe$", "", program) == stem
    return re.search(r'(?:^|[\\/"\s])' + re.escape(stem) + r'(?:\.exe)?(?=[\s"]|$)', command, re.I) is not None


def live_game_pids(pids: dict, registry_running: bool) -> list:
    """The tracked processes that are still the game: alive, not a crash or update helper, and running a
    program named in Steam's log line, so a process number Windows has reused for something else doesn't
    count. A process that can't be read, or a log line without a command, counts only if the registry agrees."""
    live = []
    for pid, command in pids.items():
        if command and HELPER_PROGRAM_RE.search(program_name(command)):
            continue
        exe = image_name(pid)
        if not exe:
            continue
        if exe == "?" or not command:
            if registry_running:
                live.append(pid)
        elif names_program(command, exe):
            live.append(pid)
    return sorted(live)


def steam_alive():
    """True/False whether Steam itself runs (its registry values are left behind when it crashes);
    None when the registry doesn't say."""
    pid = reg_number(STEAM_KEY + r"\ActiveProcess", "pid")
    if not pid:
        return None
    name = image_name(pid)
    return name == "?" or file_name(name) == "steam.exe"


def registry_says_running(app_id: str, steam) -> bool:
    if steam is False:
        return False  # left behind by a Steam that crashed or was closed
    return reg_number(STEAM_KEY, "RunningAppID") == int(app_id) or \
        reg_number(rf"{STEAM_KEY}\Apps\{app_id}", "Running") == 1


def game_snapshot(app_id: str) -> dict:
    """What Steam says about this game and the others it runs right now."""
    logs = steam_logs()
    apps, mentioned, format_ok = tracked(read_log(logs, "gameprocess_log"))
    steam = steam_alive()
    registry = registry_says_running(app_id, steam)
    live = live_game_pids(apps.get(app_id, {}), registry)
    running_id = reg_number(STEAM_KEY, "RunningAppID")
    others = [app for app, pids in apps.items() if app != app_id and pids and steam is not False
              and live_game_pids(pids, registry_says_running(app, steam))]
    return {"steam": steam, "live": live, "registry": registry, "format_ok": format_ok, "logs": logs,
            "running_id": running_id, "others": others}


def running_game_pids(app_id: str) -> list:
    """This game's live processes (as game_snapshot finds them, without looking at other games)."""
    apps, _, _ = tracked(read_log(steam_logs(), "gameprocess_log"))
    return live_game_pids(apps.get(app_id, {}), registry_says_running(app_id, steam_alive()))


def game_status(app_id: str) -> dict:
    """Is this game running, or still updating? A game counts as running when Steam's process log
    (gameprocess_log.txt) shows one of its processes alive, or when the registry (RunningAppID,
    Apps\\<id>\\Running) says so: wrongly saying 'closed' would end a game the child is playing.
    Windows only; elsewhere 'known' is False."""
    job = current_job(app_id)
    extra = {"version": VERSION, "launch": job.state if job else "", "stream": job.stream if job else None,
             "started": job.started_seen if job else None}
    if not WINDOWS:
        return {"known": False, **extra}
    snap = game_snapshot(app_id)
    steam, live = snap["steam"], snap["live"]
    running = bool(live) or snap["registry"]
    updating = steam is not False and not running and (
        reg_number(rf"{STEAM_KEY}\Apps\{app_id}", "Updating") == 1
        or content_state(read_log(snap["logs"], "content_log"), app_id) == "updating")
    front = front_kind(live)
    # Only when every sign agrees: this launch started the game, Steam logged no process for it since,
    # nothing says it runs, and Steam (Big Picture) or the desktop is in front, not some game window.
    not_started = bool(job and job.launched and not job.started_seen and snap["format_ok"] and not running
                       and not updating and front in ("steam", "desktop"))
    return {"known": True, **extra, "running": running, "updating": updating, "steam_running": steam,
            "log_ok": snap["format_ok"], "game_pids": live, "front": front, "not_started": not_started,
            "running_app_id": str(snap["running_id"]) if snap["running_id"] else "",
            "other_game": bool(snap["others"])}


# --------------------------------------------------------------------------
# Starting a game for the Pi (one at a time; a new request replaces the previous one)
# --------------------------------------------------------------------------
_job_lock = threading.Lock()
_job = None


def current_job(app_id: str = ""):
    with _job_lock:
        job = _job
    return job if job and (not app_id or job.app_id == app_id) else None


class Launch(threading.Thread):
    def __init__(self, app_id: str, after_stream: bool):
        super().__init__(daemon=True)
        self.app_id = app_id
        self.after_stream = after_stream and WINDOWS
        self.cancelled = threading.Event()
        self.listening = threading.Event()  # set once the logs are being followed
        self.waiting = self.after_stream
        self.launched = False      # the game was started (or brought forward) by this job
        self.started_seen = False  # Steam logged a process for this game since the request
        self.stream = False if self.after_stream else None
        self.state = "waiting for Steam Link to connect" if self.after_stream else "starting the game"
        self.tails = {}

    def set_state(self, state: str) -> None:
        self.state = state
        note(f"game {self.app_id}: {state}")

    def poll_logs(self) -> tuple:
        """Read what Steam logged since the last look: (a new Steam Link connection started, Steam started a
        new process for this game that isn't a crash or update helper)."""
        connected = game_process = False
        for name, tail in self.tails.items():
            text = tail.new_text()
            if name == "gameprocess_log":
                for match in map(ADD_RE.search, text.splitlines()):
                    if match and match.group(1) == self.app_id:
                        self.started_seen = True
                        if not HELPER_PROGRAM_RE.search(program_name(match.group(3) or "")):
                            game_process = True
            elif STREAM_START_RE.search(text):
                connected = True
        if connected:
            self.stream = True
        return connected, game_process

    def run(self) -> None:
        try:
            if WINDOWS:
                logs = steam_logs()
                self.tails = {name: LogTail(logs / f"{name}.txt")
                              for name in ("streaming_log", "remote_connections", "gameprocess_log")}
            self.listening.set()
            if self.after_stream:
                self.wait_for_stream()
            self.waiting = False
            if self.cancelled.is_set():
                return
            self.start_or_raise()
            if WINDOWS:
                self.watch()
        except Exception as error:  # noqa: BLE001 - a background job must never take the helper down
            self.waiting = False
            self.set_state(f"error: {error!r}")

    def wait_for_stream(self) -> None:
        """Steam writes 'Streaming started to <device>' when Steam Link connects, then opens Big Picture."""
        if steam_alive() is not True:  # Steam Link can't connect before Steam runs; starting the game starts Steam
            self.set_state("Steam isn't running yet, so the game (and Steam) start now")
            return
        open_before = big_picture_open()
        deadline, how = time.monotonic() + STREAM_WAIT, ""
        while not how:
            if self.cancelled.wait(0.5):
                return
            if self.poll_logs()[0]:
                how = "Steam's streaming log"
            elif not open_before and big_picture_open():
                how = "Big Picture opened"
                self.stream = True
            elif time.monotonic() > deadline:
                self.set_state(f"no stream seen within {STREAM_WAIT} s; starting the game anyway")
                return
        self.set_state(f"Steam Link connected ({how}); starting the game once Big Picture is up")
        until = time.monotonic() + BIG_PICTURE_WAIT
        while time.monotonic() < until and not big_picture_open():
            if self.cancelled.wait(0.5):
                return
        self.cancelled.wait(SETTLE)

    def start_or_raise(self) -> None:
        already = running_game_pids(self.app_id) if WINDOWS else []
        self.launched = True
        if already:
            self.started_seen = True
            hwnd, pid = foreground()
            if pid in already:
                self.set_state("the game was already running, in front")
                return
            window = game_window(already)
            if window:
                self.set_state("the game was already running; put it in front" if bring_to_front(window)
                               else "the game was already running; could not put it in front")
                return
        start_game(self.app_id)  # for a game that is already running, Steam just shows it
        self.set_state("started the game" if self.stream is not False
                       else "started the game without seeing Steam Link connect")

    def watch(self) -> None:
        """Remote Play streams the window in front. For two minutes after the game's window first appears (after
        an update, or a long load, that can be minutes after the request), again when Steam starts another
        process for it, and again after any later Steam Link connection (a late or repeated Start Playing), put
        the game back in front if Steam (Big Picture) or the desktop covers it. Anything else in front (maybe the
        game's own launcher) is left alone, and so is everything after those two minutes, when he may be using
        Steam's menu on purpose. The Pi cancels the job when its session ends."""
        began = time.monotonic()
        front_until, tries, found = began + FRONT_WATCH, 0, False
        while not self.cancelled.wait(FRONT_POLL):
            now = time.monotonic()
            seen_before = self.started_seen
            connected, game_process = self.poll_logs()
            if connected:
                self.set_state("Steam Link connected; making sure the game is in front")
            elif game_process and not seen_before:
                self.set_state("the game started; making sure it stays in front")
            if connected or game_process:
                front_until, tries = now + FRONT_WATCH, 0
            if now - began > JOB_LIFETIME:
                return
            looking = not found and now - began < SHOW_WAIT  # its window hasn't appeared yet: keep looking for it
            if tries >= FRONT_FIXES or (now > front_until and not looking):
                continue
            pids = running_game_pids(self.app_id)
            kind = front_kind(pids) if pids else ""
            window = game_window(pids) if pids and kind != "game" else None
            if not found and (kind == "game" or window):  # on screen, not just a process: its two minutes start
                found = True
                front_until = max(front_until, now + FRONT_WATCH)
            if now > front_until or kind not in ("steam", "desktop") or not window:
                continue
            tries += 1
            self.set_state(f"put the game back in front of {kind}" if bring_to_front(window)
                           else f"could not put the game in front of {kind}")


def game_window(pids: list):
    """A visible, titled window of the game's processes."""
    return next((hwnd for hwnd, pid, _, title in windows() if pid in pids and title), None)


def start_launch(app_id: str, after_stream: bool) -> Launch:
    global _job
    with _job_lock:
        if _job and _job.app_id == app_id and _job.is_alive() and _job.waiting:
            return _job  # the same game is already waiting for Steam Link (a double click)
        if _job:
            _job.cancelled.set()
        _job = Launch(app_id, after_stream)
        job = _job
    note(f"game {app_id}: launch requested" + (" (after Steam Link connects)" if job.after_stream else ""))
    job.start()
    return job


def cancel_launch(app_id: str) -> bool:
    """The Pi's session ended: don't start a game that is still waiting for Steam Link, and stop watching.
    A game that already started is left alone."""
    job = current_job(app_id)
    if not job or not job.is_alive():
        return False
    job.cancelled.set()
    note(f"game {app_id}: cancelled by the Pi" + (" before it started" if job.waiting else ""))
    return True


# Keys Lesson Gate may ask for to pause a game before Steam Link is closed.
WINDOWS_KEYS = {"esc": 0x1B, "p": 0x50, "space": 0x20, "enter": 0x0D, "pause": 0x13}
XDOTOOL_KEYS = {"esc": "Escape", "p": "p", "space": "space", "enter": "Return", "pause": "Pause"}


def press_key(key: str) -> bool:
    """Press one key in whatever window has focus (the game)."""
    if WINDOWS:
        import ctypes
        vk = WINDOWS_KEYS[key]
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # key up
        return True
    if shutil.which("xdotool"):
        subprocess.run(["xdotool", "key", XDOTOOL_KEYS[key]], check=False)
        return True
    return False


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code, message, **extra):
        body = json.dumps({"message": message, **extra}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not TOKEN or not hmac.compare_digest(supplied, TOKEN):
            return self._reply(403, "denied")
        if self.path == "/ping":  # lets the parent dashboard test the connection
            return self._reply(200, "ok", computer=platform.node(), version=VERSION)
        if self.path not in ("/launch", "/pause", "/status", "/cancel"):
            return self._reply(404, "not found")
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 1024)
            body = json.loads(self.rfile.read(length))
            if self.path == "/pause":
                key = str(body["key"])
                if key not in WINDOWS_KEYS:
                    return self._reply(400, "bad key")
                pressed = press_key(key)
                return self._reply(200 if pressed else 501, "pressed" if pressed else "unsupported")
            app_id = str(body["app_id"])
            after_stream = body.get("after_stream") is True
        except (ValueError, KeyError, TypeError, AttributeError):
            return self._reply(400, "bad request")
        if not re.fullmatch(r"\d{1,10}", app_id):
            return self._reply(400, "bad app id")
        app_id = str(int(app_id))  # '0440' is Steam's 'AppID 440' in its logs and registry
        if self.path == "/status":
            try:
                return self._reply(200, "ok", **game_status(app_id))
            except Exception as error:  # noqa: BLE001 - answer "can't tell" rather than nothing
                note(f"status of game {app_id} failed: {error!r}")
                return self._reply(200, "ok", known=False, version=VERSION)
        if self.path == "/cancel":
            return self._reply(200, "cancelled" if cancel_launch(app_id) else "nothing to cancel")
        job = start_launch(app_id, after_stream)
        self._reply(200, "started", mode="after_stream" if job.after_stream else "now")

    def log_message(self, fmt, *args):
        if sys.stderr:  # None when started windowless with pythonw/pyw
            sys.stderr.write("helper: " + fmt % args + "\n")


class Server(ThreadingHTTPServer):
    # On Windows, a copy of the helper listening on the port must be the only one: SO_REUSEADDR (which older
    # helpers set) lets a second copy listen next to one that set nothing, each request then reaching either.
    # SO_EXCLUSIVEADDRUSE stops any later copy. The price: after a restart Windows can keep the port for up to
    # about two minutes (connections in TIME_WAIT), so listen() keeps trying for a while.
    allow_reuse_address = not WINDOWS

    def server_bind(self):
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)  # Windows only
        if WINDOWS and exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


def listen(port: int) -> Server:
    """The server on this port, waiting up to BIND_WAIT seconds for it to be free. Raises OSError after that."""
    deadline, told = time.monotonic() + BIND_WAIT, False
    while True:
        try:
            return Server(("0.0.0.0", port), Handler)
        except OSError as error:
            if time.monotonic() >= deadline:
                raise
            if not told:
                note(f"port {port} is still taken ({error}); trying again for up to {BIND_WAIT // 60} minutes")
                told = True
            time.sleep(min(2, max(0.1, deadline - time.monotonic())))


def main() -> None:
    if len(TOKEN) < 16:
        note("not started: STEAM_HOST_TOKEN is missing or shorter than 16 characters")
        sys.exit("Set STEAM_HOST_TOKEN to a random value of at least 16 characters.")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    try:
        server = listen(port)
    except OSError as error:
        note(f"not started: port {port} is in use. Is another copy of the helper still running? "
             f"End it (Task Manager: pythonw.exe, or End the scheduled task) and start this one again. ({error})")
        sys.exit(f"Port {port} is in use: {error}")
    print(f"Lesson Gate helper {VERSION} listening on port {port}")
    note(f"helper version {VERSION} started on port {port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
