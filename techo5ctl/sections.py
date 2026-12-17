"""Entity object_id -> UI section, and the PROTECTED key set.

Sections are derived from the key prefix (longest matching prefix wins). Anything unknown is "Other".
PROTECTED keys can only be set on a single device (never inherited, never set fleet/model/group wide):
they open a door to the network, to the microphones/camera, or can lock someone out. The list follows
TECHO5's own Remote API read-only list (echod/internal/feature/remote/entities.go) minus pure tuning
knobs (thresholds, listen limits), which are safe to manage fleet-wide.
"""
from __future__ import annotations

# Most used first: the order the cards come in.
SECTION_ORDER = [
    "Speaker", "Wake word", "Alarms & timers", "Screen", "Slideshow", "Calendar", "Ring light", "Assistant",
    "Media & streaming", "Bluetooth", "Calls & intercom", "Microphone", "Home", "Privacy & security",
    "Updates", "Network", "System", "Diagnostics", "Other",
]

# (prefix, section). Matched as key == prefix or key.startswith(prefix + "_"); longest prefix wins.
_PREFIXES: list[tuple[str, str]] = [
    ("speaker", "Speaker"), ("volume", "Speaker"), ("louder", "Speaker"), ("sounding", "Speaker"),
    ("equalizer", "Speaker"), ("bass", "Speaker"), ("treble", "Speaker"), ("chime", "Speaker"),
    ("microphone", "Microphone"), ("mic", "Microphone"), ("noise", "Microphone"), ("ambient_noise", "Microphone"),
    ("wake", "Wake word"), ("stop_word", "Wake word"), ("confirm", "Wake word"), ("max_listen", "Wake word"),
    ("nearest", "Wake word"), ("clap", "Wake word"),
    ("voice", "Assistant"), ("thinking", "Assistant"), ("replying", "Assistant"), ("reply", "Assistant"),
    ("assistant", "Assistant"), ("send_voice", "Assistant"),
    ("ring", "Ring light"), ("segment", "Ring light"), ("led", "Ring light"), ("light", "Ring light"),
    ("media", "Media & streaming"), ("radio", "Media & streaming"), ("airplay", "Media & streaming"),
    ("spotify", "Media & streaming"), ("dlna", "Media & streaming"), ("snapcast", "Media & streaming"),
    ("sendspin", "Media & streaming"), ("cast", "Media & streaming"), ("video", "Media & streaming"),
    ("play", "Media & streaming"), ("previous", "Media & streaming"), ("next_track", "Media & streaming"),
    ("resume", "Media & streaming"),
    ("bluetooth", "Bluetooth"),
    ("phone", "Calls & intercom"), ("call", "Calls & intercom"), ("intercom", "Calls & intercom"),
    ("hangup", "Calls & intercom"), ("hear_call", "Calls & intercom"), ("talk", "Calls & intercom"),
    ("alarm", "Alarms & timers"), ("timer", "Alarms & timers"), ("sleep", "Alarms & timers"),
    ("screen", "Screen"), ("wall", "Screen"), ("clock", "Screen"), ("display", "Screen"),
    ("brightness", "Screen"), ("night", "Screen"), ("weather", "Screen"), ("todo", "Screen"),
    ("slideshow", "Slideshow"), ("immich", "Slideshow"), ("photo", "Slideshow"), ("tessera", "Slideshow"),
    ("calendar", "Calendar"),
    ("home", "Home"), ("camera", "Home"), ("room", "Home"), ("presence", "Home"), ("person", "Home"),
    ("radar", "Home"), ("gestures", "Home"), ("notify", "Home"), ("follow", "Home"),
    ("baby", "Privacy & security"), ("record", "Privacy & security"), ("keep", "Privacy & security"),
    ("send_wake", "Privacy & security"), ("settings", "Privacy & security"), ("ssh", "Privacy & security"),
    ("remote", "Privacy & security"), ("insecure", "Privacy & security"), ("setup", "Privacy & security"),
    ("privacy", "Privacy & security"), ("security", "Privacy & security"),
    ("update", "Updates"), ("check_for", "Updates"), ("restart", "Updates"), ("purge", "Updates"),
    ("wifi", "Network"), ("network", "Network"), ("tailscale", "Network"), ("tailnet", "Network"),
    ("ethernet", "Network"), ("dns", "Network"), ("proxy", "Network"),
    ("cpu", "Diagnostics"), ("memory", "Diagnostics"), ("temperature", "Diagnostics"), ("uptime", "Diagnostics"),
    ("worst", "Diagnostics"), ("last", "Diagnostics"), ("debug", "Diagnostics"), ("log", "Diagnostics"),
]

# Exact keys that beat the prefix rules.
_EXACT: dict[str, str] = {
    "mic_mute": "Microphone", "talk_back": "Calls & intercom", "send_voice_text": "Privacy & security",
    "wifi_quiet_hours": "Network", "camera_web_access": "Privacy & security",
    "screen_web_access": "Privacy & security", "screen_camera_dot": "Privacy & security",
    "remote_adb": "Privacy & security", "bluetooth_proxy": "Bluetooth", "ambient_noise_sensor": "Microphone",
    "clap_gesture": "Wake word", "clap_sensitivity": "Wake word", "presence_sensitivity": "Home",
    "stop_word": "Wake word", "hangup_word": "Calls & intercom", "hangup_word_threshold": "Calls & intercom",
    "intercom_drop_in": "Privacy & security", "camera_live": "Privacy & security",
    "camera_streaming": "Privacy & security", "camera_login_from_ha": "Privacy & security",
    "setup_remote": "Network", "setup_tailnet_only": "Network", "setup_https": "Network",
    "check_for_updates": "Updates", "update_automatically": "Updates", "update_channel": "Updates",
    # where people look for them, rather than where their name points
    "wake_light_minutes": "Alarms & timers", "alarms_on": "Alarms & timers", "noise_layer_1": "Alarms & timers",
    "noise_layer_2": "Alarms & timers", "night_volume": "Speaker", "quiet_hours": "Speaker",
    "audio_output": "Speaker", "headphone_jack_sleep": "Speaker", "clearer_speech": "Speaker",
    "duck_on_near_miss": "Media & streaming", "next_song_word": "Media & streaming",
    "next_song_word_threshold": "Media & streaming", "failure_effect": "Ring light",
    "mute_led_brightness": "Ring light", "room_reaction": "Ring light",
    "max_think_1": "Assistant", "max_think_2": "Assistant", "max_listen_1": "Assistant", "max_listen_2": "Assistant",
    "follow_up_1": "Assistant", "follow_up_2": "Assistant", "follow_ups_1": "Assistant", "follow_ups_2": "Assistant",
    "follow_up_tone_1": "Assistant", "follow_up_tone_2": "Assistant",
    "min_cores": "System", "metrics_interval": "System",
    "device_name": "System", "time_zone": "System", "time_server": "System", "temperature_units": "Screen",
}

PROTECTED: frozenset[str] = frozenset({
    # Doors on the network, and the API itself
    "remote_api", "ssh", "setup_page", "camera_web_access", "screen_web_access", "remote_adb",
    "insecure_tls", "airplay", "airplay_2", "spotify_connect", "dlna", "dlna_video", "video", "sendspin",
    "bluetooth_proxy", "bluetooth_proxy_connections", "snapcast", "snapcast_server", "cast",
    "tailscale", "setup_remote", "setup_let_in", "setup_tailnet_only", "setup_https",
    # Network access (a device taken off the network is out of reach)
    "wifi_quiet_hours", "wifi_quiet_hours_start", "wifi_quiet_hours_end",
    # Listening, watching, keeping
    "mic_mute", "microphone_asp_selected", "intercom_drop_in", "talk_back", "record_takes", "baby_monitor",
    "baby_monitor_light", "camera_live", "camera_streaming", "camera_login_from_ha", "screen_camera_dot",
    "keep_wake_clips", "send_wake_clips_to", "keep_recordings_1", "keep_recordings_2", "presence",
    "presence_detection", "gestures", "person_detection", "wake_word_on_home_assistant",
    "confirm_wake_with_home_assistant", "send_wake_direction", "send_voice_text", "ambient_noise_sensor",
    "clap_gesture", "clock_hold_gesture", "nearest_device_answers", "settings_sharing",
    # Calls
    "phone", "phone_answer", "phone_hangup", "phone_peer", "wake_word_during_calls",
    "assistant_replies_into_calls", "hear_call_under_assistant", "call_contacts_by_voice",
    "wake_call_1", "wake_call_2", "phone_plain_sip",
    # The device's own name: one per device, never a fleet-wide value
    "device_name",
    # Who can get in
    "settings_lock", "bluetooth_pairing", "bluetooth_phone_pairing", "bluetooth_forget",
    "bluetooth_forget_phones", "bluetooth_secure_connections",
    # What it runs. update_automatically is not here: updates come from this controller, signed with its
    # key, so installing them on its own is the owner's fleet-wide choice.
    "update_channel", "check_for_updates",
})


def section_for(key: str) -> str:
    if key in _EXACT:
        return _EXACT[key]
    best, best_len = "Other", -1
    for prefix, section in _PREFIXES:
        if (key == prefix or key.startswith(prefix + "_")) and len(prefix) > best_len:
            best, best_len = section, len(prefix)
    return best


def is_protected(key: str) -> bool:
    return key in PROTECTED
