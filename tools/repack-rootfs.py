#!/usr/bin/env python3
"""Make a slot root filesystem for a build of your own: an official TECHO5 rootfs with its daemon replaced
and etc/techo5-release saying which build it is. Every other member, with its owner, mode and times, is
copied as it is.

The daemon is usr/local/bin/echod on the Echo Dots and usr/local/bin/techo5 on the Shows (the release's
echod-arm, installed under that name by tools/linux/mkrootfs.sh); whichever the base has is replaced.

    python3 repack-rootfs.py --base techo5-dot-rootfs-v1.0.105.tar.gz --echod echod-arm-dot \
        --release "techo5-dot v1.0.106-custom.1 (abc1234+sglabs)" --out techo5-dot-rootfs-v1.0.106-custom.1.tar.gz

Check the base against its release's signed manifest first (sha256 in manifest.json's rootfs entry).
"""
from __future__ import annotations

import argparse
import io
import tarfile
import time

DAEMONS = ("usr/local/bin/echod", "usr/local/bin/techo5")
RELEASE = "etc/techo5-release"


def norm(name: str) -> str:
    return name[2:] if name.startswith("./") else name.lstrip("/")


def daemon_of(base: str) -> str:
    with tarfile.open(base, "r:gz") as src:
        found = {norm(m.name) for m in src if m.isfile() and norm(m.name) in DAEMONS}
    if len(found) != 1:
        raise SystemExit(f"the base has {'none' if not found else 'both'} of {', '.join(DAEMONS)}; not a TECHO5 rootfs")
    return found.pop()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--echod", required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()

    daemon = daemon_of(a.base)
    payload = {daemon: open(a.echod, "rb").read(), RELEASE: (a.release.strip() + "\n").encode()}
    seen = set()
    with tarfile.open(a.base, "r:gz") as src, tarfile.open(a.out, "w:gz", format=tarfile.GNU_FORMAT) as dst:
        for m in src:
            key = norm(m.name)
            if key in payload and m.isfile():
                data = payload[key]
                m.size = len(data)
                m.mtime = int(time.time())
                dst.addfile(m, io.BytesIO(data))
                seen.add(key)
            elif m.isfile():
                dst.addfile(m, src.extractfile(m))
            else:
                dst.addfile(m)
    missing = set(payload) - seen
    if missing:
        raise SystemExit(f"the base has no {', '.join(sorted(missing))}; not a TECHO5 rootfs")
    print(f"{a.out}: {daemon} and the release line replaced")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
