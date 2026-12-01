import ipaddress
import json
import os
import re
import socket
import tempfile
import urllib.parse

# Must be set before app is imported so it never touches the real data folder.
os.environ["LESSON_GATE_DATA"] = tempfile.mkdtemp(prefix="lesson-gate-import-")
os.environ.update(PARENT_PASSWORD="test-password", PARENT_PIN="13579", SECRET_KEY="test-secret-key-for-sessions",
                  LESSON_GATE_DEBUG="1")  # a back("...") to a page that doesn't exist fails the test
# Never the checkout's real gaming PC: app.py loads .env, which doesn't replace values that are already set.
os.environ.update(STEAM_HOST_URL="", STEAM_HOST_TOKEN="", ALLOW_STEAM_LAUNCH="")
# Nor the checkout's real Family Hub: with these empty, Lesson Gate runs on its own (the hub tests set them).
os.environ.update(HUB_URL="", HUB_KEY="", HUB_PERSON="")

import pytest
from fastapi.testclient import TestClient

import app as lesson_app
import hub_link
import questions as qlib

SECRET_MATH = "7731"
SECRET_SPELLING = "zebrafish"
SAMPLE_SENTENCE = lesson_app.DEFAULT_MISSIONS["typing"][1]


def no_network(method, url, headers, body, timeout):
    raise AssertionError(f"a test tried to reach the network: {method} {url.split('?')[0]}")


_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "", None}


def _proxy_ports() -> set:
    """The ports of any web proxy set in the environment: reaching one is reaching the internet."""
    ports = set()
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        try:
            ports.add(urllib.parse.urlsplit(os.environ.get(name, "")).port)
        except ValueError:
            pass
    return ports - {None}


@pytest.fixture(autouse=True)
def midday(monkeypatch):
    """Every test runs at midday (on today's date, the clock still ticking), so his morning (06:00-08:00) and
    evening (20:00-21:00) checklists and night mode never take over his screen just because of when the
    tests run. Tests that need a time of day use the `clock` fixture, which replaces this."""
    import time as _time
    from datetime import datetime as _datetime
    import app as lesson_app
    noon = _datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    shift = noon - _time.time()
    monkeypatch.setattr(lesson_app, "now_ts", lambda: _time.time() + shift)


@pytest.fixture(autouse=True)
def emoji_font_present(monkeypatch):
    """Tests see a machine with an emoji font, whatever this one has; the emoji-font test checks both cases."""
    import app as lesson_app
    monkeypatch.setattr(lesson_app, "emoji_font_missing", lambda: False)
    # saving the night list asks YouTube for the cards' titles: in tests YouTube "doesn't answer"
    monkeypatch.setattr(lesson_app, "youtube_oembed", lambda kind, item: {})


@pytest.fixture(autouse=True)
def network_guard(monkeypatch):
    """No test reaches the internet. A test may talk to a server it started on this machine (127.0.0.1), but any
    other address, a name lookup for one, or the web proxy fails the test, even when the code swallows the error."""
    tried = []
    proxies = _proxy_ports()
    real_connect, real_connect_ex, real_lookup = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def local(address) -> bool:
        if not isinstance(address, tuple):
            return True  # a Unix socket
        host = address[0]
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host in _LOCAL_NAMES
        return loopback and address[1] not in proxies

    def connect(sock, address):
        if not local(address):
            tried.append(f"connect to {address[0]}:{address[1]}")
            raise OSError("a test tried to reach the network")
        return real_connect(sock, address)

    def connect_ex(sock, address):
        if not local(address):
            tried.append(f"connect to {address[0]}:{address[1]}")
            return 111  # connection refused
        return real_connect_ex(sock, address)

    def lookup(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        try:
            ipaddress.ip_address(name)
            is_name = False
        except (TypeError, ValueError):
            is_name = name not in _LOCAL_NAMES
        if is_name:
            tried.append(f"look up {name}")
            raise socket.gaierror(socket.EAI_NONAME, "a test tried to reach the network")
        return real_lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield
    assert not tried, "a test tried to reach the network: " + ", ".join(tried)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LESSON_GATE_DATA", str(tmp_path))
    monkeypatch.delenv("YOUTUBE_DESTINATION_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    lesson_app._failed_logins.clear()
    monkeypatch.setattr(lesson_app, "close_kiosk_browser", lambda: None)  # never touch real processes
    monkeypatch.setattr(lesson_app, "cancel_launch_on_pc", lambda app_id: None)  # nor a real gaming PC
    monkeypatch.setattr(lesson_app, "fetch_game_art_later", lambda app_id: None)  # nor Steam's servers
    monkeypatch.setattr(hub_link, "transport", no_network)  # nor Family Hub (the hub tests use a FakeHub)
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
