"""Scope resolution: fleet -> model -> group chain (root..leaf) -> device. Most specific wins per key."""
from __future__ import annotations

from .catalog import SETTING_KINDS, merged_meta, validate
from .levels import annotate
from .sections import is_protected

FLEET = ("fleet", "fleet")


def source_label(scope_type: str, scope_id: str) -> str:
    return scope_type if scope_type in ("fleet", "device") else f"{scope_type}:{scope_id}"


def chain_for(db, device_id: str) -> list[tuple[str, str]]:
    chain = [FLEET]
    dev = db.get_device(device_id)
    if dev is None:
        return chain
    if dev.get("model"):
        chain.append(("model", dev["model"]))
    for gid in db.group_chain(dev.get("group_id")):
        chain.append(("group", str(gid)))
    chain.append(("device", device_id))
    return chain


def resolve_chain(db, chain: list[tuple[str, str]]) -> dict[str, tuple[object, str]]:
    out: dict[str, tuple[object, str]] = {}
    for st, sid in chain:
        for key, value in db.scope_values(st, sid).items():
            out[key] = (value, source_label(st, sid))
    return out


def resolve(db, device_id: str) -> dict[str, tuple[object, str]]:
    return resolve_chain(db, chain_for(db, device_id))


# --- group / membership helpers -------------------------------------------------------------------
def descendant_groups(db, group_id: int) -> list[int]:
    groups = db.list_groups()
    kids: dict[int | None, list[int]] = {}
    for g in groups:
        kids.setdefault(g["parent_id"], []).append(g["id"])
    out, todo = [], list(kids.get(group_id, []))
    while todo:
        g = todo.pop()
        if g in out:
            continue
        out.append(g)
        todo.extend(kids.get(g, []))
    return sorted(out)


def devices_in_scope(db, scope_type: str, scope_id: str) -> list[str]:
    devs = db.list_devices()
    if scope_type == "fleet":
        return [d["id"] for d in devs]
    if scope_type == "model":
        return [d["id"] for d in devs if d.get("model") == scope_id]
    if scope_type == "group":
        gids = {int(scope_id), *descendant_groups(db, int(scope_id))}
        return [d["id"] for d in devs if d.get("group_id") in gids]
    if scope_type == "device":
        return [scope_id] if any(d["id"] == scope_id for d in devs) else []
    return []


def scope_exists(db, scope_type: str, scope_id: str) -> bool:
    if scope_type == "fleet":
        return scope_id == "fleet"
    if scope_type == "model":
        return any(d.get("model") == scope_id for d in db.list_devices()) or \
            any(scope_id in m for m in db.catalog().values())
    if scope_type == "group":
        return str(scope_id).isdigit() and any(g["id"] == int(scope_id) for g in db.list_groups())
    if scope_type == "device":
        return db.get_device(scope_id) is not None
    return False


# --- validation for a set -----------------------------------------------------------------------
def validate_for_scope(db, scope_type: str, scope_id: str, key: str, value) -> tuple[bool, str, list[str]]:
    """(ok, message, skipped_models). Protected keys: device scope only. A value that is invalid for some
    models but valid for at least one is accepted; those models are returned and never receive it."""
    if scope_type not in ("fleet", "model", "group", "device"):
        return False, "unknown scope type", []
    if is_protected(key) and scope_type != "device":
        return False, f"{key} is protected and can only be set on a single device", []
    per_model = db.catalog().get(key, {})
    per_model = {m: meta for m, meta in per_model.items() if meta.get("kind") in SETTING_KINDS}
    if scope_type == "model":
        per_model = {m: x for m, x in per_model.items() if m == scope_id}
    elif scope_type == "device":
        dev = db.get_device(scope_id)
        if dev and dev.get("model") and dev["model"] in per_model:
            per_model = {dev["model"]: per_model[dev["model"]]}
    if not per_model:
        return False, f"unknown setting {key}", []
    bad, first_msg = [], ""
    for m, meta in sorted(per_model.items()):
        ok, msg = validate(meta, value)
        if not ok:
            bad.append(m)
            first_msg = first_msg or msg
    if len(bad) == len(per_model):
        return False, first_msg, []
    return True, "", bad


# --- the GET /api/scopes/... view -------------------------------------------------------------------
def _parent_chain(db, scope_type: str, scope_id: str) -> list[tuple[str, str]]:
    if scope_type == "fleet":
        return []
    if scope_type == "model":
        return [FLEET]
    if scope_type == "group":
        return [FLEET, *[("group", str(g)) for g in db.group_chain(int(scope_id))[:-1]]]
    return chain_for(db, scope_id)[:-1]


def scope_view(db, scope_type: str, scope_id: str) -> list[dict]:
    catalog = db.catalog(scope_id if scope_type == "model" else None)
    dev = db.get_device(scope_id) if scope_type == "device" else None
    own = db.scope_values(scope_type, scope_id)
    inherited = resolve_chain(db, _parent_chain(db, scope_type, scope_id))
    devices = {d["id"]: d for d in db.list_devices()}
    below = _below_index(db, scope_type, scope_id, devices)

    rows = []
    for key in sorted(set(catalog) | set(own)):
        per_model = {m: x for m, x in catalog.get(key, {}).items() if x.get("kind") in SETTING_KINDS}
        if key in catalog and not per_model:
            continue  # a button
        if dev is not None and dev.get("model") and per_model and dev["model"] not in per_model:
            continue  # this device does not have the key
        models = sorted(per_model)
        if dev is not None and dev.get("model") in per_model:
            meta = per_model[dev["model"]]
        else:
            meta = merged_meta(per_model) if per_model else None
        iv, src = inherited.get(key, (None, None))
        rows.append({
            "key": key, "meta": annotate(key, meta) if meta else None, "models": models,
            "protected": is_protected(key), "value": own.get(key), "is_set": key in own,
            "inherited_value": iv, "inherited_from": src,
            "overridden_below": below.get(key, []),
        })
    return rows


def _below_index(db, scope_type, scope_id, devices) -> dict[str, list[dict]]:
    """key -> descendants (groups/devices/models) that set it."""
    if scope_type == "device":
        return {}
    if scope_type == "group":
        gids = {str(g) for g in descendant_groups(db, int(scope_id))}
        dids = set(devices_in_scope(db, "group", scope_id))
        match = lambda r: (r["scope_type"] == "group" and r["scope_id"] in gids) or \
                          (r["scope_type"] == "device" and r["scope_id"] in dids)
    elif scope_type == "model":
        dids = set(devices_in_scope(db, "model", scope_id))
        gids = {str(d.get("group_id")) for i, d in devices.items() if i in dids and d.get("group_id") is not None}
        gids |= {str(a) for g in list(gids) for a in db.group_chain(int(g))}
        match = lambda r: (r["scope_type"] == "group" and r["scope_id"] in gids) or \
                          (r["scope_type"] == "device" and r["scope_id"] in dids)
    else:  # fleet
        match = lambda r: r["scope_type"] != "fleet"
    out: dict[str, list[dict]] = {}
    for r in db.all_scope_values():
        if not match(r):
            continue
        entry = {"value": r["value"]}
        entry[{"device": "device_id", "group": "group_id", "model": "model"}[r["scope_type"]]] = \
            r["scope_id"] if r["scope_type"] != "group" else int(r["scope_id"])
        out.setdefault(r["key"], []).append(entry)
    return out
