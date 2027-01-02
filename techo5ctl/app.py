"""Entry point: config from env, DB, DeviceManager, web app."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from aiohttp import web

from . import auth, secrets, sqlite_import
from .api import build_app
from .db import Database

VERSION = os.environ.get("TECHO5CTL_VERSION", "dev")
log = logging.getLogger("techo5ctl")


def _make_manager(db, on_event=None):
    try:
        from .devices import DeviceManager
        return DeviceManager(db, on_event, decrypt=secrets.decrypt, encrypt=secrets.encrypt)
    except Exception:  # noqa: BLE001
        log.exception("device manager unavailable; starting without device link")
        return None


def _make_discovery(db, mgr):
    try:
        from .discovery import Discovery
        return Discovery(db, lambda ev: mgr.on_event(ev), mgr.update_address)
    except Exception:  # noqa: BLE001
        log.exception("discovery unavailable")
        return None


async def run() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    data_dir = Path(os.environ.get("DATA_DIR", "/app/data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    secrets.init(data_dir)
    db = Database.from_env()
    sqlite_import.maybe_import(db, data_dir / "techo5ctl.db")
    auth.bootstrap(db, os.environ.get("ADMIN_PASSWORD") or None)
    mgr = _make_manager(db)
    host, port = os.environ.get("WEB_HOST", "0.0.0.0"), int(os.environ.get("WEB_PORT", "8790"))
    app = build_app(db, mgr, version=VERSION, ha_storage=os.environ.get("HA_STORAGE") or None, web_port=port, data_dir=data_dir,
                    frame_ancestors=os.environ.get("FRAME_ANCESTORS") or None,
                    ingress_token=os.environ.get("INGRESS_TOKEN") or None, background=True)
    if app["ingress_token"]:
        log.info("INGRESS_TOKEN set: requests with it are signed in as their Home Assistant user")
    discovery = _make_discovery(db, mgr) if mgr is not None and os.environ.get("DISCOVERY", "1") != "0" else None
    if mgr is not None:
        await mgr.start()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    if discovery is not None:
        await discovery.start()
    log.info("techo5ctl %s listening on %s:%s", VERSION, host, port)
    try:
        await asyncio.Event().wait()
    finally:
        if discovery is not None:
            await discovery.stop()
        if mgr is not None:
            await mgr.stop()
        await runner.cleanup()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
