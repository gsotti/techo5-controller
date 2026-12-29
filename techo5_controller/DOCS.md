# TECHO5 Controller

Set values once for all your TECHO5 Echo devices, a group or a single device, and see when something else
changes them. See the [project page](https://github.com/gsotti/techo5-controller) for how scopes and drift
work.

## First start

1. Start the app and open **TECHO5** in the sidebar.
2. Create the admin user straight away. Until you do, anyone who can reach port 8790 could do it first.
3. Devices found on the network appear as **pending**. Adopt each one using the key imported from Home
   Assistant, or paste its ESPHome encryption key.

The controller has its own sign-in, separate from Home Assistant. A sign-in lasts 30 days.

## Devices on another VLAN

mDNS does not cross VLANs by itself. Either add devices by IP address and port `6053`, or run an mDNS
repeater on your router. The firewall needs to allow:

| From | To | Port | For |
|---|---|---|---|
| Home Assistant | Echo devices | TCP 6053 | Control (the ESPHome integration uses it too) |
| Echo devices | Home Assistant | TCP 8790 | Downloading wake words and firmware |

## Network access

The dashboard is also at `http://<home-assistant-ip>:8790`. Keep that port on your own network. The
bundled database is not reachable over the network.

## Home Assistant access

The app can read your Home Assistant configuration folder but cannot change it. It uses it only to import
ESPHome keys. Turning off **Import keys from Home Assistant** stops the import, but the folder stays mounted.

## Backups

Home Assistant backups include the database, uploaded files and `secret.key`, which unlocks the stored
device keys. The app stops briefly while it is backed up.
