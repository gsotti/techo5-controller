import io
import json
import zipfile

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from techo5ctl import wakeupload
from techo5ctl.wakeupload import UploadError, read_zip

MANIFEST = json.dumps({"type": "micro", "wake_word": "Hey Toaster", "model": "hey_toaster.tflite",
                       "trained_languages": ["en"], "micro": {"sliding_window_size": 5, "feature_step_size": 10}})


def make_zip(files: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return b.getvalue()


def test_read_zip():
    wm = read_zip(make_zip({"hey_toaster/hey_toaster.json": MANIFEST, "hey_toaster/hey_toaster.tflite": b"TFL3...",
                            "__MACOSX/hey_toaster/._hey_toaster.json": "x", "hey_toaster/.DS_Store": "x"}))
    assert (wm.phrase, wm.json_name, wm.tflite_name, wm.model) == \
        ("Hey Toaster", "hey_toaster.json", "hey_toaster.tflite", b"TFL3...")


@pytest.mark.parametrize("files,msg", [
    ({"a.json": MANIFEST}, "exactly one"),
    ({"a.json": MANIFEST, "b.json": MANIFEST, "a.tflite": b"x"}, "exactly one"),
    ({"a.json": "{nope", "a.tflite": b"x"}, "not valid JSON"),
    ({"a.json": json.dumps({"model": "a.tflite"}), "a.tflite": b"x"}, "wake_word"),
    ({"a.json": MANIFEST, "a.tflite": b"x" * (wakeupload.MAX_MODEL + 1)}, "larger"),
])
def test_read_zip_refuses(files, msg):
    with pytest.raises(UploadError, match=msg):
        read_zip(make_zip(files))


def test_read_zip_not_a_zip():
    with pytest.raises(UploadError, match="not a zip"):
        read_zip(b"hello")


class FakeEcho:
    """The setup page's paths as echod serves them, enough for the upload."""
    def __init__(self, busy=False, reject=None):
        self.page_open, self.waiting, self.let_in, self.busy, self.reject = False, None, set(), busy, reject
        self.got = None
        app = web.Application()
        app.router.add_post("/setup/wait", self.wait)
        app.router.add_get("/setup/state", self.state)
        app.router.add_post("/setup/wakeword", self.wakeword)
        self.server = TestServer(app)

    async def wait(self, request):
        if not self.page_open:
            raise web.HTTPNotFound()
        if self.busy:
            return web.Response(status=409, text="another browser")
        self.waiting = "tok123"
        r = web.HTTPSeeOther("/setup")
        r.set_cookie("techo5_setup", self.waiting, httponly=True, samesite="Strict", path="/")
        raise r

    async def state(self, request):
        return web.json_response({"in": request.cookies.get("techo5_setup") in self.let_in, "waiting": True})

    async def wakeword(self, request):
        if request.cookies.get("techo5_setup") not in self.let_in:
            return web.Response(status=403, text="not let in")
        reader = await request.multipart()
        parts = []
        async for p in reader:
            parts.append((p.name, await p.read()))
        assert [n for n, _ in parts] == ["token", "manifest", "model"]
        assert parts[0][1].decode() == "tok123"
        if self.reject:
            return web.Response(status=400, text=self.reject)
        self.got = parts
        return web.Response(text="Hey Toaster (hey_toaster)")


class FakeMgr:
    def __init__(self, echo, has_button=True):
        self.echo, self.has_button, self.calls = echo, has_button, []

    def reported(self, i): return {"setup_page": self.echo.page_open}

    async def set_value(self, i, key, value):
        self.calls.append((key, value))
        self.echo.page_open = bool(value)
        return True

    async def press(self, i, key):
        self.calls.append(("press", key))
        if not self.has_button:
            return False
        if self.echo.waiting:
            self.echo.let_in.add(self.echo.waiting)
        return True


@pytest.mark.asyncio
async def test_upload_lets_itself_in_and_closes_the_page():
    echo = FakeEcho()
    await echo.server.start_server()
    try:
        mgr = FakeMgr(echo)
        wm = read_zip(make_zip({"a.json": MANIFEST, "a.tflite": b"MODEL"}))
        answer = await wakeupload.upload(mgr, "d1", echo.server.host, wm, port=echo.server.port)
        assert answer == "Hey Toaster (hey_toaster)" and echo.got[2][1] == b"MODEL"
        assert mgr.calls == [("setup_page", True), ("press", "setup_let_in"), ("setup_page", False)]
        assert not echo.page_open
    finally:
        await echo.server.close()


@pytest.mark.asyncio
async def test_upload_keeps_an_open_page_open_and_reports_device_errors():
    echo = FakeEcho(reject="the device already keeps 8 wake words sent from this page; remove one first")
    echo.page_open = True
    await echo.server.start_server()
    try:
        mgr = FakeMgr(echo)
        wm = read_zip(make_zip({"a.json": MANIFEST, "a.tflite": b"MODEL"}))
        with pytest.raises(UploadError, match="remove one first"):
            await wakeupload.upload(mgr, "d1", echo.server.host, wm, port=echo.server.port)
        assert ("setup_page", False) not in mgr.calls and echo.page_open
    finally:
        await echo.server.close()


@pytest.mark.asyncio
async def test_upload_refused_while_another_browser_asks():
    echo = FakeEcho(busy=True)
    await echo.server.start_server()
    try:
        mgr = FakeMgr(echo)
        wm = read_zip(make_zip({"a.json": MANIFEST, "a.tflite": b"MODEL"}))
        with pytest.raises(UploadError, match="another browser"):
            await wakeupload.upload(mgr, "d1", echo.server.host, wm, port=echo.server.port)
        assert ("press", "setup_let_in") not in mgr.calls          # never lets anybody else in
        assert mgr.calls[-1] == ("setup_page", False)
    finally:
        await echo.server.close()
