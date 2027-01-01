"""How deep a setting is (simple, intermediate, expert) and how important it is within its section.

Simple is what a household changes: loudness, the wake word, alarms, the clock, the light, privacy
switches people know. Intermediate is the rest of the everyday features. Expert is tuning (thresholds,
buffers, timings), internals (codecs, CPU, echo cancellers) and doors a network admin opens (SSH,
remote API, plain SIP). Within a level, settings come in the order of IMPORTANCE below.

Pure: no I/O. A key the lists do not know gets a level from its name (EXPERT_HINTS) and sorts last.
"""
from __future__ import annotations

import re

SIMPLE, INTERMEDIATE, EXPERT = 1, 2, 3
LEVEL_NAMES = {SIMPLE: "simple", INTERMEDIATE: "intermediate", EXPERT: "expert"}

# Most important first, across the whole device. Keys not listed sort after these, by key.
IMPORTANCE: list[str] = [
    # what people reach for
    "device_name", "volume", "wake_word_1", "mic_mute", "wake_word_2", "voice_volume", "night_volume", "quiet_hours",
    "alarm_sound", "alarm_snooze_length", "alarms_on", "alarm_gets_louder", "alarm_ring_length",
    "wake_light_minutes", "alarm_words", "sleep_timer",
    "wall_clock", "weather_source", "time_zone", "temperature_units",
    # how the screen looks (#13)
    "screen_skin", "screen_theme_mode", "screen_theme", "screen_font", "screen_clock_style", "screen_text_size", "screen_language",
    "ring_volume", "mute_led_brightness", "ring_muted", "room_reaction", "failure_effect",
    "stop_word", "wake_tone_1", "wake_effect_1", "wake_tone_2", "wake_effect_2",
    "bass", "treble", "clearer_speech", "louder_speech", "speaker_eq", "louder_top_volume", "audio_output",
    "spotify_connect", "spotify_bitrate", "spotify_normalize", "airplay", "airplay_2", "airplay_sets_volume", "dlna", "snapcast", "snapcast_server",
    "sendspin", "media_on_turn", "media_duck_level",
    "bluetooth_pairing", "bluetooth_phone_pairing", "bluetooth_sets_volume", "bluetooth_proxy",
    "call_volume", "phone_ring_sound", "intercom_drop_in", "intercom_do_not_disturb",
    "intercom_auto_answer_delay", "call_contacts_by_voice", "hangup_word", "hear_call_under_assistant",
    "assistant_replies_into_calls",
    "baby_monitor", "baby_monitor_light", "update_automatically",
    "thinking_effect_1", "replying_effect_1", "thinking_effect_2", "replying_effect_2",
    "follow_up_1", "follow_ups_1", "follow_up_tone_1", "follow_up_2", "follow_ups_2", "follow_up_tone_2",
    "home_assistant_sounds", "nearest_device_answers", "clap_gesture", "clap_sensitivity",
    "presence_detection", "presence_sensitivity", "wake_word_during_calls", "wake_call_1", "wake_call_2",
    "volume_up_word", "volume_down_word", "next_song_word",
    "noise_layer_1", "noise_layer_2", "ambient_noise_sensor", "microphone_sensitivity",
    "microphone_noise_reduction", "microphone_cancel_echo", "microphone_leveling",
    "headphone_jack_sleep", "wifi_quiet_hours", "wifi_quiet_hours_start", "wifi_quiet_hours_end",
    "setup_page", "settings_sharing", "send_voice_text", "keep_recordings_1", "keep_recordings_2",
    "keep_wake_clips", "send_wake_clips_to", "send_wake_direction", "record_takes",
    # tuning
    "wake_threshold_1", "wake_threshold_2", "wake_playing_threshold_1", "wake_playing_threshold_2",
    "stop_word_sensitivity", "max_listen_1", "max_listen_2", "max_think_1", "max_think_2",
    "microphone_end_of_speech", "microphone_end_of_speech_pause", "microphone_gain",
    "microphone_preroll_with_sound", "microphone_mixing", "microphone_echo_canceller",
    "microphone_asp_selected", "speaker_gain", "duck_on_near_miss",
    "confirm_wake_with_home_assistant", "confirm_threshold", "confirm_below_nearest_score",
    "nearest_device_window", "nearest_device_offset", "wake_word_on_home_assistant",
    "hangup_word_threshold", "volume_up_word_threshold", "volume_down_word_threshold",
    "next_song_word_threshold", "reply_delivery_1", "reply_delivery_2", "reply_buffer_1", "reply_buffer_2",
    "voice_resampling", "sendspin_delay", "bluetooth_secure_connections", "bluetooth_proxy_connections",
    # doors and internals
    "time_server", "update_channel", "setup_https", "remote_api", "ssh", "phone_plain_sip", "insecure_tls",
    "min_cores", "metrics_interval",
]
_RANK = {k: i for i, k in enumerate(IMPORTANCE)}

_SIMPLE = {
    "device_name", "volume", "wake_word_1", "wake_word_2", "mic_mute", "voice_volume", "night_volume", "quiet_hours",
    "alarm_sound", "alarm_snooze_length", "alarms_on", "alarm_gets_louder", "alarm_ring_length",
    "wake_light_minutes", "sleep_timer", "wall_clock", "weather_source", "time_zone", "temperature_units", "ring_volume",
    "mute_led_brightness", "stop_word", "wake_tone_1", "bass", "treble", "clearer_speech",
    "screen_skin", "screen_theme_mode", "screen_theme", "screen_font", "screen_clock_style", "screen_text_size", "screen_language",
    "spotify_connect", "airplay", "bluetooth_pairing", "call_volume", "phone_ring_sound",
    "intercom_drop_in", "intercom_do_not_disturb", "baby_monitor", "update_automatically",
}
_EXPERT = {
    "wake_threshold_1", "wake_threshold_2", "wake_playing_threshold_1", "wake_playing_threshold_2",
    "stop_word_sensitivity", "max_listen_1", "max_listen_2", "max_think_1", "max_think_2",
    "microphone_end_of_speech", "microphone_end_of_speech_pause", "microphone_gain",
    "microphone_preroll_with_sound", "microphone_mixing", "microphone_echo_canceller",
    "microphone_asp_selected", "speaker_gain", "duck_on_near_miss", "confirm_wake_with_home_assistant",
    "confirm_threshold", "confirm_below_nearest_score", "nearest_device_window", "nearest_device_offset",
    "wake_word_on_home_assistant", "hangup_word_threshold", "volume_up_word_threshold",
    "volume_down_word_threshold", "next_song_word_threshold", "reply_delivery_1", "reply_delivery_2",
    "reply_buffer_1", "reply_buffer_2", "voice_resampling", "sendspin_delay",
    "bluetooth_secure_connections", "bluetooth_proxy_connections", "update_channel", "setup_https",
    "remote_api", "ssh", "phone_plain_sip", "time_server", "insecure_tls", "min_cores", "metrics_interval",
    "record_takes", "keep_wake_clips", "send_wake_clips_to", "send_wake_direction", "keep_recordings_1",
    "keep_recordings_2", "settings_sharing", "send_voice_text", "snapcast_server", "presence_sensitivity",
    "ambient_noise_sensor", "headphone_jack_sleep", "bluetooth_proxy",
}
EXPERT_HINTS = re.compile(r"threshold|sensitivity_\d|buffer|window|offset|score|cores|metrics|resampl|"
                          r"_delay$|_gain$|canceller|asp_|tls|ssh|sip|debug|_ms$")


def level_of(key: str) -> int:
    if key in _SIMPLE:
        return SIMPLE
    if key in _EXPERT:
        return EXPERT
    if key in _RANK:
        return INTERMEDIATE
    return EXPERT if EXPERT_HINTS.search(key) else INTERMEDIATE


def rank_of(key: str) -> int:
    return _RANK.get(key, len(_RANK))


def slot_name(key: str, name: str | None) -> str:
    """Settings that exist once per wake word slot share a name on the device ("Wake word threshold"
    twice): say which slot. The wake word selects already carry their number."""
    m = re.search(r"_(\d)$", key)
    name = name or key
    if m and not re.search(r"\d", name):
        return f"{name} (word {m.group(1)})"
    return name


def annotate(key: str, meta: dict | None) -> dict | None:
    """A copy of a catalog entry with the section, level and importance it is shown with."""
    if meta is None:
        return None
    from .sections import SECTION_ORDER, section_for
    section = section_for(key)
    return {**meta, "section": section, "name": slot_name(key, meta.get("name")),
            "level": level_of(key), "rank": rank_of(key),
            "section_rank": SECTION_ORDER.index(section) if section in SECTION_ORDER else len(SECTION_ORDER)}
