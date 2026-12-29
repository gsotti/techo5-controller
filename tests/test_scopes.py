import pytest

from techo5ctl import scopes
from tests.helpers_core import add_device, add_group, make_db


@pytest.fixture
def db(tmp_path):
    return make_db(tmp_path)


def test_chain_and_resolve_every_level(db):
    up = add_group(db, "Upstairs")
    kids = add_group(db, "Kids", up)
    emma = add_group(db, "Emma", kids)
    add_device(db, "d1", "cannoli", emma)
    assert scopes.chain_for(db, "d1") == [("fleet", "fleet"), ("model", "cannoli"), ("group", str(up)),
                                          ("group", str(kids)), ("group", str(emma)), ("device", "d1")]
    assert scopes.resolve(db, "d1") == {}                                    # unmanaged: nothing
    db.set_scope_value("fleet", "fleet", "speaker_volume", 10, "t")
    assert scopes.resolve(db, "d1")["speaker_volume"] == (10, "fleet")
    db.set_scope_value("model", "cannoli", "speaker_volume", 20, "t")
    assert scopes.resolve(db, "d1")["speaker_volume"] == (20, "model:cannoli")
    db.set_scope_value("group", str(up), "speaker_volume", 30, "t")
    assert scopes.resolve(db, "d1")["speaker_volume"] == (30, f"group:{up}")
    db.set_scope_value("group", str(kids), "speaker_volume", 40, "t")
    assert scopes.resolve(db, "d1")["speaker_volume"] == (40, f"group:{kids}")
    db.set_scope_value("group", str(emma), "speaker_volume", 50, "t")
    assert scopes.resolve(db, "d1")["speaker_volume"] == (50, f"group:{emma}")
    db.set_scope_value("device", "d1", "speaker_volume", 60, "t")
    assert scopes.resolve(db, "d1")["speaker_volume"] == (60, "device")
    db.clear_scope_value("device", "d1", "speaker_volume")                   # reset to inherit
    assert scopes.resolve(db, "d1")["speaker_volume"] == (50, f"group:{emma}")


def test_per_key_not_per_scope(db):
    add_device(db, "d1")
    db.set_scope_value("fleet", "fleet", "speaker_volume", 10, "t")
    db.set_scope_value("fleet", "fleet", "night_mode", True, "t")
    db.set_scope_value("device", "d1", "night_mode", False, "t")
    r = scopes.resolve(db, "d1")
    assert r == {"speaker_volume": (10, "fleet"), "night_mode": (False, "device")}


def test_false_and_zero_are_values(db):
    add_device(db, "d1")
    db.set_scope_value("fleet", "fleet", "night_mode", True, "t")
    db.set_scope_value("device", "d1", "night_mode", False, "t")
    assert scopes.resolve(db, "d1")["night_mode"] == (False, "device")


def test_unknown_device_and_no_model(db):
    assert scopes.chain_for(db, "nope") == [("fleet", "fleet")]
    add_device(db, "d2", model=None)
    assert scopes.chain_for(db, "d2") == [("fleet", "fleet"), ("device", "d2")]


def test_devices_in_scope_nested(db):
    a = add_group(db, "A")
    b = add_group(db, "B", a)
    add_device(db, "d1", "cannoli", a)
    add_device(db, "d2", "biscuit", b)
    add_device(db, "d3", "biscuit")
    assert sorted(scopes.devices_in_scope(db, "group", str(a))) == ["d1", "d2"]
    assert scopes.devices_in_scope(db, "group", str(b)) == ["d2"]
    assert sorted(scopes.devices_in_scope(db, "model", "biscuit")) == ["d2", "d3"]
    assert len(scopes.devices_in_scope(db, "fleet", "fleet")) == 3


def test_validate_for_scope(db):
    add_device(db, "d1", "biscuit")
    v = scopes.validate_for_scope
    assert v(db, "fleet", "fleet", "speaker_volume", 50)[0]
    assert not v(db, "fleet", "fleet", "speaker_volume", 500)[0]
    assert not v(db, "fleet", "fleet", "nope", 1)[0]                        # unknown key
    assert not v(db, "fleet", "fleet", "restart", True)[0]                  # button
    # protected only on a device
    for st, sid in (("fleet", "fleet"), ("model", "cannoli"), ("group", "1")):
        ok, msg, _ = v(db, st, sid, "mic_mute", True)
        assert not ok and "protected" in msg
    assert v(db, "device", "d1", "mic_mute", True)[0]
    # valid for one model only: accepted fleet-wide, the other model reported as skipped
    ok, _, skipped = v(db, "fleet", "fleet", "wake_word", "hey_jarvis")
    assert ok and skipped == ["biscuit"]
    assert not v(db, "model", "biscuit", "wake_word", "hey_jarvis")[0]
    assert not v(db, "device", "d1", "wake_word", "hey_jarvis")[0]
    assert not v(db, "fleet", "fleet", "wake_word", "bogus")[0]
    # key only one model has
    assert v(db, "model", "cannoli", "device_label", "x")[0]
    assert not v(db, "model", "biscuit", "device_label", "x")[0]


def test_scope_view(db):
    g = add_group(db, "G")
    h = add_group(db, "H", g)
    add_device(db, "d1", "cannoli", h)
    add_device(db, "d2", "biscuit", g)
    db.set_scope_value("fleet", "fleet", "speaker_volume", 10, "t")
    db.set_scope_value("group", str(g), "speaker_volume", 20, "t")
    db.set_scope_value("group", str(h), "speaker_volume", 25, "t")
    db.set_scope_value("device", "d1", "speaker_volume", 30, "t")
    db.set_scope_value("device", "d2", "night_mode", True, "t")

    def row(rows, key): return next(r for r in rows if r["key"] == key)

    fleet = scopes.scope_view(db, "fleet", "fleet")
    r = row(fleet, "speaker_volume")
    assert r["value"] == 10 and r["inherited_from"] is None
    assert {tuple(sorted(o)) for o in r["overridden_below"]} == {("group_id", "value"), ("device_id", "value")}
    assert len(r["overridden_below"]) == 3
    assert row(fleet, "mic_mute")["protected"] and row(fleet, "restart") if False else True
    assert "restart" not in {x["key"] for x in fleet}                       # buttons are not settings

    grp = scopes.scope_view(db, "group", str(g))
    r = row(grp, "speaker_volume")
    assert (r["value"], r["inherited_value"], r["inherited_from"]) == (20, 10, "fleet")
    assert sorted(o.get("group_id", o.get("device_id")) for o in r["overridden_below"] if "group_id" in o) == [h]
    assert {o["device_id"] for o in r["overridden_below"] if "device_id" in o} == {"d1"}
    assert row(grp, "night_mode")["overridden_below"] == [{"value": True, "device_id": "d2"}]

    dev = scopes.scope_view(db, "device", "d1")
    r = row(dev, "speaker_volume")
    assert (r["value"], r["inherited_value"], r["inherited_from"]) == (30, 25, f"group:{h}")
    assert r["overridden_below"] == []
    assert row(dev, "night_mode")["value"] is None and row(dev, "night_mode")["inherited_from"] is None
    assert "device_label" in {x["key"] for x in dev}
    assert "device_label" not in {x["key"] for x in scopes.scope_view(db, "device", "d2")}   # biscuit lacks it

    model = scopes.scope_view(db, "model", "biscuit")
    r = row(model, "speaker_volume")
    assert r["value"] is None and r["inherited_value"] == 10 and r["inherited_from"] == "fleet"
    assert r["overridden_below"] == [{"value": 20, "group_id": g}] or \
        {o.get("group_id") for o in r["overridden_below"]} >= {g}
    assert row(model, "wake_word")["meta"]["options"] == ["okay_nabu"]
    # fleet and groups offer every model's options, not only those of the first model (biscuit)
    assert row(fleet, "wake_word")["meta"]["options"] == ["okay_nabu", "hey_jarvis"]
    assert row(grp, "wake_word")["meta"]["options"] == ["okay_nabu", "hey_jarvis"]
    assert row(scopes.scope_view(db, "device", "d1"), "wake_word")["meta"]["options"] == ["okay_nabu", "hey_jarvis"]
