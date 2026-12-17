"""The fleet's wake word library: words uploaded once, kept in DATA_DIR/wakewords, and installed on every
device that lacks one, when it connects (a new device included) and right after an upload.

A device has a word when its voice configuration offers the phrase (DeviceLink.wake). A word whose
phrase a built-in word already uses is hidden by the device, so it counts as there and is not sent again.
Words go only over the device's own install action (wake_word_install); a device without it is left out
rather than opened up through its setup page unasked. Removing a word from the library stops sending it;
devices that have it keep it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from . import wakeupload
from .wakeupload import WakeModel

log = logging.getLogger("techo5ctl.wakelib")

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
MAX_WORDS = 8                   # a device keeps up to 8 sent words (feature/setup)


def key_of(phrase: str) -> str:
    """The folder a phrase is kept under: lower case, accents dropped, anything else an underscore."""
    plain = unicodedata.normalize("NFKD", phrase.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:64]


@dataclass
class Word:
    key: str
    phrase: str
    json_name: str
    tflite_name: str
    size: int
    added_at: float

    def public(self) -> dict:
        return {"key": self.key, "phrase": self.phrase, "file": self.tflite_name, "size": self.size,
                "added_at": self.added_at}


class Library:
    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir) / "wakewords"

    def _dir(self, key: str) -> Path:
        if not KEY_RE.match(key):
            raise ValueError(f"not a wake word key: {key!r}")
        return self.root / key

    def list(self) -> list[Word]:
        words = []
        if self.root.is_dir():
            for d in sorted(self.root.iterdir()):
                try:
                    meta = json.loads((d / "word.json").read_text())
                    words.append(Word(key=d.name, phrase=meta["phrase"], json_name=meta["json_name"],
                                      tflite_name=meta["tflite_name"], size=(d / "model.tflite").stat().st_size,
                                      added_at=meta["added_at"]))
                except (OSError, ValueError, KeyError):
                    log.warning("wake word library: %s is not readable, skipped", d)
        return sorted(words, key=lambda w: w.added_at)

    def get(self, key: str) -> WakeModel | None:
        d = self._dir(key)
        try:
            meta = json.loads((d / "word.json").read_text())
            return WakeModel(phrase=meta["phrase"], manifest=(d / "manifest.json").read_bytes(),
                             model=(d / "model.tflite").read_bytes(), json_name=meta["json_name"],
                             tflite_name=meta["tflite_name"])
        except (OSError, ValueError, KeyError):
            return None

    def add(self, wm: WakeModel) -> Word:
        """Keep a word, replacing one with the same phrase. Refused past MAX_WORDS."""
        key = key_of(wm.phrase)
        if not key:
            raise wakeupload.UploadError("the wake word's phrase has no letters or digits")
        if key not in {w.key for w in self.list()} and len(self.list()) >= MAX_WORDS:
            raise wakeupload.UploadError(f"the library holds {MAX_WORDS} words, as many as a device keeps; "
                                         "remove one first")
        d = self._dir(key)
        tmp = self.root / f".{key}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        (tmp / "manifest.json").write_bytes(wm.manifest)
        (tmp / "model.tflite").write_bytes(wm.model)
        (tmp / "word.json").write_text(json.dumps({"phrase": wm.phrase, "json_name": wm.json_name,
                                                   "tflite_name": wm.tflite_name, "added_at": time.time()}))
        shutil.rmtree(d, ignore_errors=True)
        tmp.rename(d)
        return next(w for w in self.list() if w.key == key)

    def remove(self, key: str) -> bool:
        d = self._dir(key)
        if not d.is_dir():
            return False
        shutil.rmtree(d)
        return True


class Syncer:
    """Installs the library's missing words on a device: one run per device at a time."""

    def __init__(self, library: Library, offers: "wakeupload.Offers", port: int):
        self.library, self.offers, self.port = library, offers, port
        self._busy: set[str] = set()

    def missing(self, mgr, device_id: str) -> list[Word]:
        have = mgr.wake_phrases(device_id)
        if have is None:
            return []
        return [w for w in self.library.list() if w.phrase not in have]

    async def sync(self, mgr, device_id: str) -> dict:
        """Send this device every library word it lacks. Returns {"installed": [...], "failed": [...]}."""
        result: dict = {"installed": [], "failed": []}
        if device_id in self._busy or not mgr.is_online(device_id) \
                or not mgr.has_action(device_id, wakeupload.INSTALL_ACTION):
            return result
        words = self.missing(mgr, device_id)
        if not words:
            return result
        self._busy.add(device_id)
        try:
            host = mgr.host_of(device_id)
            hosts = await asyncio.to_thread(wakeupload.resolve_hosts, host)
            base = await asyncio.to_thread(wakeupload.base_url_for, host, self.port)
            for w in words:
                wm = self.library.get(w.key)
                if wm is None:
                    continue
                token = self.offers.add(wm, hosts)
                try:
                    answer = await wakeupload.install(mgr, device_id, base, token)
                    result["installed"].append({"key": w.key, "answer": answer})
                    log.info("wake word library: %r installed on %s: %s", w.phrase, device_id, answer)
                except wakeupload.UploadError as e:
                    result["failed"].append({"key": w.key, "error": str(e)})
                    log.warning("wake word library: %r not installed on %s: %s", w.phrase, device_id, e)
                finally:
                    self.offers.drop(token)
            if result["installed"]:
                await asyncio.sleep(1.0)
                try:
                    await mgr.refresh_wake(device_id)
                except Exception:  # noqa: BLE001
                    log.debug("wake word refresh after library sync failed for %s", device_id, exc_info=True)
        finally:
            self._busy.discard(device_id)
        return result
