"""Desired state (scopes) vs reported state (device) -> writes; drift detection.

Pure logic against a manager interface, so it is testable with a fake. The manager provides:

    reported(device_id) -> {key: value}        has_key(device_id, key) -> bool
    is_online(device_id) -> bool               online_ids() -> list[str]
    async set_value(device_id, key, value) -> bool   (records the write as our own)
    recently_written(device_id, key, window, value) -> bool   (echo of our own write of value)
    is_reconciled(device_id) -> bool           mark_reconciled(device_id)
    drift(device_id) -> dict[key, {...}]       set_drift / clear_drift
    emit(event: dict)
"""
from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

log = logging.getLogger("techo5ctl.reconcile")

OWN_WRITE_WINDOW = 5.0     # a state change this soon after our write is our own echo
ENFORCE_DEBOUNCE = 5.0     # seconds before drift is re-applied under policy "enforce"

_debounce: dict[tuple[str, str], asyncio.Task] = {}


def values_equal(a: Any, b: Any) -> bool:
    """Equality with float tolerance for numbers (device floats are single precision)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b) if isinstance(a, (bool, int)) and isinstance(b, (bool, int)) else a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=1e-5, abs_tol=1e-6)
    return a == b


def _modules():
    from . import catalog, scopes  # lazy: owned by another module, resolved at call time
    return scopes, catalog


def _meta_for(db, device_id: str) -> dict[str, dict]:
    dev = db.get_device(device_id) or {}
    model = dev.get("model")
    if not model:
        return {}
    return {key: per_model[model] for key, per_model in db.catalog(model).items() if model in per_model}


def desired_for(db, device_id: str) -> dict[str, Any]:
    scopes, _ = _modules()
    return {k: v[0] for k, v in scopes.resolve(db, device_id).items()}


def _check(mgr, db, device_id: str, key: str, value: Any, meta: dict[str, dict]) -> str | None:
    """Reason the value cannot be written to this device, or None."""
    _, catalog = _modules()
    if not mgr.has_key(device_id, key):
        return "device does not have this setting"
    m = meta.get(key)
    if m is None:
        return "no catalog entry for this device's model"
    ok, why = catalog.validate(m, value)
    if not ok:
        return f"invalid for this device: {why}"
    return None


async def reconcile_device(mgr, db, device_id: str) -> dict:
    """Write every managed key whose reported value differs from the desired one."""
    result: dict[str, list] = {"written": [], "skipped": [], "failed": []}
    if not mgr.is_online(device_id):
        return result
    desired = desired_for(db, device_id)
    meta = _meta_for(db, device_id)
    reported = mgr.reported(device_id)
    for key, want in desired.items():
        reason = _check(mgr, db, device_id, key, want, meta)
        if reason:
            result["skipped"].append({"key": key, "reason": reason})
            continue
        have = reported.get(key)
        if key in reported and values_equal(have, want):
            mgr.clear_drift(device_id, key)
            continue
        try:
            ok = await mgr.set_value(device_id, key, want)
        except Exception as exc:  # noqa: BLE001 - one bad key must not stop the rest
            log.warning("write %s.%s failed: %s", device_id, key, exc)
            ok = False
        if ok:
            result["written"].append({"key": key, "old": have, "new": want})
            mgr.clear_drift(device_id, key)
        else:
            result["failed"].append({"key": key, "value": want})
    mgr.mark_reconciled(device_id)
    return result


async def reconcile_all(mgr, db, device_ids: list[str] | None = None) -> dict[str, dict]:
    ids = [i for i in (device_ids if device_ids is not None else mgr.online_ids()) if mgr.is_online(i)]
    results = await asyncio.gather(*(reconcile_device(mgr, db, i) for i in ids), return_exceptions=True)
    out: dict[str, dict] = {}
    for i, r in zip(ids, results):
        if isinstance(r, Exception):
            log.warning("reconcile %s failed: %s", i, r)
            out[i] = {"written": [], "skipped": [], "failed": [{"key": None, "error": str(r)}]}
        else:
            out[i] = r
    return out


# --- drift ---------------------------------------------------------------------------------------

def handle_state(mgr, db, device_id: str, key: str, value: Any) -> None:
    """Called for every state change of a setting key. Sync; schedules the debounced re-apply."""
    if not mgr.is_reconciled(device_id) or mgr.recently_written(device_id, key, OWN_WRITE_WINDOW, value):
        return
    try:
        desired = desired_for(db, device_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("drift check %s.%s: %s", device_id, key, exc)
        return
    if key not in desired:
        mgr.clear_drift(device_id, key)
        return
    want = desired[key]
    if values_equal(value, want):
        if key in mgr.drift(device_id):
            mgr.clear_drift(device_id, key)
            mgr.emit({"type": "drift", "device_id": device_id, "key": key, "active": False})
        return
    if _check(mgr, db, device_id, key, want, _meta_for(db, device_id)):
        return  # the desired value cannot be applied here; not drift, a skip
    info = {"desired": want, "reported": value}
    first = key not in mgr.drift(device_id)
    mgr.set_drift(device_id, key, info)
    mgr.emit({"type": "drift", "device_id": device_id, "key": key, "active": True, **info})
    if db.get_system("drift_policy", "report") == "enforce":
        _schedule_enforce(mgr, db, device_id, key)
    elif first:
        log.info("drift on %s: %s is %r, desired %r", device_id, key, value, want)


def _schedule_enforce(mgr, db, device_id: str, key: str) -> None:
    old = _debounce.pop((device_id, key), None)
    if old:
        old.cancel()
    _debounce[(device_id, key)] = asyncio.get_running_loop().create_task(_enforce(mgr, db, device_id, key))


async def _enforce(mgr, db, device_id: str, key: str) -> None:
    try:
        await asyncio.sleep(ENFORCE_DEBOUNCE)
        if key not in mgr.drift(device_id) or not mgr.is_online(device_id):
            return
        want = desired_for(db, device_id).get(key)
        if want is None or db.get_system("drift_policy", "report") != "enforce":
            return
        old = mgr.reported(device_id).get(key)
        if await mgr.set_value(device_id, key, want):
            mgr.clear_drift(device_id, key)
            db.audit("controller", "device", device_id, key, old, want, {"reason": "drift enforce"})
            mgr.emit({"type": "drift", "device_id": device_id, "key": key, "active": False})
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("enforce %s.%s failed: %s", device_id, key, exc)
    finally:
        if _debounce.get((device_id, key)) is asyncio.current_task():
            _debounce.pop((device_id, key), None)


def cancel_pending(device_id: str | None = None) -> None:
    for (dev, key), task in list(_debounce.items()):
        if device_id is None or dev == device_id:
            task.cancel()
            _debounce.pop((dev, key), None)
