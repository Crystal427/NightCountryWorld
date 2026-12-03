"""Short-lived, world-local control sessions. The browser cookie never contains a bearer."""

import secrets
import threading
import time
from http.cookies import SimpleCookie, CookieError
from urllib.parse import urlparse

from .control import PolicyError


class BrowserAccess:
    def __init__(self):
        self.sessions = {}
        self.codes = {}
        self.lock = threading.Lock()

    def issue_code(self, bearer):
        with self.lock:
            now = time.monotonic()
            self.codes = {k: v for k, v in self.codes.items() if v[1] > now}
            if len(self.codes) >= 128:
                raise PolicyError("Too many pending pairings", 429)
            code = secrets.token_urlsafe(24)
            self.codes[code] = (bearer, now + 120)
            return code

    def redeem(self, code):
        if not isinstance(code, str) or len(code) > 128:
            raise PolicyError("Invalid pairing code", 401)
        with self.lock:
            now = time.monotonic()
            record = self.codes.pop(code, None)
            if not record or record[1] <= now:
                raise PolicyError("Invalid or expired pairing code", 401)
            self.sessions = {k: v for k, v in self.sessions.items() if v[1] > now}
            if len(self.sessions) >= 128:
                raise PolicyError("Too many active browser sessions", 429)
            sid = secrets.token_urlsafe(32)
            self.sessions[sid] = (record[0], now + 900)
            return sid, record[0]

    def lookup(self, sid):
        with self.lock:
            record = self.sessions.get(sid)
            if record and record[1] > time.monotonic():
                return record[0]
            self.sessions.pop(sid, None)
            return None

    def close(self, sid):
        with self.lock:
            self.sessions.pop(sid, None)


def session_id(raw, name):
    try:
        cookies = SimpleCookie()
        cookies.load(raw or "")
        return cookies[name].value if name in cookies else ""
    except CookieError:
        return ""


class BrowserRoutes:
    def _browser_control(self, method, parsed, body):
        store = self.world.ops.store
        sessions = self.world.access
        name = "nc_access_" + self.world.key
        sid = session_id(self.headers.get("Cookie"), name)
        header = self.headers.get("Authorization")
        # Header-based API callers do not acquire an ambient browser identity.
        path = parsed.path.removeprefix("/api/v1/")
        cookie_path = urlparse(self.path).path.split("/api/v1/", 1)[0] + "/api/v1/"
        flags = f"; Path={cookie_path}; HttpOnly; SameSite=Strict; Secure"
        if method == "POST" and (path.startswith("session/") or (sid and not header)):
            # JSON POST only; neither cross-origin nor same-site sibling origins
            # may submit banking-style cookie credentials on another page's behalf.
            origin = self.headers.get("Origin")
            if self.headers.get("Sec-Fetch-Site") == "cross-site" or (
                origin and urlparse(origin).netloc != self.headers.get("Host")
            ):
                raise PolicyError("Cross-origin control request denied", 403)
        if path == "session/pair" and method == "POST":
            # Only an explicit CLI bearer can create a code, not an ambient session.
            store.principal(header)
            return self._json(
                {"pairing_code": sessions.issue_code(header), "expires_in": 120}
            )
        if path == "session/connect" and method == "POST":
            new_sid, credential = sessions.redeem(body.get("pairing_code"))
            who = store.principal(credential)
            sessions.close(sid)
            sid = new_sid
            return self._json(
                {"subject": who}, cookie=f"{name}={sid}; Max-Age=900" + flags
            )
        if path == "session/disconnect" and method == "POST":
            sessions.close(sid)
            return self._json(
                {"connected": False}, cookie=f"{name}=; Max-Age=0" + flags
            )
        if (
            not header
            and sid
            and path.startswith("operator/")
            and not path.startswith("operator/evolution/")
            and not path.startswith("operator/daemon/")
        ):
            raise PolicyError(
                "Use the authenticated operator CLI for this operation", 403
            )
        header = header or sessions.lookup(sid)
        if path == "session" and method == "GET":
            return self._json({"subject": store.principal(header)})
        # Principal and grant checks are re-run by the existing control plane on every call.
        return self._json(
            self.world.ops.route(method, path, parsed.query, body, header)
        )
