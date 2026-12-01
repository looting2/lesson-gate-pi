"""Lesson Gate's updater: runs when the parent presses Update (or Restart the Pi) in the dashboard.

The dashboard only writes a one-word request ("update" or "reboot") to data/update-request. A systemd path
unit (lesson-gate-update.path, installed once by scripts/install_updater.sh) notices the file and starts this
script as the same user as Lesson Gate, in its own service, so restarting Lesson Gate can't cut the update
off. It runs ./update.sh (backup, fetch from GitHub, packages, database), restarts Lesson Gate, and checks
that it answers. If the update fails or the new version doesn't start, it goes back to the version that was
there before and restarts that. What happened is written to data/update-status.json (read by the
dashboard) and data/update.log. Standard library only; it never takes instructions from the request file
beyond those two words.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("LESSON_GATE_UPDATE_DIR") or ROOT / "data")
REQUEST = DATA / "update-request"
STATUS = DATA / "update-status.json"
LOG = DATA / "update.log"
SERVICE = "lesson-gate"
APP_URL = "http://127.0.0.1:8000/"
START_WAIT = 60  # seconds for Lesson Gate to answer after a restart
# Files that only take effect after a restart of the Pi (the kiosk session), or that need a setup command.
REBOOT_FILES = ("scripts/kiosk.sh", "kiosk_loop.sh", "scripts/screen_idle.sh", "scripts/resume_kiosk.sh")
SETUP_FILES = ("install_pi.sh", "scripts/install_kiosk.sh", "scripts/install_updater.sh",
               "scripts/allow_virtual_keyboard.sh", "scripts/lesson-gate.service",
               "scripts/lesson-gate-update.service", "scripts/lesson-gate-update.path")


def log(text: str) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")


def write_status(**fields) -> None:
    fields["at"] = time.time()
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(fields), encoding="utf-8")
    tmp.replace(STATUS)


def run(args: list, timeout: int = 1800) -> int:
    """Run a command in the app folder, with its output in the log. Returns its exit code."""
    log("$ " + " ".join(args))
    try:
        with open(LOG, "a", encoding="utf-8") as out:
            return subprocess.run(args, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, timeout=timeout).returncode
    except (OSError, subprocess.SubprocessError) as error:
        log(f"could not run it: {error}")
        return 1


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=120).stdout.strip()


def systemctl(*args: str) -> int:
    """Restart Lesson Gate or the Pi: allowed without a password by /etc/sudoers.d/lesson-gate-update."""
    return run(["sudo", "-n", shutil.which("systemctl") or "/usr/bin/systemctl", *args], timeout=120)


def answering() -> bool:
    deadline = time.monotonic() + START_WAIT
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(APP_URL, timeout=5) as reply:
                if reply.status < 500:
                    return True
        except Exception:  # noqa: BLE001 - still starting
            pass
        time.sleep(2)
    return False


def go_back(old: str) -> bool:
    """Return to the version that was there before, and start it. True when it answers again."""
    log(f"Going back to {old[:7]}")
    run(["git", "reset", "--hard", old])
    run([str(ROOT / ".venv/bin/pip"), "install", "-r", "requirements.txt"])
    systemctl("restart", SERVICE)
    return answering()


def update() -> None:
    old = git("rev-parse", "HEAD")
    write_status(state="running", old=old[:7])
    log(f"Update started (now on {old[:7]})")
    code = run(["./update.sh", "--no-restart"])
    new = git("rev-parse", "HEAD")
    if code != 0:
        back = go_back(old) if new and new != old else True
        write_status(state="failed", old=old[:7], new=new[:7], running=back,
                     message="The update didn't finish, so nothing changed." if back else
                     "The update didn't finish, and Lesson Gate didn't start again. Look at the log.")
        log("Update failed")
        return
    if systemctl("restart", SERVICE) != 0 or not answering():
        back = go_back(old) if new != old else False
        write_status(state="failed", old=old[:7], new=new[:7], running=back,
                     message="The new version didn't start, so we went back to the old one." if back else
                     "Lesson Gate didn't start after the update. Look at the log.")
        log("The new version didn't start")
        return
    changed = git("diff", "--name-only", old, new).splitlines() if new != old else []
    write_status(state="done", old=old[:7], new=new[:7], running=True,   # recorded before the last step
                 reboot=any(f in REBOOT_FILES for f in changed),
                 setup=any(f in SETUP_FILES for f in changed))
    log(f"Updated to {new[:7]}" if new != old else "Already up to date")
    run(["./update.sh", "--stop-guard"])  # the kiosk restarts the screen-time guard with the new code


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    try:
        action = REQUEST.read_text(encoding="utf-8").strip()
    except OSError:
        return
    REQUEST.unlink(missing_ok=True)  # first, so a failed run doesn't start again and again
    LOG.write_text("", encoding="utf-8")
    if action == "reboot":
        write_status(state="rebooting")
        log("Restarting the Pi")
        systemctl("reboot")
    elif action == "update":
        def stopped(signum, _frame):  # systemd stopping it part-way: leave a result, never "running"
            log(f"Stopped part-way (signal {signum})")
            write_status(state="failed", running=None,
                         message="The update was stopped part-way. Look at the log, then try again.")
            sys.exit(1)
        signal.signal(signal.SIGTERM, stopped)
        signal.signal(signal.SIGHUP, stopped)
        try:
            update()
        except Exception as error:  # noqa: BLE001 - always leave a status behind
            log(f"Unexpected problem: {error!r}")
            write_status(state="failed", running=False, message="Something unexpected went wrong. Look at the log.")
    else:
        log(f"Unknown request ignored: {action[:20]!r}")


if __name__ == "__main__":
    sys.exit(main())
