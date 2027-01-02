"""Firmware the controller offers its devices: builds the owner made, signed with the controller's own key.

A TECHO5 build stamped with this controller's public key and URL (echod internal/update/custom.go) asks
here for updates before its release channel. Per device architecture (arm-dot, arm-brownie, ...) the
controller keeps one build: the daemon binary and, for devices that boot from slots, the root
filesystem, optionally with its per-file pack and index (echod cmd/mkpack). The root filesystem is keyed
by the architecture too, unless a board has one of its own: the 2nd gen Show 8 runs the Show's "arm"
daemon but takes only the rootfs keyed "arm-athena" (echod update.rootfsArch), so its build is the arch
"arm" with the rootfs key "arm-athena". With those, a unit with the
delta client (Echo Dot 4th and 5th gen) builds the update beside its running slot from the files that
changed, instead of unpacking the whole tarball, which a store shared with Fire OS has no room for. The manifest naming them is made per request, with URLs on the address the device asked
on, and signed over CUSTOM_DOMAIN with an ed25519 key that never leaves DATA_DIR/firmware/signing.key.

Staged rollout: with pilot devices chosen for an architecture (rollout.json), a new build for it is
offered to those first. The others keep being offered the build before it (kept in <arch>/previous),
never nothing: a device the controller answers 404 asks its release channel, which would put the
official release over the custom build. The new build goes to everyone when it is released, by hand or
on its own once every pilot of that architecture is online and runs it for release_after_hours.

Builds from before the "custom" name (update.ownerKey/ownerURL) check a signature over
LEGACY_OWNER_DOMAIN instead. While any device still runs one, turn on the legacy signature
(`legacy-signature on`, a marker file beside the key) and offer it a build that accepts both; once every
device runs that, turn it off.

The files are served without a session (a device has none). That is safe because a device installs
nothing the signature does not cover: the manifest names each file's sha256 and size.

CLI, for the first build or a shell on the host:
    python -m techo5ctl.firmware key
    python -m techo5ctl.firmware list
    python -m techo5ctl.firmware add --arch arm-dot --version v1.0.106-custom.1 --binary echod [--rootfs r.tar.gz]
        [--pack r.pack --index r.idx.gz] [--rootfs-key arm-athena]
    python -m techo5ctl.firmware remove --arch arm-dot
    python -m techo5ctl.firmware release --arch arm-dot
    python -m techo5ctl.firmware legacy-signature [on|off]
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

CUSTOM_DOMAIN = b"TECHO5 custom manifest v1\n"
LEGACY_OWNER_DOMAIN = b"TECHO5 owner manifest v1\n"
LEGACY_MARKER = "legacy-owner-signature"
FETCH_PATH = "/fetch/firmware"
MAX_FILE = 256 << 20

# What a device reports as its model, to the architecture its builds are published under
# (echod internal/update/arch_*.go). Shown in the dashboard; an upload may name any valid arch.
MODEL_ARCH = {"biscuit": "arm-dot", "radar": "arm-dot", "donut": "arm-donut", "cannoli": "arm-cannoli",
              "brownie": "arm-brownie", "spot": "arm-spot", "athena": "arm"}
# Boards whose root filesystem is keyed apart from their daemon's architecture (echod update.rootfsArch).
# The upload form offers it; a build for "arm" names one of them, as the Show's other boards differ too.
MODEL_ROOTFS_KEY = {"athena": "arm-athena"}

ARCH_RE = re.compile(r"^(arm|arm64)(-[a-z0-9]+)?$")
# The firmware's update.versionPattern: what Home Assistant can rank.
VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?(_[0-9A-Za-z.-]+)?$")
ELF_MACHINE = {"arm": 40, "arm64": 183}
PARTS = ("binary", "rootfs", "pack", "index")
# echod update.maxDeltaIndex: a device refuses a larger index.
MAX_INDEX = 4 << 20
FILE_NAMES = {"binary": "echod-{}", "rootfs": "rootfs-{}.tar.gz", "pack": "files-{}.pack", "index": "files-{}.idx.gz"}


class FirmwareError(ValueError):
    pass


@dataclass
class Build:
    arch: str
    version: str
    notes: str
    uploaded_at: float
    files: dict  # part -> {"name", "sha256", "size"}
    rootfs_key: str = ""  # the manifest's key for the rootfs; empty: the arch
    stage: str = "all"    # "pilot": offered to the pilot devices only, the others get the previous build
    pilot_since: float = 0.0

    @property
    def rootfs_as(self) -> str:
        return self.rootfs_key or self.arch

    def public(self) -> dict:
        return {"arch": self.arch, "version": self.version, "notes": self.notes,
                "uploaded_at": self.uploaded_at, "rootfs_key": self.rootfs_as if "rootfs" in self.files else None,
                "stage": self.stage, "pilot_since": self.pilot_since or None,
                **{p: {"sha256": f["sha256"], "size": f["size"]} for p, f in self.files.items()}}


def check_version(v: str) -> str:
    v = (v or "").strip()
    if not VERSION_RE.match(v):
        raise FirmwareError("the version has to be vX.Y.Z, optionally -prerelease and _build (e.g. v1.0.106-custom.1)")
    return v


def check_arch(a: str) -> str:
    a = (a or "").strip()
    if not ARCH_RE.match(a):
        raise FirmwareError("the architecture has to look like arm-dot or arm64")
    return a


def check_rootfs_key(arch: str, key: str | None) -> str:
    """The rootfs key of a build for arch: empty (the arch itself), or arch-<board> ("arm" -> "arm-athena")."""
    key = (key or "").strip()
    if not key or key == arch:
        return ""
    if not ARCH_RE.match(key) or not key.startswith(arch + "-"):
        raise FirmwareError(f"the root filesystem key has to be {arch} or {arch}-<board> (e.g. arm-athena)")
    return key


def _check_binary(path: Path, arch: str) -> None:
    with open(path, "rb") as f:
        head = f.read(20)
    if head[:4] != b"\x7fELF":
        raise FirmwareError("the binary is not an ELF executable")
    want = ELF_MACHINE[arch.split("-")[0]]
    machine = int.from_bytes(head[18:20], "little")
    if machine != want:
        raise FirmwareError(f"the binary is built for ELF machine {machine}, not {arch}")


def _check_rootfs(path: Path) -> None:
    with open(path, "rb") as f:
        if f.read(2) != b"\x1f\x8b":
            raise FirmwareError("the root filesystem has to be a .tar.gz")


def _check_delta(rootfs: Path | None, pack: Path | None, index: Path | None) -> None:
    if pack is None and index is None:
        return
    if pack is None or index is None:
        raise FirmwareError("a delta needs both the pack and its index")
    if rootfs is None:
        raise FirmwareError("a delta goes with the root filesystem it was made from; send that too")
    with open(index, "rb") as f:
        if f.read(2) != b"\x1f\x8b":
            raise FirmwareError("the delta index has to be the .idx.gz mkpack writes")
    if index.stat().st_size > MAX_INDEX:
        raise FirmwareError(f"the delta index is larger than {MAX_INDEX >> 20} MB, more than a device reads")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


class Store:
    """Builds on disk under DATA_DIR/firmware, one per architecture, and the signing key beside them."""

    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir) / "firmware"
        self._lock = threading.Lock()
        self._key: Ed25519PrivateKey | None = None

    # --- key --------------------------------------------------------------------------------------
    def _signing_key(self) -> Ed25519PrivateKey:
        with self._lock:
            if self._key is None:
                self.dir.mkdir(parents=True, exist_ok=True)
                path = self.dir / "signing.key"
                if not path.exists():
                    seed = os.urandom(32)
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "w") as f:
                        f.write(base64.b64encode(seed).decode() + "\n")
                os.chmod(path, 0o600)
                seed = base64.b64decode(path.read_text().strip())
                self._key = Ed25519PrivateKey.from_private_bytes(seed)
            return self._key

    def public_key(self) -> str:
        """Base64 of the raw 32-byte public key: what a build is stamped with (update.customKey)."""
        raw = self._signing_key().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def legacy_signature(self) -> bool:
        """Whether manifests are signed over LEGACY_OWNER_DOMAIN, for builds from before the rename."""
        return (self.dir / LEGACY_MARKER).exists()

    def set_legacy_signature(self, on: bool) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        marker = self.dir / LEGACY_MARKER
        if on:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)

    def sign(self, manifest: bytes) -> str:
        """The .sig file's contents: base64 of the signature over the domain and the manifest."""
        domain = LEGACY_OWNER_DOMAIN if self.legacy_signature() else CUSTOM_DOMAIN
        return base64.b64encode(self._signing_key().sign(domain + manifest)).decode() + "\n"

    # --- builds -----------------------------------------------------------------------------------
    def _arch_dir(self, arch: str) -> Path:
        return self.dir / check_arch(arch)

    def _read(self, arch: str, d: Path) -> Build | None:
        try:
            meta = json.loads((d / "build.json").read_text())
        except (OSError, ValueError):
            return None
        return Build(arch=arch, version=meta["version"], notes=meta.get("notes", ""),
                     uploaded_at=meta.get("uploaded_at", 0), files=meta["files"],
                     rootfs_key=meta.get("rootfs_key", ""), stage=meta.get("stage", "all"),
                     pilot_since=meta.get("pilot_since", 0.0))

    def get(self, arch: str) -> Build | None:
        try:
            return self._read(arch, self._arch_dir(arch))
        except FirmwareError:
            return None

    def previous(self, arch: str) -> Build | None:
        """The build the devices that are not pilots are offered while the current one is with the pilots."""
        try:
            return self._read(arch, self._arch_dir(arch) / "previous")
        except FirmwareError:
            return None

    # --- staged rollout ---------------------------------------------------------------------------
    def rollout(self) -> dict:
        """{"pilots": [{"id", "arch"}], "release_after_hours": float or None}"""
        try:
            data = json.loads((self.dir / "rollout.json").read_text())
        except (OSError, ValueError):
            data = {}
        pilots = [p for p in data.get("pilots") or [] if isinstance(p, dict) and p.get("id") and p.get("arch")]
        hours = data.get("release_after_hours")
        return {"pilots": pilots, "release_after_hours": float(hours) if hours else None}

    def set_rollout(self, pilots: list[dict], release_after_hours: float | None) -> dict:
        clean = []
        for p in pilots:
            clean.append({"id": str(p["id"]), "arch": check_arch(p["arch"])})
        if release_after_hours is not None:
            release_after_hours = float(release_after_hours)
            if not 0 < release_after_hours <= 24 * 30:
                raise FirmwareError("release after has to be between 0 and 720 hours")
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "rollout.json.tmp"
        tmp.write_text(json.dumps({"pilots": clean, "release_after_hours": release_after_hours}, indent=1))
        tmp.replace(self.dir / "rollout.json")
        return self.rollout()

    def pilot_ids(self, arch: str) -> set[str]:
        return {p["id"] for p in self.rollout()["pilots"] if p["arch"] == arch}

    def _write_meta(self, d: Path, meta: dict) -> None:
        tmp = d / "build.json.tmp"
        tmp.write_text(json.dumps(meta, indent=1))
        tmp.replace(d / "build.json")

    def release(self, arch: str) -> Build | None:
        """Offer the build with the pilots to every device; the previous one goes."""
        d = self._arch_dir(arch)
        with self._lock:
            try:
                meta = json.loads((d / "build.json").read_text())
            except (OSError, ValueError):
                return None
            meta["stage"] = "all"
            meta.pop("pilot_since", None)
            self._write_meta(d, meta)
            shutil.rmtree(d / "previous", ignore_errors=True)
        return self.get(arch)

    def due_releases(self, devices: list[dict], online: set[str], now: float | None = None) -> list[str]:
        """The architectures whose pilot build may go to everyone now: release_after_hours have passed
        since it went to the pilots, and every pilot of the architecture is online and runs it."""
        ro = self.rollout()
        hours = ro["release_after_hours"]
        if not hours:
            return []
        now = now or time.time()
        by_id = {d["id"]: d for d in devices}
        due = []
        for b in self.list():
            if b.stage != "pilot" or now - b.pilot_since < hours * 3600:
                continue
            ids = self.pilot_ids(b.arch)
            if ids and all(i in online and (by_id.get(i) or {}).get("version") == b.version for i in ids):
                due.append(b.arch)
        return due

    def list(self) -> list[Build]:
        if not self.dir.is_dir():
            return []
        out = [self.get(p.name) for p in sorted(self.dir.iterdir()) if p.is_dir() and ARCH_RE.match(p.name)]
        return [b for b in out if b is not None]

    def file_path(self, arch: str, name: str) -> Path | None:
        b = self.get(arch)
        if b is not None and name in {f["name"] for f in b.files.values()}:
            return self._arch_dir(arch) / name
        p = self.previous(arch) if b is not None and b.stage == "pilot" else None
        if p is not None and name in {f["name"] for f in p.files.values()}:
            return self._arch_dir(arch) / "previous" / name
        return None

    def add(self, arch: str, version: str, binary: Path, rootfs: Path | None = None, notes: str = "",
            pack: Path | None = None, index: Path | None = None, rootfs_key: str | None = None) -> Build:
        """Take a build in, replacing this architecture's. The files are moved, not copied. The pack and
        index have to be mkpack's for this rootfs, version and arch: a device checks the index names
        them, and falls back to the tarball when it does not. rootfs_key keys the rootfs in the manifest
        when the board's differs from the arch (arm-athena)."""
        arch, version = check_arch(arch), check_version(version)
        rootfs_key = check_rootfs_key(arch, rootfs_key)
        if rootfs_key and rootfs is None:
            raise FirmwareError("a root filesystem key goes with a root filesystem; send that too")
        _check_binary(binary, arch)
        if rootfs is not None:
            _check_rootfs(rootfs)
        _check_delta(rootfs, pack, index)
        d = self._arch_dir(arch)
        d.mkdir(parents=True, exist_ok=True)
        # With pilots for this arch, the build everyone runs now stays offered to the others (previous);
        # a build replacing one still with the pilots keeps the previous that is there.
        current = self.get(arch)
        staged = bool(self.pilot_ids(arch)) and current is not None and current.version != version
        prev = d / "previous"
        if staged and not (current.stage == "pilot" and self.previous(arch) is not None):
            shutil.rmtree(prev, ignore_errors=True)
            prev.mkdir()
            for name in ["build.json", *(f["name"] for f in current.files.values())]:
                if (d / name).exists():
                    shutil.copy2(d / name, prev / name)
            meta_prev = json.loads((prev / "build.json").read_text())
            meta_prev["stage"] = "all"
            meta_prev.pop("pilot_since", None)
            self._write_meta(prev, meta_prev)
        elif not staged and not (current is not None and current.version == version and current.stage == "pilot"):
            shutil.rmtree(prev, ignore_errors=True)
        files = {}
        for part, src in (("binary", binary), ("rootfs", rootfs), ("pack", pack), ("index", index)):
            if src is None:
                continue
            size = src.stat().st_size
            if size <= 0 or size > MAX_FILE:
                raise FirmwareError(f"the {part} is {size} bytes")
            sha = _sha256(src)
            name = FILE_NAMES[part].format(sha[:16])
            shutil.move(str(src), d / name)
            os.chmod(d / name, 0o644)
            files[part] = {"name": name, "sha256": sha, "size": size}
        meta = {"version": version, "notes": notes.strip()[:2000], "uploaded_at": time.time(), "files": files}
        if rootfs_key:
            meta["rootfs_key"] = rootfs_key
        if staged or (current is not None and current.version == version and current.stage == "pilot"
                      and self.previous(arch) is not None):
            meta["stage"], meta["pilot_since"] = "pilot", time.time()
        self._write_meta(d, meta)
        keep = {"build.json", "previous"} | {f["name"] for f in files.values()}
        for p in d.iterdir():
            if p.name not in keep and not p.is_dir():
                p.unlink(missing_ok=True)
        return self.get(arch)

    def autobuild(self) -> dict | None:
        """The last result of tools/autobuild/techo5-autobuild.sh, which writes firmware/autobuild.json."""
        try:
            data = json.loads((self.dir / "autobuild.json").read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def remove(self, arch: str) -> bool:
        d = self._arch_dir(arch)
        if not d.is_dir():
            return False
        shutil.rmtree(d)
        return True

    def manifest(self, arch: str, base_url: str, pilot: bool = True) -> bytes | None:
        """The manifest a device of this architecture reads (echod update.Manifest), with file URLs on
        base_url, the address it asked on. Deterministic, so the .sig asked for next matches it. A device
        that is not a pilot is given the previous build while the current one is with the pilots."""
        b = self.get(arch)
        if b is None:
            return None
        if b.stage == "pilot" and not pilot:
            b = self.previous(arch) or b
        base = f"{base_url.rstrip('/')}{FETCH_PATH}/{arch}/"

        def entry(part):
            f = b.files[part]
            return {"url": base + f["name"], "sha256": f["sha256"], "size": f["size"]}
        m = {"version": b.version, "title": f"TECHO5 {b.version} (from the controller)",
             "notes": b.notes or "A build of your own, offered by your TECHO5 controller.",
             "binaries": {arch: entry("binary")}}
        if "rootfs" in b.files:
            key = b.rootfs_as
            m["rootfs"] = {key: entry("rootfs")}
            if "pack" in b.files and "index" in b.files:
                m["rootfs"][key]["delta"] = {"index": entry("index"), "pack": entry("pack")}
        return json.dumps(m, separators=(",", ":"), sort_keys=True).encode()


def spool(dir_: Path) -> Path:
    dir_.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="upload-", dir=dir_)
    os.close(fd)
    return Path(name)


def _main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="python -m techo5ctl.firmware")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("key", help="print the public key builds are stamped with")
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("--arch", required=True)
    a.add_argument("--version", required=True)
    a.add_argument("--binary", required=True)
    a.add_argument("--rootfs")
    a.add_argument("--pack", help="the rootfs's per-file pack (mkpack)")
    a.add_argument("--index", help="the pack's index, .idx.gz (mkpack)")
    a.add_argument("--notes", default="")
    a.add_argument("--rootfs-key", default="", help="the rootfs's manifest key when not the arch (arm-athena)")
    r = sub.add_parser("remove")
    r.add_argument("--arch", required=True)
    rl = sub.add_parser("release", help="offer the build with the pilots to every device")
    rl.add_argument("--arch", required=True)
    lg = sub.add_parser("legacy-signature", help="sign for builds from before the custom name (on/off)")
    lg.add_argument("state", nargs="?", choices=["on", "off"])
    args = p.parse_args(argv)
    store = Store(os.environ.get("DATA_DIR", "/app/data"))
    if args.cmd == "key":
        print(store.public_key())
    elif args.cmd == "list":
        for b in store.list():
            print(json.dumps(b.public()))
    elif args.cmd == "add":
        # Copies first: add() moves what it is given, and the caller's files are theirs.
        tmp = store.dir / ".incoming"
        given = {"binary": args.binary, "rootfs": args.rootfs, "pack": args.pack, "index": args.index}
        spooled = {}
        for part, src in given.items():
            if src:
                spooled[part] = spool(tmp)
                shutil.copyfile(src, spooled[part])
        try:
            b = store.add(args.arch, args.version, spooled["binary"], spooled.get("rootfs"), args.notes,
                          spooled.get("pack"), spooled.get("index"), rootfs_key=args.rootfs_key)
        except FirmwareError as e:
            for path in spooled.values():
                path.unlink(missing_ok=True)
            print(f"error: {e}")
            return 1
        print(json.dumps(b.public()))
    elif args.cmd == "remove":
        print("removed" if store.remove(args.arch) else "nothing to remove")
    elif args.cmd == "release":
        b = store.release(args.arch)
        print(json.dumps(b.public()) if b else "no build for that architecture")
    elif args.cmd == "legacy-signature":
        if args.state:
            store.set_legacy_signature(args.state == "on")
        print("on" if store.legacy_signature() else "off")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
