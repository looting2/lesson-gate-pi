"""Lesson Gate screen-time guard. Started by scripts/kiosk.sh on the Pi (standard library only).

Every 15 seconds it tells Lesson Gate whether Steam Link is running. Lesson Gate counts
reward time from these check-ins and answers with what to do:
  warn -> say "Five minutes left" through the speakers/headphones
  stop -> say "Time is up", then close Steam Link (games) or Chromium (YouTube, websites).
          The kiosk loop reopens Chromium on the Lesson Gate screen.
It also starts Steam Link when the child picks a game (it checks for that every second) and presses
Start Playing for him. During a game it asks Lesson Gate every 5 seconds whether the game has ended
on the gaming PC; when it has, it closes Steam Link so the reward chooser comes back.
Steam Link's output and the guard's notes go to data/steamlink.log (Parent > Games > View Steam Link log).
"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import virtual_keyboard  # scripts/virtual_keyboard.py, next to this file
except ImportError:  # loaded from the repository's folder (the tests)
    from scripts import virtual_keyboard

APP_DIR = Path(__file__).resolve().parent.parent
URL = os.environ.get("LESSON_GATE_URL", "http://127.0.0.1:8000/").rstrip("/")
PROFILE_DIR = os.environ.get("LESSON_GATE_PROFILE", str(Path.home() / ".config/lesson-gate-chromium"))
INTERVAL = float(os.environ.get("LESSON_GATE_GUARD_INTERVAL", "15"))
GAME_CHECK_INTERVAL = 5  # seconds between "has the game ended?" checks
APP_WAIT = 120           # seconds to wait for Steam Link's own program (its launcher may download an update)
CLOSE_WAIT = 3           # seconds between asking Steam Link to close and forcing it
# Steam Link's TV-remote helpers. One can be left running after Steam Link closes; it doesn't count as running.
HELPERS = {"steamlink-cec", "cec-client"}
LAUNCHER_SCRIPTS = {"steamlink", "steamlink.sh", "steamlinkdeps"}  # /usr/bin/steamlink and the scripts it runs
SHELLS = {"bash", "sh", "dash"}
GENERIC = SHELLS | {"env", "flatpak", "sudo", "nice", "nohup", "setsid", "stdbuf", "exec"}
# Steam Link's own log of the stream (where it is depends on its version); "Starting Streaming" = connected.
CLIENT_LOGS = (Path("/tmp/streaming_client.log"),
               Path.home() / ".local/share/Valve Corporation/SteamLink/streaming_client.log")
STREAM_SIGNS = ("Starting Streaming", "Got control packet")
GROUP_FILE = Path(os.environ.get("XDG_RUNTIME_DIR") or APP_DIR / "data") / "lesson-gate-steamlink.pgid"
PROC = os.path.isdir("/proc/self")  # Linux: processes are found by their program file
VERSION = 2  # sent with each check-in; the dashboard asks for a restart while an older guard still runs


def env_value(name: str, default: str) -> str:
    """Read one value from the app's .env (the guard runs outside systemd)."""
    try:
        for line in (APP_DIR / ".env").read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == name:
                return value.strip().strip('"').strip("'") or default
    except OSError:
        pass
    return os.environ.get(name, default)


STEAMLINK_COMMAND = shlex.split(env_value("STEAMLINK_COMMAND", "steamlink")) or ["steamlink"]
STEAMLINK = os.path.basename(STEAMLINK_COMMAND[0])
STEAMLINK_LOG = APP_DIR / "data" / "steamlink.log"
_log_lock = threading.Lock()
_close_lock = threading.Lock()
_launcher = None  # the Steam Link we started (kept so it is reaped when it exits)
_launches = 0     # how many times it was started (a Start Playing press belongs to one of them)
_group = None     # its process group: everything Steam Link starts stays in it
_last_check = {"at": 0.0, "reply": {}}
_last_beat = {"steam": None}  # what the last check-in reported
IDLE_FLAG = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "lesson-gate-idle"
_screen = {"off": False, "warned": False}  # Lesson Gate's latest answer about the game on the PC


def note(text: str) -> None:
    """A line in data/steamlink.log, which parents can read from the dashboard."""
    with _log_lock:
        try:
            STEAMLINK_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(STEAMLINK_LOG, "a") as log:
                log.write(f"{time.strftime('%H:%M:%S')} guard: {text}\n")
        except OSError:
            pass


def say(text: str) -> None:
    """Speak in the voice chosen in the dashboard (Lesson Gate makes the audio); fall back to espeak-ng."""
    player = next((p for p in ("pw-play", "paplay", "aplay") if shutil.which(p)), None)
    try:
        query = urllib.parse.urlencode({"text": text})
        with urllib.request.urlopen(f"{URL}/kiosk/say?{query}", timeout=30) as response:
            audio = response.read()
        if player and audio:
            path = Path(tempfile.gettempdir()) / "lesson-gate-say.wav"
            path.write_bytes(audio)
            subprocess.Popen([player, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    except (OSError, ValueError):
        pass
    if shutil.which("espeak-ng"):
        subprocess.Popen(["espeak-ng", "-s", "140", "--", text],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running(name: str) -> bool:
    """Command-line match (ignoring case), used where /proc is not available."""
    return subprocess.run(["pgrep", "-f", "-i", "--", name], stdout=subprocess.DEVNULL).returncode == 0


# --------------------------------------------------------------------------
# Finding Steam Link. Its launcher (/usr/bin/steamlink) runs ~/.local/share/SteamLink/steamlink.sh, which
# runs the real program ~/.local/share/SteamLink/bin/shell: a process called just "shell", so a command-line
# search for "steamlink" can miss it. Processes are matched by program file, command line and process group.
# --------------------------------------------------------------------------
def processes() -> list:
    """This user's processes (not the guard itself): pid, pgid, name, exe (program file) and argv."""
    found, me = [], os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit() or int(entry) == me:
            continue
        pid = int(entry)
        try:
            exe = os.readlink(f"/proc/{pid}/exe")  # fails for other users' processes, kernel threads and zombies
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = [arg.decode(errors="replace") for arg in f.read().split(b"\0") if arg]
            with open(f"/proc/{pid}/comm") as f:
                name = f.read().strip()
            pgid = os.getpgid(pid)
        except (OSError, ValueError):
            continue
        found.append({"pid": pid, "pgid": pgid, "name": name, "exe": exe.removesuffix(" (deleted)"), "argv": argv})
    return found


def is_helper(p: dict) -> bool:
    names = {p["name"].lower(), os.path.basename(p["exe"]).lower()}
    if p["argv"]:
        names.add(os.path.basename(p["argv"][0]).lower())
    return bool(names & HELPERS)


def custom_name() -> str:
    """The program name of a STEAMLINK_COMMAND other than the Raspberry Pi package's launcher, if it names
    Steam Link (contains "steam"). Never a generic one like bash, flatpak or timeout: matching that would catch
    unrelated programs. A command like that is found through the process group it was started in."""
    name = STEAMLINK.lower()
    return name if name != "steamlink" and "steam" in name and name not in GENERIC else ""


def script_of(argv: list) -> str:
    """For a shell or Python process, the script it runs: its first argument that isn't an option."""
    return os.path.basename(next((arg for arg in argv[1:] if not arg.startswith("-")), "")).lower()


def is_steamlink_program(p: dict) -> bool:
    """A program file in a SteamLink folder or named steamlink... (its real program is
    ~/.local/share/SteamLink/bin/shell, a process called just "shell")."""
    exe = p["exe"].lower()
    return "/steamlink/" in exe or os.path.basename(exe).startswith("steamlink")


def is_steamlink(p: dict) -> bool:
    """Steam Link's own programs, or a shell running one of its launcher scripts (/usr/bin/steamlink,
    .../SteamLink/steamlink.sh, steamlinkdeps). An editor, pager or grep that merely mentions Steam Link
    doesn't count."""
    if is_steamlink_program(p):
        return True
    # The process name is the script's own while its interpreter starts ('#!/usr/bin/env bash': env runs first).
    names = {p["name"].lower()}
    if p["argv"]:
        first = os.path.basename(p["argv"][0]).lower()
        names.add(first)
        if first in SHELLS or first.startswith("python"):
            names.add(script_of(p["argv"]))
    return bool(names & (LAUNCHER_SCRIPTS | ({custom_name()} - {""})))


def launched_group(procs: list) -> int:
    """The process group Steam Link was started in (equal to its launcher's process id), while any of it runs.
    Remembered in a file, so a restarted guard can still close it. Dropped when nothing in it is Steam Link's
    (a stale or wrong number must never make the guard signal other programs)."""
    global _group
    if _group is None:
        try:
            _group = int(GROUP_FILE.read_text())
        except (OSError, ValueError):
            _group = 0
    launcher = _launcher
    if _group and launcher is not None and launcher.pid == _group and launcher.poll() is None:
        # The Steam Link this guard started still runs (unreaped, so its number can't be reused): the group is
        # its own, even in a moment no member looks like Steam Link yet, or in a list read before it started.
        return _group
    if _group:
        ours = os.path.basename(STEAMLINK_COMMAND[0]).lower()
        members = [p for p in procs if p["pgid"] == _group]
        if _group <= 1 or _group == os.getpgid(0) or not any(
                is_steamlink(p) or is_helper(p) or (p["argv"] and os.path.basename(p["argv"][0]).lower() == ours)
                or script_of(p["argv"]) == ours for p in members):
            forget_group()
    return _group


def remember_group(pgid: int) -> None:
    global _group
    _group = pgid
    try:
        GROUP_FILE.parent.mkdir(parents=True, exist_ok=True)
        GROUP_FILE.write_text(str(pgid))
    except OSError:
        pass


def forget_group() -> None:
    global _group
    _group = 0
    try:
        GROUP_FILE.unlink()
    except OSError:
        pass


def steamlink_processes(procs=None) -> list:
    """Steam Link's processes. In the guard's own process group (the kiosk, its launcher script) only Steam
    Link's own program files count, and never the program that started the guard."""
    procs = processes() if procs is None else procs
    mine, parent = os.getpgid(0), os.getppid()
    group = launched_group(procs)
    return [p for p in procs if p["pid"] != parent and (is_steamlink_program(p) or (
        p["pgid"] != mine and (is_steamlink(p) or (group and p["pgid"] == group))))]


def steamlink_running(procs=None) -> bool:
    """Steam Link (or its launcher, e.g. while it downloads an update) is running. Left-over helpers don't count."""
    if not PROC:
        return running(STEAMLINK)
    return any(not is_helper(p) for p in steamlink_processes(procs))


def steamlink_app_up(procs=None) -> bool:
    """Steam Link's own program runs (not just its launcher script)."""
    return any(is_steamlink_program(p) and not is_helper(p) for p in steamlink_processes(procs))


def describe(procs: list) -> str:
    return ", ".join(f"{p['name']} ({p['pid']})" for p in procs) or "nothing"


def send(procs: list, group: int, sig: int) -> None:
    if group and group > 1 and group != os.getpgid(0):
        try:
            os.killpg(group, sig)
        except OSError:
            pass
    for p in procs:
        try:
            os.kill(p["pid"], sig)
        except OSError:
            pass


def close_steamlink(reason: str) -> None:
    """Close Steam Link and everything it started: ask it to close, then force it after 3 seconds."""
    with _close_lock:
        if not PROC:
            subprocess.run(["pkill", "-f", "-i", "--", STEAMLINK])
            return
        procs = processes()
        targets = steamlink_processes(procs)
        if not targets:
            return
        group = launched_group(procs)
        pids = {p["pid"] for p in targets}
        note(f"closing Steam Link ({reason}): {describe(targets)}")
        send(targets, group, signal.SIGTERM)
        left, deadline = targets, time.monotonic() + CLOSE_WAIT
        while left and time.monotonic() < deadline:
            time.sleep(0.25)
            left = [p for p in steamlink_processes() if p["pid"] in pids or (group and p["pgid"] == group)]
        if left:
            note(f"Steam Link did not close by itself; forcing {describe(left)}")
            send(left, group, signal.SIGKILL)
        if _group == group:
            forget_group()


# --------------------------------------------------------------------------
# Starting Steam Link and pressing Start Playing
# --------------------------------------------------------------------------
def stock_steamlink() -> bool:
    """The Raspberry Pi package's launcher, whose program lives in ~/.local/share/SteamLink."""
    return os.path.basename(STEAMLINK_COMMAND[0]) == "steamlink"


def client_log_sizes() -> dict:
    sizes = {}
    for path in CLIENT_LOGS:
        try:
            sizes[path] = path.stat().st_size
        except OSError:
            sizes[path] = 0
    return sizes


def stream_started(sizes: dict) -> bool:
    """Has Steam Link logged a stream since `sizes` was taken (e.g. he pressed Start Playing himself)?"""
    for path, start in sizes.items():
        try:
            with open(path, "rb") as log:
                log.seek(0, 2)
                log.seek(start if log.tell() >= start else 0)  # a new, shorter log: read it all
                text = log.read(1_000_000).decode(errors="replace")
        except OSError:
            continue
        if any(sign in text for sign in STREAM_SIGNS):
            return True
    return False


def launch_steamlink(request: dict) -> None:
    """Start Steam Link from here, inside the desktop session, so it has the same environment as when a
    person starts it. Its output goes to data/steamlink.log (viewable from the parent dashboard)."""
    global _launcher, _launches
    with _close_lock:  # never while Steam Link is still being closed
        procs = processes() if PROC else None
        if steamlink_running(procs):
            note("Steam Link is already open; not starting it again")
            return
        leftovers = steamlink_processes(procs) if PROC else []
        if leftovers:  # e.g. a TV-remote helper an earlier Steam Link left running
            note(f"closing what an earlier Steam Link left running: {describe(leftovers)}")
            send(leftovers, launched_group(procs), signal.SIGTERM)
            forget_group()
        STEAMLINK_LOG.parent.mkdir(parents=True, exist_ok=True)
        sizes = client_log_sizes()
        with _log_lock:
            if STEAMLINK_LOG.exists() and STEAMLINK_LOG.stat().st_size > 200_000:
                STEAMLINK_LOG.write_text(STEAMLINK_LOG.read_text(errors="replace")[-50_000:])
            with open(STEAMLINK_LOG, "a") as log:
                log.write(f"\n--- {time.ctime()}: starting {' '.join(STEAMLINK_COMMAND)}\n")
                log.flush()
                try:
                    _launcher = subprocess.Popen(STEAMLINK_COMMAND, stdout=log, stderr=subprocess.STDOUT,
                                                 start_new_session=True)
                except OSError as error:
                    log.write(f"Steam Link could not start: {error}\n")
                    return
        remember_group(_launcher.pid)  # start_new_session: its process group id is its process id
        _launches += 1
        launch = _launches
    if request.get("autostart"):
        threading.Thread(target=press_start_playing, args=(float(request.get("delay") or 6), sizes, launch),
                         daemon=True).start()


def game_session_open() -> bool:
    """Lesson Gate still has the game session open (True when it doesn't answer: it may be restarting)."""
    try:
        with urllib.request.urlopen(URL + "/kiosk/mode", timeout=5) as response:
            return json.load(response).get("mode") == "game"
    except (OSError, ValueError, AttributeError):
        return True


def press_start_playing(delay: float, sizes=None, launch=None) -> None:
    """Steam Link opens on its home screen with Start Playing highlighted: press Enter for him. First wait for
    Steam Link's own program (after any update download), then give its screen `delay` seconds to appear.
    Not if the stream has already started: wtype's Enter would reach the gaming PC as Escape. Only for the
    Steam Link started as `launch` (a later one has its own press), and only while the game session is open."""
    began = time.monotonic()

    def replaced() -> bool:
        if launch is not None and launch != _launches:
            note("Steam Link was started again since, so this Start Playing press is dropped")
            return True
        return False

    if PROC and stock_steamlink():
        while not steamlink_app_up():
            if replaced():
                return
            if not steamlink_running():
                note("Steam Link closed before its screen appeared; Start Playing not pressed")
                return
            if time.monotonic() - began > APP_WAIT:
                note(f"Steam Link's screen did not appear within {APP_WAIT} s; Start Playing not pressed")
                return
            time.sleep(0.5)
        note(f"Steam Link is up after {time.monotonic() - began:.0f} s ({describe(steamlink_processes())}); "
             f"pressing Start Playing in {delay:.0f} s")
    time.sleep(delay)
    if replaced():
        return
    if not steamlink_running():
        note("Steam Link closed; Start Playing not pressed")
        return
    if (sizes is not None and stream_started(sizes)) or pc_saw_stream():
        note("Steam Link is already streaming, so Enter is not pressed")
        return
    if not game_session_open():
        note("the game session has ended, so Start Playing is not pressed")
        return
    problem = virtual_keyboard.press_enter()  # a real Enter key (wtype's reaches Steam Link as Escape)
    note(f"could not press Start Playing: {problem}" if problem else "pressed Enter on Start Playing")
    if PROC:
        time.sleep(10)
        note(f"Steam Link processes 10 s later: {describe(steamlink_processes())}")


def check_launch_request() -> dict:
    with urllib.request.urlopen(URL + "/kiosk/launch", timeout=5) as response:
        return json.load(response)


# --------------------------------------------------------------------------
# Back to Lesson Gate when the game ends
# --------------------------------------------------------------------------
def check_game() -> dict:
    with urllib.request.urlopen(URL + "/kiosk/game-check", timeout=20) as response:
        return json.load(response)


def pc_saw_stream() -> bool:
    """The gaming PC's helper (version 3) saw Steam Link connect, in Lesson Gate's last answer (at most 15 s old)."""
    return time.monotonic() - _last_check["at"] < 15 and _last_check["reply"].get("stream") is True


def game_check_once(last: str) -> str:
    """Has the game ended on the gaming PC? (Lesson Gate asks the PC's helper.) If so, close Steam Link, and
    the kiosk reopens on the reward chooser. Notes what the PC says when it changes; returns that note."""
    try:
        reply = check_game()
    except (OSError, ValueError):
        return last  # Lesson Gate restarting; try again next time
    if not isinstance(reply, dict):
        return last
    _last_check.update(at=time.monotonic(), reply=reply)
    if reply.get("note") and reply["note"] != last:
        note("gaming PC: " + reply["note"])
    if reply.get("action") == "close":
        close_steamlink(reply.get("reason") or "the game ended")
        if reply.get("say"):
            say(reply["say"])
    return reply.get("note") or ""


def watch_game() -> None:
    """Every 5 seconds, in its own thread (the PC may be slow to answer)."""
    last = ""
    while True:
        time.sleep(GAME_CHECK_INTERVAL)
        try:
            last = game_check_once(last)
        except Exception as error:  # noqa: BLE001 - keep watching whatever happens
            note(f"game check failed: {error!r}")


def main() -> None:
    global _launcher
    threading.Thread(target=watch_game, daemon=True).start()
    last_beat = 0.0
    while True:
        try:  # every second: did the child just start a game?
            request = check_launch_request()
            if request.get("launch"):
                launch_steamlink(request)
        except (OSError, ValueError):
            pass
        if _launcher is not None and _launcher.poll() is not None:
            _launcher = None  # it exited (its program may still run): reaped
        if time.monotonic() - last_beat >= INTERVAL:
            last_beat = time.monotonic()
            beat_once()
        time.sleep(1)


def input_idle_seconds() -> float:
    """How long the keyboard and mouse have been quiet (scripts/screen_idle.sh, run by swayidle); 0 when in use."""
    try:
        return max(0.0, time.time() - float(IDLE_FLAG.read_text().strip()))
    except (OSError, ValueError):
        return 0.0


def set_screen(on: bool) -> None:
    if not shutil.which("wlopm"):
        if not _screen["warned"]:
            note("the screen can't sleep: wlopm is not installed (sudo apt install -y swayidle wlopm)")
            _screen["warned"] = True
        return
    subprocess.run(["wlopm", "--on" if on else "--off", "*"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=10, check=False)
    _screen["off"] = not on
    note("screen on" if on else "screen off: no keyboard or mouse for a while")


def manage_screen(reply: dict) -> None:
    """Turn the screen off after the chosen quiet time when Lesson Gate allows it (only on its own screen: no
    reward open, not night time, not maintenance); back on when that changes, e.g. night time starts.
    Any key or mouse move turns it on through swayidle."""
    idle = input_idle_seconds()
    if _screen["off"] and idle == 0:
        _screen["off"] = False  # woken by the keyboard or mouse
    try:
        after = float(reply.get("screen_sleep_after") or 0)
    except (TypeError, ValueError):
        after = 0
    allowed = reply.get("screen_sleep_ok") is True
    if allowed and after and idle >= after and not _screen["off"]:
        set_screen(False)
    elif _screen["off"] and not (allowed and after):
        set_screen(True)


def heartbeat(steam: bool) -> dict:
    request = urllib.request.Request(
        URL + "/kiosk/heartbeat", data=json.dumps({"steamlink_running": steam, "guard": VERSION}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def stop(reply: dict) -> None:
    say(reply.get("say") or "Time is up. Great job today!")
    time.sleep(float(reply.get("delay") or 0))  # lets the game's pause key land first
    if reply.get("service") == "games":
        close_steamlink("reward time is over or rewards were paused")
    else:
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={PROFILE_DIR}"])


def beat_once() -> None:
    """Every 15 seconds: report to Lesson Gate and act on its answer."""
    global STEAMLINK
    procs = processes() if PROC else None
    steam = steamlink_running(procs)
    if steam != _last_beat["steam"]:  # in the log, so a session that stays open (or closes) can be explained
        note("Steam Link is running: " + describe(steamlink_processes(procs)) if steam and PROC
             else "Steam Link is running" if steam else "Steam Link is not running")
        _last_beat["steam"] = steam
    if PROC and not steam and steamlink_processes(procs):  # Steam Link has closed but left a helper running
        close_steamlink("it had closed, but left a helper running")
    try:
        reply = heartbeat(steam)
    except (OSError, ValueError):
        return  # Lesson Gate restarting; try again next time
    name = reply.get("steamlink_process")  # Lesson Gate knows the configured command
    if isinstance(name, str) and name and not STEAMLINK.startswith(name):  # (an older one sent 15 letters)
        STEAMLINK = name
    if isinstance(reply.get("announce"), str) and reply["announce"]:  # e.g. "Ten minutes until bedtime."
        say(reply["announce"][:200])
    if reply.get("action") == "warn":
        say("Five minutes left.")
    elif reply.get("action") == "stop":
        stop(reply)
    elif reply.get("action") == "maintenance":  # close only the kiosk browser (its own profile)
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={PROFILE_DIR}"])
    if reply.get("close_steamlink"):  # no game session is open, but Steam Link is
        close_steamlink("no game is open")
    try:
        manage_screen(reply)
    except (OSError, subprocess.SubprocessError) as error:
        note(f"screen sleep failed: {error!r}")
    if reply.get("hide_kiosk"):  # a game is streaming: keep the kiosk browser out of its way
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={PROFILE_DIR}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
