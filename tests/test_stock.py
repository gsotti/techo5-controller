"""The installers' backups of the devices (stock.py): kept encrypted, given back as they came."""
import hashlib
import io
import os
import tarfile
import zipfile

import aiohttp
import pytest

from techo5ctl import secrets, stock
from tests.helpers_core import add_device, make_db
from tests.test_api import env  # noqa: F401  (fixture)

SYSTEM = os.urandom(stock.CHUNK * 2 + 17)       # crosses chunk ends
BOOT = os.urandom(stock.CHUNK)                  # exactly one chunk


def sums(files: dict) -> bytes:
    return "".join(f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in files.items()).encode()


def folder() -> dict:
    parts = {"p20-boot.img": BOOT, "p21-system.img": SYSTEM, "p3-tee1.img": b"tee"}
    return {"backups/G0SERIAL/home-assistant.key": b"a2V5\n",
            **{f"backups/G0SERIAL/partitions/{k}": v for k, v in parts.items()},
            "backups/G0SERIAL/partitions/SHA256SUMS": sums(parts)}


def test_paths_are_kept_inside_their_folder():
    assert stock.clean_path("G0/partitions/p1.img") == "G0/partitions/p1.img"
    assert stock.clean_path("\\G0\\a.img") == "G0/a.img"
    for bad in ("../x", "G0/../../x", "", "/", "G0/\x00x", "a/b/c/d/e/f/g/h/i"):
        with pytest.raises(stock.StockError):
            stock.clean_path(bad)
    assert stock.strip_common(["backups/G0/a", "backups/G0/p/b"]) == ("G0", ["a", "p/b"])
    assert stock.strip_common(["G0/a", "G1/b"]) == ("", ["G0/a", "G1/b"])
    assert stock.strip_common(["a.img"]) == ("", ["a.img"])


def test_sealed_files_decrypt_whole_and_refuse_changes(tmp_path):
    secrets.init(tmp_path)
    for data in (b"", b"x", BOOT, SYSTEM):
        path = tmp_path / "f.bin"
        with open(path, "wb") as out:
            s = stock.Sealer(out)
            s.write(data[:5])
            s.write(data[5:])
            info = s.close()
        assert b"".join(stock.unseal(path)) == data and info == {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    raw = path.read_bytes()
    path.write_bytes(raw[:-100])                               # cut short
    with pytest.raises(stock.StockError):
        b"".join(stock.unseal(path))
    flipped = bytearray(raw)
    flipped[40] ^= 1
    path.write_bytes(bytes(flipped))
    with pytest.raises(stock.StockError):
        b"".join(stock.unseal(path))
    assert SYSTEM[:64] not in raw                              # not kept in the clear


def test_sums_and_what_a_backup_holds():
    files = [{"path": "a.img", "sha256": hashlib.sha256(b"a").hexdigest()}]
    assert stock.check_sums(files, sums({"a.img": b"a"}).decode()) == "ok"
    assert stock.check_sums(files, sums({"a.img": b"b"}).decode()).startswith("mismatch: a.img")
    assert "missing" in stock.check_sums(files, sums({"a.img": b"a", "b.img": b"b"}).decode())
    assert stock.check_sums(files, None) is None
    held = stock.describe([{"path": "partitions/p20-boot.img"}, {"path": "partitions/p21-system.img"},
                           {"path": "partitions/p18-lk.img"}, {"path": "home-assistant.key"}])
    assert any("way back to Fire OS" in h for h in held) and any("never write" in h for h in held)


def test_cli_keeps_a_folder_and_an_archive(tmp_path):
    secrets.init(tmp_path)
    db = make_db(tmp_path)
    add_device(db, "dot", friendly_name="Dot")
    store = stock.Store(db, tmp_path / "data")
    src = tmp_path / "G0DOT"
    (src / "sub").mkdir(parents=True)
    (src / "boot_a.img").write_bytes(BOOT)
    (src / "sub" / "x.img").write_bytes(b"x")
    row = stock.add_path(store, db.get_device("dot"), src, "cli")
    assert row["label"] == "G0DOT" and {f["path"] for f in row["files"]} == {"boot_a.img", "sub/x.img"}
    arch = tmp_path / "b.zip"
    with zipfile.ZipFile(arch, "w") as z:
        z.writestr("G0ZIP/a.img", b"a")
    assert stock.add_path(store, db.get_device("dot"), arch, "cli")["label"] == "G0ZIP"
    assert len(store.list("dot")) == 2 and not list((store.dir / ".incoming").iterdir())
    buf = io.BytesIO()
    store.tar(row["id"], buf)
    with tarfile.open(fileobj=io.BytesIO(buf.getvalue())) as t:
        assert t.extractfile("backups/G0DOT/boot_a.img").read() == BOOT
    bad = tmp_path / "bad.tar"
    with tarfile.open(bad, "w") as t:
        info = tarfile.TarInfo("G0/../../evil")
        info.size = 1
        t.addfile(info, io.BytesIO(b"e"))
    with pytest.raises(stock.StockError):
        stock.add_path(store, db.get_device("dot"), bad, "cli")
    assert not list((store.dir / ".incoming").iterdir()) and len(store.list()) == 2


pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.mark.asyncio
async def test_stock_api(env):  # noqa: F811
    c, db, mgr, rec, app = env
    add_device(db, "show", model="athena", friendly_name="Wohnzimmer")
    files = folder()
    form = aiohttp.FormData()
    form.add_field("note", "before the first install")
    for path, data in files.items():
        form.add_field("file", data, filename=path, content_type="application/octet-stream")
    r = await c.post("/api/devices/show/stock", data=form)
    assert r.status == 200, await r.text()
    row = await r.json()
    assert row["label"] == "G0SERIAL" and row["sums"] == "ok" and row["note"] == "before the first install"
    assert row["total"] == sum(len(v) for v in files.values())
    assert any("way back to Fire OS" in h for h in row["holds"])
    assert [b["id"] for b in (await (await c.get("/api/devices/show/stock")).json())["backups"]] == [row["id"]]

    # Nothing in the clear on disk.
    for blob in (app["stock"].dir / str(row["id"])).iterdir():
        assert SYSTEM[:64] not in blob.read_bytes()

    one = await c.get(f"/api/stock/{row['id']}/file", params={"path": "partitions/p21-system.img"})
    assert one.status == 200 and await one.read() == SYSTEM
    assert (await c.get(f"/api/stock/{row['id']}/file", params={"path": "nope"})).status == 404
    whole = await c.get(f"/api/stock/{row['id']}/file")
    assert whole.status == 200 and whole.headers["Content-Type"] == "application/x-tar"
    with tarfile.open(fileobj=io.BytesIO(await whole.read())) as t:
        got = {m.name: t.extractfile(m).read() for m in t if m.isfile()}
    assert got == files

    # An archive, and uploads that are refused (and leave nothing behind).
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("G0TWO/boot_b.img")
        info.size = 3
        t.addfile(info, io.BytesIO(b"abc"))
    form = aiohttp.FormData()
    form.add_field("archive", buf.getvalue(), filename="G0TWO.tar.gz")
    r = await c.post("/api/devices/show/stock", data=form)
    assert r.status == 200 and (await r.json())["label"] == "G0TWO"
    form = aiohttp.FormData()
    form.add_field("file", b"x", filename="../../etc/passwd")
    assert (await c.post("/api/devices/show/stock", data=form)).status == 400
    form = aiohttp.FormData()
    form.add_field("archive", b"not a tar", filename="x.tar")
    assert (await c.post("/api/devices/show/stock", data=form)).status == 400
    assert (await c.post("/api/devices/nope/stock", data=aiohttp.FormData({"note": "x"}))).status == 404
    assert not list((app["stock"].dir / ".incoming").iterdir())

    # Kept when the device goes; listed on its own.
    db.delete_device("show")
    assert len((await (await c.get("/api/stock")).json())["backups"]) == 2
    assert (await c.delete(f"/api/stock/{row['id']}")).status == 200
    assert not (app["stock"].dir / str(row["id"])).exists()
    assert (await c.delete(f"/api/stock/{row['id']}")).status == 404
    keys = [a["key"] for a in db.list_audit()]
    assert keys.count("stock_upload") == 2 and keys.count("stock_download") == 2 and "stock_delete" in keys
