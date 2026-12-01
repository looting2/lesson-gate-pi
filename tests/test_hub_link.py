"""Family Hub: hub_link.py (the client) and how Lesson Gate uses it (hub_sync, no-screen days, the Family Hub page).

The hub is a FakeHub that stands in for hub_link.transport, with the same rules as Family Hub's API: a Bearer key
(the key's name becomes the event source), 404 for an unknown person, upsert by your own ref, a changes feed with a
cursor and "more", screen rules, and status keeping only scalars. No test reaches the network.
"""
import email
import html as html_lib
import io
import json
import re
import sqlite3
import urllib.parse
import urllib.request
import urllib.response
from datetime import date, datetime, timedelta

import pytest

import app as lesson_app
import hub_link
from conftest import complete_all, csrf, solve

KEY = "hubkey-0123456789-SECRET-abcdef"
BASE = "http://hub.test:8089"


class FakeHub:
    """Family Hub's JSON API, in memory. Call it like hub_link.transport."""

    def __init__(self, key=KEY, key_name="lessongate"):
        self.keys = {key: key_name}
        self.people = [{"slug": "tyler", "name": "Tyler", "color": "#3b82f6", "role": "child"},
                       {"slug": "sam", "name": "Sam", "color": "#22c55e", "role": "child"},
                       {"slug": "mom", "name": "Mom", "color": "#ef4444", "role": "adult"}]
        self.events = {}      # id -> event, as public_event() shows it
        self.status = {}      # (slug, app) -> what was kept
        self.calls = []       # (method, path, query, headers, body)
        self.clock = 0
        self.page_size = 500
        self.down = False     # can't be reached at all
        self.redirect = False
        self.fail = {}        # path -> (status, error message) to answer instead
        self.on_call = None   # a hook run on every call (e.g. to check the database isn't held)

    # ---- the hub's own data, for the tests to set up --------------------------------------------------------------
    def tick(self):
        self.clock += 1
        return f"2026-12-01T00:00:{self.clock:06d}"

    def add_event(self, title, start, end=None, people=(), no_screens=False, notes="", repeat_days="",
                  repeat_until=None, status="confirmed", source="manual", source_ref=None, location=""):
        eid = len(self.events) + 1
        self.events[eid] = {
            "id": eid, "uid": f"{eid}@family-hub", "title": title, "location": location, "notes": notes,
            "start": start, "end": end or start, "all_day": "T" not in start, "repeat_days": repeat_days,
            "repeat_until": repeat_until, "status": status, "source": source, "source_ref": source_ref,
            "updated_at": self.tick(), "deleted_at": None, "ride": "auto", "no_screens": no_screens,
            "people": sorted(people)}
        return eid

    def slugs(self):
        return {p["slug"] for p in self.people}

    # ---- the transport ----------------------------------------------------------------------------------------------
    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        data = json.loads(body) if body else None
        self.calls.append((method, parts.path, query, dict(headers), data))
        if self.on_call:
            self.on_call()
        if self.down:
            raise hub_link.HubError("Can't reach Family Hub. Is it running, and is HUB_URL right?", unreachable=True)
        assert f"{parts.scheme}://{parts.netloc}" == BASE, url
        assert timeout and timeout <= 30
        if self.redirect:
            return 302, b""
        if parts.path in self.fail:
            status, message = self.fail[parts.path]
            return status, json.dumps({"error": message}).encode()
        auth = headers.get("Authorization", "")
        name = self.keys.get(auth[7:]) if auth.startswith("Bearer ") else None
        if not name:
            return 401, json.dumps({"error": "sign in or send an API key"}).encode()
        status, answer = self.route(method, parts.path, query, data, name)
        return status, json.dumps(answer).encode()

    def route(self, method, path, query, data, name):
        if method == "GET" and path == "/api/people":
            return 200, self.people
        if method == "GET" and path == "/api/screen-rules":
            try:
                day = date.fromisoformat(query.get("date", ""))
            except ValueError:
                return 400, {"error": "date must be YYYY-MM-DD"}
            if query.get("person") not in self.slugs():
                return 404, {"error": "unknown person"}
            reasons = [e["title"] for e in self.occurrences(day, query["person"]) if e["no_screens"]]
            return 200, {"date": day.isoformat(), "person": query["person"], "no_rewards": bool(reasons),
                         "reasons": reasons}
        if method == "POST" and path.startswith("/api/status/"):
            slug = path.rsplit("/", 1)[1]
            if slug not in self.slugs():
                return 400, {"error": f"Unknown person '{slug}'."}
            if not isinstance(data, dict):
                return 400, {"error": "send a JSON object"}
            self.status[(slug, name)] = {k: data[k] for k in list(data)[:20]
                                         if isinstance(data[k], (str, int, float, bool)) or data[k] is None}
            return 200, {"ok": True}
        if path.startswith("/api/events/ref/") and method in ("PUT", "DELETE"):
            ref = urllib.parse.unquote(path[len("/api/events/ref/"):])[:120]
            found = next((e for e in self.events.values() if e["source"] == name and e["source_ref"] == ref), None)
            if method == "DELETE":
                if found:
                    found.update(deleted_at=self.tick(), updated_at=self.clock_stamp())
                return 200, {"deleted": bool(found)}
            if any(p not in self.slugs() for p in data.get("people") or []):
                return 400, {"error": "Unknown person."}
            fields = {"title": data["title"], "notes": data.get("notes", ""), "start": data["date"],
                      "end": data.get("end_date") or data["date"], "people": sorted(data.get("people") or [])}
            if found:
                found.update(fields, deleted_at=None, updated_at=self.tick())
                return 200, found
            eid = self.add_event(fields["title"], fields["start"], fields["end"], fields["people"],
                                 notes=fields["notes"], source=name, source_ref=ref)
            return 201, self.events[eid]
        if method == "GET" and path == "/api/changes":
            since = query.get("since", "")
            rows = sorted((e for e in self.events.values() if e["updated_at"] > since),
                          key=lambda e: (e["updated_at"], e["id"]))[:self.page_size]
            return 200, {"cursor": rows[-1]["updated_at"] if rows else since, "more": len(rows) == self.page_size,
                         "events": [dict(e) for e in rows]}
        return 404, {"error": "Not found"}

    def clock_stamp(self):
        return f"2026-12-01T00:00:{self.clock:06d}"

    def occurrences(self, day, person):
        out = []
        for e in self.events.values():
            if e["deleted_at"] or e["status"] != "confirmed" or (e["people"] and person not in e["people"]):
                continue
            if list(hub_link.expand(e, day, day)):
                out.append(e)
        return out

    def paths(self, method=None):
        return [path for m, path, *_ in self.calls if method in (None, m)]


@pytest.fixture
def hub(data_dir, monkeypatch):
    """Lesson Gate connected to a FakeHub, as him (HUB_PERSON=tyler)."""
    fake = FakeHub()
    monkeypatch.setenv("HUB_URL", BASE + "/")
    monkeypatch.setenv("HUB_KEY", KEY)
    monkeypatch.setenv("HUB_PERSON", "tyler")
    monkeypatch.setattr(hub_link, "transport", fake)
    lesson_app._hub_kick.clear()
    return fake


def sync(now=None):
    with lesson_app.database() as c:
        return lesson_app.hub_sync(c, now or datetime.now())


def state():
    with lesson_app.database() as c:
        return lesson_app.gate(c)


def setting(key, default=""):
    with lesson_app.database() as c:
        return lesson_app.get_setting(c, key, default)


def hub_page(client):
    page = client.get("/parent").text
    return page, page.split('<section class="tab stack setup" id="hub"', 1)[1].split("</section>", 1)[0]


def toast(client):
    page = client.get("/parent").text
    ok = re.search(r'<p class="notice flash" role="status"><span>(.*?)</span>', page, re.S)
    bad = re.search(r'<p class="notice flash-error" role="alert"><span>(.*?)</span>', page, re.S)
    return (html_lib.unescape(ok.group(1)) if ok else None, html_lib.unescape(bad.group(1)) if bad else None)


# ---- not set up: Lesson Gate on its own, exactly as before ------------------------------------------------------
def test_without_the_hub_nothing_changes_and_nothing_is_sent(parent):
    lesson_app._hub_kick.clear()
    with lesson_app.database() as c:
        report = lesson_app.hub_sync(c, datetime.now())
        lesson_app.set_setting(c, "hub_rules", json.dumps(  # even a leftover rule from when it was set up...
            {"date": lesson_app.today(), "person": "", "no_rewards": True, "reasons": ["Soccer"]}))
    assert report["ok"] is False and report["done"] == []
    complete_all(parent)
    s = state()
    assert s["unlocked"] and s["no_screens"] == "" and not s["hub_closed"]  # ...means nothing now
    parent.post("/parent/time/add", data={"csrf_token": csrf(parent), "minutes": 15})
    assert not lesson_app._hub_kick.is_set()  # no sync is even started
    page, section = hub_page(parent)
    assert 'data-tab="hub"' in page and "Family Hub" in page
    assert "Not set up" in section and 'id="hub-setup"' in section
    assert 'action="/parent/hub/connect"' in section and 'type="password" name="key"' in section
    assert "lessongate:" in section and "HUB_URL" in section  # where the key is; .env still works
    assert 'action="/parent/hub/sync"' not in section and "Family Hub: no screen" not in page
    r = parent.post("/parent/hub/sync", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#hub"
    assert toast(parent)[1] == "Family Hub isn't connected yet: enter its address and key above."


def test_half_set_up_or_a_bad_address_says_what_to_fix(parent, monkeypatch):
    monkeypatch.setenv("HUB_URL", "http://hub.test:8089")
    section = hub_page(parent)[1]
    assert "HUB_KEY is missing" in section and "Not set up" in section
    monkeypatch.setenv("HUB_KEY", KEY)
    monkeypatch.setenv("HUB_URL", "http://me:pw@hub.test:8089")
    section = hub_page(parent)[1]
    assert "must not have a user name or password" in section and KEY not in section
    with lesson_app.database() as c:
        assert lesson_app.hub_sync(c)["ok"] is False


def test_hub_url_must_be_a_plain_http_address():
    assert hub_link.base_url(" http://10.168.0.224:8089/ ") == "http://10.168.0.224:8089"
    assert hub_link.base_url("https://hub.example.org") == "https://hub.example.org"
    assert hub_link.base_url("http://hub.local:8089/family/") == "http://hub.local:8089/family"
    for bad in ("", "hub.local:8089", "ftp://hub.local", "http://", "http://u:p@hub.local", "http://u@hub.local",
                "http://hub.local:port", "http://hub.local/?key=1", "javascript:alert(1)", "file:///etc/passwd"):
        with pytest.raises(hub_link.HubError):
            hub_link.base_url(bad)


# ---- the client ---------------------------------------------------------------------------------------------------
def test_the_key_goes_only_in_the_header(hub):
    assert hub_link.call(BASE, KEY, "GET", "/api/people") == hub.people
    method, path, query, headers, body = hub.calls[-1]
    assert headers["Authorization"] == f"Bearer {KEY}" and KEY not in path and KEY not in json.dumps(query)
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(BASE, "wrong-key", "GET", "/api/people")
    assert err.value.status == 401 and "didn't accept the key" in str(err.value)


def test_errors_are_short_friendly_and_never_carry_the_key(hub):
    hub.fail["/api/people"] = (400, f"bad request with {KEY} in it\n" + "x" * 500)
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(BASE, KEY, "GET", "/api/people")
    assert KEY not in str(err.value) and str(err.value).startswith("Family Hub said: bad request with")
    assert len(str(err.value)) < 240 and "\n" not in str(err.value)
    hub.fail["/api/people"] = (500, "")
    with pytest.raises(hub_link.HubError, match=r"had a problem \(error 500\)"):
        hub_link.call(BASE, KEY, "GET", "/api/people")
    hub.fail.clear()
    hub.down = True
    with pytest.raises(hub_link.HubError, match="Can't reach Family Hub"):
        hub_link.call(BASE, KEY, "GET", "/api/people")


def test_odd_or_huge_answers_are_refused(monkeypatch):
    monkeypatch.setattr(hub_link, "transport", lambda *a: (200, b"<html>not json</html>"))
    with pytest.raises(hub_link.HubError, match="can't read"):
        hub_link.call(BASE, KEY, "GET", "/api/people")
    monkeypatch.setattr(hub_link, "transport", lambda *a: (200, b"[" + b" " * hub_link.MAX_BYTES + b"]"))
    with pytest.raises(hub_link.HubError, match="more than"):
        hub_link.call(BASE, KEY, "GET", "/api/people")
    with pytest.raises(hub_link.HubError):
        hub_link.clean_people({"slug": "tyler"})
    people = hub_link.clean_people([{"slug": "tyler", "name": "  Ty\nler ", "role": "child"}, {"slug": "Bad Slug"},
                                    {"slug": "tyler", "name": "again"}, "junk", {"slug": "mom", "role": "adult"},
                                    {"slug": "x" * 41}])
    assert people == [{"slug": "tyler", "name": "Ty ler", "role": "child"}, {"slug": "mom", "name": "mom", "role": "adult"}]
    day = "2026-12-05"
    with pytest.raises(hub_link.HubError):  # an answer about another day
        hub_link.clean_screen_rules({"date": "2026-12-04", "no_rewards": True, "reasons": []}, day)
    with pytest.raises(hub_link.HubError):
        hub_link.clean_screen_rules({"date": day, "no_rewards": "yes", "reasons": []}, day)
    rule = hub_link.clean_screen_rules({"date": day, "no_rewards": True, "reasons": ["A" * 300, 5, None, "Meet"]}, day)
    assert rule == {"date": day, "no_rewards": True, "reasons": ["A" * 120, "Meet"]}


class _StubHTTP(urllib.request.HTTPHandler):
    """Answers every http request with a redirect to another host, without any network."""
    opened = []

    def http_open(self, req):
        self.opened.append((req.full_url, req.get_header("Authorization")))
        headers = email.message_from_string("Location: http://evil.example/steal\nContent-Length: 0\n\n")
        response = urllib.response.addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
        response.msg = "Found"
        return response


def test_redirects_are_never_followed(monkeypatch):
    """A redirect could carry the key to another host: the real transport stops at the first answer."""
    _StubHTTP.opened = []
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), hub_link._NoRedirects, _StubHTTP)
    monkeypatch.setattr(hub_link, "_opener", opener)
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(BASE, KEY, "GET", "/api/people")
    assert "redirect" in str(err.value) and err.value.status == 302
    assert _StubHTTP.opened == [(BASE + "/api/people", f"Bearer {KEY}")]  # asked once, never at evil.example
    # the real opener has the same two guards: no redirects, no proxy (the key goes straight to the hub)
    monkeypatch.undo()
    handlers = hub_link._opener.handlers
    assert any(isinstance(h, hub_link._NoRedirects) for h in handlers)
    assert not any(type(h) is urllib.request.HTTPRedirectHandler for h in handlers)
    assert all(h.proxies == {} for h in handlers if isinstance(h, urllib.request.ProxyHandler))


# ---- pure helpers -------------------------------------------------------------------------------------------------
def test_expand_repeats_like_the_hub():
    weekly = {"start": "2026-12-01T16:00", "end": "2026-12-01T17:30", "repeat_days": "MO,WE",
              "repeat_until": "2026-12-14"}
    got = list(hub_link.expand(weekly, date(2026, 11, 25), date(2026, 12, 31)))
    assert got == [("2026-12-02T16:00", "2026-12-02T17:30"), ("2026-12-07T16:00", "2026-12-07T17:30"),
                   ("2026-12-09T16:00", "2026-12-09T17:30"), ("2026-12-14T16:00", "2026-12-14T17:30")]
    forever = {"start": "2026-12-01", "end": "2026-12-01", "repeat_days": "SA", "repeat_until": None}
    assert [s for s, _ in hub_link.expand(forever, date(2026, 12, 1), date(2026, 12, 13))] == ["2026-12-05", "2026-12-12"]
    trip = {"start": "2026-12-03", "end": "2026-12-05", "repeat_days": ""}
    assert list(hub_link.expand(trip, date(2026, 12, 5), date(2026, 12, 9))) == [("2026-12-03", "2026-12-05")]
    assert list(hub_link.expand(trip, date(2026, 12, 6), date(2026, 12, 9))) == []


def test_same_event_ignores_case_punctuation_and_time():
    assert hub_link.same_event("Pajama Day!", "2026-12-04") == hub_link.same_event("pajama day", "2026-12-04T08:00")
    assert hub_link.same_event("Pajama Day", "2026-12-04") != hub_link.same_event("Pajama Day", "2026-12-05")
    assert hub_link.same_event("Pajama Day", "2026-12-04") != hub_link.same_event("Pajama Night", "2026-12-04")
    assert hub_link.title_key("🎉 Spirit-Day (wear blue)") == "spiritdaywearblue"


def test_events_from_the_hub_are_checked():
    good = {"id": 7, "uid": "7@family-hub", "title": " Soccer\n", "location": "Field 2", "notes": "Bring cleats",
            "start": "2026-12-05T09:00", "end": "2026-12-05T11:00", "all_day": False, "repeat_days": "SA",
            "repeat_until": "2027-01-30", "status": "confirmed", "source": "manual", "source_ref": None,
            "people": ["tyler", "Not A Slug", 3], "no_screens": True, "updated_at": "2026-12-01T10:00:00",
            "deleted_at": None}
    e = hub_link.clean_event(good)
    assert e["title"] == "Soccer" and e["people"] == ["tyler"] and e["no_screens"] is True
    assert e["repeat_days"] == "SA" and e["notes"] == "Bring cleats" and e["deleted_at"] is None
    for bad in ({"id": "7"}, {"id": True}, {"start": "2026-13-05"}, {"start": "next week"},
                {"end": "2026-12-04T09:00"}, {"repeat_days": "MO,XX"}, {"repeat_days": "MO,"},
                {"repeat_until": "soon"}, {"start": "2026-12-05T25:00"}):
        assert hub_link.clean_event({**good, **bad}) is None, bad
    assert hub_link.clean_event("junk") is None
    odd = hub_link.clean_event({**good, "title": "", "status": "weird", "no_screens": "yes", "notes": 5})
    assert odd["title"] == "(no title)" and odd["status"] == "pending" and odd["no_screens"] is False and odd["notes"] == ""


# ---- sync: his status for the wall ------------------------------------------------------------------------------
def test_sync_reports_his_day_to_the_wall(hub, parent):
    solve(parent, "math")
    now = datetime.now().replace(hour=15, minute=4)
    report = sync(now)
    assert report == {"ok": True, "done": ["people", "rules", "events", "status"], "errors": []}
    body = hub.status[("tyler", "lessongate")]
    assert set(body) == {"missions_done", "missions_total", "complete", "grounded", "unlocked", "night",
                         "rewards_open", "reward_minutes_left", "stars", "streak", "updated"}
    assert body["rewards_open"] == body["unlocked"]
    assert body["missions_done"] == 1 and body["missions_total"] == 3 and body["complete"] is False
    assert body["grounded"] is False and body["unlocked"] is False and body["night"] is False
    assert body["reward_minutes_left"] == 45 and body["stars"] >= 5 and body["streak"] == 0
    assert body["updated"] == "15:04"
    sent = [b for m, p, q, h, b in hub.calls if m == "POST"][-1]
    assert all(v is None or isinstance(v, (str, int, float, bool)) for v in sent.values()) and len(sent) <= 20
    assert setting("hub_last_error") == "" and setting("hub_last_ok_at") == now.isoformat(timespec="seconds")
    # finishing everything (and Grounded Mode) shows up on the next sync
    complete_all(parent)
    parent.post("/parent/rewards", data={"csrf_token": csrf(parent), "action": "ground", "days": "1"})
    sync()
    body = hub.status[("tyler", "lessongate")]
    assert body["complete"] is True and body["grounded"] is True and body["unlocked"] is False


def test_changes_ask_for_a_sync_soon(hub, parent):
    assert not lesson_app._hub_kick.is_set()
    solve(parent, "math")  # a mission done
    assert lesson_app._hub_kick.is_set()
    lesson_app._hub_kick.clear()
    parent.post("/parent/rewards", data={"csrf_token": csrf(parent), "action": "override"})
    assert lesson_app._hub_kick.is_set()
    assert hub.calls == []  # the background thread syncs, not the request


def test_one_failing_step_does_not_stop_the_others(hub):
    hub.fail["/api/people"] = (500, "people are down")
    report = sync()
    assert report["ok"] is False and report["done"] == ["rules", "events", "status"]
    assert report["errors"] == ["Family Hub said: people are down"]
    assert setting("hub_last_error") == "Family Hub said: people are down" and setting("hub_last_ok_at") == ""
    hub.fail.clear()
    assert sync()["ok"] and setting("hub_last_error") == ""


def test_sync_never_holds_the_database_while_waiting(hub, data_dir):
    """His screen writes to the database every few seconds: a slow hub must not block it."""
    def write_from_elsewhere():
        other = sqlite3.connect(data_dir / "lesson_gate.db", timeout=0.2)
        other.execute("insert or replace into settings values('probe', '1')")
        other.commit()
        other.close()
    hub.on_call = write_from_elsewhere
    assert sync()["ok"]
    assert hub.paths() == ["/api/people", "/api/screen-rules", "/api/changes", "/api/status/tyler"]


# ---- no-screen days -------------------------------------------------------------------------------------------------
def test_a_no_screen_day_closes_rewards_and_says_why(hub, parent):
    today = lesson_app.today()
    hub.add_event("Soccer tournament", today, people=["tyler"], no_screens=True, notes="SECRET-NOTE carpool with Ann")
    hub.add_event("Sam's party", today, people=["sam"], no_screens=True)  # someone else's day doesn't count
    sync()
    s = state()
    assert s["no_screens"] == "Soccer tournament" and s["hub_closed"] and not s["unlocked"]
    complete_all(parent)
    parent.post("/logout")
    child = parent.get("/").text
    assert "No screen-time rewards today: Soccer tournament." in child and "data-reward-tile" not in child
    assert "Great work! You finished today's missions." in child
    assert "SECRET-NOTE" not in child and "Sam" not in child
    assert parent.get("/youtube-kids").status_code in (303, 403, 409)
    with lesson_app.database() as c:  # an open reward closes, and the guard says why
        assert lesson_app.reward_paused_reason(c, {"service": "youtube"}) == "no screens"
        assert "No screen-time rewards today" in lesson_app.STOP_WORDS["no screens"]
    parent.post("/login", data={"password": "test-password"})
    page = parent.get("/parent").text
    today_tab = page.split('id="today"', 1)[1].split("</section>", 1)[0]
    assert "Family Hub: no screen time today (Soccer tournament)" in today_tab
    unlock = re.search(r'<button name="action" value="override"[^>]*>', today_tab).group(0)
    assert "disabled" not in unlock  # Unlock for today still works
    section = hub_page(parent)[1]
    assert "No screen time today" in section and "Soccer tournament" in section
    assert "SECRET-NOTE" not in today_tab and "SECRET-NOTE" not in section  # the reason, never the event's notes
    school_tab = page.split('id="school"', 1)[1].split("</section>", 1)[0]
    assert "SECRET-NOTE carpool with Ann" in school_tab  # the parent's School page shows the notes (escaped)
    # the parent's Unlock for today wins
    parent.post("/parent/rewards", data={"csrf_token": csrf(parent), "action": "override"})
    s = state()
    assert s["unlocked"] and not s["hub_closed"] and s["no_screens"] == "Soccer tournament"
    parent.post("/logout")
    assert "data-reward-tile" in parent.get("/").text


def test_the_switch_turns_no_screen_days_off(hub, parent):
    hub.add_event("Tournament", lesson_app.today(), no_screens=True)  # a whole-family event counts for him too
    sync()
    assert state()["hub_closed"]
    r = parent.post("/parent/hub/toggle/hub_screen_rules", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#hub"
    assert toast(parent)[0] == "Follow no-screen days: off."
    assert setting("hub_screen_rules") == "0" and not state()["hub_closed"] and state()["no_screens"] == ""
    hub.calls.clear()
    sync()
    assert "/api/screen-rules" not in hub.paths()  # not even asked
    assert "doesn't follow the hub's no-screen days" in hub_page(parent)[1]


def test_the_hub_being_down_never_locks_him_out(hub, parent, monkeypatch):
    day = lesson_app.today()
    hub.add_event("Tournament", day, people=["tyler"], no_screens=True)
    sync()
    assert state()["hub_closed"]
    hub.down = True  # later the same day: the last answer about today still counts
    assert sync()["errors"] == ["Can't reach Family Hub. Is it running, and is HUB_URL right?"]
    assert state()["hub_closed"]
    # after midnight yesterday's answer means nothing, with the hub down or not
    tomorrow = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    monkeypatch.setattr(lesson_app, "today", lambda: tomorrow)
    assert not state()["hub_closed"] and state()["no_screens"] == ""
    sync()
    assert setting("hub_rules") == "" and not state()["hub_closed"]
    hub.down = False
    hub.calls.clear()
    sync()
    rules = [q for m, p, q, h, b in hub.calls if p == "/api/screen-rules"]
    assert rules == [{"person": "tyler", "date": tomorrow}]  # asks about the new day
    assert not state()["hub_closed"]


def test_cant_reach_shows_on_the_page_without_the_key(hub, parent):
    hub.down = True
    sync()
    page, section = hub_page(parent)
    assert "Can't reach" in section and "Is it running, and is HUB_URL right?" in section
    assert re.search(r'data-tab="hub"[^>]*>.*?<span class="count warn"', page)  # a ! on the menu item
    r = parent.post("/parent/hub/sync", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#hub"
    assert toast(parent)[1] == "Couldn't finish syncing: Can't reach Family Hub. Is it running, and is HUB_URL right?"
    hub.down = False
    parent.post("/parent/hub/sync", data={"csrf_token": csrf(parent)})
    assert toast(parent)[0] == "Synced with Family Hub."
    section = hub_page(parent)[1]
    assert "Connected" in section and "Last synced" in section and BASE in section


def test_the_key_never_reaches_a_page_or_the_log(hub, parent):
    hub.fail["/api/people"] = (400, f"key {KEY} rejected")
    sync()
    hub.fail.clear()
    hub.add_event("Tournament", lesson_app.today(), no_screens=True)
    sync()
    parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": "sam"})
    parent.post("/parent/hub/toggle/hub_report", data={"csrf_token": csrf(parent)})
    parent.post("/parent/hub/sync", data={"csrf_token": csrf(parent)})
    pages = [parent.get("/parent").text, parent.get("/parent/update/status").text]
    parent.post("/logout")
    pages += [parent.get("/").text, parent.get("/child/state").text, parent.get("/?m=calendar").text]
    for page in pages:
        assert KEY not in page and KEY[:12] not in page
    with lesson_app.database() as c:
        rows = [r[0] for r in c.execute("select message from activity")]
        settings = {k: v for k, v in c.execute("select key, value from settings")}
    assert rows and not [m for m in rows if KEY in m]
    assert not [k for k, v in settings.items() if KEY in (v or "")]


# ---- the Family Hub page --------------------------------------------------------------------------------------
def test_choose_who_he_is_and_a_change_starts_fresh(hub, parent):
    section = hub_page(parent)[1]
    assert "Press <b>Sync now</b> to load the hub's people" in section and "He is <b>tyler</b>" in section
    hub.add_event("Tournament", lesson_app.today(), people=["tyler"], no_screens=True)
    sync()
    with lesson_app.database() as c:
        assert c.execute("select count(*) from hub_events").fetchone()[0] == 1
    assert setting("hub_cursor") == "2026-12-01T00:00:000001"
    page, section = hub_page(parent)
    assert '<select id="hub-person-pick" name="person"' in section
    assert '<option value="tyler" selected>Tyler</option>' in section and "Mom (adult)" in section
    assert "He is Tyler" in section and "1 event" in section and "No screen time today" in section
    r = parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": "sam"})
    assert r.headers["location"] == "/parent#hub"
    assert toast(parent)[0] == "Saved. He is Sam on Family Hub."
    assert setting("hub_person") == "sam" and setting("hub_cursor") == "" and setting("hub_rules") == ""
    with lesson_app.database() as c:
        assert c.execute("select count(*) from hub_events").fetchone()[0] == 0
    assert not state()["hub_closed"]  # Tyler's tournament isn't Sam's
    sync()
    assert ("sam", "lessongate") in hub.status
    for bad in ("nobody", "Bad Slug", "", "../x"):
        assert parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": bad}).status_code == 400
    assert setting("hub_person") == "sam"


def test_a_person_the_hub_doesnt_know(hub, parent, monkeypatch):
    monkeypatch.setenv("HUB_PERSON", "ghost")
    report = sync()
    assert report["done"] == ["people", "events"]  # the calendar copy doesn't need him; the rest does
    assert "Family Hub doesn't know that person" in report["errors"][0]
    section = hub_page(parent)[1]
    assert "Family Hub has no one called &ldquo;ghost&rdquo;" in section and "Choose…" in section
    monkeypatch.setenv("HUB_PERSON", "")
    assert sync()["errors"] == ["Choose who he is on Family Hub (on the Family Hub page)."]
    assert "Choose who he is" in hub_page(parent)[1]


def test_changing_hub_starts_fresh_too(hub, monkeypatch):
    hub.add_event("Tournament", lesson_app.today(), no_screens=True)
    sync()
    assert state()["hub_closed"]
    hub.down = True
    monkeypatch.setenv("HUB_URL", "http://other-hub.test:8089")
    assert not state()["hub_closed"]  # another hub's answer isn't this one's, though he has the same name there
    sync()
    assert setting("hub_rules") == "" and setting("hub_identity") == "http://other-hub.test:8089 tyler"


def test_each_switch_saves_and_reports_can_be_turned_off(hub, parent):
    section = hub_page(parent)[1]
    for name, (label, _hint) in lesson_app.HUB_SWITCHES.items():
        assert f'action="/parent/hub/toggle/{name}"' in section and label in section
        assert setting(name, "1") == "1"
    parent.post("/parent/hub/toggle/hub_school", data={"csrf_token": csrf(parent)})
    parent.post("/parent/hub/toggle/hub_show_events", data={"csrf_token": csrf(parent)})
    assert setting("hub_school") == "0" and setting("hub_show_events") == "0"
    assert toast(parent)[0] == "Show his hub events on his screen: off."
    assert toast(parent)[0] is None  # shown once
    parent.post("/parent/hub/toggle/hub_report", data={"csrf_token": csrf(parent)})
    assert toast(parent)[0] == "Show his Family Hub status on the wall: off."
    sync()
    assert "/api/status/tyler" not in hub.paths()
    parent.post("/parent/hub/toggle/hub_report", data={"csrf_token": csrf(parent)})
    sync()
    assert "/api/status/tyler" in hub.paths()
    assert parent.post("/parent/hub/toggle/rewards_locked", data={"csrf_token": csrf(parent)}).status_code == 404
    assert parent.post("/parent/hub/toggle/hub_report", data={}).status_code in (400, 403)  # needs the form token
    with lesson_app.database() as c:
        assert "Family Hub: show his family hub status on the wall turned off" in \
            [r[0] for r in c.execute("select message from activity")]


def test_the_page_is_in_the_menu_and_the_search(hub, parent):
    sync()
    page, section = hub_page(parent)
    item = re.search(r'<a href="#hub" data-tab="hub" class="nav-item"[^>]*>', page).group(0)
    assert 'data-keywords="family hub wall calendar sync no screen"' in item
    system = page.split('<p class="nav-group">System</p>', 1)[1].split("</nav>", 1)[0]
    assert 'data-tab="hub"' in system and '<use href="#i-hub"/>' in system and 'id="i-hub"' in page
    for card in ("Family Hub connection", "Who he is on Family Hub", "What Family Hub does", "No-screen days"):
        assert f'data-cmd="{card}"' in section
    assert 'data-cmd-action="Sync with Family Hub now"' in section
    for target in re.findall(r'href="#([\w-]+)"', section.split('<p class="status-strip">')[1].split("</p>")[0]):
        assert f'id="{target}"' in section


# ---- the hub's calendar: the changes feed -------------------------------------------------------------------------
MONDAY = "2026-11-30"  # the school-date tests run on a Monday


@pytest.fixture
def monday(monkeypatch):
    monkeypatch.setattr(lesson_app, "today", lambda: MONDAY)
    return date.fromisoformat(MONDAY)


def cached():
    with lesson_app.database() as c:
        return {r["id"]: dict(r) for r in c.execute("select * from hub_events")}


def school_rows():
    with lesson_app.database() as c:
        return {r["title"]: dict(r) for r in c.execute("select * from school_items")}


def school_tab(client):
    return client.get("/parent").text.split('<section class="tab stack" id="school"', 1)[1].split("</section>", 1)[0]


def coming_up(school):
    return school.split("<h2>Coming up</h2>", 1)[1].split("</article>", 1)[0]


def as_child(client):
    client.post("/logout")
    calendar = client.get("/?m=calendar&month=2026-12").text
    pages = {"home": client.get("/").text, "calendar": calendar.split('<table class="kid-calendar">', 1)[1]}
    client.post("/login", data={"password": "test-password"})
    return pages


def add_date(client, title, day, for_child=True, **extra):
    data = {"csrf_token": csrf(client), "kind": "event", "day": day, "title": title, **extra}
    if for_child:
        data["for_child"] = "1"
    return client.post("/parent/school/items", data=data)


def test_the_changes_feed_pages_keeps_deletions_and_the_cursor(hub):
    hub.page_size = 2
    ids = [hub.add_event(f"Event {i}", "2026-12-0%d" % (i + 1), people=["tyler"]) for i in range(5)]
    sync()
    assert [q for m, p, q, h, b in hub.calls if p == "/api/changes"] == [
        {}, {"since": "2026-12-01T00:00:000002"}, {"since": "2026-12-01T00:00:000004"}]
    assert sorted(cached()) == ids and setting("hub_cursor") == "2026-12-01T00:00:000005"
    assert json.loads(cached()[1]["people"]) == ["tyler"]
    # a deletion and an event waiting for approval on the hub: kept here, never shown
    hub.events[2].update(deleted_at=hub.tick(), updated_at=hub.clock_stamp())
    hub.events[3].update(status="pending", updated_at=hub.tick())
    hub.calls.clear()
    sync()
    assert [q for m, p, q, h, b in hub.calls if p == "/api/changes"] == [  # a full page asks once more
        {"since": "2026-12-01T00:00:000005"}, {"since": "2026-12-01T00:00:000007"}]
    rows = cached()
    assert rows[2]["deleted_at"] and rows[3]["status"] == "pending" and len(rows) == 5
    with lesson_app.database() as c:
        assert [e["id"] for e in lesson_app.hub_cached_events(c)] == [1, 4, 5]
        assert lesson_app.hub_counts(c)["events"] == 3
    # a long backlog stops after 20 pages, and the next sync carries on from there
    hub.page_size = 1
    for i in range(25):
        hub.add_event(f"More {i}", "2026-12-20")
    hub.calls.clear()
    sync()
    assert hub.paths().count("/api/changes") == lesson_app.HUB_MAX_PAGES and len(cached()) == 25
    sync()
    assert len(cached()) == 30


def test_odd_changes_answers_are_refused_or_skipped():
    with pytest.raises(hub_link.HubError):
        hub_link.clean_changes([], "")
    with pytest.raises(hub_link.HubError):  # a cursor that goes backwards would ask for the same pages forever
        hub_link.clean_changes({"cursor": "2026-01-01", "more": True, "events": []}, "2026-12-01")
    with pytest.raises(hub_link.HubError):
        hub_link.clean_changes({"cursor": 5, "more": False, "events": []}, "")
    good = {"id": 1, "title": "Soccer", "start": "2026-12-05", "end": "2026-12-05", "status": "confirmed"}
    cursor, more, events = hub_link.clean_changes(
        {"cursor": "c2", "more": True, "events": [good, {"id": "x"}, "junk", {**good, "start": "soon"}]}, "c1")
    assert cursor == "c2" and more is True and [e["id"] for e in events] == [1]
    assert hub_link.clean_changes({"cursor": "c1", "more": True, "events": []}, "c1")[1] is False  # no progress: stop


def test_switching_both_calendar_switches_off_skips_the_feed(hub, parent):
    parent.post("/parent/hub/toggle/hub_school", data={"csrf_token": csrf(parent)})
    parent.post("/parent/hub/toggle/hub_show_events", data={"csrf_token": csrf(parent)})
    hub.calls.clear()
    assert sync()["done"] == ["people", "rules", "status"]
    assert "/api/changes" not in hub.paths()


# ---- school dates: Family Hub keeps them ------------------------------------------------------------------------
NEWSLETTER = {
    "week_of": MONDAY, "summary": "", "todos": [{"title": "Sign the form", "details": "", "due_date": "2026-12-03"}],
    "topics": [], "spelling_words": [], "vocabulary": [],
    "events": [
        {"date": "2026-12-01", "end_date": "", "time": "8:15 am", "title": "Library Day", "details": "Return books",
         "kind": "special", "for_child": True, "child_text": "Bring your library books!", "emoji": "📚"},
        {"date": "2026-12-07", "end_date": "", "time": "", "title": "Pajama Day", "details": "", "kind": "spirit_day",
         "for_child": True, "child_text": "Wear your PJs!", "emoji": "🛌"},
        {"date": "2026-12-08", "end_date": "", "time": "6:30 pm", "title": "PTO Meeting", "details": "Room 4",
         "kind": "event", "for_child": False, "child_text": "", "emoji": "🏫"},
        {"date": "2026-12-23", "end_date": "2027-01-05", "time": "", "title": "Winter Break", "details": "",
         "kind": "no_school", "for_child": True, "child_text": "Winter break!", "emoji": "❄️"},
    ]}


def newsletter_waiting():
    with lesson_app.database() as c:
        return c.execute("insert into newsletters(url, title, week_of, status, extracted, created_at) "
                         "values('https://app.smore.com/n/abc', 'Class news', ?, 'review', ?, ?)",
                         (MONDAY, json.dumps(NEWSLETTER), MONDAY + "T08:00:00")).lastrowid


def save_newsletter(client, nid, **choices):
    form = {"csrf_token": csrf(client), "event0": "both", "event1": "both", "event2": "mine", "event3": "both",
            "event0_remind": "1", "todo0": "1"}
    form.update(choices)
    return client.post(f"/parent/school/newsletter/{nid}/save", data=form)


def puts(hub):
    return {p.rsplit("/", 1)[1]: b for m, p, q, h, b in hub.calls if m == "PUT"}


def test_saved_dates_go_to_the_hub_with_the_right_people(hub, parent, monday):
    nid = newsletter_waiting()
    assert save_newsletter(parent, nid).status_code == 303
    rows = school_rows()
    dated = [rows[t] for t in ("Library Day", "Pajama Day", "PTO Meeting", "Winter Break")]
    assert all(r["hub_state"] == "pending" and r["hub_ref"] == f"lg-school-{r['id']}" for r in dated)
    assert rows["Sign the form"]["hub_state"] == "" and rows["Sign the form"]["hub_ref"] == ""  # to-dos stay here
    assert lesson_app._hub_kick.is_set() and "PUT" not in [m for m, *_ in hub.calls]  # sent soon, by the sync
    # until then nothing disappears: the School page and his screen show them, waiting to send
    upcoming = coming_up(school_tab(parent))
    assert "Library Day" in upcoming and upcoming.count("waiting to send") == 4
    assert "Bring your library books!" in as_child(parent)["home"]
    report = sync()
    assert report["ok"] and "school" in report["done"]
    sent = puts(hub)
    lib, pto, brk = (f"lg-school-{rows[t]['id']}" for t in ("Library Day", "PTO Meeting", "Winter Break"))
    assert sent[lib] == {"title": "📚 Library Day", "date": "2026-12-01", "people": ["tyler"],
                         "notes": "8:15 am · Return books"}
    assert sent[pto]["people"] == ["mom"]  # "only you": the hub's adults
    assert sent[brk]["end_date"] == "2027-01-05" and sent[brk]["people"] == ["tyler"]
    assert all(r["hub_state"] == "synced" for t, r in school_rows().items() if t != "Sign the form")
    assert setting("hub_source") == "lessongate"
    hub.calls.clear()
    sync()
    assert "PUT" not in [m for m, *_ in hub.calls]  # sent once
    # shown once each, from the hub's copy now, and still in his words on his screen
    upcoming = coming_up(school_tab(parent))
    assert upcoming.count('data-cmd="📚 Library Day"') == 1 and 'data-cmd="Library Day"' not in upcoming
    assert "waiting to send" not in upcoming
    assert "from the newsletter" in upcoming and "Return books" in upcoming
    child = as_child(parent)
    assert child["home"].count("Bring your library books!") == 1 and "Return books" not in child["home"]
    assert child["calendar"].count("Winter break!") == 12 and "PTO" not in child["calendar"]  # Dec 23 to Jan 3
    # nothing about the key anywhere
    page = parent.get("/parent").text
    assert KEY not in page
    with lesson_app.database() as c:
        assert not [m for (m,) in c.execute("select message from activity") if KEY in m]


def test_only_you_goes_to_the_whole_family_when_the_hub_has_no_adults(hub, parent, monday):
    hub.people = [p for p in hub.people if p["role"] != "adult"]
    add_date(parent, "Parent night", "2026-12-03", for_child=False)
    sync()
    assert list(puts(hub).values())[0]["people"] == []
    tab = school_tab(parent)
    assert "Family Hub lists no adults, so dates marked &#34;only you&#34; go on the whole family" in tab or \
        "Family Hub lists no adults, so dates marked \"only you\" go on the whole family" in tab
    child = as_child(parent)["home"]
    assert "Parent night" not in child  # still not on his screen: it isn't on his calendar here


def test_a_date_the_hub_already_has_is_not_sent_again(hub, parent, monday):
    twin = hub.add_event("Pajama Day!", "2026-12-07", source="newsletter-mail", notes="from the email")
    sync()
    nid = newsletter_waiting()
    tab = school_tab(parent)
    row = tab.split("Pajama Day", 1)[1].split("</tr>", 1)[0]
    assert "already on Family Hub" in row
    assert "already on Family Hub" not in tab.split("Library Day", 1)[1].split("</tr>", 1)[0]
    save_newsletter(parent, nid)
    upcoming = coming_up(school_tab(parent))  # before the sync too: shown once, as the hub's
    assert 'data-cmd="Pajama Day!"' in upcoming and 'data-cmd="Pajama Day"' not in upcoming
    assert as_child(parent)["calendar"].count("Wear your PJs!") == 1
    hub.calls.clear()
    sync()
    pajama = school_rows()["Pajama Day"]
    assert pajama["hub_state"] == "duplicate" and pajama["hub_dup_id"] == twin
    assert pajama["hub_ref"] not in puts(hub) and len(puts(hub)) == 3
    assert len([e for e in hub.events.values() if hub_link.title_key(e["title"]) == "pajamaday"]) == 1
    # shown once: the hub's, on his screen in his words; reminders still work from the local row
    upcoming = coming_up(school_tab(parent))
    assert upcoming.count('data-cmd-kind="School date"') == 4 and 'data-cmd="Pajama Day!"' in upcoming
    assert "Change it in Family Hub" in upcoming.split('data-cmd="Pajama Day!"', 1)[1].split("</li>", 1)[0]
    child = as_child(parent)
    assert child["calendar"].count("Wear your PJs!") == 1 and "from the email" not in child["calendar"]
    # another person's event with the same name isn't him: that one is sent
    hub.add_event("Show and tell", "2026-12-04", people=["sam"])
    add_date(parent, "Show and tell", "2026-12-04")
    sync()
    assert school_rows()["Show and tell"]["hub_state"] == "synced"


def test_remove_takes_it_off_the_hub_and_waits_when_the_hub_is_down(hub, parent, monday):
    add_date(parent, "Picture day", "2026-12-04", emoji="📸", child_text="Smile!")
    add_date(parent, "Book fair", "2026-12-05")
    sync()
    rows = school_rows()
    picture, fair = rows["Picture day"], rows["Book fair"]
    r = parent.post(f"/parent/school/items/{picture['id']}/delete", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#school"
    assert ("DELETE", f"/api/events/ref/lg-school-{picture['id']}") in [(m, p) for m, p, *_ in hub.calls]
    assert "Picture day" not in school_rows() and hub.events[1]["deleted_at"]
    assert "Picture day" not in coming_up(school_tab(parent)) and "Smile!" not in as_child(parent)["home"]
    # the hub is down: it goes from every page now, and comes off the hub at the next sync
    hub.down = True
    parent.post(f"/parent/school/items/{fair['id']}/delete", data={"csrf_token": csrf(parent)})
    assert toast(parent)[1] == "Removed here. Family Hub couldn't be reached, so it comes off there at the next sync."
    assert school_rows()["Book fair"]["hub_state"] == "delete-pending"
    assert "Book fair" not in coming_up(school_tab(parent)) and "Book fair" not in as_child(parent)["calendar"]
    section = hub_page(parent)[1]
    assert "1 waiting to send" in section and "Waiting to come off Family Hub" in section
    sync()  # still down
    assert school_rows()["Book fair"]["hub_state"] == "delete-pending"
    hub.down = False
    hub.calls.clear()
    sync()
    assert ("DELETE", f"/api/events/ref/lg-school-{fair['id']}") in [(m, p) for m, p, *_ in hub.calls]
    assert "Book fair" not in school_rows() and hub.events[2]["deleted_at"]
    assert "Nothing waiting" in hub_page(parent)[1]


def test_only_our_own_dates_can_be_removed_here(hub, parent, monday):
    hub.add_event("Soccer", "2026-12-05", people=["tyler"])
    hub.add_event("Lookalike", "2026-12-06", people=["tyler"], source="other-app", source_ref="lg-school-99")
    add_date(parent, "Spirit day", "2026-12-04")
    sync()
    upcoming = coming_up(school_tab(parent))
    soccer = upcoming.split("Soccer", 1)[1].split("</li>", 1)[0]
    assert "Change it in Family Hub" in soccer and "/delete" not in soccer and "from Family Hub" in soccer
    lookalike = upcoming.split("Lookalike", 1)[1].split("</li>", 1)[0]
    assert "Change it in Family Hub" in lookalike  # another app's ref, though it looks like ours
    spirit = upcoming.split("Spirit day", 1)[1].split("</li>", 1)[0]
    assert "/delete" in spirit and "from you" in spirit


def test_the_hub_turning_a_date_down_waits_with_why_and_retry_sends_it(hub, parent, monday):
    add_date(parent, "Concert", "2026-12-10")
    row = school_rows()["Concert"]
    hub.fail[f"/api/events/ref/lg-school-{row['id']}"] = (400, "Title is 120 characters max.")
    report = sync()
    assert report["ok"]  # the rest of the sync worked; the date waits on the Family Hub page
    assert school_rows()["Concert"]["hub_state"] == "error"
    section = hub_page(parent)[1]
    assert "Family Hub didn&#39;t take it: Title is 120 characters max." in section
    assert 'action="/parent/hub/retry"' in section and "1 waiting to send" in section
    assert "waiting to send" in coming_up(school_tab(parent))  # still shown, so nothing disappears
    hub.calls.clear()
    sync()
    assert "PUT" not in [m for m, *_ in hub.calls]  # not tried again by itself
    hub.fail.clear()
    r = parent.post("/parent/hub/retry", data={"csrf_token": csrf(parent)})
    assert r.headers["location"] == "/parent#hub"
    assert toast(parent)[0] == "Sent. Nothing is waiting for Family Hub now."
    assert school_rows()["Concert"]["hub_state"] == "synced"
    hub.down = True  # can't reach: it stays waiting (and is tried every sync)
    add_date(parent, "Field trip", "2026-12-11")
    parent.post("/parent/hub/retry", data={"csrf_token": csrf(parent)})
    assert toast(parent)[1] == "Can't reach Family Hub. Is it running, and is HUB_URL right?"
    assert school_rows()["Field trip"]["hub_state"] == "pending"


def test_dates_from_before_the_hub_was_connected_are_sent_once(hub, parent, monday, monkeypatch):
    with lesson_app.database() as c:
        c.execute("insert into school_items(kind, day, end_day, title, for_child, child_text, emoji) values"
                  "('event', '2026-11-20', '', 'Old news', 1, '', ''),"
                  "('no_school', '2026-11-27', '2026-12-02', 'Break', 1, 'No school!', ''),"
                  "('event', '2026-12-09', '', 'Concert', 0, '', '🎵'),"
                  "('todo', '2026-12-09', '', 'Buy tickets', 0, '', '')")
    sync()
    sent = puts(hub)
    rows = school_rows()
    assert set(sent) == {f"lg-school-{rows[t]['id']}" for t in ("Break", "Concert")}  # from today on, not to-dos
    assert rows["Old news"]["hub_state"] == "" and rows["Buy tickets"]["hub_state"] == ""
    hub.calls.clear()
    sync()
    assert not puts(hub)  # once
    # he is someone else on the hub now: his dates go again, for him there (the same refs, so updated, not added)
    parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": "sam"})
    sync()
    assert puts(hub)[f"lg-school-{rows['Break']['id']}"]["people"] == ["sam"]
    assert len([e for e in hub.events.values() if e["title"] == "Break"]) == 1


def test_his_screen_shows_his_hub_events_never_their_notes(hub, parent, monday, monkeypatch):
    hub.add_event("Soccer practice", "2026-11-30T16:00", "2026-11-30T17:30", people=["tyler"], repeat_days="MO,WE",
                  repeat_until="2026-12-16", notes="SECRET-NOTE gate code 4412", location="Field 2")
    hub.add_event("Family dinner", "2026-12-06T18:00", "2026-12-06T19:30", notes="SECRET-NOTE bring pie")
    hub.add_event("Sam's recital", "2026-12-02", people=["sam"])
    hub.add_event("Maybe trip", "2026-12-03", people=["tyler"], status="pending")
    sync()
    child = as_child(parent)
    home, cal = child["home"], child["calendar"]
    assert "SECRET-NOTE" not in home + cal and "Sam" not in home + cal and "Maybe trip" not in home + cal
    assert "Soccer practice" in home and "4 pm–5:30 pm · Field 2" in home and "Today!" in home
    # repeats expanded: Mondays and Wednesdays until Dec 16 (Nov 30 is in the grid's first week)
    assert cal.count("Soccer practice") == 6 and cal.count("Family dinner") == 1 and "6 pm–7:30 pm" in cal
    with lesson_app.database() as c:
        upcoming = lesson_app.child_coming_up(c)
        today = lesson_app.todays_school(c)
    # a weekly practice shows once, at its next day, so it can't fill the card (the calendar shows every one)
    assert [(e["title"], e["when"]) for e in upcoming] == [("Soccer practice", "Today!"), ("Family dinner", "Sunday")]
    assert home.count("Soccer practice") == 1
    assert all("notes" not in e and "details" not in e for e in upcoming + today)
    assert today == [{"emoji": "", "child_text": "Soccer practice", "title": "Soccer practice", "at": "4 pm–5:30 pm"}]
    # the morning checklist's "Today at school"
    monkeypatch.setattr(lesson_app, "now_ts", lambda: datetime(2026, 11, 30, 6, 30).timestamp())
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)
    parent.post("/logout")
    routine = parent.get("/").text
    assert "Today at school" in routine and "Soccer practice (4 pm–5:30 pm)" in routine and "SECRET" not in routine
    parent.post("/login", data={"password": "test-password"})
    # the parent's pages show it all, notes escaped, a weekly event once
    hub.add_event("<b>Bold</b> & co", "2026-12-04", notes="<script>x</script>")
    sync()
    upcoming = coming_up(school_tab(parent))
    assert upcoming.count('data-cmd="Soccer practice"') == 1 and "every Mon and Wed until Dec 16" in upcoming
    assert "SECRET-NOTE gate code 4412" in upcoming and "Field 2" in upcoming
    assert "&lt;b&gt;Bold&lt;/b&gt; &amp; co" in upcoming and "&lt;script&gt;" in upcoming and "<script>x" not in upcoming
    today_tab = parent.get("/parent").text.split('id="today"', 1)[1].split("</section>", 1)[0]
    soon = today_tab.split("Coming up at school", 1)[1].split("</article>", 1)[0]
    assert "Soccer practice" in soon and "Family Hub" in soon


def test_the_two_calendar_switches(hub, parent, monday):
    hub.add_event("Soccer", "2026-12-02", people=["tyler"])
    add_date(parent, "Picture day", "2026-12-04", child_text="Smile!")
    sync()
    assert "Soccer" in as_child(parent)["home"]
    # his hub events off: his screen keeps the school dates, not the rest
    parent.post("/parent/hub/toggle/hub_show_events", data={"csrf_token": csrf(parent)})
    child = as_child(parent)
    assert "Soccer" not in child["home"] + child["calendar"] and "Smile!" in child["home"] and "Smile!" in child["calendar"]
    upcoming = coming_up(school_tab(parent))
    assert "Soccer" in upcoming and "not on his screen" in upcoming  # the parent still sees the hub's calendar
    parent.post("/parent/hub/toggle/hub_show_events", data={"csrf_token": csrf(parent)})
    # the hub keeping school dates off: new dates stay here, the School page is local, his screen has both, once each
    parent.post("/parent/hub/toggle/hub_school", data={"csrf_token": csrf(parent)})
    add_date(parent, "Book fair", "2026-12-05", child_text="Book fair!")
    hub.calls.clear()
    sync()
    assert not puts(hub) and school_rows()["Book fair"]["hub_state"] == ""
    upcoming = coming_up(school_tab(parent))
    assert "Soccer" not in upcoming and "Book fair" in upcoming and "from Family Hub" not in upcoming
    child = as_child(parent)
    assert child["home"].count("Smile!") == 1 and "Book fair!" in child["home"] and "Soccer" in child["home"]
    # back on: dates saved meanwhile go to the hub
    parent.post("/parent/hub/toggle/hub_school", data={"csrf_token": csrf(parent)})
    hub.calls.clear()
    sync()
    assert f"lg-school-{school_rows()['Book fair']['id']}" in puts(hub)


def test_without_the_hub_school_dates_stay_local_and_nothing_is_sent(parent, monday):
    """data_dir's transport fails the test on any network call."""
    add_date(parent, "Picture day", "2026-12-04", child_text="Smile!")
    row = school_rows()["Picture day"]
    assert row["hub_state"] == "" and row["hub_ref"] == ""
    upcoming = coming_up(school_tab(parent))
    assert "Picture day" in upcoming and "Family Hub" not in upcoming and "waiting to send" not in upcoming
    assert "Smile!" in as_child(parent)["home"]
    parent.post(f"/parent/school/items/{row['id']}/delete", data={"csrf_token": csrf(parent)})
    assert school_rows() == {} and toast(parent) == (None, None)


def test_a_remove_during_a_sync_waits_for_the_next_one(hub, parent, monday):
    add_date(parent, "Picture day", "2026-12-04")
    sync()
    row = school_rows()["Picture day"]
    hub.calls.clear()
    with lesson_app._hub_lock:  # a sync is running: the remove doesn't wait for it, or race it
        parent.post(f"/parent/school/items/{row['id']}/delete", data={"csrf_token": csrf(parent)})
    assert hub.calls == [] and school_rows()["Picture day"]["hub_state"] == "delete-pending"
    assert toast(parent) == (None, None) and lesson_app._hub_kick.is_set()
    # a sync that had already picked it up to send never brings it back
    with lesson_app.database() as c:
        lesson_app.hub_push(c, lesson_app.hub_config(c), row)
        assert c.execute("select hub_state from school_items where id=?", (row["id"],)).fetchone()[0] == \
            "delete-pending"
    assert "PUT" not in [m for m, *_ in hub.calls]
    sync()
    assert "Picture day" not in school_rows() and hub.events[1]["deleted_at"]


def test_an_only_you_date_the_family_already_has_shows_as_the_familys(hub, parent, monday):
    """Grandma's dinner is on the whole family's hub calendar. Our "only you" copy of it isn't sent (a duplicate), and
    it shows as the family's everywhere: never "only you" while his screen shows it."""
    hub.add_event("Grandma's birthday dinner", "2026-12-06T18:00", "2026-12-06T20:00")
    sync()
    add_date(parent, "Grandma's birthday dinner", "2026-12-06", for_child=False)

    def chips():
        school = coming_up(school_tab(parent))
        item = school.split("Grandma&#39;s birthday dinner", 1)[1].split("</li>", 1)[0]
        today_tab = parent.get("/parent").text.split('id="today"', 1)[1].split("</section>", 1)[0]
        soon = today_tab.split("Coming up at school", 1)[1].split("</article>", 1)[0]
        line = soon.split("Grandma&#39;s birthday dinner", 1)[1].split("</div>", 1)[0]
        return item, line

    for _ in range(2):  # waiting to send (the hub already has it), then after the sync (a duplicate)
        item, line = chips()
        assert ">family</span>" in item and "only you" not in item and "his calendar" not in item
        assert ">family</span>" in line and "his calendar" not in line
        assert "Grandma" in as_child(parent)["home"]  # his screen shows the family's events
        sync()
    assert school_rows()["Grandma's birthday dinner"]["hub_state"] == "duplicate"
    # his hub events off: it isn't on his screen, and the School page says so
    parent.post("/parent/hub/toggle/hub_show_events", data={"csrf_token": csrf(parent)})
    item = chips()[0]
    assert "not on his screen" in item and "only you" not in item
    assert "Grandma" not in as_child(parent)["home"]
    with lesson_app.database() as c:
        mine = [e for e in lesson_app.school_dates(c, date(2026, 11, 30), date(2026, 12, 31), child=False)
                if e["title"].startswith("Grandma")]
    assert len(mine) == 1 and mine[0]["family"] and mine[0]["twin"] and not mine[0]["for_child"]


def test_the_badge_says_what_kind_of_problem(hub, parent, monkeypatch):
    monkeypatch.setenv("HUB_KEY", "not-the-key-" + "x" * 20)
    sync()
    page, section = hub_page(parent)
    strip = section.split('<p class="status-strip">', 1)[1].split("</p>", 1)[0]
    assert "Key not accepted" in strip and "Can't reach" not in section
    assert "Family Hub didn&#39;t accept the key" in section or "Family Hub didn't accept the key" in section
    assert 'title="Family Hub: key not accepted"' in page and "not-the-key" not in page
    assert setting("hub_last_trouble") == "key"
    monkeypatch.setenv("HUB_KEY", KEY)
    hub.fail["/api/people"] = (500, "people are down")
    sync()
    section = hub_page(parent)[1]
    assert "Needs attention" in section and "Can't reach" not in section and "Key not accepted" not in section
    hub.fail.clear()
    hub.down = True
    sync()
    section = hub_page(parent)[1]
    assert "Can't reach" in section and "Needs attention" not in section and setting("hub_last_trouble") == "reach"
    hub.down = False
    sync()
    assert setting("hub_last_trouble") == "" and "Connected" in hub_page(parent)[1]


def test_a_new_person_blanks_the_old_ones_wall_status(hub, parent):
    sync()
    assert ("tyler", "lessongate") in hub.status
    assert "Changing who he is sends his school dates to the new person." in hub_page(parent)[1]
    parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": "sam"})
    assert setting("hub_status_clear") == f"{BASE} tyler"
    hub.down = True
    sync()  # the hub is down: it waits for the next sync
    assert setting("hub_status_clear") == f"{BASE} tyler"
    hub.down = False
    hub.calls.clear()
    report = sync()
    assert report["ok"] and report["done"] == ["people", "rules", "events", "status"]
    old = hub.status[("tyler", "lessongate")]
    assert old["missions_total"] == 0 and old["missions_done"] == 0 and not old["complete"] and not old["grounded"]
    assert ("sam", "lessongate") in hub.status and setting("hub_status_clear") == ""
    hub.calls.clear()
    sync()
    assert "/api/status/tyler" not in hub.paths()  # once
    # someone the hub no longer has: nothing to blank, and it doesn't keep failing
    parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": "tyler"})
    hub.people = [p for p in hub.people if p["slug"] != "sam"]
    assert sync()["ok"] and setting("hub_status_clear") == ""


# ---- review fixes: the client ---------------------------------------------------------------------------------------
def test_the_key_comes_out_before_a_long_message_is_cut(hub):
    """With the key near the 200-character cut, cutting first would leave the key's start behind."""
    message = "x" * 190 + KEY + " and more"
    assert hub_link._scrub(message, KEY) == "x" * 190 + "… and more"
    hub.fail["/api/people"] = (400, message)
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(BASE, KEY, "GET", "/api/people")
    assert KEY[:6] not in str(err.value) and KEY not in str(err.value)
    spaced = "  \n".join(["y"] * 95) + KEY  # whitespace collapses after the key is out, too
    assert KEY[:6] not in hub_link._scrub(spaced, KEY)


def test_json_nested_too_deep_is_an_answer_it_cant_read(monkeypatch):
    deep = b"[" * 200_000 + b"]" * 200_000
    monkeypatch.setattr(hub_link, "transport", lambda *a: (200, deep))
    with pytest.raises(hub_link.HubError, match="can't read"):
        hub_link.call(BASE, KEY, "GET", "/api/people")
    monkeypatch.setattr(hub_link, "transport", lambda *a: (500, deep))
    with pytest.raises(hub_link.HubError, match=r"had a problem \(error 500\)"):
        hub_link.call(BASE, KEY, "GET", "/api/people")


def test_a_404_names_the_person_only_for_person_pages(hub):
    hub.fail["/api/people"] = (404, "Not found")
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(BASE, KEY, "GET", "/api/people")
    assert str(err.value) == "Family Hub doesn't have that page. Check HUB_URL is the hub's address."
    hub.fail["/api/changes"] = (404, "Not found")
    with pytest.raises(hub_link.HubError, match="doesn't have that page"):
        hub_link.call(BASE, KEY, "GET", "/api/changes")
    with pytest.raises(hub_link.HubError, match="doesn't know that person"):
        hub_link.call(BASE, KEY, "GET", "/api/screen-rules", query={"person": "ghost", "date": "2026-12-01"})
    hub.fail["/api/status/ghost"] = (404, "Not found")
    with pytest.raises(hub_link.HubError, match="doesn't know that person"):
        hub_link.call(BASE, KEY, "POST", "/api/status/ghost", body={})
    hub.fail["/api/events/ref/lg-school-1"] = (404, "Not found")
    with pytest.raises(hub_link.HubError, match="doesn't have that page"):
        hub_link.call(BASE, KEY, "PUT", "/api/events/ref/lg-school-1", body={})


class _Trickle:
    """An answer that never ends: one byte at a time, a little slowly."""
    closed = False

    def read(self, n=-1):
        import time as _time
        _time.sleep(0.01)
        return b" "

    def close(self):
        pass


class _SlowHTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        headers = email.message_from_string("Content-Type: application/json\n\n")
        response = urllib.response.addinfourl(_Trickle(), headers, req.full_url, 200)
        response.msg = "OK"
        return response


def test_a_hub_that_answers_a_trickle_is_given_up_on(monkeypatch):
    monkeypatch.setattr(hub_link, "DEADLINE", 0.1)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), hub_link._NoRedirects, _SlowHTTP)
    monkeypatch.setattr(hub_link, "_opener", opener)
    started = datetime.now()
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(BASE, KEY, "GET", "/api/people")
    assert err.value.unreachable and "taking too long" in str(err.value) and KEY not in str(err.value)
    assert (datetime.now() - started).total_seconds() < 5
    monkeypatch.undo()  # the real deadline: about 20 seconds in all
    assert 15 <= hub_link.DEADLINE <= 30 and hub_link.TIMEOUT <= hub_link.DEADLINE


def _loopback_hub(answer: bytes, drip: bytes = b"", every: float = 0.0, times: int = 0):
    """A real HTTP server on 127.0.0.1 that sends `answer`, then `drip` `times` times, `every` seconds apart, then
    hangs up. Returns its address."""
    import socket
    import threading
    import time as _time
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve():
        conn, _ = server.accept()
        try:
            conn.recv(65_536)
            conn.sendall(answer)
            for _ in range(times):
                _time.sleep(every)
                conn.sendall(drip)
        except OSError:
            pass  # Lesson Gate gave up and hung up first
        finally:
            conn.close()
            server.close()
    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}"


@pytest.mark.parametrize("header, drip, times", [
    (b"Content-Length: 1000\r\n", b" ", 20),             # a byte at a time, for longer than the deadline
    (b"Transfer-Encoding: chunked\r\n", b" ", 20),
    (b"Content-Length: 1000\r\n", b"", 1),               # nothing at all after the headers (for 3 seconds)
])
def test_a_real_hub_that_trickles_is_given_up_on_at_the_deadline(monkeypatch, header, drip, times):
    monkeypatch.setattr(hub_link, "DEADLINE", 1.0)  # TIMEOUT stays 10: a stalled read can't wait that long
    start = b"3e8\r\n" if b"chunked" in header else b""
    base = _loopback_hub(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n" + header + b"\r\n" + start,
                         drip, 0.3 if drip else 3.0, times)
    started = datetime.now()
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(base, KEY, "GET", "/api/people")
    took = (datetime.now() - started).total_seconds()
    assert err.value.unreachable and str(err.value) == hub_link.TOO_SLOW and KEY not in str(err.value)
    assert 0.9 <= took < 2.5, took


CANT_REACH = "Can't reach Family Hub. Is it running, and is HUB_URL right?"


@pytest.mark.parametrize("answer, said", [
    (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3e8\r\n[{\"slug\":", CANT_REACH),  # restarted mid-answer
    (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n[{\"slug\":", CANT_REACH),
    (b"HTTP/1.1 2", CANT_REACH),  # not even a whole status line
    (b"HTTP/1.1 500 Oops\r\nTransfer-Encoding: chunked\r\n\r\n3e8\r\n{\"err", "Family Hub had a problem (error 500)."),
])
def test_an_answer_cut_off_part_way_is_a_hub_error(answer, said):
    base = _loopback_hub(answer)
    with pytest.raises(hub_link.HubError) as err:
        hub_link.call(base, KEY, "DELETE", "/api/events/ref/lg-school-1")
    assert str(err.value) == said and err.value.unreachable == (said == CANT_REACH)  # only the status matters on a 500


# ---- review fixes: a slow or down hub ------------------------------------------------------------------------------
def test_a_hub_that_doesnt_answer_is_asked_once_per_sync(hub):
    hub.down = True
    report = sync()
    assert report["errors"] == ["Can't reach Family Hub. Is it running, and is HUB_URL right?"]
    assert len(hub.calls) == 1  # not once per step: the rest wait for the next sync
    assert setting("hub_last_trouble") == "reach"
    hub.down = False
    hub.calls.clear()
    assert sync()["ok"] and len(hub.calls) == 4


def test_sync_now_doesnt_wait_behind_a_running_sync(hub, parent):
    with lesson_app._hub_lock:  # the background sync is busy with a slow hub
        r = parent.post("/parent/hub/sync", data={"csrf_token": csrf(parent)})
        assert r.headers["location"] == "/parent#hub"
        assert hub.calls == []
        assert toast(parent)[0] == "A sync is already running; try again in a minute."
        parent.post("/parent/hub/retry", data={"csrf_token": csrf(parent)})
        assert toast(parent)[0] == "A sync is already running; try again in a minute."
        assert hub.calls == []
    parent.post("/parent/hub/sync", data={"csrf_token": csrf(parent)})
    assert toast(parent)[0] == "Synced with Family Hub."


# ---- review fixes: what the wall and his browser are told ----------------------------------------------------------
def test_the_wall_says_rewards_are_closed_when_his_time_is_used_up(hub, parent):
    complete_all(parent)
    sync()
    assert hub.status[("tyler", "lessongate")]["unlocked"] is True
    with lesson_app.database() as c:  # he used all 45 minutes
        c.execute("insert into reward_sessions(day, service, label, started_ts, last_seen, seconds, ended_at) "
                  "values(?, 'youtube', 'YouTube', 0, 0, ?, 'x')", (lesson_app.today(), 45 * 60))
    assert state()["unlocked"]  # missions done...
    sync()
    body = hub.status[("tyler", "lessongate")]
    assert body["unlocked"] is False and body["reward_minutes_left"] == 0  # ...but nothing left to open now


def test_a_no_screen_day_reaches_his_browser_at_the_sync(hub, parent, tmp_path, monkeypatch):
    policy = tmp_path / "policy.json"
    policy.write_text("{}")
    monkeypatch.setenv("CHROMIUM_URL_POLICY", str(policy))
    complete_all(parent)
    sync()
    allowed = json.loads(policy.read_text())["URLAllowlist"]
    assert "youtube.com" in allowed
    hub.add_event("Tournament", lesson_app.today(), people=["tyler"], no_screens=True)
    sync()  # nothing else happens here: the sync itself rewrites the browser's list
    allowed = json.loads(policy.read_text())["URLAllowlist"]
    assert "youtube.com" not in allowed and "127.0.0.1" in allowed


# ---- review fixes: the changes feed --------------------------------------------------------------------------------
def test_an_event_id_out_of_range_is_skipped_and_never_jams_the_cursor(hub, parent):
    good = {"id": 7, "title": "Soccer", "start": "2026-12-05", "end": "2026-12-05", "status": "confirmed"}
    assert hub_link.clean_event({**good, "id": 2 ** 62})["id"] == 2 ** 62
    for bad in (0, -1, 2 ** 62 + 1, 2 ** 63, 2 ** 80):
        assert hub_link.clean_event({**good, "id": bad}) is None, bad
    hub.add_event("Before", "2026-12-04", people=["tyler"])
    huge = hub.add_event("Huge id", "2026-12-05", people=["tyler"])
    hub.events[huge]["id"] = 2 ** 63  # sqlite can't keep it
    hub.add_event("After", "2026-12-06", people=["tyler"])
    report = sync()
    assert report["ok"] and "events" in report["done"]
    assert setting("hub_cursor") == hub.clock_stamp()  # past the bad one
    assert sorted(e["title"] for e in cached().values()) == ["After", "Before"]
    assert setting("hub_skipped") == "1"
    section = hub_page(parent)[1]
    assert "Skipped 1 event from Family Hub that didn't look right" in section
    hub.calls.clear()
    sync()
    assert [q for m, p, q, h, b in hub.calls if p == "/api/changes"] == [{"since": hub.clock_stamp()}]
    assert setting("hub_skipped") == "1"  # not counted again
    # a page that skipped one is counted even when the next page fails: its cursor has already moved past it
    hub.page_size = 2
    again = hub.add_event("Huge again", "2026-12-07", people=["tyler"])
    hub.events[again]["id"] = 2 ** 63
    hub.add_event("Good", "2026-12-08", people=["tyler"])
    page_one = hub.clock_stamp()
    hub.add_event("Third", "2026-12-09", people=["tyler"])
    hub.calls.clear()

    def second_page_fails():
        if hub.paths().count("/api/changes") == 2:
            hub.fail["/api/changes"] = (500, "database is locked")
    hub.on_call = second_page_fails
    assert sync()["errors"] == ["Family Hub said: database is locked"]
    assert setting("hub_cursor") == page_one and setting("hub_skipped") == "2"
    assert "Skipped 2 events from Family Hub" in hub_page(parent)[1]
    hub.on_call = None
    hub.fail.clear()
    sync()
    assert "Third" in [e["title"] for e in cached().values()] and setting("hub_skipped") == "2"


def test_one_of_our_dates_removed_on_the_hub_goes_here_too(hub, parent, monday):
    add_date(parent, "Picture day", "2026-12-04", child_text="Smile!")
    add_date(parent, "Book fair", "2026-12-05")
    sync()
    rows = school_rows()
    picture = rows["Picture day"]
    eid = next(e["id"] for e in hub.events.values() if e["source_ref"] == f"lg-school-{picture['id']}")
    hub.events[eid].update(deleted_at=hub.tick(), updated_at=hub.clock_stamp())  # the parent removed it there
    another = hub.add_event("Lookalike", "2026-12-06", source="other-app",
                            source_ref=f"lg-school-{rows['Book fair']['id']}")
    hub.events[another].update(deleted_at=hub.tick(), updated_at=hub.clock_stamp())  # not ours: no effect here
    sync()
    rows = school_rows()
    assert "Picture day" not in rows and "Book fair" in rows
    assert "Smile!" not in as_child(parent)["home"] and "Picture day" not in coming_up(school_tab(parent))
    with lesson_app.database() as c:
        assert "Family Hub: Picture day was removed there, so it's gone here too" in \
            [r[0] for r in c.execute("select message from activity")]
    # sending the dates again (he is someone else now) never brings it back
    parent.post("/parent/hub/person", data={"csrf_token": csrf(parent), "person": "sam"})
    hub.calls.clear()
    sync()
    assert f"lg-school-{picture['id']}" not in puts(hub) and f"lg-school-{rows['Book fair']['id']}" in puts(hub)
    assert hub.events[eid]["deleted_at"]


# ---- review fixes: school dates ------------------------------------------------------------------------------------
def test_only_you_dates_wait_for_the_hubs_people_list(hub, parent, monday):
    hub.fail["/api/people"] = (500, "people are down")
    add_date(parent, "Parent night", "2026-12-03", for_child=False)
    add_date(parent, "Picture day", "2026-12-04")
    sync()
    rows = school_rows()
    assert rows["Picture day"]["hub_state"] == "synced"  # his own dates don't need the list
    assert rows["Parent night"]["hub_state"] == "pending"
    assert rows["Parent night"]["hub_error"] == "waiting for Family Hub's people list"
    assert f"lg-school-{rows['Parent night']['id']}" not in puts(hub)  # never guessed as the whole family
    tab = school_tab(parent)
    assert "Family Hub lists no adults" not in tab
    assert "Waiting for Family Hub&#39;s people list" in coming_up(tab)
    assert "Waiting for Family Hub&#39;s people list" in hub_page(parent)[1]
    hub.fail.clear()
    sync()
    assert puts(hub)[f"lg-school-{rows['Parent night']['id']}"]["people"] == ["mom"]
    assert school_rows()["Parent night"]["hub_state"] == "synced" and school_rows()["Parent night"]["hub_error"] == ""


def test_a_date_removed_while_the_hub_isnt_set_up_comes_off_it_later(hub, parent, monday, monkeypatch):
    add_date(parent, "Picture day", "2026-12-04", child_text="Smile!")
    sync()
    row = school_rows()["Picture day"]
    assert row["hub_state"] == "synced"
    monkeypatch.setenv("HUB_URL", "")  # the hub taken out of .env for a while
    hub.calls.clear()
    parent.post(f"/parent/school/items/{row['id']}/delete", data={"csrf_token": csrf(parent)})
    assert hub.calls == [] and toast(parent) == (None, None)
    assert school_rows()["Picture day"]["hub_state"] == "delete-pending"  # kept, to come off the hub
    assert "Picture day" not in coming_up(school_tab(parent))  # but gone from every page
    child = as_child(parent)
    assert "Smile!" not in child["home"] and "Smile!" not in child["calendar"]
    with lesson_app.database() as c:
        assert lesson_app.todays_school(c) == []
    monkeypatch.setenv("HUB_URL", BASE)  # back
    sync()
    assert ("DELETE", f"/api/events/ref/lg-school-{row['id']}") in [(m, p) for m, p, *_ in hub.calls]
    assert "Picture day" not in school_rows() and hub.events[1]["deleted_at"]


def test_a_date_removed_while_the_hub_isnt_set_up_can_come_back_from_a_newsletter(hub, parent, monday, monkeypatch):
    save_newsletter(parent, newsletter_waiting())
    sync()
    old = school_rows()["Pajama Day"]
    assert old["hub_state"] == "synced"
    monkeypatch.setenv("HUB_URL", "")  # the hub taken out of .env for a while
    parent.post(f"/parent/school/items/{old['id']}/delete", data={"csrf_token": csrf(parent)})
    assert school_rows()["Pajama Day"]["hub_state"] == "delete-pending"
    nid = newsletter_waiting()  # the next newsletter lists it again
    row = school_tab(parent).split("<b>Pajama Day</b>", 1)[1].split("</tr>", 1)[0]
    assert "already saved" not in row and '<option value="both" selected>' in row
    save_newsletter(parent, nid, event0="skip", event2="skip", event3="skip", todo0="")
    with lesson_app.database() as c:
        rows = [dict(r) for r in c.execute("select * from school_items where title='Pajama Day' order by id")]
    assert [r["id"] for r in rows] == [old["id"], rows[1]["id"]] and old["id"] != rows[1]["id"]  # a new date
    assert rows[0]["hub_state"] == "delete-pending" and rows[1]["hub_state"] != "delete-pending"
    assert "Pajama Day" in coming_up(school_tab(parent)) and "Wear your PJs!" in as_child(parent)["calendar"]
    monkeypatch.setenv("HUB_URL", BASE)  # back: the old one comes off the hub, the new one goes there
    hub.calls.clear()
    sync()
    sent = [(m, p) for m, p, *_ in hub.calls]
    assert ("DELETE", f"/api/events/ref/lg-school-{old['id']}") in sent
    assert ("PUT", f"/api/events/ref/lg-school-{rows[1]['id']}") in sent  # saved while the hub was out: sent now
    assert school_rows()["Pajama Day"]["hub_state"] == "synced"
    with lesson_app.database() as c:
        assert [r["id"] for r in c.execute("select id from school_items where title='Pajama Day'")] == [rows[1]["id"]]


def test_the_push_queue_keeps_going_past_a_failed_date(hub, parent, monday):
    add_date(parent, "Concert", "2026-12-10")
    add_date(parent, "Field trip", "2026-12-11")
    rows = school_rows()
    hub.fail[f"/api/events/ref/lg-school-{rows['Concert']['id']}"] = (500, "database is locked")
    report = sync()
    assert report["errors"] == ["Family Hub said: database is locked"] and "status" in report["done"]
    rows = school_rows()
    assert rows["Field trip"]["hub_state"] == "synced"  # the next one still went
    assert rows["Concert"]["hub_state"] == "pending" and rows["Concert"]["hub_error"] == \
        "Family Hub said: database is locked"
    assert "Waiting to send: database is locked" in hub_page(parent)[1]
    hub.fail.clear()
    sync()
    assert school_rows()["Concert"]["hub_state"] == "synced" and school_rows()["Concert"]["hub_error"] == ""
    # the hub not answering stops the step at once: every date waits for the next sync
    add_date(parent, "Play", "2026-12-12")
    add_date(parent, "Bake sale", "2026-12-13")
    hub.down = True
    hub.calls.clear()
    sync()
    assert len(hub.calls) == 1
    assert school_rows()["Play"]["hub_state"] == "pending" and school_rows()["Bake sale"]["hub_error"] == ""


def test_a_date_the_hub_turned_down_says_why_on_the_school_page(hub, parent, monday):
    add_date(parent, "Concert", "2026-12-10")
    row = school_rows()["Concert"]
    hub.fail[f"/api/events/ref/lg-school-{row['id']}"] = (400, "Title is 120 characters max.")
    sync()
    item = coming_up(school_tab(parent)).split("Concert", 1)[1].split("</li>", 1)[0]
    assert '<small class="sc-why">Family Hub didn&#39;t take it: Title is 120 characters max.</small>' in item


def test_a_weekly_event_shows_once_in_the_coming_up_lists(hub, parent, monday):
    hub.add_event("Swim class", "2026-11-30T17:00", "2026-11-30T18:00", people=["tyler"], repeat_days="MO,TU,WE,TH",
                  repeat_until="2027-02-01")
    hub.add_event("Pajama Day", "2026-12-07")
    sync()
    child = as_child(parent)
    card = child["home"].split("Coming up", 1)[1]
    assert card.count("Swim class") == 1 and "Pajama Day" in card  # not pushed out by the practices
    assert child["calendar"].count("Swim class") > 10  # the month grid shows every one
    today_tab = parent.get("/parent").text.split('id="today"', 1)[1].split("</section>", 1)[0]
    soon = today_tab.split("Coming up at school", 1)[1].split("</article>", 1)[0]
    assert soon.count("Swim class") == 1 and "Pajama Day" in soon
    assert coming_up(school_tab(parent)).count('data-cmd="Swim class"') == 1


def test_the_coming_up_count_is_what_the_list_shows(hub, parent, monday):
    hub.add_event("Soccer", "2026-12-02", people=["tyler"])
    hub.add_event("Family dinner", "2026-12-03")
    hub.add_event("Sam's recital", "2026-12-04", people=["sam"])
    hub.add_event("Mom's book club", "2026-12-05", people=["mom"])
    add_date(parent, "Parent night", "2026-12-06", for_child=False)
    sync()
    tab = school_tab(parent)
    shown = coming_up(tab).count('data-cmd-kind="School date"')
    assert shown == 3 and "Sam" not in coming_up(tab) and "book club" not in coming_up(tab)
    chip = re.search(r'<span class="chip" data-upcoming-count>(\d+) dates?</span>', tab).group(1)
    assert int(chip) == shown


def test_the_newsletter_says_already_on_family_hub_even_when_saved_here_too(hub, parent, monday):
    with lesson_app.database() as c:  # saved here from an earlier newsletter, and the hub read the email too
        c.execute("insert into school_items(kind, day, end_day, title, for_child, child_text, emoji) "
                  "values('spirit_day', '2026-12-07', '', 'Pajama Day', 1, 'Wear your PJs!', '')")
    hub.add_event("Pajama Day", "2026-12-07", source="newsletter-mail")
    sync()
    newsletter_waiting()
    row = school_tab(parent).split("<b>Pajama Day</b>", 1)[1].split("</tr>", 1)[0]
    assert "already on Family Hub" in row


def test_the_morning_checklist_shows_todays_hub_events_for_him_and_the_family(hub, parent, monday, monkeypatch):
    hub.add_event("Swim class", "2026-11-23T17:00", "2026-11-23T18:00", people=["tyler"], repeat_days="MO",
                  notes="SECRET-NOTE locker 12")  # started last week: today is one of its days
    hub.add_event("Grandma visits", "2026-11-30", notes="SECRET-NOTE pick her up")  # the whole family's
    hub.add_event("Sam's recital", "2026-11-30T18:00", people=["sam"])
    hub.add_event("Maybe trip", "2026-11-30", people=["tyler"], status="pending")
    hub.add_event("Dentist", "2026-12-01", people=["tyler"])  # tomorrow
    sync()
    monkeypatch.setattr(lesson_app, "now_ts", lambda: datetime(2026, 11, 30, 6, 30).timestamp())
    monkeypatch.setattr(lesson_app, "is_local", lambda request: True)
    parent.post("/logout")
    routine = parent.get("/").text
    line = routine.split("Today at school", 1)[1].split("</div>", 1)[0]
    assert "Swim class (5 pm–6 pm)" in line and "Grandma visits" in line
    assert "Sam" not in line and "Maybe trip" not in line and "Dentist" not in line
    assert "SECRET-NOTE" not in routine


def test_a_new_date_with_a_removed_dates_number_is_kept(hub, parent, monday):
    """A date removed here frees its number; the next date saved can get it again. The hub's "removed" for the old
    one must not take the new one away before it is sent."""
    add_date(parent, "Picture day", "2026-12-04")
    sync()
    old = school_rows()["Picture day"]
    parent.post(f"/parent/school/items/{old['id']}/delete", data={"csrf_token": csrf(parent)})
    add_date(parent, "Book fair", "2026-12-05")
    new = school_rows()["Book fair"]
    assert new["id"] == old["id"] and new["hub_state"] == "pending"
    sync()
    assert school_rows()["Book fair"]["hub_state"] == "synced"
    assert "Book fair" in coming_up(school_tab(parent))


# ---- the first Family Hub link (merged from main): its checks, on this implementation ---------------------------------
def test_first_link_off_without_settings(data_dir, monkeypatch):
    for k in ("HUB_URL", "HUB_KEY", "HUB_PERSON"):
        monkeypatch.delenv(k, raising=False)
    calls = []
    monkeypatch.setattr(hub_link, "transport", lambda *a, **k: calls.append(a) or (200, b"{}"))
    with lesson_app.database() as c:
        assert lesson_app.hub_config(c)["configured"] is False
    sync()
    assert calls == []


def test_first_link_reports_and_blocks_rewards(hub, parent):
    hub.add_event("Winter concert", date.today().isoformat(), people=["tyler"], no_screens=True)
    complete_all(parent)
    sync()
    method, path, query, headers, body = [c for c in hub.calls if c[0] == "POST"][-1]
    assert path == "/api/status/tyler" and headers["Authorization"] == f"Bearer {KEY}"
    assert body["complete"] is True and body["missions_done"] == body["missions_total"]
    assert body["rewards_open"] is False  # the concert closes them
    rules = [c for c in hub.calls if c[1] == "/api/screen-rules"][-1]
    assert rules[2]["person"] == "tyler" and rules[2]["date"] == date.today().isoformat()
    page = parent.get("/").text
    assert "Winter concert" in page and parent.get("/youtube-kids").status_code == 403
    parent.post("/parent/rewards", data={"action": "override", "csrf_token": csrf(parent)})
    assert parent.get("/youtube-kids").status_code != 403  # a parent's "Unlock for today" wins over the calendar


def test_first_link_rule_only_counts_for_its_day(hub, parent):
    hub.add_event("Old event", (date.today() - timedelta(days=1)).isoformat(), people=["tyler"], no_screens=True)
    complete_all(parent)
    sync()
    with lesson_app.database() as c:
        assert lesson_app.gate(c)["hub_closed"] is False


def test_first_link_hub_down_changes_nothing(hub, parent):
    hub.down = True
    complete_all(parent)
    sync()
    assert "reach" in setting("hub_last_error")
    with lesson_app.database() as c:
        assert lesson_app.gate(c)["hub_closed"] is False and lesson_app.gate(c)["unlocked"] is True


# ---- connecting from the Family Hub page (instead of .env) ------------------------------------------------------
@pytest.fixture
def page_hub(data_dir, monkeypatch):
    """A FakeHub with nothing in .env: the parent connects it on the Family Hub page."""
    for name in ("HUB_URL", "HUB_KEY", "HUB_PERSON"):
        monkeypatch.delenv(name, raising=False)
    fake = FakeHub()
    fake.people = [p for p in fake.people if p["slug"] != "sam"]  # one child: he's picked by himself
    monkeypatch.setattr(hub_link, "transport", fake)
    return fake


def connect(client, url=BASE, key=KEY):
    return client.post("/parent/hub/connect", data={"csrf_token": csrf(client), "url": url, "key": key})


def everything_saved():
    """Every setting, log line and the rest of the database, as one string (to look for the key in)."""
    with lesson_app.database() as c:
        return "\n".join(c.iterdump())


def test_connect_on_the_page_saves_checks_and_picks_him(page_hub, parent):
    r = connect(parent, url=BASE + "/")
    assert r.status_code == 303 and r.headers["location"] == "/parent#hub"
    assert toast(parent) == ("Connected to Family Hub.", None)
    assert page_hub.calls[0][:2] == ("GET", "/api/people")  # checked with the hub before saving
    assert setting("hub_url") == BASE and setting("hub_person") == "tyler"  # the only child on the hub
    path = lesson_app.hub_key_file()
    assert path.read_text().strip() == KEY and (path.stat().st_mode & 0o777) == 0o600
    assert path.parent == lesson_app.data_dir() and "static" not in path.parts
    assert KEY not in everything_saved()  # never in the settings table, the log or anything else in the database
    page, section = hub_page(parent)
    assert KEY not in page and "key saved" in section and "(from .env)" not in section
    assert 'action="/parent/hub/disconnect"' in section and "Change the address or key" in section
    assert any("connected Family Hub at hub.test:8089" in line for line in recent_log())
    assert page_hub.status[("tyler", "lessongate")]  # connecting synced at once
    assert setting("hub_last_ok_at") and sync()["ok"]
    lesson_app._hub_kick.clear()
    parent.post("/parent/time/add", data={"csrf_token": csrf(parent), "minutes": 15})
    assert lesson_app._hub_kick.is_set()  # changes sync soon, as with .env


def recent_log():
    with lesson_app.database() as c:
        table = next(r[0] for r in c.execute("select name from sqlite_master where type='table' and name in ('log','activity','history')"))
        return [" ".join(str(v) for v in row) for row in c.execute(f"select * from {table} order by rowid desc limit 5")]


def test_two_children_on_the_hub_means_the_parent_picks(page_hub, parent):
    page_hub.people.append({"slug": "sam", "name": "Sam", "color": "#22c55e", "role": "child"})
    connect(parent)
    assert toast(parent)[0] == "Connected to Family Hub. Now choose who he is below."
    assert setting("hub_person") == "" and "Choose who he is" in hub_page(parent)[1]


def test_a_wrong_key_or_no_hub_saves_nothing(page_hub, parent):
    connect(parent, key="wrong-key-0123456789")
    page, section = hub_page(parent)  # one page load: the toast and the form it comes with
    bad = html_lib.unescape(re.search(r'role="alert"><span>(.*?)</span>', page, re.S).group(1))
    assert bad.startswith("Not connected:") and "key" in bad
    assert f'value="{BASE}"' in section and "wrong-key-0123456789" not in page  # the address stays, never the key
    assert setting("hub_url") == "" and not lesson_app.hub_key_file().exists()
    page_hub.down = True
    connect(parent)
    assert "Can't reach" in toast(parent)[1] and setting("hub_url") == "" and not lesson_app.hub_key_file().exists()


def test_bad_addresses_and_keys_are_refused_before_calling(page_hub, parent):
    for url, key in (("ftp://hub.test", KEY), ("http://me:pw@hub.test:8089", KEY), (BASE, "has a space"),
                     (BASE, "short"), (BASE, "")):
        connect(parent, url=url, key=key)
        assert toast(parent)[1] and setting("hub_url") == ""
    assert page_hub.calls == []


def test_a_new_address_needs_the_key_again(page_hub, parent):
    connect(parent)
    page_hub.calls.clear()
    connect(parent, url="http://elsewhere.test:8089", key="")
    assert "Paste the Lesson Gate key" in toast(parent)[1] and page_hub.calls == []  # the saved key went nowhere
    assert setting("hub_url") == BASE
    connect(parent, url=BASE, key="")  # the same address: checked again with the key already saved
    assert toast(parent)[0].startswith("Connected") and page_hub.calls[-1][3]["Authorization"] == f"Bearer {KEY}"


def test_disconnect_forgets_it_and_env_still_works(page_hub, parent, monkeypatch):
    page_hub.add_event("Soccer practice", lesson_app.today(), people=["tyler"])
    connect(parent)
    sync()
    assert cached_count() == 1
    parent.post("/parent/hub/disconnect", data={"csrf_token": csrf(parent)})
    assert toast(parent)[0] == "Disconnected from Family Hub."
    assert setting("hub_url") == "" and not lesson_app.hub_key_file().exists() and cached_count() == 0
    with lesson_app.database() as c:
        assert lesson_app.hub_config(c)["configured"] is False
    assert 'id="hub-setup"' in hub_page(parent)[1]
    # .env as the fallback, and what's saved on the page wins over it
    monkeypatch.setenv("HUB_URL", "http://hub.test:8089")
    monkeypatch.setenv("HUB_KEY", "env-key-0123456789")
    with lesson_app.database() as c:
        cfg = lesson_app.hub_config(c)
    assert cfg["configured"] and cfg["url_from"] == ".env" and cfg["key_from"] == ".env"
    assert "(from .env)" in hub_page(parent)[1]
    assert 'action="/parent/hub/disconnect"' not in hub_page(parent)[1]  # nothing saved here to disconnect
    connect(parent)
    with lesson_app.database() as c:
        cfg = lesson_app.hub_config(c)
    assert cfg["key"] == KEY and cfg["url_from"] == "page" and cfg["key_from"] == "page"
    parent.post("/parent/hub/disconnect", data={"csrf_token": csrf(parent)})
    assert "still set" in toast(parent)[0]


def cached_count():
    with lesson_app.database() as c:
        return c.execute("select count(*) from hub_events").fetchone()[0]


def test_connect_needs_the_csrf_token(page_hub, parent):
    r = parent.post("/parent/hub/connect", data={"url": BASE, "key": KEY})
    assert r.status_code in (400, 403) and setting("hub_url") == "" and page_hub.calls == []
    r = parent.post("/parent/hub/disconnect", data={})
    assert r.status_code in (400, 403)
