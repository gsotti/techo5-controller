"""Device logs, offline alerts, removing wake words, staged firmware rollout and settings backups."""
import asyncio
import json
import time

import pytest
from aioesphomeapi.model import LogLevel, SensorState, TextSensorState, UpdateState

from techo5ctl import alerts, api, backups, devlogs, devices, secrets, wakeupload
from techo5ctl.firmware import Store
from techo5ctl.wakelib import REMOVE_ACTION, Library, Syncer
from tests.helpers_core import add_device, make_db
from tests.test_api import env  # noqa: F401  (fixture)
from tests.test_firmware import elf, put

pytestmark = pytest.mark.asyncio


# --- device logs --------------------------------------------------------------------------------------
def test_device_logs_keep_the_newest_lines_per_device():
    logs = devlogs.DeviceLogs(max_lines=3)
    logs.mark("a", "the controller connected")
    for i in range(4):
        logs.add("a", LogLevel.LOG_LEVEL_WARN, f"\x1b[33mline {i}\x1b[0m\r\n".encode())
    logs.add("b", LogLevel.LOG_LEVEL_ERROR, b"")               # empty lines are not kept
    got = logs.get("a")
    assert [l["text"] for l in got] == ["line 1", "line 2", "line 3"] and {l["level"] for l in got} == {"warn"}
    assert logs.get("a", after=got[1]["seq"]) == [got[2]]
    assert logs.get("a", limit=1) == [got[2]] and logs.get("b") == []
    logs.rename("a", "c")
    assert logs.get("a") == [] and len(logs.get("c")) == 3
    logs.drop("c")
    assert logs.get("c") == []


def test_device_log_level_from_env():
    assert devlogs.level_from_env({}) == LogLevel.LOG_LEVEL_INFO
    assert devlogs.level_from_env({"DEVICE_LOG_LEVEL": "debug"}) == LogLevel.LOG_LEVEL_DEBUG
    assert devlogs.level_from_env({"DEVICE_LOG_LEVEL": "off"}) is None
    assert devlogs.level_from_env({"DEVICE_LOG_LEVEL": "nonsense"}) == LogLevel.LOG_LEVEL_INFO


# --- what a device says about updates ----------------------------------------------------------------
class _Mgr:
    def __init__(self):
        self.events, self.logs = [], devlogs.DeviceLogs()

    def emit(self, e): self.events.append(e)


def test_the_link_follows_update_state_free_space_and_the_log():
    from aioesphomeapi import SensorInfo, TextSensorInfo, UpdateInfo
    m = _Mgr()
    link = devices.DeviceLink(m, "a", "h", 6053, "psk")
    ents = [UpdateInfo(object_id="firmware", key=7), SensorInfo(object_id="free_space", key=8),
            TextSensorInfo(object_id="update_status", key=9), SensorInfo(object_id="cpu_temperature", key=10)]
    link.status_keys = devices.map_status(ents)
    link.by_status = {(dev, k): n for n, (k, dev) in link.status_keys.items()}
    assert set(link.status_keys) == {"firmware", "free_space", "update_status"}
    link._on_state(UpdateState(key=7, current_version="v1", latest_version="v2", in_progress=True,
                               has_progress=True, progress=40.0))
    link._on_state(SensorState(key=8, state=51200.0))
    link._on_state(SensorState(key=8, state=51200.0))          # unchanged: no second event
    link._on_state(TextSensorState(key=9, state="installed v1"))
    link._on_state(SensorState(key=10, state=40.0))            # not followed
    assert link.status == {"firmware": {"current": "v1", "latest": "v2", "in_progress": True, "progress": 40.0},
                           "free_space": 51200.0, "update_status": "installed v1"}
    assert [e["key"] for e in m.events] == ["firmware", "free_space", "update_status"]

    class Msg:
        level, message = LogLevel.LOG_LEVEL_ERROR, b"boom"
    link._on_log(Msg())
    assert m.logs.get("a")[-1] == {**m.logs.get("a")[-1], "level": "error", "text": "boom"}


# --- offline alerts ------------------------------------------------------------------------------------
class AlertMgr:
    def __init__(self): self.online = set()
    def is_online(self, i): return i in self.online


@pytest.fixture
def watcher(tmp_path):
    db = make_db(tmp_path)
    mgr = AlertMgr()
    w = alerts.Watcher(db, mgr, started_at=1000.0)
    w.sent, w.fail = [], False

    async def send(url, body):
        if w.fail:
            raise RuntimeError("down")
        w.sent.append((url, body))
    w.send = send
    return db, mgr, w


def test_an_offline_device_is_alerted_once_and_its_return_too(watcher):
    db, mgr, w = watcher
    add_device(db, "a", last_seen=500.0)      # offline since before the controller started
    add_device(db, "b", last_seen=1100.0)
    add_device(db, "m", last_seen=900.0)
    mgr.online = set()
    asyncio.run(w.check(now=1000.0 + 3600))
    assert w.sent == []                                       # no webhook: nothing to send
    alerts.set_config(db, {"webhook_url": "http://ha:8123/api/webhook/x", "after_minutes": 10, "muted": ["m"]})

    asyncio.run(w.check(now=1000.0 + 9 * 60))                 # counted from the start, not from last_seen
    assert w.sent == []
    asyncio.run(w.check(now=1000.0 + 10 * 60))
    assert [b["device_id"] for _, b in w.sent] == ["a"]       # b only went at 1100; m is muted
    body = w.sent[0][1]
    assert body["event"] == "offline" and body["minutes"] == 10 and "offline" in body["message"]
    asyncio.run(w.check(now=1000.0 + 20 * 60))
    assert sorted(b["device_id"] for _, b in w.sent) == ["a", "b"]   # b now; a not twice
    assert {o["id"]: o["alerted"] for o in w.offline(now=1000.0 + 20 * 60)} == {"a": True, "b": True, "m": False}

    mgr.online = {"a"}
    w.fail = True
    asyncio.run(w.check(now=1000.0 + 30 * 60))
    assert w.last_error and "down" in w.last_error            # not sent: tried again next time
    w.fail = False
    asyncio.run(w.check(now=1000.0 + 31 * 60))
    assert w.sent[-1][1]["event"] == "online" and w.sent[-1][1]["device_id"] == "a" and w.last_error is None
    n = len(w.sent)
    asyncio.run(w.check(now=1000.0 + 32 * 60))
    assert len(w.sent) == n


def test_alert_settings_are_checked():
    class DB:
        data = {}
        def get_system(self, k, d=None): return self.data.get(k, d)
        def set_system(self, k, v): self.data[k] = v
    db = DB()
    for bad in ({"webhook_url": "ftp://x"}, {"webhook_url": "nothing"}, {"after_minutes": 0},
                {"after_minutes": "x"}, {"muted": "a"}):
        with pytest.raises(ValueError):
            alerts.set_config(db, bad)
    assert alerts.set_config(db, {"webhook_url": " https://h/x ", "muted": ["b", "a", "a"]}) == \
        {"webhook_url": "https://h/x", "after_minutes": 10, "muted": ["a", "b"]}


# --- removing wake words from the devices ------------------------------------------------------------
class WakeMgr:
    def __init__(self):
        self.online, self.phrases, self.actions, self.calls = {"a"}, {"a": {"Hey Lumi": "hey_lumi_7"}}, set(), []

    def is_online(self, i): return i in self.online
    def has_action(self, i, name): return name in self.actions
    def wake_phrases(self, i): return set(self.phrases.get(i, {})) if i in self.online else None
    def wake_id(self, i, p): return self.phrases.get(i, {}).get(p)
    def host_of(self, i): return "10.0.0.9"
    async def refresh_wake(self, i): pass

    async def call_action(self, i, name, data):
        self.calls.append((i, name, data))
        if data["id"] == "stock_alexa":
            raise RuntimeError("that is not a wake word of your own")
        self.phrases[i] = {p: w for p, w in self.phrases[i].items() if w != data["id"]}


def test_the_removal_list_asks_devices_to_remove_a_word(tmp_path, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(0))
    lib = Library(tmp_path)
    lib.mark_removed("hey_lumi", "Hey Lumi")
    assert lib.removals()["hey_lumi"]["phrase"] == "Hey Lumi" and lib.list() == []
    mgr = WakeMgr()
    syncer = Syncer(lib, wakeupload.Offers(), 8790)
    assert asyncio.run(syncer.sync(mgr, "a"))["removed"] == []          # no remove action on this firmware
    mgr.actions = {REMOVE_ACTION}
    r = asyncio.run(syncer.sync(mgr, "a"))
    assert r["removed"] == [{"key": "hey_lumi", "phrase": "Hey Lumi"}] and r["failed"] == []
    assert mgr.calls == [("a", REMOVE_ACTION, {"id": "hey_lumi_7"})] and mgr.phrases["a"] == {}
    assert asyncio.run(syncer.sync(mgr, "a")) == {"installed": [], "removed": [], "failed": []}

    # A built-in word of that phrase is refused by the device; the failure is reported, nothing else.
    lib.mark_removed("alexa", "Alexa")
    mgr.phrases["a"] = {"Alexa": "stock_alexa"}
    r = asyncio.run(syncer.sync(mgr, "a"))
    assert r["removed"] == [] and r["failed"][0]["key"] == "alexa" and r["failed"][0]["remove"]
    assert lib.unmark_removed("alexa") and not lib.unmark_removed("alexa")


def test_adding_a_word_again_takes_it_off_the_removal_list(tmp_path):
    lib = Library(tmp_path)
    lib.mark_removed("hey_toaster", "Hey Toaster")
    lib.add(wakeupload.WakeModel(phrase="Hey Toaster", manifest=b"{}", model=b"M", json_name="x.json",
                                 tflite_name="x.tflite"))
    assert lib.removals() == {} and [w.key for w in lib.list()] == ["hey_toaster"]


async def test_removing_a_library_word_from_the_devices_too(env, monkeypatch):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "a")
    add_device(db, "b")
    lib = app["wake_library"]
    lib.add(wakeupload.WakeModel(phrase="Hey Lumi", manifest=b"{}", model=b"M", json_name="x.json",
                                 tflite_name="x.tflite"))
    wm = WakeMgr()
    wm.actions = {REMOVE_ACTION}
    for name in ("wake_phrases", "wake_id", "call_action", "refresh_wake", "host_of", "has_action"):
        setattr(mgr, name, getattr(wm, name))
    mgr.online = {"a"}
    wm.online = mgr.online
    mgr.online_ids = lambda: sorted(mgr.online)
    real_sleep = asyncio.sleep
    monkeypatch.setattr("techo5ctl.wakelib.asyncio.sleep", lambda s: real_sleep(0))
    r = await c.delete("/api/wakewords/hey_lumi?devices=1")
    assert r.status == 200
    res = await r.json()
    assert res["from_devices"] and res["removed_on"] == ["a"] and res["failed"] == []
    assert res["removals"] == [{**res["removals"][0], "key": "hey_lumi", "still_on": [], "unknown": ["b"]}]
    # b connects later: the hook removes it there too
    mgr.online.add("b")
    wm.phrases["b"] = {"Hey Lumi": "hey_lumi_9"}
    await api._wake_after_connect(app, "b")
    assert wm.phrases["b"] == {}
    assert (await c.delete("/api/wakewords/removals/hey_lumi")).status == 200
    assert (await c.delete("/api/wakewords/removals/hey_lumi")).status == 404
    assert (await (await c.get("/api/wakewords")).json())["removals"] == []


# --- staged firmware rollout ------------------------------------------------------------------------
def test_a_new_build_goes_to_the_pilots_first(tmp_path):
    s = Store(tmp_path)
    s.add("arm-dot", "v1.0.1-custom.1", put(tmp_path, "e1", elf(size=4100)))
    assert s.get("arm-dot").stage == "all"
    s.set_rollout([{"id": "p", "arch": "arm-dot"}], 24)
    assert s.pilot_ids("arm-dot") == {"p"} and s.pilot_ids("arm-brownie") == set()

    s.add("arm-dot", "v1.0.2-custom.1", put(tmp_path, "e2", elf(size=4200)))
    b = s.get("arm-dot")
    assert b.stage == "pilot" and s.previous("arm-dot").version == "v1.0.1-custom.1"
    pilot = json.loads(s.manifest("arm-dot", "http://c", pilot=True))
    other = json.loads(s.manifest("arm-dot", "http://c", pilot=False))
    assert pilot["version"] == "v1.0.2-custom.1" and other["version"] == "v1.0.1-custom.1"
    for doc in (pilot, other):                                # both builds' files are served
        assert s.file_path("arm-dot", doc["binaries"]["arm-dot"]["url"].rsplit("/", 1)[1]).exists()

    # Another build while the pilots have one: the others keep getting what they run.
    s.add("arm-dot", "v1.0.3-custom.1", put(tmp_path, "e3", elf(size=4300)))
    assert s.get("arm-dot").stage == "pilot" and s.previous("arm-dot").version == "v1.0.1-custom.1"
    assert json.loads(s.manifest("arm-dot", "http://c", pilot=False))["version"] == "v1.0.1-custom.1"

    # Released only once every pilot is online and runs it, and the time has passed.
    since = s.get("arm-dot").pilot_since
    dev = [{"id": "p", "version": "v1.0.3-custom.1"}]
    assert s.due_releases(dev, {"p"}, now=since + 23 * 3600) == []
    assert s.due_releases(dev, set(), now=since + 25 * 3600) == []
    assert s.due_releases([{"id": "p", "version": "v1.0.1-custom.1"}], {"p"}, now=since + 25 * 3600) == []
    assert s.due_releases(dev, {"p"}, now=since + 25 * 3600) == ["arm-dot"]
    s.release("arm-dot")
    assert s.get("arm-dot").stage == "all" and s.previous("arm-dot") is None
    assert json.loads(s.manifest("arm-dot", "http://c", pilot=False))["version"] == "v1.0.3-custom.1"
    assert not (tmp_path / "firmware" / "arm-dot" / "previous").exists()

    # Without pilots for an architecture a build goes to everyone at once.
    s.add("arm-brownie", "v1.0.1-custom.1", put(tmp_path, "e4", elf(size=4400)))
    s.add("arm-brownie", "v1.0.2-custom.1", put(tmp_path, "e5", elf(size=4500)))
    assert s.get("arm-brownie").stage == "all"


async def test_rollout_api(env, monkeypatch):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "p", "biscuit")
    add_device(db, "o", "cannoli")
    add_device(db, "x", "unknownboard")
    assert (await c.put("/api/firmware/rollout", json={"pilots": ["x"]})).status == 400
    r = await c.put("/api/firmware/rollout", json={"pilots": ["p"], "release_after_hours": 12})
    assert r.status == 200 and (await r.json()) == {"pilots": [{"id": "p", "arch": "arm-dot"}], "release_after_hours": 12.0}
    store = app["firmware"]
    tmp = store.dir.parent
    store.add("arm-dot", "v1.0.1-custom.1", put(tmp, "e1", elf(size=4100)))
    store.add("arm-dot", "v1.0.2-custom.1", put(tmp, "e2", elf(size=4200)))
    doc = await (await c.get("/api/firmware")).json()
    b = doc["builds"][0]
    assert b["stage"] == "pilot" and b["previous"] == "v1.0.1-custom.1"
    assert [d["pilot"] for d in doc["devices"]["arm-dot"]] == [True]

    monkeypatch.setattr(wakeupload, "resolve_hosts", lambda host: {"127.0.0.1"} if host == db.get_device("p")["host"] else {"10.9.9.9"})
    m = json.loads(await (await c.get("/fetch/firmware/arm-dot/manifest.json")).read())
    assert m["version"] == "v1.0.2-custom.1"                  # the test client asks from 127.0.0.1: the pilot
    monkeypatch.setattr(wakeupload, "resolve_hosts", lambda host: {"10.9.9.9"})
    m = json.loads(await (await c.get("/fetch/firmware/arm-dot/manifest.json")).read())
    assert m["version"] == "v1.0.1-custom.1"

    assert (await c.post("/api/firmware/arm-dot/release")).status == 200
    assert (await c.post("/api/firmware/arm-dot/release")).status == 400
    assert any(a["key"] == "firmware_release" for a in db.list_audit())


async def test_release_due_releases_on_its_own(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "p", "biscuit", version="v1.0.2-custom.1")
    store = app["firmware"]
    tmp = store.dir.parent
    store.set_rollout([{"id": "p", "arch": "arm-dot"}], 1)
    store.add("arm-dot", "v1.0.1-custom.1", put(tmp, "e1", elf(size=4100)))
    store.add("arm-dot", "v1.0.2-custom.1", put(tmp, "e2", elf(size=4200)))
    mgr.online = {"p"}
    mgr.online_ids = lambda: sorted(mgr.online)
    assert await api.release_due(app) == []                   # the hour has not passed
    meta = json.loads((store.dir / "arm-dot" / "build.json").read_text())
    meta["pilot_since"] -= 7200
    (store.dir / "arm-dot" / "build.json").write_text(json.dumps(meta))
    assert await api.release_due(app) == ["arm-dot"] and store.get("arm-dot").stage == "all"
    assert any(a["key"] == "firmware_release" and a["actor"] == "controller" for a in db.list_audit())


async def test_install_and_check_an_update(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "a")
    calls = []

    async def update(i, install):
        calls.append((i, install))
        return i in mgr.online
    mgr.update = update
    mgr.status = lambda i: {"firmware": {"latest": "v2"}}
    assert (await c.post("/api/devices/a/update", json={"install": True})).status == 409
    mgr.online = {"a"}
    assert (await c.post("/api/devices/a/update", json={"install": True})).status == 200
    assert (await c.post("/api/devices/a/update", json={})).status == 200
    assert calls[-2:] == [("a", True), ("a", False)]
    assert [a["key"] for a in db.list_audit()].count("firmware_install") == 1


# --- device logs over the API -----------------------------------------------------------------------
async def test_device_logs_api(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "a")
    mgr.logs = devlogs.DeviceLogs()
    mgr.logs.add("a", LogLevel.LOG_LEVEL_INFO, b"one")
    mgr.logs.add("a", LogLevel.LOG_LEVEL_WARN, b"two")
    doc = await (await c.get("/api/devices/a/logs")).json()
    assert [l["text"] for l in doc["lines"]] == ["one", "two"] and doc["online"] is False and doc["level"] == "info"
    doc2 = await (await c.get(f"/api/devices/a/logs?after={doc['lines'][0]['seq']}")).json()
    assert [l["text"] for l in doc2["lines"]] == ["two"]
    assert (await c.get("/api/devices/a/logs?after=x")).status == 400
    assert (await c.get("/api/devices/nope/logs")).status == 404


# --- settings backups -------------------------------------------------------------------------------
PAGE = """<div class="wrap"><h1>Kitchen</h1><p class="sub">Restore settings</p>
 <fieldset><legend>This file would change</legend><ul><li>The speaker</li><li>Wake &amp; words</li></ul>
 <p class="note">The file is from a different model, biscuit.</p>
 <p>These will need entering again on this device:</p><ul><li>Music Assistant's token</li></ul>
 <p class="note">Settings are replaced.</p></fieldset></div>"""


def test_what_a_restore_would_change_is_read_from_the_device_page():
    p = backups.parse_preview(PAGE)
    assert p["lists"] == [{"title": "This file would change", "items": ["The speaker", "Wake & words"]},
                          {"title": "These will need entering again on this device:", "items": ["Music Assistant's token"]}]
    assert p["notes"] == ["The file is from a different model, biscuit.", "Settings are replaced."]

    class R:
        status, headers = 303, {"Location": "/setup?tab=system&problem=that+file+is+this+device%27s+settings+already"}
    assert backups._problem(R()) == "that file is this device's settings already"
    R.status = 200
    assert backups._problem(R()) is None


def _file(n):
    return json.dumps({"format": "techo5-settings", "version": 1, "model": "cannoli", "software": "v1.0.9",
                       "settings": {"n": n}}).encode()


def test_backups_are_kept_encrypted_equal_ones_confirmed_old_automatic_ones_pruned(tmp_path):
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    add_device(db, "a", friendly_name="Kitchen")
    dev = db.get_device("a")
    with pytest.raises(backups.BackupError):
        backups.store(db, dev, b"not json", "auto", 3)
    first = backups.store(db, dev, _file(1), "manual", 3)
    assert not first["unchanged"] and first["device_name"] == "Kitchen" and first["software"] == "v1.0.9"
    assert b"settings" not in db.q("SELECT data_enc FROM backups")[0][0].encode()    # encrypted at rest
    again = backups.store(db, dev, _file(1), "auto", 3)
    assert again["unchanged"] and again["id"] == first["id"] and again["confirmed_at"] >= first["confirmed_at"]
    for n in range(2, 7):
        backups.store(db, dev, _file(n), "auto", 3)
    rows = backups.list_backups(db, "a")
    assert [r["reason"] for r in rows].count("auto") == 3 and [r["reason"] for r in rows].count("manual") == 1
    assert "data_enc" not in rows[0]
    row, data = backups.get_backup(db, rows[0]["id"])
    assert json.loads(data)["settings"] == {"n": 6}
    assert backups.delete_backup(db, rows[0]["id"]) and not backups.delete_backup(db, rows[0]["id"])
    db.rename_device_id("a", "b")
    assert len(backups.list_backups(db, "b")) == 3


def test_which_devices_are_due_for_a_backup(tmp_path):
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    for d in ("a", "b", "c"):
        add_device(db, d)

    class M:
        def online_ids(self): return ["a", "b", "c"]
        def is_online(self, i): return True
        def actions(self, i): return [{"key": "setup_let_in"}] if i != "c" else []
    b = backups.Backups(db, M())
    backups.store(db, db.get_device("a"), _file(1), "auto", 14)
    assert b.due() == ["b"]                                    # a is fresh, c cannot let the controller in
    assert b.due(now=time.time() + 25 * 3600) == ["a", "b"]
    b.errors["b"] = {"at": time.time(), "error": "busy"}
    assert b.due() == []                                      # a failed try waits an hour
    backups.set_config(db, {"auto": False})
    assert b.due(now=time.time() + 99 * 3600) == []
    with pytest.raises(ValueError):
        backups.set_config(db, {"keep": 0})


class FakeBackups:
    def __init__(self, db):
        self.db, self.errors, self.restored = db, {}, []

    def can(self, i): return True
    async def stop(self): pass

    async def take(self, i, reason):
        return backups.store(self.db, self.db.get_device(i), _file(1), reason, 14)

    async def restore(self, i, data, apply):
        self.restored.append((i, json.loads(data)["settings"], apply))
        if i == "busy":
            raise backups.BackupError("another browser is asking to be let in")
        return {"lists": [{"title": "This file would change", "items": ["The speaker"]}], "notes": [],
                **({"applied": True} if apply else {})}


async def test_backups_api(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "a", friendly_name="Kitchen")
    add_device(db, "new")
    add_device(db, "busy")
    app["backups"] = fb = FakeBackups(db)
    r = await c.post("/api/devices/a/backups")
    assert r.status == 200
    row = await r.json()
    listed = await (await c.get("/api/devices/a/backups")).json()
    assert [b["id"] for b in listed["backups"]] == [row["id"]] and listed["can"] and listed["config"]["auto"]
    assert [b["device_id"] for b in (await (await c.get("/api/backups")).json())["backups"]] == ["a"]

    f = await c.get(f"/api/backups/{row['id']}/file")
    assert f.status == 200 and "Kitchen" in f.headers["Content-Disposition"]
    assert json.loads(await f.read())["settings"] == {"n": 1}

    # Onto another device (a replacement): looked at first, then applied.
    r = await c.post("/api/devices/new/restore", json={"backup_id": row["id"]})
    assert r.status == 200 and "applied" not in await r.json()
    r = await c.post("/api/devices/new/restore", json={"backup_id": row["id"], "apply": True})
    assert (await r.json())["applied"] and fb.restored[-1] == ("new", {"n": 1}, True)
    assert (await c.post("/api/devices/busy/restore", json={"backup_id": row["id"]})).status == 409
    assert (await c.post("/api/devices/new/restore", json={"backup_id": 999999})).status == 404
    assert (await c.post("/api/devices/new/restore", json={"backup_id": "x"})).status == 400
    keys = [a["key"] for a in db.list_audit()]
    assert keys.count("restore") == 1 and "backup" in keys and "backup_download" in keys

    assert (await c.put("/api/backups/config", json={"every_hours": 0})).status == 400
    assert (await (await c.put("/api/backups/config", json={"auto": False})).json())["auto"] is False
    assert (await c.delete(f"/api/backups/{row['id']}")).status == 200
    assert (await c.delete(f"/api/backups/{row['id']}")).status == 404


async def test_alerts_api(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "a", last_seen=1.0)
    doc = await (await c.get("/api/alerts")).json()
    assert doc["config"]["webhook_url"] == "" and [o["id"] for o in doc["offline"]] == ["a"]
    assert (await c.post("/api/alerts/test")).status == 400              # no webhook yet
    assert (await c.put("/api/alerts", json={"webhook_url": "javascript:x"})).status == 400
    r = await c.put("/api/alerts", json={"webhook_url": "http://ha/api/webhook/t", "after_minutes": 5, "muted": ["a"]})
    assert r.status == 200 and (await r.json())["muted"] == ["a"]
    sent = []

    async def send(url, body): sent.append(body)
    app["alerts"].send = send
    assert (await c.post("/api/alerts/test")).status == 200 and sent[0]["event"] == "test"


async def test_export_and_restore_over_a_setup_page(aiohttp_server):
    """The setup page's own paths, as echod answers them: let in, the file (larger than one chunk), the
    restore looked at, refused, and applied."""
    from aiohttp import web
    big = json.dumps({"format": "techo5-settings", "version": 1, "model": "Echo Dot (biscuit)", "software": "v1.0.9",
                      "settings": {"pad": "x" * 300000}}).encode()
    seen = []

    async def wait(request):
        r = web.Response(text="asking")
        r.set_cookie("techo5_setup", "tok")
        return r

    async def state(request): return web.json_response({"in": True})

    async def settings(request):
        assert request.cookies.get("techo5_setup") == "tok"
        return web.Response(body=big, content_type="application/json")

    async def restore(request):
        form = await request.post()
        assert form["token"] == "tok"
        if form.get("apply") == "yes":
            seen.append("applied")
            return web.Response(text='<div class="banner ok">Restored</div>', content_type="text/html")
        data = form["file"].file.read()
        if data == b"same":
            raise web.HTTPSeeOther("/setup?tab=system&problem=that+file+is+this+device%27s+settings+already")
        seen.append("looked")
        return web.Response(text=PAGE, content_type="text/html")
    app = web.Application()
    app.router.add_post("/setup/wait", wait)
    app.router.add_get("/setup/state", state)
    app.router.add_get("/setup/settings.json", settings)
    app.router.add_post("/setup/restore", restore)
    server = await aiohttp_server(app)

    class M:
        def reported(self, i): return {"setup_page": True}
        async def press(self, i, k): return k == "setup_let_in"
    got = await backups.export(M(), "a", "127.0.0.1", server.port)
    assert got == big
    p = await backups.restore(M(), "a", "127.0.0.1", b"{}", apply=False, port=server.port)
    assert p["lists"][0]["items"] == ["The speaker", "Wake & words"] and seen == ["looked"]
    p = await backups.restore(M(), "a", "127.0.0.1", b"{}", apply=True, port=server.port)
    assert p["applied"] and seen == ["looked", "looked", "applied"]
    with pytest.raises(backups.BackupError, match="already"):
        await backups.restore(M(), "a", "127.0.0.1", b"same", apply=False, port=server.port)
