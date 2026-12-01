"""Link to Family Hub (the family scheduler on the home server).

Every few minutes Lesson Gate tells the hub how today's missions are going (shown on the wall planner) and
asks whether today has an event marked "No screen-time rewards" (a concert night, a family trip). Set in .env:
  HUB_URL=http://10.168.0.223:8085   HUB_KEY=<the lessongate key from the hub's HUB_API_KEYS>   HUB_PERSON=tyler
Nothing is sent when these are empty. If the hub can't be reached, Lesson Gate keeps working as before.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request


def config() -> dict | None:
    url, key, person = (os.getenv(k, "").strip() for k in ("HUB_URL", "HUB_KEY", "HUB_PERSON"))
    if not (url.startswith(("http://", "https://")) and key and person):
        return None
    return {"url": url.rstrip("/"), "key": key, "person": person}


def status_payload(state: dict) -> dict:
    """What the wall planner shows for him: missions done, and whether rewards are open or he's grounded."""
    missions = state.get("missions") or []
    return {"missions_done": sum(1 for m in missions if m.get("status") == "complete"),
            "missions_total": len(missions), "complete": bool(state.get("complete")),
            "rewards_open": bool(state.get("unlocked")), "grounded": bool(state.get("locked"))}


def _request(cfg: dict, method: str, path: str, body: dict | None = None, opener=None) -> dict:
    req = urllib.request.Request(cfg["url"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=10) as r:
        return json.loads(r.read().decode() or "{}")


def sync(cfg: dict, payload: dict, day: str, opener=None) -> dict:
    """Send today's status, then return today's screen rules: {"no_rewards": bool, "reasons": [titles]}."""
    person = urllib.parse.quote(cfg["person"], safe="")
    _request(cfg, "POST", f"/api/status/{person}", payload, opener)
    rules = _request(cfg, "GET", f"/api/screen-rules?person={person}&date={day}", None, opener)
    reasons = [str(r)[:80] for r in rules.get("reasons", []) if isinstance(r, str)][:5]
    return {"no_rewards": rules.get("no_rewards") is True, "reasons": reasons}
