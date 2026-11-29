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


STEAMLINK = os.path.basename((shlex.split(env_value("STEAMLINK_COMMAND", "steamlink")) or ["steamlink"])[0])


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


def main() -> None:
    global STEAMLINK
    while True:
        try:
            reply = heartbeat(running(STEAMLINK))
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
        except (OSError, ValueError):
            pass  # Lesson Gate restarting; try again next time
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
