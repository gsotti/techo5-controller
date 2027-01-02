# Security

The controller holds the Noise PSKs of your TECHO5 devices and can change every setting on them, so treat
it like Home Assistant itself.

## Running it safely

- Keep it on your LAN or behind a VPN. Do not expose port 8790 to the internet.
- Finish the first-start setup page right away (or set `ADMIN_PASSWORD`): until a user exists, whoever
  reaches the dashboard first chooses the admin password. Use strong passwords; put it behind HTTPS (a
  reverse proxy) if anyone else shares the network.
- The database (Postgres, `./pgdata`) and `data/secret.key`, which decrypts the stored PSKs, belong
  together: anyone with both can talk to your devices. Back them up and keep them private. Compose
  publishes Postgres on `127.0.0.1` only.
- Writes from other origins (another site, or another port on the same host) are refused, failed sign-ins
  are throttled per address, and session tokens are stored only as hashes.
- `INGRESS_TOKEN`, if set, signs in any request that carries it (for Home Assistant's sidebar through
  hass_ingress). Keep it as secret as a password; leave it unset when you don't use that.
- Protected settings (microphone mute, SSH, setup page, remote API, update install, settings lock) are
  device-only by design and are never pushed from fleet, model or group scopes.

- Settings backups hold no keys, tokens or passwords (the device leaves them out of its settings file),
  but do name rooms, devices and servers; they are kept Fernet-encrypted with `data/secret.key`, like the
  PSKs. Downloading and restoring one is audited. To take a backup or restore one, the controller opens a
  device's setup page for a moment and lets itself in from the API link, as it does to send a wake word.
- The installers' backups (the way back to Fire OS) hold each unit's own keys, calibration and its Home
  Assistant key. They are kept under `data/stock/`, encrypted in 1 MiB chunks with AES-256-GCM under a key
  derived from `data/secret.key`; an upload passes through `data/stock/.incoming` (an archive briefly in
  the clear there while it is unpacked). Each upload, download and delete is audited.
- The devices' logs are kept in memory only (never on disk or in the controller's own log); they can name
  rooms and devices. `DEVICE_LOG_LEVEL=off` turns them off.
- The offline-alert webhook is an address the signed-in users choose; the controller POSTs device names and
  addresses to it.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's **Report a vulnerability** (Security tab → Advisories) on
this repository, with steps to reproduce and the version (`TECHO5CTL_VERSION`, shown in `/healthz`).
