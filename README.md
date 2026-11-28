# Lesson Gate Pi MVP

## Install
1. Extract on Raspberry Pi OS Desktop.
2. Run `chmod +x install_pi.sh run.sh`.
3. Run `./install_pi.sh`.
4. Edit `.env`. Change the password, PIN, and secret key.
5. Keep `ALLOW_RDP_LAUNCH=false` while testing.
6. Run `sudo systemctl restart lesson-gate` and reboot.

Child: http://127.0.0.1:8000  
Parent: http://127.0.0.1:8000/parent

Demo answers: math 63, spelling school, and the exact typing sentence. Handwriting needs a JPG/PNG and parent approval.

This is an MVP. Keep SSH recovery access, use a restricted Pi account, back up the SD card, and test escape/recovery before relying on kiosk mode.

## Claude-generated questions
Add `ANTHROPIC_API_KEY` and a supported `CLAUDE_MODEL` to `.env`. Open Parent > Claude Questions, choose Math, Spelling, or Typing, describe the current classroom topic, and optionally upload a homework image. Claude creates a draft. The child does not receive it until the parent clicks Approve and publish.

## GitHub updates
This version includes `.gitignore`, a GitHub Actions syntax check, `check_update.sh`, `update.sh`, and `GITHUB_SETUP.md`. The update script preserves local secrets and family data, backs up the SQLite database, pulls only fast-forward changes from `main`, refreshes dependencies, and restarts the service.

## LAN access and kiosk relaunch
The server binds to `0.0.0.0:8000`. From another device on the same network open `http://PI-IP:8000/parent`. Chromium runs in a relaunch loop, so Alt+F4 closes the current window but the learning screen reopens. Handwriting missions and review screens are removed.
