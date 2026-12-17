import asyncio
import sys
import types

import pytest

import techo5ctl
from techo5ctl import reconcile
from tests.helpers_core import new_db


class FakeMgr:
    def __init__(self, reported, keys=None, online=True):
        self._reported = dict(reported)
        self.keys = set(keys if keys is not None else reported)
        self.online = online
        self.writes = []
        self.events = []
        self._drift = {}
        self.reconciled = True
        self.recent = set()
        self.fail = set()

    def reported(self, d): return dict(self._reported)
    def has_key(self, d, k): return k in self.keys
    def is_online(self, d): return self.online
    def online_ids(self): return ["aa"]
    def is_reconciled(self, d): return self.reconciled
    def mark_reconciled(self, d): self.reconciled = True
    def recently_written(self, d, k, w, v=None): return k in self.recent
    def drift(self, d): return self._drift
    def set_drift(self, d, k, i): self._drift[k] = i
    def clear_drift(self, d, k): self._drift.pop(k, None)
    def emit(self, e): self.events.append(e)

    async def set_value(self, d, k, v):
        if k in self.fail:
            return False
        self.writes.append((k, v))
        self._reported[k] = v
        return True


@pytest.fixture
def env(monkeypatch, tmp_path):
    db = new_db()
    db.upsert_device("aa", host="1.2.3.4", model="cannoli", pending=0)
    desired = {}
    scopes = types.ModuleType("techo5ctl.scopes")
    scopes.resolve = lambda db_, dev: {k: (v, "fleet") for k, v in desired.items()}
    catalog = types.ModuleType("techo5ctl.catalog")

    def validate(meta, value):
        if meta["kind"] == "number" and not meta["min"] <= value <= meta["max"]:
            return False, "out of range"
        if meta["kind"] == "select" and value not in meta["options"]:
            return False, "bad option"
        return True, ""
    catalog.validate = validate
    for n, m in (("scopes", scopes), ("catalog", catalog)):
        monkeypatch.setitem(sys.modules, f"techo5ctl.{n}", m)
        monkeypatch.setattr(techo5ctl, n, m, raising=False)
    db.put_catalog("cannoli", "vol", {"kind": "number", "min": 0, "max": 100, "step": 1})
    db.put_catalog("cannoli", "wake", {"kind": "select", "options": ["a", "b"]})
    db.put_catalog("cannoli", "led", {"kind": "switch"})
    return db, desired


def run(c): return asyncio.run(c)


def test_writes_only_differences(env):
    db, desired = env
    desired.update(vol=50, led=True, wake="a")
    m = FakeMgr({"vol": 50.0000001, "led": False, "wake": "b"})
    r = run(reconcile.reconcile_device(m, db, "aa"))
    assert sorted(m.writes) == [("led", True), ("wake", "a")]
    assert {w["key"] for w in r["written"]} == {"led", "wake"}


def test_skips_missing_and_invalid(env):
    db, desired = env
    desired.update(vol=500, wake="zzz", led=True, ghost=1)
    m = FakeMgr({"vol": 1, "wake": "a"}, keys={"vol", "wake", "ghost"})
    r = run(reconcile.reconcile_device(m, db, "aa"))
    reasons = {s["key"]: s["reason"] for s in r["skipped"]}
    assert "invalid" in reasons["vol"] and "invalid" in reasons["wake"]
    assert "does not have" in reasons["led"] and "catalog" in reasons["ghost"]
    assert m.writes == []


def test_failed_write_and_offline(env):
    db, desired = env
    desired.update(led=True)
    m = FakeMgr({"led": False}); m.fail.add("led")
    assert run(reconcile.reconcile_device(m, db, "aa"))["failed"] == [{"key": "led", "value": True}]
    m.online = False
    assert run(reconcile.reconcile_device(m, db, "aa")) == {"written": [], "skipped": [], "failed": []}


def test_reconcile_all(env):
    db, desired = env
    desired.update(led=True)
    m = FakeMgr({"led": False})
    out = run(reconcile.reconcile_all(m, db))
    assert out["aa"]["written"] and m.writes == [("led", True)]


def test_drift_report(env):
    db, desired = env
    desired.update(led=True)
    m = FakeMgr({"led": True})

    async def go():
        reconcile.handle_state(m, db, "aa", "led", False)
    run(go())
    assert m.drift("aa")["led"]["desired"] is True
    assert m.events[-1]["type"] == "drift" and m.events[-1]["active"]
    assert m.writes == []
    async def back():
        reconcile.handle_state(m, db, "aa", "led", True)
    run(back())
    assert m.drift("aa") == {} and m.events[-1]["active"] is False


def test_drift_ignores_own_write_unmanaged_and_unreconciled(env):
    db, desired = env
    desired.update(led=True)
    m = FakeMgr({"led": True})
    m.recent.add("led")
    async def go():
        reconcile.handle_state(m, db, "aa", "led", False)
        m.recent.clear()
        reconcile.handle_state(m, db, "aa", "vol", 3)       # unmanaged
        m.reconciled = False
        reconcile.handle_state(m, db, "aa", "led", False)   # before first reconcile
    run(go())
    assert m.drift("aa") == {} and m.events == []


def test_drift_enforce_after_debounce(env, monkeypatch):
    db, desired = env
    monkeypatch.setattr(reconcile, "ENFORCE_DEBOUNCE", 0.05)
    db.set_system("drift_policy", "enforce")
    desired.update(led=True)
    m = FakeMgr({"led": True})

    async def go():
        m._reported["led"] = False
        reconcile.handle_state(m, db, "aa", "led", False)
        assert m.writes == []
        await asyncio.sleep(0.2)
    run(go())
    assert m.writes == [("led", True)] and m.drift("aa") == {}
    assert db.list_audit()[0]["key"] == "led"
