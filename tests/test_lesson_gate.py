import json
import sqlite3

import pytest

import app as lesson_app
from conftest import SECRET_MATH, SECRET_SPELLING, answer, complete_all, csrf, set_question


def tiles(html):
    return html.count("data-reward-tile")


# ---- child dashboard --------------------------------------------------
def test_incomplete_shows_mission_interface(client):
    html = client.get("/").text
    assert 'id="mission-form"' in html
    assert "Hi, Buddy!" in html
    assert "Choose What You Want to Do" not in html


def test_complete_shows_dashboard_reward_workspace(client):
    complete_all(client)
    html = client.get("/").text
    assert 'class="sidebar"' in html and 'class="workspace"' in html
    assert "Choose What You Want to Do" in html and "Great work! Pick one." in html
    assert html.count("mission-btn done") == 3
    assert "Rewards" in html


def test_complete_shows_exactly_two_tiles_games_first(client):
    complete_all(client)
    html = client.get("/").text
    assert tiles(html) == 2
    assert html.index('id="tile-games"') < html.index('id="tile-youtube"')
    assert 'width="96" height="96"' in html


def test_rewards_hidden_before_completion(client):
    answer(client, "math", "63")
    html = client.get("/").text
    assert tiles(html) == 0
    assert "tile-games" not in html and "/youtube-kids" not in html


def test_completed_mission_cannot_be_reopened(client):
    assert answer(client, "math", "63").json()["ok"]
    assert answer(client, "math", "63").status_code == 409
    html = client.get("/?m=math").text
    assert 'href="/?m=math"' not in html
    assert 'id="mission-form" data-kind="math"' not in html


def test_completion_persists_in_sqlite(client, data_dir):
    assert answer(client, "math", "63").json()["ok"]
    lesson_app._ready_paths.clear()  # simulate a service restart
    row = sqlite3.connect(data_dir / "lesson_gate.db").execute(
        "select status, score from missions where kind='math' and day=?", (lesson_app.today(),)).fetchone()
    assert row == ("complete", 100)
    assert "mission-btn done" in client.get("/").text


def test_wrong_answer_is_encouraging_and_not_complete(client):
    data = answer(client, "math", "1").json()
    assert not data["ok"] and "try again" in data["message"].lower()
    assert tiles(client.get("/").text) == 0


def test_typing_requires_configured_accuracy(client):
    assert not answer(client, "typing", "The little").json()["ok"]


def test_child_html_does_not_expose_answers(parent):
    set_question(parent, "math", "What is 3 x 2577?", SECRET_MATH)
    set_question(parent, "spelling", "A swimming pet that lives in a bowl", SECRET_SPELLING)
    parent.post("/logout")
    for kind in ("math", "spelling"):
        html = parent.get(f"/?m={kind}").text
        assert SECRET_MATH not in html and SECRET_SPELLING not in html


# ---- daily gate -------------------------------------------------------
def test_no_missions_never_unlocks(parent):
    for kind in lesson_app.KINDS:
        parent.post(f"/parent/mission/{kind}", data={
            "csrf_token": csrf(parent), "title": kind, "prompt": "x", "answer": "x"})  # inactive
    assert parent.get("/youtube-kids").status_code == 403
    assert tiles(parent.get("/").text) == 0


def test_new_day_requires_new_missions(client, monkeypatch):
    complete_all(client)
    assert client.get("/youtube-kids").status_code == 302
    monkeypatch.setattr(lesson_app, "today", lambda: "2999-01-01")
    assert client.get("/youtube-kids").status_code == 403


def test_optional_mission_not_needed(parent):
    parent.post("/parent/mission/spelling", data={
        "csrf_token": csrf(parent), "title": "Spelling", "prompt": "p", "answer": "a", "active": "1"})
    for kind, value in (("math", "63"), ("typing", lesson_app.DEFAULT_MISSIONS["typing"][1])):
        answer(parent, kind, value)
    assert parent.get("/youtube-kids").status_code == 302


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
    parent.post("/parent/games/2/toggle", data={"csrf_token": csrf(parent)})
    complete_all(parent)
    html = parent.get("/?m=games").text
    assert "Visible Game" in html and "Hidden Game" not in html
    assert "440" not in html


def test_play_starts_enabled_game_after_completion(parent, steam):
    add_game(parent, "Test Game", "https://store.steampowered.com/app/440/Team_Fortress_2/")
    complete_all(parent)
    assert parent.post("/play/1").status_code == 200
    assert steam == [("pc", "440"), ("link",)]


def test_disabled_game_cannot_be_played(parent, steam):
    add_game(parent)
    complete_all(parent)
    parent.post("/parent/games/1/toggle", data={"csrf_token": csrf(parent)})
    assert parent.post("/play/1").status_code == 404
    assert steam == []


def test_safe_mode_does_not_launch(parent, monkeypatch):
    calls = []
    monkeypatch.setattr(lesson_app, "notify_gaming_pc", lambda a: calls.append(a))
    add_game(parent)
    complete_all(parent)
    assert "Safe test mode" in parent.post("/play/1").json()["message"]
    assert calls == []


def test_games_can_be_added_removed_and_validated(parent):
    assert add_game(parent, "A", "440").status_code == 303
    assert add_game(parent, "Dup", "440").status_code == 409
    assert add_game(parent, "Bad", "not-a-number").status_code == 400
    assert add_game(parent, "Bad", "440; rm -rf /").status_code == 400
    assert parent.post("/parent/games/1/delete", data={"csrf_token": csrf(parent)}).status_code == 303
    assert "No games yet" in parent.get("/parent").text


def test_game_management_requires_parent(client):
    for path in ("/parent/games", "/parent/games/1/toggle", "/parent/games/1/delete"):
        assert client.post(path, data={}).status_code == 403


# ---- parent auth ------------------------------------------------------
@pytest.mark.parametrize("method,path", [
    ("post", "/parent/settings"), ("post", "/parent/rewards"), ("post", "/parent/mission/math"),
    ("post", "/ai/generate"), ("post", "/ai/approve/1"), ("post", "/ai/discard/1"),
    ("post", "/parent/mission/math/reset")])
def test_parent_posts_require_authentication(client, method, path):
    assert getattr(client, method)(path, data={}).status_code == 403


def test_parent_page_requires_login(client):
    html = client.get("/parent").text
    assert "Parent access" in html and "Parent Control Center" not in html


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
    assert parent.get("/youtube-kids").status_code == 403
    assert tiles(parent.get("/").text) == 0


def test_parent_output_is_escaped(parent):
    parent.post("/parent/settings", data={
        "csrf_token": csrf(parent), "child_name": "<script>x</script>", "typing_accuracy": 90})
    assert "<script>x</script>" not in parent.get("/parent").text
    assert "<script>x</script>" not in parent.get("/").text


# ---- Claude drafts ----------------------------------------------------
@pytest.fixture
def fake_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    draft = {"subject": "math", "topic": "addition", "prompt": "40 + 2 = ?", "answer": "424242",
             "hint": "Add tens", "explanation": "40 and 2 make 42"}
    monkeypatch.setattr(lesson_app, "call_claude", lambda *a, **k: dict(draft))


def test_unapproved_draft_not_shown_to_child(parent, fake_claude):
    r = parent.post("/ai/generate", data={"csrf_token": csrf(parent), "subject": "math", "topic": "addition"})
    assert r.status_code == 303
    assert "40 + 2 = ?" in parent.get("/parent").text
    child = parent.get("/").text
    assert "40 + 2" not in child and "424242" not in child


def test_approved_draft_publishes_and_resets_mission(parent, fake_claude):
    assert answer(parent, "math", "63").json()["ok"]
    parent.post("/ai/generate", data={"csrf_token": csrf(parent), "subject": "math", "topic": "addition"})
    assert parent.post("/ai/approve/1", data={"csrf_token": csrf(parent)}).status_code == 303
    child = parent.get("/?m=math").text
    assert "40 + 2 = ?" in child and "424242" not in child
    assert answer(parent, "math", "424242").json()["ok"]
    assert parent.post("/ai/approve/1", data={"csrf_token": csrf(parent)}).status_code == 409


def test_generate_requires_valid_input(parent, fake_claude):
    assert parent.post("/ai/generate", data={"csrf_token": csrf(parent), "subject": "art", "topic": "x"}).status_code == 400
    bad = parent.post("/ai/generate", data={"csrf_token": csrf(parent), "subject": "math", "topic": "x"},
                      files={"file": ("a.png", b"not an image", "image/png")})
    assert bad.status_code == 400


# ---- misc -------------------------------------------------------------
def test_no_handwriting_remains(client):
    assert client.post("/handwriting").status_code in (404, 405)


def test_weekly_report_renders(parent):
    complete_all(parent)
    html = parent.get("/parent").text
    assert "Weekly Progress" in html and "3/3" in html


# ---- services and websites --------------------------------------------
def add_site(client, name="Khan Kids", url="https://www.khanacademy.org/"):
    return client.post("/parent/websites", data={"csrf_token": csrf(client), "name": name, "url": url})


def toggle(client, path):
    return client.post(path, data={"csrf_token": csrf(client)})


def test_website_becomes_tile_and_redirects_after_completion(parent):
    add_site(parent)
    assert parent.get("/site/1").status_code == 403
    complete_all(parent)
    html = parent.get("/").text
    assert tiles(html) == 3 and 'href="/site/1"' in html
    assert "khanacademy.org" not in html
    r = parent.get("/site/1")
    assert r.status_code == 302 and r.headers["location"] == "https://www.khanacademy.org/"


def test_website_without_scheme_gets_https_and_bad_urls_rejected(parent):
    add_site(parent, "Plain", "example.org")
    assert "https://example.org" in parent.get("/parent").text
    assert add_site(parent, "Bad", "javascript:alert(1)").status_code == 400
    assert add_site(parent, "Bad", "ftp://example.org").status_code == 400


def test_disabled_website_hidden_and_blocked(parent):
    add_site(parent)
    complete_all(parent)
    toggle(parent, "/parent/websites/1/toggle")
    assert tiles(parent.get("/").text) == 2
    assert parent.get("/site/1").status_code == 404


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


def test_service_and_website_routes_require_parent(client):
    for path in ("/parent/services/games/toggle", "/parent/websites",
                 "/parent/websites/1/toggle", "/parent/websites/1/delete"):
        assert client.post(path, data={}).status_code == 403
    assert client.get("/site/1").status_code == 403


def test_website_name_is_escaped(parent):
    add_site(parent, "<b>x</b>", "https://example.org")
    complete_all(parent)
    assert "<b>x</b>" not in parent.get("/").text
