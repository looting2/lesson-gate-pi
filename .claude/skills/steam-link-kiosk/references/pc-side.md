# Gaming PC side (Windows): Steam's logs, registry and windows

Code: `scripts/steam_host_helper.py`. Everything below is read-only: the helper never writes Steam's files or
registry.

## Where things are

- Steam folder: `HKCU\Software\Valve\Steam\SteamPath` (stored with forward slashes,
  e.g. `c:/program files (x86)/steam`); default `C:\Program Files (x86)\Steam`.
- Logs: `<Steam>\logs\`. Steam moves a log to `<name>.previous.txt` at about 1 MB, so read the end of
  `<name>.previous.txt` followed by `<name>.txt` when the current file is short (`read_log`). When following a
  log live (`LogTail`), notice the file shrinking (rotated) and start from the top of the new one.

## Log lines we rely on

| Log | Line | Meaning |
| --- | --- | --- |
| `streaming_log.txt` | `Streaming started to <device> at <address>, audio channels = N, MTU = N` | Steam Link connected; Big Picture opens next. Regex: `Streaming started to .+ at .+, audio channels` |
| `streaming_log.txt` | `SynchronizeClientState(): setting activity to k_EStreamActivityIdle: ... Big Picture`, later `k_EStreamActivityGame: <name>` | what the stream is showing |
| `remote_connections.txt` | connection lines | a second place the connection shows up; watch both |
| `gameprocess_log.txt` | `AppID 105600 adding PID 9120 as a tracked process "C:\Games\X\x.exe" -args` | Steam started (or adopted) a process for the game. Some builds leave out the command line. Regex: `AppID (\d+) adding PID (\d+) as a tracked process(?: "?(.*?)"?)?\s*$` |
| `gameprocess_log.txt` | `AppID 105600 no longer tracking PID 9120` or `Game 105600 going away ... PID 9120` | that process ended |
| `content_log.txt` | `AppID 105600 state changed : <flags>,` | flags containing `App Running`, `Update Running` / `Update Started` tell running vs updating |

Steam also tracks crash reporters and driver updaters under the game's App ID, and they can outlive the game:
ignore programs matching `steamerrorreporter|crashhandler|crashreport|crashpad|nvngx_update|werfault`.

## Registry values (HKCU\Software\Valve\Steam)

- `RunningAppID`: the App ID Steam thinks is running (0 when none). Lags behind, and stays set when Steam
  crashes or is killed.
- `Apps\<id>\Running` = 1 while running; `Apps\<id>\Updating` = 1 while Steam updates it.
- `ActiveProcess\pid`: Steam's own process. If that process is gone or isn't `steam.exe`, Steam isn't really
  running and the other values are left over (`steam_alive`).

## Deciding "running"

`game_status` / `game_snapshot`:

1. Parse `gameprocess_log` into `{app_id: {pid: command}}` still tracked (adds minus removals).
2. A tracked process counts as the game only if it is alive, isn't a crash/update helper, and its image name
   matches the program in the log line (Windows reuses process numbers). If the process can't be read or the
   log line has no command line, count it only when the registry agrees.
3. Running = any live game process, or the registry says so (and Steam itself is alive).
4. Updating = not running, Steam alive, and `Apps\<id>\Updating` = 1 or `content_log` says updating.
5. Report `other_game` when another App ID has live processes: Steam runs one game at a time, so that explains
   "this one couldn't start".

## The launch sequence (`Launch` thread, one at a time; a new request replaces the previous one)

1. Start following `streaming_log`, `remote_connections` and `gameprocess_log` before anything else, so no
   line is missed.
2. If Steam isn't running, start the game now (starting a game starts Steam; Steam Link can't connect to a
   Steam that isn't running anyway).
3. Otherwise wait up to 90 s for `Streaming started to`, then up to 10 s for a Big Picture window, plus 2.5 s.
   After 90 s with no connection, start the game anyway.
4. `os.startfile("steam://rungameid/<id>")`. If the game is already running, bring its window forward instead.
5. Watch: for 2 minutes after the game's window appears (which may be many minutes later, after an update or
   a long load) and again after each new connection, check every 3 s and bring the game back to the front if
   Steam/Big Picture (`steam.exe`, `steamwebhelper.exe`) or the desktop (`explorer.exe`) is in front, at most
   3 times per window. Keep looking for a window for up to 15 minutes; give up on the whole job after 6 hours.
6. `/cancel` (sent by Lesson Gate whenever a game session ends for any reason other than starting another
   game): a game still held back waiting for Steam Link is not started; a running game is left alone but no
   longer put in front. A game Steam was already asked to start may still open once Steam is done.

Bringing a window to the front (`bring_to_front`): restore it first if it is minimized (games in exclusive
full screen minimize when they lose focus), then `SetForegroundWindow`. Windows only lets a background program
do that right after an input event, so if it fails, tap Alt and try again; if that fails too, attach to the
front window's input queue for a moment (`AttachThreadInput`), `BringWindowToTop`, and try once more. Declare
ctypes argument types for 64-bit Python (`win32()`), or handles get truncated.

## Pausing at time-up

`/pause` presses the game's pause key (Esc, P, Space, Enter or Pause) with `keybd_event` on Windows or
`xdotool` on Linux; then the Pi closes Steam Link two seconds later. The game stays open, paused, on the PC.
