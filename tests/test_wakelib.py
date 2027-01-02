import asyncio

import pytest

from techo5ctl import wakelib, wakeupload
from techo5ctl.wakelib import Library, Syncer, key_of
from techo5ctl.wakeupload import Offers, UploadError, WakeModel


def wm(phrase="Hey Toaster", model=b"MODEL"):
    return WakeModel(phrase, ('{"wake_word": "%s"}' % phrase).encode(), model, "x.json", "x.tflite")


def test_key_of():
    assert key_of("Hey Toaster") == "hey_toaster"
    assert key_of("echo-german") == "echo_german"
    assert key_of("Hallo Küche!") == "hallo_kuche"
    assert key_of("!!!") == ""


def test_library_keeps_replaces_and_removes(tmp_path):
    lib = Library(tmp_path)
    assert lib.list() == []
    w = lib.add(wm())
    assert (w.key, w.phrase, w.size) == ("hey_toaster", "Hey Toaster", 5)
    assert lib.get("hey_toaster").model == b"MODEL"
    lib.add(wm(model=b"NEWER"))                      # the same phrase replaces it
    assert [x.key for x in lib.list()] == ["hey_toaster"] and lib.get("hey_toaster").model == b"NEWER"
    lib.add(wm("echo-german"))
    assert [x.phrase for x in lib.list()] == ["Hey Toaster", "echo-german"]
    assert lib.remove("hey_toaster") and not lib.remove("hey_toaster")
    assert lib.get("hey_toaster") is None
    with pytest.raises(ValueError):
        lib.remove("../etc")
    with pytest.raises(UploadError):
        lib.add(wm("!!!"))


def test_library_holds_as_many_words_as_a_device(tmp_path):
    lib = Library(tmp_path)
    for n in range(wakelib.MAX_WORDS):
        lib.add(wm(f"word {n}"))
    with pytest.raises(UploadError, match="remove one first"):
        lib.add(wm("one more"))
    lib.add(wm("word 0", model=b"X"))                # replacing one is still fine


class FakeMgr:
    def __init__(self):
        self.online, self.phrases, self.actions, self.installed, self.refreshed = set(), {}, set(), [], []

    def is_online(self, i): return i in self.online
    def has_action(self, i, name): return i in self.actions and name == wakeupload.INSTALL_ACTION
    def wake_phrases(self, i): return self.phrases.get(i) if i in self.online else None
    def host_of(self, i): return f"{i}.local"

    async def refresh_wake(self, i): self.refreshed.append(i)


@pytest.fixture
def syncer(tmp_path, monkeypatch):
    monkeypatch.setattr(wakeupload, "resolve_hosts", lambda host: {"10.0.0.9"})
    monkeypatch.setattr(wakeupload, "base_url_for", lambda host, port: "http://ctl:8790")
    real_sleep = asyncio.sleep
    monkeypatch.setattr(wakelib.asyncio, "sleep", lambda s: real_sleep(0))
    lib = Library(tmp_path)
    return Syncer(lib, Offers(), 8790)


def test_sync_installs_only_what_a_device_lacks(syncer, monkeypatch):
    mgr = FakeMgr()
    syncer.library.add(wm("Hey Toaster"))
    syncer.library.add(wm("echo-german"))
    mgr.online, mgr.actions = {"a"}, {"a"}
    mgr.phrases = {"a": {"Okay Nabu", "Hey Toaster"}}
    seen = []

    async def install(m, did, base, token):
        o = syncer.offers.get(token, "10.0.0.9")        # offered to the device's address only
        assert o is not None and syncer.offers.get(token, "10.0.0.1") is None
        seen.append((did, o.phrase, base))
        return f"{o.phrase} ({key_of(o.phrase)})"
    monkeypatch.setattr(wakeupload, "install", install)
    r = asyncio.run(syncer.sync(mgr, "a"))
    assert seen == [("a", "echo-german", "http://ctl:8790")]
    assert r == {"installed": [{"key": "echo_german", "answer": "echo-german (echo_german)"}], "removed": [], "failed": []}
    assert mgr.refreshed == ["a"] and syncer.offers._by == {}      # tokens dropped afterwards


def test_sync_leaves_out_offline_devices_and_ones_without_the_action(syncer, monkeypatch):
    mgr = FakeMgr()
    syncer.library.add(wm())
    mgr.phrases = {"a": set(), "b": set()}
    mgr.online, mgr.actions = {"b"}, {"a"}
    monkeypatch.setattr(wakeupload, "install", lambda *a: pytest.fail("nothing to install"))
    assert asyncio.run(syncer.sync(mgr, "a")) == {"installed": [], "removed": [], "failed": []}   # offline
    assert asyncio.run(syncer.sync(mgr, "b")) == {"installed": [], "removed": [], "failed": []}   # no install action
    mgr.online.add("a")
    mgr.phrases["a"] = None                                                         # no voice configuration
    assert asyncio.run(syncer.sync(mgr, "a")) == {"installed": [], "removed": [], "failed": []}


def test_sync_reports_a_device_that_refuses(syncer, monkeypatch):
    mgr = FakeMgr()
    syncer.library.add(wm())
    mgr.online, mgr.actions, mgr.phrases = {"a"}, {"a"}, {"a": set()}

    async def install(m, did, base, token):
        raise UploadError("no room")
    monkeypatch.setattr(wakeupload, "install", install)
    r = asyncio.run(syncer.sync(mgr, "a"))
    assert r == {"installed": [], "removed": [], "failed": [{"key": "hey_toaster", "error": "no room"}]}
    assert mgr.refreshed == [] and syncer.offers._by == {}
