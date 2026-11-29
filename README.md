# Lesson Gate

A parent-managed learning gate for a Raspberry Pi. The Pi boots into a full-screen Chromium kiosk. The child completes the day's missions (math, typing, spelling) before choosing **Play Games** (Steam games streamed from a PC with Steam Link) or **YouTube Kids**.

## Layout
```
app.py            routes, scoring, database, Claude integration
templates/        child.html, parent.html, login.html
static/           app.css, child.css, child.js, parent.js, icons/
questions.py      question types, validation and scoring
visuals.py        curriculum pictures: validation, answer checks and SVG drawings
sources.py        quote and copying checks for sourced passages
scripts/          steam_host_helper.py (runs on the gaming PC), kiosk.sh, install_kiosk.sh, lesson-gate.service, hash_password.py
tests/            pytest suite
data/             runtime database and backups (not in Git)
```

## Install on the Pi
```bash
cd ~ && git clone https://github.com/YOUR-USERNAME/lesson-gate-pi.git && cd lesson-gate-pi
./install_pi.sh
nano .env            # set PARENT_PASSWORD, PARENT_PIN (Claude key and gaming PC are set in the dashboard)
sudo systemctl restart lesson-gate
sudo reboot
```
- Child screen: `http://PI-IP:8000/`
- Parent dashboard (from any device on the same network): `http://PI-IP:8000/parent`

Do not forward port 8000 on your router. Keep SSH enabled so you can recover the Pi.

## Parent dashboard
Sign-in: on your own phone or PC you can tick "Keep me signed in on this device" (30 days; otherwise 8 hours without activity), and "Child screen" only shows his screen; use "Sign out" to sign out. On the Pi itself (which he uses) a sign-in always ends after 15 minutes without activity, and "Child screen" signs you out.

Today's status and reward lock/unlock, mission questions (active / required), Claude question drafts, reward services and websites, allowed games, settings (child name, typing accuracy, YouTube address), weekly report and activity history. The demo answers are math `63`, spelling `school`, and the exact typing sentence; replace them with real questions.

Rewards appear only when every required mission for today is complete, Grounded Mode is off, and at least one mission is required.

**Grounded Mode** (Parent > Today > Rewards) lets him keep doing missions and practicing, but no rewards open, even with "Unlock for today". Choose how long it lasts (today only, today and tomorrow, 3 days, 1 week, or until you turn it off); it ends by itself. His screen shows a small "Grounded" note at the top saying his missions still count and when rewards come back. If a reward is open when you start it, the reward closes and the Pi says why. Completion is checked and stored on the server; completed missions cannot be reopened by the child (a parent can reopen one).

## Curriculum pictures (math)
Questions can show a picture tied to a Common Core Grade 3 standard: a clock (3.MD.A.1), a fraction bar or circle (3.NF.A.1), an array (3.OA.A.1), a number line with whole numbers or fractions (3.NF.A.2), a bar or picture graph (3.MD.B.3), area or perimeter on a grid (3.MD.C.6, 3.MD.D.8), coins and bills (2.MD.C.8 review) and base-ten blocks (3.NBT). There are also two hands-on types: **Set the clock** (drag the hands, or use the buttons; 5-minute steps, no digital read-out) and **Shade the fraction** (click the parts). Lesson Gate draws every picture itself from a few numbers (`visuals.py`); no AI image service is used and nothing is copied from published curricula. Because it knows the numbers behind a picture, it rejects any question whose answer doesn't match it (for Claude's drafts and your own), and it accepts equivalent answers such as 6/8 for 3/4, 135¢ for $1.35, or 04:30 for 4:30. Claude includes pictures and the standard code in homework sets and manager drafts; "Write one yourself" has a picture choice with plain details such as "3:45", "bar 3/8" or "2 quarters, 1 dime". The review screen shows each picture and its standard.

## Missions are short rounds
Each mission is a round of questions drawn from the approved **question bank** (default 5 questions, 4 correct to pass; both are set in Settings). Question types: type the answer, multiple choice, build the word from letter tiles (with a "Hear the word" button), and put items in order. Everything works with clicks or the keyboard.

Help ladder: after a first miss the child sees the hint, after a second the explanation, and after a third the answer is shown and the round moves on. A question answered correctly on the first or second try counts toward passing; one answered only after the explanation does not. If the round isn't passed, the child gets a fresh set of questions. Progress is stored on the server, so a refresh or restart does not lose it.

"Hear the word", "Read to me" and the spoken screen-time warnings use **Piper**, a neural text-to-speech engine that runs entirely on the Pi, when it is installed (`./scripts/install_piper.sh`, run by `install_pi.sh` and once by `update.sh`; it installs the current Piper (the `piper-tts` package) into Lesson Gate's Python environment, falling back to the older standalone release verified by checksum, plus three voices of about 60 MB each into `data/piper`; newer voices such as Amy and Ryan need the current Piper). Choose the voice and speed in Parent > Settings > Voice, with a "Play a sample here" button. Without Piper, the older `espeak-ng` voice is used. Spoken audio is cached on the Pi by a hash of the text. The spelling word is spoken from the server and never sent to the browser as text. Check that headphones work on the Pi.

His screen checks every 10 seconds whether something a parent changed affects it (unlock, Grounded Mode, time, services, missions) and refreshes itself; while he is answering a question, only an unlock or lock change refreshes it, so a half-typed answer is not lost.

Typing: the score counts edits (a skipped letter costs one mistake, not every letter after it), ignores extra spaces, and still counts capitals and punctuation. The sentence turns green or red as he types, paste and copying the prompt are blocked in the browser, and after a miss he is told which words to check. A parent can turn on "must fix a mistake before typing on" in Settings. Browser-side blocking is a convenience, not a security control.

## Claude manager (one per subject)
Parent > Missions > Questions opens each subject's page, with a **Claude manager** at the top. Ask it how he is doing, to draft new questions, what to retire, or to plan next week (quick-action buttons fill in common requests). It runs from the Pi with the Messages API and a small set of tools over the local database, limited to that subject: an overview, the question list with his stats, his answer history (every answer is logged with first try / after a hint / after the explanation / missed), create a draft set, suggest retiring questions, and (reading/science) draft a passage from the approved sites. New questions are always drafts for your review, and retirements are suggestions with an Apply button; the manager cannot change what he sees. Claude sees questions, answers and results, never his name. Each subject keeps its own conversation on the Pi ("New conversation" starts fresh).

## Maintenance mode
Parent > Today > **Start maintenance mode** (15 minutes to 4 hours) closes the kiosk browser within about 15 seconds and keeps it closed, so you can use the Pi's desktop (headphones, settings, updates). Any open reward ends, and the website lock is lifted while you work (Chromium's policy applies to every browser window on the Pi). It always ends by itself at the chosen time. To finish sooner, double-click **Start Lesson Gate** on the Pi's desktop (also in the app menu), or click **End maintenance now** on the dashboard. The shortcut can only return to kiosk mode, so it is harmless if a child clicks it. `./scripts/install_kiosk.sh` creates the shortcut.

## Screenshot of his screen
Parent > Today > Screen > **Take screenshot** shows what is on the Pi's monitor right now, with a Save image link. It uses `grim` (installed by `install_pi.sh`; on an existing Pi run `sudo apt install -y grim`) through the desktop session of the Pi user that runs Lesson Gate. Screenshots are sent straight to your browser and never saved on the Pi; each one is noted in the activity history. If Steam Link draws directly to the display rather than through the desktop, a screenshot taken during a game may come out black.

## Claude spending
Every Claude request is recorded with its token use, and an estimated cost is calculated from Anthropic's published prices (web searches at $0.01 each). The dashboard shows "Claude spend this month". Settings has a monthly cap in dollars (0 = no cap); when it is reached, Claude features pause until the next month (his missions keep working with the questions you already have). This is an estimate; your Anthropic Console shows the exact bill, and you can also set a spend limit there.

## Reading and science
Both start switched off; turn them on in Parent > Missions (defaults: reading Mon/Wed/Fri, science Tue/Thu, required for rewards once on). Every mission can be scheduled by weekday. A reading or science round shows one passage (science: a short "Learn" card) above its questions, with a "Read to me" button (espeak-ng on the Pi). Question types include "sort into two groups".

Passages come from Parent > Questions > Reading and science passages:
- **Find it on approved sites.** Claude's web search and web fetch tools are limited to your approved sites (Science: spaceplace.nasa.gov, scijinks.gov, usgs.gov, si.edu, amnh.org, kids.nationalgeographic.com; public-domain reading: gutenberg.org, wikisource.org, read.gov; editable). Claude first reads 1 to 3 pages, then a second request writes the passage and questions from those pages only.
  - Real stories, fables and poems are copied word for word, and only from the public-domain sites. Lesson Gate checks the passage really appears in the page it cites.
  - Nonfiction and science are written in Claude's own words; Lesson Gate rejects passages that copy 20 or more words in a row from a source.
  - Every question must quote the passage for its answer, and for nonfiction must also quote the source page for its fact. Questions that fail are dropped before you see the draft; the review screen shows each quote and source link.
- **Use your own text.** Paste a passage from his books; Claude writes questions only, backed by quotes from your text.

Nothing reaches him until you approve the set. Web search may need to be enabled for your organization in the Anthropic Console, and each sourced set costs a little more than a plain Claude request because searches are billed separately.

## Spelling lists and review
Parent > Questions > "This week's spelling words": paste the school list (one per line or comma-separated; `word: clue` adds your own clue). Without Claude, each word becomes a build-the-word question with "Hear the word". With "Use Claude" ticked, Claude writes a fill-in-the-blank clue per word (the word itself is always blanked out) and a few typing sentences using the words, as a draft set you approve. "Retire previous spelling lists" swaps last week's words out (on approval, for Claude drafts).

Review: every answered question is scheduled. Anything not right first time comes back the next day; first-try successes come back after 3, 7 and 14 days, after which the question counts as mastered and is picked last. Each round includes up to two due review questions. Parent > Questions shows "Needs practice", and the weekly report counts mastered and struggling questions.

## Claude-generated questions (homework to assignments)
Add your Claude API key in Parent > Settings > Claude (it is stored on the Pi in `data/anthropic_api_key`, readable only by the app's user, kept out of the database and its backups, and never shown back in full; **Test key** checks it without using credit). An `ANTHROPIC_API_KEY` in `.env` still works as a fallback. In Parent > Questions choose a subject, upload up to 5 homework photos (JPG or PNG, under 5 MB each) and/or describe the topic, and pick how many questions (3 to 12). Claude writes **new** 3rd-grade questions on the same skills in mixed types, returned as structured JSON. The server validates every question and drops malformed ones; for simple arithmetic it also flags answers that look wrong. The result is a draft set you review: approve all, approve or discard single questions, or discard the set. Only approved questions are ever shown to the child. Publishing reopens that subject's mission for today. Photos are sent to Anthropic for that one request and are not saved on the Pi. You can also add questions by hand in the same tab.

## Screen time
One shared daily budget (Settings, default 45 minutes, 0 = no limit) covers games, YouTube and websites. `scripts/reward_guard.py` is started by the kiosk launcher and checks in every 15 seconds; reward time is only counted from those check-ins (at most 30 seconds per check-in, so a reboot or power cut is not charged). At 5 minutes left the Pi says "Five minutes left" through the speakers or headphones. When time runs out it says so, closes Chromium (YouTube or a website; the kiosk reopens Lesson Gate) or, for games, asks the gaming-PC helper to press the game's pause key (set per game: Esc, P, Space, Enter, Pause or none) and closes Steam Link two seconds later. The game itself stays open, paused, on the PC. Parents can add 15 or 30 minutes for today from the Today tab, which also warns if the guard has stopped checking in. The weekly report shows reward minutes per day.

## Services and websites
Parent > Services has an on/off switch for **Play Games** and **YouTube Kids**, and lets you add websites. Each enabled website becomes a tile that opens through the gated `/site/<id>` route, so its address is never in the child page and it cannot be opened before the missions are done. Individual games and websites also have their own switches. Anything switched off disappears from the child screen and its route is blocked. Once a website opens, the child can click around inside it, so only add sites you trust; Alt+F4 closes the window and the kiosk reopens Lesson Gate.

## Browser lock (website allow-list)
`./scripts/install_kiosk.sh` creates `/etc/chromium/policies/managed/lesson-gate-urls.json` once (with sudo) and gives it to the Pi user, so Lesson Gate can rewrite it without root. Lesson Gate keeps it in sync: before the missions are done, in Grounded Mode, or once reward time is used up, Chromium may only open Lesson Gate; while rewards are open it may also open YouTube (and Google sign-in pages, if allowed) when that service is on, and every enabled website ("whole site" or "only this address"), plus any extra addresses you add in Parent > Services > Browser lock. The same policy turns off developer tools, incognito and guest windows, and downloads.

Tradeoff: because the Pi user owns the policy file, anything running as that user could edit it. It stops a child wandering off in the kiosk; it is not protection against someone with a shell on the Pi.

Check on the Pi after installing: open `chrome://policy` in the kiosk profile (from SSH: temporarily via a desktop session) and confirm `URLBlocklist`/`URLAllowlist` are listed; try a site that is not allowed and confirm Chromium shows a blocked page; finish the missions and confirm YouTube opens within a few seconds. If YouTube Kids needs another domain, add it under Extra allowed addresses.

## Steam games
Parent > Games holds the allowed list: add a game by name plus its Steam App ID (or paste its `store.steampowered.com/app/...` link), turn it on or off, or remove it. After the missions are done, **Play Games** shows only the enabled games.

Starting a game needs two pieces:
1. **On the gaming PC** (Steam signed in and Steam Remote Play enabled): run `scripts/steam_host_helper.py` inside the logged-in desktop session, e.g. a Startup shortcut. Set `STEAM_HOST_TOKEN` to a long random value first.
2. **On the Pi**: install Steam Link. In Parent > Games > Gaming PC enter the PC address (for example `http://PC-IP:8765`), click **Generate a new token** and copy it to the PC's `STEAM_HOST_TOKEN`, then **Test connection** and switch **Game launching** on. The token is stored on the Pi and never shown again in full. Only the Steam Link command stays in `.env` (`STEAMLINK_COMMAND`, if it is not `steamlink`), because it is a program the Pi runs. Older `.env` values (`STEAM_HOST_URL`, `STEAM_HOST_TOKEN`, `ALLOW_STEAM_LAUNCH`) still work as a fallback until you save settings in the dashboard.

Choosing a game asks the PC helper to start that App ID, then the screen-time guard (which runs inside the Pi's desktop session) opens Steam Link, so Steam Link gets the same environment as when you start it yourself; its output is saved to `data/steamlink.log` (Games > Gaming PC > View Steam Link log). If the guard isn't running, the service starts Steam Link instead. Steam Link always opens on its home screen; with **Start streaming automatically** on (Games > Gaming PC, on by default), Lesson Gate presses Enter on Start Playing a few seconds later (adjustable) using `wtype` (`sudo apt install -y wtype`; installed by `install_pi.sh`). Before allowing a game, start it once on the PC and tick "Always use this option" on any launch-option popup, and clear its first-run screens. Only digits are ever sent; the token stays on the server.

Limits: Steam Link itself can show the whole Steam library, so Lesson Gate cannot stop a child from starting other games once streaming. To limit this, use Steam Family View or a child Steam account that owns only approved games. The Pi 4/5 Steam Link client's availability on 64-bit Raspberry Pi OS is outside this app, so test it first. The helper uses plain HTTP; keep it on your home network.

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
- Game launching has not been tested against real Steam Link hardware.
