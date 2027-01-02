"""Send a microWakeWord model (a .zip with its .json and .tflite) to TECHO5 devices.

Two ways, the first wherever the device offers it:

API (install): the device's action wake_word_install (echod feature/setup/wakeactions.go) is given two
addresses on this controller, and the device fetches the .json and the .tflite from them. A model does
not fit in an action (one message on the encrypted link is at most 64 KB), hence the fetch. The files are
served under a one-time token (Offers), to the devices' own addresses only, for a few minutes.

Setup page (upload), for firmware without the action: TECHO5 takes new wake words on its setup page (echod/internal/feature/setup/wakewords.go,
POST /setup/wakeword: the session token, then the .json, then the .tflite), and only from a browser
that was let in. The controller does what a person would, over the device's own paths:

  1. open the setup page (switch setup_page) if it is closed, and close it again afterwards;
  2. ask to be let in (POST /setup/wait), which gives a session cookie;
  3. let that session in from the encrypted API link (button setup_let_in, "Let in from Home
     Assistant"). The device only lets in the browser that is asking right now, which is this one:
     asking is refused while another browser asks;
  4. send the model. The device checks it (runs it once) and answers "Phrase (id)".
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import secrets
import socket
import time
import zipfile
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger("techo5ctl.wakeupload")

WEB_PORT = 8181                 # echod web port (feature/web/web.go)
MAX_MANIFEST = 16 << 10         # wake.MaxOwnManifest
MAX_MODEL = 1 << 20             # wake.MaxOwnModel
MAX_ZIP = 4 << 20
LET_IN_WAIT = 10.0
COOKIES = ("techo5_setup", "__Secure-techo5_setup")


INSTALL_ACTION = "wake_word_install"
OFFER_FOR = 300.0               # seconds a model stays fetchable
FETCH_PATH = "/fetch/wake"      # served outside /api: the device has no session (api.py)


class UploadError(Exception):
    """Something to tell the user: a bad zip, or what a device answered."""


@dataclass
class WakeModel:
    phrase: str
    manifest: bytes
    model: bytes
    json_name: str
    tflite_name: str


def read_zip(data: bytes) -> WakeModel:
    """The one .json and the one .tflite in a zip (folders and macOS extras are ignored)."""
    if len(data) > MAX_ZIP:
        raise UploadError(f"the zip is larger than {MAX_ZIP >> 20} MB")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise UploadError("not a zip file")
    files = [i for i in zf.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")
             and not i.filename.rsplit("/", 1)[-1].startswith(".")]
    jsons = [i for i in files if i.filename.lower().endswith(".json")]
    models = [i for i in files if i.filename.lower().endswith(".tflite")]
    if len(jsons) != 1 or len(models) != 1:
        raise UploadError(f"the zip must hold exactly one .json and one .tflite (found {len(jsons)} .json, "
                          f"{len(models)} .tflite)")
    j, m = jsons[0], models[0]
    if j.file_size > MAX_MANIFEST:
        raise UploadError(f"the .json is larger than {MAX_MANIFEST >> 10} KB")
    if m.file_size > MAX_MODEL:
        raise UploadError(f"the .tflite is larger than {MAX_MODEL >> 20} MB")
    manifest, model = zf.read(j)[:MAX_MANIFEST + 1], zf.read(m)[:MAX_MODEL + 1]
    if len(manifest) > MAX_MANIFEST or len(model) > MAX_MODEL:
        raise UploadError("a file in the zip is larger than it says")
    try:
        meta = json.loads(manifest)
    except (ValueError, UnicodeDecodeError):
        raise UploadError("the .json is not valid JSON")
    phrase = meta.get("wake_word") if isinstance(meta, dict) else None
    if not isinstance(phrase, str) or not phrase.strip():
        raise UploadError('the .json has no "wake_word" (the phrase)')
    return WakeModel(phrase.strip(), manifest, model, j.filename.rsplit("/", 1)[-1], m.filename.rsplit("/", 1)[-1])


@asynccontextmanager
async def setup_session(mgr, device_id: str, host: str, port: int = WEB_PORT):
    """A session on the device's setup page that the device let in from the API link (steps 1 to 3
    above). Yields (session, base URL, session token, ssl argument for requests); closes the setup
    page again afterwards if it was closed. Raises UploadError."""
    opened = False
    if not mgr.reported(device_id).get("setup_page"):
        if not await mgr.set_value(device_id, "setup_page", True):
            raise UploadError("cannot open the setup page (no setup_page switch, or offline)")
        opened = True
        await asyncio.sleep(1.0)
    try:
        jar = aiohttp.CookieJar(unsafe=True)          # the device is reached by IP address
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(cookie_jar=jar, timeout=timeout) as s:
            base = f"http://{host}:{port}"
            r = await s.post(base + "/setup/wait", allow_redirects=False)
            if r.status in (301, 302, 307, 308) and r.headers.get("Location", "").startswith("https://"):
                u = urlsplit(r.headers["Location"])          # setup over HTTPS: the device's own certificate
                base = f"https://{u.netloc}"
                r = await s.post(base + "/setup/wait", allow_redirects=False, ssl=False)
            if r.status == 409:
                raise UploadError("another browser is asking to be let in on the device; try again in a minute")
            if r.status == 429:
                raise UploadError("the device refuses asking for a while (too many tries); try again later")
            if r.status not in (200, 303):
                raise UploadError(f"the setup page answered {r.status} when asking to be let in")
            token = next((c.value for c in jar if c.key in COOKIES), None)
            if not token:
                raise UploadError("the setup page gave no session")
            ssl = False if base.startswith("https") else None
            if not await mgr.press(device_id, "setup_let_in"):
                raise UploadError("cannot let the controller in (no setup_let_in button, or offline)")
            for _ in range(int(LET_IN_WAIT / 0.5)):
                st = await (await s.get(base + "/setup/state", ssl=ssl)).json(content_type=None)
                if st.get("in"):
                    break
                await asyncio.sleep(0.5)
            else:
                raise UploadError("the device did not let the controller in")
            yield s, base, token, ssl
    except aiohttp.ClientError as exc:
        raise UploadError(f"cannot reach the setup page: {exc}") from exc
    finally:
        if opened:
            await mgr.set_value(device_id, "setup_page", False)


async def upload(mgr, device_id: str, host: str, wm: WakeModel, port: int = WEB_PORT) -> str:
    """Send wm to one device; returns its answer ("Phrase (id)"). Raises UploadError."""
    async with setup_session(mgr, device_id, host, port) as (s, base, token, ssl):
        form = aiohttp.FormData()
        form.add_field("token", token)
        form.add_field("manifest", wm.manifest, filename=wm.json_name, content_type="application/json")
        form.add_field("model", wm.model, filename=wm.tflite_name, content_type="application/octet-stream")
        r = await s.post(base + "/setup/wakeword", data=form, ssl=ssl)
        text = (await r.text()).strip()
        if r.status != 200:
            raise UploadError(text or f"the device answered {r.status}")
        return text


# --- API install --------------------------------------------------------------------------------
@dataclass
class Offer:
    wm: "WakeModel"
    hosts: set[str]
    until: float = field(default_factory=lambda: time.monotonic() + OFFER_FOR)


class Offers:
    """Models being fetched by devices, by one-time token."""

    def __init__(self) -> None:
        self._by: dict[str, Offer] = {}

    def add(self, wm: "WakeModel", hosts: set[str]) -> str:
        self._sweep()
        token = secrets.token_urlsafe(32)
        self._by[token] = Offer(wm, hosts)
        return token

    def drop(self, token: str) -> None:
        self._by.pop(token, None)

    def get(self, token: str, remote: str | None) -> "WakeModel | None":
        """The model for a token, to one of the devices it was offered to, while it lasts."""
        self._sweep()
        o = self._by.get(token)
        if o is None or remote not in o.hosts:
            return None
        return o.wm

    def _sweep(self) -> None:
        now = time.monotonic()
        for t in [t for t, o in self._by.items() if o.until < now]:
            del self._by[t]


def resolve_hosts(host: str) -> set[str]:
    """Every address a device's host name stands for: the fetch comes from one of them."""
    try:
        return {ai[4][0] for ai in socket.getaddrinfo(host, None)}
    except OSError:
        return {host}


def base_url_for(host: str, port: int) -> str:
    """Where a device reaches this controller: DEVICE_URL when set (a proxy, a bridge network), else
    the local address the route to the device leaves from, on the web port."""
    if os.environ.get("DEVICE_URL"):
        return os.environ["DEVICE_URL"].rstrip("/")
    family, _, _, _, addr = socket.getaddrinfo(host, 6053, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.connect(addr)                 # UDP: picks the route, sends nothing
        local = s.getsockname()[0]
    return f"http://[{local}]:{port}" if ":" in local else f"http://{local}:{port}"


async def install(mgr, device_id: str, base: str, token: str) -> str:
    """Have one device fetch the model offered under token; returns "Phrase (id)". Raises UploadError."""
    try:
        answer = await mgr.call_action(device_id, INSTALL_ACTION, {
            "manifest_url": f"{base}{FETCH_PATH}/{token}/manifest.json",
            "model_url": f"{base}{FETCH_PATH}/{token}/model.tflite",
        }, timeout=40.0)
    except asyncio.TimeoutError:
        raise UploadError("the device did not answer in time") from None
    except Exception as e:  # noqa: BLE001 - the device's own message
        raise UploadError(str(e) or type(e).__name__) from None
    if isinstance(answer, dict) and answer.get("id"):
        return f"{answer.get('phrase', '')} ({answer['id']})"
    return "installed"
