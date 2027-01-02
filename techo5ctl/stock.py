"""The backups an installer made of a device before TECHO5 went on it: Fire OS's partitions, the way back to
Amazon's software (and the speaker tuning, the Home Assistant key). They sit on whichever computer ran the
installer; this keeps a copy per device, so a lost laptop does not lose the way back.

They are uploaded (a folder, or a .tar/.tar.gz/.zip of one) and kept as they came, one file per file,
encrypted in 1 MiB chunks with AES-GCM under a key derived from data/secret.key: they hold each unit's own
keys and calibration. What the upload names (the folder, the files, their sizes and SHA-256) goes in the
database (table stock_backups). The controller only keeps and gives them back; putting one back on a unit
is a job for the installer's documented way back, with the unit in TWRP or fastboot.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import struct
import tarfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterator

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import secrets

CHUNK = 1 << 20
MAX_FILES = 512
MAX_TOTAL = 16 << 30          # the largest Show backups are about 4 GB
MAX_NOTE = 2000
SPARE = 512 << 20             # what has to stay free on the disk after an upload
MAGIC = b"T5STOCK1"
_NAME = re.compile(r"^[A-Za-z0-9._+@=-][A-Za-z0-9._+@= -]{0,127}$")


class StockError(Exception):
    pass


# --- paths -----------------------------------------------------------------------------------------
def clean_path(name: str) -> str:
    """A relative path as the upload names it, refused if it leaves its folder or has odd parts."""
    name = (name or "").replace("\\", "/").strip("/")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or len(parts) > 8:
        raise StockError(f"an odd file name in the upload: {name[:80]!r}")
    for p in parts:
        if p == ".." or not _NAME.match(p):
            raise StockError(f"an odd file name in the upload: {name[:80]!r}")
    return "/".join(parts)


def strip_common(paths: list[str]) -> tuple[str, list[str]]:
    """Drops a leading backups/ and the one folder every path is in (the unit's serial, as the installers
    name it). Returns that folder's name ("" when there is none) and the paths under it."""
    split = [p.split("/") for p in paths]
    if split and all(len(s) > 1 and s[0] == "backups" for s in split):
        split = [s[1:] for s in split]
    label = ""
    if split and all(len(s) > 1 for s in split) and len({s[0] for s in split}) == 1:
        label = split[0][0]
        split = [s[1:] for s in split]
    return label, ["/".join(s) for s in split]


# --- encryption ------------------------------------------------------------------------------------
def _aead() -> AESGCM:
    return AESGCM(secrets.stream_key(b"stock backups"))


class Sealer:
    """Writes one file encrypted: MAGIC, an 8-byte random prefix, then per chunk its length (4 bytes) and
    AES-GCM of it. The nonce is the prefix and the chunk's number; the last chunk is sealed as the last,
    so a file cut short or chunks reordered do not decrypt."""

    def __init__(self, out: BinaryIO):
        self.out, self.aead = out, _aead()
        self.prefix, self.n, self.buf = os.urandom(8), 0, bytearray()
        self.size, self.sha = 0, hashlib.sha256()
        out.write(MAGIC + self.prefix)

    def _seal(self, data: bytes, last: bool) -> None:
        nonce = self.prefix + struct.pack(">I", self.n)
        ct = self.aead.encrypt(nonce, data, b"last" if last else b"more")
        self.out.write(struct.pack(">I", len(ct)) + ct)
        self.n += 1

    def write(self, data: bytes) -> None:
        self.size += len(data)
        self.sha.update(data)
        self.buf += data
        while len(self.buf) > CHUNK:
            self._seal(bytes(self.buf[:CHUNK]), False)
            del self.buf[:CHUNK]

    def close(self) -> dict:
        self._seal(bytes(self.buf), True)
        self.buf = bytearray()
        return {"size": self.size, "sha256": self.sha.hexdigest()}


def unseal(path: Path) -> Iterator[bytes]:
    aead = _aead()
    with open(path, "rb") as f:
        head = f.read(len(MAGIC) + 8)
        if head[:len(MAGIC)] != MAGIC:
            raise StockError("not a stored backup file")
        prefix, n, last = head[len(MAGIC):], 0, False
        while not last:
            ln = f.read(4)
            if len(ln) != 4:
                raise StockError("a stored backup file is cut short")
            ct = f.read(struct.unpack(">I", ln)[0])
            nonce = prefix + struct.pack(">I", n)
            try:
                plain = aead.decrypt(nonce, ct, b"more")
            except Exception:
                try:
                    plain, last = aead.decrypt(nonce, ct, b"last"), True
                except Exception:
                    raise StockError("a stored backup file does not decrypt (changed, or another secret.key)")
            n += 1
            yield plain
        if f.read(1):
            raise StockError("a stored backup file has more after its end")


# --- what a backup is --------------------------------------------------------------------------------
def check_sums(files: list[dict], sums_text: str | None) -> str | None:
    """SHA256SUMS beside the files, as the Show's installer writes it: "ok", "mismatch: <names>" or None."""
    if not sums_text:
        return None
    have = {f["path"]: f["sha256"] for f in files}
    bad, seen = [], 0
    for line in sums_text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line.strip())
        if not m:
            continue
        name = m.group(2).strip()
        for path, sha in have.items():
            if path == name or path.endswith("/" + name):
                seen += 1
                if sha != m.group(1).lower():
                    bad.append(name)
                break
        else:
            bad.append(name + " (missing)")
    if bad:
        return "mismatch: " + ", ".join(bad[:10])
    return "ok" if seen else None


def describe(files: list[dict]) -> list[str]:
    """What the upload looks like it holds, for the dashboard."""
    names = {PurePosixPath(f["path"]).name for f in files}
    notes = []
    if {"p20-boot.img", "p21-system.img"} <= names:
        notes.append("Fire OS's boot and system (Show 8 2nd gen): the way back to Fire OS")
    elif "p21-system.img" in names:
        notes.append("Fire OS's system (Show 8 2nd gen)")
    if {"boot_a.img", "boot_b.img"} & names:
        notes.append("the boot slots as the installer found them")
    if "preloader.img" in names or any(n.endswith("-lk.img") or n.startswith("lk") for n in names):
        notes.append("the bootloader partitions: keep them, but never write them back by hand")
    if "home-assistant.key" in names:
        notes.append("the Home Assistant key")
    return notes


def _public(row) -> dict:
    files = row["files"] if not isinstance(row["files"], str) else json.loads(row["files"])
    return {"id": row["id"], "device_id": row["device_id"], "device_name": row["device_name"], "model": row["model"],
            "label": row["label"], "note": row["note"], "uploaded_at": row["uploaded_at"],
            "uploaded_by": row["uploaded_by"], "total": row["total"], "sums": row["sums"],
            "files": [{"path": f["path"], "size": f["size"], "sha256": f["sha256"]} for f in files],
            "holds": describe(files)}


# --- the store -------------------------------------------------------------------------------------
class Store:
    def __init__(self, db, data_dir: str | Path):
        self.db = db
        self.dir = Path(data_dir) / "stock"

    def _incoming(self) -> Path:
        d = self.dir / ".incoming"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        return d

    def room_for(self, size: int) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        free = shutil.disk_usage(self.dir).free
        if size > MAX_TOTAL:
            raise StockError(f"larger than {MAX_TOTAL >> 30} GB")
        if size + SPARE > free:
            raise StockError(f"not enough room on the controller's disk: {free >> 20} MB free, "
                             f"{(size + SPARE) >> 20} MB needed")

    def begin(self) -> "Upload":
        return Upload(self)

    def list(self, device_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM stock_backups" + (" WHERE device_id=?" if device_id else "") + " ORDER BY uploaded_at DESC"
        return [_public(r) for r in self.db.q(sql, (device_id,) if device_id else ())]

    def get(self, sid: int) -> dict | None:
        rows = self.db.q("SELECT * FROM stock_backups WHERE id=?", (sid,))
        return _public(rows[0]) if rows else None

    def _stored(self, sid: int) -> list[dict]:
        rows = self.db.q("SELECT files FROM stock_backups WHERE id=?", (sid,))
        if not rows:
            raise StockError("no such backup")
        f = rows[0]["files"]
        return f if not isinstance(f, str) else json.loads(f)

    def open_file(self, sid: int, path: str) -> Iterator[bytes]:
        for f in self._stored(sid):
            if f["path"] == path:
                return unseal(self.dir / str(sid) / f["blob"])
        raise StockError("no such file in that backup")

    def tar(self, sid: int, out) -> None:
        """Writes the backup as an uncompressed tar, laid out as the installer left it
        (backups/<label>/...), to out (anything with write)."""
        meta = self.get(sid)
        top = "backups/" + (meta["label"] or f"device-{sid}")
        with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as t:
            for f in self._stored(sid):
                info = tarfile.TarInfo(f"{top}/{f['path']}")
                info.size, info.mtime, info.mode = f["size"], int(meta["uploaded_at"]), 0o600
                t.addfile(info, _Reader(unseal(self.dir / str(sid) / f["blob"])))

    def delete(self, sid: int) -> bool:
        gone = bool(self.db.q("DELETE FROM stock_backups WHERE id=? RETURNING id", (sid,)))
        shutil.rmtree(self.dir / str(sid), ignore_errors=True)
        return gone


class _Reader(io.RawIOBase):
    """A file-like view of unseal(), for tarfile.addfile."""

    def __init__(self, chunks: Iterator[bytes]):
        self.chunks, self.buf = chunks, b""

    def readable(self) -> bool:
        return True

    def read(self, n: int = -1) -> bytes:
        while n < 0 or len(self.buf) < n:
            try:
                self.buf += next(self.chunks)
            except StopIteration:
                break
        if n < 0:
            out, self.buf = self.buf, b""
        else:
            out, self.buf = self.buf[:n], self.buf[n:]
        return out


class Upload:
    """One backup coming in: add files (or an archive of them), then finish() or abort()."""

    def __init__(self, store: Store):
        self.store = store
        self.work = Path(os.path.realpath(store._incoming())) / os.urandom(8).hex()
        self.work.mkdir(mode=0o700)
        self.files: list[dict] = []
        self.total = 0
        self.sums: str | None = None

    def _sealer_for(self, name: str) -> tuple[str, "Sealer", BinaryIO]:
        path = clean_path(name)
        if any(f["path"] == path for f in self.files):
            raise StockError(f"{path} is in the upload twice")
        if len(self.files) >= MAX_FILES:
            raise StockError(f"more than {MAX_FILES} files")
        blob = f"{len(self.files):04d}.bin"
        out = open(self.work / blob, "wb")
        return path, Sealer(out), out

    def _done(self, path: str, sealer: Sealer, out: BinaryIO) -> None:
        info = sealer.close()
        out.close()
        self.files.append({"path": path, "blob": f"{len(self.files):04d}.bin", **info})

    def _grow(self, n: int) -> None:
        self.total += n
        if self.total > MAX_TOTAL:
            raise StockError(f"larger than {MAX_TOTAL >> 30} GB")

    def open(self, name: str) -> "_FileIn":
        path, sealer, out = self._sealer_for(name)
        return _FileIn(self, path, sealer, out)

    def add_archive(self, path: Path, filename: str) -> None:
        """Unpacks a .zip or a .tar(.gz/.xz/.bz2) into the upload, file by file; only regular files."""
        low = filename.lower()
        if low.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                for i in z.infolist():
                    if i.is_dir():
                        continue
                    if (i.external_attr >> 16) & 0o170000 == 0o120000:
                        raise StockError(f"{i.filename} is a link; only files are kept")
                    with z.open(i) as src, self.open(i.filename) as dst:
                        while chunk := src.read(CHUNK):
                            dst.write(chunk)
            return
        try:
            t = tarfile.open(path, mode="r:*")
        except tarfile.TarError:
            raise StockError("send a folder, a .zip or a .tar(.gz) of the backup folder")
        with t:
            for m in t:
                if m.isdir():
                    continue
                if not m.isfile():
                    raise StockError(f"{m.name} is not a file; only files are kept")
                src = t.extractfile(m)
                with self.open(m.name) as dst:
                    while chunk := src.read(CHUNK):
                        dst.write(chunk)

    def abort(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def finish(self, device: dict, by: str, note: str = "") -> dict:
        if not self.files:
            raise StockError("the upload holds no files")
        label, rel = strip_common([f["path"] for f in self.files])
        for f, p in zip(self.files, rel):
            f["path"] = p
        sums = next((f for f in self.files if PurePosixPath(f["path"]).name == "SHA256SUMS"), None)
        text = None
        if sums and sums["size"] < (1 << 20):
            text = b"".join(unseal(self.work / sums["blob"])).decode("utf-8", "replace")
            base = str(PurePosixPath(sums["path"]).parent)
            prefix = "" if base == "." else base + "/"
            checked = [dict(f, path=f["path"][len(prefix):]) for f in self.files
                       if f is not sums and f["path"].startswith(prefix)]
            self.sums = check_sums(checked, text)
        row = self.store.db.q(
            "INSERT INTO stock_backups (device_id, device_name, model, label, note, uploaded_at, uploaded_by, "
            "files, total, sums) VALUES (?,?,?,?,?,?,?,?::jsonb,?,?) RETURNING id",
            (device["id"], device.get("name"), device.get("model"), label[:128], (note or "")[:MAX_NOTE],
             time.time(), by, json.dumps(self.files), self.total, self.sums))
        sid = row[0]["id"]
        os.replace(self.work, self.store.dir / str(sid))
        return self.store.get(sid)


class _FileIn:
    def __init__(self, up: Upload, path: str, sealer: Sealer, out: BinaryIO):
        self.up, self.path, self.sealer, self.out = up, path, sealer, out

    def write(self, data: bytes) -> None:
        self.up._grow(len(data))
        self.sealer.write(data)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.up._done(self.path, self.sealer, self.out)
        else:
            self.out.close()
        return False


def add_path(store: Store, device: dict, src: Path, by: str, note: str = "") -> dict:
    """Keeps a backup folder (or an archive of one) from the controller's own disk."""
    up = store.begin()
    try:
        if src.is_dir():
            paths = sorted(p for p in src.rglob("*") if p.is_file() or p.is_symlink())
            store.room_for(sum(p.stat().st_size for p in paths if p.is_file()))
            for p in paths:
                if p.is_symlink():
                    raise StockError(f"{p} is a link; only files are kept")
                with open(p, "rb") as f, up.open(f"{src.name}/{p.relative_to(src).as_posix()}") as dst:
                    while chunk := f.read(CHUNK):
                        dst.write(chunk)
        else:
            store.room_for(src.stat().st_size)
            up.add_archive(src, src.name)
        return up.finish(device, by, note)
    except BaseException:
        up.abort()
        raise


def _main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="python -m techo5ctl.stock",
                                description="the installers' backups of the devices (the way back to Fire OS)")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--device")
    a = sub.add_parser("add", help="keep a backup folder, or a .zip/.tar(.gz) of one, for a device")
    a.add_argument("--device", required=True, help="the device's id, as the dashboard shows it")
    a.add_argument("--note", default="")
    a.add_argument("path")
    g = sub.add_parser("get", help="write a backup out as a .tar")
    g.add_argument("id", type=int)
    g.add_argument("out")
    args = p.parse_args(argv)
    from .db import Database
    data = os.environ.get("DATA_DIR", "/app/data")
    secrets.init(data)
    db = Database.from_env()
    store = Store(db, data)
    if args.cmd == "list":
        for b in store.list(args.device):
            b.pop("files")
            print(json.dumps(b))
    elif args.cmd == "add":
        dev = db.get_device(args.device)
        if not dev:
            print("error: no such device")
            return 1
        try:
            row = add_path(store, dev, Path(args.path), "cli", args.note)
        except StockError as e:
            print(f"error: {e}")
            return 1
        db.audit("cli", "device", dev["id"], "stock_upload", None, row["id"],
                 {"label": row["label"], "files": len(row["files"]), "total": row["total"], "sums": row["sums"]})
        print(json.dumps({k: row[k] for k in ("id", "label", "total", "sums", "holds")}))
    elif args.cmd == "get":
        if not store.get(args.id):
            print("error: no such backup")
            return 1
        with open(args.out, "wb") as f:
            store.tar(args.id, f)
        db.audit("cli", "device", store.get(args.id)["device_id"], "stock_download", None, args.id)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
