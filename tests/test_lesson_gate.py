import json
import re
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


def review_section(page):
    return page.split('<section class="tab stack" id="review"')[1].split('<section class="tab')[0]


def test_drafts_wait_on_the_review_page_not_questions(parent, fake_claude):
    r = upload(parent, files=[("files", ("hw.png", PNG, "image/png"))])
    assert r.headers["location"].endswith("#review")  # Claude finished: straight to Review
    page = parent.get("/parent").text
    questions = page.split('id="questions"')[1].split('<section class="tab')[0]
    assert "Draft set to review" in review_section(page) and "40 + 2 = ?" in review_section(page)
    assert "review-card" not in questions and "Draft set to review" not in questions
    assert 'data-review-filter="math"' in review_section(page) and 'href="#review/math"' in questions
    # a draft's own buttons and picture tools come back to Review; the bank's come back to Questions
    draft = review_section(page).split('data-anchor="q')[1].split('"')[0]
    assert f'action="/parent/questions/{draft}/approve" method="post"><input type="hidden" name="csrf_token"' in page
    assert review_section(page).count('name="return_to" value="review"') >= 3
    def go(path, **data):
        return parent.post(path, data={"csrf_token": csrf(parent), **data}).headers["location"]
    assert go(f"/parent/questions/{draft}/approve", return_to="review") == "/parent#review"
    assert go(f"/parent/questions/{draft}/image/remove", return_to="review") == "/parent#review"
    assert go(f"/parent/questions/{draft}/delete", return_to="review") == "/parent#review"
    assert go("/parent/questions/1/retire") == "/parent#questions"
    assert go("/parent/questions/1/approve") == "/parent#questions"  # Bring back, in the question bank
    assert go("/parent/questions/1/image/remove") == "/parent#questions"
    assert go("/parent/batches/1/approve") == "/parent#review"
    assert go("/parent/batches/1/discard") == "/parent#review"
    assert "Nothing to review. Drafts from Claude land here." in parent.get("/parent").text
    assert "<h2>Needs practice</h2>" not in review_section(parent.get("/parent").text)


def test_review_holds_subject_suggestions_and_today_keeps_its_own(parent):
    with lesson_app.database() as c:
        for origin, reason in (("", "Mastered long ago"), ("home", "From the Today chat")):
            c.execute("insert into manager_suggestions(subject, kind, question_ids, reason, origin, created_at) "
                      "values('math', 'retire', '[1]', ?, ?, '2026-01-01T00:00:00')", (reason, origin))
        subject_id, home_id = [r[0] for r in c.execute("select id from manager_suggestions order by id")]
    page = parent.get("/parent").text
    review = review_section(page)
    assert "Suggestion:" in review and "Mastered long ago" in review and "From the Today chat" not in review
    assert page.count(f'action="/parent/suggestions/{subject_id}/apply"') == 1  # on Review only
    assert page.count(f'action="/parent/suggestions/{home_id}/apply"') == 1     # on Today only
    assert 'data-manager="math" data-drafts="0" data-suggestions="1"' in page  # the math manager counts its own only
    r = parent.post(f"/parent/suggestions/{subject_id}/dismiss", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#review"
    r = parent.post(f"/parent/suggestions/{home_id}/dismiss", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#today"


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


def test_progress_page_holds_the_report_skills_and_times_tables(parent):
    """The old Weekly report and Skills pages are one page now: the printable report first, then Skills (still
    article#skills, which #skills opens) and the times-table grid."""
    complete_all(parent)
    html = parent.get("/parent").text
    progress = html.split('<section class="tab stack" id="progress"')[1].split("</section>")[0]
    for part in ("Weekly Progress", "3/3", 'id="print-report"', 'id="skills"', "Times tables", "Day by day",
                 'href="#questions/'):
        assert part in progress, part
    assert progress.index("Weekly Progress") < progress.index('id="skills"') < progress.index("Times tables")
    assert "<h2>Needs practice</h2>" not in progress  # that heading belongs to Questions only
    assert 'id="reports"' not in html and 'id="history"' not in html  # the old pages are folded in


def test_activity_is_grouped_by_day_with_filter_chips(parent):
    from datetime import timedelta
    now = _dt.fromisoformat(lesson_app.today() + "T09:15:00")
    rows = [("Game started: Minecraft", now, "games"),
            ("Claude drafted 5 math questions for review", now, "claude"),
            ("Parent viewed a screenshot of the screen", now, "screenshot"),
            ("Nintendo account connected (1 console)", now - timedelta(days=1), "switch"),
            ("He moved 20 minutes of reward time to his Nintendo Switch", now - timedelta(days=1), "switch"),
            ("math completed (3/3)", now - timedelta(days=1), "him"),
            ("Morning routine done", now - timedelta(days=1), "him"),
            ("He asked for 15 more minutes", now - timedelta(days=1), "him"),
            ("Evening routine done (+5 minutes of reward time tomorrow!)", now - timedelta(days=1), "him"),
            ("Reward time used up (Minecraft)", now - timedelta(days=1), "him"),
            ("Night video turned off by him", now - timedelta(days=1), "him"),
            ("Reward closed: Grounded Mode (Minecraft)", now - timedelta(days=1), "parent"),
            ("Grounded Mode off", now - timedelta(days=3), "parent"),
            ("Settings saved", now - timedelta(days=3), "parent"),
            ("Piper voice failed; the robot voice was used instead", now - timedelta(days=3), "system")]
    assert [lesson_app.activity_kind(m) for m, _, _ in rows] == [k for _, _, k in rows]
    with lesson_app.database() as c:
        c.execute("delete from activity")
        for message, moment, _ in reversed(rows):
            c.execute("insert into activity(message, created_at) values(?,?)", (message, moment.isoformat(timespec="seconds")))
    page = parent.get("/parent").text.split('<section class="tab" id="activity"')[1].split("</section>")[0]
    older = rows[-1][1]
    heads = re.findall(r'<h3 class="a-day-head">([^<]+)</h3>', page)
    # three days back is last year from Jan 1 to Jan 3, and then the heading names the year too
    year = f", {older.year}" if older.year != now.year else ""
    assert heads == ["Today", "Yesterday", f"{older:%a %b} {older.day}{year}"]
    assert 'data-kind="games"' in page and 'data-kind="him"' in page and ">09:15</time>" in page
    for chip in ("all", "him", "parent", "games", "switch", "claude", "screenshot"):
        assert f'data-activity-filter="{chip}"' in page, chip
    assert 'id="activity-search"' in page and "Activity history" in page
    with lesson_app.database() as c:
        c.execute("delete from activity")
    assert "No activity yet." in parent.get("/parent").text.split('id="activity"')[1].split("</section>")[0]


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
    assert parent.get("/parent").text.count("<h2>Needs practice</h2>") == 1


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
        assert [lesson_app.pass_mark(c, n, "math") for n in (1, 2, 3, 4, 5)] == [1, 2, 2, 3, 4]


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

    def fetch(url, limit, timeout=15):  # the story-picture lookup: the page as research found it, no pictures
        state["fetched"].append(url)
        if url not in state["pages"]:
            raise OSError("not found")
        return state["pages"][url]["text"].encode(), url

    state["fetched"] = []
    monkeypatch.setattr(lesson_app, "research_sources", research)
    monkeypatch.setattr(lesson_app, "call_claude_sourced", lambda *a: state["result"])
    monkeypatch.setattr(lesson_app, "fetch_limited", fetch)  # never the real site (a test may set its own)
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
    assert sourcing["fetched"] == [GUTENBERG_URL]  # its picture was looked for on the stand-in, not the real site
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
def test_missions_page_links_to_questions_and_the_sidebar_has_every_page(parent):
    html = parent.get("/parent").text
    nav = html.split('<nav class="tabs">')[1].split("</nav>")[0]
    # Questions and Review are sidebar pages now (they used to hide behind each mission's Questions button)
    for page in ("today", "school", "questions", "review", "missions", "progress", "rewards", "games", "websites",
                 "bedtime", "claude", "alerts", "kiosk", "activity"):
        assert f'href="#{page}" data-tab="{page}"' in nav, page
    for kind in lesson_app.KINDS:
        assert f'data-open-questions="{kind}"' in html
    assert 'id="questions"' in html and "← Missions" in html
    assert "Parent Control Center" in html and 'id="school"' in html
    assert '<section class="tab stack" id="review"' in html  # Review is its own page now, not a Questions view


def test_dashboard_theme_comes_from_the_cookie(parent):
    v = lesson_app.templates.env.globals["v"]
    html = parent.get("/parent").text
    assert '<html lang="en" data-theme="auto">' in html and f"/static/parent.css?v={v}" in html
    assert parent.get(f"/static/parent.css?v={v}").status_code == 200
    for value, drawn in (("dark", "dark"), ("light", "light"), ("purple", "auto"), ('"><script>', "auto")):
        parent.cookies.set("lg_theme", value)
        assert f'<html lang="en" data-theme="{drawn}">' in parent.get("/parent").text, value
    parent.cookies.delete("lg_theme")
    # the child's screens keep their own look: no dashboard stylesheet or theme there
    child = parent.get("/").text
    assert "parent.css" not in child and "data-theme" not in child


def test_dangerous_buttons_ask_first_in_a_dialog(parent):
    html = parent.get("/parent").text
    assert 'id="confirm"' in html and "confirm(" not in html and "onsubmit" not in html and "onerror" not in html
    # a delete in the question bank carries its question (the starter bank has questions to delete)
    assert 'action="/parent/questions/1/delete" method="post" data-confirm="Delete this question for good?' in html


def test_every_redirect_names_a_dashboard_page():
    """back("...") lands on /parent#<tab>; a name outside TABS would quietly drop the parent on Today."""
    import ast
    from pathlib import Path
    def tabs_of(node):  # back("games") or back("today" if ... else "questions")
        if isinstance(node, ast.IfExp):
            return tabs_of(node.body) + tabs_of(node.orelse)
        assert isinstance(node, ast.Constant) and isinstance(node.value, str), ast.unparse(node)
        return [node.value]
    tree = ast.parse(Path(lesson_app.__file__).read_text())
    names = [tab for call in ast.walk(tree) if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "back"
             for tab in tabs_of(call.args[0])]
    assert len(names) > 60 and "school" in names
    assert set(names) <= lesson_app.TABS
    # the sidebar's pages, and only those: an old page name (settings, services...) is only an alias in parent.js
    assert lesson_app.TABS == {"today", "school", "questions", "review", "missions", "progress", "rewards", "games",
                               "websites", "bedtime", "claude", "alerts", "hub", "kiosk", "activity"}
    with pytest.raises(RuntimeError):  # debug mode (the tests): a forgotten old name fails loudly
        lesson_app.back("settings")


def test_return_to_only_names_a_dashboard_page(parent):
    def go(path, **data):
        r = parent.post(path, data={"csrf_token": csrf(parent), **data})
        assert r.status_code == 303
        return r.headers["location"]
    assert go("/parent/time/add", minutes=15) == "/parent#today"
    assert go("/parent/time/add", minutes=15, return_to="rewards") == "/parent#rewards"
    for foreign in ("https://evil.example", "x", "today#x", "/parent"):
        assert go("/parent/time/add", minutes=15, return_to=foreign) == "/parent#today"
    assert go("/parent/rewards", action="override", return_to="rewards").endswith("#rewards")
    assert go("/parent/rewards", action="clear_override").endswith("#today")
    assert go("/parent/night/now", action="schedule", return_to="bedtime").endswith("#bedtime")
    assert go("/parent/goals", name="Pizza night", cost=20, return_to="rewards").endswith("#rewards")
    assert go("/parent/goals/1/delete", return_to="rewards").endswith("#rewards")
    assert go("/parent/goals/1/delete").endswith("#today")
    assert go("/parent/maintenance/end", return_to="kiosk").endswith("#kiosk")


def parent_js_map(name):
    """One of parent.js's small {old: 'new'} maps (ALIASES, STAND_INS, NAV_OF), read from the script itself."""
    from pathlib import Path
    js = (Path(lesson_app.__file__).parent / "static" / "parent.js").read_text()
    body = re.search(r"const " + name + r" = \{(.*?)\};", js, re.S).group(1)
    return dict(re.findall(r"(\w+): '(\w+)'", body))


def test_old_page_names_open_the_page_that_took_over(parent):
    """#settings, #services, #skills, #reports and #history are old links and bookmarks: each opens its new page,
    and every link on the dashboard opens a page that exists."""
    html = parent.get("/parent").text
    aliases, stand_ins, nav_of = parent_js_map("ALIASES"), parent_js_map("STAND_INS"), parent_js_map("NAV_OF")
    assert {k: aliases[k] for k in ("settings", "services", "skills", "reports", "history")} == {
        "settings": "kiosk", "services": "websites", "skills": "progress", "reports": "progress", "history": "activity"}
    assert "school" not in aliases  # School is a page of its own, not part of Questions
    assert set(aliases.values()) <= lesson_app.TABS
    sections = set(re.findall(r'<section class="tab[^"]*" id="([\w-]+)"', html))
    assert not {"settings", "services"} & sections  # their cards moved to the setup pages
    # every page a redirect may name is on the dashboard (or, until it's built, its stand-in is)
    for tab in lesson_app.TABS:
        assert tab in sections or stand_ins.get(tab) in sections, tab
    assert sections <= lesson_app.TABS | set(stand_ins.values()) | set(nav_of)
    # every #link and data-tab on the page opens a page, an old name for one, or something on a page
    ids = set(re.findall(r'\bid="([\w-]+)"', html))
    targets = set(re.findall(r'href="#([\w/-]*)"', html)) | set(re.findall(r'data-tab="([\w-]+)"', html))
    assert {"settings", "kiosk", "rewards", "bedtime", "star-goals"} & targets
    for target in targets:
        name = target.split("/")[0]
        assert name in sections or name in aliases or name in stand_ins or name in ids, target


# ---- finding things: search, the Claude dock, breadcrumbs, status strips, "Things moved" ----------------
NEVER_OFFERED = ("Restart the Pi", "Update now", "He's asking", "Draft set to review", "The natural voice failed")


def test_search_is_read_from_the_page(parent):
    """Ctrl K offers pages, cards, actions and content, all drawn on the page by the server (parent.js reads them)."""
    add_game(parent, "Portal 2", "620")
    add_site(parent, "Khan Kids", "https://www.khanacademy.org/")
    parent.post("/parent/goals", data={"csrf_token": csrf(parent), "name": "<b>Pizza</b> night", "cost": 20})
    html = parent.get("/parent").text
    assert 'id="cmdk"' in html and 'id="cmdk-input"' in html and 'role="combobox"' in html
    # cards, named after what they control, with other words people use for them
    for card in ("Night time", "Daily reward time", "Phone alerts", "Browser lock", "Gaming PC", "Class newsletter",
                 "Question bank", "Claude chat", "Updates", "Monthly spending"):
        assert f'data-cmd="{card}"' in html, card
    assert 'data-keywords="api key anthropic' in html and "bird ntfy" in html and "chromium allow list" in html
    # content: games, websites and star goals, escaped like everything else
    assert 'data-cmd="Portal 2" data-cmd-kind="Game"' in html
    assert 'data-cmd="Khan Kids" data-cmd-kind="Website" data-keywords="https://www.khanacademy.org/"' in html
    assert 'data-cmd="&lt;b&gt;Pizza&lt;/b&gt; night" data-cmd-kind="Star goal"' in html and "<b>Pizza</b>" not in html
    # the old names point at pages that exist
    assert "Old names work too: Settings, Services, Skills, Weekly report, History" in html
    # nothing the search offers names a button the page doesn't show
    offered = re.findall(r'data-(?:cmd|keywords|cmd-action)="([^"]*)"', html)
    assert offered and not [o for o in offered for bad in NEVER_OFFERED if bad.lower() in o.lower()]


def test_search_actions_press_a_real_button(parent):
    """An action presses its own submit button (requestSubmit(button)), so a route that reads the button's name
    gets it: Unlock and Grounded need action=..., +15/+30 need minutes=..."""
    html = parent.get("/parent").text
    forms = re.findall(r'<form action="([^"]+)" method="post"[^>]*>(.*?)</form>', html, re.S)
    actions = [(action, button) for action, body in forms for button in re.findall(r"<button[^>]*data-cmd-action[^>]*>", body)]
    labels = re.findall(r'data-cmd-action="([^"]+)"', html)
    assert {"Add 15 minutes today", "Add 30 minutes today", "Unlock rewards for today", "Take a screenshot of his screen",
            "Test the gaming PC connection", "Test the Claude API key", "Check for updates", "Send a test alert",
            "Start Grounded Mode", "Print the weekly report"} <= set(labels)
    assert len(actions) == len(labels) - 2  # all but Take a screenshot and Print, which aren't a form's buttons
    assert len(set(labels)) == len(labels)
    for action, button in actions:
        if action == "/parent/rewards":
            assert 'name="action"' in button, button
        if action == "/parent/time/add":
            assert 'name="minutes"' in button, button
    # a night-time action only shows when night mode is set up, like its button
    assert "Start night mode now" not in labels
    parent.post("/parent/night", data={"csrf_token": csrf(parent), "enabled": "1", "start": "20:00", "end": "07:00"})
    assert 'data-cmd-action="Start night mode now"' in parent.get("/parent").text or \
        'data-cmd-action="Turn night mode off until the morning"' in parent.get("/parent").text


def test_claude_dock_breadcrumbs_and_status_strips(parent):
    html = parent.get("/parent").text
    # one chat: the dock is empty until parent.js moves Today's chat into it
    assert html.count('id="home-claude"') == 1 and 'id="claude-dock"' in html and 'aria-controls="claude-dock"' in html
    dock = html.split('id="claude-dock"')[1].split("</aside>")[0]
    assert 'class="dock-body"></div>' in dock
    assert 'id="crumbs"' in html and 'aria-label="Breadcrumb"' in html
    # every setup page opens with a line of what's on, and each part opens the card where it's set
    sections = dict(re.findall(r'<section class="tab[^"]*" id="([\w-]+)"[^>]*>(.*?)</section>', html, re.S))
    for page in ("rewards", "games", "websites", "bedtime", "claude", "alerts", "hub", "kiosk"):
        strip = sections[page].split('<p class="status-strip">')[1].split("</p>")[0]
        for target in re.findall(r'href="#([\w-]+)"', strip):
            assert f'id="{target}"' in html, (page, target)
    assert "Safe test mode" in sections["games"] and "0 of 0 games allowed" in sections["games"]
    # cross-links to where things are set
    assert 'href="#approved-sites"' in sections["claude"] and 'id="approved-sites"' in sections["questions"]
    assert 'href="#quick-controls"' in sections["bedtime"] and 'id="quick-controls"' in sections["today"]


def test_things_moved_shows_until_it_is_closed(parent):
    html = parent.get("/parent").text
    note = html.split('id="things-moved"')[1].split("</aside>")[0]
    assert "Things moved" in note and "Settings" in note and "Review" in note and "Progress" in note
    assert not [bad for bad in NEVER_OFFERED if bad in note]
    assert set(re.findall(r'data-tab="([\w/-]+)"', note)) <= lesson_app.TABS
    parent.cookies.set("lg_moved", "1")  # parent.js sets it when "Got it" is pressed
    assert 'id="things-moved"' not in parent.get("/parent").text
    parent.cookies.delete("lg_moved")
    assert "parent.css" not in parent.get("/").text  # the child's screen never shows it


def test_old_settings_and_services_cards_moved_to_their_pages(parent):
    parent.post("/parent/goals", data={"csrf_token": csrf(parent), "name": "Pizza night", "cost": 20})
    html = parent.get("/parent").text
    def section(page):
        return html.split(f'id="{page}"', 1)[1].split("</section>", 1)[0]
    homes = {
        "rewards": ['action="/parent/settings"', 'name="reward_minutes"', 'action="/parent/time-bank"',
                    'data-anchor="goals"', 'action="/parent/goals"', "Nintendo Switch", 'action="/parent/switch/login/start"'],
        "websites": ['/parent/services/youtube/toggle', 'name="youtube_url"', 'action="/parent/websites"',
                     'action="/parent/browser-lock"'],
        "games": ['/parent/services/games/toggle'],
        "bedtime": ['action="/parent/night"', 'action="/parent/routine/morning"', 'action="/parent/routine/evening"'],
        "claude": ['action="/parent/claude"', 'action="/parent/claude/test"', 'name="claude_monthly_cap"'],
        "alerts": ['action="/parent/alerts"', 'action="/parent/alerts/test"'],
        "kiosk": ['name="child_name"', 'action="/parent/screen-sleep"', 'action="/parent/voice"', 'id="voice-sample"',
                  "<h2>Updates</h2>", 'action="/parent/update/check"'],
        "missions": ['name="round_size"', 'name="round_pass"', 'name="typing_accuracy"', 'name="typing_strict"',
                     'action="/parent/word-of-day"'],
    }
    for page, parts in homes.items():
        for part in parts:
            assert part in section(page), (page, part)
    # star goals are managed on Rewards & time now; Today only answers a goal he asks for
    assert "/parent/goals/1/delete" in section("rewards") and "Pizza night" in section("rewards")
    assert 'action="/parent/goals"' not in section("today") and "/parent/goals/1/delete" not in section("today")


def general_settings():
    with lesson_app.database() as c:
        return {key: lesson_app.get_setting(c, key, default) for key, default in lesson_app.GENERAL_SETTINGS.items()}


def test_a_settings_card_saves_only_its_own_settings(parent):
    def save(**data):
        return parent.post("/parent/settings", data={"csrf_token": csrf(parent), **data})
    full = save(child_name="Sam", typing_accuracy=80, round_size=6, round_pass=5, typing_strict="1",
                reward_minutes=60, claude_monthly_cap=12, youtube_url="https://example.org/yt")
    assert full.status_code == 303 and full.headers["location"] == "/parent#kiosk"
    before = general_settings()
    assert before == {"child_name": "Sam", "typing_accuracy": "80", "round_size": "6", "round_pass": "5",
                      "typing_strict": "1", "reward_minutes": "60", "claude_monthly_cap": "12.00",
                      "youtube_url": "https://example.org/yt"}
    # each card posts only its own fields: everything else keeps its value (no quiet reset to 45 min or no cap)
    r = save(fields="reward_minutes", reward_minutes=90, return_to="rewards")
    assert r.status_code == 303 and r.headers["location"] == "/parent#rewards"
    assert general_settings() == {**before, "reward_minutes": "90"}
    assert save(fields="claude_monthly_cap", claude_monthly_cap=5, return_to="claude").headers["location"] == "/parent#claude"
    assert save(fields="youtube_url", youtube_url="", return_to="websites").headers["location"] == "/parent#websites"
    assert save(fields="child_name", child_name="Max", return_to="kiosk").headers["location"] == "/parent#kiosk"
    after = {**before, "reward_minutes": "90", "claude_monthly_cap": "5.00", "youtube_url": "", "child_name": "Max"}
    assert general_settings() == after
    # the missions rules card: an unticked box means strict typing goes off, and only then
    save(fields="round_size,round_pass,typing_accuracy,typing_strict", round_size=8, round_pass=6, typing_accuracy=70,
         return_to="missions")
    after.update(round_size="8", round_pass="6", typing_accuracy="70", typing_strict="0")
    assert general_settings() == after
    save(fields="reward_minutes", reward_minutes=30, typing_strict="1")  # not one of its fields: ignored
    after["reward_minutes"] = "30"
    assert general_settings() == after
    # mistakes change nothing: a pass mark above the saved round size, a missing box, an unknown name, bad values
    for bad in ({"fields": "round_pass", "round_pass": 9}, {"fields": "reward_minutes"}, {"fields": "bogus"},
                {"fields": "reward_minutes,secret", "reward_minutes": 10}, {"fields": "child_name", "child_name": " "},
                {"fields": "reward_minutes", "reward_minutes": 601}, {"fields": "youtube_url", "youtube_url": "ftp://x"},
                {"child_name": "Sam"}):  # the old whole form still needs the typing accuracy
        assert save(**bad).status_code in (400, 422), bad
    assert general_settings() == after
    assert save(fields="round_pass", round_pass=8).status_code == 303  # equal to the saved round size is fine
    # a foreign return_to falls back to Kiosk & Pi
    assert save(fields="reward_minutes", reward_minutes=30, return_to="https://evil.example").headers["location"] \
        == "/parent#kiosk"


def test_every_settings_card_on_the_page_keeps_the_rest(parent):
    """Post each /parent/settings form exactly as the page draws it: nothing anywhere changes."""
    from html.parser import HTMLParser
    parent.post("/parent/settings", data={"csrf_token": csrf(parent), "child_name": "Sam", "typing_accuracy": 85,
                                          "round_size": 7, "round_pass": 5, "typing_strict": "1", "reward_minutes": 75,
                                          "claude_monthly_cap": 9, "youtube_url": "https://example.org/kids"})
    before = general_settings()

    class Forms(HTMLParser):
        def __init__(self):
            super().__init__()
            self.forms, self.form = [], None
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form" and a.get("action") == "/parent/settings":
                self.form = {}
            elif self.form is not None and tag == "input" and a.get("name"):
                if a.get("type") == "checkbox" and "checked" not in a:
                    return
                self.form[a["name"]] = a.get("value") or ""
        def handle_endtag(self, tag):
            if tag == "form" and self.form is not None:
                self.forms.append(self.form)
                self.form = None
    page = Forms()
    page.feed(parent.get("/parent").text)
    assert len(page.forms) == 5  # rules for all missions, daily reward time, YouTube, spending cap, his name
    assert sorted(f["return_to"] for f in page.forms) == ["claude", "kiosk", "missions", "rewards", "websites"]
    for form in page.forms:
        assert form.get("fields"), form  # every card saves only its own fields
        for name in form["fields"].split(","):
            assert name == "typing_strict" or name in form, (name, form)
        r = parent.post("/parent/settings", data=form)
        assert r.status_code == 303 and r.headers["location"] == f"/parent#{form['return_to']}"
        assert general_settings() == before, form["return_to"]


def test_dashboard_carries_the_csrf_token_on_body(parent):
    html = parent.get("/parent").text
    token = csrf(parent)
    assert f'data-csrf="{token}">' in html.split("<body", 1)[1].split("\n", 1)[0]
    assert 'id="questions"' in html and f'data-csrf="{token}"' in html.split('id="questions"', 1)[1][:400]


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
                 "/parent/gaming-pc/new-token", "/parent/gaming-pc/exit-return/toggle"):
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


def test_press_start_playing_uses_a_real_enter_key(monkeypatch):
    monkeypatch.setattr(lesson_app, "steamlink_running", lambda: True)
    calls = []
    monkeypatch.setattr(lesson_app.virtual_keyboard, "press_enter", lambda: calls.append("Enter") or "")
    assert lesson_app.press_start_playing(0) is True and calls == ["Enter"]
    monkeypatch.setattr(lesson_app, "steamlink_running", lambda: False)  # closed before the delay ended
    assert lesson_app.press_start_playing(0) is False and calls == ["Enter"]


def test_virtual_keyboard_presses_enter_through_uinput(monkeypatch):
    """A real keyboard (Linux uinput) with Enter = key code 28, pressed and released, then removed. Nothing here
    touches this computer's /dev/uinput: the system calls are recorded instead."""
    import struct
    from scripts import virtual_keyboard as vk
    calls = []
    monkeypatch.setattr(vk.os, "open", lambda path, flags: calls.append(("open", path)) or 99)
    monkeypatch.setattr(vk.os, "write", lambda fd, data: calls.append(("write", data)) or len(data))
    monkeypatch.setattr(vk.os, "close", lambda fd: calls.append(("close", fd)))
    monkeypatch.setattr(vk.fcntl, "ioctl", lambda fd, request, arg=0: calls.append(("ioctl", request, arg)))
    monkeypatch.setattr(vk.time, "sleep", lambda seconds: None)
    assert vk.press_enter() == ""
    assert calls[0] == ("open", "/dev/uinput") and calls[-1] == ("close", 99)
    ioctls = [c[1:] for c in calls if c[0] == "ioctl"]
    assert ioctls[0] == (vk.UI_SET_EVBIT, vk.EV_KEY) and (vk.UI_SET_KEYBIT, 28) in ioctls
    assert ioctls.index((vk.UI_DEV_CREATE, 0)) < len(ioctls) - 1 and ioctls[-1] == (vk.UI_DEV_DESTROY, 0)
    writes = [c[1] for c in calls if c[0] == "write"]
    assert len(writes[0]) == struct.calcsize("80s4HI256i") and writes[0].startswith(b"Lesson Gate")
    keys = [struct.unpack("llHHi", w)[2:] for w in writes[1:]]
    assert keys == [(1, 28, 1), (0, 0, 0), (1, 28, 0), (0, 0, 0)]  # Enter down, report, Enter up, report

    def denied(path, flags):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(vk.os, "open", denied)
    assert "allow_virtual_keyboard.sh" in vk.press_enter()


def load_guard(name, tmp_path):
    """A fresh copy of scripts/reward_guard.py whose log and process-group file live in tmp_path."""
    import importlib.util as iu
    spec = iu.spec_from_file_location(name, "scripts/reward_guard.py")
    guard = iu.module_from_spec(spec)
    spec.loader.exec_module(guard)
    guard.STEAMLINK_LOG = tmp_path / "steamlink.log"
    guard.GROUP_FILE = tmp_path / "steamlink.pgid"
    guard.STEAMLINK_COMMAND, guard.STEAMLINK = ["steamlink"], "steamlink"  # not this checkout's .env
    guard.URL = "http://127.0.0.1:9"  # never a Lesson Gate running on this computer
    return guard


def test_guard_falls_back_to_the_command_line_without_proc(tmp_path):
    guard = load_guard("guard", tmp_path)
    guard.PROC = False
    seen = []
    guard.subprocess = NS(run=lambda cmd, **k: seen.append(cmd) or NS(returncode=0), DEVNULL=None)
    assert guard.steamlink_running() and seen[-1] == ["pgrep", "-f", "-i", "--", "steamlink"]
    guard.say = lambda text: None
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
    assert q["qtype"] == "set_clock" and set(q) == {"id", "qtype", "prompt", "can_speak", "strict", "has_image"}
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
    guard = load_guard("guard2", tmp_path)
    started, pressed = [], []
    monkeypatch.setattr(guard, "processes", lambda: [])  # never look at this computer's real programs
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: bool(started))
    guard.subprocess = NS(STDOUT=-2, Popen=lambda cmd, **k: started.append(
        (cmd, k["stdout"].name, k["start_new_session"])) or NS(pid=4321, poll=lambda: None))
    monkeypatch.setattr(guard, "press_start_playing",
                        lambda delay, sizes=None, launch=None: pressed.append((delay, launch)))
    guard.threading = NS(Thread=lambda target, args, daemon: NS(start=lambda: target(*args)))
    guard.launch_steamlink({"launch": True, "autostart": True, "delay": 6})
    assert started == [(guard.STEAMLINK_COMMAND, str(tmp_path / "steamlink.log"), True)]
    assert pressed == [(6.0, 1)]  # the press belongs to this start of Steam Link
    assert (tmp_path / "steamlink.pgid").read_text() == "4321"  # a restarted guard can still close it
    guard.launch_steamlink({"launch": True})  # already running: not started twice
    assert len(started) == 1
    assert "Steam Link is already open" in (tmp_path / "steamlink.log").read_text()


# ---- back to Lesson Gate when the game ends on the PC ---------------------------
import os  # noqa: E402
import subprocess  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import time  # noqa: E402


def pc_status(running=False, updating=False, sure=True, other=False, launch="", stream=None, started=False,
              steam=None):
    return {"running": running, "updating": updating, "sure_not_started": sure, "other_game": other,
            "launch": launch, "stream": stream, "started": started, "steam_running": steam}


def start_a_game(parent, clock):
    add_game(parent)
    complete_all(parent)
    beat(parent, clock)  # the guard is running
    assert parent.post("/play/1").status_code == 200


def game_check(client):
    return client.get("/kiosk/game-check").json()


def test_play_remembers_the_game_and_waits_for_steam_link(parent, clock, monkeypatch):
    monkeypatch.setenv("ALLOW_STEAM_LAUNCH", "true")
    sent = []
    monkeypatch.setattr(lesson_app, "call_gaming_pc", lambda path, body, timeout: sent.append((path, body)) or {})
    start_a_game(parent, clock)
    assert sent == [("/launch", {"app_id": "440", "after_stream": True})]  # the helper starts it after the stream
    with lesson_app.database() as c:
        session = lesson_app.open_session(c)
    assert session["app_id"] == "440" and session["game_asked"] == clock.t


def test_steam_link_closes_when_the_game_ends(parent, clock, steam, monkeypatch):
    status = pc_status(running=True, launch="started the game")
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: status)
    start_a_game(parent, clock)
    reply = game_check(parent)
    assert reply["action"] == "none" and reply["note"] == "the game is running (started the game)"
    status["running"] = False
    for _ in range(2):
        clock.t += 5
        assert game_check(parent)["game"] == "closing"  # it must stay closed for 10 seconds, 3 checks in a row
    clock.t += 5
    reply = game_check(parent)
    assert reply["action"] == "close" and reply["service"] == "games" and reply["say"] == ""
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"  # kiosk.sh reopens the reward chooser
    assert game_check(parent) == {"action": "none"}
    assert "Game closed on the PC" in parent.get("/parent").text


def test_a_short_gap_does_not_close_the_game(parent, clock, steam, monkeypatch):
    status = pc_status(running=True)
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: status)
    start_a_game(parent, clock)
    game_check(parent)
    for running, expected in ((False, "closing"), (True, "running"), (False, "closing"), (False, "closing")):
        status["running"] = running
        clock.t += 4
        assert game_check(parent)["game"] == expected
    clock.t += 6  # 10 seconds and 3 checks since it last went missing
    assert game_check(parent)["action"] == "close"


def test_only_checks_in_a_row_close_the_game(parent, clock, steam, monkeypatch):
    replies = [pc_status(running=True), pc_status(), None, pc_status(), pc_status(), pc_status()]
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: replies.pop(0))
    start_a_game(parent, clock)
    games = []
    for _ in range(6):
        clock.t += 5
        games.append(game_check(parent)["game"])
    assert games == ["running", "closing", "unknown", "closing", "closing", "closed"]  # the unknown reply restarts


def test_a_game_that_never_starts_returns_to_lesson_gate(parent, clock, steam, monkeypatch):
    status = pc_status(launch="started the game")
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: status)
    start_a_game(parent, clock)
    clock.t += 200
    assert game_check(parent)["game"] == "starting"
    status["updating"] = True
    clock.t += 100
    assert game_check(parent)["game"] == "updating"  # Steam is updating it: the wait starts again
    status["updating"] = False
    clock.t += 200
    assert game_check(parent)["game"] == "starting"
    clock.t += lesson_app.GAME_START_TIMEOUT - 200
    reply = game_check(parent)
    assert reply["action"] == "close" and reply["say"].startswith("The game didn't start")
    assert parent.get("/kiosk/mode").json()["mode"] == "kiosk"
    assert "the PC said: started the game" in parent.get("/parent").text


def test_a_long_update_does_not_keep_him_waiting(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: pc_status(updating=True))
    start_a_game(parent, clock)
    clock.t += lesson_app.GAME_UPDATE_LIMIT - 60
    assert game_check(parent)["game"] == "updating"
    clock.t += 60
    reply = game_check(parent)
    assert reply["action"] == "close" and reply["say"].startswith("The game is still updating")


def test_another_open_game_is_explained(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: pc_status(other=True))
    start_a_game(parent, clock)
    clock.t += lesson_app.GAME_START_TIMEOUT
    assert game_check(parent)["say"].startswith("Another game is still open on the gaming PC")


def test_an_unsure_or_silent_helper_never_closes_the_game(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: pc_status(sure=False))
    start_a_game(parent, clock)
    clock.t += 3600
    assert game_check(parent) == {"action": "none", "game": "starting", "note": "waiting for the game to start",
                                  "stream": None}
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: None)
    assert game_check(parent)["game"] == "unknown"
    assert parent.get("/kiosk/mode").json()["mode"] == "game"


def test_game_exit_return_can_be_switched_off(parent, clock, steam, monkeypatch):
    asked = []
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: asked.append(app_id) or pc_status())
    start_a_game(parent, clock)
    toggle(parent, "/parent/gaming-pc/exit-return/toggle")
    assert "Off (he closes Steam Link himself)" in parent.get("/parent").text
    clock.t += 3600
    assert game_check(parent) == {"action": "none"} and asked == []
    toggle(parent, "/parent/gaming-pc/exit-return/toggle")
    assert game_check(parent)["action"] == "close" and asked == ["440"]


def test_steam_link_never_stays_open_without_a_game(parent, clock, steam, monkeypatch):
    status = pc_status(running=True)
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: status)
    start_a_game(parent, clock)
    assert "close_steamlink" not in beat(parent, clock, steam=True)  # his game is open
    game_check(parent)
    status["running"] = False
    for _ in range(3):
        clock.t += 5
        reply = game_check(parent)
    assert reply["action"] == "close"
    assert beat(parent, clock, seconds=5, steam=True).get("close_steamlink") is True  # the guard missed it
    assert "close_steamlink" not in beat(parent, clock, seconds=5, steam=False)  # gone now
    clock.t += 3600
    assert beat(parent, clock, steam=True).get("close_steamlink") is True  # any time, outside maintenance
    parent.post("/parent/maintenance", data={"csrf_token": csrf(parent), "minutes": 15})
    assert "close_steamlink" not in beat(parent, clock, steam=True)  # a parent may use it on the desktop


def test_time_up_also_retries_closing_steam_link(parent, clock, steam, monkeypatch):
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
    assert reply["action"] == "stop"
    assert beat(parent, clock, steam=True).get("close_steamlink") is True


def test_a_game_quit_before_it_started_is_cancelled_on_the_pc(parent, clock, steam, monkeypatch):
    cancelled = []
    monkeypatch.setattr(lesson_app, "cancel_launch_on_pc", cancelled.append)
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: pc_status())
    start_a_game(parent, clock)
    beat(parent, clock, steam=True)
    clock.t += lesson_app.STEAM_START_GRACE
    assert beat(parent, clock, steam=False)["active"] is False  # he quit Steam Link while it was connecting
    for _ in range(40):
        if cancelled:
            break
        time.sleep(0.05)
    assert cancelled == ["440"]  # so the PC doesn't start the game a minute later with nobody watching


def test_every_end_of_a_game_session_tells_the_pc(parent, clock, steam, monkeypatch):
    """However a game session ends, the PC's helper stops waiting to start that game and stops putting it in
    front of Big Picture (a game that runs is left alone). Not when he picks another game: that game's start
    has already replaced the PC's job, and for the same game a cancel would stop it."""
    cancelled = []
    monkeypatch.setattr(lesson_app, "cancel_launch_on_pc", cancelled.append)
    monkeypatch.setattr(lesson_app, "pause_game_on_pc", lambda key: None)
    status = pc_status(running=True)
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: status)

    def cancels(expected):
        for _ in range(40):
            if len(cancelled) >= len(expected):
                break
            time.sleep(0.05)
        time.sleep(0.1)  # nothing more arrives
        assert cancelled == expected
        cancelled.clear()

    start_a_game(parent, clock)  # game 1, App ID 440
    add_game(parent, "Other Game", "570")
    add_site(parent)
    assert game_check(parent)["game"] == "running"
    assert parent.post("/play/2").status_code == 200  # another game: its own start replaces the PC's job
    cancels([])
    assert parent.get("/youtube-kids").status_code == 302
    cancels(["570"])
    for leave in (lambda: parent.get("/site/1"),
                  lambda: parent.post("/parent/maintenance", data={"csrf_token": csrf(parent), "minutes": 15})):
        assert parent.post("/play/1").status_code == 200
        assert leave().status_code in (302, 303)
        cancels(["440"])
        parent.post("/parent/maintenance/end", data={"csrf_token": csrf(parent)})
    assert parent.post("/play/1").status_code == 200
    with lesson_app.database() as c:  # maintenance mode started while the game was open
        lesson_app.set_setting(c, "maintenance_until", str(clock.t + 600))
    reply = beat(parent, clock, steam=True)
    assert reply["action"] == "maintenance" and "close_steamlink" not in reply
    cancels(["440"])
    with lesson_app.database() as c:
        lesson_app.set_setting(c, "maintenance_until", "0")
    assert parent.post("/play/1").status_code == 200
    game_check(parent)
    status["running"] = False
    for _ in range(3):
        clock.t += 5
        reply = game_check(parent)
    assert reply["action"] == "close"  # the game ended on the PC
    cancels(["440"])
    status["running"] = True
    assert parent.post("/play/1").status_code == 200
    assert game_check(parent)["game"] == "running"
    beat(parent, clock, steam=True)
    clock.t += lesson_app.STEAM_START_GRACE
    assert beat(parent, clock, steam=False)["active"] is False  # he quit Steam Link while the game ran
    cancels(["440"])
    assert parent.post("/play/1").status_code == 200
    assert game_check(parent)["game"] == "running"
    set_minutes(parent, 1)
    for _ in range(8):
        if beat(parent, clock, steam=True)["action"] == "stop":
            break
    cancels(["440"])  # time is up, though the game was running


def test_tests_never_reach_a_real_gaming_pc(data_dir):
    assert lesson_app.gaming_pc() == {"url": "", "token": "", "enabled": False}  # whatever this checkout's .env says


def test_app_ids_are_kept_without_leading_zeros(parent):
    add_game(parent, "Team Fortress 2", "0440")
    with lesson_app.database() as c:
        assert c.execute("select app_id from games").fetchone()[0] == "440"  # as Steam writes it


def test_a_game_that_closes_right_away_returns_to_lesson_gate(parent, clock, steam, monkeypatch):
    status = pc_status(started=True)  # Steam started it, and it was gone again before the first check
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: status)
    start_a_game(parent, clock)
    games = []
    for _ in range(3):
        clock.t += 5
        games.append(game_check(parent)["game"])
    assert games == ["closing", "closing", "closed"]


def test_an_update_wins_over_a_started_updater(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: pc_status(started=True, updating=True))
    start_a_game(parent, clock)
    for _ in range(5):
        clock.t += 5
        assert game_check(parent)["game"] == "updating"


def test_steam_not_running_is_explained(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "game_status_on_pc", lambda app_id: pc_status(steam=False))
    start_a_game(parent, clock)
    clock.t += lesson_app.GAME_START_TIMEOUT
    assert game_check(parent)["say"] == "Steam isn't running on the gaming PC. Ask a parent for help."


def test_dashboard_asks_for_a_restart_while_an_old_guard_runs(parent, clock):
    parent.post("/kiosk/heartbeat", json={"steamlink_running": False})  # a guard from before this update
    assert "Restart the Pi (sudo reboot) to finish the update" in parent.get("/parent").text
    parent.post("/kiosk/heartbeat", json={"steamlink_running": False, "guard": lesson_app.GUARD_VERSION})
    assert "Restart the Pi" not in parent.get("/parent").text
    parent.post("/kiosk/heartbeat", json={"steamlink_running": False, "guard": "x"})  # odd values: treated as old
    assert "Restart the Pi (sudo reboot)" in parent.get("/parent").text


def test_update_restarts_the_guard_and_the_versions_match(tmp_path):
    script = open("update.sh").read()
    assert script.index("sudo systemctl restart lesson-gate\n  stop_guard\n") > script.index("stop_guard() {")
    assert load_guard("guard_v", tmp_path).VERSION == lesson_app.GUARD_VERSION


@pytest.mark.skipif(not (os.path.isdir("/proc/self") and shutil.which("pgrep") and shutil.which("realpath")),
                    reason="needs Linux /proc, pgrep and realpath")
def test_update_stops_only_the_guard(tmp_path):
    """update.sh stops the guard the way kiosk.sh runs it (python3 <path>/reward_guard.py), also through a
    symlinked path, but never another program that has the file open, nor another checkout's guard.
    Only processes this test started can match (their files are in tmp_path)."""
    import subprocess
    real, other = tmp_path / "real" / "scripts", tmp_path / "other" / "scripts"
    for folder in (real, other):
        folder.mkdir(parents=True)
        (folder / "reward_guard.py").write_text("import time\nwhile True:\n    time.sleep(1)\n")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    started = {
        "guard via a symlink": ["python3", str(tmp_path / "link/scripts/reward_guard.py")],
        "guard, relative path": ["python3", "reward_guard.py"],
        "pager on the file": ["tail", "-f", str(real / "reward_guard.py")],
        "another checkout": ["python3", str(other / "reward_guard.py")],
    }
    procs = {name: subprocess.Popen(argv, cwd=real, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for name, argv in started.items()}
    try:
        time.sleep(0.5)
        result = subprocess.run(
            ["bash", "-c", 'set -euo pipefail; source <(sed -n "/^stop_guard()/,/^}/p" update.sh); '
                           'APP_DIR="$1"; stop_guard', "bash", str(tmp_path / "real")],
            capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        for p in procs.values():
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                pass
        stopped = {name for name, p in procs.items() if p.poll() is not None}
        assert stopped == {"guard via a symlink", "guard, relative path"}
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.kill()
                p.wait(5)


def test_game_checks_only_from_the_pi(client):
    assert client.get("/kiosk/game-check").status_code == 403


def test_game_status_reads_the_helper_reply(monkeypatch):
    import http.client
    import urllib.error
    replies = []

    def fake(path, body, timeout):
        assert path == "/status" and body == {"app_id": "440"} and timeout <= 5
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(lesson_app, "call_gaming_pc", fake)
    replies.append({"known": True, "running": True, "version": 3, "not_started": False, "launch": "started the game"})
    assert lesson_app.game_status_on_pc("440") == {"running": True, "updating": False, "sure_not_started": False,
                                                   "started": False, "steam_running": None, "other_game": False,
                                                   "stream": None, "launch": "started the game"}
    replies.append({"known": True, "version": 3, "not_started": True, "running_app_id": "440"})
    assert lesson_app.game_status_on_pc("440")["sure_not_started"] is False  # Steam says this game runs
    replies.append({"known": True, "version": 3, "started": True, "steam_running": False})
    assert lesson_app.game_status_on_pc("440")["started"] is True
    replies.append({"known": True, "version": 3, "steam_running": False})
    assert lesson_app.game_status_on_pc("440")["steam_running"] is False
    replies.append({"known": True, "version": 3, "stream": True})
    assert lesson_app.game_status_on_pc("440")["stream"] is True
    replies.append({"known": True, "version": 3, "log_ok": True, "not_started": True})
    assert lesson_app.game_status_on_pc("440")["sure_not_started"] is True
    replies.append({"known": True, "running": False, "updating": True, "log_ok": True, "not_started": True})
    assert lesson_app.game_status_on_pc("440")["sure_not_started"] is False  # helper 2 can't be sure
    replies.append({"known": True, "version": float("inf"), "running": True})  # odd JSON: treated as helper 2
    assert lesson_app.game_status_on_pc("440")["running"] is True
    for reply in ({"known": False}, ["odd"], urllib.error.URLError("down"),
                  urllib.error.HTTPError("u", 404, "no", {}, None), ValueError("no address")):
        replies.append(reply)
        assert lesson_app.game_status_on_pc("440") is None


def test_a_cut_off_reply_from_the_pc_counts_as_no_answer(monkeypatch):
    import http.client
    import urllib.error
    monkeypatch.setattr(lesson_app, "gaming_pc", lambda: {"url": "http://10.0.0.9:8765", "token": "t" * 20})

    def cut_off(request, timeout):
        raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr(lesson_app.urllib.request, "urlopen", cut_off)
    with pytest.raises(urllib.error.URLError):
        lesson_app.call_gaming_pc("/status", {"app_id": "440"}, 4)
    assert lesson_app.game_status_on_pc("440") is None


def test_connection_test_names_the_helper_version(parent, monkeypatch):
    reply = {"message": "ok", "computer": "GAMER", "version": 2}
    monkeypatch.setattr(lesson_app, "call_gaming_pc", lambda path, body, timeout: reply)
    toggle(parent, "/parent/gaming-pc/test")
    page = parent.get("/parent").text
    assert "Connected to the gaming PC (GAMER), helper version 2." in page and "That helper is older" in page
    reply["version"] = 3
    toggle(parent, "/parent/gaming-pc/test")
    page = parent.get("/parent").text
    assert "helper version 3." in page and "That helper is older" not in page
    reply["version"] = float("inf")
    toggle(parent, "/parent/gaming-pc/test")
    assert "helper version 1." in parent.get("/parent").text


# ---- the gaming-PC helper (version 3) ---------------------------------------------
GAMEPROCESS_LOG = r'''[2026-10-04 22:25:16] AppID 1422450 no longer tracking PID 56128, exit code 0
[2026-10-04 22:27:59] AppID 1422450 adding PID 52896 as a tracked process "V:\Deadlock\game\bin\win64\deadlock.exe -steam"
[2026-10-04 22:28:05] AppID 1422450 adding PID 33048 as a tracked process "C:\WINDOWS\nvngx_update.exe -api update"
[2026-10-04 22:28:40] AppID 1422450 adding PID 33148 as a tracked process "C:\Steam\steamerrorreporter64.exe -pid=52896"
[2026-03-14 09:14:21] AppID 440 adding PID 31400 as a tracked process ""C:\Steam\steamapps\common\Team Fortress 2\hl2.exe" -NoCrashReports"
[2026-03-14 09:20:00] Game 570 going away; no longer tracking PID 999
'''.replace("\n", "\r\n")


def test_helper_reads_steams_process_log():
    helper = load_helper("x" * 20)
    seen, pids, ok = helper.tracked_pids(GAMEPROCESS_LOG, "440")
    assert seen and ok and pids == {31400: r'C:\Steam\steamapps\common\Team Fortress 2\hl2.exe" -NoCrashReports'}
    assert helper.program_name(pids[31400]) == "hl2.exe"  # a game flag like -NoCrashReports isn't a crash helper
    seen, pids, ok = helper.tracked_pids(GAMEPROCESS_LOG, "1422450")
    assert set(pids) == {52896, 33048, 33148}
    assert [helper.program_name(c) for c in pids.values()] == ["deadlock.exe", "nvngx_update.exe",
                                                                "steamerrorreporter64.exe"]
    ended = GAMEPROCESS_LOG + "[2026-10-04 22:28:41] AppID 1422450 no longer tracking PID 52896, exit code 0\n"
    assert set(helper.tracked_pids(ended, "1422450")[1]) == {33048, 33148}  # crash/update helpers are filtered later
    assert helper.tracked_pids(GAMEPROCESS_LOG, "570")[:2] == (True, {})
    assert helper.tracked_pids("no such lines", "440") == (False, {}, False)
    bare = "[t] AppID 730 adding PID 4242 as a tracked process\n"  # some Steam builds leave the command out
    assert helper.tracked_pids(bare, "730") == (True, {4242: ""}, True)
    content = ("[t] AppID 264160 state changed : Update Required,Update Running,Update Started,\n"
               "[t] AppID 264160 state changed : Fully Installed,App Running,\n")
    assert helper.content_state(content, "264160") == "running"
    assert helper.content_state(content.splitlines()[0], "264160") == "updating"
    assert helper.content_state(content, "440") == "stopped"


def test_helper_reads_one_continuous_piece_of_a_log(tmp_path):
    helper = load_helper("x" * 20)
    (tmp_path / "gameprocess_log.previous.txt").write_text("OLD\n")
    (tmp_path / "gameprocess_log.txt").write_text("new\n")
    assert helper.read_log(tmp_path, "gameprocess_log") == "OLD\n\nnew\n\n"
    (tmp_path / "gameprocess_log.txt").write_text("x" * 100 + "end\n")
    assert "OLD" not in helper.read_log(tmp_path, "gameprocess_log", tail=50)  # long enough on its own


def test_helper_follows_the_streaming_log(tmp_path):
    helper = load_helper("x" * 20)
    log = tmp_path / "streaming_log.txt"
    log.write_text("an old stream: Streaming started to tv at 1.2.3.4:5, audio channels = 2\n")
    tail = helper.LogTail(log)
    assert tail.new_text() == ""  # only what comes after the request counts
    with open(log, "a") as f:
        f.write("[x] Streaming started to raspberrypi at 10.0.0.5:27031, audio chan")
    assert tail.new_text() == ""  # a half-written line waits for the rest
    with open(log, "a") as f:
        f.write("nels = 2, MTU = 1400\n")
    assert helper.STREAM_START_RE.search(tail.new_text())
    with open(log, "a") as f:
        f.write("last line before the move\n")
    log.rename(tmp_path / "streaming_log.previous.txt")  # Steam moves a log aside at about 1 MB
    log.write_text("first line after the move\n")
    assert tail.new_text() == "last line before the move\nfirst line after the move\n"


def fake_windows_helper(helper, monkeypatch, tmp_path):
    """Pretend the helper runs on Windows: Steam's logs in tmp_path, no real windows or registry."""
    (tmp_path / "logs").mkdir(exist_ok=True)
    monkeypatch.setattr(helper, "WINDOWS", True)
    monkeypatch.setattr(helper, "LOG_PATH", tmp_path / "helper.log")
    monkeypatch.setattr(helper, "steam_logs", lambda: tmp_path / "logs")
    monkeypatch.setattr(helper, "big_picture_open", lambda: False)
    monkeypatch.setattr(helper, "foreground", lambda: (None, 0))
    monkeypatch.setattr(helper, "steam_alive", lambda: True)
    monkeypatch.setattr(helper, "SETTLE", 0)
    monkeypatch.setattr(helper, "BIG_PICTURE_WAIT", 0.2)
    monkeypatch.setattr(helper, "STREAM_WAIT", 10)
    monkeypatch.setattr(helper, "JOB_LIFETIME", 1)
    return tmp_path / "logs"


def test_helper_starts_the_game_once_steam_link_connects(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    logs = fake_windows_helper(helper, monkeypatch, tmp_path)
    (logs / "streaming_log.txt").write_text("old\n")
    started = []
    monkeypatch.setattr(helper, "start_game", started.append)
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: [])
    monkeypatch.setattr(helper.Launch, "watch", lambda self: None)
    job = helper.start_launch("440", after_stream=True)
    try:
        assert job.listening.wait(5)
        time.sleep(0.6)
        assert started == [] and job.state == "waiting for Steam Link to connect"
        assert helper.start_launch("440", after_stream=True) is job  # a double click doesn't restart the wait
        with open(logs / "streaming_log.txt", "a") as f:
            f.write("[t] Streaming started to raspberrypi at 10.0.0.5:27031, audio channels = 2, MTU = 1400\n")
        job.join(5)
        assert started == ["440"] and job.stream is True and job.state == "started the game"
        assert "Steam Link connected" in (tmp_path / "helper.log").read_text()
    finally:
        job.cancelled.set()


def test_helper_starts_the_game_at_once_when_steam_is_not_running(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    fake_windows_helper(helper, monkeypatch, tmp_path)
    started = []
    monkeypatch.setattr(helper, "start_game", started.append)
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: [])
    monkeypatch.setattr(helper.Launch, "watch", lambda self: None)
    monkeypatch.setattr(helper, "steam_alive", lambda: None)  # Steam Link can't connect before Steam runs
    job = helper.start_launch("440", after_stream=True)
    job.join(5)
    assert started == ["440"] and "Steam isn't running yet" in (tmp_path / "helper.log").read_text()


def test_helper_starts_the_game_anyway_without_a_stream(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    fake_windows_helper(helper, monkeypatch, tmp_path)
    started = []
    monkeypatch.setattr(helper, "start_game", started.append)
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: [])
    monkeypatch.setattr(helper.Launch, "watch", lambda self: None)
    monkeypatch.setattr(helper, "STREAM_WAIT", 0.6)
    old = helper.start_launch("570", after_stream=True)
    job = helper.start_launch("440", after_stream=True)  # the child picked another game: the first is dropped
    job.join(5)
    old.join(5)
    assert started == ["440"] and job.state == "started the game without seeing Steam Link connect"
    assert "no stream seen within" in (tmp_path / "helper.log").read_text()


def test_helper_cancel_stops_a_game_waiting_for_steam_link(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    fake_windows_helper(helper, monkeypatch, tmp_path)
    started = []
    monkeypatch.setattr(helper, "start_game", started.append)
    job = helper.start_launch("440", after_stream=True)
    assert job.listening.wait(5)
    assert helper.cancel_launch("570") is False  # another game: nothing to cancel
    assert helper.cancel_launch("440") is True
    job.join(5)
    assert started == [] and not job.is_alive()
    assert "cancelled by the Pi before it started" in (tmp_path / "helper.log").read_text()


def test_helper_brings_a_running_game_forward_instead_of_starting_it(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    fake_windows_helper(helper, monkeypatch, tmp_path)
    started, raised = [], []
    monkeypatch.setattr(helper, "start_game", started.append)
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: [31400])
    monkeypatch.setattr(helper, "game_window", lambda pids: 77)
    monkeypatch.setattr(helper, "bring_to_front", lambda hwnd: raised.append(hwnd) or True)
    monkeypatch.setattr(helper.Launch, "watch", lambda self: None)
    monkeypatch.setattr(helper, "foreground", lambda: (5, 10))  # Big Picture in front
    job = helper.start_launch("440", after_stream=False)
    job.join(5)
    assert started == [] and raised == [77] and job.state == "the game was already running; put it in front"
    monkeypatch.setattr(helper, "foreground", lambda: (6, 31400))  # already in front: no key press at all
    job = helper.start_launch("440", after_stream=False)
    job.join(5)
    assert started == [] and raised == [77] and job.state == "the game was already running, in front"
    monkeypatch.setattr(helper, "foreground", lambda: (5, 10))
    monkeypatch.setattr(helper, "game_window", lambda pids: None)  # no window: let Steam show it
    job = helper.start_launch("440", after_stream=False)
    job.join(5)
    assert started == ["440"]


def test_helper_puts_the_game_back_in_front_of_big_picture(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    logs = fake_windows_helper(helper, monkeypatch, tmp_path)
    monkeypatch.setattr(helper, "FRONT_POLL", 0.01)
    monkeypatch.setattr(helper, "FRONT_WATCH", 0.3)
    monkeypatch.setattr(helper, "JOB_LIFETIME", 0.6)
    programs = {10: r"C:\Program Files (x86)\Steam\steamwebhelper.exe", 20: r"C:\Games\Launcher\launcher.exe",
                30: r"C:\Windows\explorer.exe", 31400: r"C:\Steam\steamapps\common\Team Fortress 2\hl2.exe"}
    monkeypatch.setattr(helper, "image_name", lambda pid: programs.get(pid, ""))
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: [31400])
    monkeypatch.setattr(helper, "game_window", lambda pids: 77)
    raised = []
    monkeypatch.setattr(helper, "bring_to_front", lambda hwnd: raised.append(hwnd) or True)
    for front_pid, expected in ((31400, 0), (20, 0), (10, helper.FRONT_FIXES), (30, helper.FRONT_FIXES)):
        raised.clear()
        monkeypatch.setattr(helper, "foreground", lambda: (5, front_pid))
        helper.Launch("440", after_stream=False).watch()
        assert len(raised) == expected  # only when Steam (Big Picture) or the desktop covers the game
    # Steam Link connects again later (e.g. he pressed Start Playing late): the watch starts over
    raised.clear()
    monkeypatch.setattr(helper, "foreground", lambda: (5, 10))
    monkeypatch.setattr(helper, "JOB_LIFETIME", 1.5)
    (logs / "streaming_log.txt").write_text("")
    job = helper.Launch("440", after_stream=False)
    job.tails = {"streaming_log": helper.LogTail(logs / "streaming_log.txt")}

    def connect_later():
        time.sleep(0.8)
        with open(logs / "streaming_log.txt", "a") as f:
            f.write("[t] Streaming started to raspberrypi at 10.0.0.5:27031, audio channels = 2, MTU = 1400\n")

    threading.Thread(target=connect_later, daemon=True).start()
    job.watch()
    assert len(raised) == 2 * helper.FRONT_FIXES
    assert "Steam Link connected; making sure the game is in front" in (tmp_path / "helper.log").read_text()


def test_helper_keeps_a_late_game_in_front(tmp_path, monkeypatch):
    """Steam may update a game for minutes before it starts: the two minutes of putting it back in front of
    Big Picture start when it shows up, and again when Steam starts another process for it (a launcher handing
    over to the game), but not for a crash reporter."""
    helper = load_helper("x" * 20)
    logs = fake_windows_helper(helper, monkeypatch, tmp_path)
    monkeypatch.setattr(helper, "FRONT_POLL", 0.01)
    monkeypatch.setattr(helper, "FRONT_WATCH", 0.3)
    monkeypatch.setattr(helper, "JOB_LIFETIME", 1.2)
    monkeypatch.setattr(helper, "image_name", lambda pid: r"C:\Program Files (x86)\Steam\steamwebhelper.exe")
    monkeypatch.setattr(helper, "foreground", lambda: (5, 10))  # Big Picture in front
    monkeypatch.setattr(helper, "game_window", lambda pids: 77)
    raised = []
    monkeypatch.setattr(helper, "bring_to_front", lambda hwnd: raised.append(time.monotonic()) or True)
    shown = {"pids": []}
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: shown["pids"])

    def later(seconds, action):
        threading.Timer(seconds, action).start()

    later(0.6, lambda: shown.update(pids=[31400]))  # the update took longer than FRONT_WATCH
    began = time.monotonic()
    helper.Launch("440", after_stream=False).watch()
    assert len(raised) == helper.FRONT_FIXES and min(raised) - began >= 0.6

    raised.clear()
    window = {"hwnd": None}  # the game runs at once, but loads for longer than FRONT_WATCH before its window
    monkeypatch.setattr(helper, "game_window", lambda pids: window["hwnd"])
    later(0.6, lambda: window.update(hwnd=77))
    began = time.monotonic()
    helper.Launch("440", after_stream=False).watch()
    assert len(raised) == helper.FRONT_FIXES and min(raised) - began >= 0.6
    monkeypatch.setattr(helper, "game_window", lambda pids: 77)

    (logs / "gameprocess_log.txt").write_text("")
    for lines, expected in (([r'"C:\Steam\steamerrorreporter64.exe -pid=31400"'], 1),
                            ([r'"C:\tf\hl2.exe"', r'"C:\Steam\steamerrorreporter64.exe -pid=31401"'], 2)):
        raised.clear()
        job = helper.Launch("440", after_stream=False)
        job.tails = {"gameprocess_log": helper.LogTail(logs / "gameprocess_log.txt")}

        def log_processes(lines=lines):
            with open(logs / "gameprocess_log.txt", "a") as f:
                for pid, command in enumerate(lines, 31401):
                    f.write(f"[t] AppID 440 adding PID {pid} as a tracked process {command}\n")

        later(0.6, log_processes)
        job.watch()
        assert len(raised) == expected * helper.FRONT_FIXES
    assert "the game started; making sure it stays in front" in (tmp_path / "helper.log").read_text()

    calls = []
    monkeypatch.setattr(helper, "running_game_pids", lambda app_id: calls.append(time.monotonic()) or [])
    monkeypatch.setattr(helper, "SHOW_WAIT", 0.3)
    began = time.monotonic()
    helper.Launch("440", after_stream=False).watch()  # the game never shows up
    assert calls and not [t for t in calls if t - began > 0.6]  # it stops looking for it


def test_helper_status_trusts_any_sign_that_the_game_runs(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    logs = fake_windows_helper(helper, monkeypatch, tmp_path)
    registry = {}
    monkeypatch.setattr(helper, "reg_number", lambda path, name: registry.get((path.rsplit("\\", 1)[-1], name), 0))
    monkeypatch.setattr(helper, "steam_alive", lambda: True)
    programs = {31400: r"C:\Steam\steamapps\common\Team Fortress 2\hl2.exe", 777: r"C:\dota\dota2.exe"}
    monkeypatch.setattr(helper, "image_name", lambda pid: programs.get(pid, ""))
    (logs / "gameprocess_log.txt").write_text(GAMEPROCESS_LOG)
    status = helper.game_status("440")
    assert status["known"] and status["running"] and status["log_ok"] and status["game_pids"] == [31400]
    with open(logs / "gameprocess_log.txt", "a") as f:
        f.write("[t] AppID 440 no longer tracking PID 31400, exit code 0\n")
    assert helper.game_status("440")["running"] is False
    registry[("Steam", "RunningAppID")] = 440  # the log missed it, but the registry says it runs: running
    assert helper.game_status("440")["running"] is True
    registry.clear()
    registry[("440", "Running")] = 1
    assert helper.game_status("440")["running"] is True
    registry.clear()
    programs[31400] = "?"  # alive but unreadable: only counts when the registry agrees
    assert helper.live_game_pids({31400: r"C:\Steam\hl2.exe"}, registry_running=False) == []
    assert helper.live_game_pids({31400: r"C:\Steam\hl2.exe"}, registry_running=True) == [31400]
    programs[31400] = r"C:\Windows\notepad.exe"  # a reused process number is not the game
    assert helper.live_game_pids({31400: r"C:\Steam\hl2.exe"}, registry_running=True) == []
    programs[31400] = r"C:\Program Files\Java\bin\javaw.exe"  # a Java game is logged as 'javaw -jar ...'
    assert helper.live_game_pids({31400: "javaw -Xmx2G -jar game.jar"}, registry_running=False) == [31400]
    assert helper.live_game_pids({31400: r"C:\Program Files\Java\bin\javaw -jar game.jar"}, False) == [31400]
    programs[31400] = r"C:\Program Files (x86)\Steam\steam.exe"  # Steam got the number of a game left in the log
    for command in (r"D:\SteamLibrary\steamapps\common\Terraria\Terraria.exe", 'hl2.exe" -steam -game tf',
                    r"D:\Steam Library\steamapps\common\Terraria\Terraria.exe", "game.exe -platform steam",
                    r'E:\Steam Games\steamapps\common\Team Fortress 2\hl2.exe" -steam -game tf'):
        assert helper.live_game_pids({31400: command}, registry_running=False) == []
    assert helper.program_name("javaw -jar launcher.jar --game game.exe") == "javaw"  # an .exe after an option
    registry[("730", "Updating")] = 1
    status = helper.game_status("730")
    assert status["running"] is False and status["updating"] is True
    assert status["other_game"] is False  # nothing else is alive
    with open(logs / "gameprocess_log.txt", "a") as f:
        f.write('[t] AppID 570 adding PID 777 as a tracked process "C:\\dota\\dota2.exe"\n')
    assert helper.game_status("730")["other_game"] is True
    registry[("Steam", "RunningAppID")] = 730
    monkeypatch.setattr(helper, "steam_alive", lambda: False)  # Steam itself has closed: stale values
    assert helper.game_status("730")["running"] is False


def test_helper_says_not_started_only_when_every_sign_agrees(tmp_path, monkeypatch):
    helper = load_helper("x" * 20)
    logs = fake_windows_helper(helper, monkeypatch, tmp_path)
    monkeypatch.setattr(helper, "reg_number", lambda path, name: 0)
    monkeypatch.setattr(helper, "steam_alive", lambda: True)
    monkeypatch.setattr(helper, "image_name", lambda pid: r"C:\Program Files (x86)\Steam\steamwebhelper.exe")
    monkeypatch.setattr(helper, "foreground", lambda: (5, 10))  # Big Picture in front
    (logs / "gameprocess_log.txt").write_text(GAMEPROCESS_LOG)
    assert helper.game_status("730")["not_started"] is False  # this helper never started it
    job = helper.Launch("730", after_stream=False)
    job.tails = {"gameprocess_log": helper.LogTail(logs / "gameprocess_log.txt")}
    job.launched = True
    monkeypatch.setattr(helper, "_job", job)
    assert helper.game_status("730")["not_started"] is True
    monkeypatch.setattr(helper, "image_name", lambda pid: r"C:\Games\Launcher\launcher.exe")
    assert helper.game_status("730")["not_started"] is False  # something else in front: maybe its launcher
    monkeypatch.setattr(helper, "image_name", lambda pid: r"C:\Program Files (x86)\Steam\steamwebhelper.exe")
    with open(logs / "gameprocess_log.txt", "a") as f:
        f.write('[t] AppID 730 adding PID 4242 as a tracked process "C:\\cs2\\cs2.exe"\n')
    job.poll_logs()
    assert job.started_seen and helper.game_status("730")["not_started"] is False  # Steam did start it


def test_helper_v3_over_http(tmp_path, monkeypatch):
    import urllib.request
    helper = load_helper("z" * 20)
    monkeypatch.setattr(helper, "LOG_PATH", tmp_path / "helper.log")
    started = []
    monkeypatch.setattr(helper, "start_game", started.append)
    server = HTTPServer(("127.0.0.1", 0), helper.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", method="POST",
                                     data=json.dumps(body).encode(), headers={"Authorization": "Bearer " + "z" * 20})
        try:
            return json.load(urllib.request.urlopen(req, timeout=5))
        except urllib.error.HTTPError as error:
            return {"code": error.code}

    try:
        assert post("/ping", {})["version"] == 3
        assert post("/status", {"app_id": "440"}) == {"message": "ok", "known": False, "version": 3, "launch": "",
                                                      "stream": None, "started": None}
        reply = post("/launch", {"app_id": "440", "after_stream": True})  # not Windows: starts at once
        assert reply == {"message": "started", "mode": "now"}
        helper.current_job("440").join(5)
        assert started == ["440"]
        assert post("/cancel", {"app_id": "440"}) == {"message": "nothing to cancel"}
        assert post("/launch", {"app_id": "0440"}) == {"message": "started", "mode": "now"}  # Steam's AppID 440
        assert helper.current_job("440").app_id == "440"
        helper.current_job("440").join(5)
        assert started == ["440", "440"]
        assert post("/launch", {"app_id": "44O"}) == {"code": 400}
        assert post("/launch", ["440"]) == {"code": 400}
        assert post("/status", {"app_id": "1; rm"}) == {"code": 400}
    finally:
        server.shutdown()


def test_helper_waits_for_its_port_and_keeps_it_to_itself(tmp_path, monkeypatch):
    import socket
    helper = load_helper("z" * 20)
    monkeypatch.setattr(helper, "LOG_PATH", tmp_path / "helper.log")
    busy = socket.socket()
    busy.bind(("0.0.0.0", 0))
    busy.listen()
    port = busy.getsockname()[1]
    threading.Timer(0.5, busy.close).start()  # e.g. Windows still holds the port after a restart
    monkeypatch.setattr(helper, "BIND_WAIT", 10)
    server = helper.listen(port)
    server.server_close()
    assert server.server_address[1] == port and "still taken" in (tmp_path / "helper.log").read_text()
    # On Windows it asks for the port to itself (SO_EXCLUSIVEADDRUSE; SO_KEEPALIVE stands in for it here)
    monkeypatch.setattr(helper, "WINDOWS", True)
    monkeypatch.setattr(helper, "socket", NS(SOL_SOCKET=socket.SOL_SOCKET, SO_EXCLUSIVEADDRUSE=socket.SO_KEEPALIVE))
    server = helper.Server(("127.0.0.1", 0), helper.Handler)
    try:
        assert server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
    finally:
        server.server_close()


def test_helper_explains_when_it_cannot_start(tmp_path, monkeypatch):
    import socket
    helper = load_helper("z" * 20)
    monkeypatch.setattr(helper, "LOG_PATH", tmp_path / "helper.log")
    monkeypatch.setattr(helper, "BIND_WAIT", 0.3)
    busy = socket.socket()
    busy.bind(("0.0.0.0", 0))
    busy.listen()
    try:
        monkeypatch.setattr(helper.sys, "argv", ["steam_host_helper.py", str(busy.getsockname()[1])])
        with pytest.raises(SystemExit):
            helper.main()  # another copy of the helper is still running
        assert "is in use" in (tmp_path / "helper.log").read_text()
    finally:
        busy.close()
    monkeypatch.setattr(helper, "TOKEN", "short")
    with pytest.raises(SystemExit):
        helper.main()
    assert "shorter than 16 characters" in (tmp_path / "helper.log").read_text()


# ---- the guard finds and closes Steam Link ----------------------------------------
SL = "/home/kid/.local/share/SteamLink"


def proc(pid, name, exe, argv, pgid=None):
    return {"pid": pid, "pgid": pgid or pid, "name": name, "exe": exe, "argv": argv}


def test_guard_finds_steam_links_real_program(tmp_path):
    """Steam Link's program is ~/.local/share/SteamLink/bin/shell: a process called just 'shell'."""
    guard = load_guard("guard3", tmp_path)
    app = proc(50, "shell", SL + "/bin/shell", ["shell"])
    cec = proc(51, "steamlink-cec", SL + "/bin/steamlink-cec", ["steamlink-cec"], pgid=50)
    launcher = proc(40, "steamlink", "/usr/bin/bash", ["/bin/bash", "/usr/bin/steamlink"])
    script = proc(41, "steamlink.sh", "/usr/bin/bash", ["bash", SL + "/steamlink.sh"])
    other = proc(70, "chromium", "/usr/lib/chromium/chromium", ["chromium", "--kiosk"])
    assert guard.steamlink_running([app, cec, other]) and guard.steamlink_app_up([app, cec])
    assert guard.steamlink_running([launcher]) and not guard.steamlink_app_up([launcher])  # e.g. an update
    assert guard.steamlink_running([script])
    assert not guard.steamlink_running([cec, other])  # a left-over TV-remote helper doesn't count
    assert [p["pid"] for p in guard.steamlink_processes([app, cec, other])] == [50, 51]
    bystanders = [proc(60, "less", "/usr/bin/less", ["less", "/home/kid/lesson-gate-pi/data/steamlink.log"]),
                  proc(61, "nano", "/usr/bin/nano", ["nano", SL + "/steamlink.sh"]),
                  proc(62, "less", "/usr/bin/less", ["less", "/usr/bin/steamlink"]),
                  proc(63, "man", "/usr/bin/man", ["man", "steamlink"]),
                  proc(64, "grep", "/usr/bin/grep", ["grep", "-r", "steamlink", "/etc"]),
                  proc(65, "kiosk.sh", "/usr/bin/bash", ["bash", "/home/kid/lesson-gate-pi/scripts/kiosk.sh"])]
    assert guard.steamlink_processes(bystanders) == []  # mentioning Steam Link is not being Steam Link
    guard.STEAMLINK = "bash"  # a wrapper command must never make every shell look like Steam Link
    assert guard.steamlink_processes(bystanders) == []
    guard.STEAMLINK = "my-steamlink-wrapper"
    assert guard.steamlink_running([proc(80, "my-steamlink-wr", "/usr/bin/bash", ["sh", "/opt/my-steamlink-wrapper"])])


def test_guard_matches_a_custom_command_only_by_a_steam_link_name(tmp_path, monkeypatch):
    guard = load_guard("guard3d", tmp_path)
    stranger = proc(90, "timeout", "/usr/bin/timeout", ["timeout", "5", "curl", "https://example.test"])
    guard.STEAMLINK = "timeout"  # STEAMLINK_COMMAND="timeout 4h steamlink" is found through its process group
    assert guard.steamlink_processes([stranger]) == []
    guard.STEAMLINK = "my-steamlink-wrapper"
    assert guard.steamlink_running([proc(91, "bash", "/usr/bin/bash", ["bash", "/opt/my-steamlink-wrapper"])])
    monkeypatch.setattr(guard, "processes", lambda: [])
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: False)
    monkeypatch.setattr(guard, "heartbeat", lambda steam: {"action": "none", "steamlink_process": "my-steamlink-wr"})
    guard.beat_once()  # a Lesson Gate from before this update sent the name cut to 15 letters
    assert guard.STEAMLINK == "my-steamlink-wrapper"
    monkeypatch.setenv("STEAMLINK_COMMAND", "/opt/my-steamlink-wrapper --tv")
    assert lesson_app.steamlink_process_name() == "my-steamlink-wrapper"  # now sent in full


def test_guard_keeps_the_group_of_the_steam_link_it_started(tmp_path):
    """/usr/bin/steamlink starts with '#!/usr/bin/env bash', so for a moment its process is env, named after
    the script. Neither that moment nor a process list read just before Steam Link started may make the guard
    forget the process group it started Steam Link in."""
    guard = load_guard("guard3c", tmp_path)
    env_stage = proc(80, "steamlink", "/usr/bin/env", ["/usr/bin/env", "bash", "/usr/bin/steamlink"])
    assert guard.steamlink_running([env_stage])  # known by its process name
    guard.remember_group(80)
    exited = {"code": None}
    guard._launcher = NS(pid=80, poll=lambda: exited["code"])
    assert guard.launched_group([]) == 80  # it still runs: its group stays remembered
    zenity = proc(81, "zenity", "/usr/bin/zenity", ["zenity", "--progress"], pgid=80)  # its update window
    assert [p["pid"] for p in guard.steamlink_processes([zenity])] == [81]
    exited["code"] = 0  # once it has exited, only what is in the group decides
    assert guard.launched_group([zenity]) == 0 and not (tmp_path / "steamlink.pgid").exists()


def test_guard_presses_start_playing_only_for_its_own_steam_link(tmp_path, monkeypatch):
    guard = load_guard("guard7b", tmp_path)
    guard.PROC = False  # (no waiting for Steam Link's own program here)
    guard.time = NS(monotonic=time.monotonic, sleep=lambda seconds: None, strftime=time.strftime, ctime=time.ctime)
    pressed = []
    monkeypatch.setattr(guard.virtual_keyboard, "press_enter", lambda: pressed.append("Enter") or "")
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: True)
    session = {"open": True}
    monkeypatch.setattr(guard, "game_session_open", lambda: session["open"])
    guard._launches = 2
    guard.press_start_playing(30, None, launch=1)  # its Steam Link closed and was started again meanwhile
    assert pressed == [] and "this Start Playing press is dropped" in (tmp_path / "steamlink.log").read_text()
    session["open"] = False  # e.g. a parent turned on maintenance mode meanwhile
    guard.press_start_playing(6, None, launch=2)
    assert pressed == [] and "the game session has ended" in (tmp_path / "steamlink.log").read_text()
    session["open"] = True
    guard.press_start_playing(6, None, launch=2)
    assert pressed == ["Enter"]


def test_guard_asks_lesson_gate_whether_the_game_session_is_open(tmp_path):
    from http.server import BaseHTTPRequestHandler
    guard = load_guard("guard7c", tmp_path)
    assert guard.game_session_open() is True  # no answer: press as before
    mode = {"mode": "game"}

    class Mode(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(mode).encode()
            self.send_response(200 if self.path == "/kiosk/mode" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Mode)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        guard.URL = f"http://127.0.0.1:{server.server_address[1]}"
        assert guard.game_session_open() is True
        mode["mode"] = "maintenance"
        assert guard.game_session_open() is False
    finally:
        server.shutdown()
        server.server_close()


def test_guard_never_counts_its_own_process_group(tmp_path):
    """The guard shares a process group with the kiosk and its launcher script: only Steam Link's own program
    files count there (e.g. Steam Link started from the desktop menu), never a script or a group member."""
    guard = load_guard("guard3b", tmp_path)
    mine = os.getpgid(0)
    app = proc(50, "shell", SL + "/bin/shell", ["shell"], pgid=mine)
    launcher = proc(51, "steamlink", "/usr/bin/bash", ["/bin/bash", "/usr/bin/steamlink"], pgid=mine)
    assert guard.steamlink_processes([app, launcher]) == [app]
    guard.remember_group(mine)  # a wrong number in the group file
    assert guard.steamlink_processes([proc(60, "bash", "/usr/bin/bash", ["bash"], pgid=mine)]) == []
    assert guard._group == 0


def test_guard_counts_the_process_group_it_started(tmp_path):
    guard = load_guard("guard4", tmp_path)
    guard.remember_group(80)
    launcher = proc(80, "steamlink", "/usr/bin/bash", ["/bin/bash", "/usr/bin/steamlink"])
    update_window = proc(81, "zenity", "/usr/bin/zenity", ["zenity", "--progress"], pgid=80)
    assert [p["pid"] for p in guard.steamlink_processes([launcher, update_window])] == [80, 81]
    stranger = proc(82, "bash", "/usr/bin/bash", ["bash"], pgid=80)  # the number now belongs to someone else
    assert guard.steamlink_processes([stranger]) == []
    assert guard._group == 0 and not (tmp_path / "steamlink.pgid").exists()  # forgotten


def test_guard_closes_steam_link_and_forces_it_if_needed(tmp_path, monkeypatch):
    guard = load_guard("guard5", tmp_path)
    app = proc(50, "shell", SL + "/bin/shell", ["shell"])
    cec = proc(51, "steamlink-cec", SL + "/bin/steamlink-cec", ["steamlink-cec"], pgid=50)
    alive, sent = [app, cec], []
    guard.remember_group(50)
    monkeypatch.setattr(guard, "processes", lambda: list(alive))
    monkeypatch.setattr(guard, "CLOSE_WAIT", 0.3)

    def fake_send(procs, group, sig):
        sent.append(([p["pid"] for p in procs], group, sig))
        alive.remove(cec) if sig == signal.SIGTERM else alive.clear()  # the app ignores the polite request

    monkeypatch.setattr(guard, "send", fake_send)
    guard.close_steamlink("the game closed on the PC")
    assert sent == [([50, 51], 50, signal.SIGTERM), ([50], 50, signal.SIGKILL)]
    assert guard._group == 0
    log = (tmp_path / "steamlink.log").read_text()
    assert "closing Steam Link (the game closed on the PC)" in log and "forcing shell (50)" in log
    sent.clear()
    guard.close_steamlink("again")  # nothing left: nothing sent
    assert sent == []


def test_guard_never_signals_its_own_process_group(tmp_path):
    guard = load_guard("guard6", tmp_path)
    calls = []
    guard.os = NS(getpgid=lambda pid: 7, killpg=lambda group, sig: calls.append(("group", group)),
                  kill=lambda pid, sig: calls.append(("pid", pid)))
    guard.send([proc(50, "shell", SL + "/bin/shell", ["shell"])], 7, signal.SIGTERM)
    guard.send([], 1, signal.SIGTERM)
    guard.send([], 9, signal.SIGTERM)
    assert calls == [("pid", 50), ("group", 9)]


def test_guard_clears_what_an_earlier_steam_link_left_before_starting(tmp_path, monkeypatch):
    guard = load_guard("guard6b", tmp_path)
    cec = proc(51, "steamlink-cec", SL + "/bin/steamlink-cec", ["steamlink-cec"], pgid=50)
    monkeypatch.setattr(guard, "processes", lambda: [cec])
    sent = []
    monkeypatch.setattr(guard, "send", lambda procs, group, sig: sent.append(([p["pid"] for p in procs], sig)))
    guard.subprocess = NS(STDOUT=-2, Popen=lambda cmd, **k: NS(pid=4321, poll=lambda: None))
    guard.launch_steamlink({"launch": True})
    assert sent == [([51], signal.SIGTERM)] and guard._group == 4321


def test_guard_presses_start_playing_once_steam_link_is_up(tmp_path, monkeypatch):
    guard = load_guard("guard7", tmp_path)
    guard.PROC = True
    guard.time = NS(monotonic=time.monotonic, sleep=lambda seconds: None, strftime=time.strftime, ctime=time.ctime)
    pressed = []
    monkeypatch.setattr(guard.virtual_keyboard, "press_enter", lambda: pressed.append("Enter") or "")
    up = iter([False, False, True])
    monkeypatch.setattr(guard, "steamlink_app_up", lambda procs=None: next(up))
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: True)
    monkeypatch.setattr(guard, "steamlink_processes", lambda procs=None: [])
    client_log = tmp_path / "streaming_client.log"
    client_log.write_text("Fri Dec 05 22:07:57 2025 UTC - an earlier session: Starting Streaming\n")
    monkeypatch.setattr(guard, "CLIENT_LOGS", (client_log, tmp_path / "missing.log"))
    guard.press_start_playing(6, guard.client_log_sizes())
    assert pressed == ["Enter"]
    log = (tmp_path / "steamlink.log").read_text()
    assert "Steam Link is up after" in log and "pressed Enter on Start Playing" in log
    sizes = guard.client_log_sizes()
    with open(client_log, "a") as f:
        f.write("Fri Dec 05 22:08:01 2025 UTC - Starting Streaming\n")  # he pressed Start Playing himself
    monkeypatch.setattr(guard, "steamlink_app_up", lambda procs=None: True)
    guard.press_start_playing(6, sizes)
    assert len(pressed) == 1 and "already streaming" in (tmp_path / "steamlink.log").read_text()
    monkeypatch.setattr(guard, "steamlink_app_up", lambda procs=None: False)
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: False)  # he closed it first
    guard.press_start_playing(6)
    assert len(pressed) == 1 and "closed before its screen appeared" in (tmp_path / "steamlink.log").read_text()


def test_guard_closes_steam_link_when_the_game_ends(tmp_path, monkeypatch):
    guard = load_guard("guard8", tmp_path)
    running = {"action": "none", "game": "running", "note": "the game is running"}
    replies = iter([running, running, {"action": "close", "say": "", "reason": "the game closed on the PC",
                                       "note": "the game closed, so Steam Link closes"}])
    monkeypatch.setattr(guard, "check_game", lambda: next(replies))
    closed, said = [], []
    monkeypatch.setattr(guard, "close_steamlink", closed.append)
    monkeypatch.setattr(guard, "say", said.append)
    last = ""
    for _ in range(3):
        last = guard.game_check_once(last)
    assert closed == ["the game closed on the PC"] and said == []
    assert (tmp_path / "steamlink.log").read_text().count("gaming PC: the game is running") == 1
    monkeypatch.setattr(guard, "check_game", lambda: {"action": "close", "say": "The game didn't start.",
                                                      "reason": "the game did not start on the PC"})
    guard.game_check_once("")
    assert said == ["The game didn't start."]

    def down():
        raise OSError("Lesson Gate is restarting")

    monkeypatch.setattr(guard, "check_game", down)
    assert guard.game_check_once("same") == "same" and len(closed) == 2
    monkeypatch.setattr(guard, "heartbeat", lambda steam: {"action": "none", "close_steamlink": True})
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: True)
    guard.beat_once()  # the server says Steam Link outlived its game: close it
    assert closed[-1] == "no game is open"


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs Linux /proc")
def test_guard_handles_a_steam_link_like_process_tree(tmp_path):
    """Like on the Pi: a launcher script runs SteamLink/steamlink.sh, which starts a TV-remote helper and then
    becomes the program 'shell'. The guard must see it, ignore the helper left behind and close everything.
    Only processes this test started are looked at (never a real Steam Link on this computer)."""
    import shutil as sh
    sl = tmp_path / "home" / ".local" / "share" / "SteamLink"
    (sl / "bin").mkdir(parents=True)
    sh.copy(sh.which("sleep"), sl / "bin" / "shell")
    sh.copy(sh.which("sleep"), sl / "bin" / "steamlink-cec")
    # The copies are started with argv[0] "sleep": a multicall coreutils (uutils, the default since Ubuntu 25.10)
    # picks its job from that name. Their process names still come from the file names, shell and steamlink-cec.
    (sl / "steamlink.sh").write_text('#!/bin/bash\nbin="$(dirname "$0")/bin"\n(exec -a sleep "$bin/steamlink-cec" 60) &\n'
                                     'exec -a sleep "$bin/shell" 60\n')
    launcher = tmp_path / "bin" / "steamlink"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/usr/bin/env sh\nexec "{sl}/steamlink.sh"\n')  # like /usr/bin/steamlink's env bash
    for script in (sl / "steamlink.sh", launcher):
        script.chmod(0o755)
    probe = subprocess.run(["bash", "-c", 'exec -a sleep "$0" 0', str(sl / "bin" / "shell")],
                           capture_output=True, text=True)
    if probe.returncode != 0:  # e.g. /tmp doesn't allow running programs on this machine
        pytest.skip(f"a copied sleep can't run here: {(probe.stderr or probe.stdout).strip()[:200]}")
    guard = load_guard("guard9", tmp_path)
    guard.PROC = True
    guard.STEAMLINK_COMMAND = [str(launcher)]
    every_process = guard.processes
    guard.processes = lambda: [p for p in every_process()
                               if guard._launcher and p["pgid"] == guard._launcher.pid]

    def wait_for(condition):
        deadline = time.monotonic() + 10
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.05)
        return condition()

    try:
        guard.launch_steamlink({"launch": True})
        assert wait_for(lambda: guard.steamlink_app_up() and len(guard.steamlink_processes()) == 2), (
            f"seen: {guard.describe(guard.steamlink_processes())}; all in its group: {guard.processes()}; "
            f"its output: {guard.STEAMLINK_LOG.read_text(errors='replace')[-1000:]!r}")
        assert sorted(p["name"] for p in guard.steamlink_processes()) == ["shell", "steamlink-cec"]
        app = next(p for p in guard.steamlink_processes() if p["name"] == "shell")
        os.kill(app["pid"], signal.SIGTERM)  # he quits Steam Link from its menu; the helper stays behind
        assert wait_for(lambda: not guard.steamlink_running())
        assert [p["name"] for p in guard.steamlink_processes()] == ["steamlink-cec"]
        guard.close_steamlink("test")
        assert wait_for(lambda: guard.steamlink_processes() == [])
    finally:
        for p in guard.processes():
            os.kill(p["pid"], signal.SIGKILL)
        if guard._launcher:
            guard._launcher.wait(5)


# ---- game pictures from Steam -----------------------------------------------
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 100


def fake_steam(monkeypatch, replies):
    """urlopen that answers from `replies` {url: (bytes, final url)} and records what was asked."""
    import io
    asked = []

    class Reply(io.BytesIO):
        def __init__(self, data, final):
            super().__init__(data)
            self.final = final

        def geturl(self):
            return self.final

    def urlopen(url, timeout):
        asked.append(url)
        if url not in replies:
            raise OSError("no answer")
        data, final = replies[url]
        return Reply(data, final)

    monkeypatch.setattr(lesson_app.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(lesson_app, "_art_tries", {})
    return asked


def test_game_pictures_come_from_steam(data_dir, monkeypatch):
    api = "https://store.steampowered.com/api/appdetails?appids=440"
    art = "https://shared.steamstatic.com/store_item_assets/steam/apps/440/header.jpg?t=1"
    asked = fake_steam(monkeypatch, {api: (json.dumps({"440": {"data": {"header_image": art}}}).encode(), api),
                                     art: (JPEG, art)})
    assert lesson_app.fetch_game_art("440") is True and asked == [api, art]
    assert lesson_app.game_art_path("440").read_bytes() == JPEG
    assert lesson_app.fetch_game_art("440") is False and len(asked) == 2  # not again within the hour
    # without the store API: the usual address
    usual = "https://cdn.cloudflare.steamstatic.com/steam/apps/570/header.jpg"
    asked = fake_steam(monkeypatch, {usual: (JPEG, usual)})
    assert lesson_app.fetch_game_art("570") is True and asked[-1] == usual


def test_game_pictures_are_checked_before_they_are_kept(data_dir, monkeypatch):
    usual = "https://cdn.cloudflare.steamstatic.com/steam/apps/{}/header.jpg"
    api = "https://store.steampowered.com/api/appdetails?appids=730"
    for app_id, replies in (
            ("1", {usual.format(1): (b"<html>not a picture</html>", usual.format(1))}),
            ("2", {usual.format(2): (JPEG + b"\0" * lesson_app.GAME_ART_MAX, usual.format(2))}),  # too big
            ("3", {usual.format(3): (JPEG, "https://evil.example/x.jpg")}),  # redirected off Steam
            ("730", {api: (json.dumps({"730": {"data": {"header_image": "http://evil.example/a.jpg"}}}).encode(),
                           api)})):  # the API pointing elsewhere: the usual address is used, which has no answer
        fake_steam(monkeypatch, replies)
        assert lesson_app.fetch_game_art(app_id) is False
        assert not lesson_app.game_art_path(app_id).exists()
    assert lesson_app.fetch_game_art("1; rm") is False


def test_game_buttons_show_the_pictures(parent, monkeypatch):
    fetched = []
    monkeypatch.setattr(lesson_app, "fetch_game_art_later", fetched.append)
    add_game(parent)
    assert fetched == ["440"]  # fetched in the background when the game is added
    complete_all(parent)
    html = parent.get("/?m=games").text
    assert 'src="/game-art/1"' in html and "440" not in html
    assert parent.get("/game-art/1").status_code == 404 and fetched == ["440", "440"]  # missing: try again
    path = lesson_app.game_art_path("440")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)
    r = parent.get("/game-art/1")
    assert r.status_code == 200 and r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    assert parent.get("/game-art/99").status_code == 404
    assert 'src="/game-art/1"' in parent.get("/parent").text


# ---- practice: a finished mission, again --------------------------------------
def practice_round(client, kind):
    """Answer a whole practice round correctly. Returns the last reply."""
    for _ in range(30):
        q = client.get(f"/round/{kind}?practice=1").json()["question"]
        reply = client.post(f"/round/{kind}/answer?practice=1",
                            json={"question_id": q["id"], "answer": right_answer(kind, q["id"])}).json()
        if reply["complete"]:
            return reply
    raise AssertionError("practice never finished")


def test_finished_missions_can_be_practiced_without_changing_today(client):
    complete_all(client)
    with lesson_app.database() as c:
        before = [dict(r) for r in c.execute("select kind, status, score from missions order by id")]
        kind = before[0]["kind"]
    html = client.get("/").text
    assert f'href="/?m={kind}&amp;practice=1"' in html and "Tap a finished mission" in html
    assert client.get(f"/round/{kind}").status_code == 409  # not without asking for practice
    page = client.get(f"/?m={kind}&practice=1").text
    assert "Practice: " in page and 'data-practice="1"' in page and "your rewards stay open" in page
    q = client.get(f"/round/{kind}?practice=1").json()["question"]
    assert "answer" not in q  # answers are never sent, in practice either
    wrong = client.post(f"/round/{kind}/answer?practice=1", json={"question_id": q["id"], "answer": "zzz-wrong"})
    assert wrong.json()["correct"] is False and "hint" in wrong.json()
    reply = practice_round(client, kind)
    assert reply["practice"] is True and reply["message"].startswith("Practice done!")
    with lesson_app.database() as c:
        after = [dict(r) for r in c.execute("select kind, status, score from missions order by id")]
        assert after == before  # today's missions and scores are unchanged
        assert lesson_app.gate(c)["unlocked"]
        assert c.execute("select count(*) from activity where message like ?", (f"{kind} practice round%",)
                         ).fetchone()[0] == 1
    assert client.post(f"/round/{kind}/answer", json={"question_id": q["id"], "answer": "x"}).status_code == 409


def test_practice_never_skips_a_mission_that_is_not_done(client):
    with lesson_app.database() as c:
        kind = lesson_app.today_missions(c)[0]["kind"]
    page = client.get(f"/?m={kind}&practice=1").text
    assert "Practice: " not in page and 'data-practice="0"' in page  # the real mission, as usual
    assert client.get(f"/round/{kind}?practice=1").json()["state"] == "question"


# ---- each mission's own round size ----------------------------------------------
def test_each_mission_can_have_its_own_round_size(parent):
    for i in range(6):
        add_question(parent, "math", f"{i} + 2 = ?", str(i + 2))
    assert mission_form(parent, "math", rules_present="1", round_size="3", round_pass="3").status_code == 303
    assert "3 questions, 3 right to pass" in parent.get("/parent").text
    assert parent.get("/round/math").json()["total"] == 3
    with lesson_app.database() as c:
        assert lesson_app.round_rules(c, "math") == (3, 3)
        assert lesson_app.round_rules(c, "spelling") == (5, 4)  # the others keep the general setting
        assert lesson_app.pass_mark(c, 3, "math") == 3
    for size, needed, says in (("5", "6", "can't be more than the questions per round (5)"),
                               ("0", "0", "between 1 and 20 (you entered 0)"), ("21", "3", "you entered 21"),
                               ("x", "2", "must be a whole number"), ("5", "0", "at least 1")):
        r = mission_form(parent, "math", rules_present="1", round_size=size, round_pass=needed)
        assert r.status_code == 400 and says in r.text, (size, needed, r.text)
    assert mission_form(parent, "math", rules_present="1", round_size="10", round_pass="").status_code == 303
    with lesson_app.database() as c:
        assert lesson_app.round_rules(c, "math") == (10, 8)  # the same share as the general 4 of 5
    assert mission_form(parent, "math", rules_present="1", round_size="", round_pass="").status_code == 303  # back to the general one
    with lesson_app.database() as c:
        assert lesson_app.round_rules(c, "math") == (5, 4)


def test_a_missions_own_pass_mark_decides_the_round(parent):
    retire_seed_questions(parent)
    for i in range(3):
        add_question(parent, "math", f"{i} + 1 = ?", str(i + 1))
    mission_form(parent, "math", rules_present="1", round_size="3", round_pass="3")
    results = []
    for n in range(3):
        q = current(parent, "math")["question"]
        value = right_answer("math", q["id"]) if n else "999"
        reply = post_answer(parent, "math", q["id"], value).json()
        while not reply["advance"]:  # a wrong answer: two more tries, then it moves on
            reply = post_answer(parent, "math", q["id"], "999").json()
        results.append(reply)
    assert results[-1]["round_failed"] and "2 of 3" in results[-1]["message"]  # 2 right, but 3 were needed


# ---- reading: original short stories like a class worksheet -----------------
STORY = ("Maya's Lost Kite\n\nMaya had a bright red kite with a long yellow tail. On a windy Saturday she ran to the "
         "park with her little brother Leo. The kite rose higher and higher until it touched the clouds.\n\n"
         "Suddenly the string snapped! The kite floated away and landed in a tall oak tree. Maya felt "
         "disappointed and sat down on the grass.\n\nLeo had an idea. He asked the park ranger for help. The "
         "ranger used a long pole to free the kite. Maya hugged her brother and thanked the ranger with a big smile.")


def story_reply(passage=STORY):
    base = {"items": [], "groups": [], "sort_items": [], "source_quote": "", "source_url": ""}
    return {"title": "Maya's Lost Kite", "passage": passage, "source_title": "", "source_url": "", "questions": [
        {**base, "qtype": "choice", "prompt": "Where did the kite land?", "answer": "In a tall oak tree",
         "wrong_choices": ["On the roof", "In the pond"], "hint": "Read the second paragraph.",
         "explanation": "The kite landed in a tall oak tree.", "evidence": "landed in a tall oak tree"},
        {**base, "qtype": "order", "prompt": "Put these in the order they happened.", "answer": "",
         "wrong_choices": [], "items": ["The string snapped", "Leo asked the ranger", "The ranger freed the kite"],
         "hint": "", "explanation": "", "evidence": "He asked the park ranger for help"},
        {**base, "qtype": "choice", "prompt": "What color was Leo's hat?", "answer": "Blue",
         "wrong_choices": ["Green", "Red"], "hint": "", "explanation": "", "evidence": "Leo wore a blue hat"},
    ]}


def test_claude_writes_a_short_story_with_checked_questions(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    asked = []
    monkeypatch.setattr(lesson_app, "call_claude_story", lambda topic, count: asked.append((topic, count)) or story_reply())
    page = parent.get("/parent").text
    assert 'class="claude-form"' in page.split('action="/parent/passages/story"')[0][-120:]
    r = parent.post("/parent/passages/story", data={"csrf_token": csrf(parent), "topic": "a lost kite", "count": "5"})
    assert r.status_code == 303 and asked == [("a lost kite", 5)]
    page = parent.get("/parent").text
    assert "Lost Kite" in page and "Where did the kite land?" in page
    assert "What color was Leo" not in page  # its evidence is not in the story: dropped
    enable(parent, "reading")
    parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)})
    data = current(parent, "reading")
    assert data["passage"]["title"] == "Maya's Lost Kite" and "oak tree" in data["passage"]["body"]
    assert data["total"] == 2
    monkeypatch.setattr(lesson_app, "call_claude_story", lambda topic, count: story_reply("Too short."))
    assert parent.post("/parent/passages/story", data={"csrf_token": csrf(parent), "count": "4"}).status_code == 502
    assert parent.post("/parent/passages/story", data={"csrf_token": csrf(parent), "count": "12"}).status_code == 400


# ---- Time & Measurement (Common Core 3.MD) --------------------------------------
import measurement_bank  # noqa: E402
import questions as qlib_mod  # noqa: E402


def test_time_and_measurement_comes_with_checked_questions(client):
    with lesson_app.database() as c:
        rows = c.execute("select qtype, payload, status from questions where subject='measurement'").fetchall()
        cfg = c.execute("select title, active from mission_config where kind='measurement'").fetchone()
    assert len(rows) == len(measurement_bank.questions()) >= 50 and {r["status"] for r in rows} == {"approved"}
    assert {r["qtype"] for r in rows} >= {"entry", "choice", "set_clock"}
    pictures = {json.loads(r["payload"]).get("visual", {}).get("type") for r in rows}
    assert {"clock", "bar_graph", "area", "perimeter", "money"} <= pictures
    assert cfg["title"] == "Time & Measurement" and cfg["active"] == 0  # off until a parent turns it on
    assert "Time &amp; Measurement" not in client.get("/").text


def test_time_and_measurement_mission_round(parent):
    mission_form(parent, "measurement", title="Time & Measurement", days_present="1", days=list("0123456"))
    page = parent.get("/").text
    assert "Time &amp; Measurement" in page
    data = current(parent, "measurement")
    assert data["state"] == "question" and "answer" not in json.dumps(data["question"])
    reply = post_answer(parent, "measurement", data["question"]["id"],
                        right_answer("measurement", data["question"]["id"])).json()
    assert reply["correct"]


def test_time_answers_accept_a_leading_zero():
    payload = {"answer": "3:05"}
    assert qlib_mod.check("measurement", "entry", payload, "When does it end?", "03:05", 90)[0]
    assert qlib_mod.check("measurement", "entry", payload, "When does it end?", "3:05", 90)[0]
    assert not qlib_mod.check("measurement", "entry", payload, "When does it end?", "3:50", 90)[0]


# ---- a parent's own picture on a question -------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


def test_a_parent_can_add_their_own_picture_to_a_question(parent):
    data = {"csrf_token": csrf(parent), "subject": "math", "qtype": "choice", "prompt": "What does arrow 1 show?",
            "answer": "Evaporation", "wrong_choices": "Rain\nSnow"}
    r = parent.post("/parent/questions", data=data, files={"image": ("cycle.png", PNG, "image/png")})
    assert r.status_code == 303
    with lesson_app.database() as c:
        row = c.execute("select id, image from questions where prompt=?", (data["prompt"],)).fetchone()
    assert row["image"] and lesson_app.question_image_path(row["image"]).read_bytes() == PNG
    page = parent.get("/parent").text
    assert f'/parent/questions/{row["id"]}/image?f=' in page
    shown = parent.get(f'/parent/questions/{row["id"]}/image')
    assert shown.status_code == 200 and shown.content == PNG and shown.headers["content-type"] == "image/png"
    assert shown.headers["x-content-type-options"] == "nosniff"
    # replacing removes the old file; removing clears it
    old = row["image"]
    gif = b"GIF89a" + b"\0" * 20
    assert parent.post(f'/parent/questions/{row["id"]}/image', data={"csrf_token": csrf(parent)},
                       files={"image": ("x.gif", gif, "image/gif")}).status_code == 303
    assert not lesson_app.question_image_path(old).exists()
    assert parent.post(f'/parent/questions/{row["id"]}/image/remove', data={"csrf_token": csrf(parent)}).status_code == 303
    with lesson_app.database() as c:
        assert c.execute("select image from questions where id=?", (row["id"],)).fetchone()["image"] == ""


def test_only_real_pictures_are_accepted(parent):
    data = {"csrf_token": csrf(parent), "subject": "science", "qtype": "entry", "prompt": "Name it", "answer": "x"}
    for name, content in (("evil.svg", b"<svg onload='alert(1)'></svg>"), ("a.html", b"<html></html>"),
                          ("big.png", b"\x89PNG\r\n\x1a\n" + b"\0" * lesson_app.MAX_IMAGE_BYTES)):
        r = parent.post("/parent/questions", data=data, files={"image": (name, content, "image/png")})
        assert r.status_code == 400
    with lesson_app.database() as c:
        assert not c.execute("select 1 from questions where prompt='Name it'").fetchone()
    assert lesson_app.image_type(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"


def test_he_sees_the_picture_with_his_question(parent, client):
    retire_seed_questions(parent)
    data = {"csrf_token": csrf(parent), "subject": "math", "qtype": "entry", "prompt": "How many arrows?", "answer": "3"}
    parent.post("/parent/questions", data=data, files={"image": ("p.png", PNG, "image/png")})
    q = current(parent, "math")["question"]
    assert q["has_image"] is True
    r = parent.get("/round/math/image")
    assert r.status_code == 200 and r.content == PNG
    parent.post("/logout", data={"sign_out": "1"})
    with lesson_app.database() as c:
        qid = c.execute("select id from questions where prompt='How many arrows?'").fetchone()["id"]
    assert parent.get(f"/parent/questions/{qid}/image").status_code == 403  # the parent view needs the login
    parent.post("/parent/questions/1/delete", data={})  # (not logged in: refused)


# ---- public-domain stories: word for word, as printed -------------------------------
def test_word_for_word_allows_print_formatting_but_not_changes():
    source = ("THE LION AND THE MOUSE [Pg 12]\n\nA Lion lay asleep in the forest, his great head resting on his paws. "
              "A timid little Mouse came upon him unexpectedly, and in her fright and haste to get away, ran "
              "across the Lion's nose. Roused from his nap, the Lion laid his huge paw angrily on the tiny "
              "creature to kill her. [Illustration: The Lion and the Mouse] \"Spare me!\" begged the poor Mouse. "
              "\"Please let me go and some day I will surely repay you,\" she said to-day.")
    story = ("A Lion lay asleep in the forest, his great head resting on his paws. A timid little Mouse came upon "
             "him unexpectedly, and in her fright and haste to get away, ran across the Lion's nose. Roused from "
             "his nap, the Lion laid his huge paw angrily on the tiny creature to kill her. “Spare me!” "
             "begged the poor Mouse. “Please let me go and some day I will surely repay you,” she said today.")
    assert sources.copied_from(story, source)  # markers, curly quotes and "to-day" don't count as changes
    assert sources.copied_from("The Lion and the Mouse\n" + story, source, title="The Lion and the Mouse")
    assert not sources.copied_from(story.replace("timid little Mouse", "tiny brave Mouse"), source)
    assert not sources.copied_from(story.replace("his great head resting on his paws. ", ""), source)  # skipped words
    assert not sources.copied_from("A Lion lay asleep in the forest.", source)  # too short to count


def test_a_public_domain_copy_that_fails_gets_one_more_try(parent, sourcing, monkeypatch):
    sourcing["pages"] = {GUTENBERG_URL: {"title": "Aesop", "text": "THE LION AND THE MOUSE\n\n" + FABLE + " The end."}}
    question = {"qtype": "choice", "prompt": "Who was asleep?", "answer": "A Lion", "wrong_choices": ["A Mouse", "A Fox"],
                "items": [], "groups": [], "sort_items": [], "hint": "", "explanation": "",
                "evidence": "A Lion lay asleep in the forest", "source_quote": "", "source_url": GUTENBERG_URL}
    good = {"title": "The Lion and the Mouse", "source_title": "Aesop's Fables", "source_url": GUTENBERG_URL,
            "passage": FABLE, "questions": [question]}
    bad = {**good, "passage": FABLE.replace("timid little Mouse", "tiny brave Mouse")}
    notes = []
    replies = [bad, good]
    monkeypatch.setattr(lesson_app, "call_claude_sourced",
                        lambda subject, mode, topic, pages, count, note="": notes.append(note) or replies.pop(0))
    assert sourced(parent, subject="reading", mode="public_domain", topic="").status_code == 303
    assert notes[0] == "" and "failed Lesson Gate's check" in notes[1]


# ---- reading: one story a day, cycling --------------------------------------------
def test_one_story_a_day_and_they_cycle(parent, own_text_claude, monkeypatch):
    day = {"d": "2026-12-01"}
    monkeypatch.setattr(lesson_app, "today", lambda: day["d"])
    mission_form(parent, "reading", title="Reading", days_present="1", days=list("0123456"))
    for n, title in enumerate(("Story A", "Story B")):
        own_text(parent, subject="reading", title=title)
        parent.post(f"/parent/batches/{n + 1}/approve", data={"csrf_token": csrf(parent)})

    def story():
        return current(parent, "reading")["passage"]["title"]

    first = story()
    assert f"Today's story: <b>{first}</b>" in parent.get("/parent").text
    # failing the round keeps the same story for the rest of the day
    for _ in range(current(parent, "reading")["total"]):
        q = current(parent, "reading")["question"]
        reply = post_answer(parent, "reading", q["id"], "zzz").json()
        while not reply["advance"]:
            reply = post_answer(parent, "reading", q["id"], "zzz").json()
    assert reply["round_failed"] and story() == first
    seen = [first]
    for d in ("2026-12-02", "2026-12-03"):  # midnight: a new day, the next story
        day["d"] = d
        seen.append(story())
    assert seen[1] != seen[0] and seen[2] == seen[0]  # every story comes round before any repeats


# ---- night mode ------------------------------------------------------------------
from datetime import datetime as _dt  # noqa: E402

V1, V2, V3 = "aaaaaaaaaa1", "bbbbbbbbbb2", "ccccccccc_3"
NIGHT_LIST = (f"https://www.youtube.com/watch?v={V1}\nhttps://youtu.be/{V2}\n"
              f"https://www.youtube.com/watch?v={V3}&list=PLzzzzzzzzzzzzzzzzz")


def night_form(client, **extra):
    data = {"csrf_token": csrf(client), "enabled": "1", "start": "20:00", "end": "07:00", "playlist": NIGHT_LIST}
    data.update(extra)
    return client.post("/parent/night", data=data)


def at(clock, hour, minute=0, day=1):
    clock.t = _dt(2026, 12, day, hour, minute).timestamp()


def test_night_mode_follows_the_schedule(parent, clock):
    assert night_form(parent).status_code == 303
    for (hour, minute), night in (((19, 59), False), ((20, 0), True), ((23, 30), True), ((6, 59), True),
                                  ((7, 0), False), ((12, 0), False)):
        at(clock, hour, minute)
        with lesson_app.database() as c:
            assert lesson_app.in_night(c) is night, (hour, minute)
    at(clock, 21)
    page = parent.get("/").text
    assert "Good night, Sam" in page or "Good night," in page
    assert "youtube-nocookie.com/embed/" in page and 'data-night="1"' in page
    assert "'shield'" in page and "tabIndex = -1" in page  # he can't pause, skip or pick another video
    assert "controls=0" in page and "disablekb=1" in page and "fs=0" in page
    assert parent.get("/child/state").json()["night"] is True
    with lesson_app.database() as c:
        allowed = lesson_app.policy_document(c)["URLAllowlist"]
    assert "youtube-nocookie.com" in allowed and "youtube.com" not in allowed  # the player only, no browsing
    assert night_form(parent, enabled="").status_code == 303  # switched off
    with lesson_app.database() as c:
        assert not lesson_app.in_night(c)


def test_bedtime_closes_rewards_and_games(parent, clock, steam, monkeypatch):
    monkeypatch.setattr(lesson_app, "pause_game_on_pc", lambda key: None)
    at(clock, 19)
    add_game(parent)
    complete_all(parent)
    night_form(parent)
    assert parent.post("/play/1").status_code == 200
    at(clock, 20, 1)
    reply = beat(parent, clock, steam=True)
    assert reply["action"] == "stop" and reply["say"].startswith("It's bedtime")
    assert parent.post("/play/1").status_code == 403
    assert "bedtime" in parent.post("/play/1").text
    assert parent.get("/youtube-kids").status_code == 403


def test_a_parent_can_start_or_skip_night_mode(parent, clock):
    night_form(parent)
    at(clock, 15)
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "start"})
    with lesson_app.database() as c:
        assert lesson_app.in_night(c)
    at(clock, 7, 0, day=2)  # it ends in the morning like a scheduled night
    with lesson_app.database() as c:
        assert not lesson_app.in_night(c)
    at(clock, 21, 0, day=2)
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "skip"})
    with lesson_app.database() as c:
        assert not lesson_app.in_night(c)
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "schedule"})
    with lesson_app.database() as c:
        assert lesson_app.in_night(c)
    assert "Night mode is on" in parent.get("/parent").text


def test_night_videos_are_shuffled_and_checked(parent, monkeypatch):
    urls = {lesson_app.night_embed_url(NIGHT_LIST) for _ in range(40)}
    firsts = {u.split("/embed/")[1][:11] for u in urls}
    assert firsts == {V1, V2, V3}  # a random one first
    for url in urls:
        order = url.split("playlist=")[1].split("&")[0].split(",")
        assert sorted(order) == sorted([V1, V2, V3])  # then the others, so one ends and another plays
    playlist = lesson_app.night_embed_url("https://www.youtube.com/playlist?list=PLabcdefghijk123")
    assert "videoseries?list=PLabcdefghijk123" in playlist
    assert lesson_app.night_embed_url("") == ""
    r = night_form(parent, playlist=f"https://youtu.be/{V1}\nnot a link")
    assert r.status_code == 400 and "Line 2" in r.text
    assert night_form(parent, start="25:00").status_code == 400
    assert night_form(parent, end="20:00").status_code == 400


# ---- screen sleep -------------------------------------------------------------------
def test_screen_may_sleep_only_on_the_lesson_gate_screen(parent, clock, steam):
    reply = beat(parent, clock)
    assert reply["screen_sleep_after"] == 1800 and reply["screen_sleep_ok"] is True
    parent.post("/parent/screen-sleep", data={"csrf_token": csrf(parent), "minutes": "45"})
    assert beat(parent, clock)["screen_sleep_after"] == 2700
    assert parent.post("/parent/screen-sleep", data={"csrf_token": csrf(parent), "minutes": "999"}).status_code == 400
    add_game(parent)
    complete_all(parent)
    parent.post("/play/1")
    assert beat(parent, clock, steam=True)["screen_sleep_ok"] is False  # a controller doesn't count as input
    with lesson_app.database() as c:
        lesson_app.end_session(c, "test")
        lesson_app.set_setting(c, "maintenance_until", str(clock.t + 600))
    assert beat(parent, clock)["screen_sleep_ok"] is False


def test_guard_puts_the_screen_to_sleep_and_wakes_it(tmp_path, monkeypatch):
    guard = load_guard("guard_sleep", tmp_path)
    flag = tmp_path / "idle"
    monkeypatch.setattr(guard, "IDLE_FLAG", flag)
    monkeypatch.setattr(guard.shutil, "which", lambda name: "/usr/bin/" + name)
    calls = []
    monkeypatch.setattr(guard.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    ok = {"screen_sleep_after": 1800, "screen_sleep_ok": True}
    guard.manage_screen(ok)  # in use: nothing
    flag.write_text(str(time.time() - 1000))
    guard.manage_screen(ok)  # quiet, but not long enough
    assert calls == []
    flag.write_text(str(time.time() - 1900))
    guard.manage_screen(ok)
    guard.manage_screen(ok)  # once
    assert calls == [["wlopm", "--off", "*"]]
    guard.manage_screen({"screen_sleep_after": 1800, "screen_sleep_ok": False})  # e.g. night time started
    assert calls[-1] == ["wlopm", "--on", "*"]
    flag.write_text(str(time.time() - 1900))
    guard.manage_screen({"screen_sleep_after": 0, "screen_sleep_ok": True})  # 0 = never
    assert len(calls) == 2
    guard.manage_screen(ok)
    flag.unlink()  # a key press: swayidle wakes the screen and clears the mark
    guard.manage_screen(ok)
    assert guard._screen["off"] is False


def test_he_can_turn_the_night_video_off_until_the_morning(parent, clock):
    night_form(parent)
    at(clock, 21)
    assert 'data-on="1"' in parent.get("/").text
    assert beat(parent, clock)["screen_sleep_ok"] is False  # the video is playing
    assert parent.post("/night/video", json={"on": False}).json() == {"on": False}
    assert 'data-on="0"' in parent.get("/").text  # stays off after a reload
    assert beat(parent, clock)["screen_sleep_ok"] is True  # dark and silent: the screen may sleep too
    parent.post("/night/video", json={"on": True})
    assert 'data-on="1"' in parent.get("/").text
    parent.post("/night/video", json={"on": False})
    at(clock, 21, day=2)  # the next night starts with the video on again
    assert 'data-on="1"' in parent.get("/").text
    at(clock, 12, day=3)
    assert parent.post("/night/video", json={"on": False}).status_code == 409  # only at night


# ---- morning and evening routines ------------------------------------------------
def test_the_morning_routine_shows_until_he_has_ticked_everything(parent, clock):
    at(clock, 6, 30)
    page = parent.get("/").text
    assert "Good morning" in page and 'data-routine="morning"' in page and "Brush your teeth" in page
    assert parent.get("/child/state").json()["routine"] == "morning"
    assert beat(parent, clock)["screen_sleep_ok"] is False  # it stays on screen as a reminder
    items = lesson_app.ROUTINES["morning"]["items"]
    for item in items[:-1]:
        assert parent.post("/routine/morning/check", json={"item": item, "done": True}).json()["complete"] is False
    assert parent.post("/routine/morning/check", json={"item": "Fly a kite", "done": True}).status_code == 400
    reply = parent.post("/routine/morning/check", json={"item": items[-1], "done": True}).json()
    assert reply["complete"] is True
    assert "data-routine" not in parent.get("/").text  # his usual screen is back
    today_tab = parent.get("/parent").text
    assert "Morning routine" in today_tab and "all done at 06:30" in today_tab
    at(clock, 6, 30, day=2)  # a new day: the ticks are gone
    assert 'data-routine="morning"' in parent.get("/").text


def test_routines_only_show_in_their_time_and_come_before_night(parent, clock):
    at(clock, 12)
    assert "data-routine" not in parent.get("/").text
    night_form(parent)  # night from 20:00; the evening routine is 20:00 to 21:00
    at(clock, 20, 15)
    page = parent.get("/").text
    assert 'data-routine="evening"' in page and "Good evening" in page
    for item in lesson_app.ROUTINES["evening"]["items"]:
        parent.post("/routine/evening/check", json={"item": item, "done": True})
    assert 'data-night="1"' in parent.get("/").text  # then the night screen
    at(clock, 8, 0, day=2)  # the morning routine has ended
    assert "data-routine" not in parent.get("/").text


def test_a_parent_sets_the_routines(parent, clock):
    data = {"csrf_token": csrf(parent), "enabled": "1", "start": "06:30", "end": "07:45",
            "items": "Make the bed\nFeed the cat\n\nMake the bed"}
    assert parent.post("/parent/routine/morning", data=data).status_code == 303
    at(clock, 7)
    page = parent.get("/").text
    assert "Feed the cat" in page and "Get dressed" not in page and page.count('data-item=') == 2
    assert parent.post("/parent/routine/morning", data={**data, "end": "06:00"}).status_code == 400
    assert parent.post("/parent/routine/morning", data={**data, "items": ""}).status_code == 400
    assert parent.post("/parent/routine/morning", data={**data, "enabled": ""}).status_code == 303
    assert "data-routine" not in parent.get("/").text  # switched off
    assert parent.post("/parent/routine/lunch", data=data).status_code == 404


# ---- bedtime warning -------------------------------------------------------------
def test_ten_minutes_before_bedtime_he_hears_a_warning_once(parent, clock):
    night_form(parent)
    at(clock, 19, 45)
    assert "announce" not in beat(parent, clock, seconds=0)
    at(clock, 19, 51)
    assert beat(parent, clock, seconds=0)["announce"] == "Ten minutes until bedtime."
    assert "announce" not in beat(parent, clock, seconds=30)  # once a night
    at(clock, 19, 52, day=2)
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "skip"})  # no night tonight
    assert "announce" not in beat(parent, clock, seconds=0)


def test_guard_says_what_lesson_gate_announces(tmp_path, monkeypatch):
    guard = load_guard("guard_announce", tmp_path)
    said = []
    monkeypatch.setattr(guard, "say", said.append)
    monkeypatch.setattr(guard, "processes", lambda: [])
    monkeypatch.setattr(guard, "steamlink_running", lambda procs=None: False)
    monkeypatch.setattr(guard, "manage_screen", lambda reply: None)
    monkeypatch.setattr(guard, "heartbeat", lambda steam: {"action": "none", "announce": "Ten minutes until bedtime."})
    guard.beat_once()
    assert said == ["Ten minutes until bedtime."]


# ---- stars, streaks and routine rewards ------------------------------------------
def test_stars_and_streaks_add_up(parent, clock, monkeypatch):
    day = {"d": "2026-12-01"}
    monkeypatch.setattr(lesson_app, "today", lambda: day["d"])
    with lesson_app.database() as c:
        for d, status in (("2026-11-27", "complete"), ("2026-11-28", "complete"), ("2026-11-29", "pending"),
                          ("2026-11-30", "complete")):
            c.execute("insert into missions(day, kind, title, status) values(?,?,?,?)", (d, "math", "Math", status))
        c.execute("insert into answer_log(question_id, subject, day, result, ts) values(1,'math','2026-11-30','first','x')")
    with lesson_app.database() as c:
        summary = lesson_app.progress_summary(c)
    assert summary["streak"] == 1 and summary["best_streak"] == 2  # yesterday done; today can still be finished
    assert summary["stars"] == 1 + 5 * 3
    complete_all(parent)  # today: every mission done
    with lesson_app.database() as c:
        summary = lesson_app.progress_summary(c)
    assert summary["streak"] == 2
    page = parent.get("/").text
    assert "2 days in a row" in page and f"&#11088; {summary['stars']}" in page


def test_a_finished_routine_earns_reward_minutes(parent, clock, monkeypatch):
    monkeypatch.setattr(lesson_app, "today", lambda: _dt.fromtimestamp(clock.t).date().isoformat())
    at(clock, 6, 30)
    with lesson_app.database() as c:
        before = lesson_app.budget_seconds(c)
    for item in lesson_app.ROUTINES["morning"]["items"]:
        reply = parent.post("/routine/morning/check", json={"item": item, "done": True}).json()
    assert reply["reward"] == "+5 minutes of reward time today!"
    with lesson_app.database() as c:
        assert lesson_app.budget_seconds(c) == before + 300
    parent.post("/routine/morning/check", json={"item": lesson_app.ROUTINES["morning"]["items"][0], "done": False})
    reply = parent.post("/routine/morning/check", json={"item": lesson_app.ROUTINES["morning"]["items"][0], "done": True}).json()
    assert reply["reward"] == ""  # once a day
    at(clock, 20, 30)
    for item in lesson_app.ROUTINES["evening"]["items"]:
        reply = parent.post("/routine/evening/check", json={"item": item, "done": True}).json()
    assert reply["reward"] == "+5 minutes of reward time tomorrow!"
    tomorrow = (_dt(2026, 12, 1) + __import__("datetime").timedelta(days=1)).date().isoformat()
    with lesson_app.database() as c:
        assert lesson_app.earned_minutes(c, tomorrow) == 5
        assert lesson_app.progress_summary(c)["stars"] >= 6  # 3 per routine


# ---- skills map ----------------------------------------------------------------------
def test_skills_map_groups_by_standard_and_rates_him(parent):
    with lesson_app.database() as c:
        clock_ids = [r["id"] for r in c.execute(
            "select id, payload from questions where subject='measurement'").fetchall()
            if json.loads(r["payload"]).get("standard", "").startswith("3.MD.A.1")]
        for qid in clock_ids[:3]:
            lesson_app.record_result(c, qid, "missed")
        skills = lesson_app.skills_map(c)
    by_code = {s["code"]: s for s in skills}
    assert by_code["3.MD.A.1"]["status"] == "Needs practice" and by_code["3.MD.A.1"]["rate"] == 0
    assert by_code["Spelling"]["status"] == "Not started"
    assert skills[0]["status"] == "Needs practice"  # the ones to work on come first
    page = parent.get("/parent").text
    assert 'id="skills"' in page and "3.MD.A.1" in page and "Needs practice" in page


# ---- story pictures -------------------------------------------------------------------
LION_PAGE = f"""<html><body><img src="/icons/logo.png" width="32" height="32">
<h2>THE LION AND THE MOUSE</h2><p><img src="images/lion.jpg" alt="The lion"></p>
<p>{FABLE}</p><h2>THE FOX AND THE GRAPES</h2><img src="images/fox.jpg"><p>A Fox one day spied ...</p></body></html>"""


def test_the_picture_printed_with_a_story_is_found():
    url = "https://www.gutenberg.org/files/1/1-h/1-h.htm"
    found = sources.story_pictures(LION_PAGE, url, FABLE)
    assert found[0] == "https://www.gutenberg.org/files/1/1-h/images/lion.jpg"  # just before the story
    assert all("logo" not in u and "fox" not in u for u in found)  # not an icon, not the next story's picture
    assert sources.story_pictures(LION_PAGE, url, "Words that are not on this page at all, not one bit of them.") == []


def test_a_public_domain_story_gets_its_picture(parent, sourcing, monkeypatch):
    sourcing["pages"] = {GUTENBERG_URL: {"title": "Aesop", "text": "THE LION AND THE MOUSE\n\n" + FABLE}}
    question = {"qtype": "choice", "prompt": "Who was asleep?", "answer": "A Lion", "wrong_choices": ["A Mouse", "A Fox"],
                "items": [], "groups": [], "sort_items": [], "hint": "", "explanation": "",
                "evidence": "A Lion lay asleep in the forest", "source_quote": "", "source_url": GUTENBERG_URL}
    sourcing["result"] = {"title": "The Lion and the Mouse", "source_title": "Aesop", "source_url": GUTENBERG_URL,
                          "passage": FABLE, "questions": [question]}
    fetched = []

    def fetch(url, limit, timeout=15):
        fetched.append(url)
        if url == GUTENBERG_URL:
            return LION_PAGE.encode(), url
        return b"\xff\xd8\xff\xe0" + b"\0" * 50, url

    monkeypatch.setattr(lesson_app, "fetch_limited", fetch)
    assert sourced(parent, subject="reading", mode="public_domain", topic="").status_code == 303
    with lesson_app.database() as c:
        image = c.execute("select image from passages order by id desc limit 1").fetchone()["image"]
    assert image and fetched[0] == GUTENBERG_URL and fetched[1].endswith("images/lion.jpg")
    assert "Change the story picture" in parent.get("/parent").text


def test_a_parent_adds_a_picture_to_a_story_and_he_sees_it(parent, own_text_claude):
    enable(parent, "science")
    own_text(parent)
    parent.post("/parent/batches/1/approve", data={"csrf_token": csrf(parent)})
    with lesson_app.database() as c:
        pid = c.execute("select id from passages").fetchone()["id"]
    r = parent.post(f"/parent/passages/{pid}/image", data={"csrf_token": csrf(parent)},
                    files={"image": ("frog.png", PNG, "image/png")})
    assert r.status_code == 303
    assert current(parent, "science")["passage"]["has_image"] is True
    assert parent.get("/round/science/passage-image").content == PNG
    parent.post(f"/parent/passages/{pid}/image/remove", data={"csrf_token": csrf(parent)})
    assert current(parent, "science")["passage"]["has_image"] is False


# ---- this week at school ---------------------------------------------------------------
def test_the_class_newsletter_becomes_draft_sets(parent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    asked = []
    monkeypatch.setattr(lesson_app, "call_claude_week_topics",
                        lambda text, subjects: asked.append(subjects) or {"math": "telling time to the minute",
                                                                          "spelling": "words with -ight"})

    def batch(subject, notes, images, count):
        assert "this week at school" in notes.lower()
        return [{"qtype": "entry", "prompt": f"{subject} question {i}", "answer": str(i), "wrong_choices": [],
                 "items": [], "groups": [], "sort_items": [], "hint": "", "explanation": ""} for i in range(count)]

    monkeypatch.setattr(lesson_app, "call_claude_batch", batch)
    r = parent.post("/parent/school-week", data={"csrf_token": csrf(parent), "count": "4",
                                                 "text": "This week in math we tell time. Spelling: light, night."})
    assert r.status_code == 303 and asked[0][:3] == ["math", "typing", "spelling"]
    with lesson_app.database() as c:
        drafts = {r["subject"]: r["n"] for r in c.execute(
            "select subject, count(*) n from questions where status='draft' group by subject")}
    assert drafts == {"math": 4, "spelling": 4}
    assert parent.post("/parent/school-week", data={"csrf_token": csrf(parent), "text": "hi"}).status_code == 400
    page = parent.get("/parent").text
    assert 'class="claude-form"' in page.split('action="/parent/school-week"')[0][-120:]


# ---- phone alerts and "more time?" requests -------------------------------------------
@pytest.fixture
def phone(monkeypatch):
    sent = []
    monkeypatch.setattr(lesson_app, "send_phone_alert",
                        lambda server, topic, title, message, click="": sent.append((topic, title, message, click)) or True)
    # alerts go out in a thread: run it at once
    monkeypatch.setattr(lesson_app.threading, "Thread",
                        lambda target, args, daemon: NS(start=lambda: target(*args)))
    return sent


def alerts_on(client, kinds=tuple(lesson_app.ALERT_KINDS)):
    return client.post("/parent/alerts", data={"csrf_token": csrf(client), "enabled": "1",
                                               "server": "https://ntfy.sh", "kinds": list(kinds)})


def test_phone_alerts_for_missions_and_time(parent, clock, phone):
    assert alerts_on(parent).status_code == 303
    with lesson_app.database() as c:
        topic = lesson_app.alert_settings(c)["topic"]
    assert topic.startswith("lessongate-") and len(topic) > 30 and topic in parent.get("/parent").text
    complete_all(parent)
    assert [s[1] for s in phone] == ["Missions done"]
    assert phone[0][0] == topic and phone[0][3].endswith("/parent#today")
    assert "Sam" not in phone[0][2] and "Buddy" not in phone[0][2]  # never his name
    set_minutes(parent, 1)
    with lesson_app.database() as c:
        lesson_app.start_session(c, "youtube", "YouTube")
    for _ in range(6):
        if beat(parent, clock)["action"] == "stop":
            break
    assert phone[-1][1] == "Time is up"
    parent.post("/parent/alerts/test", data={"csrf_token": csrf(parent)})
    assert phone[-1][1] == "Lesson Gate test"


def test_he_can_ask_for_more_time_and_a_parent_answers(parent, clock, phone):
    alerts_on(parent)
    complete_all(parent)
    set_minutes(parent, 1)
    with lesson_app.database() as c:
        lesson_app.start_session(c, "youtube", "YouTube")
    for _ in range(6):
        if beat(parent, clock)["action"] == "stop":
            break
    assert "Ask a parent for 15 more minutes" in parent.get("/").text
    r = parent.post("/request-time").json()
    assert r["status"] == "pending" and phone[-1][1] == "More time?"
    assert parent.post("/request-time").json()["message"].startswith("You already asked")
    assert "He's asking for 15 more minutes" in parent.get("/parent").text
    with lesson_app.database() as c:
        before = lesson_app.remaining_seconds(c)
    parent.post("/parent/time-request", data={"csrf_token": csrf(parent), "answer": "yes"})
    with lesson_app.database() as c:
        assert lesson_app.remaining_seconds(c) == before + 15 * 60
    assert "He's asking" not in parent.get("/parent").text
    assert parent.post("/parent/time-request", data={"csrf_token": csrf(parent), "answer": "no"}).status_code == 409


def test_alerts_stay_quiet_when_off_and_say_when_he_is_stuck(parent, clock, phone):
    complete_all(parent)
    assert phone == []  # not switched on
    assert parent.post("/request-time").status_code == 409
    with lesson_app.database() as c:
        lesson_app.alert(c, "stuck", "x", "y")
    assert phone == []
    alerts_on(parent, kinds=["stuck"])
    with lesson_app.database() as c:
        lesson_app.alert(c, "done", "x", "y")
        lesson_app.alert(c, "stuck", "Stuck", "z")
    assert [s[1] for s in phone] == ["Stuck"]


# ---- text-message alerts through Bird ----------------------------------------------
def bird_on(client, **extra):
    data = {"csrf_token": csrf(client), "enabled": "1", "method": "bird", "kinds": list(lesson_app.ALERT_KINDS),
            "bird_key": "bk_us1_secretkey1234", "bird_from": "+1 (888) 555-0123",
            "phones": "(555) 123-4567, +15559876543", "server": "https://ntfy.sh"}
    data.update(extra)
    return client.post("/parent/alerts", data=data)


def test_alerts_go_out_as_text_messages_through_bird(parent, monkeypatch):
    import io
    sent = []

    def urlopen(request, timeout):
        sent.append((request.full_url, dict(request.header_items()), json.loads(request.data)))
        return io.BytesIO(b'{"id": "m1"}')

    monkeypatch.setattr(lesson_app.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(lesson_app.threading, "Thread", lambda target, args, daemon: NS(start=lambda: target(*args)))
    assert bird_on(parent).status_code == 303
    page = parent.get("/parent").text
    assert "bk_us1_secretkey1234" not in page and "…1234" in page  # never shown again in full
    complete_all(parent)
    assert len(sent) == 2  # one per phone number
    url, headers, body = sent[0]
    assert url == "https://us1.platform.bird.com/v1/sms/messages"  # the region comes from the key
    assert headers["Authorization"] == "Bearer bk_us1_secretkey1234" and headers["Idempotency-key"]
    assert body["to"] == "+15551234567" and body["from"] == "+18885550123" and body["category"] == "transactional"
    assert body["text"].startswith("Lesson Gate: Missions done.")
    assert bird_on(parent, bird_key="").status_code == 303  # an empty box keeps the saved key
    with lesson_app.database() as c:
        assert lesson_app.alert_settings(c)["bird_key"] == "bk_us1_secretkey1234"
    assert lesson_app.bird_base("bk_eu1_x") == "https://eu1.platform.bird.com"


def test_bird_settings_are_checked_and_errors_are_explained(parent, monkeypatch):
    assert bird_on(parent, phones="555-1234").status_code == 400
    assert bird_on(parent, bird_key="sk_wrong").status_code == 400
    bird_on(parent)
    import io
    for status, body, says in ((401, b'{"error": {"code": "Unauthorized", "message": "bad key"}}', "Create a new key in Bird"),
                               (402, b"{}", "no balance"),
                               (422, b'{"error": {"code": "SMSDestinationNotEnabled"}}', "switched off in Bird")):
        def refuse(request, timeout, status=status, body=body):
            raise lesson_app.urllib.error.HTTPError(request.full_url, status, "x", {}, io.BytesIO(body))

        monkeypatch.setattr(lesson_app.urllib.request, "urlopen", refuse)
        parent.post("/parent/alerts/test", data={"csrf_token": csrf(parent)})
        assert says in parent.get("/parent").text, says


# ---- Nintendo Switch ------------------------------------------------------------------------
@pytest.fixture
def nintendo(monkeypatch):
    """A stand-in for Nintendo's servers: one console with its own daily limit, which Lesson Gate never changes."""
    state = {"played": 0, "limit": 120, "extra": 0, "calls": []}

    def console():
        return {"id": "DEV1", "name": "Switch", "model": "Switch", "played": state["played"],
                "limit": state["limit"], "extra": state["extra"], "suspends": False}

    def grant(token, timezone, device_id, minutes):
        state["calls"].append(("grant", token, device_id, minutes))
        state["extra"] += minutes
        return console()

    monkeypatch.setattr(lesson_app.switch_control, "start_login", lambda: ("https://accounts.nintendo.com/x", "verif"))
    monkeypatch.setattr(lesson_app.switch_control, "finish_login",
                        lambda verifier, link: state["calls"].append(("login", verifier)) or "session-token-xyz")
    monkeypatch.setattr(lesson_app.switch_control, "devices", lambda token, tz: [console()])
    monkeypatch.setattr(lesson_app.switch_control, "grant", grant)
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)  # his taps come from the kiosk on the Pi
    return state


def connect_switch(client):
    client.post("/parent/switch/login/start", data={"csrf_token": csrf(client)})
    r = client.post("/parent/switch/login/finish", data={"csrf_token": csrf(client),
                                                        "link": "npf54789befb391a838://auth#session_token_code=abc"})
    assert r.status_code == 303
    return client.post("/parent/switch/settings", data={"csrf_token": csrf(client), "enabled": "1",
                                                         "device": "DEV1", "timezone": "America/Chicago"})


def test_connecting_the_switch_keeps_the_login_on_the_pi(parent, nintendo):
    assert "Start Nintendo sign-in" in parent.get("/parent").text
    assert connect_switch(parent).status_code == 303
    assert ("login", "verif") in nintendo["calls"]
    page = parent.get("/parent").text
    assert "session-token-xyz" not in page and "Check the Switch now" in page
    r = parent.post("/parent/switch/login/finish", data={"csrf_token": csrf(parent), "link": "https://evil.example"})
    assert r.status_code == 400
    nintendo["played"] = 35
    parent.post("/parent/switch/check", data={"csrf_token": csrf(parent)})
    page = parent.get("/parent").text
    assert "played today: 35 min" in page and "its own limit: 120 min" in page
    assert not [x for x in nintendo["calls"] if x[0] == "grant"]  # checking never changes the Switch


def test_he_moves_reward_time_to_his_switch_as_extra_time(parent, nintendo):
    connect_switch(parent)
    assert 'id="tile-switch"' not in parent.get("/").text  # missions not done: no tile
    assert parent.post("/switch/grant", json={"minutes": 15}).status_code == 403
    complete_all(parent)
    assert 'id="tile-switch"' in parent.get("/").text
    page = parent.get("/?m=switch").text
    assert 'data-switch-minutes="15"' in page and 'data-switch-minutes="30"' in page
    assert 'data-switch-minutes="45"' in page and "All 45 min" in page  # all he has left
    assert 'data-switch-minutes="60"' not in page  # more than he has
    r = parent.post("/switch/grant", json={"minutes": 30})
    assert r.status_code == 200 and "30 more minutes" in r.json()["message"]
    assert nintendo["calls"][-1] == ("grant", "session-token-xyz", "DEV1", 30)
    with lesson_app.database() as c:
        assert lesson_app.remaining_seconds(c) == 15 * 60  # taken out of his reward time
        assert lesson_app.switch_given_today(c) == 30
    assert nintendo["limit"] == 120  # the Switch's own allotment is untouched
    assert parent.post("/switch/grant", json={"minutes": 30}).status_code == 400  # only 15 left
    for bad in ({"minutes": "15"}, {"minutes": 0}, {"minutes": True}, {}):
        assert parent.post("/switch/grant", json=bad).status_code == 400
    assert parent.post("/switch/grant", json={"minutes": 15}).status_code == 200
    page = parent.get("/").text
    assert "Time's up for today" in page and 'id="tile-switch"' not in page
    assert parent.post("/switch/grant", json={"minutes": 1}).status_code == 403
    assert "moved 30 minutes of reward time to his Nintendo Switch" in parent.get("/parent").text


def test_grounded_night_or_switch_off_hide_the_tile(parent, nintendo):
    connect_switch(parent)
    complete_all(parent)
    parent.post("/parent/rewards", data={"action": "ground", "days": "", "csrf_token": csrf(parent)})
    assert 'id="tile-switch"' not in parent.get("/").text
    assert parent.post("/switch/grant", json={"minutes": 15}).status_code == 403
    parent.post("/parent/rewards", data={"action": "unground", "csrf_token": csrf(parent)})
    assert 'id="tile-switch"' in parent.get("/").text
    night_form(parent, start="00:00", end="23:59")
    assert parent.post("/switch/grant", json={"minutes": 15}).status_code == 403
    night_form(parent, enabled="")
    parent.post("/parent/switch/settings", data={"csrf_token": csrf(parent), "device": "DEV1", "timezone": ""})
    assert 'id="tile-switch"' not in parent.get("/").text
    assert parent.post("/switch/grant", json={"minutes": 15}).status_code == 409
    assert not [x for x in nintendo["calls"] if x[0] == "grant"]


def test_the_switch_grant_is_local_only(parent, nintendo, monkeypatch):
    connect_switch(parent)
    complete_all(parent)
    monkeypatch.setattr(lesson_app, "is_local", lambda request: False)
    assert parent.post("/switch/grant", json={"minutes": 15}).status_code == 403


def test_nintendo_trouble_takes_no_reward_time(parent, nintendo, monkeypatch):
    connect_switch(parent)
    complete_all(parent)

    def fail(*args):
        raise lesson_app.switch_control.SwitchError("Couldn't add time to the Switch (timeout).")

    monkeypatch.setattr(lesson_app.switch_control, "grant", fail)
    r = parent.post("/switch/grant", json={"minutes": 15})
    assert r.status_code == 502 and "Ask a parent" in r.json()["detail"]
    with lesson_app.database() as c:
        assert lesson_app.remaining_seconds(c) == 45 * 60
    assert "add time to the Switch" in parent.get("/parent").text
    parent.post("/parent/switch/disconnect", data={"csrf_token": csrf(parent)})
    assert "Start Nintendo sign-in" in parent.get("/parent").text
    assert 'id="tile-switch"' not in parent.get("/").text


def test_switch_module_explains_a_missing_library(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_nintendo(name, *args, **kwargs):
        if name.startswith("pynintendoparental"):
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_nintendo)
    with pytest.raises(lesson_app.switch_control.SwitchError, match="update.sh"):
        lesson_app.switch_control.devices("t", "America/Chicago")


# ---- Times Tables -------------------------------------------------------------------------------
import facts_bank  # noqa: E402
import words_bank  # noqa: E402


def test_times_tables_come_with_all_100_facts_and_start_off(client):
    with lesson_app.database() as c:
        rows = c.execute("select prompt, payload, status from questions where subject='facts'").fetchall()
        cfg = c.execute("select title, active, round_size, round_pass from mission_config where kind='facts'").fetchone()
    assert len(rows) == 100 and {r["status"] for r in rows} == {"approved"}
    for r in rows:
        a, b = facts_bank.fact_of(r["prompt"])
        assert json.loads(r["payload"])["answer"] == str(a * b)
    assert tuple(cfg) == ("Times Tables", 0, 10, 9)
    assert "Times Tables" not in client.get("/").text
    assert facts_bank.fact_of("7 x 8 = ?") == (7, 8) and facts_bank.fact_of("11 × 2 = ?") is None


def test_times_tables_round_and_grid(parent):
    mission_form(parent, "facts", title="Times Tables", days_present="1", days=list("0123456"))
    page = parent.get("/?m=facts").text
    assert "Times Tables" in page and 'class="facts-grid"' in page and "Not yet: 100" in page
    data = current(parent, "facts")
    assert data["total"] == 10 and "answer" not in json.dumps(data["question"])
    first = data["question"]["id"]
    assert post_answer(parent, "facts", first, right_answer("facts", first)).json()["correct"]
    second = current(parent, "facts")["question"]["id"]
    post_answer(parent, "facts", second, "1000")  # wrong, then right: not right the first time
    post_answer(parent, "facts", second, right_answer("facts", second))
    with lesson_app.database() as c:
        grid = lesson_app.facts_grid(c)
    assert grid["counts"]["learning"] == 1 and grid["counts"]["missed"] == 1 and grid["counts"]["new"] == 98
    page = parent.get("/?m=facts").text
    assert "Learning: 1" in page and "Needs practice: 1" in page
    # the grid never shows the products
    with lesson_app.database() as c:
        prompt = c.execute("select prompt from questions where id=?", (first,)).fetchone()[0]
    assert f'title="{prompt.split(" =")[0]}: Learning"' in page
    assert "Times tables" in parent.get("/parent").text


def test_a_fact_turns_green_after_two_first_try_days(client):
    with lesson_app.database() as c:
        qid = c.execute("select id from questions where subject='facts' and prompt='6 × 7 = ?'").fetchone()[0]
        lesson_app.record_result(c, qid, "first")
        lesson_app.record_result(c, qid, "first")
        grid = lesson_app.facts_grid(c)
    assert grid["rows"][5][6]["state"] == "known" and grid["counts"]["known"] == 1


# ---- Word of the day ----------------------------------------------------------------------------
def test_word_of_the_day_card_and_its_voice(parent, monkeypatch):
    monkeypatch.setattr(lesson_app, "today", lambda: "2030-01-07")  # a Monday
    word = words_bank.word_for("2030-01-07")
    page = parent.get("/").text
    assert "Word of the day" in page and word["word"] in page and word["meaning"] in page
    assert "Word quiz" not in page  # only Friday to Sunday
    said = []
    monkeypatch.setattr(lesson_app, "speech_available", lambda: True)
    monkeypatch.setattr(lesson_app, "synthesize", lambda text, slow=False: said.append(text) or b"RIFF")
    assert parent.get("/word/speak").status_code == 200 and said[0].startswith(word["word"] + ".")
    assert parent.get("/word/quiz").json()["done"] is True  # nothing to quiz on Monday
    parent.post("/parent/word-of-day", data={"csrf_token": csrf(parent)})
    assert "Word of the day" not in parent.get("/").text
    assert parent.get("/word/speak").status_code == 404


def test_friday_word_quiz_gives_stars_once(parent, monkeypatch):
    monkeypatch.setattr(lesson_app, "today", lambda: "2030-01-11")  # Friday
    week = [words_bank.word_for(f"2030-01-{d:02d}") for d in (7, 8, 9, 10)]
    page = parent.get("/").text
    assert "Word quiz: 4 to go" in page
    quiz_page = parent.get("/?m=words").text
    assert 'id="word-quiz"' in quiz_page and week[0]["meaning"] not in quiz_page.split('id="word-quiz"')[1]
    stars = parent.get("/parent").text
    for n, word in enumerate(week):
        q = parent.get("/word/quiz").json()
        assert q["word"] == word["word"] and q["number"] == n + 1 and word["meaning"] in q["choices"]
        assert len(q["choices"]) == 3 and "answer" not in q
        assert q == parent.get("/word/quiz").json()  # reloading shows the same choices in the same order
        pick = word["meaning"] if n < 3 else next(x for x in q["choices"] if x != word["meaning"])
        reply = parent.post("/word/quiz", json={"word": q["word"], "choice": pick}).json()
        assert reply["right"] is (n < 3) and reply["meaning"] == word["meaning"]
    assert parent.post("/word/quiz", json={"word": week[0]["word"], "choice": week[0]["meaning"]}).status_code == 409
    assert parent.get("/word/quiz").json() == {"done": True, "right": 3, "total": 4}
    assert "Word quiz done: 3 of 4" in parent.get("/").text
    with lesson_app.database() as c:
        assert lesson_app.progress_summary(c)["stars"] == 3
    assert stars  # (the dashboard rendered before the quiz)


# ---- Star goals ---------------------------------------------------------------------------------
def give_stars(n):
    with lesson_app.database() as c:
        for _ in range(n):
            c.execute("insert into answer_log(question_id, subject, day, result, ts) values(0,'math',?, 'first', '')",
                      (lesson_app.today(),))


def test_star_goal_flow(parent, phone, monkeypatch):
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)  # his taps come from the kiosk
    alerts_on(parent, kinds=("goal",))
    assert "Pick a star goal" not in parent.get("/").text  # no goals yet
    parent.post("/parent/goals", data={"csrf_token": csrf(parent), "name": "Pizza night", "cost": "20", "again": "1"})
    parent.post("/parent/goals", data={"csrf_token": csrf(parent), "name": "New book", "cost": "50"})
    assert parent.post("/parent/goals", data={"csrf_token": csrf(parent), "name": "", "cost": "5"}).status_code == 400
    page = parent.get("/?m=goals").text
    assert "Pick a Star Goal" in page and "Pizza night" in page and "New book" in page
    with lesson_app.database() as c:
        pizza, book = [g["id"] for g in lesson_app.star_goals(c)]
    assert parent.post("/goal/choose", json={"id": pizza}).status_code == 200
    give_stars(12)
    page = parent.get("/").text
    assert "My goal" in page and "12 of 20" in page and "data-goal-ask" not in page
    assert parent.post("/goal/ask").status_code == 409
    give_stars(10)
    assert "data-goal-ask" in parent.get("/").text
    assert "A parent will give it" in parent.post("/goal/ask").json()["message"]
    assert "A parent knows" in parent.get("/").text
    assert parent.post("/goal/choose", json={"id": book}).status_code == 409  # waiting on a parent
    dash = parent.get("/parent").text
    assert "He saved 20 stars for: Pizza night" in dash
    parent.post(f"/parent/goals/{pizza}/answer", data={"csrf_token": csrf(parent), "answer": "give"})
    with lesson_app.database() as c:
        progress = lesson_app.progress_summary(c)
        goals = lesson_app.star_goals(c)
    assert progress["stars"] == 22 and progress["available"] == 2 and progress["spent"] == 20
    assert [g["name"] for g in goals] == ["Pizza night", "New book"]  # pizza can be earned again
    assert [s[1] for s in phone] == ["Star goal reached"]
    page = parent.get("/").text
    assert "My goal" not in page and 'title="Stars">&#11088; 2</span>' in page


def test_star_goal_routes_are_local_and_not_yet_reopens(parent, monkeypatch):
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)
    parent.post("/parent/goals", data={"csrf_token": csrf(parent), "name": "Movie", "cost": "3"})
    with lesson_app.database() as c:
        goal_id = lesson_app.star_goals(c)[0]["id"]
    parent.post("/goal/choose", json={"id": goal_id})
    give_stars(3)
    parent.post("/goal/ask")
    parent.post(f"/parent/goals/{goal_id}/answer", data={"csrf_token": csrf(parent), "answer": "later"})
    with lesson_app.database() as c:
        assert lesson_app.goal_state(c)["asked"] is False
    monkeypatch.setattr(lesson_app, "is_local", lambda request: False)
    assert parent.post("/goal/ask").status_code == 403
    assert parent.post("/goal/choose", json={"id": goal_id}).status_code == 403


# ---- Weekend time bank --------------------------------------------------------------------------
def used(day, minutes):
    with lesson_app.database() as c:
        c.execute("insert into reward_sessions(day, service, label, seconds, ended_at) values(?,?,?,?,?)",
                  (day, "youtube", "YouTube", minutes * 60, "x"))


def test_weekend_time_bank(parent, monkeypatch):
    day = {"d": "2030-01-09"}  # Wednesday
    monkeypatch.setattr(lesson_app, "today", lambda: day["d"])
    parent.post("/parent/time-bank", data={"csrf_token": csrf(parent), "enabled": "1", "cap": "60"})
    with lesson_app.database() as c:
        for d in ("2030-01-07", "2030-01-08", "2030-01-10", "2030-01-11"):
            lesson_app.set_setting(c, f"rewards_open_{d}", "1")  # Wednesday: grounded, rewards never opened
    used("2030-01-07", 30)  # Monday: 15 left
    used("2030-01-08", 45)  # Tuesday: none left
    used("2030-01-09", 5)   # Wednesday doesn't count
    with lesson_app.database() as c:
        bank = lesson_app.time_bank(c)
        assert bank["saved"] == 15 and bank["left"] == 0
        assert lesson_app.budget_seconds(c) == 45 * 60  # weekdays get no bank
    complete_all(parent)
    assert "Saved for the weekend so far: 15 minutes" in parent.get("/").text
    used("2030-01-10", 10)  # Thursday: 35 left
    used("2030-01-11", 20)  # Friday: 25 left -> 75, capped at 60
    day["d"] = "2030-01-12"  # Saturday
    with lesson_app.database() as c:
        assert lesson_app.time_bank(c)["saved"] == 60
        assert lesson_app.budget_seconds(c) == (45 + 60) * 60
    used("2030-01-12", 80)  # Saturday used its 45 and 35 of the bank
    day["d"] = "2030-01-13"  # Sunday
    with lesson_app.database() as c:
        assert lesson_app.time_bank(c)["left"] == 25
        assert lesson_app.budget_seconds(c) == (45 + 25) * 60
    day["d"] = "2030-01-14"  # Monday: a new week
    with lesson_app.database() as c:
        assert lesson_app.time_bank(c)["saved"] == 0
    parent.post("/parent/time-bank", data={"csrf_token": csrf(parent), "cap": "60"})
    day["d"] = "2030-01-12"
    with lesson_app.database() as c:
        assert lesson_app.budget_seconds(c) == 45 * 60  # off: no bank


# ---- Updates from the dashboard -----------------------------------------------------------------
@pytest.fixture
def updates(monkeypatch, tmp_path):
    folder = tmp_path / "updates"
    monkeypatch.setenv("LESSON_GATE_UPDATE_DIR", str(folder))
    state = {"installed": True, "git": []}
    monkeypatch.setattr(lesson_app, "updater_installed", lambda: state["installed"])

    def git(*args, timeout=30):
        state["git"].append(args)
        if args[0] == "log" and args[1] == "-1":
            return "abc1234\t2026-11-30\tNight mode"
        if args[0] == "fetch" and state.get("offline"):
            raise RuntimeError("Could not resolve host: github.com")
        if args[0] == "log":
            return "def5678\tWord of the day\n0123abc\tTimes Tables"
        return ""

    monkeypatch.setattr(lesson_app, "git_output", git)
    monkeypatch.setattr(lesson_app, "_version", {})
    state["alive"] = None  # can't ask systemd (like a PC): the files decide, as before
    monkeypatch.setattr(lesson_app, "updater_running", lambda: state["alive"])
    state["folder"] = folder
    return state


def test_update_card_and_check(parent, updates):
    page = parent.get("/parent").text
    assert "<h2>Updates</h2>" in page and "Night mode" in page and "abc1234" in page
    parent.post("/parent/update/check", data={"csrf_token": csrf(parent)})
    page = parent.get("/parent").text
    assert "2 new changes on GitHub" in page and "Word of the day" in page and "Times Tables" in page
    updates["offline"] = True
    parent.post("/parent/update/check", data={"csrf_token": csrf(parent)})
    assert "Couldn&#39;t check GitHub" in parent.get("/parent").text or "check GitHub" in parent.get("/parent").text


def test_update_button_writes_a_request_once(parent, updates):
    r = parent.post("/parent/update/start", data={"csrf_token": csrf(parent), "action": "update"})
    assert r.status_code == 303
    assert (updates["folder"] / "update-request").read_text() == "update"
    assert parent.get("/parent/update/status").json()["busy"] is True
    assert 'data-update-busy="1"' in parent.get("/parent").text
    again = parent.post("/parent/update/start", data={"csrf_token": csrf(parent), "action": "reboot"})
    assert again.status_code == 409  # one at a time
    assert parent.post("/parent/update/start", data={"csrf_token": csrf(parent), "action": "rm -rf"}).status_code == 400
    (updates["folder"] / "update-request").unlink()
    parent.post("/parent/update/start", data={"csrf_token": csrf(parent), "action": "reboot"})
    assert (updates["folder"] / "update-request").read_text() == "reboot"


def test_update_needs_the_one_time_setup_and_a_parent(client, parent, updates):
    updates["installed"] = False
    page = parent.get("/parent").text
    assert "sudo ./scripts/install_updater.sh" in page and "Update now</button>" not in page
    assert parent.post("/parent/update/start", data={"csrf_token": csrf(parent)}).status_code == 409
    parent.post("/logout", data={"csrf_token": csrf(parent)})
    from fastapi.testclient import TestClient
    stranger = TestClient(lesson_app.app, follow_redirects=False)
    assert stranger.get("/parent/update/status").status_code == 403
    assert stranger.get("/parent/update/log").status_code == 403
    assert stranger.post("/parent/update/start", data={"action": "update"}).status_code in (303, 401, 403)
    assert not (updates["folder"] / "update-request").exists()


def test_update_results_on_the_card(parent, updates):
    import json as _json
    updates["folder"].mkdir()
    status = updates["folder"] / "update-status.json"
    status.write_text(_json.dumps({"state": "done", "old": "abc1234", "new": "def5678", "reboot": True,
                                   "setup": False, "at": lesson_app.now_ts()}))
    page = parent.get("/parent").text
    assert "from abc1234 to def5678" in page and "Restart the Pi to finish" in page
    status.write_text(_json.dumps({"state": "failed", "message": "The new version didn't start, so we went back "
                                   "to the old one.", "at": lesson_app.now_ts()}))
    assert "went back to the old one" in parent.get("/parent").text
    (updates["folder"] / "update.log").write_text("2026-11-30 07:42:00 Updated to def5678\n")
    assert "Updated to def5678" in parent.get("/parent/update/log").text


def load_updater(tmp_path, monkeypatch, clone):
    import importlib.util
    monkeypatch.setenv("LESSON_GATE_UPDATE_DIR", str(tmp_path / "updater-data"))
    spec = importlib.util.spec_from_file_location("run_update_test", lesson_app.ROOT / "scripts" / "run_update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = clone
    module.START_WAIT = 1
    calls = []
    monkeypatch.setattr(module, "systemctl", lambda *args: calls.append(args) or 0)
    return module, calls


def make_repo(tmp_path):
    """An 'origin' and a clone of it, with an update.sh that only fast-forwards (like the real one)."""
    import subprocess as sp
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    work = tmp_path / "work"
    run = lambda *a, cwd=work: sp.run(a, cwd=cwd, check=True, capture_output=True)  # noqa: E731
    sp.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    sp.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    run("git", "config", "user.email", "t@example.invalid")
    run("git", "config", "user.name", "Test")
    (work / "update.sh").write_text('#!/bin/sh\nset -e\n[ "$1" = "--stop-guard" ] && exit 0\n'
                                    'git fetch -q origin main\ngit merge -q --ff-only origin/main\n'
                                    '[ -f fail-update ] && exit 1\nexit 0\n')
    (work / "update.sh").chmod(0o755)
    (work / "app.txt").write_text("v1\n")
    run("git", "add", ".")
    run("git", "commit", "-q", "-m", "v1")
    run("git", "remote", "add", "origin", str(origin))
    run("git", "push", "-q", "origin", "main")
    sp.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)

    def publish(message, files):
        for name, text in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
        run("git", "add", ".")
        run("git", "commit", "-q", "-m", message)
        run("git", "push", "-q", "origin", "main")
    return clone, publish


def head(clone):
    import subprocess as sp
    return sp.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=clone, capture_output=True, text=True).stdout.strip()


def test_the_updater_updates_and_restarts(tmp_path, monkeypatch):
    clone, publish = make_repo(tmp_path)
    updater, calls = load_updater(tmp_path, monkeypatch, clone)
    monkeypatch.setattr(updater, "answering", lambda: True)
    old = head(clone)
    publish("v2", {"app.txt": "v2\n", "scripts/kiosk.sh": "# changed\n"})
    updater.REQUEST.parent.mkdir(parents=True)
    updater.REQUEST.write_text("update")
    updater.main()
    status = json.loads(updater.STATUS.read_text())
    assert status["state"] == "done" and status["old"] == old and status["new"] == head(clone) != old
    assert status["reboot"] is True and status["setup"] is False  # kiosk.sh changed: restart the Pi
    assert (clone / "app.txt").read_text() == "v2\n"
    assert calls == [("restart", "lesson-gate")]
    assert not updater.REQUEST.exists() and "Updated to" in updater.LOG.read_text()


def test_the_updater_goes_back_when_the_new_version_fails(tmp_path, monkeypatch):
    clone, publish = make_repo(tmp_path)
    updater, calls = load_updater(tmp_path, monkeypatch, clone)
    answers = iter([False, True])  # the new version doesn't answer; the old one does
    monkeypatch.setattr(updater, "answering", lambda: next(answers))
    old = head(clone)
    publish("broken", {"app.txt": "broken\n"})
    updater.REQUEST.parent.mkdir(parents=True)
    updater.REQUEST.write_text("update")
    updater.main()
    status = json.loads(updater.STATUS.read_text())
    assert status["state"] == "failed" and status["running"] is True and "went back" in status["message"]
    assert head(clone) == old and (clone / "app.txt").read_text() == "v1\n"
    assert calls == [("restart", "lesson-gate"), ("restart", "lesson-gate")]


def test_the_updater_reports_a_failed_update_and_reboots_on_request(tmp_path, monkeypatch):
    clone, publish = make_repo(tmp_path)
    updater, calls = load_updater(tmp_path, monkeypatch, clone)
    monkeypatch.setattr(updater, "answering", lambda: True)
    (clone / "fail-update").write_text("")  # update.sh fails after fetching (e.g. a package didn't install)
    old = head(clone)
    publish("v2", {"app.txt": "v2\n"})
    updater.REQUEST.parent.mkdir(parents=True)
    updater.REQUEST.write_text("update")
    updater.main()
    status = json.loads(updater.STATUS.read_text())
    assert status["state"] == "failed" and status["running"] is True and head(clone) == old
    updater.REQUEST.write_text("please run something else")
    updater.main()
    assert "Unknown request ignored" in updater.LOG.read_text()
    updater.REQUEST.write_text("reboot")
    updater.main()
    assert calls[-1] == ("reboot",) and json.loads(updater.STATUS.read_text())["state"] == "rebooting"


# ---- Claude on the Today tab --------------------------------------------------------------------
SPELL_Q = {"qtype": "letters", "prompt": "A place where you learn", "answer": "school", "wrong_choices": [],
           "items": [], "groups": [], "sort_items": [], "hint": "Sounds like 'skool'", "explanation": "school"}


def test_home_claude_drafts_for_any_subject_and_proposes_changes(parent, claude):
    fake = claude([
        ("tool_use", [tool_call("get_school_overview", {})]),
        ("tool_use", [tool_call("create_draft_questions", {"subject": "spelling", "questions": [SPELL_Q]}, "tu2"),
                      tool_call("create_draft_questions", {"subject": "math", "questions": [NEW_Q]}, "tu3")]),
        ("tool_use", [tool_call("propose_mission_change", {
            "mission": "facts", "active": True, "required": None, "days": ["Mon", "Wed", "Fri"],
            "round_size": 10, "round_pass": 8, "reason": "Times tables are next in class."}, "tu4"),
            tool_call("propose_reward_minutes", {"minutes": 700, "reason": "too much"}, "tu5"),
            tool_call("propose_night_schedule", {"enabled": True, "start": "20:30", "end": "07:00",
                                                 "reason": "A bit later on weekends."}, "tu6")]),
        ("end_turn", [{"type": "text", "text": "I drafted spelling and math questions and put up two changes."}]),
    ])
    r = ask_manager(parent, "home", "Here is this week's newsletter: spelling word school, adding 2-digit numbers.")
    assert r.status_code == 200, r.text
    data = r.json()
    assert "put up two changes" in data["reply"] and data["suggestions"] == 2 and data["drafts"] >= 2
    assert {t["name"] for t in fake.calls[0]["tools"]} >= {"get_school_overview", "propose_mission_change"}
    overview = json.loads(fake.calls[1]["messages"][-1]["content"][0]["content"])
    assert {m["mission"] for m in overview["missions"]} == set(lesson_app.KINDS)
    results = fake.calls[3]["messages"][-1]["content"]
    assert "Not proposed" in results[1]["content"]  # 700 minutes is refused before it becomes a card
    with lesson_app.database() as c:
        drafts = {r["subject"] for r in c.execute("select subject from questions where status='draft'")}
        cfg = c.execute("select active, days, round_size, round_pass from mission_config where kind='facts'").fetchone()
    assert {"spelling", "math"} <= drafts
    assert tuple(cfg) == (0, "01234", 10, 9)  # nothing changes until the parent applies it
    page = parent.get("/parent").text
    assert 'id="home-claude"' in page and "I drafted spelling and math" in page
    assert "Times Tables mission: turn it on; days: Mon, Wed, Fri; 10 questions per round, 8 right to pass" in page
    assert "Night time: on, 20:30 to 07:00" in page and "Why: Times tables are next in class." in page
    with lesson_app.database() as c:
        mission_card, night_card = [r["id"] for r in c.execute(
            "select id from manager_suggestions where origin='home' and status='pending' order by id")]
    r = parent.post(f"/parent/suggestions/{mission_card}/apply", data={"csrf_token": csrf(parent)})
    assert r.status_code == 303 and r.headers["location"].endswith("#today")
    parent.post(f"/parent/suggestions/{night_card}/dismiss", data={"csrf_token": csrf(parent)})
    with lesson_app.database() as c:
        cfg = c.execute("select active, days, round_size, round_pass from mission_config where kind='facts'").fetchone()
        assert tuple(cfg) == (1, "024", 10, 8)
        assert lesson_app.night_settings(c)["start"] == "20:00"  # dismissed
    page = parent.get("/parent").text
    assert "Night time: on, 20:30" not in page
    assert "Applied Claude&#39;s suggestion: Times Tables mission" in page or "Applied Claude's suggestion" in page


def test_home_claude_cards_are_checked_again_when_applied(parent):
    activity = []
    reply = json.loads(lesson_app.run_home_tool("home", "propose_mission_change", {
        "mission": "math", "active": None, "required": None, "days": None, "round_size": None, "round_pass": 5,
        "reason": ""}, activity))
    assert "proposed" in reply  # 5 right of 5 questions (the general setting)
    with lesson_app.database() as c:
        card = c.execute("select id from manager_suggestions where origin='home'").fetchone()[0]
        c.execute("update mission_config set round_size=3, round_pass=3 where kind='math'")  # changed since
    r = parent.post(f"/parent/suggestions/{card}/apply", data={"csrf_token": csrf(parent)})
    assert r.status_code == 400  # 5 right of 3 questions can't be applied
    for bad in ({"mission": "math", "active": None, "required": None, "days": [], "round_size": None,
                 "round_pass": None, "reason": ""},
                {"mission": "chess", "active": True, "required": None, "days": None, "round_size": None,
                 "round_pass": None, "reason": ""},
                {"mission": "math", "active": None, "required": None, "days": None, "round_size": None,
                 "round_pass": None, "reason": ""}):
        assert "Not proposed" in lesson_app.run_home_tool("home", "propose_mission_change", bad, activity)
    assert "Not proposed" in lesson_app.run_home_tool("home", "propose_night_schedule", {
        "enabled": True, "start": "8pm", "end": "07:00", "reason": ""}, activity)
    assert json.loads(lesson_app.run_home_tool("home", "list_questions", {
        "subject": "nope", "status": "all", "search": ""}, activity)) == {"error": "unknown subject"}


def test_home_claude_reward_minutes_and_retire_cards(parent):
    activity = []
    lesson_app.run_home_tool("home", "propose_reward_minutes", {"minutes": 60, "reason": "Weekend"}, activity)
    with lesson_app.database() as c:
        qid = c.execute("select id from questions where subject='math' and status='approved'").fetchone()[0]
    lesson_app.run_home_tool("home", "suggest_retire", {"subject": "math", "question_ids": [qid],
                                                        "reason": "He has mastered it"}, activity)
    page = parent.get("/parent").text
    assert "Daily reward time: 60 minutes" in page and "Retire 1 math question" in page
    with lesson_app.database() as c:
        cards = [r["id"] for r in c.execute("select id from manager_suggestions where origin='home' order by id")]
    for card in cards:
        assert parent.post(f"/parent/suggestions/{card}/apply", data={"csrf_token": csrf(parent)}).status_code == 303
    with lesson_app.database() as c:
        assert lesson_app.get_setting(c, "reward_minutes") == "60"
        assert c.execute("select status from questions where id=?", (qid,)).fetchone()[0] == "retired"


def test_home_claude_needs_a_parent_and_its_tools_are_strict(client):
    assert client.post("/parent/manager/home", json={"message": "hi"}).status_code == 403
    for tool in lesson_app.home_tools():
        schema = tool["input_schema"]
        assert set(schema["required"]) == set(schema["properties"]) and schema["additionalProperties"] is False


# ---- School: class newsletters, his calendar, reminders ----------------------------------------
import school  # noqa: E402
from datetime import date, datetime  # noqa: E402
from pathlib import Path  # noqa: E402

SMORE_PAGE = (Path(__file__).parent / "fixtures" / "smore_newsletter.html").read_text()
SMORE_URL = "https://app.smore.com/n/abc12"


def test_smore_page_reader():
    page = school.newsletter_page(SMORE_PAGE, SMORE_URL)
    assert page["title"] == "Ms. Rivera's Newsletter"
    assert page["pictures"] == ["https://cdn.smore.com/u/thumbs/b5d9/thumb-flyer.png"]  # not the logo or backgrounds
    text = page["text"]
    assert "Week of November 30, 2026" in text and "December 7th: Pajama Day" in text and "Field Trip.pdf" in text
    assert "ms.rivera@example.org" not in text and "314-555-0142" not in text and "[email]" in text
    for chrome in ("window.app", "color:red", "accessibility_new", "remove_red_eye", "zoom_out_map", "286.4 KB",
                   "using Smore", "Create a newsletter"):
        assert chrome not in text
    for good in ("https://app.smore.com/n/abc12", "https://secure.smore.com/n/x", "https://www.smore.com/x", "https://smore.com/x"):
        assert school.is_smore_link(good)
    for bad in ("http://app.smore.com/n/x", "https://smore.com.evil.example/n/x", "https://evil.example/smore.com",
                "https://user@app.smore.com/n/x", "javascript:alert(1)", ""):
        assert not school.is_smore_link(bad)
    today = date(2026, 11, 30)
    assert school.checked_date("2026-12-07", today) == "2026-12-07"
    assert school.checked_date("2019-12-07", today) == "" and school.checked_date("December 7", today) == ""
    assert [school.when_words(d, today) for d in ("2026-11-30", "2026-12-01", "2026-12-04", "2026-12-18")] == \
        ["Today!", "Tomorrow", "Friday", "in 18 days"]


FOUND = {
    "week_of": "2026-11-30", "summary": "A busy December: party, pajama day and winter break.",
    "events": [
        {"date": "2026-12-01", "end_date": "", "time": "", "title": "Library Day", "details": "Return books",
         "kind": "special", "for_child": True, "child_text": "Library day! Bring your books back.", "emoji": "📚"},
        {"date": "2026-12-07", "end_date": "", "time": "", "title": "Pajama Day", "details": "",
         "kind": "spirit_day", "for_child": True, "child_text": "Pajama Day!", "emoji": "🛌"},
        {"date": "2026-12-08", "end_date": "", "time": "6:30 pm", "title": "PTO Meeting", "details": "",
         "kind": "event", "for_child": False, "child_text": "", "emoji": "🏫"},
        {"date": "2026-12-23", "end_date": "2027-01-05", "time": "", "title": "Winter Break", "details": "",
         "kind": "no_school", "for_child": True, "child_text": "Winter break! No school.", "emoji": "❄️"},
        {"date": "1999-01-01", "end_date": "", "time": "", "title": "Old", "details": "", "kind": "event",
         "for_child": True, "child_text": "x", "emoji": ""},
    ],
    "todos": [{"title": "RSVP for the class party", "details": "One form per adult", "due_date": "2026-12-10"},
              {"title": "Read 20 minutes each night", "details": "", "due_date": ""}],
    "topics": [{"subject": "math", "about": "Multiplication strategies: the distributive property."},
               {"subject": "art", "about": "not a subject here"}],
    "spelling_words": ["Clap", "clap", "black", "can't", "ice cream", "x"],
    "vocabulary": [{"word": "kindness", "meaning": "being nice and caring to others",
                    "sentence": "Sharing your snack is an act of kindness."}],
}


@pytest.fixture
def smore(monkeypatch):
    seen = {"claude": [], "fetched": []}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lesson_app, "today", lambda: "2026-11-30")

    def fetch(url, limit, timeout=15):
        seen["fetched"].append(url)
        if url.startswith("https://cdn.smore.com/"):
            return PNG, url
        return SMORE_PAGE.encode(), seen.get("final", url)

    def claude(text, pictures):
        seen["claude"].append((text, pictures))
        return json.loads(json.dumps(FOUND))

    drafted = []
    monkeypatch.setattr(lesson_app, "fetch_limited", fetch)
    monkeypatch.setattr(lesson_app, "call_claude_newsletter", claude)
    monkeypatch.setattr(lesson_app, "call_claude_batch", lambda subject, notes, images, count: drafted.append(
        (subject, notes)) or [{**NEW_Q, "prompt": f"{subject} 6 x 7 = ?", "answer": "42"}])
    monkeypatch.setattr(lesson_app.threading, "Thread",
                        lambda target, args=(), daemon=None, **kw: NS(start=lambda: target(*args)))
    seen["drafted"] = drafted
    return seen


def read_newsletter(client):
    return client.post("/parent/school/newsletter", data={"csrf_token": csrf(client), "url": SMORE_URL})


def test_newsletter_is_read_and_waits_for_review(parent, smore):
    r = read_newsletter(parent)
    assert r.status_code == 303 and r.headers["location"].endswith("#school")
    text, pictures = smore["claude"][0]
    assert "Pajama Day" in text and "ms.rivera@example.org" not in text and len(pictures) == 1
    page = parent.get("/parent").text
    assert "Check: Ms. Rivera&#39;s Newsletter" in page or "Check: Ms. Rivera's Newsletter" in page
    assert "Library Day" in page and "RSVP for the class party" in page and "1999-01-01" not in page
    with lesson_app.database() as c:
        found = json.loads(c.execute("select extracted from newsletters").fetchone()[0])
    assert [e["title"] for e in found["events"]] == ["Library Day", "Pajama Day", "PTO Meeting", "Winter Break"]
    assert [t["subject"] for t in found["topics"]] == ["math"] and found["spelling_words"] == ["clap", "black"]
    assert found["spelling_skipped"] == ["can't", "ice cream", "x"] and found["dates_dropped"] == 1  # 1999 is left out
    assert "Not added (not single words): can&#39;t, ice cream" in page or "Not added (not single words): can't" in page
    assert "Pajama Day" not in parent.get("/").text  # nothing on his screen before the parent saves


def test_today_shows_his_status_and_what_needs_me(parent, smore, monkeypatch):
    def today_tab():
        page = parent.get("/parent").text
        return page.split('id="today"')[1].split('<section class="tab')[0]

    today = today_tab()
    assert "Nothing needs you right now" in today and "45 min" in today and "No limit" not in today
    assert 'action="/parent/time/add"' in today and 'action="/parent/maintenance"' in today
    read_newsletter(parent)
    today = today_tab()
    assert "A class newsletter is ready to check" in today and "Nothing needs you" not in today
    assert 'href="#school" data-tab="school">Check it' in today
    assert "Coming up at school" in today and "Library Day" not in today  # only dates you've checked and saved
    # the reward time tile: none left is "Time's up", never "No limit"
    monkeypatch.setattr(lesson_app, "remaining_seconds", lambda c: 0)
    assert "Time's up" in today_tab()
    monkeypatch.setattr(lesson_app, "remaining_seconds", lambda c: None)
    today = today_tab()
    assert "No limit" in today and "Time's up" not in today


def test_saving_a_newsletter_fills_his_calendar_and_my_lists(parent, smore, clock, phone):
    read_newsletter(parent)
    with lesson_app.database() as c:
        nid = c.execute("select id from newsletters").fetchone()[0]
    form = {"csrf_token": csrf(parent), "event0": "both", "event0_text": "Bring your library books!",
            "event0_remind": "1", "event1": "both", "event1_text": "Pajama Day!", "event2": "mine",
            "event3": "both", "event3_text": "Winter break! No school.", "todo0": "1", "topic0": "1",
            "count": "4", "spelling": "1", "retire_old": "1", "vocabulary": "1"}
    r = parent.post(f"/parent/school/newsletter/{nid}/save", data=form)
    assert r.status_code == 303
    assert smore["drafted"] and smore["drafted"][0][0] == "math" and "distributive" in smore["drafted"][0][1]
    with lesson_app.database() as c:
        items = {r["title"]: dict(r) for r in c.execute("select * from school_items")}
        assert c.execute("select count(*) from questions where subject='math' and status='draft' and source='newsletter'").fetchone()[0] == 1
        assert {r["word"] for r in (json.loads(q["payload"]) for q in c.execute(
            "select payload from questions where subject='spelling' and source='newsletter' and status='approved'"))} == {"clap", "black"}
        assert lesson_app.word_of_day(c, "2026-11-30")["word"] == words_bank.word_for("2026-11-30")["word"]  # today's stays
        assert lesson_app.word_of_day(c, "2026-12-01")["word"] == "kindness"  # from the next school day
    assert set(items) == {"Library Day", "Pajama Day", "PTO Meeting", "Winter Break", "RSVP for the class party"}
    assert items["PTO Meeting"]["for_child"] == 0 and items["Library Day"]["child_text"] == "Bring your library books!"
    assert items["RSVP for the class party"]["kind"] == "todo" and items["RSVP for the class party"]["day"] == "2026-12-10"
    assert parent.post(f"/parent/school/newsletter/{nid}/save", data=form).status_code == 404  # saved once
    # his screen: coming up, calendar, morning checklist; never the parent-only things
    child = parent.get("/").text
    assert "Coming up" in child and "Bring your library books!" in child and "Tomorrow" in child
    assert "PTO" not in child and "RSVP" not in child
    cal = parent.get("/?m=calendar&month=2026-12").text
    assert "PTO" not in cal
    assert "December 2026" in cal and "Pajama Day!" in cal and cal.count("Winter break! No school.") == 12  # Dec 23-31 and Jan 1-3 (greyed, same week)
    assert "January 2027" in parent.get("/?m=calendar&month=2027-01").text
    # the parent's School tab
    tab = parent.get("/parent").text
    assert "Coming up" in tab and "PTO Meeting" in tab and "RSVP for the class party" in tab
    assert "This week in class" in tab and "distributive property" in tab
    # reminders: from 6 pm the evening before, once
    alerts_on(parent, kinds=("school",))
    with lesson_app.database() as c:
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 17, 0)) == 0
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 18, 5)) == 1
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 21, 0)) == 0
    assert [s[1] for s in phone] == ["Tomorrow at school"] and "Library Day" in phone[0][2]


def test_morning_checklist_shows_todays_school_things(parent, smore, clock):
    with lesson_app.database() as c:
        c.execute("insert into school_items(kind, day, title, for_child, child_text, emoji) values"
                  "('spirit_day', '2026-11-30', 'Pajama Day', 1, 'Pajama Day! Wear your PJs.', '🛌'),"
                  "('event', '2026-11-30', 'PTO Meeting', 0, '', '')")
    at(clock, 6, 30)
    page = parent.get("/").text
    assert "Good morning" in page and "Today at school" in page and "Wear your PJs" in page and "PTO" not in page


def test_newsletter_links_are_checked(parent, smore):
    r = parent.post("/parent/school/newsletter", data={"csrf_token": csrf(parent), "url": "https://evil.example/n/x"})
    assert r.status_code == 400 and "Smore link" in r.text
    smore["final"] = "https://evil.example/landing"
    r = read_newsletter(parent)
    assert r.status_code == 400 and "led away from Smore" in r.text
    assert smore["claude"] == []


def test_school_items_by_hand_and_to_dos(parent, smore):
    parent.post("/parent/school/items", data={"csrf_token": csrf(parent), "kind": "event", "day": "2026-12-04",
                                              "title": "Picture day", "emoji": "📸", "for_child": "1",
                                              "child_text": "Smile for picture day!", "remind": "1"})
    parent.post("/parent/school/items", data={"csrf_token": csrf(parent), "kind": "todo", "day": "",
                                              "title": "Buy a new backpack"})
    assert parent.post("/parent/school/items", data={"csrf_token": csrf(parent), "kind": "event", "day": "2020-01-01",
                                                     "title": "Old"}).status_code == 400
    assert "Smile for picture day!" in parent.get("/").text
    with lesson_app.database() as c:
        todo = c.execute("select id from school_items where kind='todo'").fetchone()[0]
        picture = c.execute("select id from school_items where kind='event'").fetchone()[0]
    parent.post(f"/parent/school/items/{todo}/done", data={"csrf_token": csrf(parent)})
    with lesson_app.database() as c:
        assert c.execute("select done_at from school_items where id=?", (todo,)).fetchone()[0]
    parent.post(f"/parent/school/items/{picture}/delete", data={"csrf_token": csrf(parent)})
    assert "Smile for picture day!" not in parent.get("/").text


def test_school_page_shows_his_calendar_as_he_sees_it(parent):
    """The School page's right column previews his screen's "Coming up": only dates on his calendar, in his words."""
    from datetime import timedelta
    tomorrow = (date.fromisoformat(lesson_app.today()) + timedelta(days=1)).isoformat()
    def school_tab():
        return parent.get("/parent").text.split('<section class="tab stack" id="school"')[1].split("</section>")[0]
    assert "Nothing on his calendar" in school_tab() and "Last read" not in school_tab()
    with lesson_app.database() as c:
        c.execute("insert into school_items(kind, day, title, for_child, child_text, emoji) values"
                  "('event', ?, 'Library Day', 1, 'Bring your books back.', '📚'),"
                  "('event', ?, 'PTO Meeting', 0, '', '🏫')", (tomorrow, tomorrow))
    tab = school_tab()
    his = tab.split("<h2>His calendar</h2>")[1].split("</article>")[0]
    assert "Tomorrow" in his and "Bring your books back." in his and "PTO" not in his
    upcoming = tab.split("<h2>Coming up</h2>")[1].split("</article>")[0]
    assert "PTO Meeting" in upcoming and "only you" in upcoming and "his calendar" in upcoming


def test_home_claude_reads_a_newsletter_link(parent, smore):
    reply = json.loads(lesson_app.run_home_tool("home", "read_newsletter_link", {"url": SMORE_URL}, []))
    assert reply["found"]["events"][0]["title"] == "Library Day" and "School tab" in reply["note"]
    assert "error" in json.loads(lesson_app.run_home_tool("home", "read_newsletter_link", {"url": "https://x.example"}, []))
    names = {t["name"] for t in lesson_app.home_tools()}
    assert "read_newsletter_link" in names


def saved_newsletter(parent, form_extra=None):
    read_newsletter(parent)
    with lesson_app.database() as c:
        nid = c.execute("select id from newsletters where status='review' order by id desc").fetchone()[0]
    form = {"csrf_token": csrf(parent), "event0": "both", "event3": "both", "todo0": "1", "spelling": "1",
            **(form_extra or {})}
    return nid, parent.post(f"/parent/school/newsletter/{nid}/save", data=form)


def test_a_second_newsletter_does_not_repeat_dates_or_words(parent, smore):
    saved_newsletter(parent)
    read_newsletter(parent)
    assert len(smore["claude"]) == 2
    page = parent.get("/parent").text
    assert "already saved" in page  # the repeats are marked, and default to Skip
    _, r = saved_newsletter(parent)  # saved again anyway: nothing is doubled
    assert r.status_code == 303
    with lesson_app.database() as c:
        titles = [r["title"] for r in c.execute("select title from school_items order by id")]
        words = [json.loads(r["payload"])["word"] for r in c.execute(
            "select payload from questions where subject='spelling' and source='newsletter'")]
    assert sorted(titles) == ["Library Day", "RSVP for the class party", "Winter Break"]
    assert sorted(words) == ["black", "clap"]
    read_newsletter(parent)
    read_newsletter(parent)  # the same link twice while it waits: one review card, one Claude call
    with lesson_app.database() as c:
        assert c.execute("select count(*) from newsletters where status='review'").fetchone()[0] == 1
    assert len(smore["claude"]) == 3


def test_dismiss_thin_pages_and_claude_trouble(parent, smore, monkeypatch):
    read_newsletter(parent)
    with lesson_app.database() as c:
        nid = c.execute("select id from newsletters").fetchone()[0]
    parent.post(f"/parent/school/newsletter/{nid}/dismiss", data={"csrf_token": csrf(parent)})
    assert "Check:" not in parent.get("/parent").text
    assert parent.post(f"/parent/school/newsletter/{nid}/save", data={"csrf_token": csrf(parent)}).status_code == 404
    monkeypatch.setattr(lesson_app, "fetch_limited", lambda url, limit, timeout=15: (b"<html><p>Sign in</p></html>", url))
    r = read_newsletter(parent)
    assert r.status_code == 400 and "almost no text" in r.text

    monkeypatch.setattr(lesson_app, "fetch_limited", lambda url, limit, timeout=15: (SMORE_PAGE.encode(), url))
    for problem, words in ((lesson_app.ClaudeCapReached(), "cap"), (ValueError("Expecting value: line 1"), "incomplete")):
        def fail(text, pictures, problem=problem):
            raise problem
        monkeypatch.setattr(lesson_app, "call_claude_newsletter", fail)
        r = read_newsletter(parent)
        assert r.status_code == 400 and words in r.text and "Expecting value" not in r.text
    with lesson_app.database() as c:
        assert c.execute("select count(*) from newsletters where status='review'").fetchone()[0] == 0


def test_reminders_wait_until_they_can_be_sent(parent, smore, phone):
    with lesson_app.database() as c:
        c.execute("insert into school_items(kind, day, title, remind) values('event', '2026-12-01', 'Library Day', 1)")
    alerts_on(parent, kinds=("done",))  # alerts on, but not School reminders
    with lesson_app.database() as c:
        assert lesson_app.school_view(c)["reminders_on"] is False
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 19, 0)) == 0
        assert c.execute("select reminded_at from school_items").fetchone()[0] is None  # still waiting
    alerts_on(parent, kinds=("school",))
    with lesson_app.database() as c:
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 19, 0)) == 1
    assert phone[-1][1] == "Tomorrow at school"


def test_missed_evening_reminder_comes_in_the_morning(parent, smore, phone, monkeypatch):
    alerts_on(parent, kinds=("school",))
    with lesson_app.database() as c:
        c.execute("insert into school_items(kind, day, title, remind) values('todo', '2026-11-30', 'Permission slip', 1)")
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 12, 0)) == 0  # midday: nothing
        assert lesson_app.school_reminders(c, datetime(2026, 11, 30, 7, 0)) == 1
    assert phone[-1][1] == "Today at school" and "To do: Permission slip" in phone[-1][2]


def test_overdue_to_dos_and_calendar_edges(parent, smore):
    with lesson_app.database() as c:
        c.execute("insert into school_items(kind, day, title) values('todo', '2026-11-25', 'Return the form')")
    tab = parent.get("/parent").text
    assert "overdue, was due Wed Nov 25" in tab
    assert parent.get("/?m=calendar&month=99999-01").status_code == 200  # nonsense months fall back to now
    assert "November 2026" in parent.get("/?m=calendar&month=1800-01").text


# ---- dashboard polish: toasts after every change, dates, Today's lists --------------------------------------------
def flash_after(client, token, path, **data):
    """Post a dashboard form, then the toast the next page shows (the plain text), or None."""
    import html as _html
    assert client.post(path, data={"csrf_token": token, **data}).status_code == 303
    found = re.search(r'<p class="notice flash" role="status"><span>(.*?)</span>', client.get("/parent").text, re.S)
    return _html.unescape(found.group(1)) if found else None


def test_quick_controls_and_settings_say_they_worked(parent):
    token = csrf(parent)  # read once: every page view uses up the toast
    with lesson_app.database() as c:
        before = lesson_app.screen_time_summary(c)["remaining"]
    assert flash_after(parent, token, "/parent/time/add", minutes=15) == f"Added 15 minutes: {before + 15} left today."
    assert flash_after(parent, token, "/parent/time/add", minutes=30) == f"Added 30 minutes: {before + 45} left today."
    assert parent.get("/parent").text.count('class="notice flash"') == 0  # shown once
    assert flash_after(parent, token, "/parent/rewards", action="override") == "Rewards unlocked for today."
    assert flash_after(parent, token, "/parent/rewards", action="clear_override") == "Today's unlock is cancelled."
    assert flash_after(parent, token, "/parent/rewards", action="ground", days="") == \
        "Grounded Mode is on. Rewards stay closed until you end it."
    assert flash_after(parent, token, "/parent/rewards", action="unground") == "Grounded Mode ended."
    assert flash_after(parent, token, "/parent/rewards", action="ground", days="1") == \
        "Grounded Mode is on. Rewards come back tomorrow."
    assert flash_after(parent, token, "/parent/night/now", action="start") == "Night mode is on until the morning."
    assert flash_after(parent, token, "/parent/night/now", action="skip") == "Night mode is off until the morning."
    assert flash_after(parent, token, "/parent/night/now", action="schedule") == "Night mode follows its schedule again."
    assert flash_after(parent, token, "/parent/maintenance", minutes=15).startswith("Maintenance mode is on until")
    assert flash_after(parent, token, "/parent/maintenance/end").startswith("Maintenance mode ended.")
    # his "more time?" request: yes and no both say what happened
    for answer, said in (("yes", "Yes sent: he has 15 more minutes."), ("no", "No sent. His screen tells him.")):
        with lesson_app.database() as c:
            lesson_app.set_setting(c, "time_request", json.dumps({"status": "pending", "day": lesson_app.today()}))
        assert flash_after(parent, token, "/parent/time-request", answer=answer) == said
    # every partial-save settings card
    for fields, value in (("reward_minutes", "50"), ("child_name", "Sam"), ("claude_monthly_cap", "12.50"),
                          ("typing_accuracy", "85"), ("youtube_url", "")):
        assert flash_after(parent, token, "/parent/settings", fields=fields, **{fields: value}) == "Saved.", fields
    with lesson_app.database() as c:
        assert lesson_app.get_setting(c, "claude_monthly_cap") == "12.50"  # cents are kept (the box steps by 0.01)
    assert flash_after(parent, token, "/parent/time-bank", enabled="1", cap="90") == \
        "Weekend time bank on: saves up to 90 minutes."
    assert flash_after(parent, token, "/parent/time-bank", cap="90") == "Weekend time bank off."
    assert flash_after(parent, token, "/parent/goals", name="Pizza night", cost="20") == "Star goal added: Pizza night."
    with lesson_app.database() as c:
        goal = c.execute("select id from star_goals where name='Pizza night'").fetchone()[0]
    assert flash_after(parent, token, f"/parent/goals/{goal}/delete") == "Star goal removed: Pizza night. His stars stay."
    assert flash_after(parent, token, "/parent/night", enabled="1", start="20:30", end="07:00") == \
        "Night time saved: 20:30 to 07:00."
    assert flash_after(parent, token, "/parent/night", start="20:30", end="07:00") == "Night time is off."
    assert flash_after(parent, token, "/parent/routine/morning", enabled="1", start="06:30", end="07:45",
                       items="Make the bed") == "Morning routine saved."
    assert flash_after(parent, token, "/parent/routine/evening", start="20:00", end="21:00",
                       items="Pajamas") == "Evening routine saved. It's off for now."
    assert flash_after(parent, token, "/parent/alerts", enabled="1", kinds="done") == "Phone alerts saved."
    assert flash_after(parent, token, "/parent/alerts") == "Phone alerts saved. They're off for now."
    assert flash_after(parent, token, "/parent/screen-sleep", minutes="45") == "Saved: his screen sleeps after 45 minutes."
    assert flash_after(parent, token, "/parent/screen-sleep", minutes="0") == "Saved: his screen never sleeps."
    assert flash_after(parent, token, "/parent/word-of-day", enabled="1") == "Word of the day on."
    assert flash_after(parent, token, "/parent/word-of-day") == "Word of the day off."
    assert flash_after(parent, token, "/parent/websites", name="PBS Kids", url="https://pbskids.org") == \
        "Website added: PBS Kids."
    with lesson_app.database() as c:
        site = c.execute("select id from websites where name='PBS Kids'").fetchone()[0]
    assert flash_after(parent, token, f"/parent/websites/{site}/toggle") == "PBS Kids is off on his screen."
    assert flash_after(parent, token, f"/parent/websites/{site}/delete") == "Website removed: PBS Kids."
    assert flash_after(parent, token, "/parent/browser-lock", enforce="1") == "Browser lock saved."
    # toasts float over the page (fixed), so they're seen wherever the page comes back scrolled to
    css = (Path(lesson_app.__file__).parent / "static" / "parent.css").read_text()
    assert re.search(r"body\.parent \.toasts\{position:fixed", css)


def test_claude_cap_box_takes_cents(parent):
    claude = parent.get("/parent").text.split('id="claude"')[1].split("</section>")[0]
    box = re.search(r'<input[^>]*name="claude_monthly_cap"[^>]*>', claude).group(0)
    assert 'step="0.01"' in box and 'min="0"' in box


def test_school_dates_read_like_the_rest_of_the_page(parent, smore):
    assert lesson_app.nice_date("2026-12-18") == "Fri Dec 18" and lesson_app.nice_date("2027-01-05") == "Tue Jan 5, 2027"
    assert lesson_app.nice_date("") == "" and lesson_app.nice_date("soon") == "soon"
    page = parent.get("/parent").text
    assert "data-subtitle" not in page.split('id="school"')[1].split(">")[0]  # nothing read yet
    read_newsletter(parent)
    school = parent.get("/parent").text.split('id="school"')[1].split("</section>")[0]
    assert "(week of Mon Nov 30)" in school and "due Thu Dec 10" in school
    assert "2026-11-30" not in school and "due 2026-12-10" not in school
    assert school.startswith(' hidden data-subtitle="Week of Mon Nov 30"')
    # dismissing asks first, and says it's done
    dismiss = re.search(r'<form action="/parent/school/newsletter/\d+/dismiss"[^>]*>', school).group(0)
    assert "data-confirm=" in dismiss
    with lesson_app.database() as c:
        nid = c.execute("select id from newsletters").fetchone()[0]
    assert flash_after(parent, csrf(parent), f"/parent/school/newsletter/{nid}/dismiss") == \
        "Newsletter dismissed. Nothing from it was saved."
    assert "data-subtitle" not in parent.get("/parent").text.split('id="school"')[1].split(">")[0]


def test_today_coming_up_is_one_list_by_day_and_skips_sign_ins(parent, smore):
    with lesson_app.database() as c:
        c.execute("delete from activity")
        for day, kind, title in (("2026-12-09", "event", "Concert"), ("2026-12-02", "todo", "Sign the form"),
                                 ("2026-12-04", "event", "Pajama Day"), ("2026-12-01", "event", "Library Day"),
                                 ("2026-12-03", "todo", "Bring a snack"), ("2026-12-12", "event", "Parade")):
            c.execute("insert into school_items(kind, day, title) values(?,?,?)", (kind, day, title))
        lesson_app.log(c, "Settings saved")
        lesson_app.log(c, "Parent signed in")
    page = parent.get("/parent").text
    today = page.split('id="today"')[1].split('<section class="tab')[0]
    soon = today.split("Coming up at school</h2>")[1].split("</article>")[0]
    order = re.findall(r'<span class="t-w">(?:\s*)([^<]+?)\s*</span>', soon)
    assert order == ["Library Day", "Sign the form", "Bring a snack", "Pajama Day", "Concert"]  # by day, up to 5
    latest = today.split("Latest activity</h2>")[1].split("</article>")[0]
    assert "Settings saved" in latest and "Parent signed in" not in latest
    assert "Parent signed in" in page.split('id="activity"')[1].split("</section>")[0]  # Activity still has it
    # Needs you: no count of its own (the sidebar's badge counts what waits)
    read_newsletter(parent)
    needs = parent.get("/parent").text.split('id="needs-you"')[1].split("</article>")[0]
    head = needs.split("</div>")[0]
    assert "Waiting for you" in head and not re.search(r'class="chip[^"]*">\d+<', head)


def test_today_right_now_follows_his_screen(parent, clock):
    night_form(parent)  # night from 20:00; the evening routine is 20:00 to 21:00, and comes first on his screen
    at(clock, 20, 15)
    assert 'data-routine="evening"' in parent.get("/").text
    tile = parent.get("/parent").text.split('class="card t-tile t-now"')[1].split("</div>")[0]
    assert "Evening routine on his screen" in tile and "Night screen" not in tile
    for item in lesson_app.ROUTINES["evening"]["items"]:
        parent.post("/routine/evening/check", json={"item": item, "done": True})
    tile = parent.get("/parent").text.split('class="card t-tile t-now"')[1].split("</div>")[0]
    assert "Night screen" in tile
    parent.post("/parent/maintenance", data={"csrf_token": csrf(parent), "minutes": 15})
    tile = parent.get("/parent").text.split('class="card t-tile t-now"')[1].split("</div>")[0]
    assert "Maintenance mode" in tile


def test_progress_period_dates_stay_whole_and_alert_chips_are_links(parent):
    page = parent.get("/parent").text
    period = page.split("Report period")[1].split("</article>")[0]
    assert period.count('<span class="p-date">') == 2
    alerts = page.split('id="alerts"')[1].split("</section>")[0]
    strip = alerts.split('<p class="status-strip">')[1].split("</p>")[0]
    assert "<span class=\"chip" not in strip and strip.count('<a class="chip') >= 3
    assert {"#phone-alerts", "#alert-method", "#alert-kinds"} <= set(re.findall(r'href="(#[\w-]+)"', strip))
    # the Questions subject pills say which one is pressed, like Review's chips (parent.js keeps it in step)
    questions = page.split('id="questions"')[1].split("</section>")[0]
    assert all('aria-pressed=' in b for b in re.findall(r"<button[^>]*data-subject-filter[^>]*>", questions))
    js = (Path(lesson_app.__file__).parent / "static" / "parent.js").read_text()
    assert "b.setAttribute('aria-pressed', String(b.dataset.subjectFilter === subject))" in js


# ---- review fixes: honest toasts, saves that check only what they post, confirms ------------------------------------
def test_unlock_at_night_says_rewards_stay_closed_and_grounded_refuses_it(parent, clock):
    night_form(parent)
    at(clock, 21)
    today_tab = parent.get("/parent").text.split('id="quick-controls"')[1].split("</article>")[0]
    unlock = re.search(r'<button name="action" value="override"[^>]*>', today_tab).group(0)
    assert " disabled" in unlock and 'aria-describedby="unlock-note"' in unlock
    assert "Night mode keeps rewards closed until the morning" in today_tab
    token = csrf(parent)
    assert flash_after(parent, token, "/parent/rewards", action="override") == \
        "Unlocked for today, but night mode keeps rewards closed until the morning."
    with lesson_app.database() as c:
        assert lesson_app.gate(c)["unlocked"] is False
    parent.post("/parent/rewards", data={"csrf_token": token, "action": "clear_override"})
    at(clock, 15)  # daytime: the button works again
    unlock = re.search(r'<button name="action" value="override"[^>]*>', parent.get("/parent").text).group(0)
    assert " disabled" not in unlock
    # Grounded Mode: the button is greyed out, and the server says no too
    parent.post("/parent/rewards", data={"csrf_token": token, "action": "ground", "days": ""})
    r = parent.post("/parent/rewards", data={"csrf_token": token, "action": "override"})
    assert r.status_code == 409 and "Grounded Mode keeps rewards closed" in r.json()["detail"]
    with lesson_app.database() as c:
        assert lesson_app.get_setting(c, "override_day") != lesson_app.today()
    # from the dashboard it's a red message, not an error page
    r = parent.post("/parent/rewards", data={"csrf_token": token, "action": "override"}, headers={"accept": "text/html"})
    assert r.status_code == 303
    assert "Grounded Mode keeps rewards closed, so unlocking waits until it ends." in parent.get("/parent").text


def test_extra_time_says_so_when_it_is_already_at_the_maximum(parent):
    token = csrf(parent)
    with lesson_app.database() as c:
        lesson_app.set_setting(c, "bonus_day", lesson_app.today())
        lesson_app.set_setting(c, "bonus_minutes", "590")
        assert lesson_app.add_bonus_minutes(c, 30) == 10  # only what fits under the maximum
        assert lesson_app.add_bonus_minutes(c, 30) == 0
        before = lesson_app.screen_time_summary(c)["remaining"]
        c.execute("delete from activity")
    full = "His extra time today is already at the 600-minute maximum."
    assert flash_after(parent, token, "/parent/time/add", minutes=15) == full
    with lesson_app.database() as c:
        assert lesson_app.screen_time_summary(c)["remaining"] == before
        logged = [r[0] for r in c.execute("select message from activity")]
    assert not [m for m in logged if "Parent added" in m] and any("at the maximum" in m for m in logged)
    # a part of it: the toast and the log say what was really added
    with lesson_app.database() as c:
        lesson_app.set_setting(c, "bonus_minutes", "590")
    assert flash_after(parent, token, "/parent/time/add", minutes=30).startswith("Added 10 minutes")
    with lesson_app.database() as c:
        assert any("Parent added 10 minutes" in r[0] for r in c.execute("select message from activity"))
    # his "more time?" request answered Yes at the maximum
    with lesson_app.database() as c:
        lesson_app.set_setting(c, "time_request", json.dumps({"status": "pending", "day": lesson_app.today()}))
    assert flash_after(parent, token, "/parent/time-request", answer="yes") == "Yes sent. " + full
    with lesson_app.database() as c:
        lesson_app.set_setting(c, "bonus_minutes", "595")
        lesson_app.set_setting(c, "time_request", json.dumps({"status": "pending", "day": lesson_app.today()}))
    assert flash_after(parent, token, "/parent/time-request", answer="yes") == "Yes sent: he has 5 more minutes."


def test_a_partial_save_only_checks_what_it_posts(parent):
    token = csrf(parent)
    with lesson_app.database() as c:  # a stored value that wouldn't pass (a blank CHILD_NAME in .env, say)
        lesson_app.set_setting(c, "child_name", "")
        lesson_app.set_setting(c, "claude_monthly_cap", "oops")
    assert flash_after(parent, token, "/parent/settings", fields="reward_minutes", reward_minutes="50") == "Saved."
    with lesson_app.database() as c:
        assert lesson_app.get_setting(c, "reward_minutes") == "50"
        assert lesson_app.get_setting(c, "child_name") == "" and lesson_app.get_setting(c, "claude_monthly_cap") == "oops"
    # what it posts is still checked
    r = parent.post("/parent/settings", data={"csrf_token": token, "fields": "reward_minutes", "reward_minutes": "601"})
    assert r.status_code == 400
    r = parent.post("/parent/settings", data={"csrf_token": token, "fields": "child_name", "child_name": " "})
    assert r.status_code == 400 and "name" in r.json()["detail"]
    # the round pair is checked together, whichever half is posted
    with lesson_app.database() as c:
        lesson_app.set_setting(c, "round_size", "5")
    r = parent.post("/parent/settings", data={"csrf_token": token, "fields": "round_pass", "round_pass": "6"})
    assert r.status_code == 400 and "pass mark" in r.json()["detail"]
    assert flash_after(parent, token, "/parent/settings", fields="round_pass", round_pass="3") == "Saved."
    with lesson_app.database() as c:
        assert lesson_app.get_setting(c, "round_pass") == "3"
    # the whole form still checks everything
    r = parent.post("/parent/settings", data={"csrf_token": token, "child_name": "", "typing_accuracy": 90})
    assert r.status_code == 400


def test_saving_night_time_mentions_tonights_manual_setting(parent, clock):
    token = csrf(parent)
    at(clock, 15)
    night_form(parent)
    parent.post("/parent/night/now", data={"csrf_token": token, "action": "start"})
    assert flash_after(parent, token, "/parent/night", start="20:00", end="07:00") == \
        "Night time is off. Night mode you started stays on until the morning; use Follow the schedule on Today to drop it."
    with lesson_app.database() as c:
        assert lesson_app.in_night(c)  # still on, as the toast says
    at(clock, 21)
    parent.post("/parent/night/now", data={"csrf_token": token, "action": "skip"})
    assert flash_after(parent, token, "/parent/night", enabled="1", start="20:00", end="07:00") == \
        "Night time saved: 20:00 to 07:00. Tonight stays off until the morning; use Follow the schedule on Today to drop it."
    parent.post("/parent/night/now", data={"csrf_token": token, "action": "schedule"})
    assert flash_after(parent, token, "/parent/night", enabled="1", start="20:00", end="07:00") == \
        "Night time saved: 20:00 to 07:00."


def test_permanent_removes_and_dismissals_ask_first(parent, smore, fake_claude):
    add_game(parent)
    token = csrf(parent)
    parent.post("/parent/websites", data={"csrf_token": token, "name": "PBS Kids", "url": "https://pbskids.org"})
    parent.post("/parent/school/items", data={"csrf_token": token, "kind": "event", "day": "2026-12-04",
                                              "title": "Picture day"})
    parent.post("/parent/school/items", data={"csrf_token": token, "kind": "todo", "day": "", "title": "Sign the form"})
    upload(parent, files=[("files", ("hw.png", PNG, "image/png"))])  # a draft set waiting in Review
    html = parent.get("/parent").text
    sections = dict(re.findall(r'<section class="tab[^"]*" id="([\w-]+)"[^>]*>(.*?)</section>', html, re.S))
    forms = {
        "games": r'<form action="/parent/games/\d+/delete"[^>]*>',
        "websites": r'<form action="/parent/websites/\d+/delete"[^>]*>',
        "school": r'<form action="/parent/school/items/\d+/delete"[^>]*>',
        "review": r'<form action="/parent/questions/\d+/delete"[^>]*>',
    }
    for page, pattern in forms.items():
        found = re.findall(pattern, sections[page])
        assert found, page
        assert all("data-confirm=" in form for form in found), (page, found)
    assert len(re.findall(forms["school"], sections["school"])) == 2  # the date and the to-do
    # Claude's suggestions: Dismiss asks first on Today and on Review (both templates)
    for name in ("_today.html", "_review.html"):
        template = (Path(lesson_app.__file__).parent / "templates" / "parent" / name).read_text()
        dismiss = re.findall(r'<form action="/parent/suggestions/\{\{ \w+\.id \}\}/dismiss"[^>]*>', template)
        assert dismiss and all("data-confirm=" in form for form in dismiss), name


def test_palette_only_shows_grounded_mode_and_questions_need_a_known_subject(parent):
    html = parent.get("/parent").text
    start = re.search(r'<button[^>]*data-cmd-action="Start Grounded Mode"[^>]*>', html).group(0)
    assert "data-cmd-reveal=" in start
    parent.post("/parent/rewards", data={"csrf_token": csrf(parent), "action": "ground", "days": ""})
    end = re.search(r'<button[^>]*data-cmd-action="End Grounded Mode"[^>]*>', parent.get("/parent").text).group(0)
    assert "data-cmd-reveal=" in end
    js = (Path(lesson_app.__file__).parent / "static" / "parent.js").read_text()
    assert "button.hasAttribute('data-cmd-reveal')" in js
    # an unknown subject in the address (#questions/zzz) isn't used or remembered; only the chips' subjects count
    assert "[...questions.querySelectorAll('[data-subject-filter]')].some((b) => b.dataset.subjectFilter === s)" in js
    assert "filterQuestions(subject, !odd)" in js


REAL_EMOJI_CHECK = lesson_app.emoji_font_missing  # conftest swaps in a stand-in for every test


def test_a_pi_without_an_emoji_font_is_told_how_to_fix_it(parent, monkeypatch):
    """Raspberry Pi OS has no colour emoji font, so 📚 shows as an empty box on his screen until it's installed."""
    import subprocess as sp
    monkeypatch.setattr(lesson_app, "emoji_font_missing", REAL_EMOJI_CHECK)
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: "/usr/bin/fc-list" if name == "fc-list" else None)
    answers = {"out": ""}
    monkeypatch.setattr(lesson_app.subprocess, "run",
                        lambda cmd, **kw: sp.CompletedProcess(cmd, 0, stdout=answers["out"], stderr=""))
    monkeypatch.setitem(lesson_app._emoji_font, "at", 0.0)
    assert lesson_app.emoji_font_missing() is True
    assert "fonts-noto-color-emoji" in parent.get("/parent").text
    answers["out"] = "Noto Color Emoji\n"
    assert lesson_app.emoji_font_missing() is True  # remembered for a few minutes
    lesson_app._emoji_font["at"] = 0.0
    assert lesson_app.emoji_font_missing() is False
    assert "fonts-noto-color-emoji" not in parent.get("/parent").text
    monkeypatch.setattr(lesson_app.shutil, "which", lambda name: None)  # not a Linux desktop: nothing to say
    lesson_app._emoji_font["at"] = 0.0
    assert lesson_app.emoji_font_missing() is False


# ---- night video cards: he picks one of the parent's videos ------------------------------------------------------
def test_he_can_pick_his_favourite_night_video_from_cards(parent, clock, monkeypatch):
    asked = []

    def youtube(kind, item):
        asked.append(item)
        return {"title": f"Sleepy <b>{item[:3]}</b> song", "thumb": "https://i.ytimg.com/vi/x/hq.jpg"} \
            if kind == "video" else {}
    monkeypatch.setattr(lesson_app, "youtube_oembed", youtube)
    night_list = f"Ocean waves https://youtu.be/{V1}\nhttps://www.youtube.com/watch?v={V2}"
    assert night_form(parent, playlist=night_list, cards="1").status_code == 303
    assert asked == [V2]  # a card with a name typed needs no title from YouTube
    night_form(parent, playlist=night_list, cards="1")
    assert asked == [V2]  # already known: not asked again
    at(clock, 21)
    page = parent.get("/").text
    assert 'id="pick-button"' in page and "Pick a video" in page
    assert "Ocean waves" in page and "Sleepy &lt;b&gt;" in page  # YouTube's title is text, never markup
    assert f'src="https://i.ytimg.com/vi/{V1}/hqdefault.jpg"' in page
    # the autoplay at night time is unchanged: a player starts on its own
    assert 'data-on="1"' in page and "autoplay=1" in page
    # he taps the second card: it plays now, then the rest of the list
    reply = parent.post("/night/pick", json={"kind": "video", "id": V2})
    assert reply.status_code == 200 and f"/embed/{V2}?autoplay=1" in reply.json()["embed"]
    for _ in range(5):  # stays his pick when the page reloads tonight
        assert f"/embed/{V2}?autoplay=1" in parent.get("/").text
    assert '<span class="now">Playing now</span>' in parent.get("/").text
    # picking turns the video back on
    parent.post("/night/video", json={"on": False})
    parent.post("/night/pick", json={"kind": "video", "id": V1})
    assert 'data-on="1"' in parent.get("/").text
    # only the parent's list, only at night
    assert parent.post("/night/pick", json={"kind": "video", "id": "dQw4w9WgXcQ"}).status_code == 404
    assert parent.post("/night/pick", json={"kind": "playlist", "id": V1}).status_code == 404
    assert parent.post("/night/pick", data="nope").status_code == 400
    at(clock, 21, day=2)  # the next night starts fresh: no pick
    assert '<span class="now">' not in parent.get("/").text
    at(clock, 12, day=3)
    assert parent.post("/night/pick", json={"kind": "video", "id": V1}).status_code == 409
    # the parent sees the cards; switched off, he gets no picker and can't pick
    tab = parent.get("/parent").text
    assert "The cards he sees" in tab and "Ocean waves" in tab
    night_form(parent, playlist=night_list)  # the box unticked
    at(clock, 21, day=3)
    assert 'id="pick-button"' not in parent.get("/").text
    assert parent.post("/night/pick", json={"kind": "video", "id": V1}).status_code == 403
    assert "Picking is off" in parent.get("/parent").text


REAL_OEMBED = lesson_app.youtube_oembed  # conftest swaps in a stand-in for every test


def test_night_card_names_and_youtube_titles(monkeypatch):
    assert lesson_app.night_label("Ocean waves https://youtu.be/abcdefghijk") == "Ocean waves"
    assert lesson_app.night_label("Bedtime – https://www.youtube.com/watch?v=abcdefghijk") == "Bedtime"
    assert lesson_app.night_label("https://youtu.be/abcdefghijk") == ""
    assert lesson_app.night_label("Song youtu.be/abcdefghijk") == "Song"
    # YouTube's answer, checked: a title (text), and a picture only from i.ytimg.com
    answers = {"body": json.dumps({"title": "  Rain   sounds ", "thumbnail_url": "https://i.ytimg.com/vi/a/hq.jpg"})}
    monkeypatch.setattr(lesson_app, "fetch_limited", lambda url, limit, timeout=15: (answers["body"].encode(), url))
    oembed = REAL_OEMBED
    assert oembed("video", "abcdefghijk") == {"title": "Rain sounds", "thumb": "https://i.ytimg.com/vi/a/hq.jpg"}
    answers["body"] = "not json"
    assert oembed("video", "abcdefghijk") == {}
    answers["body"] = json.dumps({"title": 5})
    assert oembed("video", "abcdefghijk") == {}
    assert lesson_app.night_thumb("playlist", "PLx", {"thumb": "https://evil.example/x.jpg"}) == ""
    assert lesson_app.night_thumb("playlist", "PLx", {"thumb": "https://i.ytimg.com/vi/a/hq.jpg"}) == \
        "https://i.ytimg.com/vi/a/hq.jpg"


def test_the_night_screen_works_with_a_mouse(parent, clock):
    """The pointer used to stay hidden over the video, so with a mouse nothing could be found or clicked. Now moving
    the mouse shows it and his buttons; it hides only while the mouse is still."""
    night_form(parent, cards="1")
    at(clock, 21)
    page = parent.get("/").text
    shield = re.search(r"\.shield \{[^}]*\}", page).group(0)
    assert "cursor: none" not in shield and "body.idle .shield { cursor: none; }" in page
    assert "addEventListener('pointermove'" in page and "classList.remove('idle')" in page


def test_a_stopped_updater_never_leaves_the_card_stuck(parent, updates):
    """On the Pi the updater was stopped part-way: its status said "running" and the card showed "Updating now..."
    with both buttons greyed out. Now the card asks whether the updater is still running."""
    import json as _json
    import os as _os
    updates["folder"].mkdir()
    status = updates["folder"] / "update-status.json"
    status.write_text(_json.dumps({"state": "running", "old": "abc1234", "at": lesson_app.now_ts() - 300}))
    updates["alive"] = True  # still working: wait for it
    assert parent.get("/parent/update/status").json()["busy"] is True
    updates["alive"] = None  # can't tell: as before, trust the status
    assert parent.get("/parent/update/status").json()["busy"] is True
    updates["alive"] = False  # it's gone: say so, and the buttons work again
    assert parent.get("/parent/update/status").json() == {"busy": False, "state": "stopped",
                                                          "at": _json.loads(status.read_text())["at"]}
    page = parent.get("/parent").text
    assert "stopped before it finished" in page and 'data-update-busy="1"' not in page
    assert parent.post("/parent/update/start", data={"csrf_token": csrf(parent), "action": "update"}).status_code == 303
    # a fresh "running" (the updater only just started) isn't called stopped
    status.write_text(_json.dumps({"state": "running", "old": "abc1234", "at": lesson_app.now_ts()}))
    (updates["folder"] / "update-request").unlink()
    assert parent.get("/parent/update/status").json()["busy"] is True
    # a request nobody picks up: waited for 2 minutes, then the card says the updater didn't start
    status.write_text(_json.dumps({"state": "done", "old": "a", "new": "b", "at": lesson_app.now_ts()}))
    request = updates["folder"] / "update-request"
    request.write_text("update")
    assert parent.get("/parent/update/status").json()["busy"] is True
    import time as _time
    old = _time.time() - 300
    _os.utime(request, (old, old))
    assert parent.get("/parent/update/status").json()["busy"] is False
    assert "The updater didn't start" in parent.get("/parent").text
    updates["alive"] = True  # it's running after all: wait
    assert parent.get("/parent/update/status").json()["busy"] is True


def test_the_updater_records_done_before_its_last_step_and_a_stop(tmp_path, monkeypatch):
    clone, publish = make_repo(tmp_path)
    updater, calls = load_updater(tmp_path, monkeypatch, clone)
    monkeypatch.setattr(updater, "answering", lambda: True)
    seen = []
    real_run = updater.run

    def run(args, timeout=1800):
        if "--stop-guard" in args:  # the last step: the result is already recorded
            seen.append(json.loads(updater.STATUS.read_text())["state"])
        return real_run(args, timeout)
    monkeypatch.setattr(updater, "run", run)
    publish("v2", {"app.txt": "v2\n"})
    updater.REQUEST.parent.mkdir(parents=True)
    updater.REQUEST.write_text("update")
    updater.main()
    assert seen == ["done"]
    # stopped part-way by systemd (SIGTERM): it leaves "failed", never "running"
    import signal as _signal

    def update():
        updater.write_status(state="running", old="abc1234")
        _signal.raise_signal(_signal.SIGTERM)
    monkeypatch.setattr(updater, "update", update)
    updater.REQUEST.write_text("update")
    with pytest.raises(SystemExit):
        updater.main()
    status = json.loads(updater.STATUS.read_text())
    assert status["state"] == "failed" and "stopped part-way" in status["message"]
    _signal.signal(_signal.SIGTERM, _signal.SIG_DFL)
    _signal.signal(_signal.SIGHUP, _signal.SIG_DFL)


def test_the_night_player_is_never_blocked_at_the_switch(parent, clock, policy):
    """Two nights running his screen went white with a small (i) at bedtime: the night screen started YouTube's
    player before Chromium had read the night's rules, so the day's rules blocked it. Now the player's sites are
    allowed from 10 minutes before, the player waits when the rules only just changed, and the page checks that
    the player really loaded (and starts it again if not)."""
    night_form(parent, start="21:30")  # 21:30 to 07:00 (after his evening checklist)
    at(clock, 21, 10)
    with lesson_app.database() as c:
        day = lesson_app.policy_document(c)["URLAllowlist"]
    assert "youtube-nocookie.com" not in day  # not yet
    at(clock, 21, 22)
    with lesson_app.database() as c:
        early = lesson_app.policy_document(c)["URLAllowlist"]
        assert lesson_app.night_soon(c)
    assert "youtube-nocookie.com" in early and "googlevideo.com" in early
    assert set(day) <= set(early)  # on top of what he has: nothing he's using closes early
    # tonight switched off: nothing early either
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "skip"})
    with lesson_app.database() as c:
        assert not lesson_app.night_soon(c)
        assert "youtube-nocookie.com" not in lesson_app.policy_document(c)["URLAllowlist"]
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "schedule"})
    parent.get("/")  # his screen, a few minutes before: the early rules are written then
    assert "youtube-nocookie.com" in policy()["URLAllowlist"]
    # at bedtime Chromium already has them, so the player starts straight away
    at(clock, 21, 30)
    page = parent.get("/").text
    assert 'data-wait="0' in page and "youtube-nocookie.com" in policy()["URLAllowlist"]
    assert "enablejsapi=1" in page and "event: 'listening'" in page and "MAX_TRIES" in page
    # "Start night mode now" changes the rules at once: the player waits for them too
    at(clock, 15, 0, day=2)
    parent.get("/")  # his screen in the afternoon: the day's rules
    assert "youtube-nocookie.com" not in policy()["URLAllowlist"]
    clock.t += 60
    parent.post("/parent/night/now", data={"csrf_token": csrf(parent), "action": "start"})
    page = parent.get("/").text
    wait = float(re.search(r'data-wait="([\d.]+)"', page).group(1))
    assert 0 < wait <= lesson_app.POLICY_SETTLE
    clock.t += lesson_app.POLICY_SETTLE + 1  # a reload a little later: no wait
    assert 'data-wait="0' in parent.get("/").text
