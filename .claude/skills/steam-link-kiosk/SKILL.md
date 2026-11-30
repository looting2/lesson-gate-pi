---
name: steam-link-kiosk
description: Hard-won knowledge for driving Steam Link and Steam Remote Play from a Raspberry Pi kiosk with a helper on the gaming PC - starting a game on the PC so it streams in front of Big Picture, pressing Start Playing on the Pi, telling when a game has really ended, and closing Steam Link cleanly. Use it whenever work touches Lesson Gate's game flow (scripts/steam_host_helper.py, scripts/reward_guard.py, scripts/virtual_keyboard.py, the /play, /kiosk/launch or /kiosk/game-check routes), or whenever anyone wants to launch, watch, detect or close Steam games, Steam Link or Remote Play sessions from code - even if they only say "the game opens behind Big Picture", "Steam Link closes by itself", "it doesn't notice the game ended" or "automate Steam on my PC".
---

# Steam Link kiosk: what we learned

Lesson Gate lets a child earn game time on a Raspberry Pi 5 (Pi OS, labwc/Wayland) that streams games from
a Windows gaming PC with Steam Link. Getting that to feel like "tap a game, it plays; quit, you're back" took a
lot of research and several failed designs. This skill records what is true about Steam, Steam Link and Remote
Play, so you don't rediscover it, and where each answer lives in the code.

The two halves:

- **Gaming PC**: `scripts/steam_host_helper.py` (standard library, one file; Windows is the supported host,
  Linux partly). A small token-protected HTTP server on port 8765: `/ping` (the dashboard's connection test), `/launch`,
  `/status`, `/cancel`, `/pause`.
  It only ever opens `steam://rungameid/<digits>`.
- **Pi**: `scripts/reward_guard.py` (started by `scripts/kiosk.sh`) starts and closes Steam Link and asks
  Lesson Gate every 5 seconds whether the game ended; `scripts/virtual_keyboard.py` presses Enter;
  `app.py` holds the rules (`play`, `kiosk_launch_request`, `kiosk_game_check`, `game_check_answer`).

Before changing any of this, read the relevant reference file:

- `references/pc-side.md`: Steam's logs and registry values on Windows, their exact line formats, the launch
  sequence and the "keep the game in front" watcher.
- `references/pi-side.md`: Steam Link's processes and logs on the Pi, pressing Start Playing, closing it.
- `references/game-ended-rules.md`: how the Pi decides the game closed, never started or is still updating,
  with the timings and why each one is what it is.

## The facts that matter most

These are the ones that each cost a broken release. Keep them in mind even for small changes.

1. **Remote Play streams whatever window is in front on the PC.** When Steam Link connects, Steam opens Big
   Picture for the stream. A game started before that ends up *behind* Big Picture, and the child sees Big
   Picture instead of the game. So the helper waits for the connection (`Streaming started to ...` in
   `<Steam>\logs\streaming_log.txt` or `remote_connections.txt`), waits for Big Picture to open, settles a
   moment, then starts the game; afterwards it brings the game back to the front if Big Picture or the desktop
   covers it (a few times, for two minutes, and again after each new connection).
2. **Enter typed with `wtype` reaches Steam Link as Escape**, which closes it. Start Playing is pressed with a
   real key from a short-lived `/dev/uinput` keyboard (`virtual_keyboard.py`; needs the one-time
   `sudo ./scripts/allow_virtual_keyboard.sh`). Never press it once the stream has started: on the PC the key
   arrives as Escape too, and pauses or quits the game.
3. **Steam Link's real program is `~/.local/share/SteamLink/bin/shell`**, a process named just `shell`.
   `/usr/bin/steamlink` is only a launcher script. Find Steam Link by program file (a `/steamlink/` folder or a
   name starting with `steamlink`) and by the process group the guard started it in, never by a loose name
   match that could hit an editor or grep. Close it with SIGTERM to the whole group, then SIGKILL after 3 s.
4. **Steam Link does not close when the game ends.** It keeps streaming Big Picture. Something on the Pi has to
   notice the game ended and close Steam Link; nothing in Steam does it.
5. **"Is the game running?" has no single reliable answer on Windows.** The registry (`RunningAppID`,
   `Apps\<id>\Running`) lags and is left behind when Steam crashes; `gameprocess_log.txt` says which processes
   Steam tracks for the game, but process numbers get reused and crash reporters are tracked too. Combine them
   (see `references/pc-side.md`) and lean towards "running": wrongly saying "closed" throws the child out of a
   game, wrongly saying "running" only costs a few seconds.
6. **The helper must run in the logged-in desktop session** (a Startup shortcut), not as a Windows service:
   from a service Steam cannot show the game window.
7. **Some games hand over to another launcher** (EA app, Ubisoft Connect, Battle.net) and can look closed to
   Steam while they run. That's why "back to Lesson Gate when the game closes" has its own off switch.

## How to work on it

- **Change one side at a time, and bump its version.** The helper reports `VERSION` (now 3) in `/status`; the
  guard sends its `VERSION` (now 2) with each check-in. The dashboard shows both, and older versions must keep
  working (a missing field means "can't tell", never "closed").
- **Never make a stale signal end a session.** Every "the game is gone" path needs several checks in a row
  over a minimum time, and "the game never started" needs the helper to be sure (it started the game, Steam
  logged no process for it, nothing says it runs, and Big Picture or the desktop is in front).
- **Log what you decide.** The helper writes `steam_host_helper.log` next to itself; the guard writes
  `data/steamlink.log` (Parent > Games > View Steam Link log). When a parent reports a problem, those two logs
  are the evidence: ask for them before guessing.
- **Test with stand-ins.** `tests/test_lesson_gate.py` fakes the helper's answers, Steam's log text and the
  Pi's process list; real Steam and Steam Link aren't available in a sandbox. Add a test for each new rule with
  log lines copied in the exact formats from `references/pc-side.md`.
- **Keep the helper safe**: token checked with `hmac.compare_digest`, only digits accepted as an App ID, plain
  HTTP on the home network only (never port-forwarded), and it reads Steam's logs and registry but never
  writes them.

## When something new comes up

Steam changes. If a log line or registry value stops matching, find what Steam writes now (ask the parent for
the relevant `<Steam>\logs\*.txt` file, or the Pi's `streaming_client.log`), widen the pattern rather than
replace it so older Steam builds still work, and update the reference file here with the new format and the
date you saw it.
