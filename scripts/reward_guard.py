"""Lesson Gate screen-time guard. Started by scripts/kiosk.sh on the Pi (standard library only).

Every 15 seconds it tells Lesson Gate whether Steam Link is running. Lesson Gate counts
reward time from these check-ins and answers with what to do:
  warn -> say "Five minutes left" through the speakers/headphones
  stop -> say "Time is up", then close Steam Link (games) or Chromium (YouTube, websites).
          The kiosk loop reopens Chromium on the Lesson Gate screen.
"""
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
URL = os.environ.get("LESSON_GATE_URL", "http://127.0.0.1:8000/").rstrip("/")
PROFILE_DIR = os.environ.get("LESSON_GATE_PROFILE", str(Path.home() / ".config/lesson-gate-chromium"))
INTERVAL = float(os.environ.get("LESSON_GATE_GUARD_INTERVAL", "15"))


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
    """Match the name anywhere in the command line, ignoring case: Steam Link's real program may be a
    launcher script plus a differently named binary, so an exact name match is not reliable."""
    return subprocess.run(["pgrep", "-f", "-i", "--", name], stdout=subprocess.DEVNULL).returncode == 0


def heartbeat(steam: bool) -> dict:
    request = urllib.request.Request(
        URL + "/kiosk/heartbeat", data=json.dumps({"steamlink_running": steam}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def stop(reply: dict) -> None:
    say(reply.get("say") or "Time is up. Great job today!")
    time.sleep(float(reply.get("delay") or 0))  # lets the game's pause key land first
    if reply.get("service") == "games":
        subprocess.run(["pkill", "-f", "-i", "--", STEAMLINK])
    else:
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={PROFILE_DIR}"])


def launch_steamlink(request: dict) -> None:
    """Start Steam Link from here, inside the desktop session, so it has the same environment as when a
    person starts it. Its output goes to data/steamlink.log (viewable from the parent dashboard)."""
    if running(STEAMLINK):
        return
    STEAMLINK_LOG.parent.mkdir(parents=True, exist_ok=True)
    if STEAMLINK_LOG.exists() and STEAMLINK_LOG.stat().st_size > 200_000:
        STEAMLINK_LOG.write_text(STEAMLINK_LOG.read_text(errors="replace")[-50_000:])
    log = open(STEAMLINK_LOG, "a")
    log.write(f"\n--- {time.ctime()}: starting {' '.join(STEAMLINK_COMMAND)}\n")
    log.flush()
    subprocess.Popen(STEAMLINK_COMMAND, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    if request.get("autostart"):
        threading.Thread(target=press_start_playing, args=(float(request.get("delay") or 6),), daemon=True).start()


def press_start_playing(delay: float) -> None:
    """Steam Link opens on its home screen with Start Playing highlighted: press Enter for him."""
    time.sleep(delay)
    if running(STEAMLINK) and shutil.which("wtype"):
        subprocess.run(["wtype", "-k", "Return"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def check_launch_request() -> dict:
    with urllib.request.urlopen(URL + "/kiosk/launch", timeout=5) as response:
        return json.load(response)


def main() -> None:
    last_beat = 0.0
    while True:
        try:  # every second: did the child just start a game?
            request = check_launch_request()
            if request.get("launch"):
                launch_steamlink(request)
        except (OSError, ValueError):
            pass
        if time.monotonic() - last_beat >= INTERVAL:
            last_beat = time.monotonic()
            beat_once()
        time.sleep(1)


def beat_once() -> None:
    """Every 15 seconds: report to Lesson Gate and act on its answer."""
    global STEAMLINK
    try:
        reply = heartbeat(running(STEAMLINK))
    except (OSError, ValueError):
        return  # Lesson Gate restarting; try again next time
    STEAMLINK = reply.get("steamlink_process") or STEAMLINK  # Lesson Gate knows the configured command
    if reply.get("action") == "warn":
        say("Five minutes left.")
    elif reply.get("action") == "stop":
        stop(reply)
    elif reply.get("action") == "maintenance":  # close only the kiosk browser (its own profile)
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={PROFILE_DIR}"])
    if reply.get("hide_kiosk"):  # a game is streaming: keep the kiosk browser out of its way
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={PROFILE_DIR}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
