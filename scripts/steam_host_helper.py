"""Gaming-PC helper for Lesson Gate. Run this on the PC that runs Steam (Windows or Linux).

It starts one Steam game when the Pi asks. It only ever opens steam://rungameid/<digits>,
and only for requests carrying the shared token. Run it inside the logged-in desktop
session (for example a Startup shortcut), not as a background service, or Steam cannot
show the game.

    set STEAM_HOST_TOKEN=<long random value>      (Windows)
    export STEAM_HOST_TOKEN=<long random value>   (Linux)
    python steam_host_helper.py [port]            (default 8765)

Uses plain HTTP, so keep it on your home network and never forward its port.
"""
import hmac
import json
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ.get("STEAM_HOST_TOKEN", "")


def start_game(app_id: str) -> None:
    url = f"steam://rungameid/{app_id}"
    if sys.platform.startswith("win"):
        os.startfile(url)  # noqa: S606 - url is built from validated digits only
    elif sys.platform == "darwin":
        subprocess.Popen(["open", url])
    else:
        subprocess.Popen(["xdg-open", url])


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code, message):
        body = json.dumps({"message": message}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if self.path != "/launch" or not TOKEN or not hmac.compare_digest(supplied, TOKEN):
            return self._reply(403, "denied")
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 1024)
            app_id = str(json.loads(self.rfile.read(length))["app_id"])
        except (ValueError, KeyError, TypeError):
            return self._reply(400, "bad request")
        if not re.fullmatch(r"\d{1,10}", app_id):
            return self._reply(400, "bad app id")
        start_game(app_id)
        self._reply(200, "started")

    def log_message(self, fmt, *args):
        sys.stderr.write("helper: " + fmt % args + "\n")


if __name__ == "__main__":
    if len(TOKEN) < 16:
        sys.exit("Set STEAM_HOST_TOKEN to a random value of at least 16 characters.")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"Lesson Gate helper listening on port {port}")
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
