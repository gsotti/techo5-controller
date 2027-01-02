import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from techo5ctl import api, auth, secrets
from tests.helpers_core import PSK, add_device, add_group, make_db


pytestmark = pytest.mark.asyncio


class FakeMgr:
    def __init__(self):
        self.online = set()
        self.presses = []
        self.added = []
        self.removed = []
        self.rep = {}
        self.keys = {}
        self.sets = []
        self.on_event = None

    def snapshot(self): return [{"id": i, "online": True, "ip": "1.2.3.4"} for i in self.online]
    def reported(self, i): return self.rep.get(i, {})
    def is_online(self, i): return i in self.online
    def actions(self, i): return [{"key": "restart", "name": "Restart"}] if i in self.online else []
    def drift(self, i): return {}
    def has_key(self, i, k): return k in self.keys.get(i, ())

    async def set_value(self, i, k, v):
        self.sets.append((i, k, v))
        return True

    async def press(self, i, k):
        self.presses.append((i, k))
        return True

    async def add(self, host, port, psk):
        self.added.append((host, port, psk))
        return "host:" + host

    async def adopt(self, i, psk): self.added.append((i, psk))
    async def remove(self, i): self.removed.append(i)


class FakeReconcile:
    def __init__(self): self.calls = []

    async def reconcile_all(self, mgr, db, ids=None):
        self.calls.append(sorted(ids or []))
        return {"ok": True}


@pytest_asyncio.fixture
async def env(tmp_path):
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    auth.bootstrap(db, "hunter22")
    mgr, rec = FakeMgr(), FakeReconcile()
    app = api.build_app(db, mgr, rec, version="t", static_dir=tmp_path / "nostatic", data_dir=tmp_path)
    client = TestClient(TestServer(app))
    await client.start_server()
    r = await client.post("/api/auth/login", json={"password": "hunter22"})
    assert r.status == 200
    yield client, db, mgr, rec, app
    await client.close()


async def test_auth(tmp_path):
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    auth.bootstrap(db, "pw")
    client = TestClient(TestServer(api.build_app(db, version="v9", static_dir=tmp_path)))
    await client.start_server()
    try:
        assert (await client.get("/healthz")).status == 200
        assert (await (await client.get("/healthz")).json()) == {"ok": True, "version": "v9"}
        assert (await client.get("/api/devices")).status == 401
        assert (await client.get("/api/events")).status == 401
        assert (await client.post("/api/auth/login", json={"password": "bad"})).status == 401
        assert (await client.post("/api/auth/login", json={"username": "nobody", "password": "pw"})).status == 401
        r = await client.post("/api/auth/login", json={"password": "pw"})
        cookie = r.headers["Set-Cookie"]
        assert "t5c_session=" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
        assert (await (await client.get("/api/auth/me")).json()) == {"username": "admin"}
        assert (await client.get("/api/devices")).status == 200
        await client.post("/api/auth/logout")
        assert (await client.get("/api/devices")).status == 401
    finally:
        await client.close()


async def test_bootstrap_first_start_only(tmp_path, caplog):
    db = make_db(tmp_path)
    auth.bootstrap(db, None)
    assert "setup page" in caplog.text and auth.needs_setup(db)
    auth.bootstrap(db, "first-pass")
    auth.bootstrap(db, "other-pass")                  # ignored once a user exists
    assert [u["username"] for u in auth.list_users(db)] == ["admin"]
    assert await auth.verify(db, "admin", "first-pass") and not await auth.verify(db, "admin", "other-pass")


async def put(c, st, sid, key, value):
    return await c.put(f"/api/scopes/{st}/{sid}/settings/{key}", json={"value": value})


async def test_put_delete_triggers_reconcile_and_audit(env):
    c, db, mgr, rec, app = env
    g = add_group(db, "G")
    add_device(db, "d1", "cannoli", g)
    add_device(db, "d2", "biscuit")
    r = await put(c, "group", g, "speaker_volume", 40)
    assert r.status == 200
    await api.settle(app)
    assert rec.calls == [["d1"]]
    assert db.scope_values("group", str(g)) == {"speaker_volume": 40}
    await put(c, "fleet", "fleet", "speaker_volume", 10)
    await api.settle(app)
    assert rec.calls[-1] == ["d1", "d2"]
    r = await c.delete(f"/api/scopes/group/{g}/settings/speaker_volume")
    assert (await r.json())["changed"] is True
    await api.settle(app)
    assert db.scope_values("group", str(g)) == {}
    audit = await (await c.get("/api/audit")).json()
    assert [a["new"] for a in audit[:3]] == [None, 10, 40] and audit[2]["old"] is None


async def test_put_rejections(env):
    c, db, *_ = env
    add_device(db, "d1", "biscuit")
    assert (await put(c, "fleet", "fleet", "speaker_volume", 101)).status == 400
    assert (await put(c, "fleet", "fleet", "speaker_volume", "x")).status == 400
    assert (await put(c, "fleet", "fleet", "nope", 1)).status == 400
    assert (await put(c, "fleet", "fleet", "mic_mute", True)).status == 400       # protected
    assert (await put(c, "model", "cannoli", "mic_mute", True)).status == 400
    assert (await put(c, "device", "d1", "mic_mute", True)).status == 200
    assert (await put(c, "device", "ghost", "night_mode", True)).status == 404
    assert (await put(c, "group", "99", "night_mode", True)).status == 404
    assert (await put(c, "bogus", "x", "night_mode", True)).status == 400
    r = await c.put("/api/scopes/fleet/fleet/settings/night_mode", json={})
    assert r.status == 400
    assert db.scope_values("fleet", "fleet") == {}


async def test_value_invalid_for_one_model(env):
    c, db, mgr, rec, app = env
    add_device(db, "c1", "cannoli")
    add_device(db, "b1", "biscuit")
    r = await put(c, "fleet", "fleet", "wake_word", "hey_jarvis")
    assert r.status == 200 and (await r.json())["skipped_models"] == ["biscuit"]
    assert (await put(c, "model", "biscuit", "wake_word", "hey_jarvis")).status == 400


async def test_settings_views(env):
    c, db, mgr, rec, app = env
    add_device(db, "d1", "cannoli")
    mgr.rep["d1"] = {"speaker_volume": 30, "night_mode": False}
    await put(c, "fleet", "fleet", "speaker_volume", 55)
    rows = {r["key"]: r for r in await (await c.get("/api/devices/d1/settings")).json()}
    sv = rows["speaker_volume"]
    assert (sv["managed"], sv["effective"], sv["source"], sv["reported"]) == (True, 55, "fleet", 30)
    nm = rows["night_mode"]
    assert (nm["managed"], nm["effective"], nm["source"]) == (False, False, None)   # unmanaged: device's own
    assert "restart" not in rows
    scope = await (await c.get("/api/scopes/device/d1/settings")).json()
    assert next(r for r in scope if r["key"] == "speaker_volume")["inherited_from"] == "fleet"
    cat = await (await c.get("/api/catalog?model=cannoli")).json()
    assert "speaker_volume" in {r["key"] for r in cat}


async def test_unmanaged_not_written(env):
    c, db, mgr, rec, app = env
    add_device(db, "d1")
    await put(c, "fleet", "fleet", "night_mode", True)
    await c.delete("/api/scopes/fleet/fleet/settings/night_mode")
    from techo5ctl import scopes
    assert scopes.resolve(db, "d1") == {}


async def test_group_crud_and_delete_reparents(env):
    c, db, mgr, rec, app = env
    top = (await (await c.post("/api/groups", json={"name": "Top"})).json())["id"]
    mid = (await (await c.post("/api/groups", json={"name": "Mid", "parent_id": top})).json())["id"]
    leaf = (await (await c.post("/api/groups", json={"name": "Leaf", "parent_id": mid})).json())["id"]
    add_device(db, "d1", "cannoli", mid)
    await put(c, "group", mid, "speaker_volume", 70)
    await put(c, "group", top, "night_mode", True)
    await api.settle(app)
    rec.calls.clear()
    r = await c.delete(f"/api/groups/{mid}")
    assert (await r.json())["reparented_to"] == top
    await api.settle(app)
    groups = {g["id"]: g for g in await (await c.get("/api/groups")).json()}
    assert mid not in groups and groups[leaf]["parent_id"] == top
    assert db.get_device("d1")["group_id"] == top
    assert db.scope_values("group", str(mid)) == {}
    from techo5ctl import scopes
    assert scopes.resolve(db, "d1") == {"night_mode": (True, f"group:{top}")}   # lost mid's value, kept top's
    assert rec.calls == [["d1"]]
    # delete a root group: children become roots
    await c.delete(f"/api/groups/{top}")
    groups = {g["id"]: g for g in await (await c.get("/api/groups")).json()}
    assert groups[leaf]["parent_id"] is None and db.get_device("d1")["group_id"] is None


async def test_group_validation(env):
    c, *_ = env
    a = (await (await c.post("/api/groups", json={"name": "A"})).json())["id"]
    b = (await (await c.post("/api/groups", json={"name": "B", "parent_id": a})).json())["id"]
    assert (await c.patch(f"/api/groups/{a}", json={"parent_id": b})).status == 400     # cycle
    assert (await c.patch(f"/api/groups/{a}", json={"parent_id": a})).status == 400
    assert (await c.post("/api/groups", json={"name": ""})).status == 400
    assert (await c.post("/api/groups", json={"name": "x", "parent_id": 999})).status == 400
    assert (await c.patch("/api/groups/999", json={"name": "x"})).status == 404
    r = await c.patch(f"/api/groups/{b}", json={"parent_id": None, "name": "B2"})
    assert (await r.json())["parent_id"] is None


async def test_device_endpoints(env):
    c, db, mgr, rec, app = env
    add_device(db, "d1", "cannoli")
    g = add_group(db, "G")
    await put(c, "group", g, "speaker_volume", 20)
    await api.settle(app)
    rec.calls.clear()
    # A name is the device's own: refused where its firmware cannot take one, or while it is offline.
    assert (await c.patch("/api/devices/d1", json={"name": "Kitchen"})).status == 409
    mgr.keys["d1"] = {"device_name"}
    assert (await c.patch("/api/devices/d1", json={"name": "Kitchen"})).status == 409
    mgr.online.add("d1")
    assert (await c.patch("/api/devices/d1", json={"name": "x" * 32})).status == 400
    r = await c.patch("/api/devices/d1", json={"name": "Kitchen", "group_id": g})
    j = await r.json()
    assert j["name"] == "Kitchen" and j["group_id"] == g
    assert mgr.sets == [("d1", "device_name", "Kitchen")]
    assert any(a["key"] == "device_name" for a in db.list_audit())
    mgr.online.discard("d1")
    await api.settle(app)
    assert rec.calls == [["d1"]]
    assert (await c.patch("/api/devices/d1", json={"group_id": 999})).status == 400
    assert (await c.post("/api/devices", json={"host": "h", "psk": "short"})).status == 400
    r = await c.post("/api/devices", json={"host": "10.1.1.1", "psk": PSK})
    assert r.status == 201 and mgr.added == [("10.1.1.1", 6053, PSK)]
    assert (await c.post("/api/devices/ghost/adopt", json={"psk": PSK})).status == 404
    assert (await c.post("/api/devices/d1/adopt", json={"psk": PSK})).status == 200
    assert (await c.delete("/api/devices/d1")).status == 200
    assert mgr.removed == ["d1"] and db.get_device("d1") is None
    assert db.scope_values("device", "d1") == {}


async def test_actions_and_fanout(env):
    c, db, mgr, rec, app = env
    g = add_group(db, "G")
    for d in ("a", "b", "c"):
        add_device(db, d, "cannoli", g)
    mgr.online = {"a", "b"}
    add_device(db, "z", "cannoli")      # outside the group
    mgr.online.add("z")
    assert [x["key"] for x in await (await c.get("/api/devices/a/actions")).json()] == ["restart"]
    assert (await c.post("/api/devices/a/actions/nope")).status == 404
    r = await (await c.post(f"/api/scopes/group/{g}/actions/restart")).json()
    assert sorted(r["pressed"]) == ["a", "b"] and r["without_action"] == ["c"] or r["offline"] == ["c"]
    assert sorted(i for i, _ in mgr.presses) == ["a", "b"]
    assert (await c.post("/api/devices/a/actions/restart")).status == 200


async def test_policy(env):
    c, *_ = env
    assert (await (await c.get("/api/policy")).json()) == {"drift_policy": "report"}
    assert (await c.put("/api/policy", json={"drift_policy": "enforce"})).status == 200
    assert (await (await c.get("/api/policy")).json())["drift_policy"] == "enforce"
    assert (await c.put("/api/policy", json={"drift_policy": "x"})).status == 400


async def test_events_websocket(env):
    c, db, mgr, rec, app = env
    add_device(db, "d1")
    ws = await c.ws_connect("/api/events")
    await put(c, "fleet", "fleet", "night_mode", True)
    seen = set()
    for _ in range(3):
        try:
            m = await ws.receive_json(timeout=2)
        except Exception:
            break
        seen.add(m["type"])
    assert "audit" in seen
    mgr.on_event({"type": "state", "id": "d1"})        # from the device manager
    m = await ws.receive_json(timeout=2)
    while m["type"] != "state":
        m = await ws.receive_json(timeout=2)
    await ws.close()


async def test_import_ha_unconfigured(env):
    c, *_ = env
    assert (await (await c.get("/api/import/ha")).json()) == {"available": False, "entries": []}


async def test_static_index(tmp_path):
    secrets.init(tmp_path)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "index.html").write_text("<h1>hi</h1>")
    (tmp_path / "s" / "app.js").write_text("1")
    db = make_db(tmp_path)
    client = TestClient(TestServer(api.build_app(db, static_dir=tmp_path / "s")))
    await client.start_server()
    try:
        assert "<h1>hi</h1>" in await (await client.get("/")).text()
        assert (await client.get("/app.js")).status == 200
        assert (await client.get("/api/devices")).status == 401
    finally:
        await client.close()


async def test_device_key_shown_and_audited(env):
    from techo5ctl import secrets as sec
    c, db, *_ = env
    db.upsert_device("k1", host="10.0.0.9", pending=0, psk_enc=sec.encrypt(PSK))
    db.upsert_device("k2", host="10.0.0.8", pending=1)
    r = await c.get("/api/devices/k1/key")
    assert r.status == 200 and (await r.json())["psk"] == PSK
    assert r.headers["Cache-Control"] == "no-store"
    assert any(a["key"] == "key_shown" and a["scope_id"] == "k1" for a in db.list_audit())
    assert (await c.get("/api/devices/k2/key")).status == 404
    assert (await c.get("/api/devices/ghost/key")).status == 404
    await c.post("/api/auth/logout")
    assert (await c.get("/api/devices/k1/key")).status == 401


async def test_protected_buttons_device_only(env):
    c, db, mgr, rec, app = env
    g = add_group(db, "G")
    add_device(db, "a", "cannoli", g)
    mgr.online = {"a"}
    mgr.actions = lambda i: [{"key": "restart", "name": "Restart"}, {"key": "setup_let_in", "name": "Let in"}]
    acts = {x["key"]: x["protected"] for x in await (await c.get("/api/devices/a/actions")).json()}
    assert acts == {"restart": False, "setup_let_in": True}
    for st, sid in (("fleet", "fleet"), ("model", "cannoli"), ("group", str(g))):
        assert (await c.post(f"/api/scopes/{st}/{sid}/actions/setup_let_in")).status == 400
    assert mgr.presses == []
    assert (await c.post("/api/scopes/device/a/actions/setup_let_in")).status == 200
    assert (await c.post("/api/devices/a/actions/setup_let_in")).status == 200
    assert mgr.presses == [("a", "setup_let_in"), ("a", "setup_let_in")]


async def test_cross_site_requests_refused(env):
    c, db, mgr, rec, app = env
    add_device(db, "a", "cannoli")
    mgr.online = {"a"}
    url = "/api/scopes/fleet/fleet/actions/restart"
    # the attack: a page on another port of the same host, simple text/plain POST
    r = await c.post(url, data="{}", headers={"Origin": "http://192.168.1.111:8123", "Content-Type": "text/plain"})
    assert r.status == 403
    r = await c.post(url, headers={"Sec-Fetch-Site": "same-site", "Origin": "http://192.168.1.111:8123"})
    assert r.status == 403
    assert (await c.post(url, headers={"Origin": "null"})).status == 403
    assert (await c.post("/api/auth/logout", headers={"Sec-Fetch-Site": "cross-site"})).status == 403
    assert mgr.presses == []
    # the dashboard itself
    host = f"{c.host}:{c.port}"
    assert (await c.post(url, headers={"Origin": f"http://{host}"})).status == 200
    assert (await c.post(url, headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://x"})).status == 200
    assert (await c.post(url)).status == 200           # non-browser client
    # GETs are not checked (they change nothing)
    assert (await c.get("/api/devices", headers={"Sec-Fetch-Site": "cross-site"})).status == 200
    # JSON bodies need the JSON content type
    r = await c.post("/api/groups", data='{"name": "x"}', headers={"Content-Type": "text/plain"})
    assert r.status == 400


async def test_events_websocket_cross_site_refused(env):
    c, *_ = env
    with pytest.raises(Exception):
        await c.ws_connect("/api/events", headers={"Origin": "http://evil.example"})
    ws = await c.ws_connect("/api/events", headers={"Origin": f"http://{c.host}:{c.port}"})
    await ws.close()


async def test_security_headers(tmp_path):
    secrets.init(tmp_path)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "index.html").write_text('<script type="importmap">{"imports":{}}</script>')
    client = TestClient(TestServer(api.build_app(make_db(tmp_path), static_dir=tmp_path / "s")))
    await client.start_server()
    try:
        for path in ("/", "/api/devices", "/healthz"):
            h = (await client.get(path)).headers
            assert h["X-Frame-Options"] == "DENY" and h["X-Content-Type-Options"] == "nosniff"
            assert "frame-ancestors 'none'" in h["Content-Security-Policy"]
        import base64, hashlib, re
        served = re.search(r'<script type="importmap">(.*?)</script>', await (await client.get("/")).text(), re.S)[1]
        digest = base64.b64encode(hashlib.sha256(served.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in h["Content-Security-Policy"]
    finally:
        await client.close()


async def test_frame_ancestors_for_the_home_assistant_sidebar(tmp_path):
    secrets.init(tmp_path)
    app = api.build_app(make_db(tmp_path), static_dir=tmp_path / "nostatic", frame_ancestors="'self'")
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        h = (await client.get("/healthz")).headers
        assert h["X-Frame-Options"] == "SAMEORIGIN"
        assert "frame-ancestors 'self'" in h["Content-Security-Policy"]
    finally:
        await client.close()


def test_frame_headers():
    assert api.frame_headers(None) == ("'none'", "DENY")
    assert api.frame_headers("  ") == ("'none'", "DENY")
    assert api.frame_headers("'self'") == ("'self'", "SAMEORIGIN")
    assert api.frame_headers("'self'  https://ha.example:8123") == ("'self' https://ha.example:8123", None)
    for bad in ("*", "self", "'none' 'self'", "'self'; script-src *", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            api.frame_headers(bad)


async def test_wakeword_upload_route(env, monkeypatch):
    import io, zipfile
    from aiohttp import FormData
    from techo5ctl import wakeupload
    c, db, mgr, rec, app = env
    g = add_group(db, "G")
    for d in ("a", "b", "c"):
        add_device(db, d, "cannoli", g)
    mgr.online = {"a", "b"}
    mgr.actions = lambda i: [{"key": "setup_let_in", "name": "Let in"}] if i == "a" else [{"key": "restart", "name": "R"}]
    sent = []

    async def fake_upload(m, did, host, wm, port=8181):
        sent.append((did, wm.phrase))
        return f"{wm.phrase} (x)"
    monkeypatch.setattr(wakeupload, "upload", fake_upload)
    mgr.refresh_wake = lambda i: __import__("asyncio").sleep(0)

    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("x.json", '{"wake_word": "Hey Toaster"}')
        z.writestr("x.tflite", b"M")
    form = FormData()
    form.add_field("file", b.getvalue(), filename="hey.zip", content_type="application/zip")
    r = await c.post(f"/api/scopes/group/{g}/wakewords", data=form)
    assert r.status == 200
    res = await r.json()
    assert res["word"] == "Hey Toaster" and res["uploaded"] == [{"id": "a", "answer": "Hey Toaster (x)", "via": "setup page"}]
    assert res["unsupported"] == ["b"] and res["offline"] == ["c"] and sent == [("a", "Hey Toaster")]
    assert any(a["key"] == "wake_word_upload" for a in db.list_audit())

    form = FormData()
    form.add_field("file", b"not a zip", filename="x.zip")
    assert (await c.post(f"/api/scopes/group/{g}/wakewords", data=form)).status == 400
    assert (await c.post(f"/api/scopes/group/{g}/wakewords", json={})).status == 400
    form = FormData()
    form.add_field("file", b.getvalue(), filename="hey.zip")
    r = await c.post(f"/api/scopes/group/{g}/wakewords", data=form, headers={"Origin": "http://evil.example"})
    assert r.status == 403


async def test_scope_settings_say_where_a_value_is_applied(env):
    c, db, mgr, rec, app = env
    g = add_group(db, "G")
    for d in ("a", "b", "c", "d"):
        add_device(db, d, "cannoli", g)
    mgr.online = {"a", "b", "d"}
    mgr.rep = {"a": {"night_mode": True}, "b": {"night_mode": False}, "d": {"night_mode": False}}
    await put(c, "fleet", "fleet", "night_mode", True)
    await put(c, "device", "d", "night_mode", False)           # d is ruled by its own value
    rows = {r["key"]: r for r in await (await c.get("/api/scopes/fleet/fleet/settings")).json()}
    a = rows["night_mode"]["applied"]
    assert (a["total"], a["ok"], a["waiting"], a["offline"]) == (3, ["a"], ["b"], ["c"])
    assert "applied" not in rows["speaker_volume"]              # not set here
    rows = {r["key"]: r for r in await (await c.get("/api/scopes/device/d/settings")).json()}
    assert "applied" not in rows["night_mode"]                   # the device page reads `reported` instead


async def test_wakeword_upload_uses_the_api_action_where_offered(env, monkeypatch):
    import io, zipfile
    from aiohttp import ClientSession, FormData
    from techo5ctl import wakeupload
    c, db, mgr, rec, app = env
    add_device(db, "d", "cannoli")
    add_device(db, "old", "cannoli")
    mgr.online = {"d", "old"}
    mgr.actions = lambda i: [{"key": "setup_let_in", "name": "Let in"}]
    base = str(c.make_url("")).rstrip("/")
    monkeypatch.setattr(wakeupload, "base_url_for", lambda host, port: base)
    monkeypatch.setattr(wakeupload, "resolve_hosts", lambda host: {"127.0.0.1"})
    async def fake_upload(m, did, host, wm, port=8181):
        return f"{wm.phrase} (page)"
    monkeypatch.setattr(wakeupload, "upload", fake_upload)
    mgr.refresh_wake = lambda i: __import__("asyncio").sleep(0)
    mgr.has_action = lambda i, name: i == "d" and name == "wake_word_install"
    fetched, urls = {}, {}

    async def call_action(i, name, data, timeout=30.0):
        # what the device does: fetch both files from where it is told
        urls.update(data)
        async with ClientSession() as s:
            for k, u in data.items():
                async with s.get(u) as r:
                    assert r.status == 200, (k, r.status)
                    fetched[k] = await r.read()
        return {"id": "hey_toaster", "phrase": "Hey Toaster"}
    mgr.call_action = call_action

    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("x.json", '{"wake_word": "Hey Toaster"}')
        z.writestr("x.tflite", b"MODEL")
    form = FormData()
    form.add_field("file", b.getvalue(), filename="hey.zip", content_type="application/zip")
    res = await (await c.post("/api/scopes/fleet/fleet/wakewords", data=form)).json()
    assert sorted(res["uploaded"], key=lambda u: u["id"]) == [
        {"id": "d", "answer": "Hey Toaster (hey_toaster)", "via": "api"},
        {"id": "old", "answer": "Hey Toaster (page)", "via": "setup page"}]
    assert fetched == {"manifest_url": b'{"wake_word": "Hey Toaster"}', "model_url": b"MODEL"}
    # the token is gone once the upload is done, and was never a session-protected /api path
    assert urls["model_url"].startswith(base + "/fetch/wake/")
    async with ClientSession() as s, s.get(urls["model_url"]) as r:
        assert r.status == 404


def test_wake_offers_are_one_time_and_for_the_devices_only():
    from techo5ctl import wakeupload
    wm = wakeupload.WakeModel("Hi", b"{}", b"M", "x.json", "x.tflite")
    offers = wakeupload.Offers()
    t = offers.add(wm, {"192.168.1.72"})
    assert offers.get(t, "192.168.1.72") is wm
    assert offers.get(t, "192.168.1.99") is None and offers.get("guess", "192.168.1.72") is None
    offers._by[t].until = 0
    assert offers.get(t, "192.168.1.72") is None
    t2 = offers.add(wm, {"192.168.1.72"})
    assert t2 != t
    offers.drop(t2)
    assert offers.get(t2, "192.168.1.72") is None


async def test_wake_word_library(env, monkeypatch):
    import io, zipfile
    from aiohttp import FormData
    from techo5ctl import wakeupload
    c, db, mgr, rec, app = env
    for d in ("a", "b", "c"):
        add_device(db, d, "cannoli")
    mgr.online = {"a", "b"}
    phrases = {"a": {"Okay Nabu"}, "b": {"Okay Nabu", "Hey Toaster"}}
    mgr.wake_phrases = lambda i: phrases.get(i) if i in mgr.online else None
    mgr.has_action = lambda i, name: name == wakeupload.INSTALL_ACTION
    mgr.online_ids = lambda: sorted(mgr.online)
    mgr.host_of = lambda i: "127.0.0.1"
    mgr.refresh_wake = lambda i: __import__("asyncio").sleep(0)
    monkeypatch.setattr(wakeupload, "base_url_for", lambda host, port: "http://ctl")
    monkeypatch.setattr(wakeupload, "resolve_hosts", lambda host: {"127.0.0.1"})
    sent = []

    async def install(m, did, base, token):
        sent.append(did)
        phrases[did] = phrases[did] | {"Hey Toaster"}
        return "Hey Toaster (hey_toaster)"
    monkeypatch.setattr(wakeupload, "install", install)

    def form():
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("x.json", '{"wake_word": "Hey Toaster"}')
            z.writestr("x.tflite", b"MODEL")
        f = FormData()
        f.add_field("file", b.getvalue(), filename="hey.zip", content_type="application/zip")
        return f

    assert (await (await c.get("/api/wakewords")).json()) == {"words": [], "removals": [], "max": 8}
    r = await c.post("/api/wakewords", data=form())
    assert r.status == 200
    res = await r.json()
    assert res["word"]["phrase"] == "Hey Toaster" and sent == ["a"]       # b had it, c is offline
    assert res["installed"] == [{"id": "a", "key": "hey_toaster", "answer": "Hey Toaster (hey_toaster)"}]
    w = res["words"][0]
    assert (sorted(w["have"]), w["missing"], w["unknown"]) == (["a", "b"], [], ["c"])
    assert any(a["key"] == "wake_word_library_add" for a in db.list_audit())

    # c connects later (a new device does the same): the controller's hook sends it what it lacks
    mgr.online.add("c")
    phrases["c"] = set()
    await api._wake_after_connect(app, "c")
    assert sent == ["a", "c"]
    w = (await (await c.get("/api/wakewords")).json())["words"][0]
    assert sorted(w["have"]) == ["a", "b", "c"]

    r = await c.post("/api/wakewords", data=form(), headers={"Origin": "http://evil.example"})
    assert r.status == 403
    assert (await c.delete("/api/wakewords/hey_toaster")).status == 200
    assert (await c.delete("/api/wakewords/hey_toaster")).status == 404
    assert (await c.delete("/api/wakewords/..")).status in (400, 404)
    assert (await (await c.get("/api/wakewords")).json())["words"] == []
    assert any(a["key"] == "wake_word_library_remove" for a in db.list_audit())


async def test_the_fleet_can_set_automatic_updates(env):
    from techo5ctl import catalog
    from tests.helpers_core import ent
    c, db, mgr, rec, app = env
    catalog.upsert_from_entities(db, "cannoli", [ent("update_automatically", "switch"),
                                                 ent("update_channel", "select", options=["stable", "beta"])])
    add_device(db, "a", "cannoli")
    assert (await put(c, "fleet", "fleet", "update_automatically", True)).status == 200
    assert (await put(c, "fleet", "fleet", "update_channel", "beta")).status == 400      # still device-only
    rows = {r["key"]: r for r in await (await c.get("/api/scopes/fleet/fleet/settings")).json()}
    assert rows["update_automatically"]["value"] is True and not rows["update_automatically"]["protected"]


async def test_the_home_assistant_theme_is_served_and_off_by_default(tmp_path):
    """static/theme-ha.css: linked disabled in index.html (app.js turns it on), served like the rest."""
    from pathlib import Path
    static = Path(api.__file__).parent / "static"
    index = (static / "index.html").read_text()
    assert '<link rel="stylesheet" href="theme-ha.css" id="theme-ha" disabled>' in index
    assert index.index("app.css") < index.index("theme-ha.css")  # it overrides app.css's colours
    secrets.init(tmp_path)
    client = TestClient(TestServer(api.build_app(make_db(tmp_path), static_dir=static)))
    await client.start_server()
    try:
        r = await client.get("/theme-ha.css")
        assert r.status == 200 and "--accent: #03a9f4" in await r.text()
    finally:
        await client.close()


def test_index_versions_every_file(tmp_path):
    """A new version loads under new URLs, so a browser's cached app.js/api.js is never mixed in."""
    import json, re
    (tmp_path / "index.html").write_text(
        '<link rel="stylesheet" href="app.css"><link rel="stylesheet" href="theme-ha.css" id="theme-ha" disabled>\n'
        '<script type="importmap">\n{ "imports": { "preact": "./vendor/preact.module.js", "x": "https://cdn.example/x.js" } }\n</script>\n'
        '<script type="module" src="app.js"></script>')
    out = api.index_html(tmp_path, "0.2.28")
    assert 'href="app.css?v=0.2.28"' in out and 'href="theme-ha.css?v=0.2.28"' in out and 'src="app.js?v=0.2.28"' in out
    imports = json.loads(re.search(r'<script type="importmap">(.*?)</script>', out, re.S)[1])["imports"]
    assert imports == {"preact": "./vendor/preact.module.js?v=0.2.28", "x": "https://cdn.example/x.js",
                       "./api.js": "./api.js?v=0.2.28", "./dev/mock.js": "./dev/mock.js?v=0.2.28"}
    assert api.index_html(tmp_path / "missing", "1") is None
