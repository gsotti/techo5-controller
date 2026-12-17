"""Read ESPHome Noise PSKs from Home Assistant's .storage/core.config_entries (HA_STORAGE dir)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path


def _mac(unique_id: str | None) -> str | None:
    m = re.sub(r"[^0-9a-f]", "", (unique_id or "").lower())
    return m if len(m) == 12 else None


def read_entries(storage: str | os.PathLike | None = None) -> list[dict]:
    """[{title, host, port, mac, name, psk}] for ESPHome entries that carry a noise_psk."""
    storage = storage or os.environ.get("HA_STORAGE")
    if not storage:
        return []
    path = Path(storage) / "core.config_entries"
    if not path.is_file():
        path = Path(storage) / ".storage" / "core.config_entries"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    out = []
    for e in data.get("data", {}).get("entries", []):
        if e.get("domain") != "esphome":
            continue
        d = e.get("data") or {}
        if not d.get("noise_psk") or not d.get("host"):
            continue
        out.append({"title": e.get("title") or d.get("device_name") or d["host"], "host": d["host"],
                    "port": d.get("port") or 6053, "mac": _mac(e.get("unique_id")),
                    "name": d.get("device_name"), "psk": d["noise_psk"]})
    return out


def match(entries: list[dict], devices: list[dict]) -> list[dict]:
    """Entries annotated with device_id: matched by MAC (unique_id) first, then by host."""
    by_mac = {d["mac"]: d["id"] for d in devices if d.get("mac")}
    by_host = {d["host"]: d["id"] for d in devices if d.get("host")}
    return [{**e, "device_id": by_mac.get(e["mac"]) if e["mac"] in by_mac else by_host.get(e["host"])}
            for e in entries]


def psk_for(entries: list[dict], device: dict) -> str | None:
    for e in match(entries, [device]):
        if e["device_id"]:
            return e["psk"]
    return None
