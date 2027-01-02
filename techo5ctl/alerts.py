"""Offline alerts: when a device has been offline for a while, the controller calls a webhook, and again
when it is back.

The webhook is any http(s) address that takes a JSON POST; Home Assistant's own webhook trigger
(http://<ha>:8123/api/webhook/<id>) is the usual one, with an automation that sends the notification.
The body:

    {"event": "offline" | "online", "device_id": ..., "name": ..., "model": ..., "ip": ...,
     "offline_since": "2027-01-02T10:37:55+00:00", "minutes": 12, "message": "TECHO5 Dot 3 is offline ..."}

A device counts as offline from when its link dropped (last_seen), or from when the controller started if
that is later, so a restart of the controller does not alert for every device at once. Muted devices
(one that is unplugged on purpose) are left out. Which devices were alerted is kept in the database, so
an alert is not sent twice across a restart, and the "back online" goes out after one.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger("techo5ctl.alerts")

CONFIG_KEY, STATE_KEY = "alerts", "alerts_state"
DEFAULTS = {"webhook_url": "", "after_minutes": 10, "muted": []}
CHECK_EVERY = 30.0
MIN_MINUTES, MAX_MINUTES = 1, 7 * 24 * 60
TIMEOUT = 10.0


def check_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or len(url) > 2000:
        raise ValueError("the webhook has to be an http or https address")
    return url


def config(db) -> dict:
    cfg = {**DEFAULTS, **(db.get_system(CONFIG_KEY, {}) or {})}
    cfg["muted"] = [str(m) for m in cfg.get("muted") or []]
    return cfg


def set_config(db, data: dict) -> dict:
    """Validate and store what the dashboard sends; keys left out keep their value."""
    cfg = config(db)
    if "webhook_url" in data:
        cfg["webhook_url"] = check_url(data.get("webhook_url") or "")
    if "after_minutes" in data:
        try:
            n = int(data["after_minutes"])
        except (TypeError, ValueError):
            raise ValueError("after_minutes has to be a whole number") from None
        if not MIN_MINUTES <= n <= MAX_MINUTES:
            raise ValueError(f"after_minutes has to be between {MIN_MINUTES} and {MAX_MINUTES}")
        cfg["after_minutes"] = n
    if "muted" in data:
        if not isinstance(data["muted"], list):
            raise ValueError("muted has to be a list of device ids")
        cfg["muted"] = sorted({str(m) for m in data["muted"]})
    db.set_system(CONFIG_KEY, cfg)
    return cfg


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _name(d: dict) -> str:
    return d.get("friendly_name") or d.get("name") or d["id"]


class Watcher:
    """Checks every CHECK_EVERY seconds; `send` posts one event (a test swaps it)."""

    def __init__(self, db, mgr, emit=None, started_at: float | None = None):
        self.db, self.mgr = db, mgr
        self.emit = emit or (lambda ev: None)
        self.started_at = started_at if started_at is not None else time.time()
        self.last_error: str | None = None
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY)
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("offline alert check failed")

    def since(self, d: dict) -> float:
        return max(d.get("last_seen") or 0.0, self.started_at)

    def offline(self, now: float | None = None) -> list[dict]:
        """Every adopted device that is offline now, with how long and whether it was alerted."""
        now = now or time.time()
        cfg, state = config(self.db), self.db.get_system(STATE_KEY, {}) or {}
        out = []
        for d in self.db.list_devices():
            if d.get("pending") or self.mgr.is_online(d["id"]):
                continue
            since = self.since(d)
            out.append({"id": d["id"], "name": _name(d), "since": since, "minutes": int((now - since) // 60),
                        "alerted": d["id"] in state, "muted": d["id"] in cfg["muted"]})
        return out

    def payload(self, event: str, d: dict, since: float, now: float) -> dict:
        minutes = int((now - since) // 60)
        name = _name(d)
        if event == "offline":
            msg = f"{name} is offline, for {minutes} min now."
        elif event == "online":
            msg = f"{name} is back online, after {minutes} min."
        else:
            msg = f"A test from the TECHO5 controller for {name}."
        return {"event": event, "device_id": d["id"], "name": name, "model": d.get("model"), "ip": d.get("host"),
                "offline_since": _iso(since), "minutes": minutes, "message": msg}

    async def send(self, url: str, body: dict) -> None:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as s:
            async with s.post(url, json=body, allow_redirects=False) as r:
                if r.status >= 300:
                    raise RuntimeError(f"the webhook answered {r.status}")

    async def _post(self, url: str, body: dict) -> bool:
        try:
            await self.send(url, body)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{_iso(time.time())}: {body['event']} for {body['name']}: {exc}"
            log.warning("offline alert not sent: %s", self.last_error)
            return False
        self.last_error = None
        log.info("offline alert sent: %s", body["message"])
        return True

    async def check(self, now: float | None = None) -> None:
        now = now or time.time()
        cfg = config(self.db)
        url = cfg["webhook_url"]
        state: dict = dict(self.db.get_system(STATE_KEY, {}) or {})
        changed = False
        for d in self.db.list_devices():
            did = d["id"]
            if d.get("pending"):
                continue
            if self.mgr.is_online(did):
                if did in state:
                    since = float(state[did])
                    if not url or await self._post(url, self.payload("online", d, since, now)):
                        state.pop(did)
                        changed = True
                        self.emit({"type": "alert", "event": "online", "device_id": did})
                continue
            since = self.since(d)
            if did in state or did in cfg["muted"] or not url or now - since < cfg["after_minutes"] * 60:
                continue
            if await self._post(url, self.payload("offline", d, since, now)):
                state[did] = since
                changed = True
                self.emit({"type": "alert", "event": "offline", "device_id": did})
        # Forgotten devices: nothing more to say about them.
        known = {d["id"] for d in self.db.list_devices()}
        for did in [k for k in state if k not in known]:
            state.pop(did)
            changed = True
        if changed:
            self.db.set_system(STATE_KEY, state)

    async def test(self, device: dict | None = None) -> None:
        url = config(self.db)["webhook_url"]
        if not url:
            raise ValueError("set a webhook first")
        d = device or {"id": "test", "name": "a test device"}
        now = time.time()
        if not await self._post(url, self.payload("test", d, now, now)):
            raise RuntimeError(self.last_error or "not sent")
