# TECHO5 Controller

A fleet controller for [TECHO5](https://github.com/HuskerMinion/techo5) Echo devices (Echo Dot, Show 5, ...).
TECHO5 devices speak the ESPHome native API and have no controller of their own. This app is a second API
client beside Home Assistant: it sets a value once for the whole fleet, a group or one device, keeps the
devices on it, and shows when something else changed a value.

![The dashboard: a device page with its settings in cards, one showing a value changed on the device](docs/screenshot.jpg)

The dashboard looks and works like a TECHO5 device's own setup page: a rail of tabs on the left (Devices,
Fleet, Groups, Audit, Settings, Models), and every page's settings in cards that open and close.

What it does:

- **Settings for the fleet**: one value for every device, a model, a group (nested) or one device; devices
  are kept on it, and a value changed elsewhere shows as drift.
- **Wake words**: a library the controller installs on every device, and removes from them again.
- **Firmware**: your own builds offered to the devices, each device's update status, and a staged
  rollout over pilot devices.
- **Backups**: each device's settings, daily and encrypted, restored onto it or a replacement; and the
  installer's backup of each unit, the way back to Fire OS.
- **Watching**: offline alerts to a webhook, and each device's log in its page.
- **Home Assistant**: PSKs imported from it, and the dashboard in its sidebar (an app or hass_ingress).

## Run

```sh
cp .env.example .env        # set POSTGRES_PASSWORD (openssl rand -base64 24)
docker compose up -d --build
```

Compose starts the controller and a Postgres 17 database for it (data in `./pgdata`, published on
`127.0.0.1` only). Open `http://<host>:8790`: on first start a setup page asks for the admin username and
password. Add more users and change passwords later under **Settings**. The container uses host networking
so mDNS discovery sees the LAN. `./data` keeps `secret.key`, which decrypts the stored PSKs.

Upgrading from a version that used SQLite: keep `./data` mounted. On the first start with an empty
Postgres database, `data/techo5ctl.db` is imported once and renamed to `techo5ctl.db.migrated`. Everyone
signs in again.

Without Docker: `pip install -r requirements.txt`, point the `POSTGRES_*` variables at a database, and run
`DATA_DIR=./data python -m techo5ctl`.

| Variable | Meaning |
|---|---|
| `WEB_PORT` | dashboard port (8790) |
| `POSTGRES_HOST`, `POSTGRES_PORT` | database server (`127.0.0.1`, `5432`) |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | database, and the login compose creates it with (no password needed when `POSTGRES_HOST` is a socket directory) |
| `POSTGRES_SSLMODE` | optional, for a Postgres elsewhere (`require`, `verify-full`, ...) |
| `ADMIN_PASSWORD` | optional: creates user `admin` with it on first start instead of the setup page |
| `HA_STORAGE` | path to Home Assistant's `.storage` (mounted), to import device PSKs |
| `FRAME_ANCESTORS` | who may show the dashboard in a frame: `'none'` (default), `'self'` (the HA app) or origins |
| `INGRESS_TOKEN` | optional, at least 32 characters: signs in requests that carry it, for Home Assistant's sidebar through hass_ingress (below) |
| `DISCOVERY` | `1` browses `_esphomelib._tcp` for TECHO5 devices |
| `LOG_LEVEL` | `INFO`, `DEBUG`, ... |
| `DEVICE_LOG_LEVEL` | how much of the devices' own logs the controller takes (in memory, the newest 2000 lines per device): `error`, `warn`, `info` (default), `debug` or `off` |

### Home Assistant app

On Home Assistant OS the controller can also run as a Home Assistant app, with the dashboard in the
sidebar and its own PostgreSQL inside the app: add this repository's URL under **Settings → Apps → App
store → ⋮ → Repositories** and install **TECHO5 Controller**. See
[docs/home-assistant-app.md](docs/home-assistant-app.md).

### In Home Assistant's sidebar without the app

Running it with Docker beside Home Assistant (not as an app), the
[hass_ingress](https://github.com/lovelylain/hass_ingress) integration can put the dashboard in Home
Assistant's sidebar through Home Assistant itself, so it needs no address of its own. Set
`FRAME_ANCESTORS="'self'"` and, to skip the controller's own sign-in there, an `INGRESS_TOKEN`
(`openssl rand -hex 32`); hass_ingress then sends it with every request:

```yaml
# configuration.yaml; the same token in secrets.yaml as techo5_ingress_token
ingress:
  techo5:
    title: TECHO5
    icon: mdi:speaker-multiple
    require_admin: true
    url: http://127.0.0.1:8790
    headers:
      X-Techo5-Ingress-Token: !secret techo5_ingress_token
      X-Techo5-Ingress-User: $username
```

The dashboard then signs in as `<Home Assistant user> (Home Assistant)`, which the audit log shows.
Treat the token like a password: whoever sends it is signed in, by whatever way they reach the port.
Without it, the sidebar shows the controller's sign-in page.

## Adopt devices

Devices found by mDNS (`platform=echolocal`) appear as **pending**. Adopt one by giving its Noise PSK: paste
it (the key Home Assistant uses, base64, 32 bytes), or use the HA import when `HA_STORAGE` is mounted. A
device can also be added by host and port. PSKs are stored encrypted (`data/secret.key`).

## Keeping the fleet running

- **Offline alerts** (Settings): when a device has been offline for a set number of minutes, the controller
  sends a JSON POST to a webhook, and another when it is back (`event`, `device_id`, `name`, `minutes`,
  `message`, ...). With Home Assistant: an automation with a Webhook trigger that sends
  `{{ trigger.json.message }}` as a notification. Devices unplugged on purpose can be left out. A restart
  of the controller does not alert for every device: time offline is counted from the start at the earliest.

  ```yaml
  # Home Assistant: the webhook is http://<home-assistant>:8123/api/webhook/techo5-offline
  automation:
    - alias: TECHO5 device offline
      triggers:
        - trigger: webhook
          webhook_id: techo5-offline
          allowed_methods: [POST]
          local_only: true
      actions:
        - action: notify.notify
          data:
            title: TECHO5
            message: "{{ trigger.json.message }}"
  ```
- **Wake words**: removing a word from the library can remove it from every device too (the action
  `wake_word_remove`), offline ones when they connect. Built-in words are never removed this way.
- **Firmware**: the Firmware page shows what each device runs, what it is offered, the last update's
  outcome, a running install's progress and its free space (with a warning when a build may not fit), and
  can have a device check or install. **Staged rollout**: with pilot devices chosen, a new build goes to them
  first; the others keep being offered the build before it (never nothing, as a device offered nothing asks
  its release channel). Release it by hand or after a set number of hours once every pilot runs it.
  `python -m techo5ctl.firmware release --arch <arch>` does it from a shell.
- **Backups**: each device's settings file (its setup page's, without keys, tokens or passwords) is taken
  once a day and kept encrypted in the database; an unchanged one only marks the newest as current. On a
  device's page: back up now, download, or restore a backup onto it, its own or another device's (a
  replacement). The device says what a backup would change before it is applied; then its software restarts.
- **The way back to Fire OS**: the backup an installer made of a unit before TECHO5 went on it
  (`backups/<serial>/`: Fire OS's partitions, the speaker tuning, the Home Assistant key) can be kept here
  per device, as a copy of the one on the computer that ran the installer. Upload the folder, or a
  `.zip`/`.tar(.gz)` of it, on the device's page; a `SHA256SUMS` beside the files is checked. It comes back
  as a `.tar` in the same layout, or file by file. Kept encrypted under `data/stock/`, and kept when the
  device is removed. Writing it back goes as the installer's guide says (TWRP or fastboot), not from the
  controller. For uploads too large for a proxy in between:
  `docker compose exec techo5-controller python -m techo5ctl.stock add --device <id> /path/in/container`.
- **Logs**: each device's page shows its log as it sends it over the API link, live while it is online and
  the last lines before it went offline. Kept in memory only.

## Scopes

Each setting is an ESPHome entity (`switch`, `number`, `select`, `text`), keyed by its object id (`volume`,
`microphone_mixing`, ...). The catalog comes from the devices themselves, so a control is only offered for
devices that have it.

A value resolves per key, most specific wins:

```
fleet  ->  model (biscuit, cannoli, cronos)  ->  groups (root to leaf)  ->  device
```

A scope stores only the keys it sets; the rest inherit. Deleting a value ("reset to inherit") falls back to
the next scope up. A key no scope sets is unmanaged and never written. Security-related keys (mic mute, SSH,
remote API, ...) are device-only. The device's value is rewritten on connect and whenever a scope changes.

If a value is changed elsewhere (Home Assistant, the screen), the key shows as **drift**. The `drift_policy`
is `report` (default; re-apply or keep it as a device override) or `enforce` (re-applied after 5 s).

## Try it without hardware

`tools/fakedevice` simulates a biscuit, cannoli and cronos with the entity lists dumped from the real TECHO5
registry, over the same library TECHO5 uses.

```sh
cd tools/fakedevice && go run . --count 3 --psk "$(python3 -c 'import os,base64;print(base64.b64encode(os.urandom(32)).decode())')"
# or: docker compose --profile sim up   (PSK from FAKE_PSK)
```

Devices listen on 6053, 6054, ... and advertise over mDNS. `http://127.0.0.1:7053/state` shows the values,
`/log` the writes received, `POST /set?key=volume&value=12` simulates Home Assistant changing a value, and
`--chaos 20s` does that at random. `tests/e2e/run.sh` runs the controller against three of them.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CLAUDE.md](CLAUDE.md) for the layout, commands and rules, and
[PLAN.md](PLAN.md) for the design and the REST contract. The dashboard runs without a backend at
`techo5ctl/static/index.html?mock=1&auth=1` from any static file server.

## Security

The controller stores your devices' encryption keys and can change every setting on them. Keep it on your
LAN or behind a VPN; see [SECURITY.md](SECURITY.md).

## License

MIT, see [LICENSE](LICENSE). Third-party parts (Preact, htm, the TECHO5 setup page style and entity lists)
are listed in [NOTICE](NOTICE). Not affiliated with Amazon; Echo is a trademark of Amazon.com, Inc.
