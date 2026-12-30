"""Users (bcrypt), cookie sessions stored in the DB (as SHA-256 of the token), first-start setup,
login throttling, the Home Assistant sidebar token (INGRESS_TOKEN), and the aiohttp middleware that also
refuses cross-site writes."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets as _secrets
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

import bcrypt
from aiohttp import web

log = logging.getLogger("techo5ctl.auth")

COOKIE = "t5c_session"
SESSION_SECONDS = 30 * 86400
ADMIN = "admin"
PUBLIC_API = {"/api/auth/login", "/api/auth/logout", "/api/setup"}
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
MIN_PASSWORD = 8
# A bcrypt hash of a random password, checked when the user does not exist so timing does not tell.
_DUMMY = bcrypt.hashpw(_secrets.token_bytes(16), bcrypt.gensalt()).decode()


class PolicyError(ValueError):
    """A username or password the rules do not allow; the message is shown to the user."""


def _hash(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def _check(pw: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode()[:72], h.encode())
    except ValueError:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_username(name) -> str:
    name = str(name or "").strip().lower()
    if not USERNAME.match(name):
        raise PolicyError("username: 1 to 32 of a-z 0-9 . _ - (starting with a letter or digit)")
    return name


def check_password(pw) -> str:
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        raise PolicyError(f"password: at least {MIN_PASSWORD} characters")
    if len(pw.encode()) > 72:
        raise PolicyError("password: at most 72 bytes")
    return pw


# --- users ------------------------------------------------------------------------------------------
def needs_setup(db) -> bool:
    return not db.q("SELECT 1 FROM users LIMIT 1")


def bootstrap(db, admin_password: str | None) -> None:
    """First start only: create "admin" from ADMIN_PASSWORD; without it the dashboard asks (setup page)."""
    if not needs_setup(db):
        return
    if admin_password:
        db.x("INSERT INTO users (username, pw_hash, created_at) VALUES (?,?,?) ON CONFLICT DO NOTHING",
             (ADMIN, _hash(admin_password[:72]), time.time()))
        log.info("Created user %r from ADMIN_PASSWORD", ADMIN)
    else:
        log.warning("No user yet: open the dashboard to create the first one (setup page). "
                    "Until then anyone who can reach it can do that.")


def setup_first_user(db, username, password) -> str:
    """Create the first user; refused once any user exists (also under a race)."""
    username, password = check_username(username), check_password(password)
    pw_hash = _hash(password)
    with db.tx():
        db.x("SELECT pg_advisory_xact_lock(hashtext('techo5ctl-setup'))")
        if not needs_setup(db):
            raise PermissionError("already set up")
        db.x("INSERT INTO users (username, pw_hash, created_at) VALUES (?,?,?)", (username, pw_hash, time.time()))
    log.info("Setup: created user %r", username)
    return username


def list_users(db) -> list[dict]:
    return [{"username": r["username"], "created_at": r["created_at"],
             "password_changed_at": r["password_changed_at"], "sessions": r["sessions"]}
            for r in db.q("SELECT u.username, u.created_at, u.password_changed_at, "
                          "(SELECT COUNT(*) FROM sessions s WHERE s.username=u.username AND s.expires>=?) AS sessions "
                          "FROM users u ORDER BY u.username", (time.time(),))]


def user_exists(db, username: str) -> bool:
    return bool(db.q("SELECT 1 FROM users WHERE username=?", (username,)))


def create_user(db, username, password) -> str:
    username, password = check_username(username), check_password(password)
    if db.q("INSERT INTO users (username, pw_hash, created_at) VALUES (?,?,?) "
            "ON CONFLICT DO NOTHING RETURNING username", (username, _hash(password), time.time())):
        return username
    raise PolicyError("a user with that name exists")


def set_password(db, username: str, password, keep_token: str | None = None) -> None:
    """New password; every session of that user ends except keep_token (the one changing it)."""
    pw_hash = _hash(check_password(password))
    with db.tx():
        db.x("UPDATE users SET pw_hash=?, password_changed_at=? WHERE username=?", (pw_hash, time.time(), username))
        db.x("DELETE FROM sessions WHERE username=? AND token<>?",
             (username, _token_hash(keep_token) if keep_token else ""))


def delete_user(db, username: str) -> None:
    with db.tx():
        if len(db.q("SELECT 1 FROM users")) <= 1:
            raise PolicyError("the last user cannot be deleted")
        db.x("DELETE FROM users WHERE username=?", (username,))      # sessions go with it (FK cascade)


async def verify(db, username: str, password: str) -> bool:
    rows = db.q("SELECT pw_hash FROM users WHERE username=?", (username,))
    ok = await asyncio.to_thread(_check, password, rows[0][0] if rows else _DUMMY)
    return ok and bool(rows)


# --- sessions ---------------------------------------------------------------------------------------
def create_session(db, username: str) -> str:
    token = _secrets.token_urlsafe(32)
    now = time.time()
    db.x("DELETE FROM sessions WHERE expires<?", (now,))
    db.x("INSERT INTO sessions VALUES(?,?,?)", (_token_hash(token), username, now + SESSION_SECONDS))
    return token


def session_user(db, token: str | None) -> str | None:
    if not token:
        return None
    rows = db.q("SELECT username, expires FROM sessions WHERE token=?", (_token_hash(token),))
    if not rows or rows[0][1] < time.time():
        return None
    return rows[0][0]


def destroy_session(db, token: str | None) -> None:
    if token:
        db.x("DELETE FROM sessions WHERE token=?", (_token_hash(token),))


def set_cookie(resp: web.StreamResponse, token: str, secure: bool = False) -> None:
    resp.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="Strict", path="/",
                    secure=secure)


# --- login throttling -------------------------------------------------------------------------------
class Throttle:
    """At most `limit` failed logins per client address in `window` seconds."""

    def __init__(self, limit: int = 10, window: float = 600):
        self.limit, self.window = limit, window
        self.fails: dict[str, deque] = defaultdict(deque)

    def _trim(self, key: str) -> deque:
        q, cut = self.fails[key], time.monotonic() - self.window
        while q and q[0] < cut:
            q.popleft()
        return q

    def blocked(self, key: str) -> float:
        """Seconds until the next try is allowed (0: allowed now)."""
        q = self._trim(key)
        return (q[0] + self.window - time.monotonic()) if len(q) >= self.limit else 0

    def fail(self, key: str) -> None:
        self._trim(key).append(time.monotonic())
        if len(self.fails) > 10000:            # keep memory bounded under a spray of addresses
            self.fails.pop(next(iter(self.fails)))

    def reset(self, key: str) -> None:
        self.fails.pop(key, None)


# --- Home Assistant sidebar (hass_ingress) ---------------------------------------------------------
# hass_ingress puts a page in Home Assistant's sidebar and proxies it; its `headers:` option adds fixed
# headers to every proxied request, replacing any the browser sent under the same name, and fills
# `$username` with the signed-in Home Assistant user. With INGRESS_TOKEN set, a request carrying that
# token is signed in without the controller's own login, as "<user> (Home Assistant)". The token is a
# shared secret like a password: anyone who has it is signed in, whichever way they reach the port.
INGRESS_TOKEN_HEADER = "X-Techo5-Ingress-Token"
INGRESS_USER_HEADER = "X-Techo5-Ingress-User"
INGRESS_SUFFIX = " (Home Assistant)"
MIN_INGRESS_TOKEN = 32
_INGRESS_NAME_DROP = re.compile(r"[^\w.@ -]")


def check_ingress_token(value: str | None) -> str | None:
    """INGRESS_TOKEN -> the token, or None when unset. Too short or with spaces: ValueError."""
    value = (value or "").strip()
    if not value:
        return None
    if len(value) < MIN_INGRESS_TOKEN or any(c.isspace() or not c.isprintable() for c in value):
        raise ValueError(f"INGRESS_TOKEN: at least {MIN_INGRESS_TOKEN} characters, no spaces "
                         "(e.g. from `openssl rand -hex 32`)")
    return value


def ingress_user(request: web.Request) -> str | None:
    """The user a valid sidebar token signs in, or None. The headers must each come exactly once."""
    token = request.app.get("ingress_token")
    if not token:
        return None
    sent = request.headers.getall(INGRESS_TOKEN_HEADER, [])
    if not sent:
        return None
    if len(sent) != 1 or not hmac.compare_digest(sent[0].encode(), token.encode()):
        if not request.app.get("ingress_warned"):
            request.app["ingress_warned"] = True
            log.warning("a request carried a wrong %s (from %s): check INGRESS_TOKEN and hass_ingress' headers",
                        INGRESS_TOKEN_HEADER, request.remote)
        return None
    names = request.headers.getall(INGRESS_USER_HEADER, [])
    name = _INGRESS_NAME_DROP.sub("", names[0]).strip()[:64] if len(names) == 1 else ""
    return (name or "unknown") + INGRESS_SUFFIX


# --- middleware -------------------------------------------------------------------------------------
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def cross_site(request: web.Request) -> bool:
    """True when a browser sent this request from another origin (another port or host counts).

    Sec-Fetch-Site is authoritative when present; otherwise compare Origin with the Host we were
    reached at. Requests with neither header come from non-browser clients (curl, scripts) and pass.
    """
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site not in ("same-origin", "none")
    origin = request.headers.get("Origin")
    if origin is None:
        return False
    if origin == "null":
        return True
    host = request.headers.get("X-Forwarded-Host") or request.host or ""
    return urlsplit(origin).netloc.lower() != host.split(",")[0].strip().lower()


@web.middleware
async def auth_middleware(request: web.Request, handler):
    path = request.path
    if path.startswith("/api/") and (request.method not in SAFE_METHODS or path == "/api/events") \
            and cross_site(request):
        log.warning("refused cross-site %s %s (Origin %s)", request.method, path, request.headers.get("Origin"))
        return web.json_response({"error": "cross-site request refused"}, status=403)
    if path.startswith("/api/") and path not in PUBLIC_API:
        user = ingress_user(request)
        request["via"] = "home-assistant" if user else None
        if user is None:
            user = session_user(request.app["db"], request.cookies.get(COOKIE))
        if user is None:
            return web.json_response({"error": "authentication required"}, status=401)
        request["user"] = user
    return await handler(request)
