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

## Your own pictures
Any question can show a picture you upload: a science diagram, a map, a photo, a workbook page. Add it in "Write one yourself" (**Your own picture**) or on any question in the bank or review list (**Add a picture**, **Replace picture**, **Remove picture**). PNG, JPEG, GIF or WebP up to 5 MB; Lesson Gate checks the file really is one of those (SVG and anything else is refused), keeps it on the Pi in `data/question-images/`, and shows it above the question, where he can tap it to see it full screen. Pictures are never sent to Claude or anywhere else. Use pictures you're allowed to use at home, and don't share them further.

## Missions are short rounds
Each mission is a round of questions drawn from the approved **question bank** (default 5 questions, 4 correct to pass, set in Settings). Each mission can have its own numbers instead: Parent > Missions > Edit > **Questions per round** and **Right answers needed** (up to 20; leave both empty to use the general setting). Question types: type the answer, multiple choice, build the word from letter tiles (with a "Hear the word" button), and put items in order. Everything works with clicks or the keyboard.

**Daily reset.** Every mission resets at midnight (the Pi's clock): all missions are open again and the first round of the day draws a new set of questions (ones he hasn't seen for the longest first, plus up to two he missed before, for review). A round he hasn't finished carries on until midnight.

Help ladder: after a first miss the child sees the hint, after a second the explanation, and after a third the answer is shown and the round moves on. A question answered correctly on the first or second try counts toward passing; one answered only after the explanation does not. If the round isn't passed, the child gets a fresh set of questions. Progress is stored on the server, so a refresh or restart does not lose it.

"Hear the word", "Read to me" and the spoken screen-time warnings use **Piper**, a neural text-to-speech engine that runs entirely on the Pi, when it is installed (`./scripts/install_piper.sh`, run by `install_pi.sh` and once by `update.sh`; it installs the current Piper (the `piper-tts` package) into Lesson Gate's Python environment, falling back to the older standalone release verified by checksum, plus three voices of about 60 MB each into `data/piper`; newer voices such as Amy and Ryan need the current Piper). Choose the voice and speed in Parent > Settings > Voice, with a "Play a sample here" button. Without Piper, the older `espeak-ng` voice is used. Spoken audio is cached on the Pi by a hash of the text. The spelling word is spoken from the server and never sent to the browser as text. Check that headphones work on the Pi.

**Practice.** Once a mission is done for the day, its green button in the sidebar can be tapped to practice it again (the reward screen says so). A practice round works like a mission round, but it never changes today's missions, scores, rewards or reward time; his answers still feed the review schedule, and each practice round is noted in the activity history. A mission that isn't done yet can't be "practiced" instead of doing it.

His screen checks every 10 seconds whether something a parent changed affects it (unlock, Grounded Mode, time, services, missions) and refreshes itself; while he is answering a question, only an unlock or lock change refreshes it, so a half-typed answer is not lost.

Typing: the score counts edits (a skipped letter costs one mistake, not every letter after it), ignores extra spaces, and still counts capitals and punctuation. The sentence turns green or red as he types, paste and copying the prompt are blocked in the browser, and after a miss he is told which words to check. A parent can turn on "must fix a mistake before typing on" in Settings. Browser-side blocking is a convenience, not a security control.

## Claude manager (one per subject)
Parent > Missions > Questions opens each subject's page, with a **Claude manager** at the top. Ask it how he is doing, to draft new questions, what to retire, or to plan next week (quick-action buttons fill in common requests). It runs from the Pi with the Messages API and a small set of tools over the local database, limited to that subject: an overview, the question list with his stats, his answer history (every answer is logged with first try / after a hint / after the explanation / missed), create a draft set, suggest retiring questions, and (reading/science) draft a passage from the approved sites. New questions are always drafts for your review, and retirements are suggestions with an Apply button; the manager cannot change what he sees. Claude sees questions, answers and results, never his name. Each subject keeps its own conversation on the Pi ("New conversation" starts fresh).

## Stars, streaks and trophies
His screen shows his stars (1 for every answer right the first time, 5 for every finished mission, 3 for every finished routine, 1 for every word-quiz word he gets right), how many days in a row he has done every mission, and his latest trophies (50, 100, 250... stars; 3, 7, 14, 30... day streaks). The Today tab shows the same, with his best streak.

## Star goals
Today tab > **Star goals**: add things he can save his stars for, like "Pizza night" for 150 stars (up to 12 at a time; "Can be earned again" puts a fresh copy back after you give it). His screen gets a **Pick a star goal** button; he chooses one and a bar fills as he earns stars. When he has enough he taps **I did it! Tell a parent**: a card appears on the Today tab (and a phone alert, if "He reaches a star goal" is on) with **Give it**, which spends the stars, or **Not yet**. His screen shows the stars he has left to spend; trophies still count every star he has ever earned.

## Times Tables
A quick daily drill of the 100 multiplication facts from 1 × 1 to 10 × 10 (Common Core 3.OA.C.7). It starts switched off (turn it on in Parent > Missions; default Monday to Friday, 10 facts a round, 9 right to pass). The usual review does the work: a fact he misses comes back the next day and facts he knows come round less often. A grid of all 100 facts, above his round and on the Skills tab, fills in as he learns them: green once he has got a fact right the first time on two days in a row, yellow while he's learning it, orange if he missed it last time, gray if he hasn't had it yet. The grid never shows the answers.

## Word of the day
His screen shows a new word every day from a built-in list of 50 useful 3rd-grade words (curious, enormous, predict, habitat...), with what it means, an example sentence and a **Hear it** button that reads all three. From Friday to Sunday a **Word quiz** asks what that week's Monday-to-Thursday words mean (three meanings to choose from, one try each); every right answer is a star. Turn it off in Parent > Settings > Word of the day.

## Weekend time bank
Parent > Settings > **Weekend time bank** (off until you turn it on): reward minutes he doesn't use on a school day (Monday to Friday) are saved for the weekend, up to a limit you choose (60 minutes by default). Saturday gets everything saved that week and Sunday gets what Saturday didn't use; the bank starts again every Monday. Only days his rewards were actually open count (a grounded day, or a day he didn't finish his missions, saves nothing), and it needs a daily reward limit. During the week his reward screen shows "Saved for the weekend so far: 25 minutes"; on the weekend his minutes left include it.

## Skills
Parent > **Skills** groups his approved questions by Common Core standard (or by subject when a question has none, like spelling) and shows, for each skill, how many he has seen, how often he gets them right the first time, how many are mastered, and a plain status: **Needs practice** (first listed), **Practicing**, **Not started** or **Mastered**.

## Phone alerts and "more time?"
Parent > Settings > **Phone alerts** tells you when something needs you, either as **text messages from your Bird number** (bird.com's SMS API, the same way as in the startfresh app: enter your `bk_` API key, your Bird number the texts come from, and up to five phone numbers; the key is stored on the Pi, sent only to Bird, and never shown again in full; **Send a test alert** explains Bird's answer if something is wrong, such as a key that isn't accepted, an empty wallet or a country switched off under SMS > Destinations) or through the free **ntfy** app (install it and subscribe to the private topic Lesson Gate shows). Tick which alerts you want (all missions done, reward time used up, a routine finished, he failed the same mission twice today, he asks for more time). Tapping an alert opens the dashboard (save the settings from the phone you use, so the link has the right address). With "He asks for more time" on, his time's-up screen has an **Ask a parent for 15 more minutes** button (once every 30 minutes); the request waits on the Today tab with **Yes, 15 more minutes** and **Not this time**, and his screen updates either way. Alerts pass through ntfy's servers, so they never include his name, and anyone who knows the topic could read them: keep it private, or make a new one.

## Morning and evening routines
Parent > Settings > **Morning and evening routines**: two checklists with your own tasks (up to 12 each) and times (defaults: morning 06:00 to 08:00, evening 20:00 to 21:00). During its time his screen shows the checklist ("Good morning, Sam!") with big buttons he taps as he goes; when everything is ticked he sees "All done!" and his usual screen comes back. The evening one comes before the night screen when both are on. Finishing a routine earns bonus reward minutes (5 by default, 0 = none; the morning's count today, the evening's tomorrow). Ticks reset every day, the screen doesn't sleep while a checklist is waiting, and the Today tab shows how far each got ("3 of 4 done", "all done at 07:12"). Switch either off there.

## Night time
Parent > Settings > **Night time**: choose a start and end time (for example 20:00 to 07:00) and paste YouTube links, one per line (videos, or whole playlists). At the start time rewards close (a game gets its pause key and Steam Link closes, with "It's bedtime. Time to relax. Good night!"), and his screen switches to a dark night screen that plays the videos full screen with sound: a random one first, then the others in a new random order each night, round and round until the end time, when everything returns to normal. If the night picks a playlist line, that playlist plays. He has one control of his own: a **Turn the video off** button (shown after a tap, click or key, then it fades) makes the screen dark and silent for the rest of the night, and **Turn the video back on** starts a new random video; with the video off, the screen may also go to sleep (Screen sleep), and the next night starts with the video on again. He can't change what plays: a clear shield covers the player, so taps and clicks never reach it (no pausing, skipping or choosing one of YouTube's suggestions), and it has no controls and ignores the keyboard. While it's on, the browser may open only YouTube's privacy-enhanced player (youtube-nocookie.com and its video servers), not the rest of YouTube. Ten minutes before it starts, the Pi says "Ten minutes until bedtime." (not on a night you've turned off). The Today tab shows when it's on, with **Start night mode now**, **Turn off until the morning** and **Follow the schedule**. Maintenance mode always wins. The kiosk browser plays sound without a tap (`--autoplay-policy=no-user-gesture-required` in `scripts/kiosk.sh`; restart the Pi once after updating so the kiosk picks it up).

## Screen sleep
Parent > Settings > **Screen sleep** (default 30 minutes, 0 = never): the Pi's screen turns off after that long without the keyboard or mouse, and any key or mouse move turns it back on. It never sleeps while a game, YouTube or a website is open (a game controller or a video shows no keyboard or mouse use), during night time (the screen wakes when night time starts), or in maintenance mode. It uses `swayidle` and `wlopm` (`sudo apt install -y swayidle wlopm`; installed by `install_pi.sh`), started by `scripts/kiosk.sh`, so restart the Pi once after adding them.

## Maintenance mode
Parent > Today > **Start maintenance mode** (15 minutes to 4 hours) closes the kiosk browser within about 15 seconds and keeps it closed, so you can use the Pi's desktop (headphones, settings, updates). Any open reward ends, and the website lock is lifted while you work (Chromium's policy applies to every browser window on the Pi). It always ends by itself at the chosen time. To finish sooner, double-click **Start Lesson Gate** on the Pi's desktop (also in the app menu), or click **End maintenance now** on the dashboard. The shortcut can only return to kiosk mode, so it is harmless if a child clicks it. `./scripts/install_kiosk.sh` creates the shortcut.

## Screenshot of his screen
Parent > Today > Screen > **Take screenshot** shows what is on the Pi's monitor right now, with a Save image link. It uses `grim` (installed by `install_pi.sh`; on an existing Pi run `sudo apt install -y grim`) through the desktop session of the Pi user that runs Lesson Gate. Screenshots are sent straight to your browser and never saved on the Pi; each one is noted in the activity history. If Steam Link draws directly to the display rather than through the desktop, a screenshot taken during a game may come out black.

## Claude spending
Every Claude request is recorded with its token use, and an estimated cost is calculated from Anthropic's published prices (web searches at $0.01 each). The dashboard shows "Claude spend this month". Settings has a monthly cap in dollars (0 = no cap); when it is reached, Claude features pause until the next month (his missions keep working with the questions you already have). This is an estimate; your Anthropic Console shows the exact bill, and you can also set a spend limit there.

## Time & Measurement
A mission for Common Core Grade 3 Measurement and Data (3.MD): telling time to the minute (clock pictures and **Set the clock**), elapsed time, liquid volume and mass (liters, grams, kilograms), bar graphs, area and perimeter on a grid, and money review. It comes with about 60 ready-made questions (`measurement_bank.py`, added once as approved questions; every answer is worked out from the numbers and checked against its picture), starts switched off, and is turned on in Parent > Missions. Add more with "Write one yourself" or the Claude manager, like any subject. Time answers accept 3:05 or 03:05.

## Reading and science
Both start switched off; turn them on in Parent > Missions (defaults: reading Mon/Wed/Fri, science Tue/Thu, required for rewards once on). Every mission can be scheduled by weekday. There is **one story a day** (science: one Learn card a day): the first round of the day picks the approved story he hasn't had for the longest, and every round that day uses it, so a failed round is tried again on the same story with its questions in a new order. The next day it moves on to the next story, so every story comes round before any repeats; the parent's Today tab shows today's story. A story can have a picture: a public-domain story gets the illustration printed with it on its page when there is one (the Pi fetches it, only from the approved public-domain sites, and checks it is a real picture), and you can add, replace or remove a story's picture in the passage list. "Read to me" lights up each word as it is read (timed by word length, so it follows along closely without being exact). A reading or science round shows the passage above its questions, with a "Read to me" button (espeak-ng on the Pi). Question types include "sort into two groups".

Passages come from Parent > Questions > Reading and science passages:
- **Find it on approved sites.** Claude's web search and web fetch tools are limited to your approved sites (Science: spaceplace.nasa.gov, scijinks.gov, usgs.gov, si.edu, amnh.org, kids.nationalgeographic.com; public-domain reading: gutenberg.org, wikisource.org, read.gov; editable). Claude first reads 1 to 3 pages, then a second request writes the passage and questions from those pages only.
  - Real stories, fables and poems are copied word for word, and only from the public-domain sites. Lesson Gate checks the passage really appears in the page it cites.
  - Nonfiction and science are written in Claude's own words; Lesson Gate rejects passages that copy 20 or more words in a row from a source.
  - Every question must quote the passage for its answer, and for nonfiction must also quote the source page for its fact. Questions that fail are dropped before you see the draft; the review screen shows each quote and source link.
- **Short story with questions (reading).** Like a class reading worksheet: Claude writes a new short story for a 3rd grader (150 to 280 words; optionally about a topic you give) and questions about the main idea, characters, details, a word's meaning and the order of events, mostly multiple choice. Every answer must quote the story; questions that don't are dropped. Stories are original: nothing is copied from worksheet sites.
- **Use your own text.** Paste a passage from his books, or the story from a worksheet his class sends home; Claude writes questions only, backed by quotes from your text.

Nothing reaches him until you approve the set. Web search may need to be enabled for your organization in the Anthropic Console, and each sourced set costs a little more than a plain Claude request because searches are billed separately.

## This week at school
Parent > Questions > **This week at school**: paste the teacher's newsletter or a few lines about the week. Claude picks out what the class is doing in each of his active subjects and drafts that many practice questions on exactly those topics, one draft set per subject, for your review. Names and personal details are left out.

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

Choosing a game asks the PC helper to start that App ID, then the screen-time guard (which runs inside the Pi's desktop session) opens Steam Link, so Steam Link gets the same environment as when you start it yourself; its output is saved to `data/steamlink.log` (Games > Gaming PC > View Steam Link log). If the guard isn't running, the service starts Steam Link instead. Steam Link always opens on its home screen; with **Start streaming automatically** on (Games > Gaming PC, on by default), the guard waits until Steam Link's own program is running (after any update download) and presses Enter on Start Playing a few seconds later (adjustable) with a real Enter key from a short-lived virtual keyboard. That needs a one-time setup on the Pi, which `install_pi.sh` runs: `cd ~/lesson-gate-pi && sudo ./scripts/allow_virtual_keyboard.sh` (it lets the desktop user's `input` group use `/dev/uinput`). `wtype` is not used for this: Steam Link reads its Enter as Escape and closes. Each game button shows the game's picture from the Steam store: the Pi downloads it once when you add the game (from Steam's own image servers only) and keeps it in `data/game-art/`, so the kiosk browser never loads another site; a game without a picture just shows its name, and the Pi tries again later. Before allowing a game, start it once on the PC and tick "Always use this option" on any launch-option popup, and clear its first-run screens. Only digits are ever sent; the token stays on the server.

When Steam Link connects, Steam on the PC opens Big Picture (its TV screen) for the stream, and a game started earlier can end up behind it. So the helper (version 3, Windows) waits until Steam's own streaming log says Steam Link has connected, then starts the game on top of Big Picture (or brings it forward, if it is already running). For two minutes after the game's window appears (after an update or a long load that can be minutes later), and again whenever Steam starts another process for it or Steam Link connects later, it puts the game back in front if Big Picture or the desktop covers it, because Remote Play streams whatever window is in front. If it sees no connection within 90 seconds, it starts the game anyway. Whenever a game session ends (he quits Steam Link, time is up, the game closed, maintenance mode, or he switches to YouTube or a website), Lesson Gate tells the helper to stop: a game it is still holding back for Steam Link is not started; a game Steam was already asked to start (for example one Steam is still updating) may still open on the PC once Steam is done; and a game that is running is left alone but no longer put in front. The helper notes what it did in `steam_host_helper.log` next to itself on the PC.

**Back to Lesson Gate when the game closes** (Games > Gaming PC, on by default). Steam Link does not close when a game ends; it keeps streaming Big Picture. Every 5 seconds the guard asks Lesson Gate, which asks the helper whether the game is still running: a game counts as running when Steam's process log (`gameprocess_log.txt`) shows one of its processes alive or the registry says so (an older helper uses the registry only). Once three checks in a row, over at least 10 seconds, find it closed, the guard closes Steam Link and the kiosk reopens on the reward chooser, usually 15 to 25 seconds after the game ends; if Steam Link is somehow still open afterwards, the next check-in closes it. If a game never starts (for example Steam shows a dialog on the PC), Steam Link closes after 4 minutes and the Pi says so, but only when the helper is sure: it started the game, Steam logged no process for it, and Big Picture or the desktop is in front. Waiting for Steam to update a game ends after 10 minutes. A game that hands over to another launcher (EA app, Ubisoft Connect, Battle.net) can look closed to Steam; if Steam Link closes too early for such a game, turn the switch off. Steam Link's real program is `~/.local/share/SteamLink/bin/shell` (a process called just `shell`), so the guard finds it by its program file as well as by command line (a custom `STEAMLINK_COMMAND` by the process group the guard started it in, and by its name only when that contains "steam"), and closes everything it started (asking first, then forcing after 3 seconds), also when time is up. Each step is noted in the Steam Link log.

**Updating the helper on the PC.** After `./update.sh` on the Pi, copy the new `scripts/steam_host_helper.py` to the PC, restart the helper, then click **Test connection**: it should say helper version 3. One way, from the Pi: `cd ~/lesson-gate-pi/scripts && python3 -m http.server 8090`, then in PowerShell in the helper's folder on the PC: `Invoke-WebRequest http://PI-IP:8090/steam_host_helper.py -OutFile steam_host_helper.py`, and stop the Pi's server with Ctrl+C. Stop the old helper before starting the new one (`Stop-ScheduledTask` then `Start-ScheduledTask -TaskName "Lesson Gate helper"`, or end `pythonw.exe` in Task Manager). The new one keeps the port to itself, so Windows may hold the port for up to about two minutes after a restart: the helper keeps trying for five minutes, and **Test connection** fails until then. A second copy started while one is running gives up after those five minutes and notes why in `steam_host_helper.log`; so does the new helper if an old copy (for example from an old Startup shortcut) still holds the port, and then Test connection shows the old copy's version.

The first stream may show Big Picture's one-time welcome tour ("Press STEAM to access your Library..."): click through it once and it doesn't come back. If Big Picture still covers games, Steam Link's advanced streaming settings may offer a launch mode of Desktop, which streams the Windows desktop instead of Big Picture (he then sees the desktop for a few seconds before the game appears and after it ends).

Limits: Steam Link itself can show the whole Steam library, so Lesson Gate cannot stop a child from starting other games once streaming. To limit this, use Steam Family View or a child Steam account that owns only approved games. The Pi 4/5 Steam Link client's availability on 64-bit Raspberry Pi OS is outside this app, so test it first. The helper uses plain HTTP; keep it on your home network.

## Nintendo Switch
Parent > Settings > **Nintendo Switch** puts a **Nintendo Switch** tile on his reward screen (Nintendo Switch Parental Controls must be set up in Nintendo's phone app first). His Switch keeps its own daily allotment from Nintendo's app, and Lesson Gate never changes it. When his rewards are open he can tap the tile and choose how much of his reward time to move to the Switch: 15, 30 or 60 minutes (those that fit), or all he has left. Lesson Gate adds it to the Switch as extra play time for today, the same as "extend play time" in Nintendo's app, takes it out of his reward time, and notes it in the log (with an optional phone alert, "He moves time to his Switch"). Before his missions are done, when time is up, in Grounded Mode and at night the tile is simply hidden. With no daily reward limit, one move is at most 3 hours. The extra time reaches the Switch when it is online; if Nintendo doesn't answer, nothing is taken from his reward time. **Check the Switch now** shows what Nintendo reports for today (played, its own limit, extra time) without changing anything.

Connecting: **Start Nintendo sign-in**, open the Nintendo link on a computer and sign in with the account that manages his Switch, right-click the red **Select this person** button and copy its link (it starts with `npf54789befb391a838://auth`), paste it, and choose his Switch. The login is kept on the Pi (never shown again) and only sent to Nintendo. **Disconnect** removes it; the Switch is left as it is.

This uses **pynintendoparental**, the unofficial library behind Home Assistant's Nintendo integration (installed by `update.sh` from `requirements.txt`). Nintendo doesn't support it, and it can stop working when Nintendo changes their servers, until the library is updated (`./update.sh` updates it); the Settings card shows the last check and any error.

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
- Waiting for the stream and returning to Lesson Gate rely on Steam's log wording and Steam Link's file layout, which Steam updates can change. The Steam Link log (Pi) and `steam_host_helper.log` (PC) show what happened.
