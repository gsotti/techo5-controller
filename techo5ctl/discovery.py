"""mDNS discovery of TECHO5 devices.

TECHO5 advertises _esphomelib._tcp with TXT: friendly_name, version (the ESPHome release, not the
TECHO5 one), mac (lower-case, no colons), platform=echolocal, board (codename), network,
api_encryption / api_encryption_supported / api_provisioning. There is no project_name TXT.
The Dot's own .local resolution is broken, so the IP address is stored, never the hostname.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Awaitable, Callable

from zeroconf import IPVersion, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

log = logging.getLogger("techo5ctl.discovery")

SERVICE_TYPES = ["_esphomelib._tcp.local.", "_techo5._tcp.local."]
_MAC = re.compile(r"^[0-9a-f]{12}$")


def parse_service(properties: dict, addresses: list[str], port: int) -> dict | None:
    """Pure filter+parse. Returns {id, mac, host, port, name, model} or None if not a TECHO5."""
    txt = {(k.decode() if isinstance(k, bytes) else k): (v.decode(errors="replace") if isinstance(v, bytes) else (v or ""))
           for k, v in properties.items()}
    if txt.get("platform") != "echolocal" and "techo5" not in txt.get("project_name", "").lower():
        return None
    mac = re.sub(r"[^0-9a-f]", "", txt.get("mac", "").lower())
    if not _MAC.match(mac) or not addresses:
        return None
    return {"id": mac, "mac": mac, "host": addresses[0], "port": port or 6053,
            "friendly_name": txt.get("friendly_name") or None, "model": (txt.get("board") or "").lower() or None,
            "encrypted": "api_encryption" in txt}


class Discovery:
    def __init__(self, db, on_event: Callable[[dict], None] | None = None,
                 on_address: Callable[[str, str, int], Awaitable[None]] | None = None):
        """on_address(device_id, host, port) is awaited for devices already in the database."""
        self.db = db
        self.on_event = on_event or (lambda e: None)
        self.on_address = on_address
        self.azc: AsyncZeroconf | None = None
        self.browser: AsyncServiceBrowser | None = None
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        # MDNS_INTERFACES: comma-separated local IPs to browse on (e.g. the LAN address). On a host
        # with VPN interfaces (NetBird wt0) zeroconf's sends there fail with ENOKEY and spam the log.
        ifs = [i.strip() for i in os.environ.get("MDNS_INTERFACES", "").split(",") if i.strip()]
        self.azc = AsyncZeroconf(interfaces=ifs, ip_version=IPVersion.V4Only) if ifs else AsyncZeroconf()
        self.browser = AsyncServiceBrowser(self.azc.zeroconf, SERVICE_TYPES, handlers=[self._handler])

    async def stop(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        if self.browser:
            await self.browser.async_cancel()
        if self.azc:
            await self.azc.async_close()

    def _handler(self, zeroconf, service_type, name, state_change) -> None:
        if state_change is ServiceStateChange.Removed:
            return
        task = asyncio.get_running_loop().create_task(self._resolve(service_type, name))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _resolve(self, service_type: str, name: str) -> None:
        assert self.azc
        info = AsyncServiceInfo(service_type, name)
        if not await info.async_request(self.azc.zeroconf, 3000):
            return
        await self.handle(info.properties, info.parsed_addresses(IPVersion.V4Only), info.port)

    async def handle(self, properties: dict, addresses: list[str], port: int) -> None:
        svc = parse_service(properties, addresses, port)
        if svc is None:
            return
        existing = self.db.get_device(svc["id"])
        if existing is None:
            self.db.upsert_device(svc["id"], mac=svc["mac"], host=svc["host"], port=svc["port"],
                                  friendly_name=svc["friendly_name"], model=svc["model"], pending=1)
            self.on_event({"type": "device", "device_id": svc["id"], "pending": True, "host": svc["host"],
                           "ip": svc["host"], "model": svc["model"], "name": svc["friendly_name"] or svc["id"]})
        elif (existing["host"], existing["port"]) != (svc["host"], svc["port"]):
            if self.on_address:
                await self.on_address(svc["id"], svc["host"], svc["port"])
            else:
                self.db.upsert_device(svc["id"], host=svc["host"], port=svc["port"])
