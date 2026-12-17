import pytest

from techo5ctl import catalog, sections
from tests.helpers_core import new_db

NUM = {"kind": "number", "min": 0, "max": 100, "step": 5}


@pytest.mark.parametrize("meta,value,ok", [
    ({"kind": "switch"}, True, True), ({"kind": "switch"}, 1, False), ({"kind": "switch"}, "on", False),
    (NUM, 50, True), (NUM, 50.0, True), (NUM, 0, True), (NUM, 100, True), (NUM, 101, False), (NUM, -5, False),
    (NUM, 52, False), (NUM, True, False), (NUM, "5", False), (NUM, float("nan"), False),
    ({"kind": "number", "min": 0.1, "max": 1.0, "step": 0.1}, 0.3, True),
    ({"kind": "number", "min": 0.1, "max": 1.0, "step": 0.1}, 0.35, False),
    ({"kind": "number", "min": 0, "max": 1, "step": 0.01}, 0.07, True),
    ({"kind": "number", "min": 10, "max": 20, "step": 3}, 13, True),   # grid starts at min
    ({"kind": "number", "min": 10, "max": 20, "step": 3}, 12, False),
    ({"kind": "number"}, 12345.5, True),
    ({"kind": "select", "options": ["a", "b"]}, "a", True), ({"kind": "select", "options": ["a"]}, "c", False),
    ({"kind": "select", "options": ["a"]}, 1, False),
    ({"kind": "text", "max_length": 3}, "abc", True), ({"kind": "text", "max_length": 3}, "abcd", False),
    ({"kind": "text", "max_length": 0}, "anything", True), ({"kind": "text"}, 5, False),
    ({"kind": "button"}, True, False), ({"kind": "light"}, True, False),
])
def test_validate(meta, value, ok):
    assert catalog.validate(meta, value)[0] is ok


def test_upsert_and_api(tmp_path):
    db = new_db()
    ents = [{"key": "speaker_volume", "kind": "number", "min": 0, "max": 1, "step": 0.1},
            {"key": "ssh", "kind": "switch"}, {"key": "restart", "kind": "button"},
            {"key": "zzz_unknown", "kind": "switch"}]
    catalog.upsert_from_entities(db, "cannoli", ents)
    catalog.upsert_from_entities(db, "biscuit", ents[:1])
    rows = {r["key"]: r for r in catalog.catalog_for_api(db)}
    assert set(rows) == {"speaker_volume", "ssh", "zzz_unknown"}     # button is an action, not a setting
    assert rows["speaker_volume"]["section"] == "Speaker" and rows["speaker_volume"]["models"] == ["biscuit", "cannoli"]
    assert rows["ssh"]["protected"] and not rows["speaker_volume"]["protected"]
    assert rows["zzz_unknown"]["section"] == "Other"
    assert [r["key"] for r in catalog.catalog_for_api(db, "biscuit")] == ["speaker_volume"]


@pytest.mark.parametrize("key,section", [
    ("speaker_volume", "Speaker"), ("wake_word", "Wake word"), ("wake_threshold_1", "Wake word"),
    ("mic_mute", "Microphone"), ("microphone_gain", "Microphone"), ("ring_brightness", "Ring light"),
    ("bluetooth_pairing", "Bluetooth"), ("alarm_volume", "Alarms & timers"), ("screen_brightness", "Screen"),
    ("slideshow_interval", "Slideshow"), ("calendar_days", "Calendar"), ("wifi_quiet_hours", "Network"),
    ("update_channel", "Updates"), ("cpu_temperature", "Diagnostics"), ("nonsense", "Other"),
    ("speakerphone", "Other"),  # prefix must end at an underscore boundary
])
def test_sections(key, section):
    assert sections.section_for(key) == section


def test_protected():
    for k in ("mic_mute", "ssh", "setup_page", "remote_api", "settings_lock", "update_channel", "baby_monitor"):
        assert sections.is_protected(k)
    for k in ("speaker_volume", "wake_threshold_1", "screen_brightness", "update_automatically"):
        assert not sections.is_protected(k)
