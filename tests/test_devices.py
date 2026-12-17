import pytest
import json
import types

from aioesphomeapi import (
    ButtonInfo, EntityCategory, NumberInfo, NumberMode, NumberState, SelectInfo, SensorInfo,
    SwitchInfo, SwitchState, TextInfo,
)

from techo5ctl import devices, discovery, ha_import
from tests.helpers_core import new_db


def ents():
    return [
        SwitchInfo(object_id="wake_word", key=1, name="Wake word", icon="mdi:a"),
        NumberInfo(object_id="speaker_volume", key=2, name="Volume", min_value=0, max_value=100, step=1,
                   unit_of_measurement="%", mode=NumberMode.SLIDER, entity_category=EntityCategory.CONFIG),
        SelectInfo(object_id="lang", key=3, name="Lang", options=["en", "de"]),
        TextInfo(object_id="note", key=4, name="Note", max_length=20),
        ButtonInfo(object_id="restart", key=5, name="Restart"),
        SensorInfo(object_id="temp", key=6, name="Temp"),
    ]


def test_map_entities():
    settings, keymap, actions = devices.map_entities(ents())
    by = {s["key"]: s for s in settings}
    assert set(by) == {"wake_word", "speaker_volume", "lang", "note"}
    v = by["speaker_volume"]
    assert (v["kind"], v["min"], v["max"], v["step"], v["unit"], v["mode"], v["entity_category"]) == \
        ("number", 0, 100, 1, "%", "slider", "config")
    assert by["lang"]["options"] == ["en", "de"] and by["note"]["max_length"] == 20
    assert keymap["lang"][:2] == (3, "select") and actions == {"restart": (5, "Restart", 0)}
    json.dumps(settings)


def test_model_and_ids():
    info = types.SimpleNamespace(model="Echo Dot 5 (cannoli)", project_name="TECHO5.Echo Dot 5 (cannoli)")
    assert devices.model_codename(info) == "cannoli"
    assert devices.mac_to_id("AA:BB:cc:00:11:22") == "aabbcc001122"


class FakeClient:
    def __init__(self): self.calls = []
    def switch_command(self, k, v, device_id=0): self.calls.append(("switch", k, v))
    def number_command(self, k, v, device_id=0): self.calls.append(("number", k, v))
    def select_command(self, k, v, device_id=0): self.calls.append(("select", k, v))
    def text_command(self, k, v, device_id=0): self.calls.append(("text", k, v))
    def button_command(self, k, device_id=0): self.calls.append(("button", k))


def make(tmp_path):
    db = new_db()
    db.upsert_device("host:1.2.3.4", host="1.2.3.4", pending=0)
    events = []
    mgr = devices.DeviceManager(db, on_event=events.append, decrypt=lambda s: s, encrypt=lambda s: s)
    link = devices.DeviceLink(mgr, "host:1.2.3.4", "1.2.3.4", 6053, "psk")
    _, link.keymap, link.actions = devices.map_entities(ents())
    link.by_entity = {(d, k): (key, kind) for key, (k, kind, d) in link.keymap.items()}
    link.client, link.online = FakeClient(), True
    mgr.links[link.id] = link
    return db, mgr, link, events


@pytest.mark.asyncio
async def test_commands_and_states(tmp_path):
    db, mgr, link, events = make(tmp_path)
    assert await mgr.set_value(link.id, "speaker_volume", 40)
    assert await mgr.set_value(link.id, "wake_word", True)
    assert await mgr.set_value(link.id, "lang", "de")
    assert await mgr.set_value(link.id, "note", "x")
    assert await mgr.press(link.id, "restart")
    assert not await mgr.set_value(link.id, "nope", 1) and not await mgr.press(link.id, "nope")
    assert [c[0] for c in link.client.calls] == ["number", "switch", "select", "text", "button"]
    assert mgr.recently_written(link.id, "speaker_volume", 5)
    link._on_state(NumberState(key=2, state=40.0))
    link._on_state(NumberState(key=2, state=40.0))          # unchanged: no second event
    link._on_state(SwitchState(key=1, state=True))
    link._on_state(SwitchState(key=1, state=False, missing_state=True))
    link._on_state(SwitchState(key=99, state=True))
    st = [e for e in events if e["type"] == "state"]
    assert [(e["key"], e["value"]) for e in st] == [("speaker_volume", 40.0), ("wake_word", True)]
    assert mgr.reported(link.id) == {"speaker_volume": 40.0, "wake_word": True}


def test_rename_on_first_connect(tmp_path):
    db, mgr, link, events = make(tmp_path)
    db.set_scope_value("device", link.id, "lang", "en", "t")
    info = types.SimpleNamespace(mac_address="AA:BB:CC:00:11:22", name="echo-1", friendly_name="Kitchen",
                                 project_version="v1.6.21", model="x (cannoli)")
    mgr.apply_info(link, info, "cannoli")
    assert link.id == "aabbcc001122" and "aabbcc001122" in mgr.links and "host:1.2.3.4" not in mgr.links
    d = db.get_device("aabbcc001122")
    assert (d["model"], d["version"], d["friendly_name"]) == ("cannoli", "v1.6.21", "Kitchen")
    assert db.scope_values("device", "aabbcc001122") == {"lang": "en"}
    snap = mgr.snapshot()[0]
    assert snap["online"] and snap["name"] == "Kitchen"


@pytest.mark.asyncio
async def test_discovery_filter_and_upsert(tmp_path):
    db = new_db()
    seen = []
    d = discovery.Discovery(db, on_event=seen.append)
    txt = {b"platform": b"echolocal", b"mac": b"aabbcc001122", b"board": b"Cannoli", b"friendly_name": b"Kitchen"}
    assert discovery.parse_service({b"platform": b"esp32", b"mac": b"aabbcc001122"}, ["1.1.1.1"], 6053) is None
    await d.handle(txt, ["10.0.0.5"], 6053)
    row = db.get_device("aabbcc001122")
    assert row["host"] == "10.0.0.5" and row["pending"] == 1 and row["model"] == "cannoli"
    db.upsert_device("aabbcc001122", pending=0, psk_enc="x")
    await d.handle(txt, ["10.0.0.9"], 6053)
    row = db.get_device("aabbcc001122")
    assert row["host"] == "10.0.0.9" and row["pending"] == 0 and row["psk_enc"] == "x"


def test_ha_import(tmp_path):
    (tmp_path / "core.config_entries").write_text(json.dumps({"data": {"entries": [
        {"domain": "esphome", "title": "Kitchen", "unique_id": "AA:BB:CC:00:11:22",
         "data": {"host": "h.local", "port": 6053, "noise_psk": "KEY"}},
        {"domain": "esphome", "title": "NoKey", "data": {"host": "x"}},
        {"domain": "other", "data": {"noise_psk": "z", "host": "y"}},
    ]}}))
    entries = ha_import.read_entries(tmp_path)
    assert len(entries) == 1 and entries[0]["mac"] == "aabbcc001122"
    m = ha_import.match(entries, [{"id": "aabbcc001122", "mac": "aabbcc001122", "host": "1.1.1.1"}])
    assert m[0]["device_id"] == "aabbcc001122"
    m = ha_import.match(entries, [{"id": "host:h.local", "mac": None, "host": "h.local"}])
    assert m[0]["device_id"] == "host:h.local"
    assert ha_import.read_entries(tmp_path / "missing") == []


@pytest.mark.asyncio
async def test_other_value_right_after_our_write_is_not_our_echo(tmp_path):
    # e2e found this: HA changing a key within 5 s of our own write was swallowed as our echo,
    # so drift was never flagged. Only the value we wrote counts as the echo.
    db, mgr, link, _ = make(tmp_path)
    assert await mgr.set_value(link.id, "speaker_volume", 40)
    assert mgr.recently_written(link.id, "speaker_volume", 5, 40.0)
    assert not mgr.recently_written(link.id, "speaker_volume", 5, 27.0)
    assert not mgr.recently_written(link.id, "speaker_volume", 0, 40.0)   # window over


@pytest.mark.asyncio
async def test_manual_devices_on_one_host_stay_apart(tmp_path):
    db = new_db()
    mgr = devices.DeviceManager(db, on_event=lambda e: None, decrypt=lambda s: s, encrypt=lambda s: s)
    async def no_link(dev): pass
    mgr._start_link = no_link
    a = await mgr.add("10.0.0.5", 6053, "psk")
    b = await mgr.add("10.0.0.5", 6054, "psk")
    assert a != b and len(db.list_devices()) == 2


class FakeVoiceClient(FakeClient):
    """Answers the voice assistant configuration like a TECHO5 dot (two slots)."""
    def __init__(self, active):
        super().__init__()
        from aioesphomeapi.model import VoiceAssistantConfigurationResponse, VoiceAssistantWakeWord
        self.words = [VoiceAssistantWakeWord(id=i, wake_word=p, trained_languages=["en"]) for i, p in
                      (("alexa", "Alexa"), ("okay_nabu", "Okay Nabu"), ("hey_jarvis", "Hey Jarvis"))]
        self.active, self.sets = list(active), []
        self._resp = VoiceAssistantConfigurationResponse

    async def get_voice_assistant_configuration(self, timeout):
        return self._resp(available_wake_words=self.words, active_wake_words=list(self.active),
                          max_active_wake_words=2)

    async def set_voice_assistant_configuration(self, ids):
        self.sets.append(list(ids))
        self.active = list(ids)


@pytest.mark.asyncio
async def test_wake_words_from_voice_configuration(tmp_path):
    from aioesphomeapi.model import VoiceAssistantFeature
    db, mgr, link, events = make(tmp_path)
    link.client = FakeVoiceClient(["alexa"])
    info = types.SimpleNamespace(voice_assistant_feature_flags=VoiceAssistantFeature.VOICE_ASSISTANT)
    settings = await link._read_wake_config(info)
    by = {s["key"]: s for s in settings}
    assert by["wake_word_1"]["options"] == ["Alexa", "Okay Nabu", "Hey Jarvis"] and by["wake_word_1"]["kind"] == "select"
    assert by["wake_word_2"]["options"][0] == "None"
    assert mgr.reported(link.id) == {"wake_word_1": "Alexa", "wake_word_2": "None"}
    assert mgr.has_key(link.id, "wake_word_1") and mgr.has_key(link.id, "wake_word_2")

    assert await mgr.set_value(link.id, "wake_word_1", "Okay Nabu")
    assert link.client.sets[-1] == ["okay_nabu"]
    assert await mgr.set_value(link.id, "wake_word_2", "Hey Jarvis")
    assert link.client.sets[-1] == ["okay_nabu", "hey_jarvis"]
    assert mgr.recently_written(link.id, "wake_word_2", 5, "Hey Jarvis")
    assert not await mgr.set_value(link.id, "wake_word_1", "None")        # slot 1 always has a word
    assert not await mgr.set_value(link.id, "wake_word_2", "Klingon")
    assert await mgr.set_value(link.id, "wake_word_2", "None")
    assert link.client.sets[-1] == ["okay_nabu"]

    link.client.active = ["hey_jarvis"]                                    # changed in Home Assistant
    await link._refresh_wake()
    st = [e for e in events if e["type"] == "state" and e["key"] == "wake_word_1"]
    assert st[-1]["value"] == "Hey Jarvis" and mgr.reported(link.id)["wake_word_1"] == "Hey Jarvis"


@pytest.mark.asyncio
async def test_no_wake_words_without_voice_assistant(tmp_path):
    db, mgr, link, _ = make(tmp_path)
    link.client = FakeVoiceClient(["alexa"])
    assert await link._read_wake_config(types.SimpleNamespace(voice_assistant_feature_flags=0)) == []
    assert not mgr.has_key(link.id, "wake_word_1")
