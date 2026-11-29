import json
import sqlite3

import pytest

import app as lesson_app
import questions as qlib
from conftest import (SECRET_MATH, SECRET_SPELLING, add_question, answer, complete_all, csrf, current,
                      post_answer, retire_seed_questions, right_answer, solve)


def tiles(html):
    return html.count("data-reward-tile")


def toggle(client, path):
    return client.post(path, data={"csrf_token": csrf(client)})


# ---- child dashboard --------------------------------------------------
def test_incomplete_shows_mission_interface(client):
    html = client.get("/").text
    assert 'id="round"' in html and "Hi, Buddy!" in html
    assert "Choose What You Want to Do" not in html


def test_complete_shows_dashboard_reward_workspace(client):
    complete_all(client)
    html = client.get("/").text
    assert 'class="sidebar"' in html and 'class="workspace"' in html
    assert "Choose What You Want to Do" in html and "Great work! Pick one." in html
    assert html.count("mission-btn done") == 3 and "Rewards" in html


def test_complete_shows_exactly_two_tiles_games_first(client):
    complete_all(client)
    html = client.get("/").text
    assert tiles(html) == 2
    assert html.index('id="tile-games"') < html.index('id="tile-youtube"')
    assert 'width="96" height="96"' in html


def test_rewards_hidden_before_completion(client):
    solve(client, "math")
    html = client.get("/").text
    assert tiles(html) == 0 and "tile-games" not in html and "/youtube-kids" not in html


def test_completed_mission_cannot_be_reopened(client):
    assert solve(client, "math")["complete"]
    assert client.get("/round/math").status_code == 409
    assert client.post("/round/math/answer", json={"question_id": 1, "answer": "x"}).status_code == 409
    html = client.get("/?m=math").text
    assert 'href="/?m=math"' not in html and 'data-kind="math"' not in html


def test_completion_persists_in_sqlite(client, data_dir):
    assert solve(client, "math")["complete"]
    lesson_app._ready_paths.clear()  # simulate a service restart
    row = sqlite3.connect(data_dir / "lesson_gate.db").execute(
        "select status, score from missions where kind='math' and day=?", (lesson_app.today(),)).fetchone()
    assert row == ("complete", 100)
    assert "mission-btn done" in client.get("/").text


def test_child_html_and_api_do_not_expose_answers(parent):
    retire_seed_questions(parent)
    add_question(parent, "math", "What is 3 x 2577?", SECRET_MATH)
    add_question(parent, "spelling", "A swimming pet in a bowl", SECRET_SPELLING, qtype="letters")
    parent.post("/logout")
    for kind in ("math", "spelling"):
        assert SECRET_MATH not in parent.get(f"/?m={kind}").text
        payload = parent.get(f"/round/{kind}").text
        assert SECRET_MATH not in payload and SECRET_SPELLING not in payload
    assert "answer" not in current(parent, "math")["question"]


# ---- rounds -----------------------------------------------------------
def fill_bank(client, n=6):
    retire_seed_questions(client)
    for i in range(n):
        add_question(client, "math", f"{i} + 1 = ?", str(i + 1))


def test_round_has_five_questions_and_needs_four(parent):
    fill_bank(parent, 8)
    first = current(parent, "math")
    assert first["total"] == 5 and first["position"] == 0
    replies = []
    for step in range(5):
        q = current(parent, "math")["question"]
        # miss the first question three times, answer the rest correctly
        if step == 0:
            for _ in range(3):
                reply = post_answer(parent, "math", q["id"], "no").json()
            assert reply["advance"] and "revealed" in reply
        else:
            reply = post_answer(parent, "math", q["id"], right_answer("math", q["id"])).json()
        replies.append(reply)
    assert replies[-1]["complete"]  # 4 of 5 passes
    assert parent.get("/round/math").status_code == 409


def test_failed_round_offers_fresh_set(parent):
    fill_bank(parent, 8)
    for _ in range(5):
        q = current(parent, "math")["question"]
        for _ in range(3):
            reply = post_answer(parent, "math", q["id"], "no").json()
    assert reply["round_failed"] and not reply["complete"]
    fresh = current(parent, "math")
    assert fresh["state"] == "question" and fresh["position"] == 0


def test_hint_then_explanation_ladder(parent):
    retire_seed_questions(parent)
    add_question(parent, "math", "2 + 2 = ?", "4", hint="Count on your fingers", explanation="Two and two make four")
    first = answer(parent, "math", "9").json()
    assert "try again" in first["message"].lower() and first["hint"] == "Count on your fingers"
    second = answer(parent, "math", "9").json()
    assert second["explanation"] == "Two and two make four"
    third = answer(parent, "math", "4").json()
    assert third["correct"] and third["results"] == ["third"]
    assert third["round_failed"] and not third["complete"]  # right only after the explanation: not counted
    assert answer(parent, "math", "4").json()["complete"]  # a fresh set, answered right first time


def test_correct_after_hint_counts_but_third_try_does_not(parent):
    fill_bank(parent, 8)
    results = []
    for step in range(5):
        q = current(parent, "math")["question"]
        right = right_answer("math", q["id"])
        if step < 2:  # right on the third try (after help) does not count toward passing
            post_answer(parent, "math", q["id"], "no")
            post_answer(parent, "math", q["id"], "no")
        reply = post_answer(parent, "math", q["id"], right).json()
        results = reply["results"]
    assert results[:2] == ["third", "third"]
    assert reply["round_failed"]  # only 3 of 5 counted


def test_wrong_question_id_rejected(parent):
    fill_bank(parent, 3)
    assert post_answer(parent, "math", 999999, "1").status_code == 409


def test_bank_smaller_than_round_uses_all(client):
    assert current(client, "math")["total"] == 1


def test_typing_requires_configured_accuracy(client):
    assert not answer(client, "typing", "The little").json()["correct"]
    assert answer(client, "typing", lesson_app.DEFAULT_MISSIONS["typing"][1]).json()["complete"]


def test_unapproved_and_retired_questions_never_served(parent):
    retire_seed_questions(parent)
    assert current(parent, "math")["state"] == "empty"
    with lesson_app.database() as c:
        lesson_app.add_question(c, "math", {"prompt": "5 + 5 = ?", "answer": "10"}, "draft")
    assert current(parent, "math")["state"] == "empty"
    toggle(parent, "/parent/questions/1/approve")
    served = current(parent, "math")
    assert served["question"]["prompt"] == "5 + 5 = ?"
    toggle(parent, "/parent/questions/1/retire")
    assert current(parent, "math")["state"] == "empty"


# ---- typing -----------------------------------------------------------
SENTENCE = lesson_app.DEFAULT_MISSIONS["typing"][1]


def test_one_missed_letter_no_longer_ruins_the_score():
    skipped = SENTENCE.replace("little", "ittle")
    assert qlib.typing_score(SENTENCE, skipped) >= 95
    assert qlib.typing_score(SENTENCE, SENTENCE) == 100
    assert qlib.typing_score(SENTENCE, "completely different words here") < 50


def test_typing_ignores_extra_spaces(client):
    messy = "  " + SENTENCE.replace(" ", "  ") + "  "
    assert answer(client, "typing", messy).json()["complete"]


def test_typing_capitals_and_punctuation_count():
    assert qlib.typing_score(SENTENCE, SENTENCE.lower()) < 100
    assert qlib.typing_score(SENTENCE, SENTENCE.rstrip(".")) < 100


def test_missed_words_reported():
    assert qlib.missed_words(SENTENCE, "The little green dog jumped over the rock.") == ["frog"]
    assert qlib.missed_words(SENTENCE, SENTENCE) == []
    assert qlib.missed_words(SENTENCE, "The little green frog jumped over the") == ["rock"]  # no stray full stop


def test_typing_failure_names_the_words_to_check(client):
    reply = answer(client, "typing", "The little green dog jumped over the cat.").json()
    assert not reply["correct"] and "Check: frog" in reply["message"]


def test_strict_typing_setting_reaches_the_child(parent):
    assert current(parent, "typing")["question"]["strict"] is False
    base = {"csrf_token": csrf(parent), "child_name": "Sam", "typing_accuracy": 90, "round_size": 5, "round_pass": 4}
    parent.post("/parent/settings", data={**base, "typing_strict": "1"})
    assert current(parent, "typing")["question"]["strict"] is True
    parent.post("/parent/settings", data=base)
    assert current(parent, "typing")["question"]["strict"] is False


# ---- question types ---------------------------------------------------
def test_choice_question_scored_on_server(parent):
    retire_seed_questions(parent)
    add_question(parent, "math", "Which is even?", "8", qtype="choice", wrong_choices="3\n5\n7")
    q = current(parent, "math")["question"]
    assert sorted(q["choices"]) == ["3", "5", "7", "8"]
    assert not post_answer(parent, "math", q["id"], "3").json()["correct"]
    assert post_answer(parent, "math", q["id"], "8").json()["complete"]


def test_letters_question(parent):
    retire_seed_questions(parent)
    add_question(parent, "spelling", "A place where you learn", "School", qtype="letters")
    q = current(parent, "spelling")["question"]
    assert sorted(q["tiles"]) == sorted("school") and "word" not in q and "school" not in json.dumps(q)
    assert post_answer(parent, "spelling", q["id"], "SCHOOL").json()["complete"]


def test_order_question(parent):
    retire_seed_questions(parent)
    add_question(parent, "math", "Smallest to biggest", qtype="order", items="2\n5\n9\n12")
    q = current(parent, "math")["question"]
    assert sorted(q["items"]) == sorted(["2", "5", "9", "12"])
    assert not post_answer(parent, "math", q["id"], ["12", "9", "5", "2"]).json()["correct"]
    assert post_answer(parent, "math", q["id"], ["2", "5", "9", "12"]).json()["complete"]


@pytest.mark.parametrize("subject,fields", [
    ("math", {"qtype": "choice", "answer": "4", "wrong_choices": "3"}),            # too few wrong choices
    ("math", {"qtype": "order", "items": "a\nb"}),                                  # too few items
    ("math", {"qtype": "order", "items": "a\na\nb"}),                               # duplicates
    ("spelling", {"qtype": "letters", "answer": "two words"}),                      # not a single word
    ("spelling", {"qtype": "letters", "answer": "a"}),                              # too short
    ("typing", {"qtype": "choice", "answer": "x", "wrong_choices": "a\nb"}),        # wrong type for subject
    ("math", {"qtype": "entry", "answer": ""}),                                     # no answer
])
def test_invalid_questions_rejected(parent, subject, fields):
    assert add_question(parent, subject, "A question", **fields).status_code == 400


def test_arithmetic_mismatch_is_flagged_for_parent():
    _, payload, *_ = qlib.normalize("math", {"qtype": "entry", "prompt": "38 + 25 = ?", "answer": "64"})
    assert "63" in payload["flag"]
    _, payload, *_ = qlib.normalize("math", {"qtype": "entry", "prompt": "38 + 25 = ?", "answer": "63"})
    assert "flag" not in payload


def test_speak_route_runs_espeak_without_exposing_word(parent, monkeypatch):
    retire_seed_questions(parent)
    add_question(parent, "spelling", "A place to learn", "school", qtype="letters")
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/espeak-ng")
    calls = []

    class Done:
        stdout = b"RIFFwav"

    monkeypatch.setattr(lesson_app.subprocess, "run", lambda cmd, **k: calls.append(cmd) or Done())
    assert current(parent, "spelling")["question"]["can_speak"] is True
    r = parent.get("/round/spelling/speak")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and calls[0][-1] == "school"
    retire_seed_questions(parent)
    add_question(parent, "math", "1 + 1 = ?", "2")
    assert parent.get("/round/math/speak").status_code == 404


# ---- daily gate -------------------------------------------------------
def test_no_missions_never_unlocks(parent):
    for kind in lesson_app.KINDS:
        parent.post(f"/parent/mission/{kind}", data={"csrf_token": csrf(parent), "title": kind})  # inactive
    assert parent.get("/youtube-kids").status_code == 403
    assert tiles(parent.get("/").text) == 0


def test_new_day_requires_new_missions(client, monkeypatch):
    complete_all(client)
    assert client.get("/youtube-kids").status_code == 302
    monkeypatch.setattr(lesson_app, "today", lambda: "2999-01-01")
    assert client.get("/youtube-kids").status_code == 403


def test_optional_mission_not_needed(parent):
    parent.post("/parent/mission/spelling", data={"csrf_token": csrf(parent), "title": "Spelling", "active": "1"})
    solve(parent, "math")
    solve(parent, "typing")
    assert parent.get("/youtube-kids").status_code == 302


def test_publishing_reopens_the_subject_mission(parent):
    assert solve(parent, "math")["complete"]
    add_question(parent, "math", "9 + 9 = ?", "18")
    assert parent.get("/round/math").status_code == 200  # reopened with the new bank


def test_parent_can_reopen_mission(parent):
    solve(parent, "math")
    parent.post("/parent/mission/math/reset", data={"csrf_token": csrf(parent)})
    assert current(parent, "math")["state"] == "question"


def test_round_settings_validated_and_applied(parent):
    fill_bank(parent, 8)
    base = {"csrf_token": csrf(parent), "child_name": "Sam", "typing_accuracy": 90}
    assert parent.post("/parent/settings", data={**base, "round_size": 3, "round_pass": 4}).status_code == 400
    assert parent.post("/parent/settings", data={**base, "round_size": 3, "round_pass": 2}).status_code == 303
    assert current(parent, "math")["total"] == 3


# ---- YouTube ----------------------------------------------------------
def test_youtube_rejects_incomplete(client):
    assert client.get("/youtube-kids").status_code == 403


def test_youtube_redirects_after_completion(client, monkeypatch):
    complete_all(client)
    r = client.get("/youtube-kids")
    assert r.status_code == 302 and r.headers["location"] == lesson_app.DEFAULT_YOUTUBE_URL
    monkeypatch.setenv("YOUTUBE_DESTINATION_URL", "https://example.test/kids")
    assert client.get("/youtube-kids").headers["location"] == "https://example.test/kids"


# ---- Steam games ------------------------------------------------------
def add_game(client, name="Test Game", app_id="440"):
    return client.post("/parent/games", data={"csrf_token": csrf(client), "name": name, "app_id": app_id})


@pytest.fixture
def steam(monkeypatch):
    calls = []
    monkeypatch.setenv("ALLOW_STEAM_LAUNCH", "true")
    monkeypatch.setattr(lesson_app, "notify_gaming_pc", lambda app_id: calls.append(("pc", app_id)))
    monkeypatch.setattr(lesson_app, "open_steam_link", lambda: calls.append(("link",)))
    return calls


def test_play_requires_completion(parent, steam):
    add_game(parent)
    assert parent.post("/play/1").status_code == 403
    assert steam == []


def test_game_picker_lists_only_enabled_games(parent):
    add_game(parent, "Visible Game", "440")
    add_game(parent, "Hidden Game", "570")
    toggle(parent, "/parent/games/2/toggle")
    complete_all(parent)
    html = parent.get("/?m=games").text
    assert "Visible Game" in html and "Hidden Game" not in html and "440" not in html


def test_play_starts_enabled_game_after_completion(parent, steam):
    add_game(parent, "Test Game", "https://store.steampowered.com/app/440/Team_Fortress_2/")
    complete_all(parent)
    assert parent.post("/play/1").status_code == 200
    assert steam == [("pc", "440"), ("link",)]


def test_disabled_game_cannot_be_played(parent, steam):
    add_game(parent)
    complete_all(parent)
    toggle(parent, "/parent/games/1/toggle")
    assert parent.post("/play/1").status_code == 404 and steam == []


def test_safe_mode_does_not_launch(parent, monkeypatch):
    calls = []
    monkeypatch.setattr(lesson_app, "notify_gaming_pc", lambda a: calls.append(a))
    add_game(parent)
    complete_all(parent)
    assert "Safe test mode" in parent.post("/play/1").json()["message"] and calls == []


def test_games_can_be_added_removed_and_validated(parent):
    assert add_game(parent, "A", "440").status_code == 303
    assert add_game(parent, "Dup", "440").status_code == 409
    assert add_game(parent, "Bad", "not-a-number").status_code == 400
    assert add_game(parent, "Bad", "440; rm -rf /").status_code == 400
    assert toggle(parent, "/parent/games/1/delete").status_code == 303
    assert "No games yet" in parent.get("/parent").text


# ---- services and websites --------------------------------------------
def add_site(client, name="Khan Kids", url="https://www.khanacademy.org/"):
    return client.post("/parent/websites", data={"csrf_token": csrf(client), "name": name, "url": url})


def test_website_becomes_tile_and_redirects_after_completion(parent):
    add_site(parent)
    assert parent.get("/site/1").status_code == 403
    complete_all(parent)
    html = parent.get("/").text
    assert tiles(html) == 3 and 'href="/site/1"' in html and "khanacademy.org" not in html
    r = parent.get("/site/1")
    assert r.status_code == 302 and r.headers["location"] == "https://www.khanacademy.org/"


def test_website_urls_validated(parent):
    add_site(parent, "Plain", "example.org")
    assert "https://example.org" in parent.get("/parent").text
    assert add_site(parent, "Bad", "javascript:alert(1)").status_code == 400
    assert add_site(parent, "Bad", "ftp://example.org").status_code == 400


def test_disabled_website_hidden_and_blocked(parent):
    add_site(parent)
    complete_all(parent)
    toggle(parent, "/parent/websites/1/toggle")
    assert tiles(parent.get("/").text) == 2 and parent.get("/site/1").status_code == 404


def test_youtube_switch_turns_service_off(parent):
    complete_all(parent)
    toggle(parent, "/parent/services/youtube/toggle")
    html = parent.get("/").text
    assert "tile-youtube" not in html and tiles(html) == 1
    assert parent.get("/youtube-kids").status_code == 403
    toggle(parent, "/parent/services/youtube/toggle")
    assert parent.get("/youtube-kids").status_code == 302


def test_games_switch_turns_service_off(parent, steam):
    add_game(parent)
    complete_all(parent)
    toggle(parent, "/parent/services/games/toggle")
    assert "tile-games" not in parent.get("/").text
    assert "Pick a Game" not in parent.get("/?m=games").text
    assert parent.post("/play/1").status_code == 403


def test_all_services_off_shows_message(parent):
    complete_all(parent)
    toggle(parent, "/parent/services/games/toggle")
    toggle(parent, "/parent/services/youtube/toggle")
    html = parent.get("/").text
    assert tiles(html) == 0 and "No rewards are turned on" in html


def test_website_name_is_escaped(parent):
    add_site(parent, "<b>x</b>", "https://example.org")
    complete_all(parent)
    assert "<b>x</b>" not in parent.get("/").text


# ---- parent auth ------------------------------------------------------
PARENT_POSTS = [
    "/parent/settings", "/parent/rewards", "/parent/mission/math", "/parent/mission/math/reset",
    "/parent/questions", "/parent/questions/1/approve", "/parent/questions/1/retire",
    "/parent/questions/1/delete", "/parent/batches/1/approve", "/parent/batches/1/discard",
    "/ai/homework", "/parent/games", "/parent/games/1/toggle", "/parent/games/1/delete",
    "/parent/services/games/toggle", "/parent/websites", "/parent/websites/1/toggle",
    "/parent/websites/1/delete",
]


@pytest.mark.parametrize("path", PARENT_POSTS)
def test_parent_posts_require_authentication(client, path):
    assert client.post(path, data={}).status_code == 403


def test_parent_page_requires_login(client):
    html = client.get("/parent").text
    assert "Parent access" in html and "Parent Control Center" not in html
    assert client.get("/site/1").status_code == 403


def test_login_rejects_wrong_password_and_throttles(client):
    for _ in range(5):
        assert client.post("/login", data={"password": "nope"}).status_code == 401
    assert client.post("/login", data={"password": "test-password"}).status_code == 429


def test_parent_login_by_pin_and_csrf_enforced(client):
    assert client.post("/login", data={"pin": "13579"}).status_code == 303
    assert "Parent Control Center" in client.get("/parent").text
    assert client.post("/parent/rewards", data={"action": "lock"}).status_code == 403
    assert client.post("/parent/rewards", data={"action": "lock", "csrf_token": csrf(client)}).status_code == 303


def test_manual_lock_blocks_rewards(parent):
    complete_all(parent)
    parent.post("/parent/rewards", data={"action": "lock", "csrf_token": csrf(parent)})
    assert parent.get("/youtube-kids").status_code == 403 and tiles(parent.get("/").text) == 0


def test_grounded_mode_keeps_missions_but_no_rewards(parent):
    parent.post("/parent/rewards", data={"action": "ground", "days": "", "csrf_token": csrf(parent)})
    page = parent.get("/").text
    assert "grounded-chip" in page and "A parent will turn them back on" in page
    assert 'id="round"' in page  # he can still answer questions
    complete_all(parent)
    page = parent.get("/").text
    assert tiles(page) == 0 and "You finished today's missions" in page
    assert parent.get("/youtube-kids").status_code == 403
    parent.post("/parent/rewards", data={"action": "override", "csrf_token": csrf(parent)})
    assert tiles(parent.get("/").text) == 0  # grounding wins over "Unlock for today"
    assert "Grounded Mode on" in parent.get("/parent").text
    parent.post("/parent/rewards", data={"action": "unground", "csrf_token": csrf(parent)})
    page = parent.get("/").text
    assert tiles(page) > 0 and "grounded-chip" not in page


def test_grounded_mode_ends_by_itself(parent, monkeypatch):
    parent.post("/parent/rewards", data={"action": "ground", "days": "2", "csrf_token": csrf(parent)})
    complete_all(parent)
    page = parent.get("/").text
    assert tiles(page) == 0 and "They come back on " in page
    day = lesson_app.date.fromisoformat(lesson_app.today())
    monkeypatch.setattr(lesson_app, "today", lambda: (day + lesson_app.timedelta(days=1)).isoformat())
    assert "They come back tomorrow" in parent.get("/").text
    monkeypatch.setattr(lesson_app, "today", lambda: (day + lesson_app.timedelta(days=2)).isoformat())
    with lesson_app.database() as c:
        assert lesson_app.gate(c)["locked"] is False


def test_grounded_mode_rejects_odd_lengths(parent):
    r = parent.post("/parent/rewards", data={"action": "ground", "days": "365", "csrf_token": csrf(parent)})
    assert r.status_code in (303, 400)
    with lesson_app.database() as c:
        assert lesson_app.gate(c)["locked"] is False


def test_parent_output_is_escaped(parent):
    parent.post("/parent/settings", data={"csrf_token": csrf(parent), "child_name": "<script>x</script>", "typing_accuracy": 90})
    assert "<script>x</script>" not in parent.get("/parent").text
    assert "<script>x</script>" not in parent.get("/").text
    add_question(parent, "math", "<img src=x onerror=alert(1)>", "1")
    assert "<img src=x" not in parent.get("/parent").text


# ---- Claude homework sets --------------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def fake_questions():
    return [
        {"qtype": "entry", "prompt": "40 + 2 = ?", "answer": "42", "wrong_choices": [], "items": [], "hint": "Add tens", "explanation": "42"},
        {"qtype": "choice", "prompt": "Which is odd?", "answer": "7", "wrong_choices": ["2", "4", "6"], "items": [], "hint": "", "explanation": ""},
        {"qtype": "order", "prompt": "Small to big", "answer": "", "wrong_choices": [], "items": ["1", "5", "9"], "hint": "", "explanation": ""},
        {"qtype": "choice", "prompt": "Broken", "answer": "x", "wrong_choices": [], "items": [], "hint": "", "explanation": ""},
    ]


@pytest.fixture
def fake_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen = {}

    def fake(subject, notes, images, count):
        seen.update(subject=subject, notes=notes, images=images, count=count)
        return fake_questions()

    monkeypatch.setattr(lesson_app, "call_claude_batch", fake)
    return seen


def upload(parent, files=None, **data):
    form = {"csrf_token": csrf(parent), "subject": "math", "notes": "addition", "count": "8", **data}
    return parent.post("/ai/homework", data=form, files=files or [])


def test_homework_set_is_draft_until_approved(parent, fake_claude):
    retire_seed_questions(parent)
    r = upload(parent, files=[("files", ("hw.png", PNG, "image/png")), ("files", ("hw2.png", PNG, "image/png"))])
    assert r.status_code == 303 and len(fake_claude["images"]) == 2
    page = parent.get("/parent").text
    assert "40 + 2 = ?" in page and "Draft set to review" in page
    assert page.count("Broken") == 0  # invalid question dropped by validation
    assert current(parent, "math")["state"] == "empty"  # not visible to the child
    assert "40 + 2" not in parent.get("/?m=math").text


def test_approved_homework_set_reaches_the_child(parent, fake_claude):
    retire_seed_questions(parent)
    solve_before = None
    upload(parent, files=[("files", ("hw.png", PNG, "image/png"))])
    assert parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)}).status_code == 303
    served = current(parent, "math")
    assert served["total"] == 3
    prompts = set()
    for _ in range(3):
        q = current(parent, "math")["question"]
        prompts.add(q["prompt"])
        post_answer(parent, "math", q["id"], right_answer("math", q["id"]))
    assert prompts == {"40 + 2 = ?", "Which is odd?", "Small to big"}
    assert parent.get("/round/math").status_code == 409


def test_discarded_set_removed(parent, fake_claude):
    upload(parent, files=[("files", ("hw.png", PNG, "image/png"))])
    parent.post("/parent/batches/1/discard", data={"csrf_token": csrf(parent)})
    assert "Draft set to review" not in parent.get("/parent").text


def test_homework_upload_validation(parent, fake_claude):
    assert upload(parent, subject="art").status_code == 400
    assert upload(parent, count="2").status_code == 400
    assert upload(parent, notes="").status_code == 400  # needs a photo or a note
    bad = upload(parent, files=[("files", ("a.png", b"not an image", "image/png"))])
    assert bad.status_code == 400
    many = [("files", (f"{i}.png", PNG, "image/png")) for i in range(6)]
    assert upload(parent, files=many).status_code == 400
    assert fake_claude == {}  # Claude never called for invalid input


def test_homework_requires_api_key(parent, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert upload(parent).status_code == 400


def test_claude_failure_is_reported(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lesson_app, "call_claude_batch", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert upload(parent).status_code == 502


def test_all_invalid_claude_output_rejected(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lesson_app, "call_claude_batch", lambda *a: [{"qtype": "bogus"}, "junk"])
    assert upload(parent).status_code == 502


# ---- misc -------------------------------------------------------------
def test_no_handwriting_remains(client):
    assert client.post("/handwriting").status_code in (404, 405)
    assert client.post("/answer/math", json={"answer": "63"}).status_code in (404, 405)


def test_weekly_report_renders(parent):
    complete_all(parent)
    html = parent.get("/parent").text
    assert "Weekly Progress" in html and "3/3" in html


def test_old_single_question_migrates_into_bank(data_dir):
    with sqlite3.connect(data_dir / "lesson_gate.db") as db:
        db.execute("create table settings(key text primary key, value text)")
        db.execute("insert into settings values('math_prompt','10 + 10 = ?'),('math_answer','20')")
    lesson_app._ready_paths.clear()
    with lesson_app.database() as c:
        row = c.execute("select prompt, status from questions where subject='math'").fetchone()
    assert (row["prompt"], row["status"]) == ("10 + 10 = ?", "approved")


# ---- spelling lists and review ----------------------------------------
def import_list(client, words, **extra):
    data = {"csrf_token": csrf(client), "words": words, "retire_old": "1", **extra}
    return client.post("/parent/spelling-list", data=data)


def spelling_prompts(client):
    with lesson_app.database() as c:
        return {r["prompt"]: r["status"] for r in c.execute(
            "select prompt, status from questions where subject='spelling'")}


def test_parse_spelling_list_formats():
    entries = lesson_app.parse_spelling_list("because\nFriend: A person you like\nhouse, mouse, house")
    assert entries == [("because", ""), ("friend", "A person you like"), ("house", ""), ("mouse", "")]
    with pytest.raises(ValueError):
        lesson_app.parse_spelling_list("two words\nok")
    with pytest.raises(ValueError):
        lesson_app.parse_spelling_list("\n".join("word" + chr(97 + i // 26) + chr(97 + i % 26) for i in range(30)))


def test_clue_never_contains_the_word():
    assert lesson_app.blank_word("My best friend is kind. Friends help.", "friend") == "My best ____ is kind. ____ help."


def test_plain_list_becomes_build_the_word_questions(parent):
    retire_seed_questions(parent)
    assert import_list(parent, "because\nfriend: My best ____ came over").status_code == 303
    prompts = spelling_prompts(parent)
    assert prompts == {lesson_app.LISTEN_PROMPT: "approved", "My best ____ came over": "approved"}
    q = current(parent, "spelling")["question"]
    assert q["qtype"] == "letters" and "because" not in json.dumps(q) and "friend" not in json.dumps(q)


def test_new_list_retires_the_old_one(parent):
    retire_seed_questions(parent)
    import_list(parent, "because")
    import_list(parent, "friend: a ____ helps")
    with lesson_app.database() as c:
        rows = {json.loads(r["payload"])["word"]: r["status"] for r in c.execute(
            "select payload, status from questions where subject='spelling'")}
    assert rows == {"because": "retired", "friend": "approved"}


def test_bad_list_rejected(parent):
    assert import_list(parent, "not a word!").status_code == 400
    assert import_list(parent, "").status_code in (400, 422)


@pytest.fixture
def fake_spelling_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lesson_app, "call_claude_spelling", lambda words: {
        "words": [{"word": "friend", "clue": "My friend and I play.", "hint": "Ends with -end"},
                  {"word": "because", "clue": "I smiled ____ I was happy.", "hint": "be-cause"}],
        "typing_sentences": ["My friend came over because it was sunny.", ""],
    })


def test_claude_list_is_a_draft_with_typing_sentences(parent, fake_spelling_claude):
    retire_seed_questions(parent)
    assert import_list(parent, "friend\nbecause", use_claude="1").status_code == 303
    prompts = spelling_prompts(parent)
    assert prompts == {"My ____ and I play.": "draft", "I smiled ____ I was happy.": "draft"}  # word blanked
    assert current(parent, "spelling")["state"] == "empty"  # nothing reaches the child before approval
    page = parent.get("/parent").text
    assert "My friend came over because it was sunny." in page
    parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)})
    assert set(spelling_prompts(parent).values()) == {"approved"}
    typing = current(parent, "typing")
    assert typing["total"] == 1  # Claude's one valid sentence (the empty one was dropped)


def test_claude_list_retires_old_list_only_when_approved(parent, fake_spelling_claude):
    retire_seed_questions(parent)
    import_list(parent, "house")
    import_list(parent, "friend\nbecause", use_claude="1")
    assert "Listen and spell the word." in [p for p, s in spelling_prompts(parent).items() if s == "approved"]
    parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)})
    assert spelling_prompts(parent)["Listen and spell the word."] == "retired"


def test_missed_question_comes_back_tomorrow(parent, monkeypatch):
    retire_seed_questions(parent)
    for i in range(8):
        add_question(parent, "math", f"{i} + 10 = ?", str(i + 10))
    q = current(parent, "math")["question"]
    for _ in range(3):
        post_answer(parent, "math", q["id"], "no")
    missed_id = q["id"]
    tomorrow = (lesson_app.date.fromisoformat(lesson_app.today()) + lesson_app.timedelta(days=1)).isoformat()
    monkeypatch.setattr(lesson_app, "today", lambda: tomorrow)
    with lesson_app.database() as c:
        ids = json.loads(lesson_app.get_round(c, lesson_app.active_mission(c, "math")["id"], "math")["question_ids"])
    assert missed_id in ids
    assert parent.get("/parent").text.count("Needs practice") == 1


def test_first_try_success_spreads_reviews_and_mastery():
    import tempfile, os
    with lesson_app.database() as c:
        qid = lesson_app.add_question(c, "math", {"prompt": "1 + 1 = ?", "answer": "2"}, "approved")
        boxes = []
        for _ in range(4):
            lesson_app.record_result(c, qid, "first")
            row = c.execute("select box, due_day from question_stats where question_id=?", (qid,)).fetchone()
            boxes.append(row["box"])
        assert boxes == [1, 2, 3, 4]
        lesson_app.record_result(c, qid, "missed")
        row = c.execute("select box, misses from question_stats where question_id=?", (qid,)).fetchone()
        assert (row["box"], row["misses"]) == (1, 1)


def test_mastered_questions_picked_last(parent):
    retire_seed_questions(parent)
    for i in range(6):
        add_question(parent, "math", f"{i} + 20 = ?", str(i + 20))
    with lesson_app.database() as c:
        c.execute("update questions set last_used_day='2000-01-01'")
        c.execute("insert into question_stats(question_id, box, due_day) values(1, 4, '2999-01-01')")
        ids = json.loads(lesson_app.get_round(c, lesson_app.active_mission(c, "math")["id"], "math")["question_ids"])
    assert 1 not in ids and len(ids) == 5


# ---- screen time -------------------------------------------------------
class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(lesson_app, "now_ts", c)
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)
    return c


def beat(client, clock, seconds=15, steam=False):
    clock.t += seconds
    return client.post("/kiosk/heartbeat", json={"steamlink_running": steam}).json()


def set_minutes(client, minutes):
    base = {"csrf_token": csrf(client), "child_name": "Sam", "typing_accuracy": 90,
            "round_size": 5, "round_pass": 4, "reward_minutes": minutes}
    assert client.post("/parent/settings", data=base).status_code == 303


def test_heartbeat_only_from_the_pi(client):
    assert client.post("/kiosk/heartbeat", json={}).status_code == 403  # TestClient is not 127.0.0.1


def test_time_counts_warns_and_stops(parent, clock):
    complete_all(parent)
    set_minutes(parent, 10)
    assert parent.get("/youtube-kids").status_code == 302
    actions = []
    for _ in range(40):  # 40 x 15 s = 10 minutes
        reply = beat(parent, clock)
        actions.append(reply["action"])
        if reply["action"] == "stop":
            break
    assert actions.count("warn") == 1 and actions[-1] == "stop"
    assert 4 * 9 < len(actions) <= 40  # warned around 5 minutes left, stopped at 10
    assert parent.get("/youtube-kids").status_code == 403
    html = parent.get("/").text
    assert "Time's up for today" in html and tiles(html) == 0


def test_gaps_are_capped_so_reboots_are_not_charged(parent, clock):
    complete_all(parent)
    set_minutes(parent, 10)
    parent.get("/youtube-kids")
    beat(parent, clock, seconds=3600)  # Pi was off for an hour
    with lesson_app.database() as c:
        assert lesson_app.used_seconds(c) <= lesson_app.HEARTBEAT_CAP


def test_returning_to_lesson_gate_stops_the_clock(parent, clock):
    complete_all(parent)
    parent.get("/youtube-kids")
    beat(parent, clock)
    parent.get("/")  # kiosk back on Lesson Gate (is_local patched True)
    before = beat(parent, clock)
    assert before["active"] is False
    with lesson_app.database() as c:
        assert lesson_app.used_seconds(c) == 15


def test_child_sees_minutes_left_and_parent_can_add_time(parent, clock):
    complete_all(parent)
    set_minutes(parent, 1)
    assert "1 minute left today" in parent.get("/").text
    parent.get("/youtube-kids")
    for _ in range(5):
        if beat(parent, clock)["action"] == "stop":
            break
    assert parent.get("/youtube-kids").status_code == 403
    parent.post("/parent/time/add", data={"csrf_token": csrf(parent), "minutes": 15})
    assert parent.get("/youtube-kids").status_code == 302


def test_no_limit_when_zero(parent, clock):
    complete_all(parent)
    set_minutes(parent, 0)
    parent.get("/youtube-kids")
    for _ in range(300):
        assert beat(parent, clock)["action"] == "none"
    assert "minutes left" not in parent.get("/").text


def test_game_time_pauses_then_stops(parent, clock, steam, monkeypatch):
    pressed = []
    monkeypatch.setattr(lesson_app, "pause_game_on_pc", lambda key: pressed.append(key))
    add_game(parent)  # default pause key in the form is esc; set explicitly
    parent.post("/parent/games/1/pause-key", data={"csrf_token": csrf(parent), "pause_key": "p"})
    complete_all(parent)
    set_minutes(parent, 1)
    assert parent.post("/play/1").status_code == 200
    reply = {}
    for _ in range(10):
        reply = beat(parent, clock, steam=True)
        if reply["action"] == "stop":
            break
    assert reply["action"] == "stop" and reply["service"] == "games" and reply["delay"] == 2
    assert pressed == ["p"]


def test_closing_steam_link_ends_the_game_session(parent, clock, steam):
    add_game(parent)
    complete_all(parent)
    parent.post("/play/1")
    assert beat(parent, clock, steam=True)["active"]
    clock.t += lesson_app.STEAM_START_GRACE
    assert beat(parent, clock, steam=False)["active"] is False


def test_invalid_time_settings_and_pause_keys_rejected(parent):
    base = {"csrf_token": csrf(parent), "child_name": "Sam", "typing_accuracy": 90, "round_size": 5, "round_pass": 4}
    assert parent.post("/parent/settings", data={**base, "reward_minutes": 900}).status_code == 400
    add_game(parent)
    assert parent.post("/parent/games/1/pause-key", data={"csrf_token": csrf(parent), "pause_key": "rm -rf"}).status_code == 400
    assert parent.post("/parent/time/add", data={"csrf_token": csrf(parent), "minutes": 999}).status_code == 400


def test_parent_sees_guard_warning(parent):
    assert "screen-time guard on the Pi has not checked in" in parent.get("/parent").text


def test_time_routes_require_parent(client):
    for path in ("/parent/time/add", "/parent/games/1/pause-key"):
        assert client.post(path, data={}).status_code == 403


# ---- browser allow-list ------------------------------------------------
@pytest.fixture
def policy(tmp_path, monkeypatch):
    path = tmp_path / "lesson-gate-urls.json"
    path.write_text("{}")
    monkeypatch.setenv("CHROMIUM_URL_POLICY", str(path))
    return lambda: json.loads(path.read_text())


def test_only_lesson_gate_allowed_before_missions(parent, policy):
    add_site(parent)
    doc = policy()
    assert doc["URLBlocklist"] == ["*", "chrome://*"]
    assert doc["URLAllowlist"] == ["127.0.0.1", "localhost"]
    assert doc["DeveloperToolsAvailability"] == 2 and doc["DownloadRestrictions"] == 3


def test_rewards_open_after_missions_and_follow_switches(parent, policy):
    add_site(parent, "Khan", "https://www.khanacademy.org/")
    parent.post("/parent/websites", data={"csrf_token": csrf(parent), "name": "PBS",
                                          "url": "https://pbskids.org/games", "scope": "host"})
    complete_all(parent)
    allowed = policy()["URLAllowlist"]
    assert {"khanacademy.org", ".pbskids.org", "youtube.com", ".accounts.google.com"} <= set(allowed)
    toggle(parent, "/parent/services/youtube/toggle")
    allowed = policy()["URLAllowlist"]
    assert "youtube.com" not in allowed and ".accounts.google.com" not in allowed
    toggle(parent, "/parent/websites/1/toggle")
    assert "khanacademy.org" not in policy()["URLAllowlist"]


def test_time_up_closes_the_allow_list(parent, policy, clock):
    complete_all(parent)
    set_minutes(parent, 1)
    assert "youtube.com" in policy()["URLAllowlist"]
    parent.get("/youtube-kids")
    for _ in range(6):
        if beat(parent, clock)["action"] == "stop":
            break
    assert policy()["URLAllowlist"] == ["127.0.0.1", "localhost"]


def test_manual_lock_closes_the_allow_list(parent, policy):
    complete_all(parent)
    parent.post("/parent/rewards", data={"action": "lock", "csrf_token": csrf(parent)})
    assert policy()["URLAllowlist"] == ["127.0.0.1", "localhost"]


def test_browser_lock_settings(parent, policy):
    base = {"csrf_token": csrf(parent), "enforce": "1", "google_signin": ""}
    assert parent.post("/parent/browser-lock", data={**base, "extra_hosts": "login.example.org\nhttps://cdn.example.net/x"}).status_code == 303
    complete_all(parent)
    allowed = policy()["URLAllowlist"]
    assert "login.example.org" in allowed and "cdn.example.net" in allowed and ".accounts.google.com" not in allowed
    assert parent.post("/parent/browser-lock", data={**base, "extra_hosts": "not a host!"}).status_code == 400
    parent.post("/parent/browser-lock", data={"csrf_token": csrf(parent)})  # enforcement off
    doc = policy()
    assert "URLBlocklist" not in doc and doc["IncognitoModeAvailability"] == 1


def test_site_patterns():
    assert lesson_app.site_pattern("https://www.khanacademy.org/x", "domain") == "khanacademy.org"
    assert lesson_app.site_pattern("https://kids.nationalgeographic.com/", "domain") == "nationalgeographic.com"
    assert lesson_app.site_pattern("https://www.bbc.co.uk/cbbc", "domain") == "bbc.co.uk"
    assert lesson_app.site_pattern("https://pbskids.org/games", "host") == ".pbskids.org"


def test_missing_policy_file_is_reported_not_fatal(parent, monkeypatch, tmp_path):
    monkeypatch.setenv("CHROMIUM_URL_POLICY", str(tmp_path / "absent.json"))
    complete_all(parent)
    assert "Not active: the policy file" in parent.get("/parent").text
    assert not (tmp_path / "absent.json").exists()


def test_browser_lock_requires_parent(client):
    assert client.post("/parent/browser-lock", data={}).status_code == 403


# ---- new subjects, weekday schedule, sort type ---------------------------
def mission_form(client, kind, **fields):
    data = {"csrf_token": csrf(client), "title": kind.title(), "active": "1", "required": "1", **fields}
    return client.post(f"/parent/mission/{kind}", data=data)


def test_reading_and_science_start_switched_off(client):
    html = client.get("/").text
    assert "Reading" not in html and "Science" not in html
    with lesson_app.database() as c:
        days = dict(c.execute("select kind, days from mission_config").fetchall())
    assert days["reading"] == "024" and days["science"] == "13" and days["math"] == "0123456"


def test_weekday_schedule(parent, monkeypatch):
    monkeypatch.setattr(lesson_app, "today", lambda: "2030-01-07")  # a Monday
    r = parent.post("/parent/mission/math", data={"csrf_token": csrf(parent), "title": "Math", "active": "1",
                                                  "required": "1", "days_present": "1", "days": ["1", "3"]})
    assert r.status_code == 303
    assert "Math" not in parent.get("/").text.split('class="sidebar"')[1].split("</nav>")[0]
    monkeypatch.setattr(lesson_app, "today", lambda: "2030-01-08")  # Tuesday
    assert "Math" in parent.get("/").text.split('class="sidebar"')[1].split("</nav>")[0]
    with lesson_app.database() as c:
        assert "math" in [m["kind"] for m in lesson_app.today_missions(c)]


def test_unscheduled_required_mission_does_not_block_rewards(parent, monkeypatch):
    monkeypatch.setattr(lesson_app, "today", lambda: "2030-01-07")  # Monday
    parent.post("/parent/mission/spelling", data={"csrf_token": csrf(parent), "title": "Spelling", "active": "1",
                                                  "required": "1", "days_present": "1", "days": ["5"]})
    complete_all(parent)
    assert parent.get("/youtube-kids").status_code == 302


def test_no_days_rejected(parent):
    r = parent.post("/parent/mission/math", data={"csrf_token": csrf(parent), "title": "Math", "active": "1",
                                                  "days_present": "1"})
    assert r.status_code == 400


def test_sort_question(parent):
    retire_seed_questions(parent)
    r = add_question(parent, "math", "Even or odd?", qtype="sort", group_a="Even", group_b="Odd",
                     items_a="2\n8", items_b="3\n7\n9")
    assert r.status_code == 303
    q = current(parent, "math")["question"]
    assert q["groups"] == ["Even", "Odd"] and sorted(q["sort_items"]) == ["2", "3", "7", "8", "9"]
    assert "Even" in json.dumps(q) and not any(isinstance(x, list) for x in q["sort_items"])
    wrong = [["2", 1], ["8", 0], ["3", 1], ["7", 1], ["9", 1]]
    assert not post_answer(parent, "math", q["id"], wrong).json()["correct"]
    right = [["2", 0], ["8", 0], ["3", 1], ["7", 1], ["9", 1]]
    assert post_answer(parent, "math", q["id"], right).json()["complete"]


@pytest.mark.parametrize("fields", [
    {"group_a": "A", "group_b": "A", "items_a": "1\n2", "items_b": "3\n4"},   # same group names
    {"group_a": "A", "group_b": "B", "items_a": "1\n2\n3\n4", "items_b": ""},  # one group empty
    {"group_a": "A", "group_b": "B", "items_a": "1", "items_b": "2"},         # too few items
])
def test_invalid_sort_rejected(parent, fields):
    assert add_question(parent, "math", "Sort", qtype="sort", **fields).status_code == 400


def test_sort_from_claude_shape():
    qtype, payload, *_ = qlib.normalize("science", {
        "qtype": "sort", "prompt": "Living or not?", "groups": ["Living", "Not living"],
        "sort_items": [{"text": "tree", "group": 0}, {"text": "rock", "group": 1},
                       {"text": "dog", "group": 0}, {"text": "cloud", "group": 1}]})
    assert payload["items"] == [["tree", 0], ["rock", 1], ["dog", 0], ["cloud", 1]]
    assert qlib.describe_solution(qtype, payload, "", "science") == "Living: tree, dog; Not living: rock, cloud"


def test_pass_mark_scales_with_round_size(parent):
    with lesson_app.database() as c:
        assert [lesson_app.pass_mark(c, n) for n in (1, 2, 3, 4, 5)] == [1, 2, 2, 3, 4]


# ---- passages: reading and science --------------------------------------
import sources

FROG_TEXT = ("A frog starts life as a tiny egg in a pond. The egg hatches into a tadpole that swims with a tail "
             "and breathes with gills. Slowly the tadpole grows legs and its tail shrinks. In about twelve weeks "
             "it becomes a young frog that can hop onto land and breathe air with lungs.")


def frog_questions():
    return {"title": "", "passage": "", "source_title": "", "source_url": "", "questions": [
        {"qtype": "choice", "prompt": "What does a frog start as?", "answer": "An egg",
         "wrong_choices": ["A fish", "A bird", "A seed"], "items": [], "groups": [], "sort_items": [],
         "hint": "Look at the first sentence", "explanation": "Frogs begin as eggs.",
         "evidence": "A frog starts life as a tiny egg", "source_quote": "", "source_url": ""},
        {"qtype": "order", "prompt": "Put the stages in order", "answer": "", "wrong_choices": [],
         "items": ["egg", "tadpole", "frog"], "groups": [], "sort_items": [], "hint": "", "explanation": "",
         "evidence": "The egg hatches into a tadpole", "source_quote": "", "source_url": ""},
        {"qtype": "choice", "prompt": "What color is the frog?", "answer": "Green",
         "wrong_choices": ["Red", "Blue"], "items": [], "groups": [], "sort_items": [], "hint": "",
         "explanation": "", "evidence": "The frog is bright green", "source_quote": "", "source_url": ""},
    ]}


@pytest.fixture
def own_text_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lesson_app, "call_claude_passage_questions", lambda *a: frog_questions())


def enable(client, kind):
    mission_form(client, kind, days_present="1", days=list("0123456"))


def own_text(client, subject="science", **extra):
    data = {"csrf_token": csrf(client), "subject": subject, "title": "Frog life cycle", "text": FROG_TEXT,
            "count": "4", **extra}
    return client.post("/parent/passages/own-text", data=data)


def test_source_checks():
    assert sources.contains("a frog starts life as a TINY egg", FROG_TEXT)
    assert sources.contains("A frog   starts life, as a tiny egg!", FROG_TEXT)
    assert not sources.contains("The frog is bright green", FROG_TEXT)
    assert not sources.contains("a frog", FROG_TEXT)  # too short to count as evidence
    assert sources.copies_too_much(FROG_TEXT, "intro " + FROG_TEXT)
    assert not sources.copies_too_much("Frogs begin as eggs and later grow legs.", FROG_TEXT)
    assert sources.host_allowed("https://spaceplace.nasa.gov/x", ["nasa.gov"])
    assert not sources.host_allowed("https://nasa.gov.evil.example/x", ["nasa.gov"])


def test_own_text_questions_are_checked_and_drafted(parent, own_text_claude):
    enable(parent, "science")
    assert own_text(parent).status_code == 303
    page = parent.get("/parent").text
    assert "Frog life cycle" in page and "Backed by:" in page
    assert "What color is the frog?" not in page  # its quote is not in the passage, so it was dropped
    assert current(parent, "science")["state"] == "empty"  # draft: nothing for the child yet


def test_approved_passage_round(parent, own_text_claude):
    enable(parent, "science")
    own_text(parent)
    parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)})
    data = current(parent, "science")
    assert data["passage"]["title"] == "Frog life cycle" and "tadpole" in data["passage"]["body"]
    assert data["total"] == 2 and "evidence" not in json.dumps(data)
    for _ in range(2):
        q = current(parent, "science")["question"]
        reply = post_answer(parent, "science", q["id"], right_answer("science", q["id"]))
    assert reply.json()["complete"]


def test_passage_validation(parent, own_text_claude):
    assert own_text(parent, subject="math").status_code == 400
    assert own_text(parent, text="Too short.").status_code == 400
    assert own_text(parent, count="20").status_code == 400


def test_all_questions_failing_checks_saves_nothing(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    bad = frog_questions()
    bad["questions"] = [bad["questions"][2]]
    monkeypatch.setattr(lesson_app, "call_claude_passage_questions", lambda *a: bad)
    assert own_text(parent).status_code == 502
    with lesson_app.database() as c:
        assert c.execute("select count(*) from passages").fetchone()[0] == 0


def test_retired_passage_not_served(parent, own_text_claude):
    enable(parent, "science")
    own_text(parent)
    parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)})
    assert current(parent, "science")["state"] == "question"
    parent.post("/parent/passages/1/retire", data={"csrf_token": csrf(parent)})
    assert current(parent, "science")["state"] == "empty"
    parent.post("/parent/passages/1/delete", data={"csrf_token": csrf(parent)})
    with lesson_app.database() as c:
        assert c.execute("select count(*) from questions where passage_id=1").fetchone()[0] == 0


def test_passage_routes_require_parent(client):
    for path in ("/parent/passages/own-text", "/parent/passages/1/retire"):
        assert client.post(path, data={}).status_code == 403


# ---- sourcing from approved sites ---------------------------------------
NASA_URL = "https://spaceplace.nasa.gov/volcanoes/"
NASA_TEXT = ("A volcano is an opening in the Earth's surface. Melted rock called magma rises from deep "
             "underground. When magma reaches the surface it is called lava. Some volcanoes erupt with big "
             "explosions while others ooze lava slowly. " * 2)
GUTENBERG_URL = "https://www.gutenberg.org/files/19994/19994-h/19994-h.htm"
FABLE = ("A Lion lay asleep in the forest, his great head resting on his paws. A timid little Mouse came upon "
         "him unexpectedly, and in her fright and haste to get away, ran across the Lion's nose. Roused from his "
         "nap, the Lion laid his huge paw angrily on the tiny creature to kill her. Spare me! begged the poor "
         "Mouse. Please let me go and some day I will surely repay you.")


def fetch_block(url, text, title="Page"):
    return {"type": "web_fetch_tool_result", "tool_use_id": "t1", "content": {
        "type": "web_fetch_result", "url": url, "retrieved_at": "2026-11-29",
        "content": {"type": "document", "title": title, "source": {"type": "text", "media_type": "text/plain",
                                                                     "data": text}}}}


def test_fetched_pages_keeps_only_allowed_text_pages():
    blocks = [fetch_block(NASA_URL, NASA_TEXT, "Volcanoes"),
              fetch_block("https://elsewhere.example/x", "nope"),
              {"type": "web_fetch_tool_result", "content": {"type": "web_fetch_tool_error", "error_code": "url_not_allowed"}},
              {"type": "text", "text": "done"}]
    pages = lesson_app.fetched_pages(blocks, ["nasa.gov"])
    assert list(pages) == [NASA_URL] and pages[NASA_URL]["title"] == "Volcanoes"


def test_research_request_is_limited_to_approved_sites(monkeypatch):
    import anthropic
    calls = []

    class Response:
        def __init__(self, content, stop):
            self.content, self.stop_reason = content, stop

    class FakeMessages:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return Response([fetch_block(NASA_URL, NASA_TEXT)], "pause_turn")
            return Response([{"type": "text", "text": NASA_URL}], "end_turn")

    class FakeClient:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    pages = lesson_app.research_sources("Find pages about volcanoes", ["spaceplace.nasa.gov"])
    assert list(pages) == [NASA_URL] and len(calls) == 2  # resumed once after pause_turn
    tools = {t["name"]: t for t in calls[0]["tools"]}
    assert tools["web_search"]["type"] == "web_search_20260209"
    assert tools["web_fetch"]["type"] == "web_fetch_20260209"
    assert tools["web_search"]["allowed_domains"] == ["spaceplace.nasa.gov"] == tools["web_fetch"]["allowed_domains"]
    assert calls[1]["messages"][-1]["role"] == "assistant"


def science_set(**override):
    result = {"title": "Volcanoes", "source_title": "NASA Space Place", "source_url": NASA_URL,
              "passage": ("Deep under the ground, rock gets so hot it melts. This melted rock is called magma. "
                          "Magma pushes up through an opening in the ground called a volcano. Once it comes out, "
                          "we call it lava. Some volcanoes blow up with a bang, and some let lava ooze out slowly."),
              "questions": [
                  {"qtype": "choice", "prompt": "What is melted rock under the ground called?", "answer": "Magma",
                   "wrong_choices": ["Lava", "Sand", "Ice"], "items": [], "groups": [], "sort_items": [],
                   "hint": "", "explanation": "", "evidence": "This melted rock is called magma",
                   "source_quote": "Melted rock called magma rises", "source_url": NASA_URL},
                  {"qtype": "choice", "prompt": "What is magma called above ground?", "answer": "Lava",
                   "wrong_choices": ["Steam", "Dust", "Clay"], "items": [], "groups": [], "sort_items": [],
                   "hint": "", "explanation": "", "evidence": "Once it comes out, we call it lava",
                   "source_quote": "When magma reaches the surface it is called lava", "source_url": NASA_URL},
                  {"qtype": "choice", "prompt": "How hot is lava?", "answer": "1000 degrees",
                   "wrong_choices": ["10 degrees", "50 degrees"], "items": [], "groups": [], "sort_items": [],
                   "hint": "", "explanation": "", "evidence": "rock gets so hot it melts",
                   "source_quote": "Lava is 1000 degrees", "source_url": NASA_URL},  # not on the page
              ]}
    result.update(override)
    return result


@pytest.fixture
def sourcing(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    state = {"pages": {NASA_URL: {"title": "Volcanoes", "text": NASA_TEXT}}, "result": science_set(), "goals": []}

    def research(goal, domains):
        state["goals"].append((goal, domains))
        return state["pages"]

    monkeypatch.setattr(lesson_app, "research_sources", research)
    monkeypatch.setattr(lesson_app, "call_claude_sourced", lambda *a: state["result"])
    return state


def sourced(client, **extra):
    data = {"csrf_token": csrf(client), "subject": "science", "mode": "in_my_words", "topic": "volcanoes",
            "count": "4", **extra}
    return client.post("/parent/passages/sourced", data=data)


def test_science_from_sources_keeps_only_supported_facts(parent, sourcing):
    assert sourced(parent).status_code == 303
    goal, domains = sourcing["goals"][0]
    assert "spaceplace.nasa.gov" in domains and "gutenberg.org" not in domains
    page = parent.get("/parent").text
    assert "What is melted rock under the ground called?" in page and "How hot is lava?" not in page
    assert NASA_URL in page and "Backed by:" in page


def test_copied_passage_rejected(parent, sourcing):
    sourcing["result"] = science_set(passage=NASA_TEXT)
    r = sourced(parent)
    assert r.status_code == 502 and "copies too much" in r.text


def test_passage_must_cite_a_page_that_was_read(parent, sourcing):
    sourcing["result"] = science_set(source_url="https://spaceplace.nasa.gov/made-up/")
    assert sourced(parent).status_code == 502


def test_public_domain_reading_must_be_word_for_word(parent, sourcing):
    sourcing["pages"] = {GUTENBERG_URL: {"title": "Aesop", "text": "THE LION AND THE MOUSE\n\n" + FABLE + " The end."}}
    question = {"qtype": "choice", "prompt": "Who was asleep?", "answer": "A Lion", "wrong_choices": ["A Mouse", "A Fox"],
                "items": [], "groups": [], "sort_items": [], "hint": "", "explanation": "",
                "evidence": "A Lion lay asleep in the forest", "source_quote": "", "source_url": GUTENBERG_URL}
    good = {"title": "The Lion and the Mouse", "source_title": "Aesop's Fables", "source_url": GUTENBERG_URL,
            "passage": FABLE, "questions": [question]}
    sourcing["result"] = good
    assert sourced(parent, subject="reading", mode="public_domain", topic="").status_code == 303
    assert "gutenberg.org" in sourcing["goals"][0][1]
    sourcing["result"] = {**good, "passage": FABLE.replace("timid little Mouse", "tiny brave Mouse")}
    r = sourced(parent, subject="reading", mode="public_domain", topic="")
    assert r.status_code == 502 and "word for word" in r.text


def test_science_never_copies_word_for_word(parent, sourcing):
    sourced(parent, mode="public_domain")  # forced to in Claude's words for science
    assert "spaceplace.nasa.gov" in sourcing["goals"][0][1]


def test_no_pages_found(parent, sourcing):
    sourcing["pages"] = {}
    r = sourced(parent)
    assert r.status_code == 502 and "No usable pages" in r.text


def test_sourcing_validation(parent, sourcing):
    assert sourced(parent, topic="").status_code == 400
    assert sourced(parent, subject="math").status_code == 400
    assert sourced(parent, count="1").status_code == 400


def test_approved_site_lists(parent):
    r = parent.post("/parent/passages/domains", data={"csrf_token": csrf(parent),
                                                     "science_domains": "https://www.nasa.gov/ usgs.gov",
                                                     "public_domain_domains": "gutenberg.org"})
    assert r.status_code == 303
    with lesson_app.database() as c:
        assert lesson_app.domain_list(c, "science_domains") == ["www.nasa.gov", "usgs.gov"]
    bad = parent.post("/parent/passages/domains", data={"csrf_token": csrf(parent),
                                                       "science_domains": "not a site!", "public_domain_domains": "x.org"})
    assert bad.status_code == 400


def test_sourcing_routes_require_parent(client):
    for path in ("/parent/passages/sourced", "/parent/passages/domains"):
        assert client.post(path, data={}).status_code == 403


def test_response_json_skips_thinking_blocks():
    from types import SimpleNamespace as NS
    msg = NS(stop_reason="end_turn", content=[NS(type="thinking", thinking=""), NS(type="text", text='{"a": 1}')])
    assert lesson_app.response_json(msg) == {"a": 1}
    with pytest.raises(ValueError):
        lesson_app.response_json(NS(stop_reason="refusal", content=[]))


def test_static_urls_carry_a_version(client):
    html = client.get("/").text
    v = lesson_app.templates.env.globals["v"]
    assert f"/static/child.js?v={v}" in html and f"/static/child.css?v={v}" in html
    assert client.get(f"/static/child.js?v={v}").status_code == 200


# ---- missions page --------------------------------------------------------
def test_missions_page_links_to_questions_and_nav_is_clean(parent):
    html = parent.get("/parent").text
    nav = html.split('<nav class="tabs">')[1].split("</nav>")[0]
    assert 'data-tab="questions"' not in nav
    for kind in lesson_app.KINDS:
        assert f'data-open-questions="{kind}"' in html
    assert 'id="questions"' in html and "← Missions" in html


def test_mission_switch_toggles_active(parent):
    toggle(parent, "/parent/mission/math/toggle")
    with lesson_app.database() as c:
        assert c.execute("select active from mission_config where kind='math'").fetchone()[0] == 0
        assert "math" not in [m["kind"] for m in lesson_app.today_missions(c)]
    toggle(parent, "/parent/mission/math/toggle")
    with lesson_app.database() as c:
        assert c.execute("select active from mission_config where kind='math'").fetchone()[0] == 1
    assert parent.post("/parent/mission/art/toggle", data={"csrf_token": csrf(parent)}).status_code == 404


def test_edit_form_keeps_mission_on(parent):
    parent.post("/parent/mission/math", data={"csrf_token": csrf(parent), "title": "Math facts", "active": "1",
                                             "required": "1", "days_present": "1", "days": list("01234")})
    with lesson_app.database() as c:
        row = c.execute("select title, active, days from mission_config where kind='math'").fetchone()
    assert tuple(row) == ("Math facts", 1, "01234")
    assert "Weekdays" in parent.get("/parent").text


def test_mission_toggle_requires_parent(client):
    assert client.post("/parent/mission/math/toggle", data={}).status_code == 403


# ---- Claude manager, spend tracking and monthly cap -----------------------
from types import SimpleNamespace as NS


class ScriptedClaude:
    """Stands in for the Anthropic client: returns scripted replies and records every request."""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs, default=str)))
        stop, content = self.replies.pop(0)
        usage = NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0,
                   server_tool_use=None)
        return NS(stop_reason=stop, content=content, usage=usage)


def tool_call(name, args, call_id="tu1"):
    return {"type": "tool_use", "id": call_id, "name": name, "input": args}


@pytest.fixture
def claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    holder = {}

    def install(replies):
        holder["fake"] = ScriptedClaude(replies)
        monkeypatch.setattr(lesson_app, "claude_client", lambda: holder["fake"])
        return holder["fake"]
    return install


def ask_manager(client, subject, text):
    return client.post(f"/parent/manager/{subject}", json={"message": text}, headers={"X-CSRF-Token": csrf(client)})


NEW_Q = {"qtype": "entry", "prompt": "45 - 18 = ?", "answer": "27", "wrong_choices": [], "items": [], "groups": [],
         "sort_items": [], "hint": "Borrow from the tens", "explanation": "45 minus 18 is 27"}


def test_manager_drafts_questions_with_tools(parent, claude):
    fake = claude([
        ("tool_use", [{"type": "thinking", "thinking": "", "signature": "sig"}, tool_call("get_overview", {})]),
        ("tool_use", [tool_call("create_draft_questions", {"questions": [NEW_Q, {**NEW_Q, "answer": ""}]}, "tu2")]),
        ("end_turn", [{"type": "text", "text": "I drafted 1 question on subtraction for you to review."}]),
    ])
    r = ask_manager(parent, "math", "Make a subtraction question")
    assert r.status_code == 200
    data = r.json()
    assert "drafted 1 question" in data["reply"] and "Drafted 1 questions for your review" in data["activity"]
    assert data["drafts"] == 1 and data["spend"] > 0
    with lesson_app.database() as c:
        row = c.execute("select status, source from questions where prompt='45 - 18 = ?'").fetchone()
        assert tuple(row) == ("draft", "manager")
        assert c.execute("select count(*) from api_usage where feature='manager'").fetchone()[0] == 3
    assert "45 - 18" not in json.dumps(current(parent, "math"))  # draft: not served to the child
    tools = {t["name"] for t in fake.calls[0]["tools"]}
    assert tools == {"get_overview", "list_questions", "get_answer_history", "create_draft_questions", "suggest_retire"}
    assert "Buddy" not in json.dumps(fake.calls[0])  # the child's name is never sent
    # tool results go back with the matching ids, and thinking blocks are replayed unchanged
    second = fake.calls[1]["messages"]
    assert second[-1]["content"][0]["tool_use_id"] == "tu1"
    assert second[-2]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}


def test_manager_history_is_append_only_and_resettable(parent, claude):
    fake = claude([("end_turn", [{"type": "text", "text": "First answer"}]),
                   ("end_turn", [{"type": "text", "text": "Second answer"}])])
    ask_manager(parent, "math", "hello")
    ask_manager(parent, "math", "again")
    first_req, second_req = fake.calls[0]["messages"], fake.calls[1]["messages"]
    assert second_req[:len(first_req)] == first_req and len(second_req) == 3
    assert "Second answer" in parent.get("/parent").text
    parent.post("/parent/manager/math/new", data={"csrf_token": csrf(parent)})
    fake = claude([("end_turn", [{"type": "text", "text": "Fresh"}])])
    ask_manager(parent, "math", "new topic")
    assert len(fake.calls[0]["messages"]) == 1


def test_retire_suggestion_is_click_to_apply(parent, claude):
    retire_seed_questions(parent)
    for i in range(3):
        add_question(parent, "math", f"{i} + 5 = ?", str(i + 5))
    claude([("tool_use", [tool_call("suggest_retire", {"question_ids": [1, 2, 999], "reason": "Mastered"})]),
            ("end_turn", [{"type": "text", "text": "I suggested retiring two mastered questions."}])])
    ask_manager(parent, "math", "What should I retire?")
    with lesson_app.database() as c:
        assert c.execute("select count(*) from questions where status='retired'").fetchone()[0] == 0  # not yet
        sid, ids = c.execute("select id, question_ids from manager_suggestions").fetchone()
    assert json.loads(ids) == [1, 2]  # unknown ids ignored
    assert "Suggestion:" in parent.get("/parent").text
    assert parent.post(f"/parent/suggestions/{sid}/apply", data={"csrf_token": csrf(parent)}).status_code == 303
    with lesson_app.database() as c:
        assert c.execute("select count(*) from questions where status='retired'").fetchone()[0] == 2
    assert parent.post(f"/parent/suggestions/{sid}/dismiss", data={"csrf_token": csrf(parent)}).status_code == 404


def test_passage_tool_only_for_reading_and_science(parent, claude):
    fake = claude([("end_turn", [{"type": "text", "text": "ok"}]), ("end_turn", [{"type": "text", "text": "ok"}])])
    ask_manager(parent, "science", "hi")
    ask_manager(parent, "math", "hi")
    assert "draft_passage_from_sites" in {t["name"] for t in fake.calls[0]["tools"]}
    assert "draft_passage_from_sites" not in {t["name"] for t in fake.calls[1]["tools"]}


def test_manager_tool_errors_do_not_break_the_chat(parent, claude, monkeypatch):
    monkeypatch.setattr(lesson_app, "run_manager_tool", lambda *a: 1 / 0)
    claude([("tool_use", [tool_call("get_overview", {})]),
            ("end_turn", [{"type": "text", "text": "Sorry, I could not read that."}])])
    assert ask_manager(parent, "math", "overview?").json()["reply"] == "Sorry, I could not read that."


def test_answer_history_tool_sees_logged_answers(parent):
    solve(parent, "math")
    out = json.loads(lesson_app.run_manager_tool("math", "get_answer_history", {"days": 7}, []))
    assert out and out[0]["results"] == "first"
    overview = json.loads(lesson_app.run_manager_tool("math", "get_overview", {}, []))
    assert overview["last_14_days"][0]["first_try"] == 1


def test_monthly_cap_blocks_claude_features(parent, claude):
    claude([("end_turn", [{"type": "text", "text": "ok"}])])
    with lesson_app.database() as c:
        c.execute("insert into api_usage(ts, month, feature, model, cost) values('x', ?, 'manager', 'm', 5.0)",
                  (lesson_app.this_month(),))
    base = {"csrf_token": csrf(parent), "child_name": "Sam", "typing_accuracy": 90, "round_size": 5, "round_pass": 4}
    assert parent.post("/parent/settings", data={**base, "claude_monthly_cap": 4}).status_code == 303
    r = ask_manager(parent, "math", "hi")
    assert r.status_code == 403 and "cap" in r.json()["detail"]
    hw = parent.post("/ai/homework", data={"csrf_token": csrf(parent), "subject": "math", "notes": "x", "count": "5"})
    assert hw.status_code == 403
    parent.post("/parent/settings", data={**base, "claude_monthly_cap": 0})  # 0 = no cap
    assert ask_manager(parent, "math", "hi").status_code == 200
    assert parent.post("/parent/settings", data={**base, "claude_monthly_cap": 5000}).status_code == 400


def test_cost_estimate():
    usage = NS(input_tokens=1_000_000, output_tokens=100_000, cache_read_input_tokens=0,
               cache_creation_input_tokens=0, server_tool_use=NS(web_search_requests=3))
    assert lesson_app.estimate_cost("claude-sonnet-5-5", usage) == pytest.approx(2.0 + 1.0 + 0.03)
    assert lesson_app.estimate_cost("some-future-model", usage) > lesson_app.estimate_cost("claude-opus-5-5", usage)


def test_manager_requires_parent_and_token(client):
    assert client.post("/parent/manager/math", json={"message": "hi"}).status_code == 403  # not logged in
    for path in ("/parent/manager/math/new", "/parent/suggestions/1/apply"):
        assert client.post(path, data={}).status_code == 403
    client.post("/login", data={"password": "test-password"})
    assert client.post("/parent/manager/math", json={"message": "hi"}).status_code == 403  # no token yet
    csrf(client)  # loading the dashboard issues the token
    assert client.post("/parent/manager/math", json={"message": "hi"}).status_code == 403  # header missing
    assert client.post("/parent/rewards", data={"action": "lock", "csrf_token": ""}).status_code == 403


# ---- gaming PC settings in the dashboard -----------------------------------
import importlib.util
import threading
from http.server import HTTPServer


def pc_settings(client, **fields):
    return client.post("/parent/gaming-pc", data={"csrf_token": csrf(client), **fields})


def test_gaming_pc_saved_in_dashboard_and_token_never_shown(parent, monkeypatch):
    monkeypatch.delenv("STEAM_HOST_URL", raising=False)
    monkeypatch.delenv("STEAM_HOST_TOKEN", raising=False)
    token = "abcdefghijklmnop1234"
    assert pc_settings(parent, url="192.168.1.50:8765", token=token).status_code == 303
    pc = lesson_app.gaming_pc()
    assert pc["url"] == "http://192.168.1.50:8765" and pc["token"] == token
    page = parent.get("/parent").text
    assert token not in page and "…1234" in page and "Gaming PC settings saved." in page
    assert pc_settings(parent, url="http://192.168.1.60:8765", token="").status_code == 303  # blank keeps token
    assert lesson_app.gaming_pc()["token"] == token
    assert pc_settings(parent, url="ftp://x", token="").status_code == 400
    assert pc_settings(parent, url="", token="short").status_code == 400


def test_dashboard_settings_override_env(parent, monkeypatch):
    monkeypatch.setenv("STEAM_HOST_URL", "http://10.0.0.9:8765")
    monkeypatch.setenv("ALLOW_STEAM_LAUNCH", "true")
    assert lesson_app.gaming_pc()["enabled"] is True and lesson_app.gaming_pc()["url"] == "http://10.0.0.9:8765"
    toggle(parent, "/parent/gaming-pc/toggle")  # switch off from the dashboard
    assert lesson_app.gaming_pc()["enabled"] is False
    pc_settings(parent, url="http://192.168.1.50:8765")
    assert lesson_app.gaming_pc()["url"] == "http://192.168.1.50:8765"


def test_safe_mode_switch_controls_launching(parent, steam):
    add_game(parent)
    complete_all(parent)
    toggle(parent, "/parent/gaming-pc/toggle")  # env says on; dashboard turns it off
    assert "Safe test mode" in parent.post("/play/1").json()["message"] and steam == []


def test_new_token_shown_once(parent):
    toggle(parent, "/parent/gaming-pc/new-token")
    token = lesson_app.gaming_pc()["token"]
    assert len(token) >= 16 and token in parent.get("/parent").text
    assert token not in parent.get("/parent").text  # only once


def load_helper(token):
    spec = importlib.util.spec_from_file_location("helper", "scripts/steam_host_helper.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.TOKEN = token
    return helper


def test_connection_test_against_the_real_helper(parent, monkeypatch):
    helper = load_helper("x" * 20)
    server = HTTPServer(("127.0.0.1", 0), helper.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        pc_settings(parent, url=f"http://127.0.0.1:{port}", token="x" * 20)
        toggle(parent, "/parent/gaming-pc/test")
        page = parent.get("/parent").text
        assert "Connected to the gaming PC" in page and 'class="test-result ok"' in page
        pc_settings(parent, url=f"http://127.0.0.1:{port}", token="y" * 20)
        toggle(parent, "/parent/gaming-pc/test")
        assert "refused" in parent.get("/parent").text
        pc_settings(parent, url="http://127.0.0.1:9", token="y" * 20)
        toggle(parent, "/parent/gaming-pc/test")
        assert "Could not reach the gaming PC" in parent.get("/parent").text
    finally:
        server.shutdown()


def test_heartbeat_tells_guard_the_steam_link_process(client, monkeypatch):
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)
    monkeypatch.setenv("STEAMLINK_COMMAND", "/usr/bin/steamlink --fullscreen")
    assert client.post("/kiosk/heartbeat", json={}).json()["steamlink_process"] == "steamlink"


def test_gaming_pc_routes_require_parent(client):
    for path in ("/parent/gaming-pc", "/parent/gaming-pc/toggle", "/parent/gaming-pc/test",
                 "/parent/gaming-pc/new-token"):
        assert client.post(path, data={}).status_code == 403


# ---- screenshot ------------------------------------------------------------
def test_screenshot_requires_parent(client):
    assert client.get("/parent/screen.png").status_code == 403


def test_screenshot_uses_the_desktop_session(parent, monkeypatch, tmp_path):
    (tmp_path / "wayland-0").touch()
    (tmp_path / "wayland-0.lock").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/grim")
    seen = {}

    class Done:
        stdout = b"\\x89PNG fake"

    def fake_run(cmd, **kwargs):
        seen.update(cmd=cmd, env=kwargs["env"])
        return Done()

    monkeypatch.setattr(lesson_app.subprocess, "run", fake_run)
    r = parent.get("/parent/screen.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == b"\\x89PNG fake"
    assert r.headers["cache-control"] == "no-store"
    assert seen["cmd"][0] == "/usr/bin/grim" and seen["env"]["WAYLAND_DISPLAY"] == "wayland-0"
    assert "Parent viewed a screenshot" in parent.get("/parent").text


def test_screenshot_reports_missing_tool(parent, monkeypatch):
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: None)
    r = parent.get("/parent/screen.png")
    assert r.status_code == 503 and "apt install -y grim" in r.json()["detail"]


# ---- Claude API key and model in Settings -----------------------------------
GOOD_KEY = "sk-ant-api03-" + "a1B2" * 10


def claude_settings(client, **fields):
    return client.post("/parent/claude", data={"csrf_token": csrf(client), "model": "claude-sonnet-5-5", **fields})


def test_api_key_saved_privately_and_never_shown(parent, data_dir):
    assert claude_settings(parent, api_key=GOOD_KEY).status_code == 303
    path = data_dir / "anthropic_api_key"
    assert path.read_text().strip() == GOOD_KEY and (path.stat().st_mode & 0o777) == 0o600
    page = parent.get("/parent").text
    assert GOOD_KEY not in page and "API key saved …a1B2" in page
    assert lesson_app.anthropic_key() == GOOD_KEY
    with lesson_app.database() as c:  # not stored in the database (so not in database backups)
        assert GOOD_KEY not in json.dumps([list(r) for r in c.execute("select * from settings")])
    claude_settings(parent, api_key="")  # blank keeps it
    assert lesson_app.anthropic_key() == GOOD_KEY


def test_saved_key_turns_claude_features_on(parent):
    assert parent.post("/ai/homework", data={"csrf_token": csrf(parent), "subject": "math", "notes": "x",
                                             "count": "5"}).status_code == 400  # no key yet
    claude_settings(parent, api_key=GOOD_KEY)
    lesson_app.require_claude()  # no longer raises


def test_key_and_model_validation(parent):
    assert claude_settings(parent, api_key="not-a-key").status_code == 400
    assert claude_settings(parent, api_key=GOOD_KEY, model="gpt-4").status_code == 400


def test_remove_key_falls_back_to_env(parent, monkeypatch):
    claude_settings(parent, api_key=GOOD_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env-0000000000000000")
    toggle(parent, "/parent/claude/remove-key")
    assert lesson_app.anthropic_key() == "sk-ant-from-env-0000000000000000"
    assert "The .env key is still used." in parent.get("/parent").text


def test_chosen_model_is_used(parent, claude):
    fake = claude([("end_turn", [{"type": "text", "text": "ok"}])])
    claude_settings(parent, model="claude-haiku-5-5")
    ask_manager(parent, "math", "hi")
    assert fake.calls[0]["model"] == "claude-haiku-5-5"


def test_test_key_reports_results(parent, monkeypatch):
    import anthropic
    import httpx2
    claude_settings(parent, api_key=GOOD_KEY)
    outcomes = []

    class Models:
        def retrieve(self, model):
            outcome = outcomes.pop(0)
            if outcome:
                raise outcome
            return {"id": model}

    monkeypatch.setattr(lesson_app, "claude_client", lambda: NS(models=Models()))
    response = lambda code: httpx2.Response(code, request=httpx2.Request("GET", "https://api.anthropic.com/v1/models/m"))  # noqa: E731
    cases = [(None, "The key works"),
             (anthropic.AuthenticationError("bad", response=response(401), body=None), "rejected this key"),
             (anthropic.NotFoundError("missing", response=response(404), body=None), "is not available to it")]
    for error, text in cases:
        outcomes.append(error)
        toggle(parent, "/parent/claude/test")
        assert text in parent.get("/parent").text


def test_claude_settings_require_parent(client):
    for path in ("/parent/claude", "/parent/claude/test", "/parent/claude/remove-key"):
        assert client.post(path, data={}).status_code == 403


def test_steam_link_starts_on_the_desktop(monkeypatch, tmp_path):
    (tmp_path / "wayland-0").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/steamlink")
    monkeypatch.setattr(lesson_app, "_steamlink_process", None)
    seen = {}

    class Proc:
        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        seen.update(cmd=cmd, env=kwargs["env"])
        return Proc()

    monkeypatch.setattr(lesson_app.subprocess, "Popen", fake_popen)
    lesson_app.open_steam_link()
    assert seen["cmd"] == ["steamlink"]
    assert seen["env"]["WAYLAND_DISPLAY"] == "wayland-0" and seen["env"]["DISPLAY"] == ":0"
    assert seen["env"]["XDG_RUNTIME_DIR"] == str(tmp_path)


def test_helper_works_without_a_console(monkeypatch):
    """Started with pythonw/pyw there is no stderr; requests must still be answered."""
    import urllib.request
    helper = load_helper("z" * 20)
    monkeypatch.setattr(helper.sys, "stderr", None)
    server = HTTPServer(("127.0.0.1", 0), helper.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/ping", data=b"{}",
                                     headers={"Authorization": "Bearer " + "z" * 20}, method="POST")
        assert json.load(urllib.request.urlopen(req, timeout=5))["message"] == "ok"
    finally:
        server.shutdown()


# ---- Steam Link auto-start ---------------------------------------------------
def test_play_presses_start_playing_when_enabled(parent, monkeypatch):
    monkeypatch.setenv("ALLOW_STEAM_LAUNCH", "true")
    monkeypatch.setattr(lesson_app, "notify_gaming_pc", lambda app_id: None)
    started = iter([True, False])
    monkeypatch.setattr(lesson_app, "open_steam_link", lambda: next(started))
    scheduled = []
    monkeypatch.setattr(lesson_app, "schedule_start_playing", lambda delay: scheduled.append(delay))
    add_game(parent)
    complete_all(parent)
    parent.post("/play/1")
    assert scheduled == [6]
    parent.post("/play/1")  # Steam Link already open: no second press
    assert scheduled == [6]


def test_autostart_switch_and_delay(parent, monkeypatch):
    monkeypatch.setenv("ALLOW_STEAM_LAUNCH", "true")
    monkeypatch.setattr(lesson_app, "notify_gaming_pc", lambda app_id: None)
    monkeypatch.setattr(lesson_app, "open_steam_link", lambda: True)
    scheduled = []
    monkeypatch.setattr(lesson_app, "schedule_start_playing", lambda delay: scheduled.append(delay))
    assert parent.post("/parent/gaming-pc/autostart", data={"csrf_token": csrf(parent), "delay": 9}).status_code == 303
    assert parent.post("/parent/gaming-pc/autostart", data={"csrf_token": csrf(parent), "delay": 99}).status_code == 400
    add_game(parent)
    complete_all(parent)
    parent.post("/play/1")
    toggle(parent, "/parent/gaming-pc/autostart/toggle")  # off
    parent.post("/play/1")
    assert scheduled == [9]


def test_press_start_playing_uses_wtype_on_the_desktop(monkeypatch, tmp_path):
    (tmp_path / "wayland-0").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(lesson_app, "steamlink_running", lambda: True)
    calls = []
    monkeypatch.setattr(lesson_app.subprocess, "run", lambda cmd, **k: calls.append((cmd, k["env"])))
    assert lesson_app.press_start_playing(0) is True
    assert calls[0][0] == ["/usr/bin/wtype", "-k", "Return"] and calls[0][1]["WAYLAND_DISPLAY"] == "wayland-0"
    monkeypatch.setattr(lesson_app, "steamlink_running", lambda: False)  # closed before the delay ended
    assert lesson_app.press_start_playing(0) is False and len(calls) == 1


def test_guard_matches_steam_link_by_command_line():
    import importlib.util as iu
    spec = iu.spec_from_file_location("guard", "scripts/reward_guard.py")
    guard = iu.module_from_spec(spec)
    spec.loader.exec_module(guard)
    seen = []
    guard.subprocess = NS(run=lambda cmd, **k: seen.append(cmd) or NS(returncode=0), DEVNULL=None)
    assert guard.running("steamlink") and seen[-1] == ["pgrep", "-f", "-i", "--", "steamlink"]
    guard.say = lambda text: None
    guard.STEAMLINK = "steamlink"
    guard.stop({"service": "games", "delay": 0})
    assert seen[-1] == ["pkill", "-f", "-i", "--", "steamlink"]


# ---- Grounded Mode closes a reward that is already open ----------------------
def test_lock_closes_open_youtube(parent, clock):
    complete_all(parent)
    assert parent.get("/youtube-kids").status_code == 302
    assert beat(parent, clock)["action"] == "none"
    parent.post("/parent/rewards", data={"action": "lock", "csrf_token": csrf(parent)})
    reply = beat(parent, clock)
    assert reply["action"] == "stop" and reply["say"].startswith("Grounded Mode is on")
    assert beat(parent, clock)["active"] is False  # session ended, time no longer counted


def test_lock_pauses_and_closes_a_game(parent, clock, steam, monkeypatch):
    pressed = []
    monkeypatch.setattr(lesson_app, "pause_game_on_pc", lambda key: pressed.append(key))
    add_game(parent)
    parent.post("/parent/games/1/pause-key", data={"csrf_token": csrf(parent), "pause_key": "esc"})
    complete_all(parent)
    parent.post("/play/1")
    beat(parent, clock, steam=True)
    parent.post("/parent/rewards", data={"action": "lock", "csrf_token": csrf(parent)})
    reply = beat(parent, clock, steam=True)
    assert reply["action"] == "stop" and reply["service"] == "games" and pressed == ["esc"]


def test_switching_a_service_off_closes_it(parent, clock):
    complete_all(parent)
    parent.get("/youtube-kids")
    toggle(parent, "/parent/services/youtube/toggle")
    assert beat(parent, clock)["action"] == "stop"


def test_time_up_still_says_time_is_up(parent, clock):
    complete_all(parent)
    set_minutes(parent, 1)
    parent.get("/youtube-kids")
    reply = {}
    for _ in range(6):
        reply = beat(parent, clock)
        if reply["action"] == "stop":
            break
    assert reply["say"] == "Time is up. Great job today!"


# ---- progress feedback for Claude jobs ----------------------------------------
HTML = {"Accept": "text/html,application/xhtml+xml"}


def test_claude_finished_message_and_scroll(parent, fake_claude):
    r = upload(parent, files=[("files", ("hw.png", PNG, "image/png"))])
    assert r.status_code == 303
    page = parent.get("/parent").text
    assert "Claude finished: 3 new math questions ready for review below." in page
    assert 'data-scroll-review="1"' in page
    assert 'data-scroll-review="1"' not in parent.get("/parent").text  # only once


def test_browser_form_errors_come_back_as_a_red_message(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lesson_app, "call_claude_batch", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    data = {"csrf_token": csrf(parent), "subject": "math", "notes": "x", "count": "5"}
    r = parent.post("/ai/homework", data=data, headers=HTML)
    assert r.status_code == 303 and r.headers["location"] == "/parent"
    assert "Claude could not produce a question set" in parent.get("/parent").text
    assert parent.post("/ai/homework", data=data).status_code == 502  # scripts still get the error code


def test_form_errors_for_logged_out_visitors_are_unchanged(client):
    assert client.post("/parent/settings", data={}, headers=HTML).status_code == 403


def test_claude_forms_are_marked_for_the_working_indicator(parent):
    page = parent.get("/parent").text
    for action in ("/ai/homework", "/parent/passages/sourced", "/parent/passages/own-text", "/parent/spelling-list"):
        assert f'class="claude-form"' in page.split(f'action="{action}"')[0][-120:]
    assert 'data-drafts="0"' in page


# ---- maintenance mode ---------------------------------------------------------
def start_maintenance(client, minutes=60):
    return client.post("/parent/maintenance", data={"csrf_token": csrf(client), "minutes": minutes})


def test_maintenance_closes_kiosk_and_ends_reward(parent, clock, policy):
    complete_all(parent)
    parent.get("/youtube-kids")
    beat(parent, clock)
    assert start_maintenance(parent).status_code == 303
    reply = beat(parent, clock)
    assert reply["action"] == "maintenance" and reply["active"] is False
    assert parent.get("/kiosk/mode").json()["mode"] == "maintenance"
    assert policy() == {}  # the website lock is lifted while a parent uses the desktop
    with lesson_app.database() as c:
        assert lesson_app.open_session(c) is None
    assert "Maintenance mode is on until" in parent.get("/parent").text


def test_maintenance_ends_by_itself(parent, clock, policy):
    start_maintenance(parent, 15)
    assert beat(parent, clock)["action"] == "maintenance"
    clock.t += 15 * 60 + 1
    assert beat(parent, clock)["action"] == "none"
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"
    assert policy()["URLBlocklist"] == ["*", "chrome://*"]  # lock is back


def test_desktop_shortcut_and_dashboard_end_maintenance(parent, clock):
    start_maintenance(parent)
    assert parent.post("/kiosk/resume").json()["mode"] == "kiosk"
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"
    start_maintenance(parent)
    parent.post("/parent/maintenance/end", data={"csrf_token": csrf(parent)})
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"


def test_maintenance_needs_a_parent_and_the_pi(client):
    assert client.post("/parent/maintenance", data={}).status_code == 403
    assert client.get("/kiosk/mode").status_code == 403  # TestClient is not 127.0.0.1
    assert client.post("/kiosk/resume").status_code == 403


def test_maintenance_minutes_validated(parent):
    assert start_maintenance(parent, 1).status_code == 400
    assert start_maintenance(parent, 1000).status_code == 400


# ---- natural voice (Piper) and the child's screen refreshing itself -------------
def install_fake_piper(data_dir, voices=("en_US-lessac-medium",), fail=False):
    """A stand-in for the Piper program: records its arguments and writes a tiny WAV."""
    root = data_dir / "piper"
    (root / "piper").mkdir(parents=True, exist_ok=True)
    (root / "voices").mkdir(exist_ok=True)
    for v in voices:
        (root / "voices" / f"{v}.onnx").write_bytes(b"model")
        (root / "voices" / f"{v}.onnx.json").write_text("{}")
    script = root / "piper" / "piper"
    script.write_text("#!/bin/sh\n" + ("exit 1\n" if fail else
                      'echo "$@" >> "$(dirname "$0")/calls.log"\n'
                      'while [ $# -gt 0 ]; do [ "$1" = "--output_file" ] && out="$2"; shift; done\n'
                      'cat > /dev/null; printf "RIFFpiper" > "$out"\n'))
    script.chmod(0o755)
    return root / "piper" / "calls.log"


def test_piper_voice_used_and_cached(parent, data_dir):
    log_file = install_fake_piper(data_dir)
    assert lesson_app.synthesize("because", slow=True) == b"RIFFpiper"
    assert lesson_app.synthesize("because", slow=True) == b"RIFFpiper"  # second time from the cache
    calls = log_file.read_text().splitlines()
    assert len(calls) == 1 and "en_US-lessac-medium.onnx" in calls[0] and "--length_scale 1.150" in calls[0]
    assert "natural voice (Piper)" in parent.get("/parent").text


def test_hear_the_word_uses_piper(parent, data_dir):
    install_fake_piper(data_dir)
    retire_seed_questions(parent)
    add_question(parent, "spelling", "A place to learn", "school", qtype="letters")
    assert current(parent, "spelling")["question"]["can_speak"] is True
    r = parent.get("/round/spelling/speak")
    assert r.status_code == 200 and r.content == b"RIFFpiper"


def test_falls_back_to_espeak_when_piper_fails(parent, data_dir, monkeypatch):
    install_fake_piper(data_dir, fail=True)
    real_run = lesson_app.subprocess.run
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/espeak-ng" if name == "espeak-ng" else None)

    def run(cmd, **kwargs):
        if cmd[0] == "/usr/bin/espeak-ng":
            return NS(stdout=b"RIFFespeak")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(lesson_app.subprocess, "run", run)
    assert lesson_app.synthesize("friend") == b"RIFFespeak"


def test_voice_settings(parent, data_dir):
    install_fake_piper(data_dir, voices=("en_US-lessac-medium", "en_US-ryan-medium"))
    r = parent.post("/parent/voice", data={"csrf_token": csrf(parent), "voice": "en_US-ryan-medium", "speed": "1.25"})
    assert r.status_code == 303
    lesson_app.synthesize("hello")
    assert "en_US-ryan-medium.onnx" in (data_dir / "piper" / "piper" / "calls.log").read_text()
    assert parent.post("/parent/voice", data={"csrf_token": csrf(parent), "voice": "robot", "speed": "1.0"}).status_code == 400
    assert parent.get("/parent/voice/sample.wav").content == b"RIFFpiper"


def test_voice_routes_are_protected(client):
    assert client.get("/parent/voice/sample.wav").status_code == 403
    assert client.post("/parent/voice", data={}).status_code == 403
    assert client.get("/kiosk/say?text=hi").status_code == 403  # Pi only


def test_child_screen_learns_when_it_is_unlocked(parent):
    before = parent.get("/child/state").json()
    assert before["unlocked"] is False
    parent.post("/parent/rewards", data={"action": "override", "csrf_token": csrf(parent)})
    after = parent.get("/child/state").json()
    assert after["unlocked"] is True and after["key"] != before["key"]
    html = parent.get("/").text
    assert 'data-unlocked="1"' in html and f'data-state="{after["key"]}"' in html


def test_piper_failure_is_shown_not_silent(parent, data_dir, monkeypatch):
    install_fake_piper(data_dir)
    script = data_dir / "piper" / "piper" / "piper"
    script.write_text("#!/bin/sh\necho 'error while loading shared libraries: libfoo.so' >&2\nexit 127\n")
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: None)  # no espeak either
    with pytest.raises(ValueError):
        lesson_app.synthesize("hello")
    page = parent.get("/parent").text
    assert "The natural voice failed" in page and "exit code 127" in page and "libfoo.so" in page
    install_fake_piper(data_dir)  # a working Piper clears the message
    lesson_app.synthesize("hello again")
    assert "The natural voice failed" not in parent.get("/parent").text


def test_voice_card_shows_where_it_looks(parent, data_dir):
    page = parent.get("/parent").text
    assert str(data_dir / "piper") in page and "program not found" in page


def test_missing_voice_uses_another_natural_voice(parent, data_dir):
    log_file = install_fake_piper(data_dir, voices=("en_US-lessac-medium",))
    parent.post("/parent/voice", data={"csrf_token": csrf(parent), "voice": "en_US-amy-medium", "speed": "1.0"})
    assert lesson_app.synthesize("hello") == b"RIFFpiper"
    assert "en_US-lessac-medium.onnx" in log_file.read_text()
    page = parent.get("/parent").text
    assert "Amy is not downloaded; using Lessac" in page


def test_sample_plays_the_selected_voice_before_saving(parent, data_dir):
    log_file = install_fake_piper(data_dir, voices=("en_US-lessac-medium", "en_US-amy-medium", "en_US-ryan-medium"))
    for voice in ("en_US-amy-medium", "en_US-ryan-medium"):
        r = parent.get(f"/parent/voice/sample.wav?voice={voice}&speed=0.85")
        assert r.status_code == 200
        assert f"{voice}.onnx" in log_file.read_text().splitlines()[-1]
        assert "--length_scale 0.850" in log_file.read_text().splitlines()[-1]
    assert parent.get("/parent/voice/sample.wav?voice=robot").status_code == 400
    with lesson_app.database() as c:
        assert lesson_app.voice_settings(c)["voice"] == "en_US-lessac-medium"  # nothing was saved


def test_current_piper_preferred_over_old_release(data_dir, monkeypatch, tmp_path):
    old_log = install_fake_piper(data_dir)
    new = tmp_path / "venv-piper"
    new.write_text('#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = "--output_file" ] && out="$2"; shift; done\n'
                   'cat > /dev/null; printf "RIFFnew" > "$out"\n')
    new.chmod(0o755)
    monkeypatch.setenv("LESSON_GATE_PIPER", str(new))
    assert lesson_app.piper_binary() == new
    assert lesson_app.synthesize("newer voice please") == b"RIFFnew"
    assert not old_log.exists()  # the old release was not used


def test_fallback_audio_is_not_cached_as_the_natural_voice(parent, data_dir, monkeypatch):
    install_fake_piper(data_dir, fail=True)
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/espeak-ng" if name == "espeak-ng" else None)
    real_run = lesson_app.subprocess.run
    monkeypatch.setattr(lesson_app.subprocess, "run",
                        lambda cmd, **k: NS(stdout=b"RIFFrobot") if cmd[0] == "/usr/bin/espeak-ng" else real_run(cmd, **k))
    assert lesson_app.synthesize("cache me not") == b"RIFFrobot"
    install_fake_piper(data_dir)  # Piper fixed
    assert lesson_app.synthesize("cache me not") == b"RIFFpiper"


# ---- the kiosk browser steps aside while a game streams --------------------------
def test_starting_a_game_closes_the_kiosk_until_it_ends(parent, clock, steam, monkeypatch):
    closed = []
    monkeypatch.setattr(lesson_app, "close_kiosk_browser", lambda: closed.append(1))
    add_game(parent)
    complete_all(parent)
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"
    assert parent.post("/play/1").status_code == 200
    assert closed == [1]
    assert parent.get("/kiosk/mode").json()["mode"] == "game"  # kiosk.sh waits instead of reopening
    assert beat(parent, clock, steam=True)["hide_kiosk"] is True
    clock.t += lesson_app.STEAM_START_GRACE
    assert beat(parent, clock, steam=False)["active"] is False  # he quit Steam Link
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"  # the kiosk comes back


def test_kiosk_returns_when_game_time_is_up(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "pause_game_on_pc", lambda key: None)
    add_game(parent)
    complete_all(parent)
    set_minutes(parent, 1)
    parent.post("/play/1")
    reply = {}
    for _ in range(6):
        reply = beat(parent, clock, steam=True)
        if reply["action"] == "stop":
            break
    assert reply["action"] == "stop" and "hide_kiosk" not in reply
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"


def test_youtube_does_not_close_the_kiosk(parent, clock):
    complete_all(parent)
    parent.get("/youtube-kids")
    assert "hide_kiosk" not in beat(parent, clock)
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"


# ---- staying signed in ---------------------------------------------------------
def test_remembered_sign_in_lasts_on_a_parent_device(client, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(lesson_app.time, "time", lambda: now[0])
    client.post("/login", data={"password": "test-password", "remember": "1"})
    now[0] += 3 * 24 * 3600  # three days later
    assert "Parent Control Center" in client.get("/parent").text


def test_normal_sign_in_expires_after_idle_hours(client, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(lesson_app.time, "time", lambda: now[0])
    client.post("/login", data={"password": "test-password"})
    now[0] += 7 * 3600
    assert "Parent Control Center" in client.get("/parent").text  # still active (and extended)
    now[0] += 9 * 3600
    assert "Parent access" in client.get("/parent").text  # idle too long


def test_on_the_pi_sign_in_is_short_and_child_screen_signs_out(client, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(lesson_app.time, "time", lambda: now[0])
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)
    page = client.get("/parent").text
    assert "Keep me signed in" not in page
    client.post("/login", data={"password": "test-password", "remember": "1"})  # remember ignored on the Pi
    now[0] += 20 * 60
    assert "Parent access" in client.get("/parent").text
    client.post("/login", data={"password": "test-password"})
    client.post("/logout")
    assert "Parent access" in client.get("/parent").text


def test_child_screen_button_keeps_a_remote_parent_signed_in(parent):
    parent.post("/logout")
    assert "Parent Control Center" in parent.get("/parent").text
    parent.post("/logout", data={"sign_out": "1"})
    assert "Parent access" in parent.get("/parent").text


# ---- curriculum pictures ---------------------------------------------------------
import visuals

PICTURES = [
    ({"type": "clock", "hour": 3, "minute": 45}, "3:45"),
    ({"type": "fraction", "shape": "bar", "parts": 8, "shaded": 3}, "3/8"),
    ({"type": "fraction", "shape": "circle", "parts": 4, "shaded": 1}, "1/4"),
    ({"type": "array", "rows": 3, "cols": 4, "item": "star"}, "12"),
    ({"type": "number_line", "start": 0, "end": 2, "ticks_per_unit": 4, "mark": 3}, "3/4"),
    ({"type": "number_line", "start": 0, "end": 10, "mark": 7}, "7"),
    ({"type": "area", "rects": [[0, 0, 4, 3]]}, "12"),
    ({"type": "perimeter", "rects": [[0, 0, 4, 3]]}, "14"),
    ({"type": "area", "rects": [[0, 0, 3, 2], [0, 2, 1, 2]]}, "8"),       # an L shape
    ({"type": "perimeter", "rects": [[0, 0, 3, 2], [0, 2, 1, 2]]}, "14"),
    ({"type": "money", "coins": {"quarter": 2, "dime": 1, "penny": 3}, "bills": {"one": 1}}, "$1.63"),
    ({"type": "base_ten", "hundreds": 2, "tens": 3, "ones": 5}, "235"),
]


@pytest.mark.parametrize("picture,answer", PICTURES)
def test_pictures_draw_and_know_their_answer(picture, answer):
    clean = visuals.validate(picture)
    svg = visuals.render(clean)
    assert svg.startswith("<svg") and 'width="' in svg and "<script" not in svg
    kind, value = visuals.shown(clean)
    assert visuals.answer_matches(kind, value, answer)


@pytest.mark.parametrize("kind,value,good,bad", [
    ("time", (3, 45), ["3:45", "03:45", "3:45 pm"], ["3:40", "4:45"]),
    ("fraction", visuals.Fraction(3, 4), ["3/4", "6/8", "0.75"], ["3/8", "4/3"]),
    ("fraction", visuals.Fraction(7, 4), ["1 3/4", "7/4"], ["1 1/4"]),
    ("money", 163, ["$1.63", "1.63", "163¢", "163 cents"], ["$1.36", "63¢"]),
    ("number", visuals.Fraction(12), ["12"], ["13", "twelve"]),
])
def test_equivalent_answers_accepted(kind, value, good, bad):
    assert all(visuals.answer_matches(kind, value, g) for g in good)
    assert not any(visuals.answer_matches(kind, value, b) for b in bad)


@pytest.mark.parametrize("picture", [
    {"type": "clock", "hour": 13, "minute": 0},
    {"type": "fraction", "parts": 4, "shaded": 5},
    {"type": "array", "rows": 0, "cols": 3},
    {"type": "number_line", "start": 0, "end": 50, "ticks_per_unit": 4, "mark": 1},
    {"type": "bar_graph", "categories": [{"label": "A", "value": 3}]},
    {"type": "area", "rects": [[0, 0, 2, 2], [5, 5, 2, 2]]},   # two separate pieces
    {"type": "money", "coins": {}, "bills": {}},
    {"type": "dragon"},
])
def test_bad_pictures_rejected(picture):
    with pytest.raises(ValueError):
        visuals.validate(picture)


def test_graph_labels_are_escaped():
    svg = visuals.render(visuals.validate({"type": "bar_graph", "title": "<b>x</b>",
                                           "categories": [{"label": "<i>Cats</i>", "value": 3},
                                                          {"label": "Dogs", "value": 5}]}))
    assert "<i>" not in svg and "&lt;i&gt;" in svg


def test_answer_that_does_not_match_the_picture_is_rejected():
    with pytest.raises(ValueError, match="does not match the picture"):
        qlib.normalize("math", {"qtype": "entry", "prompt": "What time is it?", "answer": "3:40",
                                "visual": {"type": "clock", "hour": 3, "minute": 45}})
    with pytest.raises(ValueError, match="wrong choice also matches"):
        qlib.normalize("math", {"qtype": "choice", "prompt": "What fraction is shaded?", "answer": "1/2",
                                "wrong_choices": ["2/4", "1/3"], "visual": {"type": "fraction", "parts": 4, "shaded": 2}})
    with pytest.raises(ValueError):
        qlib.normalize("spelling", {"qtype": "entry", "prompt": "x", "answer": "x",
                                    "visual": {"type": "clock", "hour": 3, "minute": 0}})


def test_graph_question_is_flagged_when_the_number_is_not_on_the_graph():
    graph = {"type": "bar_graph", "categories": [{"label": "Cats", "value": 5}, {"label": "Dogs", "value": 3}]}
    _, ok, *_ = qlib.normalize("math", {"qtype": "entry", "prompt": "How many more cats?", "answer": "2", "visual": graph})
    _, off, *_ = qlib.normalize("math", {"qtype": "entry", "prompt": "How many more cats?", "answer": "4", "visual": graph})
    assert "flag" not in ok and "flag" in off


def test_picture_question_round_trip(parent):
    retire_seed_questions(parent)
    r = add_question(parent, "math", "How much money is shown?", "$1.35", picture_type="money",
                     picture_text="5 quarters, 1 dime")
    assert r.status_code == 303
    q = current(parent, "math")["question"]
    assert q["has_visual"] is True and "1.35" not in json.dumps(q)
    pic = parent.get("/round/math/visual.svg")
    assert pic.status_code == 200 and pic.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in pic.headers["content-security-policy"]
    assert post_answer(parent, "math", q["id"], "135¢").json()["complete"]  # equivalent form accepted


def test_set_the_clock(parent):
    retire_seed_questions(parent)
    assert add_question(parent, "math", "Show 4:30 on the clock.", "4:30", qtype="set_clock").status_code == 303
    assert add_question(parent, "math", "Show 4:32", "4:32", qtype="set_clock").status_code == 400  # 5-minute steps
    q = current(parent, "math")["question"]
    assert q["qtype"] == "set_clock" and set(q) == {"id", "qtype", "prompt", "can_speak", "strict"}
    assert not post_answer(parent, "math", q["id"], "6:20").json()["correct"]
    assert post_answer(parent, "math", q["id"], "4:30").json()["complete"]


def test_shade_the_fraction(parent):
    retire_seed_questions(parent)
    assert add_question(parent, "math", "Shade 1/2 of the bar.", "1/2", qtype="shade_fraction", parts="8").status_code == 303
    assert add_question(parent, "math", "Shade 1/3", "1/3", qtype="shade_fraction", parts="8").status_code == 400
    q = current(parent, "math")["question"]
    assert q["parts"] == 8 and q["shape"] == "bar" and "shaded" not in q
    assert not post_answer(parent, "math", q["id"], "3").json()["correct"]
    assert post_answer(parent, "math", q["id"], "4").json()["complete"]


@pytest.mark.parametrize("kind,text,expected", [
    ("clock", "3:45", {"hour": 3, "minute": 45}),
    ("fraction", "circle 1/4", {"shape": "circle", "parts": 4, "shaded": 1}),
    ("array", "3 x 4 stars", {"rows": 3, "cols": 4, "item": "star"}),
    ("number_line", "0-2 step 1/4 at 3/4", {"start": 0, "end": 2, "ticks_per_unit": 4, "mark": 3}),
    ("bar_graph", "Cats 5, Dogs 3, Fish 2", {"scale": 1}),
    ("area", "4 x 3", {"rects": [[0, 0, 4, 3]]}),
    ("money", "2 quarters, 1 dime, 3 pennies, 1 one-dollar bill",
     {"coins": {"quarter": 2, "dime": 1, "nickel": 0, "penny": 3}, "bills": {"one": 1, "five": 0}}),
    ("base_ten", "235", {"hundreds": 2, "tens": 3, "ones": 5}),
])
def test_parent_picture_details(kind, text, expected):
    picture = visuals.from_text(kind, text)
    assert {k: picture[k] for k in expected} == expected


def test_claude_picture_questions_checked(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    base = {"wrong_choices": [], "items": [], "groups": [], "sort_items": [], "standard": "", "hint": "", "explanation": ""}
    monkeypatch.setattr(lesson_app, "call_claude_batch", lambda *a: [
        {**base, "qtype": "entry", "prompt": "What time is it?", "answer": "2:15",
         "visual_json": '{"type": "clock", "hour": 2, "minute": 15}', "standard": "3.MD.A.1"},
        {**base, "qtype": "entry", "prompt": "How many stars?", "answer": "13",          # wrong: 3 x 4 = 12
         "visual_json": '{"type": "array", "rows": 3, "cols": 4, "item": "star"}'},
        {**base, "qtype": "set_clock", "prompt": "Show 7:05", "answer": "7:05", "visual_json": ""},
    ])
    retire_seed_questions(parent)
    upload(parent)
    with lesson_app.database() as c:
        prompts = [r[0] for r in c.execute("select prompt from questions where status='draft'")]
    assert sorted(prompts) == ["Show 7:05", "What time is it?"]  # the mismatched array was dropped
    page = parent.get("/parent").text
    assert "visual.svg" in page and "3.MD.A.1" in page


# ---- Steam Link is started from the desktop session by the guard ------------------
def test_game_asks_the_guard_to_start_steam_link(parent, clock, steam, monkeypatch):
    add_game(parent)
    complete_all(parent)
    beat(parent, clock)  # the guard is running
    assert parent.post("/play/1").status_code == 200
    assert steam == [("pc", "440")]  # the service did NOT start Steam Link itself
    request = parent.get("/kiosk/launch").json()
    assert request == {"launch": True, "autostart": True, "delay": 6}
    assert parent.get("/kiosk/launch").json() == {}  # handed over once


def test_stale_launch_request_is_ignored(parent, clock, steam):
    add_game(parent)
    complete_all(parent)
    beat(parent, clock)
    parent.post("/play/1")
    clock.t += 120
    assert parent.get("/kiosk/launch").json() == {}


def test_without_the_guard_the_service_starts_steam_link(parent, steam):
    add_game(parent)
    complete_all(parent)
    parent.post("/play/1")
    assert steam == [("pc", "440"), ("link",)]


def test_launch_requests_only_from_the_pi(client):
    assert client.get("/kiosk/launch").status_code == 403


def test_steam_link_log_for_parents(parent, client, data_dir):
    assert "No Steam Link log yet" in parent.get("/parent/steamlink-log").text
    (data_dir / "steamlink.log").write_text("line 1\nERROR: could not open display\n")
    assert "could not open display" in parent.get("/parent/steamlink-log").text
    parent.post("/logout", data={"sign_out": "1"})
    assert parent.get("/parent/steamlink-log").status_code == 403


def test_guard_launches_steam_link_with_a_log(tmp_path, monkeypatch):
    import importlib.util as iu
    spec = iu.spec_from_file_location("guard2", "scripts/reward_guard.py")
    guard = iu.module_from_spec(spec)
    spec.loader.exec_module(guard)
    started, pressed = [], []
    monkeypatch.setattr(guard, "STEAMLINK_LOG", tmp_path / "steamlink.log")
    monkeypatch.setattr(guard, "running", lambda name: bool(started))
    monkeypatch.setattr(guard.subprocess, "Popen", lambda cmd, **k: started.append((cmd, k["stdout"].name)))
    monkeypatch.setattr(guard.subprocess, "run", lambda cmd, **k: pressed.append(cmd))
    monkeypatch.setattr(guard.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(guard.threading, "Thread", lambda target, args, daemon: NS(start=lambda: target(0)))
    guard.launch_steamlink({"launch": True, "autostart": True, "delay": 0})
    assert started[0][0] == guard.STEAMLINK_COMMAND and started[0][1].endswith("steamlink.log")
    assert pressed == [["wtype", "-k", "Return"]]
    guard.launch_steamlink({"launch": True})  # already running: not started twice
    assert len(started) == 1
