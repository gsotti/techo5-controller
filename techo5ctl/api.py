"""REST + websocket API. Device-facing work goes through app["mgr"] (DeviceManager) and
app["reconcile"] (module or object with reconcile_device/reconcile_all), both injectable for tests."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import math
import re
import time
import urllib.parse
from pathlib import Path

from aiohttp import WSMsgType, web

from . import auth, catalog as catalog_mod, levels, scopes
from .catalog import SETTING_KINDS
from .sections import is_protected

log = logging.getLogger("techo5ctl.api")
routes = web.RouteTableDef()
SCOPE_TYPES = ("fleet", "model", "group", "device")
NAME_LIMIT = 31  # what TECHO5 takes (echod internal/feature/setup/rename.go nameLimit)
DRIFT_POLICIES = ("report", "enforce")


# --- helpers ----------------------------------------------------------------------------------------
def fail(status: int, msg: str):
    cls = {400: web.HTTPBadRequest, 401: web.HTTPUnauthorized, 404: web.HTTPNotFound, 409: web.HTTPConflict,
           501: web.HTTPNotImplemented, 503: web.HTTPServiceUnavailable}[status]
    return cls(text=json.dumps({"error": msg}), content_type="application/json")


async def body_of(request: web.Request) -> dict:
    if request.content_type != "application/json":
        raise fail(400, "body must be JSON (Content-Type: application/json)")
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise fail(400, "body must be JSON")
    if not isinstance(data, dict):
        raise fail(400, "body must be a JSON object")
    return data


def db_of(request): return request.app["db"]
def actor_of(request): return request.get("user", "admin")


def emit(app: web.Application, event: dict) -> None:
    """Broadcast to /api/events clients. Safe to call from any thread."""
    loop = app.get("loop")
    if loop is None or not app["ws"]:
        return

    async def _send():
        for ws in list(app["ws"]):
            try:
                await ws.send_json(event)
            except Exception:  # noqa: BLE001  a dead socket must not stop the others
                app["ws"].discard(ws)
    loop.call_soon_threadsafe(lambda: loop.create_task(_send()))


def _reconciler(app):
    rec = app.get("reconcile")
    if rec is None:
        try:
            from . import reconcile as rec  # type: ignore[no-redef]
        except ImportError:
            return None
    return rec


def trigger_reconcile(app: web.Application, device_ids: list[str]) -> None:
    """Fire and forget: write what changed to the devices, then tell the UI."""
    mgr, rec = app.get("mgr"), _reconciler(app)
    if not device_ids or mgr is None or rec is None:
        return

    async def _run():
        try:
            result = await rec.reconcile_all(mgr, app["db"], list(device_ids))
            emit(app, {"type": "reconcile", "devices": list(device_ids), "result": _jsonable(result)})
        except Exception:  # noqa: BLE001
            log.exception("reconcile failed for %s", device_ids)
    task = asyncio.get_running_loop().create_task(_run())
    app["tasks"].add(task)
    task.add_done_callback(app["tasks"].discard)


async def settle(app: web.Application) -> None:
    """Wait for background reconciles (tests)."""
    while app["tasks"]:
        await asyncio.gather(*list(app["tasks"]), return_exceptions=True)


def _jsonable(x):
    try:
        json.dumps(x)
        return x
    except TypeError:
        return json.loads(json.dumps(x, default=str))


def _snapshot(app) -> dict[str, dict]:
    mgr = app.get("mgr")
    if mgr is None:
        return {}
    try:
        return {s["id"]: s for s in mgr.snapshot() if "id" in s}
    except Exception:  # noqa: BLE001
        log.exception("snapshot failed")
        return {}


def _reported(app, device_id: str) -> dict:
    mgr = app.get("mgr")
    if mgr is None:
        return {}
    try:
        return mgr.reported(device_id) or {}
    except Exception:  # noqa: BLE001
        return {}


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) \
            and not isinstance(b, bool):
        return math.isclose(a, b, rel_tol=1e-4, abs_tol=1e-4)
    return a == b


def _drift_keys(app, device_id: str) -> list[str]:
    mgr = app.get("mgr")
    if mgr is not None and hasattr(mgr, "drift"):
        return sorted(mgr.drift(device_id) or {})
    reported = _reported(app, device_id)
    return sorted(k for k, (v, _src) in scopes.resolve(app["db"], device_id).items()
                  if k in reported and reported[k] is not None and not _same(reported[k], v))


def _device_row(app, d: dict, snap: dict) -> dict:
    s = snap.get(d["id"], {})
    return {
        "id": d["id"], "mac": d.get("mac"), "name": d.get("friendly_name") or d.get("name") or d["id"],
        "model": d.get("model"), "version": s.get("version") or d.get("version"),
        "ip": s.get("ip") or d.get("host"), "online": bool(s.get("online", False)),
        "group_id": d.get("group_id"), "pending": bool(d.get("pending")),
        "reconciled": bool(s.get("reconciled", False)),
        "drift_count": len(_drift_keys(app, d["id"])) if not d.get("pending") else 0,
        "last_seen": s.get("last_seen") or d.get("last_seen"),
        # what the device says about updates now: {"firmware": {current, latest, in_progress, progress},
        # "update_status": text, "free_space": kB}; empty while offline
        "status": s.get("status") or {},
    }


def _need_device(request) -> dict:
    d = db_of(request).get_device(request.match_info["id"])
    if d is None:
        raise fail(404, "no such device")
    return d


def _need_mgr(request):
    mgr = request.app.get("mgr")
    if mgr is None:
        raise fail(503, "device manager not available")
    return mgr


def _valid_psk(psk) -> bool:
    if not isinstance(psk, str):
        return False
    try:
        return len(base64.b64decode(psk.strip(), validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


def _scope_from(request) -> tuple[str, str]:
    st, sid = request.match_info["type"], request.match_info["id"]
    if st not in SCOPE_TYPES:
        raise fail(400, "scope type must be fleet, model, group or device")
    if not scopes.scope_exists(db_of(request), st, sid):
        raise fail(404, "no such scope")
    return st, sid


# --- auth, setup, users ----------------------------------------------------------------------------
def _client(request) -> str:
    return request.remote or "?"


def _secure(request) -> bool:
    return request.secure or request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https"


def _signed_in(request, username: str, status: int = 200) -> web.Response:
    resp = web.json_response({"username": username}, status=status)
    auth.set_cookie(resp, auth.create_session(db_of(request), username), secure=_secure(request))
    return resp


def _policy(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except auth.PolicyError as e:
        raise fail(400, str(e))


@routes.get("/api/setup")
async def setup_state(request):
    return web.json_response({"needed": auth.needs_setup(db_of(request))})


@routes.post("/api/setup")
async def setup(request):
    """First start without ADMIN_PASSWORD: create the first user and sign in. Gone once a user exists."""
    data = await body_of(request)
    try:
        user = _policy(auth.setup_first_user, db_of(request), data.get("username") or auth.ADMIN, data.get("password"))
    except PermissionError:
        raise fail(409, "already set up: sign in")
    db_of(request).audit(user, "user", user, "setup", None, None, {"from": _client(request)})
    return _signed_in(request, user, 201)


@routes.post("/api/auth/login")
async def login(request):
    data = await body_of(request)
    throttle, who = request.app["throttle"], _client(request)
    wait = throttle.blocked(who)
    if wait:
        raise web.HTTPTooManyRequests(text=json.dumps({"error": f"too many failed sign-ins: try again in "
                                                                f"{math.ceil(wait / 60)} min"}),
                                      content_type="application/json", headers={"Retry-After": str(math.ceil(wait))})
    db = db_of(request)
    username = str(data.get("username") or auth.ADMIN).strip().lower()
    if not await auth.verify(db, username, str(data.get("password", ""))):
        throttle.fail(who)
        log.warning("failed sign-in for %r from %s", username, who)
        await asyncio.sleep(0.5)
        raise fail(401, "wrong username or password")
    throttle.reset(who)
    return _signed_in(request, username)


@routes.get("/api/auth/me")
async def me(request):
    me = {"username": request["user"]}
    if request.get("via"):
        me["via"] = request["via"]          # signed in by Home Assistant's sidebar: no sign-out, no password
    return web.json_response(me)


@routes.post("/api/auth/logout")
async def logout(request):
    auth.destroy_session(db_of(request), request.cookies.get(auth.COOKIE))
    resp = web.json_response({"ok": True})
    resp.del_cookie(auth.COOKIE, path="/")
    return resp


@routes.post("/api/auth/password")
async def change_password(request):
    """Change your own password (needs the current one). Your other sessions end."""
    data = await body_of(request)
    db, user = db_of(request), request["user"]
    if request.get("via"):
        raise fail(400, "signed in through Home Assistant: there is no password to change")
    if not await auth.verify(db, user, str(data.get("current", ""))):
        await asyncio.sleep(0.5)
        raise fail(400, "current password is wrong")
    _policy(auth.set_password, db, user, data.get("new"), keep_token=request.cookies.get(auth.COOKIE))
    db.audit(user, "user", user, "password", None, None)
    return web.json_response({"ok": True})


@routes.get("/api/users")
async def users_list(request):
    return web.json_response(auth.list_users(db_of(request)))


@routes.post("/api/users")
async def users_create(request):
    data = await body_of(request)
    db = db_of(request)
    name = _policy(auth.create_user, db, data.get("username"), data.get("password"))
    db.audit(request["user"], "user", name, "create", None, None)
    return web.json_response(next(u for u in auth.list_users(db) if u["username"] == name), status=201)


def _user_or_404(request) -> str:
    name = request.match_info["name"]
    if not auth.user_exists(db_of(request), name):
        raise fail(404, "no such user")
    return name


@routes.put("/api/users/{name}/password")
async def users_set_password(request):
    """Set another user's password (all their sessions end). For your own use /api/auth/password."""
    name, data = _user_or_404(request), await body_of(request)
    if name == request["user"]:
        raise fail(400, "change your own password under Account (it needs the current one)")
    _policy(auth.set_password, db_of(request), name, data.get("password"))
    db_of(request).audit(request["user"], "user", name, "password", None, None)
    return web.json_response({"ok": True})


@routes.delete("/api/users/{name}")
async def users_delete(request):
    name = _user_or_404(request)
    if name == request["user"]:
        raise fail(400, "you cannot delete yourself")
    _policy(auth.delete_user, db_of(request), name)
    db_of(request).audit(request["user"], "user", name, "delete", None, None)
    return web.json_response({"ok": True})


# --- devices ----------------------------------------------------------------------------------------
@routes.get("/api/devices")
async def list_devices(request):
    snap = _snapshot(request.app)
    return web.json_response([_device_row(request.app, d, snap) for d in db_of(request).list_devices()])


@routes.post("/api/devices")
async def add_device(request):
    data = await body_of(request)
    host, psk = data.get("host"), data.get("psk")
    port = data.get("port", 6053)
    if not isinstance(host, str) or not host.strip():
        raise fail(400, "host is required")
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise fail(400, "port must be 1-65535")
    if not _valid_psk(psk):
        raise fail(400, "psk must be a base64-encoded 32-byte key")
    device_id = await _need_mgr(request).add(host.strip(), port, psk.strip())
    db_of(request).audit(actor_of(request), "device", device_id, "add", None, {"host": host.strip(), "port": port})
    emit(request.app, {"type": "device", "id": device_id, "event": "added"})
    return web.json_response({"id": device_id}, status=201)


@routes.post("/api/devices/{id}/adopt")
async def adopt_device(request):
    d = _need_device(request)
    data = await body_of(request)
    if not _valid_psk(data.get("psk")):
        raise fail(400, "psk must be a base64-encoded 32-byte key")
    await _need_mgr(request).adopt(d["id"], data["psk"].strip())
    db_of(request).audit(actor_of(request), "device", d["id"], "adopt", None, True)
    emit(request.app, {"type": "device", "id": d["id"], "event": "adopted"})
    return web.json_response({"ok": True})


@routes.get("/api/devices/{id}/key")
async def device_key(request):
    """The device's Noise PSK, for adding it to Home Assistant. Behind the login like every /api
    route; every reveal is audited, and the response is never cached."""
    d = _need_device(request)
    if not d.get("psk_enc"):
        raise fail(404, "no key stored for this device yet: adopt it first")
    from . import secrets
    try:
        psk = secrets.decrypt(d["psk_enc"])
    except Exception:  # noqa: BLE001 - a key file that no longer matches
        raise fail(500, "the stored key cannot be decrypted (secret.key changed?)")
    db_of(request).audit(actor_of(request), "device", d["id"], "key_shown", None, None)
    return web.json_response({"psk": psk}, headers={"Cache-Control": "no-store"})


@routes.delete("/api/devices/{id}")
async def delete_device(request):
    d = _need_device(request)
    mgr = request.app.get("mgr")
    if mgr is not None and hasattr(mgr, "remove"):
        await mgr.remove(d["id"])
    db = db_of(request)
    if db.get_device(d["id"]) is not None:
        db.delete_device(d["id"])
    db.audit(actor_of(request), "device", d["id"], "delete", d.get("friendly_name") or d.get("name"), None)
    emit(request.app, {"type": "device", "id": d["id"], "event": "deleted"})
    return web.json_response({"ok": True})


@routes.patch("/api/devices/{id}")
async def patch_device(request):
    d = _need_device(request)
    data = await body_of(request)
    db, fields = db_of(request), {}
    renamed = None
    if "name" in data:
        # The name is the device's own (TECHO5 device_name, written to its state partition): one kept
        # only here would be replaced by what the device announces the next time it connects.
        name = (data["name"] or "").strip() if isinstance(data["name"], (str, type(None))) else None
        if not name or len(name) > NAME_LIMIT or any(ch in name for ch in "\n\r\t"):
            raise fail(400, f"name must be one line of text, 1 to {NAME_LIMIT} characters")
        if name != (d.get("friendly_name") or ""):
            mgr = request.app.get("mgr")
            if mgr is None or not getattr(mgr, "has_key", lambda *_: False)(d["id"], "device_name"):
                raise fail(409, "this device's firmware cannot be renamed from here; rename it on its setup page")
            if not mgr.is_online(d["id"]):
                raise fail(409, "the device is offline; it can be renamed once it is back")
            if not await mgr.set_value(d["id"], "device_name", name):
                raise fail(503, "the device did not take the new name")
            fields["friendly_name"] = renamed = name
    group_changed = False
    if "group_id" in data:
        gid = data["group_id"]
        if gid is not None and (not isinstance(gid, int) or isinstance(gid, bool)
                                or not any(g["id"] == gid for g in db.list_groups())):
            raise fail(400, "no such group")
        fields["group_id"] = gid
        group_changed = gid != d.get("group_id")
    if fields:
        db.upsert_device(d["id"], **fields)
    if renamed:
        db.audit(actor_of(request), "device", d["id"], "device_name", d.get("friendly_name"), renamed)
    if group_changed:
        db.audit(actor_of(request), "device", d["id"], "group_id", d.get("group_id"), fields["group_id"])
        trigger_reconcile(request.app, [d["id"]])
    emit(request.app, {"type": "device", "id": d["id"], "event": "updated"})
    return web.json_response(_device_row(request.app, db.get_device(d["id"]), _snapshot(request.app)))


@routes.get("/api/devices/{id}/settings")
async def device_settings(request):
    d = _need_device(request)
    db, app = db_of(request), request.app
    resolved = scopes.resolve(db, d["id"])
    reported = _reported(app, d["id"])
    model = d.get("model")
    mgr = app.get("mgr")
    drifted = set(mgr.drift(d["id"]) or {}) if mgr is not None and hasattr(mgr, "drift") else None
    rows = []
    for key, per_model in sorted(db.catalog(model).items() if model else []):
        meta = per_model.get(model)
        if not meta or meta.get("kind") not in SETTING_KINDS:
            continue
        managed = key in resolved
        value, source = resolved.get(key, (None, None))
        rep = reported.get(key)
        rows.append({
            "key": key, "meta": levels.annotate(key, meta), "reported": rep,
            "effective": value if managed else rep, "source": source, "managed": managed,
            "drift": bool(managed and (key in drifted if drifted is not None else
                                       rep is not None and not _same(rep, value))),
            "protected": is_protected(key),
        })
    return web.json_response(rows)


def _buttons(app, device_id: str, model) -> dict[str, dict]:
    """The device's press-able actions: live from the manager when it knows them, else the catalog."""
    mgr = app.get("mgr")
    live = mgr.actions(device_id) if mgr is not None and hasattr(mgr, "actions") else []
    if live:
        return {a["key"]: {"name": a.get("name")} for a in live}
    if not model:
        return {}
    return {k: m[model] for k, m in app["db"].catalog(model).items()
            if model in m and m[model].get("kind") == "button"}


@routes.get("/api/devices/{id}/actions")
async def device_actions(request):
    d = _need_device(request)
    return web.json_response([{"key": k, "name": m.get("name") or k, "protected": is_protected(k)}
                              for k, m in sorted(_buttons(request.app, d["id"], d.get("model")).items())])


@routes.post("/api/devices/{id}/actions/{key}")
async def device_press(request):
    d = _need_device(request)
    key = request.match_info["key"]
    if key not in _buttons(request.app, d["id"], d.get("model")):
        raise fail(404, "this device has no such action")
    ok = await _need_mgr(request).press(d["id"], key)
    db_of(request).audit(actor_of(request), "device", d["id"], f"action:{key}", None, None, {"ok": bool(ok)})
    if not ok:
        raise fail(409, "device is not reachable")
    return web.json_response({"ok": True})


# --- groups -----------------------------------------------------------------------------------------
def _group_rows(db) -> list[dict]:
    members: dict[int, list[str]] = {}
    for d in db.list_devices():
        if d.get("group_id") is not None:
            members.setdefault(d["group_id"], []).append(d["id"])
    return [{"id": g["id"], "name": g["name"], "parent_id": g["parent_id"],
             "device_ids": members.get(g["id"], [])} for g in db.list_groups()]


def _group_or_404(db, gid_text: str) -> dict:
    if gid_text.isdigit():
        for g in db.list_groups():
            if g["id"] == int(gid_text):
                return g
    raise fail(404, "no such group")


def _check_name(name) -> str:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        raise fail(400, "name must be 1-80 characters")
    return name.strip()


@routes.get("/api/groups")
async def list_groups(request):
    return web.json_response(_group_rows(db_of(request)))


def _parent_of(v):
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise fail(400, "parent_id must be a group id or null")
    return v


@routes.post("/api/groups")
async def create_group(request):
    data = await body_of(request)
    db = db_of(request)
    name, parent = _check_name(data.get("name")), _parent_of(data.get("parent_id"))
    if parent is not None and not any(g["id"] == parent for g in db.list_groups()):
        raise fail(400, "no such parent group")
    gid = db.add_group(name, parent)
    db.audit(actor_of(request), "group", gid, "create", None, {"name": name, "parent_id": parent})
    emit(request.app, {"type": "device", "event": "groups"})
    return web.json_response(next(g for g in _group_rows(db) if g["id"] == gid), status=201)


@routes.patch("/api/groups/{id}")
async def patch_group(request):
    db = db_of(request)
    g = _group_or_404(db, request.match_info["id"])
    data = await body_of(request)
    moved = False
    if "name" in data:
        db.x("UPDATE groups SET name=? WHERE id=?", (_check_name(data["name"]), g["id"]))
    if "parent_id" in data:
        parent = _parent_of(data["parent_id"])
        if parent is not None:
            if not any(x["id"] == parent for x in db.list_groups()):
                raise fail(400, "no such parent group")
            if parent == g["id"] or parent in scopes.descendant_groups(db, g["id"]):
                raise fail(400, "a group cannot move under itself")
        moved = parent != g["parent_id"]
        db.x("UPDATE groups SET parent_id=? WHERE id=?", (parent, g["id"]))
    if moved:
        db.audit(actor_of(request), "group", g["id"], "parent_id", g["parent_id"], data["parent_id"])
        trigger_reconcile(request.app, scopes.devices_in_scope(db, "group", str(g["id"])))
    emit(request.app, {"type": "device", "event": "groups"})
    return web.json_response(next(x for x in _group_rows(db) if x["id"] == g["id"]))


@routes.delete("/api/groups/{id}")
async def delete_group(request):
    """Children and member devices move up to the parent; the group's own values are dropped."""
    db = db_of(request)
    g = _group_or_404(db, request.match_info["id"])
    affected = scopes.devices_in_scope(db, "group", str(g["id"]))
    with db.tx():
        db.x("UPDATE groups SET parent_id=? WHERE parent_id=?", (g["parent_id"], g["id"]))
        db.x("UPDATE devices SET group_id=? WHERE group_id=?", (g["parent_id"], g["id"]))
        for key, value in db.scope_values("group", str(g["id"])).items():
            db.clear_scope_value("group", str(g["id"]), key)
            db.audit(actor_of(request), "group", g["id"], key, value, None, {"group_deleted": True})
        db.x("DELETE FROM groups WHERE id=?", (g["id"],))
    db.audit(actor_of(request), "group", g["id"], "delete", g["name"], None, {"reparented_to": g["parent_id"]})
    trigger_reconcile(request.app, affected)
    emit(request.app, {"type": "device", "event": "groups"})
    return web.json_response({"ok": True, "reparented_to": g["parent_id"]})


# --- catalog and scopes -----------------------------------------------------------------------------
@routes.get("/api/catalog")
async def get_catalog(request):
    return web.json_response(catalog_mod.catalog_for_api(db_of(request), request.query.get("model") or None))


@routes.get("/api/scopes/{type}/{id}/settings")
async def scope_settings(request):
    st, sid = _scope_from(request)
    db = db_of(request)
    rows = scopes.scope_view(db, st, sid)
    if st != "device":
        _add_applied(request.app, db, st, sid, rows)
    return web.json_response(rows)


def _add_applied(app, db, st: str, sid: str, rows: list[dict]) -> None:
    """For each value set on this scope: the devices it reaches (this scope wins there, the model has
    the key), and which of them report it now ("ok"), report something else ("waiting": not yet
    written, or changed on the device) or are offline."""
    label = scopes.source_label(st, sid)
    catalog = db.catalog()
    mgr = app.get("mgr")
    devs = [d for d in (db.get_device(i) for i in scopes.devices_in_scope(db, st, sid)) if d and not d.get("pending")]
    resolved = {d["id"]: scopes.resolve(db, d["id"]) for d in devs}
    reported = {d["id"]: _reported(app, d["id"]) for d in devs}
    for row in rows:
        if not row["is_set"]:
            continue
        key, out = row["key"], {"total": 0, "ok": [], "waiting": [], "offline": []}
        for d in devs:
            if d.get("model") not in catalog.get(key, {}) or resolved[d["id"]].get(key, (None, None))[1] != label:
                continue
            out["total"] += 1
            if mgr is not None and hasattr(mgr, "is_online") and not mgr.is_online(d["id"]):
                out["offline"].append(d["id"])
            elif key in reported[d["id"]] and _same(reported[d["id"]][key], row["value"]):
                out["ok"].append(d["id"])
            else:
                out["waiting"].append(d["id"])
        row["applied"] = out


@routes.put("/api/scopes/{type}/{id}/settings/{key}")
async def put_scope_value(request):
    st, sid = _scope_from(request)
    key = request.match_info["key"]
    data = await body_of(request)
    if "value" not in data:
        raise fail(400, "value is required")
    db, value = db_of(request), data["value"]
    ok, msg, skipped = scopes.validate_for_scope(db, st, sid, key, value)
    if not ok:
        raise fail(400, msg)
    old = db.scope_values(st, sid).get(key)
    db.set_scope_value(st, sid, key, value, actor_of(request))
    ids = scopes.devices_in_scope(db, st, sid)
    db.audit(actor_of(request), st, sid, key, old, value, {"devices": ids, "skipped_models": skipped})
    emit(request.app, {"type": "audit", "scope_type": st, "scope_id": sid, "key": key, "old": old, "new": value})
    trigger_reconcile(request.app, ids)
    return web.json_response({"ok": True, "devices": ids, "skipped_models": skipped})


@routes.delete("/api/scopes/{type}/{id}/settings/{key}")
async def reset_scope_value(request):
    st, sid = _scope_from(request)
    key, db = request.match_info["key"], db_of(request)
    old = db.scope_values(st, sid).get(key)
    if old is None and key not in db.scope_values(st, sid):
        return web.json_response({"ok": True, "changed": False})
    db.clear_scope_value(st, sid, key)
    ids = scopes.devices_in_scope(db, st, sid)
    db.audit(actor_of(request), st, sid, key, old, None, {"devices": ids, "reset": True})
    emit(request.app, {"type": "audit", "scope_type": st, "scope_id": sid, "key": key, "old": old, "new": None})
    trigger_reconcile(request.app, ids)
    return web.json_response({"ok": True, "changed": True, "devices": ids})


@routes.post("/api/scopes/{type}/{id}/actions/{key}")
async def scope_press(request):
    """Press a button on every online device in the scope that has it."""
    st, sid = _scope_from(request)
    key, db, mgr = request.match_info["key"], db_of(request), _need_mgr(request)
    if is_protected(key) and st != "device":
        raise fail(400, f"{key} is protected: press it on a single device")
    snap = _snapshot(request.app)
    result: dict[str, list[str]] = {"pressed": [], "offline": [], "failed": [], "without_action": []}
    for did in scopes.devices_in_scope(db, st, sid):
        d = db.get_device(did)
        if d is None or d.get("pending"):
            continue
        if key not in _buttons(request.app, did, d.get("model")):
            result["without_action"].append(did)
        elif not (mgr.is_online(did) if hasattr(mgr, "is_online") else snap.get(did, {}).get("online")):
            result["offline"].append(did)
        else:
            result["pressed" if await mgr.press(did, key) else "failed"].append(did)
    if not any(result.values()):
        raise fail(404, "no device in this scope has that action")
    db.audit(actor_of(request), st, sid, f"action:{key}", None, None, result)
    return web.json_response(result)


@routes.post("/api/scopes/{type}/{id}/wakewords")
async def scope_wakeword_upload(request):
    """A .zip with a wake word's .json and .tflite, sent to every online device in the scope."""
    from . import wakeupload
    st, sid = _scope_from(request)
    db, mgr = db_of(request), _need_mgr(request)
    wm = await _wake_zip(request)
    result = {"word": wm.phrase, "uploaded": [], "failed": [], "offline": [], "unsupported": []}
    targets = []
    for did in scopes.devices_in_scope(db, st, sid):
        d = db.get_device(did)
        if d is None or d.get("pending"):
            continue
        if not mgr.is_online(did):
            result["offline"].append(did)
        elif not _can_take_wake(mgr, request.app, d):
            result["unsupported"].append(did)
        else:
            targets.append(d)
    if not targets and not result["offline"] and not result["unsupported"]:
        raise fail(404, "no device in this scope")
    gate = asyncio.Semaphore(3)
    offers = request.app["wake_offers"]
    via_api = [d for d in targets if hasattr(mgr, "has_action") and mgr.has_action(d["id"], wakeupload.INSTALL_ACTION)]
    hosts = set().union(*(await asyncio.gather(*(asyncio.to_thread(wakeupload.resolve_hosts, d["host"]) for d in via_api)))) \
        if via_api else set()
    token = offers.add(wm, hosts) if via_api else None
    port = request.app.get("web_port", 8790)

    async def one(d):
        async with gate:
            try:
                if d in via_api:
                    base = await asyncio.to_thread(wakeupload.base_url_for, d["host"], port)
                    answer, via = await wakeupload.install(mgr, d["id"], base, token), "api"
                else:
                    answer, via = await wakeupload.upload(mgr, d["id"], d["host"], wm), "setup page"
                result["uploaded"].append({"id": d["id"], "answer": answer, "via": via})
                log.info("wake word %r sent to %s over the %s: %s", wm.phrase, d["id"], via, answer)
            except (wakeupload.UploadError, OSError) as e:
                result["failed"].append({"id": d["id"], "error": str(e)})
                log.warning("wake word %r not sent to %s: %s", wm.phrase, d["id"], e)
            try:
                await asyncio.sleep(1.0)
                await mgr.refresh_wake(d["id"])
            except Exception:  # noqa: BLE001
                log.debug("wake word refresh after upload failed for %s", d["id"], exc_info=True)
    try:
        await asyncio.gather(*(one(d) for d in targets))
    finally:
        if token:
            offers.drop(token)
    db.audit(actor_of(request), st, sid, "wake_word_upload", None, wm.phrase,
             {k: v for k, v in result.items() if k != "word"})
    emit(request.app, {"type": "device", "event": "catalog"})
    return web.json_response(result)


async def _wake_zip(request):
    """The wake word .zip of a multipart upload (field "file"), read and checked."""
    from . import wakeupload
    if not (request.content_type or "").startswith("multipart/"):
        raise fail(400, "send the .zip as multipart/form-data, field \"file\"")
    if (request.content_length or 0) > wakeupload.MAX_ZIP + (64 << 10):
        raise fail(400, f"the zip is larger than {wakeupload.MAX_ZIP >> 20} MB")
    data = None
    async for part in await request.multipart():
        if part.name == "file":
            buf = bytearray()
            while chunk := await part.read_chunk(64 << 10):
                buf += chunk
                if len(buf) > wakeupload.MAX_ZIP:
                    raise fail(400, f"the zip is larger than {wakeupload.MAX_ZIP >> 20} MB")
            data = bytes(buf)
            break
    if not data:
        raise fail(400, "no file")
    try:
        return wakeupload.read_zip(data)
    except wakeupload.UploadError as e:
        raise fail(400, str(e))


# --- the fleet's wake word library (wakelib): kept, and installed on every device that lacks a word ---
def _wake_status(request) -> list[dict]:
    """Each library word, with the devices that have it, lack it, or can't be told (offline, no install)."""
    from . import wakeupload
    db, mgr, lib = db_of(request), request.app["mgr"], request.app["wake_library"]
    words = []
    for w in lib.list():
        row = {**w.public(), "have": [], "missing": [], "unknown": []}
        for d in db.list_devices():
            if d.get("pending"):
                continue
            have = mgr.wake_phrases(d["id"]) if mgr is not None else None
            if have is None or not mgr.has_action(d["id"], wakeupload.INSTALL_ACTION):
                row["unknown"].append(d["id"])
            else:
                row["have" if w.phrase in have else "missing"].append(d["id"])
        words.append(row)
    return words


def _wake_removals(request) -> list[dict]:
    """The removal list: each phrase, with the devices that still have it or can't be told."""
    from .wakelib import REMOVE_ACTION
    db, mgr, lib = db_of(request), request.app["mgr"], request.app["wake_library"]
    out = []
    for key, r in sorted(lib.removals().items(), key=lambda kv: kv[1].get("removed_at", 0)):
        row = {"key": key, "phrase": r["phrase"], "removed_at": r.get("removed_at"), "still_on": [], "unknown": []}
        for d in db.list_devices():
            if d.get("pending"):
                continue
            have = mgr.wake_phrases(d["id"]) if mgr is not None else None
            if have is None or not mgr.has_action(d["id"], REMOVE_ACTION):
                row["unknown"].append(d["id"])
            elif r["phrase"] in have:
                row["still_on"].append(d["id"])
        out.append(row)
    return out


@routes.get("/api/wakewords")
async def wakewords_list(request):
    from .wakelib import MAX_WORDS
    return web.json_response({"words": _wake_status(request), "removals": _wake_removals(request), "max": MAX_WORDS})


async def _sync_online(request) -> list[dict]:
    """Run the library's sync on every online device (3 at a time); each device's result."""
    mgr, syncer, gate = request.app["mgr"], request.app["wake_sync"], asyncio.Semaphore(3)

    async def one(did):
        async with gate:
            return {"id": did, **await syncer.sync(mgr, did)}
    return list(await asyncio.gather(*(one(did) for did in mgr.online_ids()))) if mgr is not None else []


@routes.post("/api/wakewords")
async def wakewords_add(request):
    """Keep a wake word in the library and install it now on every online device that lacks it; the
    others get it when they next connect."""
    from . import wakeupload
    db, mgr = db_of(request), _need_mgr(request)
    wm = await _wake_zip(request)
    try:
        word = await asyncio.to_thread(request.app["wake_library"].add, wm)
    except wakeupload.UploadError as e:
        raise fail(400, str(e))
    syncer, gate = request.app["wake_sync"], asyncio.Semaphore(3)
    installed, failed = [], []

    async def one(did):
        async with gate:
            r = await syncer.sync(mgr, did)
        installed.extend({"id": did, **x} for x in r["installed"] if x["key"] == word.key)
        failed.extend({"id": did, **x} for x in r["failed"] if x["key"] == word.key)
    await asyncio.gather(*(one(did) for did in mgr.online_ids()))
    db.audit(actor_of(request), "fleet", "fleet", "wake_word_library_add", None, wm.phrase,
             {"installed": [x["id"] for x in installed], "failed": [x["id"] for x in failed]})
    emit(request.app, {"type": "device", "event": "catalog"})
    return web.json_response({"word": word.public(), "installed": installed, "failed": failed,
                              "words": _wake_status(request)})


@routes.delete("/api/wakewords/{key}")
async def wakewords_remove(request):
    """Take a word out of the library. With ?devices=1 the devices are asked to remove it too: the online
    ones now, the others when they connect."""
    lib, key = request.app["wake_library"], request.match_info["key"]
    from_devices = request.query.get("devices") in ("1", "true", "yes")
    try:
        old = next((w for w in lib.list() if w.key == key), None)
        gone = await asyncio.to_thread(lib.remove, key)
        if old is not None and from_devices:
            await asyncio.to_thread(lib.mark_removed, key, old.phrase)
    except ValueError as e:
        raise fail(400, str(e))
    if not gone:
        raise fail(404, "no such wake word in the library")
    results = await _sync_online(request) if from_devices else []
    removed = [r["id"] for r in results if any(x["key"] == key for x in r["removed"])]
    failed = [{"id": r["id"], "error": x["error"]} for r in results for x in r["failed"] if x["key"] == key]
    db_of(request).audit(actor_of(request), "fleet", "fleet", "wake_word_library_remove",
                         old.phrase if old else key, None,
                         {"key": key, "from_devices": from_devices, "removed_on": removed,
                          "failed": [f["id"] for f in failed]})
    return web.json_response({"removed": key, "from_devices": from_devices, "removed_on": removed, "failed": failed,
                              "removals": _wake_removals(request)})


@routes.delete("/api/wakewords/removals/{key}")
async def wakewords_keep(request):
    """Stop asking the devices to remove a word."""
    lib, key = request.app["wake_library"], request.match_info["key"]
    if not await asyncio.to_thread(lib.unmark_removed, key):
        raise fail(404, "that word is not being removed")
    db_of(request).audit(actor_of(request), "fleet", "fleet", "wake_word_removal_stopped", key, None, {"key": key})
    return web.json_response({"removals": _wake_removals(request)})


async def _wake_after_connect(app, device_id: str) -> None:
    try:
        await app["wake_sync"].sync(app["mgr"], device_id)
    except Exception:  # noqa: BLE001
        log.warning("wake word library sync failed for %s", device_id, exc_info=True)


def _can_take_wake(mgr, app, d) -> bool:
    """A device takes a wake word over its API action, or else over its setup page (setup_let_in)."""
    from . import wakeupload
    if hasattr(mgr, "has_action") and mgr.has_action(d["id"], wakeupload.INSTALL_ACTION):
        return True
    return "setup_let_in" in _buttons(app, d["id"], d.get("model"))


@routes.get("/fetch/wake/{token}/{part}")
async def wake_fetch(request):
    """A model offered to devices (wakeupload.Offers): public, as a device has no session, but only
    under its one-time token, only to the devices it was offered to, and only for a few minutes."""
    wm = request.app["wake_offers"].get(request.match_info["token"], request.remote)
    part = request.match_info["part"]
    if wm is None or part not in ("manifest.json", "model.tflite"):
        raise web.HTTPNotFound()
    body = wm.manifest if part == "manifest.json" else wm.model
    log.info("wake word %r: %s fetched by %s", wm.phrase, part, request.remote)
    return web.Response(body=body, content_type="application/json" if part.endswith(".json") else "application/octet-stream",
                        headers={"Cache-Control": "no-store"})


# --- firmware offered to devices (firmware.py) ------------------------------------------------------
def _fw(request):
    return request.app["firmware"]


def _fw_devices(db, mgr=None, pilots: set[str] | None = None) -> dict:
    """Which devices would take each architecture's build, by what they report as their model, with what
    they say about updates now (their update entity, update status and free space) when online."""
    from .firmware import MODEL_ARCH, MODEL_ROOTFS_KEY
    out: dict = {}
    for d in db.list_devices():
        if d.get("pending"):
            continue
        arch = MODEL_ARCH.get(d.get("model") or "")
        if arch:
            online = bool(mgr is not None and mgr.is_online(d["id"]))
            out.setdefault(arch, []).append({"id": d["id"], "name": d.get("friendly_name") or d.get("name"),
                                             "model": d.get("model"), "version": d.get("version"),
                                             "rootfs_key": MODEL_ROOTFS_KEY.get(d.get("model") or "", arch),
                                             "online": online, "pilot": d["id"] in (pilots or ()),
                                             "status": mgr.status(d["id"]) if online and hasattr(mgr, "status") else {}})
    return out


@routes.get("/api/firmware")
async def firmware_list(request):
    store = _fw(request)
    key = await asyncio.to_thread(store.public_key)
    builds = await asyncio.to_thread(store.list)
    auto = await asyncio.to_thread(store.autobuild)
    rollout = await asyncio.to_thread(store.rollout)
    rows = []
    for b in builds:
        row = b.public()
        prev = await asyncio.to_thread(store.previous, b.arch) if b.stage == "pilot" else None
        row["previous"] = prev.version if prev else None
        rows.append(row)
    pilots = {p["id"] for p in rollout["pilots"]}
    return web.json_response({"public_key": key, "fetch_path": "/fetch/firmware", "autobuild": auto,
                              "builds": rows, "rollout": rollout,
                              "devices": _fw_devices(db_of(request), request.app["mgr"], pilots)})


@routes.put("/api/firmware/rollout")
async def firmware_rollout(request):
    """{"pilots": [device ids], "release_after_hours": n or null}: the devices that get a new build first."""
    from .firmware import MODEL_ARCH, FirmwareError
    data = await body_of(request)
    ids = data.get("pilots") or []
    if not isinstance(ids, list):
        raise fail(400, "pilots has to be a list of device ids")
    db, pilots = db_of(request), []
    for did in ids:
        d = db.get_device(str(did))
        arch = MODEL_ARCH.get((d or {}).get("model") or "")
        if d is None or not arch:
            raise fail(400, f"{did}: not a device whose architecture is known")
        pilots.append({"id": d["id"], "arch": arch})
    store = _fw(request)
    old = await asyncio.to_thread(store.rollout)
    try:
        new = await asyncio.to_thread(store.set_rollout, pilots, data.get("release_after_hours") or None)
    except (FirmwareError, TypeError, ValueError) as e:
        raise fail(400, str(e))
    db.audit(actor_of(request), "fleet", "fleet", "firmware_rollout", old, new)
    return web.json_response(new)


@routes.post("/api/firmware/{arch}/release")
async def firmware_release(request):
    from .firmware import FirmwareError
    arch = request.match_info["arch"]
    store = _fw(request)
    try:
        b = await asyncio.to_thread(store.get, arch)
        if b is None:
            raise fail(404, "no build for that architecture")
        if b.stage != "pilot":
            raise fail(400, "that build is offered to every device already")
        b = await asyncio.to_thread(store.release, arch)
    except FirmwareError as e:
        raise fail(400, str(e))
    db_of(request).audit(actor_of(request), "fleet", "fleet", "firmware_release", None, b.version, {"arch": arch})
    return web.json_response(b.public())


async def release_due(app) -> list[str]:
    """Release the pilot builds whose time has come (firmware.Store.due_releases)."""
    store, mgr, db = app["firmware"], app["mgr"], app["db"]
    online = set(mgr.online_ids()) if mgr is not None else set()
    due = await asyncio.to_thread(store.due_releases, db.list_devices(), online)
    for arch in due:
        b = await asyncio.to_thread(store.release, arch)
        if b is not None:
            db.audit("controller", "fleet", "fleet", "firmware_release", None, b.version,
                     {"arch": arch, "automatic": True})
            log.info("firmware %s for %s released to every device after its pilots", b.version, arch)
    return due


async def _release_loop(app) -> None:
    while True:
        await asyncio.sleep(300)
        try:
            await release_due(app)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("staged rollout check failed")


def _is_pilot(db, store, arch: str, remote: str | None) -> bool:
    """Whether the address asking is one of this architecture's pilots. Without pilots, everyone is."""
    from .wakeupload import resolve_hosts
    ids = store.pilot_ids(arch)
    if not ids:
        return True
    for did in ids:
        d = db.get_device(did)
        if d and remote and remote in resolve_hosts(d["host"]):
            return True
    return False


@routes.post("/api/devices/{id}/update")
async def device_update(request):
    """{"install": true} installs what the device offers now; false asks it to look again."""
    d = _need_device(request)
    mgr = _need_mgr(request)
    data = await body_of(request)
    install = bool(data.get("install"))
    if not await mgr.update(d["id"], install):
        raise fail(409, "the device is offline or has no update entity")
    if install:
        db_of(request).audit(actor_of(request), "device", d["id"], "firmware_install", d.get("version"),
                             (mgr.status(d["id"]).get("firmware") or {}).get("latest"))
    return web.json_response({"ok": True})


@routes.post("/api/firmware")
async def firmware_upload(request):
    """multipart/form-data: arch, version, notes (optional), binary (file), rootfs (file, optional),
    pack and index (files, optional, both or neither: mkpack's for the rootfs), rootfs_key (optional:
    the rootfs's manifest key when the board's is not the arch, e.g. arm-athena on arm)."""
    from .firmware import MAX_FILE, FirmwareError, spool
    store = _fw(request)
    if not (request.content_type or "").startswith("multipart/"):
        raise fail(400, "send the build as multipart/form-data")
    fields, files = {}, {}
    incoming = store.dir / ".incoming"
    try:
        async for part in await request.multipart():
            if part.name in ("binary", "rootfs", "pack", "index"):
                path = await asyncio.to_thread(spool, incoming)
                files[part.name] = path
                size = 0
                with open(path, "wb") as f:
                    while chunk := await part.read_chunk(1 << 20):
                        size += len(chunk)
                        if size > MAX_FILE:
                            raise fail(400, f"the {part.name} is larger than {MAX_FILE >> 20} MB")
                        f.write(chunk)
                if size == 0:
                    raise fail(400, f"the {part.name} is empty")
            elif part.name in ("arch", "version", "notes", "rootfs_key"):
                fields[part.name] = (await part.text())[:4000]
        if "binary" not in files:
            raise fail(400, "no binary")
        try:
            build = await asyncio.to_thread(store.add, fields.get("arch", ""), fields.get("version", ""),
                                            files["binary"], files.get("rootfs"), fields.get("notes", ""),
                                            files.get("pack"), files.get("index"),
                                            rootfs_key=fields.get("rootfs_key"))
        except FirmwareError as e:
            raise fail(400, str(e))
    finally:
        for path in files.values():
            path.unlink(missing_ok=True)  # moved into place on success
    db_of(request).audit(actor_of(request), "fleet", "fleet", "firmware_upload", None, build.version,
                         {"arch": build.arch, "rootfs_key": build.rootfs_key or None,
                          **{p: f["sha256"] for p, f in build.files.items()}})
    log.info("firmware %s for %s uploaded by %s", build.version, build.arch, actor_of(request))
    return web.json_response(build.public())


@routes.delete("/api/firmware/{arch}")
async def firmware_remove(request):
    from .firmware import FirmwareError
    arch = request.match_info["arch"]
    store = _fw(request)
    try:
        old = await asyncio.to_thread(store.get, arch)
        gone = await asyncio.to_thread(store.remove, arch)
    except FirmwareError as e:
        raise fail(400, str(e))
    if not gone:
        raise fail(404, "no build for that architecture")
    db_of(request).audit(actor_of(request), "fleet", "fleet", "firmware_remove", old.version if old else None, None,
                         {"arch": arch})
    return web.json_response({"removed": arch})


@routes.get("/fetch/firmware/{arch}/{name}")
async def firmware_fetch(request):
    """Public, as a device has no session: what it installs is checked against the signed manifest."""
    from .firmware import ARCH_RE
    arch, name = request.match_info["arch"], request.match_info["name"]
    if not ARCH_RE.match(arch):
        raise web.HTTPNotFound()
    store = _fw(request)
    if name in ("manifest.json", "manifest.json.sig"):
        base = f"{request.scheme}://{request.host}"
        pilot = await asyncio.to_thread(_is_pilot, db_of(request), store, arch, request.remote)
        body = await asyncio.to_thread(store.manifest, arch, base, pilot)
        if body is None:
            raise web.HTTPNotFound()
        if name.endswith(".sig"):
            return web.Response(text=await asyncio.to_thread(store.sign, body), content_type="text/plain",
                                headers={"Cache-Control": "no-store"})
        log.info("firmware manifest for %s read by %s", arch, request.remote)
        return web.Response(body=body, content_type="application/json", headers={"Cache-Control": "no-store"})
    path = await asyncio.to_thread(store.file_path, arch, name)
    if path is None:
        raise web.HTTPNotFound()
    if request.http_range.start in (None, 0):
        log.info("firmware %s/%s fetched by %s", arch, name, request.remote)
    return web.FileResponse(path, headers={"Content-Type": "application/octet-stream", "Cache-Control": "no-store"})


# --- the devices' logs (devlogs.py) ------------------------------------------------------------------
@routes.get("/api/devices/{id}/logs")
async def device_logs(request):
    """The device's log lines the controller kept (newest up to ?limit=, default 500) after ?after=seq."""
    from . import devlogs
    d = _need_device(request)
    mgr = _need_mgr(request)
    try:
        after = int(request.query.get("after", 0))
        limit = max(1, min(devlogs.MAX_LINES, int(request.query.get("limit", 500))))
    except ValueError:
        raise fail(400, "after and limit have to be numbers")
    level = devlogs.level_from_env()
    return web.json_response({"lines": mgr.logs.get(d["id"], after, limit), "online": mgr.is_online(d["id"]),
                              "level": devlogs.LEVEL_NAMES.get(level, "off") if level is not None else "off"})


# --- offline alerts (alerts.py) ----------------------------------------------------------------------
def _watcher(request):
    w = request.app.get("alerts")
    if w is None:
        raise fail(503, "no device link")
    return w


@routes.get("/api/alerts")
async def alerts_get(request):
    from . import alerts
    w = _watcher(request)
    return web.json_response({"config": alerts.config(db_of(request)), "offline": w.offline(),
                              "last_error": w.last_error})


@routes.put("/api/alerts")
async def alerts_put(request):
    from . import alerts
    data = await body_of(request)
    db = db_of(request)
    old = alerts.config(db)
    try:
        new = alerts.set_config(db, data)
    except ValueError as e:
        raise fail(400, str(e))
    db.audit(actor_of(request), "fleet", "fleet", "offline_alerts", old, new)
    return web.json_response(new)


@routes.post("/api/alerts/test")
async def alerts_test(request):
    w = _watcher(request)
    try:
        await w.test()
    except ValueError as e:
        raise fail(400, str(e))
    except RuntimeError as e:
        raise fail(409, str(e))
    return web.json_response({"ok": True})


# --- settings backups (backups.py) -------------------------------------------------------------------
def _backups(request):
    b = request.app.get("backups")
    if b is None:
        raise fail(503, "no device link")
    return b


def _backup_id(request) -> int:
    try:
        return int(request.match_info["bid"])
    except ValueError:
        raise fail(404, "no such backup")


@routes.get("/api/backups")
async def backups_all(request):
    """Every backup (any device, forgotten ones too: a replacement can take one), and the schedule."""
    from . import backups
    db = db_of(request)
    return web.json_response({"backups": await asyncio.to_thread(backups.list_backups, db),
                              "config": backups.config(db)})


@routes.put("/api/backups/config")
async def backups_config(request):
    from . import backups
    data = await body_of(request)
    db = db_of(request)
    old = backups.config(db)
    try:
        new = backups.set_config(db, data)
    except ValueError as e:
        raise fail(400, str(e))
    db.audit(actor_of(request), "fleet", "fleet", "backup_schedule", old, new)
    return web.json_response(new)


@routes.get("/api/devices/{id}/backups")
async def device_backups(request):
    from . import backups
    d = _need_device(request)
    b = _backups(request)
    return web.json_response({"backups": await asyncio.to_thread(backups.list_backups, db_of(request), d["id"]),
                              "error": b.errors.get(d["id"]), "can": b.can(d["id"]),
                              "config": backups.config(db_of(request))})


@routes.post("/api/devices/{id}/backups")
async def device_backup_now(request):
    from . import backups
    d = _need_device(request)
    try:
        row = await _backups(request).take(d["id"], "manual")
    except backups.BackupError as e:
        raise fail(409, str(e))
    db_of(request).audit(actor_of(request), "device", d["id"], "backup", None, row["id"],
                         {"unchanged": row["unchanged"], "sha256": row["sha256"]})
    return web.json_response(row)


@routes.get("/api/backups/{bid}/file")
async def backup_file(request):
    from . import backups
    got = await asyncio.to_thread(backups.get_backup, db_of(request), _backup_id(request))
    if got is None:
        raise fail(404, "no such backup")
    row, data = got
    db_of(request).audit(actor_of(request), "device", row["device_id"], "backup_download", None, row["id"])
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(row["taken_at"]))
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"techo5-settings-{row['device_name'] or row['device_id']}-{stamp}.json")
    return web.Response(body=data, content_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@routes.delete("/api/backups/{bid}")
async def backup_delete(request):
    from . import backups
    bid = _backup_id(request)
    got = await asyncio.to_thread(backups.get_backup, db_of(request), bid)
    if got is None or not await asyncio.to_thread(backups.delete_backup, db_of(request), bid):
        raise fail(404, "no such backup")
    db_of(request).audit(actor_of(request), "device", got[0]["device_id"], "backup_delete", bid, None)
    return web.json_response({"deleted": bid})


# --- installer backups (stock.py): the way back to Fire OS -------------------------------------------
ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")


def _stock(request):
    return request.app["stock"]


def _stock_id(request) -> int:
    try:
        return int(request.match_info["sid"])
    except ValueError:
        raise fail(404, "no such backup")


@routes.get("/api/stock")
async def stock_list(request):
    return web.json_response({"backups": await asyncio.to_thread(_stock(request).list)})


@routes.get("/api/devices/{id}/stock")
async def device_stock(request):
    d = _need_device(request)
    return web.json_response({"backups": await asyncio.to_thread(_stock(request).list, d["id"])})


@routes.post("/api/devices/{id}/stock")
async def device_stock_upload(request):
    """multipart/form-data: note (optional), then either parts "file", one per file of the backup folder,
    each named by its path in the folder, or one part "archive", a .zip or .tar(.gz) of the folder."""
    from . import stock
    d = _need_device(request)
    store = _stock(request)
    if not (request.content_type or "").startswith("multipart/"):
        raise fail(400, "send the backup as multipart/form-data")
    try:
        await asyncio.to_thread(store.room_for, request.content_length or 0)
    except stock.StockError as e:
        raise fail(400, str(e))
    up = await asyncio.to_thread(store.begin)
    note, done = "", False
    try:
        async for part in await request.multipart():
            if part.name == "note":
                note = (await part.text())[:stock.MAX_NOTE]
            elif part.name == "file":
                # Browsers send the path as it is; some clients percent-encode it (a/b as a%2Fb).
                f = await asyncio.to_thread(up.open, urllib.parse.unquote(part.filename or ""))
                with f:
                    while chunk := await part.read_chunk(stock.CHUNK):
                        await asyncio.to_thread(f.write, chunk)
            elif part.name == "archive":
                name = (part.filename or "").lower()
                if not name.endswith(ARCHIVES) or up.files:
                    raise fail(400, "send a folder, or one .zip or .tar(.gz) of the backup folder")
                spool = up.work / "archive.tmp"
                size = 0
                with open(spool, "wb") as out:
                    while chunk := await part.read_chunk(stock.CHUNK):
                        size += len(chunk)
                        if size > stock.MAX_TOTAL:
                            raise fail(400, f"larger than {stock.MAX_TOTAL >> 30} GB")
                        await asyncio.to_thread(out.write, chunk)
                try:
                    await asyncio.to_thread(up.add_archive, spool, name)
                finally:
                    spool.unlink(missing_ok=True)
        row = await asyncio.to_thread(up.finish, d, actor_of(request), note)
        done = True
    except stock.StockError as e:
        raise fail(400, str(e))
    finally:
        if not done:
            await asyncio.to_thread(up.abort)
    db_of(request).audit(actor_of(request), "device", d["id"], "stock_upload", None, row["id"],
                         {"label": row["label"], "files": len(row["files"]), "total": row["total"], "sums": row["sums"]})
    log.info("installer backup %s (%s, %d files) for %s uploaded by %s", row["id"], row["label"], len(row["files"]),
             d["id"], actor_of(request))
    return web.json_response(row)


class _ToResponse:
    """A file-like object a worker thread writes to; each write goes out on the response in the loop."""

    def __init__(self, resp, loop):
        self.resp, self.loop = resp, loop

    def write(self, data) -> int:
        asyncio.run_coroutine_threadsafe(self.resp.write(bytes(data)), self.loop).result()
        return len(data)


@routes.get("/api/stock/{sid}/file")
async def stock_download(request):
    """The whole backup as a .tar (backups/<serial>/...), or ?path= one file of it."""
    from . import stock
    sid = _stock_id(request)
    store = _stock(request)
    meta = await asyncio.to_thread(store.get, sid)
    if meta is None:
        raise fail(404, "no such backup")
    one = request.query.get("path")
    if one is not None and not any(f["path"] == one for f in meta["files"]):
        raise fail(404, "no such file in that backup")
    db_of(request).audit(actor_of(request), "device", meta["device_id"], "stock_download", None, sid,
                         {"path": one} if one else None)
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", meta["label"] or f"device-{sid}")
    if one:
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{label}-{one.rsplit('/', 1)[-1]}")
        size = next(f["size"] for f in meta["files"] if f["path"] == one)
    else:
        name, size = f"techo5-way-back-{label}.tar", None
    resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream" if one else "application/x-tar",
                                       "Content-Disposition": f'attachment; filename="{name}"',
                                       "Cache-Control": "no-store"})
    if size is not None:
        resp.content_length = size
    await resp.prepare(request)
    out = _ToResponse(resp, asyncio.get_running_loop())

    def pump():
        if one:
            for chunk in store.open_file(sid, one):
                out.write(chunk)
        else:
            store.tar(sid, out)
    try:
        await asyncio.to_thread(pump)
    except stock.StockError as e:
        log.error("installer backup %s: %s", sid, e)
        raise
    await resp.write_eof()
    return resp


@routes.delete("/api/stock/{sid}")
async def stock_delete(request):
    sid = _stock_id(request)
    store = _stock(request)
    meta = await asyncio.to_thread(store.get, sid)
    if meta is None or not await asyncio.to_thread(store.delete, sid):
        raise fail(404, "no such backup")
    db_of(request).audit(actor_of(request), "device", meta["device_id"], "stock_delete", sid, None,
                         {"label": meta["label"]})
    return web.json_response({"deleted": sid})


@routes.post("/api/devices/{id}/restore")
async def device_restore(request):
    """{"backup_id": n, "apply": false}: what the backup would change on this device, as the device says.
    With "apply": true it is applied, and the device restarts its daemon."""
    from . import backups
    d = _need_device(request)
    data = await body_of(request)
    try:
        bid = int(data.get("backup_id"))
    except (TypeError, ValueError):
        raise fail(400, "backup_id has to be a backup's id")
    got = await asyncio.to_thread(backups.get_backup, db_of(request), bid)
    if got is None:
        raise fail(404, "no such backup")
    row, file = got
    apply = bool(data.get("apply"))
    try:
        result = await _backups(request).restore(d["id"], file, apply)
    except backups.BackupError as e:
        raise fail(409, str(e))
    if apply:
        db_of(request).audit(actor_of(request), "device", d["id"], "restore", None, bid,
                             {"from_device": row["device_id"], "taken_at": row["taken_at"]})
    return web.json_response(result)


# --- policy, audit, HA import -----------------------------------------------------------------------
@routes.get("/api/policy")
async def get_policy(request):
    return web.json_response({"drift_policy": db_of(request).get_system("drift_policy", "report")})


@routes.put("/api/policy")
async def put_policy(request):
    data = await body_of(request)
    if data.get("drift_policy") not in DRIFT_POLICIES:
        raise fail(400, "drift_policy must be report or enforce")
    db = db_of(request)
    old = db.get_system("drift_policy", "report")
    db.set_system("drift_policy", data["drift_policy"])
    db.audit(actor_of(request), "fleet", "fleet", "drift_policy", old, data["drift_policy"])
    return web.json_response({"drift_policy": data["drift_policy"]})


@routes.get("/api/audit")
async def get_audit(request):
    try:
        limit = max(1, min(1000, int(request.query.get("limit", 200))))
    except ValueError:
        raise fail(400, "limit must be a number")
    rows = db_of(request).list_audit(limit)
    for r in rows:
        for f in ("old", "new", "detail"):
            r[f] = json.loads(r[f]) if r[f] is not None else None
    return web.json_response(rows)


@routes.get("/api/import/ha")
async def import_ha(request):
    """ESPHome entries (with PSKs) found in HA_STORAGE, matched to known devices by MAC then host."""
    storage = request.app.get("ha_storage")
    if not storage:
        return web.json_response({"available": False, "entries": []})
    finder = request.app.get("ha_import")
    if finder is None:
        try:
            from . import ha_import as finder  # type: ignore[no-redef]
        except ImportError:
            raise fail(501, "Home Assistant import is not available")
    entries = await asyncio.to_thread(finder.read_entries, storage)
    return web.json_response({"available": True,
                              "entries": finder.match(entries, db_of(request).list_devices())})


# --- events and misc --------------------------------------------------------------------------------
@routes.get("/api/events")
async def events(request):
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    request.app["ws"].add(ws)
    try:
        async for msg in ws:
            if msg.type == WSMsgType.ERROR:
                break
    finally:
        request.app["ws"].discard(ws)
    return ws


@routes.get("/healthz")
async def healthz(request):
    return web.json_response({"ok": True, "version": request.app["version"]})


_IMPORTMAP = re.compile(r'(<script type="importmap">)(.*?)(</script>)', re.S)
# Modules app.js and api.js import by relative path; the import map sends them to the versioned URL too.
_OWN_MODULES = ("./api.js", "./dev/mock.js")


def index_html(static_dir: Path, version: str) -> str | None:
    """index.html with ?v=<version> on every file it loads, the import map's targets included.

    The dashboard's files keep fixed names, so a browser may hold an old app.js or api.js in its cache
    (Home Assistant's frame does); a new version then comes with new URLs and the old copies are never used.
    """
    try:
        text = (static_dir / "index.html").read_text()
    except OSError:
        return None
    v = urllib.parse.quote(version, safe="")
    text = re.sub(r'((?:src|href)=")(app\.js|app\.css|theme-ha\.css)"', lambda m: f'{m[1]}{m[2]}?v={v}"', text)

    def versioned_map(m):
        try:
            data = json.loads(m[2])
        except ValueError:
            return m[0]
        imports = data.setdefault("imports", {})
        for name, target in list(imports.items()):
            if isinstance(target, str) and target.startswith("./") and "?" not in target:
                imports[name] = f"{target}?v={v}"
        for name in _OWN_MODULES:
            imports.setdefault(name, f"{name}?v={v}")
        return m[1] + json.dumps(data, separators=(",", ":")) + m[3]
    return _IMPORTMAP.sub(versioned_map, text, count=1)


def _static_routes(app: web.Application, static_dir: Path, index: str | None) -> None:
    async def serve_index(request):
        if index is None:
            raise web.HTTPNotFound(text="dashboard not built")
        return web.Response(text=index, content_type="text/html", headers={"Cache-Control": "no-cache"})
    app.router.add_get("/", serve_index)
    if static_dir.is_dir():
        app.router.add_static("/", static_dir, follow_symlinks=False)


_FRAME_SOURCE = re.compile(r"'none'|'self'|https?://[A-Za-z0-9.\-\[\]:*]+")


def frame_headers(frame_ancestors: str | None) -> tuple[str, str | None]:
    """FRAME_ANCESTORS -> (CSP frame-ancestors value, X-Frame-Options or None).

    Default 'none': the dashboard is never shown in a frame. The Home Assistant app sets 'self', since
    its sidebar page (ingress) frames the dashboard from the same origin. Anything else is a list of
    origins; X-Frame-Options cannot express that and is left out (browsers prefer the CSP anyway).
    """
    value = " ".join((frame_ancestors or "").split()) or "'none'"
    sources = value.split(" ")
    if not all(_FRAME_SOURCE.fullmatch(s) for s in sources) or (len(sources) > 1 and "'none'" in sources):
        raise ValueError(f"FRAME_ANCESTORS: not a frame-ancestors source list: {value!r}")
    xfo = {"'none'": "DENY", "'self'": "SAMEORIGIN"}.get(value)
    return value, xfo


def _csp(index: str | None, frame_ancestors: str = "'none'") -> str:
    """Strict CSP; the one inline script (the import map) is allowed by its hash."""
    script = ["'self'"]
    m = _IMPORTMAP.search(index or "")
    if m:
        digest = base64.b64encode(hashlib.sha256(m.group(2).encode()).digest()).decode()
        script.append(f"'sha256-{digest}'")
    return ("default-src 'self'; script-src " + " ".join(script) + "; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
            f"frame-ancestors {frame_ancestors}")


def build_app(db, mgr=None, reconcile=None, *, version: str = "dev", ha_storage: str | None = None,
              static_dir: Path | None = None, web_port: int = 8790, data_dir: str | Path | None = None,
              frame_ancestors: str | None = None, ingress_token: str | None = None,
              background: bool = False) -> web.Application:
    """background starts the scheduled work (offline alerts, automatic backups, staged rollout releases);
    the app's entry point turns it on, tests leave it off and call the pieces themselves."""
    import os

    from .wakeupload import WEB_PORT as WEB_PORT_DEVICE

    from .firmware import Store
    from .wakelib import Library, Syncer
    from .wakeupload import Offers
    app = web.Application(middlewares=[auth.auth_middleware])
    app["ingress_token"] = auth.check_ingress_token(ingress_token)
    data_dir = data_dir or os.environ.get("DATA_DIR", "/app/data")
    offers, library = Offers(), Library(data_dir)
    app.update(db=db, mgr=mgr, reconcile=reconcile, version=version, ha_storage=ha_storage,
               ws=set(), tasks=set(), throttle=auth.Throttle(), wake_offers=offers, web_port=web_port,
               firmware=Store(data_dir), wake_library=library, wake_sync=Syncer(library, offers, web_port))
    from . import stock
    app["stock"] = stock.Store(db, data_dir)
    app.add_routes(routes)

    static_dir = static_dir or Path(__file__).parent / "static"
    frames, xfo = frame_headers(frame_ancestors)
    # "dev" (tests, a local run) changes with every start, so a reload after a restart gets fresh files.
    index = index_html(static_dir, version if version != "dev" else f"dev-{int(time.time())}")
    headers = {"Content-Security-Policy": _csp(index, frames),
               "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
               "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin"}
    if xfo:
        headers["X-Frame-Options"] = xfo

    async def on_prepare(request, response):
        for k, v in headers.items():
            response.headers.setdefault(k, v)
        # Dashboard files carry no version in their names: make browsers (and Home Assistant's frame)
        # ask again every time, so an update never mixes an old app.js with a new api.js.
        if not request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-cache")
    app.on_response_prepare.append(on_prepare)

    if mgr is not None:
        from .alerts import Watcher
        from .backups import Backups
        app["alerts"] = Watcher(db, mgr, emit=lambda ev: emit(app, ev))
        app["backups"] = Backups(db, mgr, port=WEB_PORT_DEVICE)

    async def on_startup(app):
        app["loop"] = asyncio.get_running_loop()
        if app["mgr"] is not None:
            app["mgr"].on_event = lambda ev: emit(app, ev)
            app["mgr"].after_connect = lambda did: _wake_after_connect(app, did)
        if background:
            for name in ("alerts", "backups"):
                if app.get(name) is not None:
                    app[name].start()
            t = asyncio.create_task(_release_loop(app))
            app["tasks"].add(t)

    async def on_shutdown(app):
        for ws in list(app["ws"]):
            await ws.close()
        for name in ("alerts", "backups"):
            if app.get(name) is not None:
                await app[name].stop()
        for t in list(app["tasks"]):
            t.cancel()
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    _static_routes(app, static_dir, index)
    return app
