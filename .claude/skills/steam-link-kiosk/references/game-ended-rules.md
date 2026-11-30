# Deciding whether the game ended (app.py `game_check_answer`)

Inputs: the open reward session (its `started_ts`, `game_asked`, `game_seen`, `game_gone`, `gone_checks`) and
the helper's `/status` (`running`, `updating`, `started`, `launch`, `stream`, `sure_not_started`,
`steam_running`, `other_game`), or None when the helper can't tell (older helper, no answer, not Windows).

| Situation | Answer |
| --- | --- |
| Helper can't tell | Do nothing, and reset the "gone" count: only checks in a row may close |
| Running | Do nothing; remember `game_seen`; reset the "gone" count |
| Never seen running, Steam updating it | Wait, and push `game_asked` forward so the not-started timer restarts; after 10 minutes from the session start, close: "The game is still updating on the gaming PC. Pick something else, or try it later." |
| Seen running (or Steam logged a start) and now not running | Count it; close only after 3 checks in a row spanning at least 10 s. Usually 15 to 25 s after the game ends |
| Never seen running | Wait. Close after 4 minutes since `game_asked` **only if** the helper is sure it never started; say why: Steam isn't running / another game is open / it didn't start |

Why these numbers:

- **3 checks over 10 s**: Steam's log and registry can both briefly look empty between a launcher process and
  the real game, during a restart for an update, or while a log rotates. One empty check must never end a game.
- **4 minutes, and only when sure**: some games take minutes to show a window. Closing a game that was about
  to appear is worse than waiting.
- **10 minutes for updates**: a big update can take an hour; the child shouldn't stare at Big Picture that
  long. He can pick something else and try later.

Every close ends the session with a reason (`game_closed`, `game_not_started`, `game_updating`), writes a line
to the activity log, and tells the helper `/cancel`. Lesson Gate's own spoken messages go through the guard's
`say` (Piper or espeak on the Pi).

The parent can turn "back to Lesson Gate when the game closes" off (Games > Gaming PC) for games whose
launcher hides them from Steam.
