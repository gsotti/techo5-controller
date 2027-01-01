from techo5ctl import levels, sections
from techo5ctl.levels import EXPERT, INTERMEDIATE, SIMPLE


def test_levels_of_known_and_unknown_keys():
    assert levels.level_of("volume") == SIMPLE and levels.level_of("wake_word_1") == SIMPLE
    assert levels.level_of("airplay_2") == INTERMEDIATE
    assert levels.level_of("wake_threshold_1") == EXPERT and levels.level_of("ssh") == EXPERT
    assert levels.level_of("some_new_threshold") == EXPERT          # unknown: by its name
    assert levels.level_of("some_new_switch") == INTERMEDIATE


def test_importance_order_and_lists_agree():
    assert len(set(levels.IMPORTANCE)) == len(levels.IMPORTANCE)
    assert levels.rank_of("volume") < levels.rank_of("bass") < levels.rank_of("ssh")
    assert levels.rank_of("never_heard_of") == len(levels.IMPORTANCE)
    listed = set(levels.IMPORTANCE)
    assert levels._SIMPLE <= listed and levels._EXPERT <= listed
    assert not levels._SIMPLE & levels._EXPERT


def test_slot_names_and_annotate():
    assert levels.slot_name("wake_threshold_2", "Wake word threshold") == "Wake word threshold (word 2)"
    assert levels.slot_name("wake_word_1", "Wake word 1") == "Wake word 1"
    assert levels.slot_name("volume", "Volume") == "Volume"
    m = levels.annotate("wake_light_minutes", {"name": "Wake light minutes", "kind": "number", "section": "Wake word"})
    assert m["section"] == "Alarms & timers" and m["level"] == SIMPLE
    assert m["section_rank"] == sections.SECTION_ORDER.index("Alarms & timers")
    assert levels.annotate("x", None) is None


def test_sections_order_starts_with_the_everyday_ones():
    assert sections.SECTION_ORDER[:3] == ["Speaker", "Wake word", "Alarms & timers"]
    assert sections.section_for("min_cores") == "System" and sections.section_for("max_think_1") == "Assistant"


def test_the_settings_new_in_the_firmware():
    assert levels.level_of("time_zone") == SIMPLE and levels.level_of("temperature_units") == SIMPLE
    assert levels.level_of("spotify_bitrate") == INTERMEDIATE and levels.level_of("time_server") == EXPERT
    assert sections.section_for("time_zone") == "System" and sections.section_for("spotify_bitrate") == "Media & streaming"
    assert not sections.is_protected("time_zone")


def test_how_the_screen_looks_is_simple():
    # #13: the skin and the rest of the screen's look are what people set on a display first
    for key in ("screen_skin", "screen_theme_mode", "screen_theme", "screen_font", "screen_clock_style",
                "screen_text_size", "screen_language"):
        assert levels.level_of(key) == SIMPLE, key
        assert sections.section_for(key) == "Screen", key
        assert not sections.is_protected(key), key
    assert levels.level_of("screen_night_hours") == INTERMEDIATE
