import sqlite3

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from techo5ctl import api, auth, secrets, sqlite_import
from techo5ctl.db import MIGRATIONS
from tests.helpers_core import add_device, add_group, make_db, new_db

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def fresh(tmp_path):
    """An app with no user yet (first start without ADMIN_PASSWORD)."""
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    client = TestClient(TestServer(api.build_app(db, static_dir=tmp_path / "s")))
    await client.start_server()
    yield client, db
    await client.close()


async def test_setup_page_creates_first_user_once(fresh):
    c, db = fresh
    assert (await (await c.get("/api/setup")).json()) == {"needed": True}
    assert (await c.get("/api/devices")).status == 401
    assert (await c.post("/api/setup", json={"password": "short"})).status == 400
    assert (await c.post("/api/setup", json={"username": "Bad Name", "password": "long enough"})).status == 400
    r = await c.post("/api/setup", json={"username": "Stefan", "password": "long enough"})
    assert r.status == 201 and (await r.json()) == {"username": "stefan"}
    assert (await c.get("/api/devices")).status == 200          # signed in by setup
    assert (await (await c.get("/api/setup")).json()) == {"needed": False}
    c.session.cookie_jar.clear()
    assert (await c.post("/api/setup", json={"username": "evil", "password": "long enough"})).status == 409
    assert [u["username"] for u in auth.list_users(db)] == ["stefan"]
    assert any(a["key"] == "setup" for a in db.list_audit())


async def test_change_own_password_ends_other_sessions(fresh):
    c, db = fresh
    await c.post("/api/setup", json={"password": "first-pass"})
    other = auth.create_session(db, "admin")                    # e.g. a phone still signed in
    assert (await c.post("/api/auth/password", json={"current": "wrong", "new": "second-pass"})).status == 400
    assert (await c.post("/api/auth/password", json={"current": "first-pass", "new": "short"})).status == 400
    assert (await c.post("/api/auth/password", json={"current": "first-pass", "new": "second-pass"})).status == 200
    assert (await c.get("/api/devices")).status == 200          # this session stays
    assert auth.session_user(db, other) is None                 # the other one ended
    await c.post("/api/auth/logout")
    assert (await c.post("/api/auth/login", json={"password": "first-pass"})).status == 401
    assert (await c.post("/api/auth/login", json={"username": "admin", "password": "second-pass"})).status == 200


async def test_user_management(fresh):
    c, db = fresh
    await c.post("/api/setup", json={"password": "admin-pass"})
    r = await c.post("/api/users", json={"username": "anna", "password": "anna-pass"})
    assert r.status == 201 and (await r.json())["username"] == "anna"
    assert (await c.post("/api/users", json={"username": "anna", "password": "anna-pass"})).status == 400
    assert (await c.post("/api/users", json={"username": "bob", "password": "x"})).status == 400
    assert [u["username"] for u in await (await c.get("/api/users")).json()] == ["admin", "anna"]
    anna = auth.create_session(db, "anna")
    assert (await c.put("/api/users/anna/password", json={"password": "reset-pass"})).status == 200
    assert auth.session_user(db, anna) is None                  # reset ends her sessions
    assert await auth.verify(db, "anna", "reset-pass")
    assert (await c.put("/api/users/admin/password", json={"password": "whatever1"})).status == 400
    assert (await c.put("/api/users/ghost/password", json={"password": "whatever1"})).status == 404
    assert (await c.delete("/api/users/admin")).status == 400   # not yourself
    anna = auth.create_session(db, "anna")
    assert (await c.delete("/api/users/anna")).status == 200
    assert auth.session_user(db, anna) is None
    assert [u["username"] for u in auth.list_users(db)] == ["admin"]
    with pytest.raises(auth.PolicyError):
        auth.delete_user(db, "admin")                           # never the last one
    kinds = {(a["scope_id"], a["key"]) for a in db.list_audit() if a["scope_type"] == "user"}
    assert {("anna", "create"), ("anna", "password"), ("anna", "delete")} <= kinds


async def test_login_throttled(fresh):
    c, db = fresh
    await c.post("/api/setup", json={"password": "admin-pass"})
    c.session.cookie_jar.clear()
    for _ in range(10):
        assert (await c.post("/api/auth/login", json={"password": "nope"})).status == 401
    r = await c.post("/api/auth/login", json={"password": "admin-pass"})   # even the right one now
    assert r.status == 429 and "Retry-After" in r.headers


async def test_session_tokens_stored_hashed(fresh):
    c, db = fresh
    await c.post("/api/setup", json={"password": "admin-pass"})
    token = c.session.cookie_jar.filter_cookies(c.make_url("/"))[auth.COOKIE].value
    stored = [r[0] for r in db.q("SELECT token FROM sessions")]
    assert token not in stored and len(stored) == 1 and len(stored[0]) == 64


def test_sqlite_import(tmp_path):
    src = tmp_path / "techo5ctl.db"
    s = sqlite3.connect(src)
    s.executescript("""
      CREATE TABLE system (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE groups (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, parent_id INTEGER, created_at REAL);
      CREATE TABLE devices (id TEXT PRIMARY KEY, mac TEXT, name TEXT, friendly_name TEXT, model TEXT, version TEXT,
        host TEXT NOT NULL, port INTEGER NOT NULL DEFAULT 6053, psk_enc TEXT, group_id INTEGER,
        pending INTEGER NOT NULL DEFAULT 1, first_seen REAL NOT NULL, last_seen REAL);
      CREATE TABLE catalog (model TEXT, key TEXT, meta TEXT, updated_at REAL, PRIMARY KEY (model, key));
      CREATE TABLE scope_values (scope_type TEXT, scope_id TEXT, key TEXT, value TEXT, updated_at REAL,
        updated_by TEXT, PRIMARY KEY (scope_type, scope_id, key));
      CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, actor TEXT, scope_type TEXT, scope_id TEXT,
        key TEXT, old TEXT, new TEXT, detail TEXT);
      CREATE TABLE users (username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, created_at REAL NOT NULL);
      CREATE TABLE sessions (token TEXT PRIMARY KEY, username TEXT NOT NULL, expires REAL NOT NULL);
      INSERT INTO system VALUES ('schema_version','1'), ('drift_policy','"enforce"');
      INSERT INTO groups VALUES (7, 'Child', 9, 1.0), (9, 'Root', NULL, 1.0);
      INSERT INTO devices VALUES ('aabb', NULL, 'Hall', NULL, 'cannoli', '1.0', '192.168.1.5', 6053, 'enc', 7, 0, 1.0, 2.0);
      INSERT INTO scope_values VALUES ('group','7','night_mode','true',1.0,'admin');
      INSERT INTO audit VALUES (41, 1.0, 'admin', 'fleet', 'fleet', 'volume', '1', '2', NULL);
      INSERT INTO sessions VALUES ('plain-token', 'admin', 9999999999);
    """)
    s.execute("INSERT INTO users VALUES ('admin', ?, 1.0)", (auth._hash("old-password"),))
    s.commit(); s.close()

    db = new_db()
    assert sqlite_import.maybe_import(db, src)
    assert not src.exists() and (tmp_path / "techo5ctl.db.migrated").exists()
    assert db.get_device("aabb")["group_id"] == 7 and db.group_chain(7) == [9, 7]
    assert db.scope_values("group", "7") == {"night_mode": True}
    assert db.get_system("drift_policy") == "enforce" and db.schema_version() == len(MIGRATIONS)
    assert db.q("SELECT COUNT(*) FROM sessions")[0][0] == 0
    assert db.add_group("New", None) == 10 and db.audit("a", "fleet", "fleet", "k", None, None) == 42
    assert not sqlite_import.maybe_import(db, tmp_path / "techo5ctl.db")   # never twice


async def test_sqlite_import_skipped_when_postgres_has_data(tmp_path):
    db = make_db(tmp_path)
    add_group(db, "G"); add_device(db, "x")
    (tmp_path / "techo5ctl.db").write_bytes(b"")
    assert not sqlite_import.maybe_import(db, tmp_path / "techo5ctl.db")
    assert (tmp_path / "techo5ctl.db").exists()


# --- Home Assistant sidebar token (INGRESS_TOKEN) --------------------------------------------------
TOKEN = "t" * 40


@pytest_asyncio.fixture
async def sidebar(tmp_path):
    """An app with a user and INGRESS_TOKEN set, as behind hass_ingress."""
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    auth.setup_first_user(db, "admin", "admin-pass")
    client = TestClient(TestServer(api.build_app(db, static_dir=tmp_path / "s", ingress_token=TOKEN)))
    await client.start_server()
    yield client, db
    await client.close()


def _ha(user="stefan", token=TOKEN):
    h = {auth.INGRESS_TOKEN_HEADER: token}
    if user is not None:
        h[auth.INGRESS_USER_HEADER] = user
    return h


async def test_sidebar_token_signs_in_as_the_home_assistant_user(sidebar):
    c, db = sidebar
    r = await c.get("/api/auth/me", headers=_ha())
    assert r.status == 200 and await r.json() == {"username": "stefan (Home Assistant)", "via": "home-assistant"}
    assert (await c.get("/api/devices", headers=_ha())).status == 200
    assert not c.session.cookie_jar.filter_cookies(c.make_url("/"))      # no session was made
    me = await (await c.get("/api/auth/me", headers=_ha(user=None))).json()
    assert me["username"] == "unknown (Home Assistant)"
    me = await (await c.get("/api/auth/me", headers=_ha(user="Bad<b>Name</b>; ü"))).json()
    assert me["username"] == "BadbNameb ü (Home Assistant)"          # only letters, digits and . @ _ - space
    r = await c.post("/api/users", json={"username": "anna", "password": "anna-pass"}, headers=_ha())
    assert r.status == 201
    assert any(a["actor"] == "stefan (Home Assistant)" and a["scope_id"] == "anna" for a in db.list_audit())
    r = await c.post("/api/auth/password", json={"current": "x", "new": "something-long"}, headers=_ha())
    assert r.status == 400 and "Home Assistant" in (await r.json())["error"]


async def test_sidebar_token_must_match_and_come_once(sidebar):
    c, _ = sidebar
    assert (await c.get("/api/devices", headers=_ha(token="t" * 39))).status == 401
    assert (await c.get("/api/devices", headers=_ha(token=TOKEN + "x"))).status == 401
    assert (await c.get("/api/devices", headers=_ha(token=""))).status == 401
    from multidict import CIMultiDict
    twice = CIMultiDict([(auth.INGRESS_TOKEN_HEADER, TOKEN), (auth.INGRESS_TOKEN_HEADER, TOKEN)])
    assert (await c.get("/api/devices", headers=twice)).status == 401
    users = CIMultiDict([(auth.INGRESS_TOKEN_HEADER, TOKEN), (auth.INGRESS_USER_HEADER, "a"),
                         (auth.INGRESS_USER_HEADER, "b")])
    me = await (await c.get("/api/auth/me", headers=users)).json()
    assert me["username"] == "unknown (Home Assistant)"
    # the controller's own login still works beside it
    assert (await c.post("/api/auth/login", json={"password": "admin-pass"})).status == 200
    assert await (await c.get("/api/auth/me")).json() == {"username": "admin"}


async def test_sidebar_token_does_not_lift_the_cross_site_check(sidebar):
    c, _ = sidebar
    r = await c.post("/api/users", json={"username": "evil", "password": "evil-pass"},
                     headers={**_ha(), "Sec-Fetch-Site": "cross-site"})
    assert r.status == 403


async def test_without_ingress_token_the_headers_mean_nothing(fresh):
    c, db = fresh
    auth.setup_first_user(db, "admin", "admin-pass")
    assert (await c.get("/api/devices", headers=_ha())).status == 401
    assert (await c.get("/api/devices", headers=_ha(token=""))).status == 401


def test_ingress_token_rules():
    assert auth.check_ingress_token(None) is None and auth.check_ingress_token("  ") is None
    assert auth.check_ingress_token(f" {TOKEN}\n") == TOKEN
    for bad in ("short", "x" * 31, "x" * 20 + " " + "x" * 20, "x" * 40 + "\x01"):
        with pytest.raises(ValueError):
            auth.check_ingress_token(bad)
