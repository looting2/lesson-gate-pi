import os
import re
import tempfile

# Must be set before app is imported so it never touches the real data folder.
os.environ["LESSON_GATE_DATA"] = tempfile.mkdtemp(prefix="lesson-gate-import-")
os.environ.update(PARENT_PASSWORD="test-password", PARENT_PIN="13579", SECRET_KEY="test-secret-key-for-sessions")

import pytest
from fastapi.testclient import TestClient

import app as lesson_app

SECRET_MATH = "7731"
SECRET_SPELLING = "zebrafish"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LESSON_GATE_DATA", str(tmp_path))
    monkeypatch.delenv("YOUTUBE_DESTINATION_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    lesson_app._failed_logins.clear()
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


def set_question(client, kind, prompt, answer):
    r = client.post(f"/parent/mission/{kind}", data={
        "csrf_token": csrf(client), "title": kind.title(), "prompt": prompt, "answer": answer,
        "active": "1", "required": "1"})
    assert r.status_code == 303


def answer(client, kind, value):
    return client.post(f"/answer/{kind}", json={"answer": value})


def complete_all(client):
    """Correct answers for the seeded default missions."""
    sentence = lesson_app.DEFAULT_MISSIONS["typing"][1]
    for kind, value in (("math", "63"), ("typing", sentence), ("spelling", "school")):
        assert answer(client, kind, value).json()["ok"]
