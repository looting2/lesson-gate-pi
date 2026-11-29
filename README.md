# Lesson Gate

A parent-managed learning gate for a Raspberry Pi. The Pi boots into a full-screen Chromium kiosk. The child completes the day's missions (math, typing, spelling) before choosing **My Computer** (a Windows VM over FreeRDP) or **YouTube Kids**.

## Layout
```
app.py            routes, scoring, database, Claude integration
templates/        child.html, parent.html, login.html
static/           app.css, child.css, child.js, parent.js, icons/
scripts/          kiosk.sh, install_kiosk.sh, lesson-gate.service, hash_password.py
tests/            pytest suite
data/             runtime database and backups (not in Git)
```

## Install on the Pi
```bash
cd ~ && git clone https://github.com/YOUR-USERNAME/lesson-gate-pi.git && cd lesson-gate-pi
./install_pi.sh
nano .env            # set PARENT_PASSWORD, PARENT_PIN, YOUTUBE_DESTINATION_URL, VM_*
sudo systemctl restart lesson-gate
sudo reboot
```
- Child screen: `http://PI-IP:8000/`
- Parent dashboard (from any device on the same network): `http://PI-IP:8000/parent`

Do not forward port 8000 on your router. Keep SSH enabled so you can recover the Pi.

## Parent dashboard
Today's status and reward lock/unlock, mission questions (active / required), Claude question drafts, settings (child name, typing accuracy, VM details, YouTube address), weekly report and activity history. The demo answers are math `63`, spelling `school`, and the exact typing sentence; replace them with real questions.

Rewards appear only when every required mission for today is complete, the parent has not locked rewards, and at least one mission is required. Completion is checked and stored on the server; completed missions cannot be reopened by the child (a parent can reopen one).

## Claude-generated questions
Set `ANTHROPIC_API_KEY` in `.env` (server only). In Parent > Claude Questions choose a subject, describe the topic, optionally add a JPG/PNG homework photo (sent to Claude, not stored). The result is a draft; the child sees nothing until you click **Approve and publish**, which also reopens that subject's mission.

## YouTube destination
`/youtube-kids` is the single backend route and checks the gate before redirecting. The destination comes from the parent Settings page, else `YOUTUBE_DESTINATION_URL` in `.env`, else `https://families.youtube.com/`.

## Chromium profile and Google sign-in
The kiosk (`scripts/kiosk.sh`) always uses `$HOME/.config/lesson-gate-chromium` with `--profile-directory=Default`: no incognito, guest or temporary profile. Sign in to Google once in that profile and the cookies persist across reboots. The profile is never deleted by the launcher, installer or `update.sh`, and is not in Git. Google may still ask for re-authentication from time to time; that is Google's decision.

`--password-store=basic` stops the desktop keyring prompt, but it means Chromium stores cookies and any saved secrets in that profile **without keyring encryption**. Anyone who can read the Pi user's files (including over SSH) could copy the session. Use a restricted Pi account and a Google account meant for the child. A Chromium policy also turns off password-saving prompts. Kiosk mode is a convenience, not a complete operating-system security boundary.

The launcher waits for the web app, allows only one instance, and reopens Chromium if it closes. Autostart is a marked block in `~/.config/labwc/autostart` (rerun `./scripts/install_kiosk.sh` to repair it).

## Updates
```bash
./check_update.sh
./update.sh
```
`update.sh` requires a clean tracked tree on `main`, backs up the database (newest 20 kept), fast-forwards from GitHub, updates dependencies, migrates the schema, restarts the service and verifies it responds. `.env`, `data/` and the Chromium profile are untouched.

## Development
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

## Known limits
- Parent login is a shared password/PIN from `.env` with basic throttling, over plain HTTP on the LAN.
- The Windows password is never passed to FreeRDP by Lesson Gate; FreeRDP or Windows asks for it.
- `VM minutes` is stored but not yet enforced.
