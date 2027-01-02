"""Settings backups of the devices, and restoring them, through the device's setup page.

TECHO5 hands its settings over as a file on the setup page (echod internal/feature/setup/settingsfile.go,
GET /setup/settings.json) and takes one back (POST /setup/restore: looked at first, then applied with
apply=yes, after which the daemon restarts). The file leaves out every secret (keys, tokens, passwords,
the settings lock's PIN) and what is only that device's own (config.Export); restored, a device keeps its
own secrets for the servers they were for. The controller gets in as it does to send a wake word: it opens
the setup page for a moment and lets itself in from the API link (wakeupload.setup_session).

Backups are kept in the database, encrypted like the PSKs. A backup can be restored onto any device, the
one it came from or its replacement; the device says what the file would change before anything is
applied. Automatic backups run once a day per device (every_hours, in Settings); a backup equal to the newest
one only marks that one as still current. The newest `keep` automatic ones per device stay, manual ones
until they are deleted.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

import aiohttp

from . import secrets, wakeupload

log = logging.getLogger("techo5ctl.backups")

CONFIG_KEY = "backups"
DEFAULTS = {"auto": True, "every_hours": 24, "keep": 14}
MAX_FILE = 4 << 20              # well above echod's maxSettings
FIRST_RUN_AFTER = 300.0
CHECK_EVERY = 600.0
LET_IN = "setup_let_in"


class BackupError(Exception):
    """Something to tell the user: what a device answered, or why it could not be reached."""


def config(db) -> dict:
    return {**DEFAULTS, **(db.get_system(CONFIG_KEY, {}) or {})}


def set_config(db, data: dict) -> dict:
    cfg = config(db)
    if "auto" in data:
        cfg["auto"] = bool(data["auto"])
    for key, lo, hi in (("every_hours", 1, 24 * 30), ("keep", 1, 365)):
        if key in data:
            try:
                n = int(data[key])
            except (TypeError, ValueError):
                raise ValueError(f"{key} has to be a whole number") from None
            if not lo <= n <= hi:
                raise ValueError(f"{key} has to be between {lo} and {hi}")
            cfg[key] = n
    db.set_system(CONFIG_KEY, cfg)
    return cfg


def parse_file(data: bytes) -> dict:
    """The settings file's header (echod config.File); raises BackupError if it is not one."""
    try:
        f = json.loads(data)
    except ValueError:
        raise BackupError("the device's answer is not a settings file") from None
    if not isinstance(f, dict) or "settings" not in f:
        raise BackupError("the device's answer is not a settings file")
    return {"model": f.get("model") or None, "software": f.get("software") or None}


# --- the device's setup page ------------------------------------------------------------------------
async def export(mgr, device_id: str, host: str, port: int = wakeupload.WEB_PORT) -> bytes:
    try:
        async with wakeupload.setup_session(mgr, device_id, host, port) as (s, base, _token, ssl):
            r = await s.get(base + "/setup/settings.json", ssl=ssl, allow_redirects=False)
            if r.status != 200:
                raise BackupError(f"the setup page answered {r.status} for the settings file")
            body = bytearray()
            async for chunk in r.content.iter_chunked(1 << 16):     # read() of a stream gives one chunk
                body += chunk
                if len(body) > MAX_FILE:
                    raise BackupError("the settings file is larger than expected")
            body = bytes(body)
    except wakeupload.UploadError as e:
        raise BackupError(str(e)) from e
    parse_file(body)
    return body


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def parse_preview(page: str) -> dict:
    """What the device's "restore?" page says: each list with what stands before it, and the notes."""
    lists = [{"title": _text(a or b), "items": [_text(i) for i in re.findall(r"<li>(.*?)</li>", ul, re.S)]}
             for a, b, ul in re.findall(r"(?:<legend>(.*?)</legend>|<p>(.*?)</p>)\s*<ul>(.*?)</ul>", page, re.S)]
    notes = [_text(n) for n in re.findall(r'<p class="note">(.*?)</p>', page, re.S)]
    return {"lists": lists, "notes": notes}


def _problem(r) -> str | None:
    """A redirect back to the setup page with ?problem=: the device's refusal."""
    loc = r.headers.get("Location", "")
    if r.status in (301, 302, 303, 307, 308):
        q = parse_qs(urlsplit(loc).query)
        return (q.get("problem") or [f"the setup page sent the controller to {loc or 'another page'}"])[0]
    return None


async def restore(mgr, device_id: str, host: str, data: bytes, apply: bool,
                  port: int = wakeupload.WEB_PORT) -> dict:
    """Show the file to the device. Without apply, return what it would change ({"lists", "notes"});
    with apply, have it applied as well (the daemon restarts): {"applied": True, ...}."""
    try:
        async with wakeupload.setup_session(mgr, device_id, host, port) as (s, base, token, ssl):
            form = aiohttp.FormData()
            form.add_field("token", token)
            form.add_field("file", data, filename="techo5-settings.json", content_type="application/json")
            r = await s.post(base + "/setup/restore", data=form, ssl=ssl, allow_redirects=False)
            problem = _problem(r)
            if problem:
                raise BackupError(problem)
            page = await r.text()
            if r.status != 200:
                raise BackupError(_text(page)[:300] or f"the setup page answered {r.status}")
            preview = parse_preview(page)
            if not apply:
                return preview
            r = await s.post(base + "/setup/restore", data={"token": token, "apply": "yes"}, ssl=ssl,
                             allow_redirects=False)
            problem = _problem(r)
            if problem:
                raise BackupError(problem)
            if r.status != 200:
                raise BackupError(f"the setup page answered {r.status} when applying")
            return {**preview, "applied": True}
    except wakeupload.UploadError as e:
        raise BackupError(str(e)) from e


# --- the store ---------------------------------------------------------------------------------------
def _row(r) -> dict:
    d = dict(r)
    d.pop("data_enc", None)
    return d


def list_backups(db, device_id: str | None = None) -> list[dict]:
    sql = ("SELECT id, device_id, device_name, model, software, taken_at, confirmed_at, reason, sha256, size "
           "FROM backups" + (" WHERE device_id=?" if device_id else "") + " ORDER BY taken_at DESC")
    return [_row(r) for r in db.q(sql, (device_id,) if device_id else ())]


def get_backup(db, backup_id: int) -> tuple[dict, bytes] | None:
    rows = db.q("SELECT * FROM backups WHERE id=?", (backup_id,))
    if not rows:
        return None
    return _row(rows[0]), secrets.decrypt(rows[0]["data_enc"]).encode()


def delete_backup(db, backup_id: int) -> bool:
    return bool(db.q("DELETE FROM backups WHERE id=? RETURNING id", (backup_id,)))


def store(db, device: dict, data: bytes, reason: str, keep: int) -> dict:
    """Keep data as the device's newest backup; an equal one only gets confirmed again. Returns the row,
    with "unchanged": True when nothing new was kept."""
    head = parse_file(data)
    sha = hashlib.sha256(data).hexdigest()
    now = time.time()
    did = device["id"]
    with db.tx():
        last = db.q("SELECT id, sha256 FROM backups WHERE device_id=? ORDER BY taken_at DESC LIMIT 1", (did,))
        if last and last[0]["sha256"] == sha:
            db.x("UPDATE backups SET confirmed_at=? WHERE id=?", (now, last[0]["id"]))
            row = db.q("SELECT * FROM backups WHERE id=?", (last[0]["id"],))[0]
            return {**_row(row), "unchanged": True}
        row = db.q("INSERT INTO backups (device_id, device_name, model, software, taken_at, confirmed_at, reason, "
                   "sha256, size, data_enc) VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING *",
                   (did, device.get("friendly_name") or device.get("name") or did, head["model"] or device.get("model"),
                    head["software"] or device.get("version"), now, now, reason, sha, len(data),
                    secrets.encrypt(data.decode())))[0]
        db.x("DELETE FROM backups WHERE device_id=? AND reason='auto' AND id NOT IN "
             "(SELECT id FROM backups WHERE device_id=? AND reason='auto' ORDER BY taken_at DESC LIMIT ?)",
             (did, did, keep))
    return {**_row(row), "unchanged": False}


class Backups:
    """Takes backups, by hand and on a schedule; one at a time per device."""

    def __init__(self, db, mgr, port: int = wakeupload.WEB_PORT):
        self.db, self.mgr, self.port = db, mgr, port
        self.errors: dict[str, dict] = {}       # device id -> {"at", "error"} of the last failed try
        self._busy: set[str] = set()
        self.task: asyncio.Task | None = None

    def can(self, device_id: str) -> bool:
        return self.mgr is not None and self.mgr.is_online(device_id) and \
            any(a["key"] == LET_IN for a in self.mgr.actions(device_id))

    async def take(self, device_id: str, reason: str = "manual") -> dict:
        device = self.db.get_device(device_id)
        if device is None:
            raise BackupError("no such device")
        if not self.can(device_id):
            raise BackupError("the device is offline, or its firmware cannot let the controller in (setup_let_in)")
        if device_id in self._busy:
            raise BackupError("a backup or restore of this device is running already")
        self._busy.add(device_id)
        try:
            data = await export(self.mgr, device_id, self.mgr.host_of(device_id), self.port)
            row = await asyncio.to_thread(store, self.db, device, data, reason, config(self.db)["keep"])
        except BackupError as e:
            self.errors[device_id] = {"at": time.time(), "error": str(e)}
            raise
        finally:
            self._busy.discard(device_id)
        self.errors.pop(device_id, None)
        log.info("backup of %s: %s", device_id, "unchanged" if row["unchanged"] else f"kept ({row['size']} bytes)")
        return row

    async def restore(self, device_id: str, data: bytes, apply: bool) -> dict:
        if not self.can(device_id):
            raise BackupError("the device is offline, or its firmware cannot let the controller in (setup_let_in)")
        if device_id in self._busy:
            raise BackupError("a backup or restore of this device is running already")
        self._busy.add(device_id)
        try:
            return await restore(self.mgr, device_id, self.mgr.host_of(device_id), data, apply, self.port)
        finally:
            self._busy.discard(device_id)

    # --- the schedule ----------------------------------------------------------------------------
    def due(self, now: float | None = None) -> list[str]:
        cfg = config(self.db)
        if not cfg["auto"] or self.mgr is None:
            return []
        now = now or time.time()
        newest = {r["device_id"]: r["confirmed_at"] for r in
                  self.db.q("SELECT device_id, MAX(confirmed_at) AS confirmed_at FROM backups GROUP BY device_id")}
        out = []
        for did in self.mgr.online_ids():
            failed = self.errors.get(did)
            if failed and now - failed["at"] < 3600:      # a failed try waits an hour
                continue
            if now - newest.get(did, 0) >= cfg["every_hours"] * 3600 and self.can(did):
                out.append(did)
        return out

    async def run_due(self) -> None:
        for did in self.due():
            try:
                await self.take(did, "auto")
            except BackupError as e:
                log.warning("automatic backup of %s failed: %s", did, e)

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()

    async def _run(self) -> None:
        await asyncio.sleep(FIRST_RUN_AFTER)
        while True:
            try:
                await self.run_due()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("automatic backups failed")
            await asyncio.sleep(CHECK_EVERY)
