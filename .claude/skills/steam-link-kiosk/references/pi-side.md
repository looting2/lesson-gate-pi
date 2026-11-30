# Pi side: Steam Link's processes, logs, Start Playing and closing

Code: `scripts/reward_guard.py`, `scripts/virtual_keyboard.py`, `scripts/kiosk.sh`.

## Starting Steam Link

- The child taps a game in Lesson Gate (Chromium kiosk). `app.py` `/play/<id>` asks the PC helper to launch
  (with `after_stream`, so it waits for the connection) and marks a launch request; the guard polls
  `/kiosk/launch` every second and starts Steam Link itself, inside the desktop session, so it has the same
  environment as when a person starts it. Output goes to `data/steamlink.log`.
- Start it in a new process group (`start_new_session`) and remember the group id in
  `$XDG_RUNTIME_DIR/lesson-gate-steamlink.pgid`, so a restarted guard can still close it. Drop that number when
  nothing in the group is Steam Link any more: a stale number must never make the guard signal other programs.
- `STEAMLINK_COMMAND` in `.env` can name a different launcher (flatpak and so on); a generic name like `bash`
  or `flatpak` is never matched by name, only through the process group.

## Recognising Steam Link's processes

- Program: `~/.local/share/SteamLink/bin/shell` (process name `shell`), plus `steamlink-cec` / `cec-client`
  helpers. Launchers: `/usr/bin/steamlink`, `.../SteamLink/steamlink.sh`, `steamlinkdeps` (shell scripts: look
  at the script a `bash`/`sh` process runs; with `#!/usr/bin/env bash`, `env` runs first).
- Match by program file (`/steamlink/` in the path, or a name starting with `steamlink`), not by "the command
  line mentions steamlink": `less ~/steamlink.log` or `grep steamlink` would match.
- On first start (or after an update) the launcher downloads before the real program appears: wait up to
  120 s for `shell` before pressing anything.

## Has the stream started?

Steam Link's client log: `/tmp/streaming_client.log` or
`~/.local/share/Valve Corporation/SteamLink/streaming_client.log`. `Starting Streaming` or
`Got control packet` written after the launch means the stream is up. Remember each log's size before the
launch and only read what came after (a shorter file means a new log: read it all). The PC helper's `/status`
also reports `stream: true` once Steam logged the connection; the Pi uses either.

## Pressing Start Playing

Steam Link opens on its home screen with Start Playing highlighted, so one Enter starts the stream.

- Use a real key: `virtual_keyboard.press_enter()` creates a uinput keyboard, waits 1 s for the desktop to find
  it, presses and releases Enter, and destroys it. `wtype`'s Enter arrives as Escape (it uses its own keymap),
  which closes Steam Link. `/dev/uinput` needs `sudo ./scripts/allow_virtual_keyboard.sh` once (a udev rule
  and the `input` group).
- Wait for Steam Link's program, then the parent's delay (Games > Gaming PC, default 6 s) for its screen.
- Skip the press if the stream already started (he pressed it himself) or the PC saw the connection, if a
  newer launch replaced this one, if Steam Link closed, or if the game session already ended. An Enter during
  a stream reaches the game as Escape.
- Log every decision; "Steam Link processes 10 s later" helps when a parent says it closed by itself.

## Closing Steam Link

`close_steamlink(reason)`: SIGTERM to the remembered process group and to every recognised Steam Link
process, wait 3 s, SIGKILL whatever is left, forget the group. Never while a launch is starting (a shared
lock). The kiosk loop then reopens Chromium on Lesson Gate. Close at time-up (after the pause key), when the
game ended, and when it never started.

## Checking for the end of the game

During a games session the guard calls `/kiosk/game-check` every 5 seconds; Lesson Gate asks the helper's
`/status` and answers `none` or `close` with something to say. The rules are in `game-ended-rules.md`. If
Steam Link is still running after a `close` (a race), the next check-in closes it.
