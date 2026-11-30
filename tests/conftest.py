import json
import os
import re
import tempfile

# Must be set before app is imported so it never touches the real data folder.
os.environ["LESSON_GATE_DATA"] = tempfile.mkdtemp(prefix="lesson-gate-import-")
os.environ.update(PARENT_PASSWORD="test-password", PARENT_PIN="13579", SECRET_KEY="test-secret-key-for-sessions")
# Never the checkout's real gaming PC: app.py loads .env, which doesn't replace values that are already set.
os.environ.update(STEAM_HOST_URL="", STEAM_HOST_TOKEN="", ALLOW_STEAM_LAUNCH="")

import pytest
from fastapi.testclient import TestClient

import app as lesson_app
import questions as qlib

SECRET_MATH = "7731"
SECRET_SPELLING = "zebrafish"
SAMPLE_SENTENCE = lesson_app.DEFAULT_MISSIONS["typing"][1]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LESSON_GATE_DATA", str(tmp_path))
    monkeypatch.delenv("YOUTUBE_DESTINATION_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    lesson_app._failed_logins.clear()
    monkeypatch.setattr(lesson_app, "close_kiosk_browser", lambda: None)  # never touch real processes
    monkeypatch.setattr(lesson_app, "cancel_launch_on_pc", lambda app_id: None)  # nor a real gaming PC
    monkeypatch.setattr(lesson_app, "fetch_game_art_later", lambda app_id: None)  # nor Steam's servers
    return tmp_path


@pytest.fixture
def client(data_dir):
    return TestClient(lesson_app.app, follow_redirects=False)


@pytest.fixture
def parent(client):
    r = client.post("/login", data={"password": "test-password"})
    assert r.status_code == 303
    return client


def csrf(client):
    page = client.get("/parent").text
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def add_question(client, subject, prompt, answer="", qtype="entry", **extra):
    data = {"csrf_token": csrf(client), "subject": subject, "qtype": qtype, "prompt": prompt, "answer": answer}
    data.update(extra)
    return client.post("/parent/questions", data=data)


def retire_seed_questions(client):
    """Remove the seeded demo questions so a test controls the whole bank."""
    with lesson_app.database() as c:
        c.execute("delete from questions where source='seed'")


def question_row(question_id):
    with lesson_app.database() as c:
        row = c.execute("select * from questions where id=?", (question_id,)).fetchone()
        return row["subject"], row["qtype"], row["prompt"], json.loads(row["payload"])


def right_answer(kind, question_id):
    subject, qtype, prompt, payload = question_row(question_id)
    return qlib.solution(qtype, payload, prompt, subject)


def post_answer(client, kind, question_id, value):
    return client.post(f"/round/{kind}/answer", json={"question_id": question_id, "answer": value})


def current(client, kind):
    return client.get(f"/round/{kind}").json()


def answer(client, kind, value):
    """Submit one answer for the current question."""
    q = current(client, kind)["question"]
    return post_answer(client, kind, q["id"], value)


def solve(client, kind):
    """Answer every question correctly until the mission completes. Returns the last reply."""
    reply = None
    for _ in range(30):
        r = client.get(f"/round/{kind}")
        if r.status_code == 409:
            return reply
        q = r.json()["question"]
        reply = post_answer(client, kind, q["id"], right_answer(kind, q["id"])).json()
        if reply["complete"]:
            return reply
    raise AssertionError("round never completed")


def complete_all(client):
    with lesson_app.database() as c:
        kinds = [m["kind"] for m in lesson_app.today_missions(c) if m["status"] != "complete"]
    for kind in kinds:
        assert solve(client, kind)["complete"]
