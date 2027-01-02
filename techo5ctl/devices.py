"""DeviceManager: one DeviceLink (ESPHome native API client) per adopted device.

TECHO5 facts (echod/internal/feature/api/api.go, go-esphome-device conn.go):
  device_info.model            "Echo Dot 5 (cannoli)"  -> board codename is the text in parentheses
  device_info.project_name     "TECHO5.<model>"
  device_info.project_version  the TECHO5 release, e.g. "v1.6.21"
  device_info.esphome_version  the ESPHome release echod speaks (NOT the TECHO5 version)
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable

from aioesphomeapi import (
    APIClient, ButtonInfo, NumberInfo, NumberState, ReconnectLogic, SelectInfo, SelectState,
    SwitchInfo, SwitchState, TextInfo, TextState,
)
from aioesphomeapi.model import (
    LogLevel, SensorInfo, SensorState, TextSensorInfo, TextSensorState, UpdateCommand, UpdateInfo, UpdateState,
    VoiceAssistantFeature,
)

from . import devlogs, reconcile

log = logging.getLogger("techo5ctl.devices")

KINDS = {SwitchInfo: "switch", NumberInfo: "number", SelectInfo: "select", TextInfo: "text"}
STATE_TYPES = (SwitchState, NumberState, SelectState, TextState)
# What the controller follows besides settings, for the firmware page (echod feature/firmware, diag):
# the update entity (versions, progress), its status line, and the free space in kB.
STATUS_ENTITIES = {"firmware": UpdateInfo, "update_status": TextSensorInfo, "free_space": SensorInfo}
STATUS_STATES = (UpdateState, TextSensorState, SensorState)
_MODEL_CODENAME = re.compile(r"\(([^()]+)\)\s*$")

# The wake words are not entities: like Home Assistant's own "Wake word" select, they are read and set
# through the voice assistant configuration messages (active_wake_words, one id per slot). They appear
# here as select settings wake_word_1, wake_word_2, ... whose values are the words' phrases.
WAKE_KEY = "wake_word_{}"
WAKE_NONE = "None"
WAKE_POLL = 30.0          # the configuration has no state push: look again this often for changes


def wake_settings(cfg) -> tuple[list[dict], dict[str, str]]:
    """Voice assistant configuration -> (select setting dicts, {phrase: id}). Slot 1 always has a word;
    the others may be None."""
    by_phrase: dict[str, str] = {}
    for w in cfg.available_wake_words:
        by_phrase.setdefault(w.wake_word, w.id)
    phrases = list(by_phrase)
    out = []
    for n in range(1, max(1, cfg.max_active_wake_words or 1) + 1):
        out.append({"key": WAKE_KEY.format(n), "kind": "select", "name": f"Wake word {n}",
                    "icon": "mdi:microphone-message", "entity_category": "config", "min": None, "max": None,
                    "step": None, "unit": None, "options": phrases if n == 1 else [WAKE_NONE, *phrases],
                    "mode": None, "max_length": None})
    return out, by_phrase


def wake_values(cfg, slots: int) -> dict[str, str]:
    """The active words as the settings' values, by phrase."""
    phrase = {w.id: w.wake_word for w in cfg.available_wake_words}
    active = list(cfg.active_wake_words)
    return {WAKE_KEY.format(n): (phrase.get(active[n - 1], active[n - 1]) if n <= len(active) else WAKE_NONE)
            for n in range(1, slots + 1)}


def mac_to_id(mac: str) -> str:
    return re.sub(r"[^0-9a-f]", "", (mac or "").lower())


def model_codename(info: Any) -> str:
    """Board codename (cannoli, cronos, ...) from device_info; falls back to the raw model."""
    model = getattr(info, "model", "") or ""
    m = _MODEL_CODENAME.search(model)
    if m:
        return m.group(1).strip().lower()
    return model.strip().lower() or (getattr(info, "project_name", "") or "").split(".")[-1].lower()


def _enum_int(v: Any) -> int:
    return int(getattr(v, "value", v) or 0)


_CATEGORY = {0: "", 1: "config", 2: "diagnostic"}
_NUMBER_MODE = {0: "auto", 1: "box", 2: "slider"}
_TEXT_MODE = {0: "text", 1: "password"}


def map_entities(entities) -> tuple[list[dict], dict[str, tuple[int, str, int]], dict[str, tuple[int, str, int]]]:
    """Entity infos -> (setting dicts for the catalog, setting key map, action map).

    Maps are {object_id: (entity key int, kind, device_id int)}; actions map holds buttons with the
    display name in position 1 instead of kind.
    """
    settings: list[dict] = []
    keymap: dict[str, tuple[int, str, int]] = {}
    actions: dict[str, tuple[int, str, int]] = {}
    for e in entities:
        if isinstance(e, ButtonInfo):
            actions[e.object_id] = (e.key, e.name, getattr(e, "device_id", 0))
            continue
        kind = next((k for t, k in KINDS.items() if isinstance(e, t)), None)
        if kind is None:
            continue
        d: dict[str, Any] = {
            "key": e.object_id, "kind": kind, "name": e.name, "icon": e.icon,
            "entity_category": _CATEGORY.get(_enum_int(e.entity_category), ""),
            "min": None, "max": None, "step": None, "unit": None,
            "options": None, "mode": None, "max_length": None,
        }
        if kind == "number":
            d.update(min=e.min_value, max=e.max_value, step=e.step, unit=e.unit_of_measurement or None,
                     mode=_NUMBER_MODE.get(_enum_int(e.mode), "auto"))
        elif kind == "select":
            d["options"] = list(e.options)
        elif kind == "text":
            d.update(max_length=e.max_length, mode=_TEXT_MODE.get(_enum_int(e.mode), "text"))
        settings.append(d)
        keymap[e.object_id] = (e.key, kind, getattr(e, "device_id", 0))
    return settings, keymap, actions


def map_status(entities) -> dict[str, tuple[int, int]]:
    """The STATUS_ENTITIES a device has: {object_id: (entity key int, device_id int)}."""
    out: dict[str, tuple[int, int]] = {}
    for e in entities:
        want = STATUS_ENTITIES.get(getattr(e, "object_id", ""))
        if want is not None and isinstance(e, want):
            out[e.object_id] = (e.key, getattr(e, "device_id", 0))
    return out


def status_value(state) -> Any:
    """A followed entity's state as JSON: the update entity as a dict, the others as their value."""
    if isinstance(state, UpdateState):
        return {"current": state.current_version or None, "latest": state.latest_version or None,
                "in_progress": bool(state.in_progress),
                "progress": float(state.progress) if state.has_progress else None}
    if isinstance(state, SensorState):
        return None if state.missing_state else float(state.state)
    return None if getattr(state, "missing_state", False) else str(state.state)


class DeviceLink:
    def __init__(self, mgr: "DeviceManager", device_id: str, host: str, port: int, psk: str):
        self.mgr = mgr
        self.id = device_id
        self.host, self.port, self.psk = host, port, psk
        self.client: APIClient | None = None
        self.logic: ReconnectLogic | None = None
        self.online = False
        self.reconciled = False
        self.keymap: dict[str, tuple[int, str, int]] = {}
        self.services: dict[str, Any] = {}       # ESPHome actions by name
        self.actions: dict[str, tuple[int, str, int]] = {}
        self.by_entity: dict[tuple[int, int], tuple[str, str]] = {}   # (device_id, key int) -> (key, kind)
        self.reported: dict[str, Any] = {}
        self.writes: dict[str, tuple[Any, float]] = {}   # key -> (value written, monotonic time)
        self.drift: dict[str, dict] = {}
        self.connect_task: asyncio.Task | None = None
        self.wake: dict[str, str] = {}          # phrase -> id, when the device has voice configuration
        self.wake_slots = 0
        self.wake_task: asyncio.Task | None = None
        self.model: str | None = None
        self.status_keys: dict[str, tuple[int, int]] = {}   # STATUS_ENTITIES the device has
        self.status: dict[str, Any] = {}                    # their last states
        self.by_status: dict[tuple[int, int], str] = {}
        self.stop_logs: Callable[[], None] | None = None

    async def start(self) -> None:
        self.client = APIClient(self.host, self.port, None, noise_psk=self.psk, client_info="techo5-controller")
        self.logic = ReconnectLogic(
            client=self.client, on_connect=self._on_connect, on_disconnect=self._on_disconnect,
            name=None, on_connect_error=self._on_connect_error, zeroconf_wake=False)
        await self.logic.start()

    async def stop(self) -> None:
        self.online = False
        if self.connect_task:
            self.connect_task.cancel()
        if self.wake_task:
            self.wake_task.cancel()
        if self.logic:
            await self.logic.stop()
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    # --- connection callbacks -----------------------------------------------------------------
    async def _on_connect_error(self, exc: Exception) -> None:
        log.info("%s: connect failed: %s", self.id, exc)

    async def _on_disconnect(self, expected: bool) -> None:
        was = self.online
        self.online = False
        if self.wake_task:
            self.wake_task.cancel()
        self.reconciled = False
        self.stop_logs = None
        if was:
            self.mgr.logs.mark(self.id, "the controller lost the connection" + ("" if not expected else " (closed)"))
        self.mgr.db.upsert_device(self.id, last_seen=time.time())
        self.mgr.emit_device(self.id)

    async def _on_connect(self) -> None:
        assert self.client
        info = await self.client.device_info()
        entities, services = await self.client.list_entities_services()
        self.services = {s.name: s for s in services}
        settings, self.keymap, self.actions = map_entities(entities)
        self.by_entity = {(dev, k): (key, kind) for key, (k, kind, dev) in self.keymap.items()}
        self.status_keys, self.status = map_status(entities), {}
        self.by_status = {(dev, k): name for name, (k, dev) in self.status_keys.items()}
        model = model_codename(info)
        self.model = model
        self.mgr.apply_info(self, info, model)
        self.reported = {}
        settings += await self._read_wake_config(info)
        self.client.subscribe_states(self._on_state)
        self._subscribe_logs()
        self.online = True
        self.mgr.db.upsert_device(self.id, last_seen=time.time())
        self.mgr.emit_device(self.id)
        from . import catalog
        catalog.upsert_from_entities(self.mgr.db, model, settings)
        # Initial states arrive right after subscribing; reconcile once they have.
        await asyncio.sleep(1.0)
        await reconcile.reconcile_device(self.mgr, self.mgr.db, self.id)
        if self.wake:
            self.wake_task = asyncio.create_task(self._poll_wake())
        if self.mgr.after_connect:
            t = asyncio.create_task(self.mgr.after_connect(self.id))
            self.mgr.hooks.add(t)
            t.add_done_callback(self.mgr.hooks.discard)

    # --- wake words (voice assistant configuration) ---------------------------------------------
    async def _read_wake_config(self, info) -> list[dict]:
        self.wake, self.wake_slots = {}, 0
        if not (getattr(info, "voice_assistant_feature_flags", 0) & VoiceAssistantFeature.VOICE_ASSISTANT):
            return []
        try:
            cfg = await self.client.get_voice_assistant_configuration(5)
        except Exception as exc:  # noqa: BLE001
            log.info("%s: no voice assistant configuration: %s", self.id, exc)
            return []
        if not cfg.available_wake_words:
            return []
        settings, self.wake = wake_settings(cfg)
        self.wake_slots = len(settings)
        self.reported.update(wake_values(cfg, self.wake_slots))
        return settings

    async def _refresh_wake(self) -> None:
        """Read the configuration again. The words on offer change when one is sent or removed: the
        catalog then gets the new options."""
        cfg = await self.client.get_voice_assistant_configuration(5)
        settings, wake = wake_settings(cfg)
        if wake != self.wake and self.model:
            from . import catalog
            catalog.upsert_from_entities(self.mgr.db, self.model, settings)
        self.wake, self.wake_slots = wake, len(settings)
        for key, value in wake_values(cfg, self.wake_slots).items():
            self._report(key, value)

    async def _poll_wake(self) -> None:
        while self.online:
            await asyncio.sleep(WAKE_POLL)
            try:
                await self._refresh_wake()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.debug("%s: wake word poll failed: %s", self.id, exc)

    def is_wake_key(self, key: str) -> bool:
        return bool(self.wake) and key in {WAKE_KEY.format(n) for n in range(1, self.wake_slots + 1)}

    async def set_wake(self, key: str, value: Any) -> bool:
        """Set one slot; the others keep what the device has now. The device saves the choice itself."""
        if not (self.online and self.client and self.is_wake_key(key)):
            return False
        slot = int(key.rsplit("_", 1)[1])
        current = [self.reported.get(WAKE_KEY.format(n), WAKE_NONE) for n in range(1, self.wake_slots + 1)]
        current[slot - 1] = str(value)
        if current[0] == WAKE_NONE or any(p != WAKE_NONE and p not in self.wake for p in current):
            return False
        ids = [self.wake[p] for p in current if p != WAKE_NONE]
        self.writes[key] = (value, time.monotonic())
        await self.client.set_voice_assistant_configuration(ids)
        self.reported[key] = str(value)
        self.mgr.emit({"type": "state", "device_id": self.id, "key": key, "value": str(value)})
        return True

    # --- the device's log --------------------------------------------------------------------
    def _subscribe_logs(self) -> None:
        """Take the device's log (what Home Assistant's ESPHome integration can show too) into the
        controller's buffer for this device (devlogs). Lines from before the subscription that the device
        kept come first."""
        level = devlogs.level_from_env()
        if level is None or self.client is None:
            return
        self.mgr.logs.mark(self.id, "the controller connected")
        try:
            self.stop_logs = self.client.subscribe_logs(self._on_log, log_level=level)
        except Exception as exc:  # noqa: BLE001
            log.info("%s: no log subscription: %s", self.id, exc)

    def _on_log(self, msg) -> None:
        self.mgr.logs.add(self.id, int(getattr(msg, "level", LogLevel.LOG_LEVEL_INFO)), msg.message)

    # --- states -------------------------------------------------------------------------------
    def _on_state(self, state) -> None:
        if isinstance(state, STATUS_STATES):
            name = self.by_status.get((getattr(state, "device_id", 0), state.key))
            if name is not None:
                value = status_value(state)
                if self.status.get(name, _MISSING) != value:
                    self.status[name] = value
                    self.mgr.emit({"type": "status", "device_id": self.id, "key": name, "value": value})
                return
        if not isinstance(state, STATE_TYPES) or getattr(state, "missing_state", False):
            return
        hit = self.by_entity.get((getattr(state, "device_id", 0), state.key))
        if hit is None:
            return
        key, kind = hit
        value = state.state
        if kind == "number":
            value = float(value)
        self._report(key, value)

    def _report(self, key: str, value: Any) -> None:
        old = self.reported.get(key, _MISSING)
        self.reported[key] = value
        if old is not _MISSING and reconcile.values_equal(old, value):
            return
        self.mgr.emit({"type": "state", "device_id": self.id, "key": key, "value": value})
        reconcile.handle_state(self.mgr, self.mgr.db, self.id, key, value)

    # --- commands -----------------------------------------------------------------------------
    def set_value(self, key: str, value: Any) -> bool:
        ent = self.keymap.get(key)
        if not (self.online and self.client and ent):
            return False
        k, kind, dev = ent
        if kind == "switch":
            self.client.switch_command(k, bool(value), device_id=dev)
        elif kind == "number":
            self.client.number_command(k, float(value), device_id=dev)
        elif kind == "select":
            self.client.select_command(k, str(value), device_id=dev)
        else:
            self.client.text_command(k, str(value), device_id=dev)
        self.writes[key] = (value, time.monotonic())
        return True

    def press(self, key: str) -> bool:
        ent = self.actions.get(key)
        if not (self.online and self.client and ent):
            return False
        self.client.button_command(ent[0], device_id=ent[2])
        return True

    def update(self, install: bool) -> bool:
        """Ask the device's update entity to install what it offers, or to look again."""
        ent = self.status_keys.get("firmware")
        if not (self.online and self.client and ent):
            return False
        self.client.update_command(ent[0], UpdateCommand.INSTALL if install else UpdateCommand.CHECK,
                                   device_id=ent[1])
        return True


_MISSING = object()


class DeviceManager:
    def __init__(self, db, on_event: Callable[[dict], None] | None = None, decrypt=None, encrypt=None):
        self.db = db
        self.on_event = on_event or (lambda e: None)
        self._decrypt, self._encrypt = decrypt, encrypt
        self.links: dict[str, DeviceLink] = {}
        self.logs = devlogs.DeviceLogs()
        # Run once a device is connected and reconciled (the wake word library's sync); errors are logged.
        self.after_connect: Callable[[str], Awaitable[Any]] | None = None
        self.hooks: set[asyncio.Task] = set()

    # --- secrets (A's module, resolved lazily) --------------------------------------------------
    def _dec(self, s: str) -> str:
        if self._decrypt:
            return self._decrypt(s)
        from . import secrets
        return secrets.decrypt(s)

    def _enc(self, s: str) -> str:
        if self._encrypt:
            return self._encrypt(s)
        from . import secrets
        return secrets.encrypt(s)

    # --- lifecycle ----------------------------------------------------------------------------
    async def start(self) -> None:
        for dev in self.db.list_devices():
            if dev.get("psk_enc") and not dev.get("pending"):
                await self._start_link(dev)

    async def stop(self) -> None:
        reconcile.cancel_pending()
        await asyncio.gather(*(l.stop() for l in self.links.values()), return_exceptions=True)
        self.links.clear()

    async def _start_link(self, dev: dict) -> None:
        if dev["id"] in self.links:
            return
        try:
            psk = self._dec(dev["psk_enc"])
        except Exception as exc:  # noqa: BLE001
            log.error("cannot decrypt PSK of %s: %s", dev["id"], exc)
            return
        link = DeviceLink(self, dev["id"], dev["host"], dev["port"], psk)
        self.links[dev["id"]] = link
        await link.start()

    async def add(self, host: str, port: int | None, psk: str) -> str:
        port = port or 6053
        for d in self.db.list_devices():
            if d["host"] == host and d["port"] == port:
                await self.adopt(d["id"], psk)
                return d["id"]
        device_id = f"host:{host}:{port}"
        self.db.upsert_device(device_id, host=host, port=port, psk_enc=self._enc(psk), pending=0)
        await self._start_link(self.db.get_device(device_id))
        self.emit_device(device_id)
        return device_id

    async def adopt(self, device_id: str, psk: str) -> None:
        dev = self.db.get_device(device_id)
        if dev is None:
            raise KeyError(device_id)
        await self.forget_link(device_id)
        self.db.upsert_device(device_id, psk_enc=self._enc(psk), pending=0)
        await self._start_link(self.db.get_device(device_id))
        self.emit_device(device_id)

    async def forget_link(self, device_id: str) -> None:
        link = self.links.pop(device_id, None)
        reconcile.cancel_pending(device_id)
        if link:
            await link.stop()

    async def remove(self, device_id: str) -> None:
        await self.forget_link(device_id)
        self.db.delete_device(device_id)
        self.logs.drop(device_id)
        self.emit({"type": "device", "device_id": device_id, "removed": True})

    async def update_address(self, device_id: str, host: str, port: int) -> None:
        """Discovery saw an adopted device at a new address: restart its link there."""
        dev = self.db.get_device(device_id)
        if dev is None or (dev["host"], dev["port"]) == (host, port):
            return
        self.db.upsert_device(device_id, host=host, port=port)
        if device_id in self.links:
            await self.forget_link(device_id)
            await self._start_link(self.db.get_device(device_id))

    # --- device info --------------------------------------------------------------------------
    def apply_info(self, link: DeviceLink, info, model: str) -> None:
        new_id = mac_to_id(info.mac_address) or link.id
        fields = dict(mac=new_id, name=info.name, friendly_name=info.friendly_name or None,
                      model=model, version=info.project_version or None)
        if new_id != link.id:
            old = link.id
            if self.db.get_device(new_id) is not None:
                self.db.delete_device(new_id)          # a discovered, never-adopted duplicate row
            self.db.rename_device_id(old, new_id)
            self.links.pop(old, None)
            link.id = new_id
            self.links[new_id] = link
            self.logs.rename(old, new_id)
            self.emit({"type": "device", "device_id": old, "removed": True, "renamed_to": new_id})
        self.db.upsert_device(link.id, **fields)

    # --- queries ------------------------------------------------------------------------------
    def snapshot(self) -> list[dict]:
        out = []
        for d in self.db.list_devices():
            link = self.links.get(d["id"])
            out.append({
                "id": d["id"], "mac": d["mac"], "name": d["friendly_name"] or d["name"] or d["id"],
                "model": d["model"], "version": d["version"], "ip": d["host"], "host": d["host"],
                "port": d["port"], "online": bool(link and link.online), "group_id": d["group_id"],
                # the first reconcile after connecting has run: until then a value changed on the
                # device is not drift yet, as that reconcile writes the desired one over it
                "reconciled": bool(link and link.online and link.reconciled),
                "pending": bool(d["pending"]), "drift_count": len(link.drift) if link else 0,
                "last_seen": d["last_seen"],
                "status": dict(link.status) if link and link.online else {},
            })
        return out

    def reported(self, device_id: str) -> dict[str, Any]:
        link = self.links.get(device_id)
        return dict(link.reported) if link else {}

    def has_key(self, device_id: str, key: str) -> bool:
        link = self.links.get(device_id)
        return bool(link and (key in link.keymap or link.is_wake_key(key)))

    def actions(self, device_id: str) -> list[dict]:
        link = self.links.get(device_id)
        return [{"key": k, "name": v[1]} for k, v in (link.actions.items() if link else [])]

    def is_online(self, device_id: str) -> bool:
        link = self.links.get(device_id)
        return bool(link and link.online)

    def wake_phrases(self, device_id: str) -> set[str] | None:
        """The wake words a connected device offers, by phrase; None when offline or without voice."""
        link = self.links.get(device_id)
        if not (link and link.online and link.wake):
            return None
        return set(link.wake)

    def wake_id(self, device_id: str, phrase: str) -> str | None:
        """The id of the wake word a connected device offers under phrase."""
        link = self.links.get(device_id)
        return link.wake.get(phrase) if link and link.online and link.wake else None

    def host_of(self, device_id: str) -> str:
        return self.links[device_id].host

    def status(self, device_id: str) -> dict[str, Any]:
        """The followed entities' last states (firmware, update_status, free_space); empty offline."""
        link = self.links.get(device_id)
        return dict(link.status) if link and link.online else {}

    async def update(self, device_id: str, install: bool) -> bool:
        link = self.links.get(device_id)
        return bool(link and link.update(install))

    def online_ids(self) -> list[str]:
        return [i for i, l in self.links.items() if l.online]

    # --- commands -----------------------------------------------------------------------------
    async def set_value(self, device_id: str, key: str, value: Any) -> bool:
        link = self.links.get(device_id)
        if link and link.is_wake_key(key):
            return await link.set_wake(key, value)
        return bool(link and link.set_value(key, value))

    async def press(self, device_id: str, key: str) -> bool:
        link = self.links.get(device_id)
        return bool(link and link.press(key))

    def has_action(self, device_id: str, name: str) -> bool:
        """Whether the device offers an ESPHome action (user service) by that name."""
        link = self.links.get(device_id)
        return bool(link and link.online and name in getattr(link, "services", {}))

    async def call_action(self, device_id: str, name: str, data: dict, timeout: float = 30.0) -> Any:
        """Run an action on the device and return its JSON answer (None if it has none). Raises
        RuntimeError with the device's message when it fails."""
        link = self.links.get(device_id)
        svc = getattr(link, "services", {}).get(name) if link else None
        if not (link and link.online and link.client and svc):
            raise RuntimeError(f"the device does not offer {name}")
        resp = await link.client.execute_service(svc, data, return_response=True, timeout=timeout)
        if resp is None:
            return None
        if not resp.success:
            raise RuntimeError(resp.error_message or f"{name} failed")
        return json.loads(resp.response_data) if resp.response_data else None

    async def refresh_wake(self, device_id: str) -> None:
        link = self.links.get(device_id)
        if link and link.online and link.wake:
            await link._refresh_wake()

    # --- reconcile/drift support --------------------------------------------------------------
    def recently_written(self, device_id: str, key: str, window: float, value: Any = _MISSING) -> bool:
        """True when a state for key is the echo of our own write: within the window and, when a
        value is given, equal to what we wrote. A different value inside the window is someone
        else's change (drift), not our echo."""
        link = self.links.get(device_id)
        w = link.writes.get(key) if link else None
        if w is None or time.monotonic() - w[1] >= window:
            return False
        return value is _MISSING or reconcile.values_equal(w[0], value)

    def is_reconciled(self, device_id: str) -> bool:
        link = self.links.get(device_id)
        return bool(link and link.reconciled)

    def mark_reconciled(self, device_id: str) -> None:
        if device_id in self.links:
            self.links[device_id].reconciled = True

    def drift(self, device_id: str) -> dict[str, dict]:
        link = self.links.get(device_id)
        return link.drift if link else {}

    def set_drift(self, device_id: str, key: str, info: dict) -> None:
        if device_id in self.links:
            self.links[device_id].drift[key] = {**info, "since": time.time()}

    def clear_drift(self, device_id: str, key: str) -> None:
        if device_id in self.links:
            self.links[device_id].drift.pop(key, None)

    # --- events -------------------------------------------------------------------------------
    def emit(self, event: dict) -> None:
        try:
            self.on_event(event)
        except Exception:  # noqa: BLE001
            log.exception("on_event failed")

    def emit_device(self, device_id: str) -> None:
        snap = next((s for s in self.snapshot() if s["id"] == device_id), None)
        if snap:
            self.emit({"type": "device", **snap, "device_id": device_id})
