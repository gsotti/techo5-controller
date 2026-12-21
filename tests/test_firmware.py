import base64
import json

import pytest
from aiohttp import FormData
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from techo5ctl import firmware
from techo5ctl.firmware import CUSTOM_DOMAIN, LEGACY_OWNER_DOMAIN, FirmwareError, Store
from tests.helpers_core import add_device
from tests.test_api import env  # noqa: F401  (fixture)


def elf(machine=40, size=4096):
    head = bytearray(b"\x7fELF" + b"\x01\x01\x01" + bytes(9))
    head += (2).to_bytes(2, "little") + machine.to_bytes(2, "little")
    return bytes(head) + bytes(size - len(head))


def rootfs():
    return b"\x1f\x8b" + bytes(1000)


def verify(pub_b64, manifest, sig):
    Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(
        base64.b64decode(sig.strip()), CUSTOM_DOMAIN + manifest)


def put(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_store_signs_what_it_offers_and_keeps_its_key(tmp_path):
    s = Store(tmp_path)
    pub = s.public_key()
    assert len(base64.b64decode(pub)) == 32 and Store(tmp_path).public_key() == pub
    assert (tmp_path / "firmware" / "signing.key").stat().st_mode & 0o777 == 0o600
    assert s.manifest("arm-dot", "http://c:8790") is None

    b = s.add("arm-dot", "v1.0.106-sglabs.1", put(tmp_path, "e", elf()), put(tmp_path, "r", rootfs()), "notes")
    assert b.version == "v1.0.106-sglabs.1" and set(b.files) == {"binary", "rootfs"}
    m = s.manifest("arm-dot", "http://c:8790/")
    doc = json.loads(m)
    assert doc["version"] == "v1.0.106-sglabs.1"
    assert doc["binaries"]["arm-dot"]["url"].startswith("http://c:8790/fetch/firmware/arm-dot/echod-")
    assert doc["rootfs"]["arm-dot"]["size"] == 1002
    verify(pub, m, s.sign(m))
    with pytest.raises(Exception):
        verify(pub, m, base64.b64encode(s._signing_key().sign(m)).decode())  # without the domain
    assert s.manifest("arm-dot", "http://c:8790/") == m  # deterministic: the .sig asked for next matches
    assert s.file_path("arm-dot", doc["binaries"]["arm-dot"]["url"].rsplit("/", 1)[1]).exists()
    assert s.file_path("arm-dot", "../signing.key") is None

    # A new build replaces the old one's files.
    s.add("arm-dot", "v1.0.106-sglabs.2", put(tmp_path, "e2", elf(size=5000)))
    names = sorted(p.name for p in (tmp_path / "firmware" / "arm-dot").iterdir())
    assert len(names) == 2 and "build.json" in names
    assert "rootfs" not in json.loads(s.manifest("arm-dot", "http://c"))


@pytest.mark.parametrize("arch,version,data,msg", [
    ("arm-dot", "1.0", elf(), "version"),
    ("../x", "1.0.0", elf(), "architecture"),
    ("arm-dot", "1.0.0", b"#!/bin/sh\n", "ELF"),
    ("arm64", "1.0.0", elf(40), "machine"),
])
def test_store_refuses_what_could_not_install(tmp_path, arch, version, data, msg):
    with pytest.raises(FirmwareError, match=msg):
        Store(tmp_path).add(arch, version, put(tmp_path, "e", data))


@pytest.mark.asyncio
async def test_firmware_routes(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "a", "biscuit", version="v1.0.104", friendly_name="Office")
    add_device(db, "b", "brownie")
    r = await c.get("/api/firmware")
    got = await r.json()
    pub = got["public_key"]
    assert got["builds"] == [] and got["devices"]["arm-dot"][0]["name"] == "Office"
    assert got["autobuild"] is None
    store = app["firmware"]
    store.dir.mkdir(parents=True, exist_ok=True)
    (store.dir / "autobuild.json").write_text('{"result": "failed", "message": "conflict"}')
    assert (await (await c.get("/api/firmware")).json())["autobuild"]["result"] == "failed"
    assert set(got["devices"]) == {"arm-dot", "arm-brownie"}
    assert (await c.get("/fetch/firmware/arm-dot/manifest.json")).status == 404

    form = FormData()
    form.add_field("arch", "arm-dot")
    form.add_field("version", "v1.0.106-sglabs.1")
    form.add_field("binary", elf(), filename="echod")
    form.add_field("rootfs", rootfs(), filename="r.tar.gz")
    r = await c.post("/api/firmware", data=form)
    assert r.status == 200, await r.text()
    assert (await r.json())["version"] == "v1.0.106-sglabs.1"
    assert any(a["key"] == "firmware_upload" for a in db.list_audit())

    # The device's side: no session.
    await c.post("/api/auth/logout")
    m = await (await c.get("/fetch/firmware/arm-dot/manifest.json")).read()
    sig = await (await c.get("/fetch/firmware/arm-dot/manifest.json.sig")).text()
    verify(pub, m, sig)
    doc = json.loads(m)
    url = doc["binaries"]["arm-dot"]["url"]
    path = url.split("://", 1)[1].split("/", 1)[1]
    body = await (await c.get("/" + path)).read()
    assert body == elf()
    part = await c.get("/" + path, headers={"Range": "bytes=10-"})
    assert part.status == 206 and await part.read() == elf()[10:]
    assert (await c.get("/fetch/firmware/arm-dot/signing.key")).status == 404
    assert (await c.get("/fetch/firmware/arm-dot/..%2fsigning.key")).status == 404
    assert (await c.get("/api/firmware")).status == 401
    assert (await c.delete("/api/firmware/arm-dot")).status == 401


@pytest.mark.asyncio
async def test_firmware_upload_refused(env):  # noqa: F811
    c, *_ = env
    form = FormData()
    form.add_field("arch", "arm-dot")
    form.add_field("version", "nope")
    form.add_field("binary", elf(), filename="echod")
    r = await c.post("/api/firmware", data=form)
    assert r.status == 400 and "version" in (await r.json())["error"]
    assert not any((c.app["firmware"].dir / ".incoming").iterdir())
    assert (await c.delete("/api/firmware/arm-dot")).status == 404


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert firmware._main(["key"]) == 0
    key = capsys.readouterr().out.strip()
    assert len(base64.b64decode(key)) == 32
    src = put(tmp_path, "echod", elf())
    assert firmware._main(["add", "--arch", "arm-dot", "--version", "v1.0.106-sglabs.1", "--binary", str(src)]) == 0
    assert src.exists()  # copied, not moved
    assert json.loads(capsys.readouterr().out)["version"] == "v1.0.106-sglabs.1"


def test_legacy_signature_is_for_builds_from_before_the_custom_name(tmp_path):
    s = Store(tmp_path)
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(s.public_key()))
    s.add("arm-dot", "v1.0.106-sglabs.1", put(tmp_path, "e", elf()))
    m = s.manifest("arm-dot", "http://c")
    assert not s.legacy_signature()
    pub.verify(base64.b64decode(s.sign(m)), CUSTOM_DOMAIN + m)

    s.set_legacy_signature(True)
    assert Store(tmp_path).legacy_signature()  # kept on disk, so the CLI and the app agree
    pub.verify(base64.b64decode(s.sign(m)), LEGACY_OWNER_DOMAIN + m)
    with pytest.raises(Exception):
        pub.verify(base64.b64decode(s.sign(m)), CUSTOM_DOMAIN + m)

    s.set_legacy_signature(False)
    s.set_legacy_signature(False)  # off twice is fine
    pub.verify(base64.b64decode(s.sign(m)), CUSTOM_DOMAIN + m)
