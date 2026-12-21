#!/usr/bin/env python3
"""Make a slot root filesystem for a build of your own: an official TECHO5 Dot rootfs with its daemon
(usr/local/bin/echod) replaced and etc/techo5-release saying which build it is. Every other member,
with its owner, mode and times, is copied as it is.

    python3 repack-rootfs.py --base techo5-dot-rootfs-v1.0.105.tar.gz --echod echod-arm-dot \
        --release "techo5-dot v1.0.106-custom.1 (abc1234+sglabs)" --out techo5-dot-rootfs-v1.0.106-custom.1.tar.gz

Check the base against its release's signed manifest first (sha256 in manifest.json's rootfs entry).
"""
from __future__ import annotations

import argparse
import io
import tarfile
import time

REPLACE = {"usr/local/bin/echod", "etc/techo5-release"}


def norm(name: str) -> str:
    return name[2:] if name.startswith("./") else name.lstrip("/")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--echod", required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()

    payload = {"usr/local/bin/echod": open(a.echod, "rb").read(),
               "etc/techo5-release": (a.release.strip() + "\n").encode()}
    seen = set()
    with tarfile.open(a.base, "r:gz") as src, tarfile.open(a.out, "w:gz", format=tarfile.GNU_FORMAT) as dst:
        for m in src:
            key = norm(m.name)
            if key in REPLACE and m.isfile():
                data = payload[key]
                m.size = len(data)
                m.mtime = int(time.time())
                dst.addfile(m, io.BytesIO(data))
                seen.add(key)
            elif m.isfile():
                dst.addfile(m, src.extractfile(m))
            else:
                dst.addfile(m)
    missing = REPLACE - seen
    if missing:
        raise SystemExit(f"the base has no {', '.join(sorted(missing))}; not a TECHO5 Dot rootfs")
    print(f"{a.out}: echod and the release line replaced")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
