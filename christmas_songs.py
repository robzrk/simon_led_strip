#!/usr/bin/env python3
"""Polyphonic Christmas song library & warm chime/celesta synthesizer.

Contains 8 kid-favorite Christmas classics (~5 minutes total) arranged with:
  - Melody (sparkling glockenspiel / music-box / celesta voice)
  - Warm harmony chords (soft triangle/sine pad)
  - Bouncy bassline (warm low sine/triangle)
  - Optional rhythmic sleigh-bell shimmer on upbeat tracks

Synthesizes smooth 22,050 Hz 16-bit PCM using numpy for playback through
`./pio_pdm_audio` (2 MHz 1-bit Sigma-Delta PDM DAC on Raspberry Pi 5 GPIO18).
"""

import numpy as np

SAMPLE_RATE = 22050

# Equal-temperament note frequencies (Hz, A4 = 440 Hz)
NOTE_FREQ = {
    "REST": 0.0,
    "C3": 130.81, "D3": 146.83, "E3": 164.81, "F3": 174.61,
    "G3": 196.00, "A3": 220.00, "Bb3": 233.08, "B3": 246.94,
    "C4": 261.63, "C#4": 277.18, "D4": 293.66, "Eb4": 311.13,
    "E4": 329.63, "F4": 349.23, "F#4": 369.99, "G4": 392.00,
    "Ab4": 415.30, "A4": 440.00, "Bb4": 466.16, "B4": 493.88,
    "C5": 523.25, "C#5": 554.37, "D5": 587.33, "Eb5": 622.25,
    "E5": 659.25, "F5": 698.46, "F#5": 739.99, "G5": 783.99,
    "Ab5": 830.61, "A5": 880.00, "Bb5": 932.33, "B5": 987.77,
    "C6": 1046.50,
}

# Warm chord voicings (in octave 3-4 so they support without muddying the melody)
CHORDS = {
    None: [],
    "C": ["C4", "E4", "G4"],
    "F": ["C4", "F4", "A4"],
    "G": ["B3", "D4", "G4"],
    "G7": ["B3", "D4", "F4", "G4"],
    "Am": ["C4", "E4", "A4"],
    "Dm": ["D4", "F4", "A4"],
    "D7": ["C4", "D4", "F#4", "A4"],
    "Em": ["B3", "E4", "G4"],
    "C7": ["C4", "E4", "G4", "Bb4"],
}

BASS_NOTE = {
    None: None,
    "C": "C3",
    "F": "F3",
    "G": "G3",
    "G7": "G3",
    "Am": "A3",
    "Dm": "D3",
    "D7": "D3",
    "Em": "E3",
    "C7": "C3",
}


# ---------------------------------------------------------------------------
# Song definitions
# Each melody entry: (note_name, beats, chord_name_or_None, effect_cue)
# ---------------------------------------------------------------------------

def _make_jingle_bells():
    """Song 1: Jingle Bells — Verse + Double Chorus (~46 s @ 148 BPM)."""
    notes = [
        # Verse: "Dashing through the snow, in a one-horse open sleigh,"
        ("G4", 1.0, "C", "single_spark"), ("E5", 1.0, "C", "single_spark"),
        ("D5", 1.0, "C", "single_spark"), ("C5", 1.0, "C", "single_spark"),
        ("G4", 3.0, "C", "fairytwinkle_warm"), ("G4", 0.5, "C", "fairytwinkle_warm"), ("G4", 0.5, "C", "fairytwinkle_warm"),
        ("G4", 1.0, "C", "dark_ends_to_mid"), ("E5", 1.0, "C", "dark_ends_to_mid"),
        ("D5", 1.0, "C", "dark_ends_to_mid"), ("C5", 1.0, "C", "dark_ends_to_mid"),
        ("A4", 3.5, "F", "dark_ends_to_mid"), ("REST", 0.5, "F", "rest"),
        # "O'er the fields we go, laughing all the way!"
        ("A4", 1.0, "F", "candy_cane_chase"), ("F5", 1.0, "F", "candy_cane_chase"),
        ("E5", 1.0, "F", "candy_cane_chase"), ("D5", 1.0, "F", "candy_cane_chase"),
        ("B4", 3.5, "G7", "candy_cane_chase"), ("REST", 0.5, "G7", "rest"),
        ("G5", 1.0, "G7", "sleigh_comet"), ("G5", 1.0, "G7", "sleigh_comet"),
        ("F5", 1.0, "G7", "sleigh_comet"), ("D5", 1.0, "G7", "sleigh_comet"),
        ("E5", 3.5, "C", "way_sparkle"), ("REST", 0.5, "C", "rest"),

        # Chorus 1: "Jingle bells, jingle bells, jingle all the way!"
        ("E5", 1.0, "C", "chorus_lr"), ("E5", 1.0, "C", "chorus_lr"), ("E5", 2.0, "C", "chorus_lr"),
        ("E5", 1.0, "C", "chorus_rl"), ("E5", 1.0, "C", "chorus_rl"), ("E5", 2.0, "C", "chorus_rl"),
        ("E5", 1.0, "C", "chorus_5"), ("G5", 1.0, "C", "chorus_5"),
        ("C5", 1.5, "C", "chorus_5"), ("D5", 0.5, "C", "chorus_5"),
        ("E5", 3.5, "C", "way_sparkle"), ("REST", 0.5, "C", "rest"),
        # "Oh what fun it is to ride in a one-horse open sleigh!"
        ("F5", 1.0, "F", "twinklefox_c9"), ("F5", 1.0, "F", "twinklefox_c9"),
        ("F5", 1.5, "F", "twinklefox_c9"), ("F5", 0.5, "F", "twinklefox_c9"),
        ("F5", 1.0, "F", "juggle_balls"), ("E5", 1.0, "C", "juggle_balls"),
        ("E5", 1.0, "C", "juggle_balls"), ("E5", 0.5, "C", "juggle_balls"), ("E5", 0.5, "C", "juggle_balls"),
        ("E5", 1.0, "D7", "theater_christmas"), ("D5", 1.0, "D7", "theater_christmas"),
        ("D5", 1.0, "D7", "theater_christmas"), ("E5", 1.0, "D7", "theater_christmas"),
        ("D5", 2.0, "G", "theater_christmas"), ("G5", 2.0, "G7", "sleigh_rise"),

        # Chorus 2: "Jingle bells, jingle bells, jingle all the way!"
        ("E5", 1.0, "C", "chorus_lr"), ("E5", 1.0, "C", "chorus_lr"), ("E5", 2.0, "C", "chorus_lr"),
        ("E5", 1.0, "C", "chorus_rl"), ("E5", 1.0, "C", "chorus_rl"), ("E5", 2.0, "C", "chorus_rl"),
        ("E5", 1.0, "C", "chorus_5"), ("G5", 1.0, "C", "chorus_5"),
        ("C5", 1.5, "C", "chorus_5"), ("D5", 0.5, "C", "chorus_5"),
        ("E5", 3.5, "C", "way_sparkle"), ("REST", 0.5, "C", "rest"),
        # "Oh what fun it is to ride in a one-horse open sleigh!"
        ("F5", 1.0, "F", "candy_cane_chase"), ("F5", 1.0, "F", "candy_cane_chase"),
        ("F5", 1.5, "F", "candy_cane_chase"), ("F5", 0.5, "F", "candy_cane_chase"),
        ("F5", 1.0, "F", "whole_strip_snap"), ("E5", 1.0, "C", "whole_strip_snap"),
        ("E5", 1.0, "C", "whole_strip_snap"), ("E5", 0.5, "C", "whole_strip_snap"), ("E5", 0.5, "C", "whole_strip_snap"),
        ("G5", 1.0, "G7", "dark_ends_to_mid"), ("G5", 1.0, "G7", "dark_ends_to_mid"),
        ("F5", 1.0, "G7", "dark_ends_to_mid"), ("D5", 1.0, "G7", "dark_ends_to_mid"),
        ("C5", 4.0, "C", "tonic_finale"),
    ]
    return {
        "title": "Jingle Bells",
        "bpm": 148.0,
        "voice": "glockenspiel",
        "sleigh_bells": True,
        "palette": "classic",
        "notes": notes,
    }


def _make_rudolph():
    """Song 2: Rudolph the Red-Nosed Reindeer (4/4, Key of C)."""
    notes = [
        # "Rudolph the red-nosed reindeer, had a very shiny nose,"
        ("G4", 0.5, "C", "rudolph_nose"), ("A4", 1.0, "C", "rudolph_nose"),
        ("G4", 0.5, "C", "rudolph_nose"), ("E4", 1.0, "C", "rudolph_nose"),
        ("C5", 1.0, "C", "rudolph_nose"), ("A4", 1.0, "C", "rudolph_nose"), ("G4", 3.0, "C", "rudolph_nose"),
        ("G4", 0.5, "C", "rudolph_nose"), ("A4", 0.5, "C", "rudolph_nose"),
        ("G4", 0.5, "C", "rudolph_nose"), ("A4", 0.5, "C", "rudolph_nose"),
        ("G4", 1.0, "C", "rudolph_nose"), ("C5", 1.0, "C", "rudolph_nose"), ("B4", 4.0, "G7", "rudolph_nose"),
        # "And if you ever saw it, you would even say it glows."
        ("F4", 0.5, "G7", "twinklefox_c9"), ("G4", 1.0, "G7", "twinklefox_c9"),
        ("F4", 0.5, "G7", "twinklefox_c9"), ("D4", 1.0, "G7", "twinklefox_c9"),
        ("B4", 1.0, "G7", "twinklefox_c9"), ("A4", 1.0, "G7", "twinklefox_c9"), ("G4", 3.0, "G7", "twinklefox_c9"),
        ("G4", 0.5, "G7", "candy_cane_chase"), ("A4", 0.5, "G7", "candy_cane_chase"),
        ("G4", 0.5, "G7", "candy_cane_chase"), ("A4", 0.5, "G7", "candy_cane_chase"),
        ("G4", 1.0, "G7", "candy_cane_chase"), ("A4", 1.0, "G7", "candy_cane_chase"), ("E4", 4.0, "C", "way_sparkle"),

        # "All of the other reindeer, used to laugh and call him names,"
        ("G4", 0.5, "C", "rudolph_nose"), ("A4", 1.0, "C", "rudolph_nose"),
        ("G4", 0.5, "C", "rudolph_nose"), ("E4", 1.0, "C", "rudolph_nose"),
        ("C5", 1.0, "C", "rudolph_nose"), ("A4", 1.0, "C", "rudolph_nose"), ("G4", 3.0, "C", "rudolph_nose"),
        ("G4", 0.5, "C", "theater_christmas"), ("A4", 0.5, "C", "theater_christmas"),
        ("G4", 0.5, "C", "theater_christmas"), ("A4", 0.5, "C", "theater_christmas"),
        ("G4", 1.0, "C", "theater_christmas"), ("C5", 1.0, "C", "theater_christmas"), ("B4", 4.0, "G7", "theater_christmas"),
        # "They never let poor Rudolph join in any reindeer games."
        ("F4", 0.5, "G7", "juggle_balls"), ("G4", 1.0, "G7", "juggle_balls"),
        ("F4", 0.5, "G7", "juggle_balls"), ("D4", 1.0, "G7", "juggle_balls"),
        ("B4", 1.0, "G7", "juggle_balls"), ("A4", 1.0, "G7", "juggle_balls"), ("G4", 3.0, "G7", "juggle_balls"),
        ("G4", 0.5, "G7", "dark_ends_to_mid"), ("A4", 0.5, "G7", "dark_ends_to_mid"),
        ("G4", 0.5, "G7", "dark_ends_to_mid"), ("A4", 0.5, "G7", "dark_ends_to_mid"),
        ("G4", 1.0, "G7", "dark_ends_to_mid"), ("D5", 1.0, "G7", "dark_ends_to_mid"), ("C5", 4.0, "C", "way_sparkle"),

        # Bridge: "Then one foggy Christmas Eve, Santa came to say:"
        ("A4", 1.0, "F", "snowfall"), ("A4", 1.0, "F", "snowfall"),
        ("C5", 1.0, "F", "snowfall"), ("A4", 1.0, "F", "snowfall"),
        ("G4", 1.0, "C", "snowfall"), ("E4", 1.0, "C", "snowfall"), ("G4", 2.0, "C", "snowfall"),
        ("F4", 1.0, "Dm", "sleigh_comet"), ("A4", 1.0, "Dm", "sleigh_comet"),
        ("G4", 1.0, "G7", "sleigh_comet"), ("F4", 1.0, "G7", "sleigh_comet"), ("E4", 4.0, "C", "sleigh_comet"),
        # "Rudolph with your nose so bright, won't you guide my sleigh tonight!"
        ("D4", 1.0, "Dm", "rudolph_nose"), ("E4", 1.0, "Dm", "rudolph_nose"),
        ("G4", 1.0, "G7", "rudolph_nose"), ("A4", 1.0, "G7", "rudolph_nose"),
        ("B4", 1.0, "G", "rudolph_nose"), ("B4", 1.0, "G", "rudolph_nose"), ("B4", 2.0, "G", "rudolph_nose"),
        ("C5", 1.0, "Am", "whole_strip_snap"), ("C5", 1.0, "Am", "whole_strip_snap"),
        ("B4", 1.0, "D7", "whole_strip_snap"), ("A4", 1.0, "D7", "whole_strip_snap"),
        ("G4", 1.0, "G7", "whole_strip_snap"), ("F4", 1.0, "G7", "whole_strip_snap"), ("D4", 2.0, "G7", "sleigh_rise"),

        # Final A-section: "Then how the reindeer loved him, as they shouted out with glee,"
        ("G4", 0.5, "C", "fireworks_starburst"), ("A4", 1.0, "C", "fireworks_starburst"),
        ("G4", 0.5, "C", "fireworks_starburst"), ("E4", 1.0, "C", "fireworks_starburst"),
        ("C5", 1.0, "C", "fireworks_starburst"), ("A4", 1.0, "C", "fireworks_starburst"), ("G4", 3.0, "C", "fireworks_starburst"),
        ("G4", 0.5, "C", "rudolph_nose"), ("A4", 0.5, "C", "rudolph_nose"),
        ("G4", 0.5, "C", "rudolph_nose"), ("A4", 0.5, "C", "rudolph_nose"),
        ("G4", 1.0, "C", "rudolph_nose"), ("C5", 1.0, "C", "rudolph_nose"), ("B4", 4.0, "G7", "rudolph_nose"),
        # "Rudolph the red-nosed reindeer, you'll go down in history!"
        ("F4", 0.5, "G7", "fireworks_starburst"), ("G4", 1.0, "G7", "fireworks_starburst"),
        ("F4", 0.5, "G7", "fireworks_starburst"), ("D4", 1.0, "G7", "fireworks_starburst"),
        ("B4", 1.0, "G7", "fireworks_starburst"), ("A4", 1.0, "G7", "fireworks_starburst"), ("G4", 3.0, "G7", "fireworks_starburst"),
        ("G4", 0.5, "G7", "rudolph_nose"), ("A4", 0.5, "G7", "rudolph_nose"),
        ("G4", 0.5, "G7", "rudolph_nose"), ("A4", 0.5, "G7", "rudolph_nose"),
        ("G4", 1.0, "G7", "rudolph_nose"), ("D5", 1.0, "G7", "rudolph_nose"), ("C5", 4.0, "C", "tonic_finale"),
    ]
    return {
        "title": "Rudolph the Red-Nosed Reindeer",
        "bpm": 144.0,
        "voice": "warm_brass",
        "sleigh_bells": True,
        "palette": "rudolph",
        "notes": notes,
    }


def _make_frosty():
    """Song 3: Frosty the Snowman (4/4, Key of C — verified against sheet music)."""
    def _verse(fx1, fx2, fx3, end_fx, pickup_note=None, pickup_fx=None):
        tail = (
            [("C4", 3.0, "C", end_fx), (pickup_note, 1.0, "C", pickup_fx or end_fx)]
            if pickup_note is not None
            else [("C4", 3.0, "C", end_fx), ("REST", 1.0, "C", "rest")]
        )
        return [
            # Bar 1-4: "Fros-ty the snow-man, was a jol-ly hap-py soul, (with a)"
            ("G4", 2.0, "C", fx1), ("E4", 1.5, "C", fx1), ("F4", 0.5, "C", fx1),
            ("G4", 1.0, "C", fx1), ("C5", 2.0, "C", fx1), ("B4", 0.5, "C", fx1), ("C5", 0.5, "C", fx1),
            ("D5", 1.0, "F", fx2), ("C5", 1.0, "F", fx2), ("B4", 1.0, "F", fx2), ("A4", 1.0, "F", fx2),
            ("G4", 3.0, "C", fx2), ("B4", 0.5, "C", fx2), ("C5", 0.5, "C", fx2),
            # Bar 5-8: "corn-cob pipe and a but-ton nose, and two eyes made out of coal!"
            ("D5", 1.0, "F", fx3), ("C5", 1.0, "F", fx3), ("B4", 1.0, "F", fx3), ("A4", 0.5, "F", fx3), ("A4", 0.5, "F", fx3),
            ("G4", 1.0, "C", fx3), ("C5", 1.0, "C", fx3), ("E4", 1.0, "C", fx3), ("G4", 0.5, "C", fx3), ("A4", 0.5, "C", fx3),
            ("G4", 1.0, "Dm", fx3), ("F4", 1.0, "Dm", fx3), ("E4", 1.0, "G7", fx3), ("D4", 1.0, "G7", fx3),
        ] + tail

    bridge = [
        # Bar 1-4: "(There) must have been some ma-gic in that old silk hat they found, (for)"
        ("A4", 1.0, "F", "twinklefox_c9"), ("A4", 1.0, "F", "twinklefox_c9"),
        ("C5", 1.0, "F", "twinklefox_c9"), ("C5", 1.0, "F", "twinklefox_c9"),
        ("B4", 1.0, "Em", "twinklefox_c9"), ("A4", 1.0, "Em", "twinklefox_c9"),
        ("G4", 1.0, "C", "twinklefox_c9"), ("E4", 1.0, "C", "twinklefox_c9"),
        ("F4", 1.0, "Dm", "whole_strip_snap"), ("A4", 1.0, "Dm", "whole_strip_snap"),
        ("G4", 1.0, "G7", "whole_strip_snap"), ("F4", 1.0, "G7", "whole_strip_snap"),
        ("E4", 3.0, "C", "whole_strip_snap"), ("E4", 1.0, "C", "whole_strip_snap"),
        # Bar 5-8: "when they placed it on his head, he be-gan to dance a-round! (Oh,)"
        ("D4", 1.0, "G", "sleigh_comet"), ("D4", 1.0, "G", "sleigh_comet"),
        ("G4", 1.0, "G", "sleigh_comet"), ("G4", 1.0, "G", "sleigh_comet"),
        ("B4", 1.0, "G", "sleigh_comet"), ("B4", 1.0, "G", "sleigh_comet"),
        ("D5", 1.0, "G", "sleigh_comet"), ("D5", 0.5, "G", "sleigh_comet"), ("B4", 0.5, "G", "sleigh_comet"),
        ("D5", 1.0, "Am", "sleigh_rise"), ("C5", 1.0, "Am", "sleigh_rise"),
        ("B4", 1.0, "D7", "sleigh_rise"), ("A4", 1.0, "D7", "sleigh_rise"),
        ("G4", 3.0, "G7", "sleigh_rise"), ("G4", 1.0, "G7", "sleigh_rise"),
    ]

    notes = (
        _verse("snowfall", "pacifica_ice", "juggle_balls", "way_sparkle")
        + _verse("snowfall", "aurora_winter", "candy_cane_chase", "way_sparkle", pickup_note="C5", pickup_fx="twinklefox_c9")
        + bridge
        + _verse("fireworks_starburst", "juggle_balls", "dark_ends_to_mid", "tonic_finale")
    )
    return {
        "title": "Frosty the Snowman",
        "bpm": 144.0,
        "voice": "marimba",
        "sleigh_bells": True,
        "palette": "winter",
        "notes": notes,
    }


def _make_deck_the_halls():
    """Song 4: Deck the Halls (~38 s @ 144 BPM)."""
    def _verse(fx_a, fx_b, fx_c, finale_fx):
        return [
            # "Deck the halls with boughs of holly,"
            ("G5", 1.5, "C", fx_a), ("F5", 0.5, "C", fx_a), ("E5", 1.0, "C", fx_a), ("D5", 1.0, "C", fx_a),
            ("C5", 1.0, "C", fx_a), ("D5", 1.0, "G", fx_a), ("E5", 1.0, "C", fx_a), ("C5", 1.0, "C", fx_a),
            # "Fa la la la la, la la la la!"
            ("D5", 0.5, "G7", "fa_la_la_cascade"), ("E5", 0.5, "G7", "fa_la_la_cascade"),
            ("F5", 0.5, "G7", "fa_la_la_cascade"), ("D5", 0.5, "G7", "fa_la_la_cascade"),
            ("E5", 1.5, "C", "fa_la_la_cascade"), ("D5", 0.5, "G7", "fa_la_la_cascade"),
            ("C5", 1.0, "C", "fa_la_la_cascade"), ("B4", 1.0, "G7", "fa_la_la_cascade"), ("C5", 2.0, "C", "way_sparkle"),
            # "Tis the season to be jolly,"
            ("G5", 1.5, "C", fx_b), ("F5", 0.5, "C", fx_b), ("E5", 1.0, "C", fx_b), ("D5", 1.0, "C", fx_b),
            ("C5", 1.0, "C", fx_b), ("D5", 1.0, "G", fx_b), ("E5", 1.0, "C", fx_b), ("C5", 1.0, "C", fx_b),
            # "Fa la la la la, la la la la!"
            ("D5", 0.5, "G7", "fa_la_la_cascade"), ("E5", 0.5, "G7", "fa_la_la_cascade"),
            ("F5", 0.5, "G7", "fa_la_la_cascade"), ("D5", 0.5, "G7", "fa_la_la_cascade"),
            ("E5", 1.5, "C", "fa_la_la_cascade"), ("D5", 0.5, "G7", "fa_la_la_cascade"),
            ("C5", 1.0, "C", "fa_la_la_cascade"), ("B4", 1.0, "G7", "fa_la_la_cascade"), ("C5", 2.0, "C", "way_sparkle"),
            # "Don we now our gay apparel,"
            ("D5", 1.5, "G", fx_c), ("E5", 0.5, "G", fx_c), ("F5", 1.0, "G7", fx_c), ("D5", 1.0, "G7", fx_c),
            ("E5", 1.5, "C", fx_c), ("F5", 0.5, "C", fx_c), ("G5", 1.0, "C", fx_c), ("D5", 1.0, "G", fx_c),
            ("E5", 0.5, "C", fx_c), ("F#5", 0.5, "D7", fx_c), ("G5", 1.0, "G", fx_c),
            ("A5", 0.5, "D7", fx_c), ("B5", 0.5, "G", fx_c), ("C6", 1.0, "C", fx_c),
            ("B5", 1.0, "G", fx_c), ("A5", 1.0, "D7", fx_c), ("G5", 2.0, "G", "sleigh_rise"),
            # "Troll the ancient Yuletide carol, Fa la la la la, la la la la!"
            ("G5", 1.5, "C", "theater_christmas"), ("F5", 0.5, "C", "theater_christmas"),
            ("E5", 1.0, "C", "theater_christmas"), ("D5", 1.0, "C", "theater_christmas"),
            ("C5", 1.0, "C", "theater_christmas"), ("D5", 1.0, "G", "theater_christmas"),
            ("E5", 1.0, "C", "theater_christmas"), ("C5", 1.0, "C", "theater_christmas"),
            ("A5", 0.5, "F", "fa_la_la_cascade"), ("A5", 0.5, "F", "fa_la_la_cascade"),
            ("A5", 0.5, "F", "fa_la_la_cascade"), ("A5", 0.5, "F", "fa_la_la_cascade"),
            ("G5", 1.5, "C", "fa_la_la_cascade"), ("F5", 0.5, "G7", "fa_la_la_cascade"),
            ("E5", 1.0, "C", "fa_la_la_cascade"), ("D5", 1.0, "G7", "fa_la_la_cascade"), ("C5", 2.0, "C", finale_fx),
        ]

    notes = _verse("twinklefox_c9", "candy_cane_chase", "dark_ends_to_mid", "tonic_finale")
    return {
        "title": "Deck the Halls",
        "bpm": 144.0,
        "voice": "harpsichord",
        "sleigh_bells": True,
        "palette": "classic",
        "notes": notes,
    }


def _make_housetop():
    """Song 5: Up on the Housetop (~40 s @ 144 BPM)."""
    notes = [
        # "Up on the housetop reindeer pause, out jumps good old Santa Claus;"
        ("G5", 1.0, "C", "sleigh_comet"), ("G5", 0.5, "C", "sleigh_comet"), ("A5", 0.5, "C", "sleigh_comet"),
        ("G5", 1.0, "C", "sleigh_comet"), ("E5", 1.0, "C", "sleigh_comet"),
        ("C5", 1.0, "C", "sleigh_comet"), ("E5", 1.0, "C", "sleigh_comet"), ("G5", 2.0, "C", "sleigh_comet"),
        ("A5", 1.0, "F", "candy_cane_chase"), ("A5", 1.0, "F", "candy_cane_chase"),
        ("G5", 1.0, "C", "candy_cane_chase"), ("E5", 1.0, "C", "candy_cane_chase"),
        ("D5", 1.0, "G7", "candy_cane_chase"), ("G5", 1.0, "G7", "candy_cane_chase"), ("G5", 2.0, "G7", "candy_cane_chase"),
        # "Down through the chimney with lots of toys, all for the little ones, Christmas joys!"
        ("G5", 1.0, "C", "dark_ends_to_mid"), ("G5", 0.5, "C", "dark_ends_to_mid"), ("A5", 0.5, "C", "dark_ends_to_mid"),
        ("G5", 1.0, "C", "dark_ends_to_mid"), ("E5", 0.5, "C", "dark_ends_to_mid"), ("D5", 0.5, "C", "dark_ends_to_mid"),
        ("C5", 1.0, "C", "dark_ends_to_mid"), ("E5", 1.0, "C", "dark_ends_to_mid"), ("G5", 2.0, "C", "dark_ends_to_mid"),
        ("A5", 1.0, "F", "juggle_balls"), ("A5", 0.5, "F", "juggle_balls"), ("A5", 0.5, "F", "juggle_balls"),
        ("G5", 0.5, "C", "juggle_balls"), ("G5", 0.5, "C", "juggle_balls"), ("E5", 1.0, "C", "juggle_balls"),
        ("D5", 1.0, "G7", "juggle_balls"), ("G5", 1.0, "G7", "juggle_balls"), ("C5", 2.0, "C", "way_sparkle"),

        # Chorus: "Ho, ho, ho! Who wouldn't go! Ho, ho, ho! Who wouldn't go-oh!"
        ("F5", 1.0, "F", "whole_strip_snap"), ("F5", 1.0, "F", "whole_strip_snap"), ("A5", 2.0, "F", "whole_strip_snap"),
        ("G5", 1.0, "C", "whole_strip_snap"), ("G5", 0.5, "C", "whole_strip_snap"), ("G5", 0.5, "C", "whole_strip_snap"), ("E5", 2.0, "C", "whole_strip_snap"),
        ("D5", 1.0, "G7", "whole_strip_snap"), ("F5", 1.0, "G7", "whole_strip_snap"), ("F5", 2.0, "G7", "whole_strip_snap"),
        ("E5", 1.0, "C", "whole_strip_snap"), ("G5", 0.5, "C", "whole_strip_snap"), ("G5", 0.5, "C", "whole_strip_snap"), ("C5", 1.0, "C", "sleigh_rise"), ("E5", 1.0, "C", "sleigh_rise"),
        # "Up on the housetop, click, click, click! Down through the chimney with good Saint Nick!"
        ("G5", 1.0, "C", "theater_christmas"), ("G5", 0.5, "C", "theater_christmas"), ("A5", 0.5, "C", "theater_christmas"),
        ("G5", 1.0, "C", "theater_christmas"), ("E5", 1.0, "C", "theater_christmas"),
        ("F5", 1.0, "F", "single_spark"), ("G5", 1.0, "F", "single_spark"), ("A5", 2.0, "F", "single_spark"),
        ("G5", 1.0, "C", "fireworks_starburst"), ("G5", 0.5, "C", "fireworks_starburst"), ("A5", 0.5, "C", "fireworks_starburst"),
        ("G5", 1.0, "C", "fireworks_starburst"), ("E5", 1.0, "C", "fireworks_starburst"),
        ("E5", 0.5, "G7", "fireworks_starburst"), ("D5", 0.5, "G7", "fireworks_starburst"), ("G5", 1.0, "G7", "fireworks_starburst"), ("C5", 2.0, "C", "tonic_finale"),
    ]
    return {
        "title": "Up on the Housetop",
        "bpm": 144.0,
        "voice": "toy_accordion",
        "sleigh_bells": True,
        "palette": "classic",
        "notes": notes,
    }


def _make_silent_night():
    """Song 6: Silent Night — Warm Candlelight Interlude (~44 s @ 96 BPM, 3/4)."""
    notes = [
        # "Silent night, holy night,"
        ("G4", 1.5, "C", "fairytwinkle_warm"), ("A4", 0.5, "C", "fairytwinkle_warm"), ("G4", 1.0, "C", "fairytwinkle_warm"),
        ("E4", 3.0, "C", "fairytwinkle_warm"),
        ("G4", 1.5, "C", "candle_multi"), ("A4", 0.5, "C", "candle_multi"), ("G4", 1.0, "C", "candle_multi"),
        ("E4", 3.0, "C", "candle_multi"),
        # "All is calm, all is bright,"
        ("D5", 2.0, "G7", "aurora_winter"), ("D5", 1.0, "G7", "aurora_winter"), ("B4", 3.0, "G7", "aurora_winter"),
        ("C5", 2.0, "C", "aurora_winter"), ("C5", 1.0, "C", "aurora_winter"), ("G4", 3.0, "C", "aurora_winter"),
        # "Round yon virgin, mother and child,"
        ("A4", 2.0, "F", "candle_multi"), ("A4", 1.0, "F", "candle_multi"),
        ("C5", 1.5, "F", "candle_multi"), ("B4", 0.5, "F", "candle_multi"), ("A4", 1.0, "F", "candle_multi"),
        ("G4", 1.5, "C", "fairytwinkle_warm"), ("A4", 0.5, "C", "fairytwinkle_warm"), ("G4", 1.0, "C", "fairytwinkle_warm"),
        ("E4", 3.0, "C", "fairytwinkle_warm"),
        # "Holy infant so tender and mild,"
        ("A4", 2.0, "F", "pacifica_ice"), ("A4", 1.0, "F", "pacifica_ice"),
        ("C5", 1.5, "F", "pacifica_ice"), ("B4", 0.5, "F", "pacifica_ice"), ("A4", 1.0, "F", "pacifica_ice"),
        ("G4", 1.5, "C", "pacifica_ice"), ("A4", 0.5, "C", "pacifica_ice"), ("G4", 1.0, "C", "pacifica_ice"),
        ("E4", 3.0, "C", "pacifica_ice"),
        # "Sleep in heavenly peace, sleep in heavenly peace."
        ("D5", 2.0, "G7", "aurora_winter"), ("D5", 1.0, "G7", "aurora_winter"),
        ("F5", 1.5, "G7", "aurora_winter"), ("D5", 0.5, "G7", "aurora_winter"), ("B4", 1.0, "G7", "aurora_winter"),
        ("C5", 3.0, "C", "fairytwinkle_warm"), ("E5", 3.0, "C", "fairytwinkle_warm"),
        ("C5", 1.5, "C", "candle_multi"), ("G4", 0.5, "C", "candle_multi"), ("E4", 1.0, "C", "candle_multi"),
        ("G4", 1.5, "G7", "candle_multi"), ("F4", 0.5, "G7", "candle_multi"), ("D4", 1.0, "G7", "candle_multi"),
        ("C4", 6.0, "C", "fairytwinkle_warm"),
    ]
    return {
        "title": "Silent Night",
        "bpm": 96.0,
        "voice": "music_box_harp",
        "sleigh_bells": False,
        "palette": "candlelight",
        "notes": notes,
    }


def _make_we_wish_you():
    """Song 7: We Wish You a Merry Christmas — Grand Finale! (~48 s @ 150 BPM, 3/4)."""
    def _chorus(fx1, fx2, fx3, end_fx):
        return [
            # "We wish you a Merry Christmas,"
            ("G4", 1.0, "C", fx1),
            ("C5", 1.0, "C", fx1), ("C5", 0.5, "C", fx1), ("D5", 0.5, "C", fx1),
            ("C5", 0.5, "C", fx1), ("B4", 0.5, "C", fx1), ("A4", 1.0, "F", fx1), ("A4", 1.0, "F", fx1),
            # "We wish you a Merry Christmas,"
            ("A4", 1.0, "F", fx2),
            ("D5", 1.0, "G", fx2), ("D5", 0.5, "G", fx2), ("E5", 0.5, "G", fx2),
            ("D5", 0.5, "G", fx2), ("C5", 0.5, "G", fx2), ("B4", 1.0, "G7", fx2), ("G4", 1.0, "G7", fx2),
            # "We wish you a Merry Christmas,"
            ("G4", 1.0, "G7", fx3),
            ("E5", 1.0, "C", fx3), ("E5", 0.5, "C", fx3), ("F5", 0.5, "C", fx3),
            ("E5", 0.5, "C", fx3), ("D5", 0.5, "C", fx3), ("C5", 1.0, "Am", fx3), ("A4", 1.0, "F", fx3),
            # "and a Happy New Year!"
            ("G4", 0.5, "G7", end_fx), ("G4", 0.5, "G7", end_fx),
            ("A4", 1.0, "F", end_fx), ("D5", 1.0, "G7", end_fx), ("B4", 1.0, "G7", end_fx),
            ("C5", 2.0, "C", "way_sparkle"),
        ]

    bridge = [
        # "Good tidings we bring to you and your kin,"
        ("G4", 1.0, "C", "twinklefox_c9"),
        ("C5", 1.0, "C", "twinklefox_c9"), ("C5", 1.0, "C", "twinklefox_c9"), ("C5", 1.0, "C", "twinklefox_c9"),
        ("B4", 2.0, "G", "twinklefox_c9"), ("B4", 1.0, "G", "twinklefox_c9"),
        ("C5", 1.0, "Am", "juggle_balls"), ("B4", 1.0, "G", "juggle_balls"), ("A4", 1.0, "F", "juggle_balls"),
        ("G4", 2.0, "G", "juggle_balls"), ("D5", 1.0, "G", "juggle_balls"),
        # "Good tidings for Christmas and a Happy New Year!"
        ("E5", 1.0, "C", "candy_cane_chase"), ("D5", 1.0, "G", "candy_cane_chase"), ("C5", 1.0, "C", "candy_cane_chase"),
        ("G5", 1.0, "C", "sleigh_comet"), ("G4", 1.0, "G", "sleigh_comet"),
        ("G4", 0.5, "G7", "sleigh_comet"), ("G4", 0.5, "G7", "sleigh_comet"),
        ("A4", 1.0, "F", "sleigh_comet"), ("D5", 1.0, "G7", "sleigh_comet"), ("B4", 1.0, "G7", "sleigh_comet"),
        ("C5", 2.0, "C", "sleigh_rise"),
    ]

    notes = (
        _chorus("theater_christmas", "candy_cane_chase", "dark_ends_to_mid", "whole_strip_snap")
        + bridge
        + _chorus("fireworks_starburst", "juggle_balls", "whole_strip_snap", "fireworks_starburst")
        + [("C5", 1.0, "C", "fireworks_starburst"), ("E5", 1.0, "C", "fireworks_starburst"),
           ("G5", 1.0, "C", "fireworks_starburst"), ("C6", 6.0, "C", "grand_finale")]
    )
    return {
        "title": "We Wish You a Merry Christmas (Grand Finale)",
        "bpm": 150.0,
        "voice": "cathedral_organ",
        "sleigh_bells": True,
        "palette": "finale",
        "notes": notes,
    }


def _make_santa_claus():
    """Song 6: Santa Claus Is Comin' to Town (4/4, Key of C — verified against sheet music)."""
    def _a_section(fx1, fx2, fx3, end_fx, next_pickup_fx=None):
        tail = (
            [("C4", 3.5, "C", end_fx), ("G4", 0.5, "C", next_pickup_fx)]
            if next_pickup_fx is not None
            else [("C4", 4.0, "C", end_fx)]
        )
        return [
            # Bar 1-2: "bet-ter watch out, you bet-ter not cry,"
            ("E4", 0.5, "C", fx1), ("F4", 0.5, "C", fx1), ("G4", 1.0, "C", fx1), ("G4", 1.5, "C", fx1),
            ("G4", 0.5, "C", fx1),
            ("A4", 0.5, "F", fx1), ("B4", 0.5, "F", fx1), ("C5", 1.0, "F", fx1), ("C5", 1.5, "F", fx1),
            ("REST", 0.5, "F", "rest"),
            # Bar 3-4: "bet-ter not pout, I'm tel-ling you why:"
            ("E4", 0.5, "C", fx2), ("F4", 0.5, "C", fx2), ("G4", 1.0, "C", fx2),
            ("G4", 1.5, "C", fx2), ("G4", 0.5, "C", fx2),
            ("A4", 0.5, "F", fx2), ("G4", 0.5, "F", fx2), ("F4", 1.0, "Dm", fx2), ("F4", 2.0, "G7", fx2),
            # Bar 5-7: "San-ta Claus is co-min' to town!"
            ("E4", 1.0, "C", fx3), ("G4", 1.0, "C", fx3), ("C4", 1.0, "Am", fx3), ("E4", 1.0, "Am", fx3),
            ("D4", 1.0, "Dm", fx3), ("F4", 2.0, "G7", fx3), ("B3", 1.0, "G7", fx3),
        ] + tail

    bridge = [
        # Bar 1-2: "He sees you when you're slee-ping,"
        ("C5", 1.0, "F", "twinklefox_c9"), ("D5", 1.0, "F", "twinklefox_c9"),
        ("C5", 0.5, "F", "twinklefox_c9"), ("B4", 0.5, "F", "twinklefox_c9"), ("C5", 1.0, "F", "twinklefox_c9"),
        ("A4", 1.0, "F", "twinklefox_c9"), ("A4", 3.0, "F", "twinklefox_c9"),
        # Bar 3-4: "he knows when you're a-wake,"
        ("C5", 1.0, "F", "twinklefox_c9"), ("D5", 1.0, "F", "twinklefox_c9"),
        ("C5", 0.5, "F", "twinklefox_c9"), ("B4", 0.5, "F", "twinklefox_c9"), ("C5", 1.0, "F", "twinklefox_c9"),
        ("A4", 4.0, "F", "twinklefox_c9"),
        # Bar 5-6: "he knows if you've been bad or good,"
        ("D5", 1.0, "D7", "whole_strip_snap"), ("E5", 1.0, "D7", "whole_strip_snap"),
        ("D5", 0.5, "D7", "whole_strip_snap"), ("C#5", 0.5, "D7", "whole_strip_snap"), ("D5", 1.0, "D7", "whole_strip_snap"),
        ("B4", 1.0, "G", "whole_strip_snap"), ("B4", 1.0, "G", "whole_strip_snap"), ("B4", 2.0, "G", "whole_strip_snap"),
        # Bar 7-8: "so be good for good-ness sake! (You)"
        ("B4", 0.5, "G7", "sleigh_rise"), ("C5", 0.5, "G7", "sleigh_rise"), ("D5", 1.0, "G7", "sleigh_rise"),
        ("C5", 1.0, "G7", "sleigh_rise"), ("B4", 0.5, "G7", "sleigh_rise"), ("A4", 0.5, "G7", "sleigh_rise"),
        ("G4", 3.5, "G7", "sleigh_rise"), ("G4", 0.5, "G7", "fireworks_starburst"),
    ]

    notes = (
        [("G4", 0.5, "C", "candy_cane_chase")]
        + _a_section("candy_cane_chase", "theater_christmas", "dark_ends_to_mid", "way_sparkle", next_pickup_fx="juggle_balls")
        + _a_section("juggle_balls", "sleigh_comet", "whole_strip_snap", "way_sparkle")
        + bridge
        + _a_section("fireworks_starburst", "candy_cane_chase", "whole_strip_snap", "tonic_finale")
    )
    return {
        "title": "Santa Claus Is Comin' to Town",
        "bpm": 148.0,
        "pickup_beats": 0.5,
        "voice": "electric_piano",
        "sleigh_bells": True,
        "palette": "classic",
        "notes": notes,
    }


SPECTACULAR_SONGS = [
    _make_jingle_bells(),
    _make_rudolph(),
    _make_frosty(),
    _make_deck_the_halls(),
    _make_housetop(),
    _make_santa_claus(),
    _make_silent_night(),
    _make_we_wish_you(),
]


# ---------------------------------------------------------------------------
# Vectorized Polyphonic Synthesizer (numpy -> 22,050 Hz 16-bit PCM)
# ---------------------------------------------------------------------------

def _synth_melody_note(freq, dur_s, voice):
    """Synthesize a distinct, expressive holiday instrument (8 unique voices)."""
    n = max(1, int(round(dur_s * SAMPLE_RATE)))
    if freq <= 0.0:
        return np.zeros(n, dtype=np.float32)

    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    rel_len = min(n, int(0.028 * SAMPLE_RATE))
    release = np.ones(n, dtype=np.float32)
    if rel_len > 1:
        release[-rel_len:] = np.linspace(1.0, 0.0, rel_len, dtype=np.float32)

    w = 2.0 * np.pi * freq * t

    if voice == "glockenspiel":
        # 1. Warm toy-shop bell chime (round fundamental + gentle sub-octave + soft chime)
        attack = np.minimum(1.0, t / 0.005)
        decay = np.exp(-t * 2.6) * 0.80 + 0.20
        sig = (
            0.22 * np.sin(0.5 * w)                        # warm body
            + 0.62 * np.sin(w)
            + 0.16 * np.sin(2.0 * w) * np.exp(-t * 6.0)
            + 0.05 * np.sin(2.76 * w) * np.exp(-t * 14.0)
        )
        return (sig * attack * decay * release).astype(np.float32)

    elif voice == "warm_brass":
        # 2. Mellow French horn / holiday brass swell with gentle vibrato
        attack = np.minimum(1.0, t / 0.032)
        bright_env = np.minimum(1.0, t / 0.060) * (0.60 + 0.40 * np.exp(-t * 2.2))
        vib = 1.0 + 0.004 * np.sin(2.0 * np.pi * 5.2 * t) * np.minimum(1.0, t / 0.15)
        wv = 2.0 * np.pi * freq * vib * t
        sig = (
            0.25 * np.sin(0.5 * wv)
            + 0.56 * np.sin(wv)
            + 0.22 * bright_env * np.sin(2.0 * wv)
            + 0.09 * bright_env * np.sin(3.0 * wv)
        )
        return (sig * attack * release).astype(np.float32)

    elif voice == "marimba":
        # 3. Deep woody marimba (rich low fundamental + soft wooden knock)
        attack = np.minimum(1.0, t / 0.006)
        decay = np.exp(-t * 4.2)
        sig = (
            0.30 * np.sin(0.5 * w)
            + 0.72 * np.sin(w)
            + 0.10 * np.sin(2.0 * w) * np.exp(-t * 10.0)
            + 0.08 * np.sin(4.0 * w) * np.exp(-t * 22.0)
        )
        return (sig * attack * decay * release).astype(np.float32)

    elif voice == "harpsichord":
        # 4. Warm lute-harpsichord pluck (crisp attack without harsh screech)
        attack = np.minimum(1.0, t / 0.004)
        decay = np.exp(-t * 3.4)
        sig = (
            0.24 * np.sin(0.5 * w)
            + 0.54 * np.sin(w)
            + 0.22 * np.sin(2.0 * w) * np.exp(-t * 3.5)
            + 0.10 * np.sin(3.0 * w) * np.exp(-t * 6.0)
            + 0.05 * np.sin(4.0 * w) * np.exp(-t * 9.0)
        )
        return (sig * attack * decay * release).astype(np.float32)

    elif voice == "toy_accordion":
        # 5. Warm musette accordion (dual detuned warm reeds, rolled-off highs)
        attack = np.minimum(1.0, t / 0.020)
        w1 = 2.0 * np.pi * (freq * 0.9965) * t
        w2 = 2.0 * np.pi * (freq * 1.0035) * t
        reed1 = 0.22 * np.sin(0.5 * w1) + 0.62 * np.sin(w1) + 0.18 * np.sin(2.0 * w1) + 0.08 * np.sin(3.0 * w1)
        reed2 = 0.22 * np.sin(0.5 * w2) + 0.62 * np.sin(w2) + 0.18 * np.sin(2.0 * w2) + 0.08 * np.sin(3.0 * w2)
        sig = 0.52 * (reed1 + reed2)
        return (sig * attack * release).astype(np.float32)

    elif voice == "electric_piano":
        # 6. Warm Rhodes-style electric piano (mellow bell tine + warm low body)
        attack = np.minimum(1.0, t / 0.007)
        decay = np.exp(-t * 1.9) * 0.70 + 0.30
        trem = 0.88 + 0.12 * np.sin(2.0 * np.pi * 4.6 * t)
        fm_idx = 0.45 * np.exp(-t * 14.0)
        sig = (
            0.24 * np.sin(0.5 * w)
            + 0.74 * np.sin(w + fm_idx * np.sin(2.0 * w))
            + 0.12 * np.sin(2.0 * w) * np.exp(-t * 5.0)
        )
        return (sig * attack * decay * trem * release).astype(np.float32)

    elif voice == "music_box_harp":
        # 7. Warm celesta / concert harp (lush full-bodied tone, zero tinniness!)
        attack = np.minimum(1.0, t / 0.012)
        decay = np.exp(-t * 1.15) * 0.65 + 0.35
        shimmer = 0.92 + 0.08 * np.sin(2.0 * np.pi * 3.5 * t)
        sig = (
            0.28 * np.sin(0.5 * w)
            + 0.64 * np.sin(w)
            + 0.18 * np.sin(2.0 * w) * (0.40 + 0.60 * np.exp(-t * 3.0))
            + 0.06 * np.sin(3.0 * w) * np.exp(-t * 5.5)
        )
        return (sig * attack * decay * shimmer * release).astype(np.float32)

    else:
        # 8. "cathedral_organ": Rich warm holiday pipe organ (deep 16' + 8' + 4' pipes)
        attack = np.minimum(1.0, t / 0.022)
        trem = 0.93 + 0.07 * np.sin(2.0 * np.pi * 5.0 * t)
        sig = (
            0.28 * np.sin(0.5 * w)   # deep warm 16' sub-octave pipe
            + 0.52 * np.sin(w)       # 8' principal
            + 0.20 * np.sin(2.0 * w) # 4' octave
            + 0.08 * np.sin(3.0 * w) # gentle twelfth
        )
        return (sig * attack * trem * release).astype(np.float32)


def _synth_pad_chord(chord_name, dur_s):
    """Synthesize a soft, warm sine/triangle harmony pad + bass note."""
    n = max(1, int(round(dur_s * SAMPLE_RATE)))
    chord_notes = CHORDS.get(chord_name)
    if not chord_notes:
        return np.zeros(n, dtype=np.float32)

    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    env = np.minimum(1.0, t / 0.018) * np.exp(-t * 1.6)
    rel_len = min(n, int(0.03 * SAMPLE_RATE))
    if rel_len > 1:
        env[-rel_len:] *= np.linspace(1.0, 0.0, rel_len, dtype=np.float32)

    out = np.zeros(n, dtype=np.float32)
    per_note = 0.28 / max(1, len(chord_notes))
    for name in chord_notes:
        f = NOTE_FREQ[name]
        out += per_note * np.sin(2.0 * np.pi * f * t)

    bass = BASS_NOTE.get(chord_name)
    if bass:
        fb = NOTE_FREQ[bass]
        bass_env = np.minimum(1.0, t / 0.014) * np.exp(-t * 2.0)
        # Include 2nd harmonic (octave 4) so small 1W speakers project warm bass clearly
        out += 0.30 * (0.60 * np.sin(2.0 * np.pi * fb * t) + 0.40 * np.sin(4.0 * np.pi * fb * t)) * bass_env

    return (out * env).astype(np.float32)


def _synth_sleigh_shake(n_samples):
    """Subtle, festive metallic sleigh-bell shimmer hit."""
    t = np.arange(n_samples, dtype=np.float32) / SAMPLE_RATE
    env = np.exp(-t * 32.0)
    sig = (
        np.sin(2.0 * np.pi * 3200.0 * t)
        + np.sin(2.0 * np.pi * 3850.0 * t)
        + np.sin(2.0 * np.pi * 4520.0 * t)
    ) * 0.015
    return (sig * env).astype(np.float32)


def render_song_audio(song):
    """Pre-synthesize a song into (pcm_bytes, timeline, total_seconds).

    `timeline` is a list of dicts describing each note's exact start/end time
    in seconds so the LED engine stays 100% locked to the music!
    """
    beat_s = 60.0 / song["bpm"]
    voice = song.get("voice", "glockenspiel")
    sleigh = song.get("sleigh_bells", False)

    # First compute exact start/end times for every note
    timeline = []
    cur_t = 0.0
    for idx, (note_name, beats, chord, effect) in enumerate(song["notes"]):
        dur = beats * beat_s
        timeline.append({
            "idx": idx,
            "note": note_name,
            "freq": NOTE_FREQ[note_name],
            "chord": chord,
            "effect": effect,
            "start": cur_t,
            "end": cur_t + dur,
            "dur": dur,
            "beats": beats,
        })
        cur_t += dur

    total_s = cur_t + 0.35  # short natural ring-out tail
    total_samples = int(round(total_s * SAMPLE_RATE))
    mix = np.zeros(total_samples, dtype=np.float32)

    # Mix melody with gentle natural overlap (ring-out tail like a real chime!)
    for ev in timeline:
        s0 = int(round(ev["start"] * SAMPLE_RATE))
        # Let bell notes ring slightly past their slot for lush musicality
        ring_dur = ev["dur"] + (0.14 if ev["freq"] > 0 else 0.0)
        tone = _synth_melody_note(ev["freq"], ring_dur, voice)
        s1 = min(total_samples, s0 + len(tone))
        mix[s0:s1] += 0.68 * tone[: s1 - s0]

    # Mix harmony chords + bass on chord changes / downbeats
    last_chord = None
    chord_start = 0.0
    chord_spans = []
    for ev in timeline:
        if ev["chord"] != last_chord or (ev["start"] - chord_start) >= beat_s * 2.0:
            if last_chord is not None:
                chord_spans.append((last_chord, chord_start, ev["start"]))
            last_chord = ev["chord"]
            chord_start = ev["start"]
    if last_chord is not None:
        chord_spans.append((last_chord, chord_start, cur_t))

    for chord_name, t0, t1 in chord_spans:
        s0 = int(round(t0 * SAMPLE_RATE))
        pad = _synth_pad_chord(chord_name, max(0.05, t1 - t0 + 0.08))
        s1 = min(total_samples, s0 + len(pad))
        mix[s0:s1] += pad[: s1 - s0]

    # Subtle sleigh-bell jingle on every beat for upbeat songs
    if sleigh:
        shake_len = int(0.09 * SAMPLE_RATE)
        shake = _synth_sleigh_shake(shake_len)
        bt = song.get("pickup_beats", 0.0) * beat_s
        beat_num = 0
        while bt < cur_t:
            s0 = int(round(bt * SAMPLE_RATE))
            s1 = min(total_samples, s0 + shake_len)
            accent = 1.0 if (beat_num % 2 == 0) else 0.55
            mix[s0:s1] += accent * shake[: s1 - s0]
            bt += beat_s
            beat_num += 1

    # Soft-clip & normalize cleanly so there's zero digital distortion
    peak = float(np.max(np.abs(mix))) if len(mix) else 1.0
    if peak > 0.01:
        mix = np.tanh(mix / max(0.9, peak) * 1.15) * 0.92

    pcm_bytes = np.clip(mix * 32767.0, -32767, 32767).astype("<i2").tobytes()
    return pcm_bytes, timeline, total_s


if __name__ == "__main__":
    grand_total = 0.0
    for i, s in enumerate(SPECTACULAR_SONGS, 1):
        _, tl, dur = render_song_audio(s)
        grand_total += dur
        print(f"{i}. {s['title']:<44} {len(tl):3d} notes  {dur:5.1f}s")
    print(f"Total music runtime: {grand_total:.1f}s ({grand_total / 60:.2f} min)")
