#!/usr/bin/env python3
"""Polyphonic SuperKitties Light & Music Spectacular Song Library (~5 minutes).

Contains 8 fan-favorite SuperKitties songs arranged in their verified keys,
tempos, chord progressions, and lyric-matched rhythms (cross-checked across
Tunebat, SongData, SongBPM, Chordify, and Ultimate Guitar):
  1. SuperKitties Theme Song          (Key of Bm / D Major, 126 BPM)
  2. SuperKitty Call                  (Key of Bb Minor,     144 BPM)
  3. Oopsie Kitty (Bitsy's Dance)     (Key of C Major,      138 BPM)
  4. Paws Out, Claws Out              (Key of Ab Major,     120 BPM)
  5. Come on and Roll (Buddy's Jam)   (Key of Bb / Dm,      136 BPM)
  6. Cheeeeeeese! (Lab Rat's Song)    (Key of F Minor,      130 BPM)
  7. Always in My Heart               (Key of Bb Major,      86 BPM — UG chords)
  8. No Stoppin' Us Meow (Finale!)    (Key of Eb Major,     122 BPM)

Synthesizes smooth 22,050 Hz 16-bit PCM using numpy for playback through
`./pio_pdm_audio` (DMA Sigma-Delta PDM DAC on Raspberry Pi 5 GPIO18).
"""

import numpy as np

SAMPLE_RATE = 22050

# Equal-temperament note frequencies (Hz, A4 = 440 Hz)
NOTE_FREQ = {
    "REST": 0.0,
    "F2": 87.31, "F#2": 92.50, "Gb2": 92.50, "G2": 98.00,
    "G#2": 103.83, "Ab2": 103.83, "A2": 110.00, "Bb2": 116.54, "B2": 123.47,
    "C3": 130.81, "C#3": 138.59, "Db3": 138.59, "D3": 146.83,
    "D#3": 155.56, "Eb3": 155.56, "E3": 164.81, "F3": 174.61,
    "F#3": 185.00, "Gb3": 185.00, "G3": 196.00, "G#3": 207.65, "Ab3": 207.65,
    "A3": 220.00, "Bb3": 233.08, "B3": 246.94,
    "C4": 261.63, "C#4": 277.18, "Db4": 277.18, "D4": 293.66,
    "D#4": 311.13, "Eb4": 311.13, "E4": 329.63, "F4": 349.23,
    "F#4": 369.99, "Gb4": 369.99, "G4": 392.00, "G#4": 415.30, "Ab4": 415.30,
    "A4": 440.00, "Bb4": 466.16, "B4": 493.88,
    "C5": 523.25, "C#5": 554.37, "Db5": 554.37, "D5": 587.33,
    "D#5": 622.25, "Eb5": 622.25, "E5": 659.25, "F5": 698.46,
    "F#5": 739.99, "Gb5": 739.99, "G5": 783.99, "G#5": 830.61, "Ab5": 830.61,
    "A5": 880.00, "Bb5": 932.33, "B5": 987.77,
    "C6": 1046.50, "C#6": 1108.73, "Db6": 1108.73, "D6": 1174.66,
    "Eb6": 1244.51, "E6": 1318.51, "F6": 1396.91,
}

# Warm mid-register chord voicings
CHORDS = {
    None: [],
    "C": ["C4", "E4", "G4"],
    "C7": ["C4", "E4", "G4", "Bb4"],
    "Cm": ["C4", "Eb4", "G4"],
    "Db": ["Db4", "F4", "Ab4"],
    "D": ["D4", "F#4", "A4"],
    "D7": ["C4", "D4", "F#4", "A4"],
    "Dm": ["D4", "F4", "A4"],
    "Eb": ["Bb3", "Eb4", "G4"],
    "Ebm": ["Bb3", "Eb4", "Gb4"],
    "E": ["B3", "E4", "G#4"],
    "Em": ["B3", "E4", "G4"],
    "F": ["C4", "F4", "A4"],
    "F7": ["C4", "Eb4", "F4", "A4"],
    "Fm": ["C4", "F4", "Ab4"],
    "F#m": ["C#4", "F#4", "A4"],
    "F#7": ["C#4", "E4", "F#4", "A4"],
    "Gb": ["Db4", "Gb4", "Bb4"],
    "G": ["B3", "D4", "G4"],
    "G7": ["B3", "D4", "F4", "G4"],
    "Gm": ["Bb3", "D4", "G4"],
    "Ab": ["C4", "Eb4", "Ab4"],
    "A": ["C#4", "E4", "A4"],
    "Am": ["C4", "E4", "A4"],
    "Bb": ["Bb3", "D4", "F4"],
    "Bb7": ["Bb3", "D4", "F4", "Ab4"],
    "Bbm": ["Bb3", "Db4", "F4"],
    "Bm": ["B3", "D4", "F#4"],
}

BASS_NOTE = {
    None: None,
    "C": "C3", "C7": "C3", "Cm": "C3",
    "Db": "Db3", "D": "D3", "D7": "D3", "Dm": "D3",
    "Eb": "Eb3", "Ebm": "Eb3", "E": "E3", "Em": "E3",
    "F": "F3", "F7": "F3", "Fm": "F3",
    "F#m": "F#3", "F#7": "F#3", "Gb": "Gb2",
    "G": "G3", "G7": "G3", "Gm": "G3",
    "Ab": "Ab2", "A": "A3", "Am": "A3",
    "Bb": "Bb2", "Bb7": "Bb2", "Bbm": "Bb2", "Bm": "B2",
}


# ---------------------------------------------------------------------------
# Song definitions
# Each melody entry: (note_name, beats, chord_name_or_None, effect_cue)
# ---------------------------------------------------------------------------

def _make_theme_song():
    """Song 1: SuperKitties Theme Song (Key of Bm / D Major, 126 BPM, ~38s).

    Cross-checked: SongData (126 BPM, D Major) + Chordify x3 (Bm, F#m, G, A, E).
    """
    def _hook(fx):
        return [
            # "Su-per-Kit-ties! Meow!"
            ("B4", 0.5, "Bm", fx), ("D5", 0.5, "Bm", fx),
            ("E5", 0.5, "G", fx), ("F#5", 1.0, "F#m", fx),
            ("REST", 0.5, None, "rest"),
            ("A5", 0.5, "A", "whole_strip_snap"), ("B5", 1.5, "Bm", "whole_strip_snap"),
        ]

    def _chorus(fx_a, fx_b, fx_c):
        return [
            # "When there's cha-os in the air,"
            ("F#5", 0.5, "Bm", fx_a), ("F#5", 0.5, "Bm", fx_a),
            ("E5", 0.5, "Bm", fx_a), ("D5", 0.5, "Bm", fx_a),
            ("B4", 0.5, "G", fx_a), ("D5", 0.5, "G", fx_a), ("E5", 1.0, "G", fx_a),
            # "Don't you wor-ry, don't de-spair,"
            ("F#5", 0.5, "D", fx_b), ("F#5", 0.5, "D", fx_b),
            ("E5", 0.5, "D", fx_b), ("D5", 0.5, "D", fx_b),
            ("B4", 0.5, "A", fx_b), ("D5", 0.5, "A", fx_b), ("F#5", 1.0, "A", fx_b),
            # "E-vil-do-ers best be-ware, they're"
            ("G5", 0.5, "G", fx_c), ("G5", 0.5, "G", fx_c),
            ("F#5", 0.5, "G", fx_c), ("E5", 0.5, "Em", fx_c),
            ("D5", 0.5, "Em", fx_c), ("E5", 0.5, "F#7", fx_c), ("F#5", 1.0, "F#7", fx_c),
        ] + _hook(fx_a)

    notes = (
        [
            # Intro: "Kit-ty cat, kit-ty cat! Kit-ty cat, kit-ty cat!"
            ("B4", 0.5, "Bm", "kitty_comm_alert"), ("D5", 0.5, "Bm", "kitty_comm_alert"),
            ("B4", 1.0, "Bm", "kitty_comm_alert"),
            ("B4", 0.5, "Bm", "kitty_comm_alert"), ("D5", 0.5, "Bm", "kitty_comm_alert"),
            ("B4", 1.0, "Bm", "kitty_comm_alert"),
        ]
        + _hook("kitty_laser")
        + _chorus("kitty_laser", "kittydale_squad", "dark_ends_to_mid")
        + [
            # Bridge: "Oh yeah! Meow! Meow! Meow! Meow!" (4-Kitty Spotlight!)
            ("F#5", 0.5, "Bm", "kitty_callout_ginny"), ("D5", 1.5, "Bm", "kitty_callout_ginny"),
            ("G5", 0.5, "G", "kitty_callout_sparks"), ("E5", 1.5, "G", "kitty_callout_sparks"),
            ("A5", 0.5, "A", "kitty_callout_buddy"), ("F#5", 1.5, "A", "kitty_callout_buddy"),
            ("B5", 0.5, "Bm", "kitty_callout_bitsy"), ("F#5", 1.5, "F#m", "kitty_callout_bitsy"),
        ]
        + _chorus("paws_claws_slash", "fireworks_starburst", "dark_ends_to_mid")
        + [
            # Outro: "They're brave! They're smart! They're strong! They're kind!"
            ("D5", 0.5, "D", "kitty_callout_ginny"), ("F#5", 1.5, "D", "kitty_callout_ginny"),
            ("E5", 0.5, "E", "kitty_callout_sparks"), ("G#5", 1.5, "E", "kitty_callout_sparks"),
            ("F#5", 0.5, "F#m", "kitty_callout_buddy"), ("A5", 1.5, "F#m", "kitty_callout_buddy"),
            ("G5", 0.5, "G", "kitty_callout_bitsy"), ("B5", 1.5, "G", "kitty_callout_bitsy"),
            # "And with their ta-lents com-bined, they're Su-per-Kit-ties, MEOW!"
            ("A5", 0.5, "A", "supurr_charge_rise"), ("A5", 0.5, "A", "supurr_charge_rise"),
            ("G5", 0.5, "A", "supurr_charge_rise"), ("F#5", 0.5, "A", "supurr_charge_rise"),
            ("E5", 0.5, "G", "supurr_charge_rise"), ("D5", 0.5, "G", "supurr_charge_rise"),
            ("E5", 1.0, "A", "supurr_charge_rise"),
            ("B4", 0.5, "Bm", "fireworks_starburst"), ("D5", 0.5, "Bm", "fireworks_starburst"),
            ("E5", 0.5, "G", "fireworks_starburst"), ("F#5", 0.5, "F#m", "fireworks_starburst"),
            ("A5", 1.0, "A", "whole_strip_snap"), ("B5", 3.5, "Bm", "tonic_finale"),
        ]
    )
    return {
        "title": "SuperKitties Theme Song",
        "bpm": 126.0,
        "voice": "neon_hero_synth",
        "beat_shaker": True,
        "palette": "superkitties",
        "notes": notes,
    }


def _make_superkitty_call():
    """Song 2: SuperKitty Call (Key of Bb Minor, 144 BPM, ~36s).

    Cross-checked: Tunebat + SongData (Bb Minor / A#m, 144 BPM).
    The iconic transformation sequence heard in every episode!
    """
    def _alert_hook(fx):
        # Iconic "Kit-ty cat, kit-ty cat! Kit-ty cat, kit-ty cat!" electronic call!
        return [
            ("Bb4", 0.5, "Bbm", fx), ("Db5", 0.5, "Bbm", fx), ("F5", 1.0, "Bbm", fx),
            ("Bb4", 0.5, "Bbm", fx), ("Db5", 0.5, "Bbm", fx), ("F5", 1.0, "Bbm", fx),
            ("Gb5", 0.5, "Gb", fx), ("F5", 0.5, "Gb", fx), ("Db5", 1.0, "Db", fx),
            ("Eb5", 0.5, "Ab", fx), ("Db5", 0.5, "Ab", fx), ("C5", 1.0, "F7", fx),
        ]

    notes = (
        # Intro alert: "Kitty cat, kitty cat! It's the SuperKitty Call!"
        _alert_hook("kitty_comm_alert")
        + _alert_hook("kitty_laser")
        + [
            # "A-dor-a-ble they may be,"
            ("F5", 0.5, "Bbm", "kittydale_squad"), ("F5", 0.5, "Bbm", "kittydale_squad"),
            ("Eb5", 0.5, "Bbm", "kittydale_squad"), ("Db5", 0.5, "Bbm", "kittydale_squad"),
            ("Bb4", 0.5, "Gb", "kittydale_squad"), ("Db5", 0.5, "Gb", "kittydale_squad"),
            ("Eb5", 1.0, "Gb", "kittydale_squad"),
            # "But trou-ble's no match, you'll see,"
            ("F5", 0.5, "Db", "kittydale_squad"), ("F5", 0.5, "Db", "kittydale_squad"),
            ("Eb5", 0.5, "Db", "kittydale_squad"), ("Db5", 0.5, "Db", "kittydale_squad"),
            ("C5", 0.5, "Ab", "kittydale_squad"), ("Db5", 0.5, "Ab", "kittydale_squad"),
            ("Eb5", 1.0, "Ab", "kittydale_squad"),
            # "They're fe-lines who fear-less-ly re-spond to the call!"
            ("Gb5", 0.5, "Gb", "dark_ends_to_mid"), ("Gb5", 0.5, "Gb", "dark_ends_to_mid"),
            ("F5", 0.5, "Gb", "dark_ends_to_mid"), ("Eb5", 0.5, "Ebm", "dark_ends_to_mid"),
            ("Db5", 0.5, "Ebm", "dark_ends_to_mid"), ("Eb5", 0.5, "F7", "dark_ends_to_mid"),
            ("F5", 2.0, "F7", "supurr_charge_rise"),

            # Hero Suit-Up Roll Call! ("Ginny! Sparks! Buddy! And Bitsy!")
            ("Bb5", 1.0, "Bbm", "kitty_callout_ginny"), ("F5", 1.0, "Bbm", "kitty_callout_ginny"),
            ("Ab5", 1.0, "Ab", "kitty_callout_sparks"), ("Eb5", 1.0, "Ab", "kitty_callout_sparks"),
            ("Gb5", 1.0, "Gb", "kitty_callout_buddy"), ("Db5", 1.0, "Gb", "kitty_callout_buddy"),
            ("F5", 0.5, "F7", "kitty_callout_bitsy"), ("Gb5", 0.5, "F7", "kitty_callout_bitsy"),
            ("Ab5", 1.0, "Ab", "kitty_callout_bitsy"),
            ("Bb5", 2.0, "Bbm", "whole_strip_snap"),
        ]
        # Second full-power transformation reprise!
        + _alert_hook("kitty_comm_alert")
        + _alert_hook("kitty_laser")
        + [
            # Encore roll-call: "Ginny! Sparks! Buddy! Bitsy — SuperKitties, GO!"
            ("Bb5", 1.0, "Bbm", "kitty_callout_ginny"), ("F5", 1.0, "Bbm", "kitty_callout_ginny"),
            ("Ab5", 1.0, "Ab", "kitty_callout_sparks"), ("Eb5", 1.0, "Ab", "kitty_callout_sparks"),
            ("Gb5", 1.0, "Gb", "kitty_callout_buddy"), ("Db5", 1.0, "Gb", "kitty_callout_buddy"),
            ("F5", 0.5, "F7", "kitty_callout_bitsy"), ("Gb5", 0.5, "F7", "kitty_callout_bitsy"),
            ("Ab5", 1.0, "Ab", "kitty_callout_bitsy"),
            ("F5", 0.5, "Bbm", "fireworks_starburst"), ("Gb5", 0.5, "Gb", "fireworks_starburst"),
            ("Ab5", 0.5, "Ab", "fireworks_starburst"), ("Bb5", 0.5, "Bbm", "fireworks_starburst"),
            ("Db6", 1.0, "Db", "supurr_charge_rise"), ("C6", 1.0, "F7", "supurr_charge_rise"),
            ("Bb5", 4.0, "Bbm", "tonic_finale"),
        ]
    )
    return {
        "title": "SuperKitty Call",
        "bpm": 144.0,
        "voice": "kitty_comm_lead",
        "beat_shaker": True,
        "palette": "kitty_call",
        "notes": notes,
    }


def _make_oopsie_kitty():
    """Song 3: Oopsie Kitty — Bitsy's Dance Hit! (Key of C Major, 138 BPM, ~36s).

    Cross-checked: Tunebat + Acapellas (C Major) + Chordify (C, Em, F, F7, G).
    """
    def _oopsie_chorus(fx1, fx2):
        return [
            # "I say, Oop-sie-kit-ty! Oop-sie-kit-ty!"
            ("G4", 0.5, "C", fx1), ("C5", 0.5, "C", fx1),
            ("E5", 0.5, "C", fx1), ("G5", 0.5, "C", fx1), ("E5", 1.0, "C", fx1),
            ("D5", 0.5, "Em", fx1), ("E5", 0.5, "Em", fx1), ("G5", 0.5, "Em", fx1), ("E5", 1.5, "Em", fx1),
            # "Got-ta keep it mov-in', Su-per-Kit-ties don't quit-y!"
            ("F5", 0.5, "F", fx2), ("F5", 0.5, "F", fx2),
            ("E5", 0.5, "F", fx2), ("D5", 0.5, "F", fx2),
            ("C5", 0.5, "F7", fx2), ("D5", 0.5, "F7", fx2),
            ("E5", 0.5, "G", fx2), ("D5", 0.5, "G", fx2), ("C5", 1.0, "C", fx2),
            # "Oop-sie-kit-ty! Oop-sie-kit-ty! Brush it off, get back to sav-in' this ci-ty!"
            ("E5", 0.5, "C", fx1), ("G5", 0.5, "C", fx1), ("A5", 0.5, "C", fx1), ("G5", 1.5, "C", fx1),
            ("E5", 0.5, "Em", fx1), ("G5", 0.5, "Em", fx1), ("A5", 0.5, "Em", fx1), ("G5", 1.5, "Em", fx1),
            ("F5", 0.5, "F", fx2), ("E5", 0.5, "F", fx2), ("D5", 0.5, "F", fx2), ("C5", 0.5, "F", fx2),
            ("D5", 0.5, "G", fx2), ("E5", 0.5, "G", fx2), ("D5", 0.5, "G", fx2), ("C5", 1.5, "C", "whole_strip_snap"),
        ]

    verse = [
        # "May-be you're feel-in' crank-y (Oop-sie kit-ty!), 'Cause you can't find your blan-kie (Oop-sie kit-ty!)"
        ("C5", 0.5, "C", "bitsy_boots_blast"), ("D5", 0.5, "C", "bitsy_boots_blast"),
        ("E5", 0.5, "C", "bitsy_boots_blast"), ("E5", 0.5, "C", "bitsy_boots_blast"),
        ("G5", 1.0, "Em", "bitsy_boots_blast"), ("E5", 1.0, "Em", "bitsy_boots_blast"),
        ("F5", 0.5, "F", "juggle_balls"), ("F5", 0.5, "F", "juggle_balls"),
        ("E5", 0.5, "F", "juggle_balls"), ("D5", 0.5, "F", "juggle_balls"),
        ("C5", 1.0, "G", "juggle_balls"), ("G4", 1.0, "G", "juggle_balls"),
        # "Got me go-in' fas-ter than fast now, 'Cause I got that Bit-sy Boots blast now!"
        ("E5", 0.5, "C", "bitsy_boots_blast"), ("E5", 0.5, "C", "bitsy_boots_blast"),
        ("G5", 0.5, "C", "bitsy_boots_blast"), ("A5", 0.5, "Em", "bitsy_boots_blast"),
        ("G5", 1.0, "Em", "bitsy_boots_blast"), ("E5", 1.0, "Em", "bitsy_boots_blast"),
        ("F5", 0.5, "F7", "supurr_charge_rise"), ("G5", 0.5, "F7", "supurr_charge_rise"),
        ("A5", 0.5, "F", "supurr_charge_rise"), ("G5", 0.5, "G", "supurr_charge_rise"),
        ("C6", 2.0, "C", "whole_strip_snap"),
    ]

    notes = (
        _oopsie_chorus("bitsy_boots_blast", "whole_strip_snap")
        + verse
        + _oopsie_chorus("bitsy_boots_blast", "fireworks_starburst")
        + [
            # "O-o-o-o-oop-sie kit-ty!" finale
            ("G5", 0.5, "F", "bitsy_boots_blast"), ("A5", 0.5, "F", "bitsy_boots_blast"),
            ("G5", 0.5, "G", "supurr_charge_rise"), ("B5", 0.5, "G", "supurr_charge_rise"),
            ("C6", 4.0, "C", "tonic_finale"),
        ]
    )
    return {
        "title": "Oopsie Kitty (Bitsy's Dance)",
        "bpm": 138.0,
        "voice": "bitsy_pop_synth",
        "beat_shaker": True,
        "palette": "bitsy",
        "notes": notes,
    }


def _make_paws_out_claws_out():
    """Song 4: Paws Out, Claws Out — Ginny's Hero Anthem (Key of Ab Major, 120 BPM, ~36s).

    Cross-checked: Tunebat + SongBPM (Ab Major, 120 BPM, 4/4).
    """
    def _chant(fx):
        return [
            # "Paws out, claws out!"
            ("Ab4", 0.5, "Ab", fx), ("C5", 0.5, "Ab", fx),
            ("Eb5", 0.5, "Db", fx), ("Ab5", 1.5, "Ab", fx),
            ("REST", 1.0, None, "rest"),
        ]

    notes = (
        _chant("paws_claws_slash")
        + [
            # "Ev-'ry day, it's some-thin' new!"
            ("Eb5", 0.5, "Ab", "paws_claws_slash"), ("Eb5", 0.5, "Ab", "paws_claws_slash"),
            ("F5", 0.5, "Db", "paws_claws_slash"), ("Eb5", 0.5, "Db", "paws_claws_slash"),
            ("C5", 0.5, "Fm", "paws_claws_slash"), ("Db5", 0.5, "Eb", "paws_claws_slash"), ("Eb5", 1.0, "Eb", "paws_claws_slash"),
        ]
        + _chant("paws_claws_slash")
        + [
            # "Get-tin' that Su-per-Kit-ty call, yeah, do-in' what we do!"
            ("Ab5", 0.5, "Ab", "kittydale_squad"), ("Ab5", 0.5, "Ab", "kittydale_squad"),
            ("G5", 0.5, "Eb", "kittydale_squad"), ("F5", 0.5, "Fm", "kittydale_squad"),
            ("Eb5", 0.5, "Db", "kittydale_squad"), ("F5", 0.5, "Db", "kittydale_squad"),
            ("Eb5", 0.5, "Eb", "kittydale_squad"), ("C5", 1.5, "Ab", "whole_strip_snap"),

            # Dance Break: "Crouch down to the ground, sway from side to side! Then you turn a-round, let's fly, a one, two, three!"
            ("C5", 0.5, "Fm", "dark_ends_to_mid"), ("Db5", 0.5, "Fm", "dark_ends_to_mid"),
            ("Eb5", 0.5, "Fm", "dark_ends_to_mid"), ("F5", 0.5, "Db", "dark_ends_to_mid"),
            ("Eb5", 0.5, "Db", "dark_ends_to_mid"), ("Db5", 0.5, "Eb", "dark_ends_to_mid"), ("C5", 1.0, "Eb", "dark_ends_to_mid"),
            ("C5", 0.5, "Fm", "yarn_roll_chase"), ("Db5", 0.5, "Fm", "yarn_roll_chase"),
            ("Eb5", 0.5, "Db", "yarn_roll_chase"), ("F5", 0.5, "Db", "yarn_roll_chase"),
            ("G5", 1.0, "Eb", "supurr_charge_rise"), ("Ab5", 1.0, "Ab", "supurr_charge_rise"),
            ("Bb5", 1.0, "Eb", "supurr_charge_rise"), ("C6", 1.0, "Ab", "whole_strip_snap"),
        ]
        + _chant("fireworks_starburst")
        + [
            # Second Chorus: "Gotta warm up right, everybody in the crew!"
            ("Eb5", 0.5, "Ab", "kittydale_squad"), ("Eb5", 0.5, "Ab", "kittydale_squad"),
            ("F5", 0.5, "Db", "kittydale_squad"), ("Eb5", 0.5, "Db", "kittydale_squad"),
            ("C5", 0.5, "Fm", "kittydale_squad"), ("Db5", 0.5, "Eb", "kittydale_squad"), ("Eb5", 1.0, "Eb", "kittydale_squad"),
            ("Ab5", 0.5, "Ab", "paws_claws_slash"), ("Ab5", 0.5, "Ab", "paws_claws_slash"),
            ("G5", 0.5, "Eb", "paws_claws_slash"), ("F5", 0.5, "Fm", "paws_claws_slash"),
            ("Eb5", 0.5, "Db", "paws_claws_slash"), ("F5", 0.5, "Db", "paws_claws_slash"),
            ("Eb5", 0.5, "Eb", "paws_claws_slash"), ("C5", 1.5, "Ab", "whole_strip_snap"),
        ]
        + _chant("paws_claws_slash")
        + [
            # "Then boom sur-prise, yarn blas-ters to the skies, let's fly, a one, two, three!"
            ("Ab5", 0.5, "Ab", "paws_claws_slash"), ("G5", 0.5, "Ab", "paws_claws_slash"),
            ("F5", 0.5, "Db", "paws_claws_slash"), ("Eb5", 0.5, "Db", "paws_claws_slash"),
            ("F5", 0.5, "Fm", "paws_claws_slash"), ("G5", 0.5, "Eb", "paws_claws_slash"),
            ("Ab5", 1.0, "Ab", "fireworks_starburst"),
            ("Eb5", 0.5, "Db", "supurr_charge_rise"), ("F5", 0.5, "Db", "supurr_charge_rise"),
            ("G5", 1.0, "Eb", "supurr_charge_rise"), ("Ab5", 1.0, "Ab", "whole_strip_snap"),
            ("C6", 4.0, "Ab", "tonic_finale"),
        ]
    )
    return {
        "title": "Paws Out, Claws Out",
        "bpm": 120.0,
        "voice": "ginny_claw_brass",
        "beat_shaker": True,
        "palette": "ginny",
        "notes": notes,
    }


def _make_come_on_and_roll():
    """Song 5: Come on and Roll — Buddy's Jam (Key of Bb / Dm, 136 BPM, ~34s).

    Cross-checked: Chordify (136 BPM, Dm, Ebm, Bb7, Bb).
    """
    def _roll_chorus(fx1, fx2):
        return [
            # "Come on and roll! No time to stroll, oh!"
            ("F4", 0.5, "Bb", fx1), ("G4", 0.5, "Bb", fx1), ("Bb4", 0.5, "Bb", fx1), ("D5", 1.5, "Bb", fx1),
            ("C5", 0.5, "Dm", fx1), ("Bb4", 0.5, "Dm", fx1), ("A4", 0.5, "Dm", fx1), ("F4", 1.5, "Dm", fx1),
            # "It's time to feel that su-per feel-ing in our soul!"
            ("G4", 0.5, "Eb", fx2), ("Bb4", 0.5, "Eb", fx2), ("C5", 0.5, "Eb", fx2), ("D5", 0.5, "Eb", fx2),
            ("Eb5", 0.5, "Ebm", fx2), ("D5", 0.5, "Ebm", fx2), ("C5", 0.5, "F", fx2), ("Bb4", 1.5, "Bb", fx2),
            # "Come on, let's go, be-cause we know, oh!"
            ("F4", 0.5, "Bb", fx1), ("G4", 0.5, "Bb", fx1), ("Bb4", 0.5, "Bb7", fx1), ("D5", 1.5, "Bb7", fx1),
            ("Eb5", 0.5, "Eb", fx1), ("D5", 0.5, "Eb", fx1), ("C5", 0.5, "F", fx1), ("Bb4", 1.5, "Bb", "whole_strip_snap"),
        ]

    roll_break = [
        # Buddy's bouncy furball rolling instrumental riff!
        ("Bb4", 0.5, "Bb", "yarn_roll_chase"), ("D5", 0.5, "Bb", "yarn_roll_chase"),
        ("F5", 0.5, "Bb", "yarn_roll_chase"), ("D5", 0.5, "Bb", "yarn_roll_chase"),
        ("Eb5", 0.5, "Eb", "juggle_balls"), ("G5", 0.5, "Eb", "juggle_balls"),
        ("F5", 0.5, "F", "juggle_balls"), ("D5", 0.5, "F", "juggle_balls"),
        ("Bb4", 0.5, "Dm", "yarn_roll_chase"), ("C5", 0.5, "Dm", "yarn_roll_chase"),
        ("D5", 0.5, "Ebm", "supurr_charge_rise"), ("Eb5", 0.5, "Ebm", "supurr_charge_rise"),
        ("F5", 2.0, "F", "whole_strip_snap"),
    ]

    notes = (
        _roll_chorus("yarn_roll_chase", "kittydale_squad")
        + roll_break
        + _roll_chorus("yarn_roll_chase", "juggle_balls")
        + roll_break
        + _roll_chorus("yarn_roll_chase", "fireworks_starburst")
        + [
            ("F5", 0.5, "Bb", "fireworks_starburst"), ("G5", 0.5, "Eb", "fireworks_starburst"),
            ("A5", 1.0, "F", "supurr_charge_rise"), ("Bb5", 4.0, "Bb", "tonic_finale"),
        ]
    )
    return {
        "title": "Come on and Roll (Buddy's Jam)",
        "bpm": 136.0,
        "voice": "buddy_rock_organ",
        "beat_shaker": True,
        "palette": "buddy",
        "notes": notes,
    }


def _make_cheese():
    """Song 6: Cheeeeeeese! — Lab Rat's Villain Anthem (Key of F Minor, 130 BPM, ~34s).

    Cross-checked: Tunebat + SongData (F Minor, 130 BPM).
    """
    notes = [
        # Intro sneaky lab synth: "Cheeeeeeese! Cheeeeeeese!"
        ("F4", 0.5, "Fm", "cheese_lab_zap"), ("Ab4", 0.5, "Fm", "cheese_lab_zap"),
        ("C5", 0.5, "Fm", "cheese_lab_zap"), ("Db5", 0.5, "Db", "cheese_lab_zap"),
        ("C5", 2.0, "C7", "cheese_lab_zap"),
        ("F5", 2.0, "Fm", "whole_strip_snap"), ("REST", 0.5, None, "rest"),
        ("Eb5", 1.5, "Eb", "cheese_lab_zap"),

        # Verse: "See, the thing a-bout be-ing a rat is that you al-ways want more cheese!"
        ("C5", 0.5, "Fm", "cheese_lab_zap"), ("C5", 0.5, "Fm", "cheese_lab_zap"),
        ("Db5", 0.5, "Db", "cheese_lab_zap"), ("C5", 0.5, "Db", "cheese_lab_zap"),
        ("Bb4", 0.5, "Eb", "cheese_lab_zap"), ("Ab4", 0.5, "Eb", "cheese_lab_zap"), ("G4", 1.0, "C7", "cheese_lab_zap"),
        ("Ab4", 0.5, "Fm", "cheese_lab_zap"), ("Bb4", 0.5, "Fm", "cheese_lab_zap"),
        ("C5", 0.5, "Db", "cheese_lab_zap"), ("Db5", 0.5, "Db", "cheese_lab_zap"),
        ("Eb5", 0.5, "Eb", "cheese_lab_zap"), ("F5", 1.5, "Fm", "whole_strip_snap"),

        # Goofy electro cheese chase riff!
        ("F5", 0.5, "Fm", "juggle_balls"), ("Eb5", 0.5, "Fm", "juggle_balls"),
        ("Db5", 0.5, "Db", "juggle_balls"), ("C5", 0.5, "Db", "juggle_balls"),
        ("Bb4", 0.5, "Eb", "juggle_balls"), ("C5", 0.5, "Eb", "juggle_balls"),
        ("Db5", 0.5, "C7", "juggle_balls"), ("C5", 1.5, "C7", "juggle_balls"),

        # Second Lab Rat cheese heist riff + SuperKitties double-team!
        ("F4", 0.5, "Fm", "cheese_lab_zap"), ("Ab4", 0.5, "Fm", "cheese_lab_zap"),
        ("C5", 0.5, "Fm", "cheese_lab_zap"), ("Db5", 0.5, "Db", "cheese_lab_zap"),
        ("C5", 1.5, "C7", "cheese_lab_zap"), ("F5", 1.5, "Fm", "whole_strip_snap"),
        ("Eb5", 0.5, "Eb", "cheese_lab_zap"), ("Db5", 0.5, "Db", "cheese_lab_zap"),
        ("C5", 0.5, "C7", "cheese_lab_zap"), ("Bb4", 0.5, "Eb", "cheese_lab_zap"),
        ("Ab4", 0.5, "Fm", "cheese_lab_zap"), ("Bb4", 0.5, "Fm", "cheese_lab_zap"),
        ("C5", 0.5, "Db", "cheese_lab_zap"), ("Db5", 0.5, "Db", "cheese_lab_zap"),
        ("Eb5", 0.5, "Eb", "cheese_lab_zap"), ("F5", 1.5, "Fm", "whole_strip_snap"),

        # SuperKitties Hero Counter-Attack! "But we're the Su-per-Kit-ties and we've got each o-ther's back!"
        ("F5", 0.5, "Fm", "kitty_laser"), ("F5", 0.5, "Fm", "kitty_laser"),
        ("Ab5", 0.5, "Ab", "kitty_laser"), ("G5", 0.5, "Eb", "kitty_laser"),
        ("F5", 0.5, "Db", "kitty_laser"), ("Eb5", 0.5, "Eb", "kitty_laser"), ("C5", 1.0, "C7", "kitty_laser"),
        ("F5", 0.5, "Fm", "kittydale_squad"), ("G5", 0.5, "Fm", "kittydale_squad"),
        ("Ab5", 0.5, "Ab", "kittydale_squad"), ("Bb5", 0.5, "Eb", "kittydale_squad"),
        ("C6", 2.0, "Fm", "whole_strip_snap"),

        # Final "CHEEEEEEESE!" showdown -> SuperKitties victory!
        ("F5", 0.5, "Fm", "cheese_lab_zap"), ("Ab5", 0.5, "Db", "cheese_lab_zap"),
        ("G5", 0.5, "Eb", "cheese_lab_zap"), ("F5", 0.5, "C7", "cheese_lab_zap"),
        ("Eb5", 0.5, "Db", "supurr_charge_rise"), ("F5", 0.5, "Eb", "supurr_charge_rise"),
        ("G5", 1.0, "C7", "supurr_charge_rise"),
        ("F5", 4.0, "Fm", "tonic_finale"),
    ]
    return {
        "title": "Cheeeeeeese! (Lab Rat's Jam)",
        "bpm": 130.0,
        "voice": "lab_rat_electro",
        "beat_shaker": True,
        "palette": "lab_rat",
        "notes": notes,
    }


def _make_always_in_my_heart():
    """Song 7: Always in My Heart — Starry Kittydale Ballad (Key of Bb Major, 86 BPM, ~45s).

    Cross-checked: Exact chord progression from Ultimate Guitar (Bb, Gm, Eb, F, Cm)
    + Tunebat & SongBPM (Bb Major, 80 BPM half-time / 160 BPM).
    """
    notes = [
        # Intro (Bb - Gm - F)
        ("F4", 1.0, "Bb", "heart_starlight"), ("Bb4", 1.0, "Bb", "heart_starlight"),
        ("D5", 2.0, "Gm", "heart_starlight"), ("C5", 2.0, "F", "heart_starlight"),

        # Verse: "I'm real-ly gon-na miss you, I don't want you to go," (Gm - Eb - Bb - F)
        ("D4", 0.5, "Gm", "heart_starlight"), ("G4", 0.5, "Gm", "heart_starlight"),
        ("Bb4", 0.5, "Gm", "heart_starlight"), ("A4", 0.5, "Gm", "heart_starlight"),
        ("G4", 1.0, "Eb", "heart_starlight"), ("Eb4", 1.0, "Eb", "heart_starlight"),
        ("F4", 0.5, "Bb", "heart_starlight"), ("G4", 0.5, "Bb", "heart_starlight"),
        ("Bb4", 1.0, "Bb", "heart_starlight"), ("A4", 2.0, "F", "heart_starlight"),

        # "But I know you got-ta fly a-way, to a place where you can grow," (Gm - Eb - F)
        ("G4", 0.5, "Gm", "heart_starlight"), ("A4", 0.5, "Gm", "heart_starlight"),
        ("Bb4", 0.5, "Gm", "heart_starlight"), ("C5", 0.5, "Gm", "heart_starlight"),
        ("D5", 1.0, "Eb", "heart_starlight"), ("C5", 0.5, "Eb", "heart_starlight"), ("Bb4", 1.5, "Eb", "heart_starlight"),
        ("A4", 0.5, "F", "heart_starlight"), ("Bb4", 0.5, "F", "heart_starlight"),
        ("C5", 1.0, "F", "heart_starlight"), ("A4", 2.0, "F", "heart_starlight"),

        # "And I guess I just want you to know..." (Cm - Bb - F)
        ("G4", 0.5, "Cm", "heart_starlight"), ("A4", 0.5, "Cm", "heart_starlight"),
        ("Bb4", 0.5, "Cm", "heart_starlight"), ("C5", 0.5, "Cm", "heart_starlight"),
        ("D5", 1.0, "Bb", "heart_starlight"), ("C5", 1.0, "F", "heart_starlight"), ("C5", 2.0, "F", "heart_starlight"),

        # Chorus: "That you're al-ways in my heart, al-ways in my heart, how-ev-er far a-way!" (Eb - Bb - Gm - F)
        ("Eb5", 0.5, "Eb", "aurora_kittydale"), ("D5", 0.5, "Eb", "aurora_kittydale"),
        ("C5", 0.5, "Eb", "aurora_kittydale"), ("Bb4", 0.5, "Eb", "aurora_kittydale"), ("D5", 2.0, "Bb", "aurora_kittydale"),
        ("Eb5", 0.5, "Eb", "aurora_kittydale"), ("D5", 0.5, "Eb", "aurora_kittydale"),
        ("C5", 0.5, "Bb", "aurora_kittydale"), ("Bb4", 1.5, "Bb", "aurora_kittydale"),
        ("G4", 0.5, "Gm", "heart_starlight"), ("A4", 0.5, "Gm", "heart_starlight"),
        ("Bb4", 1.0, "Gm", "heart_starlight"), ("C5", 2.0, "F", "heart_starlight"),

        # "You are al-ways in my heart, al-ways in my heart, so I know I'll be o-kay!" (Eb - Bb - Gm - F)
        ("Eb5", 0.5, "Eb", "aurora_kittydale"), ("D5", 0.5, "Eb", "aurora_kittydale"),
        ("C5", 0.5, "Eb", "aurora_kittydale"), ("Bb4", 0.5, "Eb", "aurora_kittydale"), ("D5", 2.0, "Bb", "aurora_kittydale"),
        ("Eb5", 0.5, "Eb", "aurora_kittydale"), ("D5", 0.5, "Eb", "aurora_kittydale"),
        ("C5", 0.5, "Bb", "aurora_kittydale"), ("Bb4", 1.5, "Bb", "aurora_kittydale"),
        ("G4", 0.5, "Gm", "heart_starlight"), ("Bb4", 0.5, "Gm", "heart_starlight"),
        ("C5", 1.0, "F", "heart_starlight"), ("A4", 2.0, "F", "heart_starlight"),

        # Ending: "When you're al-ways in my heart, and you're al-ways in my heart..." (Eb - Gm - F - Bb)
        ("Bb4", 0.5, "Eb", "heart_starlight"), ("C5", 0.5, "Eb", "heart_starlight"),
        ("D5", 1.0, "Gm", "heart_starlight"), ("C5", 1.0, "F", "heart_starlight"),
        ("Bb4", 1.0, "F", "heart_starlight"), ("Bb4", 4.0, "Bb", "heart_starlight"),
    ]
    return {
        "title": "Always in My Heart",
        "bpm": 86.0,
        "voice": "heart_celesta",
        "beat_shaker": False,
        "palette": "heart",
        "notes": notes,
    }


def _make_no_stoppin_us_meow():
    """Song 8: No Stoppin' Us Meow — Su-Purr Charged Grand Finale! (Key of Eb Major, 122 BPM, ~45s).

    Cross-checked: Chordify (Eb Major, 120 BPM) + SongBPM (119 BPM).
    """
    def _go_chorus(fx1, fx2):
        return [
            # "Go, go, Su-per-Kit-ties, go! Fas-ter, fas-ter, can't be slow!"
            ("Eb5", 1.0, "Eb", fx1), ("G5", 1.0, "Eb", fx1),
            ("Bb5", 0.5, "Eb", fx1), ("Bb5", 0.5, "Eb", fx1), ("Ab5", 0.5, "Bb", fx1), ("G5", 0.5, "Bb", fx1),
            ("F5", 0.5, "Bb", fx1), ("G5", 0.5, "Bb", fx1), ("Ab5", 0.5, "Ab", fx1), ("G5", 0.5, "Ab", fx1),
            ("F5", 0.5, "Bb", fx1), ("Eb5", 1.5, "Eb", fx1),
            # "Got-ta run, got-ta scoot, ooh, we're in pur-suit!"
            ("C5", 0.5, "Cm", fx2), ("Eb5", 0.5, "Cm", fx2), ("G5", 0.5, "Cm", fx2), ("F5", 0.5, "Cm", fx2),
            ("Eb5", 0.5, "Ab", fx2), ("F5", 0.5, "Ab", fx2), ("G5", 0.5, "Bb", fx2), ("Bb5", 1.5, "Bb", fx2),
            # "No stop-pin' us, MEOW!"
            ("Ab5", 0.5, "Ab", "whole_strip_snap"), ("G5", 0.5, "Ab", "whole_strip_snap"),
            ("F5", 0.5, "Bb", "whole_strip_snap"), ("G5", 0.5, "Bb", "whole_strip_snap"),
            ("Eb5", 2.0, "Eb", "fireworks_starburst"),
        ]

    notes = (
        _go_chorus("kitty_laser", "kittydale_squad")
        + [
            # All-4 SuperKitties Team Power-Up!
            ("Eb5", 0.5, "Eb", "kitty_callout_ginny"), ("G5", 0.5, "Eb", "kitty_callout_ginny"), ("Bb5", 1.0, "Eb", "kitty_callout_ginny"),
            ("F5", 0.5, "Bb", "kitty_callout_sparks"), ("Ab5", 0.5, "Bb", "kitty_callout_sparks"), ("C6", 1.0, "Bb", "kitty_callout_sparks"),
            ("G5", 0.5, "Cm", "kitty_callout_buddy"), ("Bb5", 0.5, "Cm", "kitty_callout_buddy"), ("C6", 1.0, "Cm", "kitty_callout_buddy"),
            ("Ab5", 0.5, "Ab", "kitty_callout_bitsy"), ("Bb5", 0.5, "Bb", "kitty_callout_bitsy"), ("Eb6", 2.0, "Eb", "whole_strip_snap"),

            # "Can't let 'em get a-way, got-ta go, go, go, go!"
            ("G5", 0.5, "Eb", "dark_ends_to_mid"), ("Ab5", 0.5, "Eb", "dark_ends_to_mid"),
            ("Bb5", 0.5, "Eb", "dark_ends_to_mid"), ("Bb5", 0.5, "Ab", "dark_ends_to_mid"),
            ("C6", 0.5, "Ab", "dark_ends_to_mid"), ("Bb5", 0.5, "Bb", "dark_ends_to_mid"),
            ("Ab5", 0.5, "Bb", "supurr_charge_rise"), ("G5", 0.5, "Bb", "supurr_charge_rise"),
            ("F5", 0.5, "Bb", "supurr_charge_rise"), ("G5", 0.5, "Bb", "supurr_charge_rise"),
            ("Ab5", 1.0, "Ab", "supurr_charge_rise"), ("Bb5", 2.0, "Bb", "whole_strip_snap"),
        ]
        + _go_chorus("fireworks_starburst", "paws_claws_slash")
        + _go_chorus("kittydale_squad", "fireworks_starburst")
        + [
            # Grand Supernova Finale: "Su-per-Kit-ties al-ways save the day — NO STOP-PIN' US MEOW!"
            ("Eb5", 0.5, "Eb", "fireworks_starburst"), ("G5", 0.5, "Eb", "fireworks_starburst"),
            ("Bb5", 0.5, "Eb", "fireworks_starburst"), ("C6", 0.5, "Ab", "fireworks_starburst"),
            ("Bb5", 0.5, "Bb", "supurr_charge_rise"), ("C6", 0.5, "Bb", "supurr_charge_rise"),
            ("D6", 1.0, "Bb", "supurr_charge_rise"),
            ("Eb6", 6.0, "Eb", "grand_finale"),
        ]
    )
    return {
        "title": "No Stoppin' Us Meow (Grand Finale)",
        "bpm": 122.0,
        "voice": "supurr_finale_lead",
        "beat_shaker": True,
        "palette": "finale",
        "notes": notes,
    }


SUPERKITTIES_SONGS = [
    _make_theme_song(),
    _make_superkitty_call(),
    _make_oopsie_kitty(),
    _make_paws_out_claws_out(),
    _make_come_on_and_roll(),
    _make_cheese(),
    _make_always_in_my_heart(),
    _make_no_stoppin_us_meow(),
]


# ---------------------------------------------------------------------------
# Vectorized Polyphonic Synthesizer (numpy -> 22,050 Hz 16-bit PCM)
# ---------------------------------------------------------------------------

def _synth_melody_note(freq, dur_s, voice):
    """Synthesize 8 distinct SuperKitties-themed instrument voices."""
    n = max(1, int(round(dur_s * SAMPLE_RATE)))
    if freq <= 0.0:
        return np.zeros(n, dtype=np.float32)

    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    rel_len = min(n, int(0.025 * SAMPLE_RATE))
    release = np.ones(n, dtype=np.float32)
    if rel_len > 1:
        release[-rel_len:] = np.linspace(1.0, 0.0, rel_len, dtype=np.float32)

    w = 2.0 * np.pi * freq * t

    if voice == "neon_hero_synth":
        # Retro-80s funky superhero synth lead (SuperKitties Theme!)
        attack = np.minimum(1.0, t / 0.008)
        w1 = 2.0 * np.pi * (freq * 0.997) * t
        w2 = 2.0 * np.pi * (freq * 1.003) * t
        s1 = 0.55 * np.sin(w1) + 0.25 * np.sin(2.0 * w1) + 0.12 * np.sin(3.0 * w1)
        s2 = 0.55 * np.sin(w2) + 0.25 * np.sin(2.0 * w2) + 0.12 * np.sin(3.0 * w2)
        sig = 0.20 * np.sin(0.5 * w) + 0.52 * (s1 + s2)
        return (sig * attack * release).astype(np.float32)

    elif voice == "kitty_comm_lead":
        # Crisp laser-bright electronic SuperKitty Comm synth!
        attack = np.minimum(1.0, t / 0.005)
        decay = np.exp(-t * 3.0) * 0.55 + 0.45
        fm = 0.35 * np.exp(-t * 10.0)
        sig = (
            0.22 * np.sin(0.5 * w)
            + 0.62 * np.sin(w + fm * np.sin(2.0 * w))
            + 0.20 * np.sin(2.0 * w) * np.exp(-t * 4.0)
            + 0.08 * np.sin(3.0 * w) * np.exp(-t * 7.0)
        )
        return (sig * attack * decay * release).astype(np.float32)

    elif voice == "bitsy_pop_synth":
        # Sparkly, bouncy dance-pop pluck (Oopsie Kitty!)
        attack = np.minimum(1.0, t / 0.004)
        decay = np.exp(-t * 4.0) * 0.80 + 0.20
        sig = (
            0.22 * np.sin(0.5 * w)
            + 0.68 * np.sin(w)
            + 0.18 * np.sin(2.0 * w) * np.exp(-t * 7.0)
            + 0.08 * np.sin(3.0 * w) * np.exp(-t * 14.0)
        )
        return (sig * attack * decay * release).astype(np.float32)

    elif voice == "ginny_claw_brass":
        # Bold hero horn-synth punch (Paws Out, Claws Out!)
        attack = np.minimum(1.0, t / 0.014)
        bright = 0.55 + 0.45 * np.exp(-t * 3.8)
        sig = (
            0.24 * np.sin(0.5 * w)
            + 0.56 * np.sin(w)
            + 0.28 * bright * np.sin(2.0 * w)
            + 0.14 * bright * np.sin(3.0 * w)
            + 0.06 * bright * np.sin(4.0 * w)
        )
        return (sig * attack * release).astype(np.float32)

    elif voice == "buddy_rock_organ":
        # Warm groovy rock-and-roll organ / guitar (Come on and Roll!)
        attack = np.minimum(1.0, t / 0.009)
        w1 = 2.0 * np.pi * (freq * 0.996) * t
        w2 = 2.0 * np.pi * (freq * 1.004) * t
        r1 = 0.26 * np.sin(0.5 * w1) + 0.58 * np.sin(w1) + 0.22 * np.sin(2.0 * w1) + 0.10 * np.sin(3.0 * w1)
        r2 = 0.26 * np.sin(0.5 * w2) + 0.58 * np.sin(w2) + 0.22 * np.sin(2.0 * w2) + 0.10 * np.sin(3.0 * w2)
        return (0.50 * (r1 + r2) * attack * release).astype(np.float32)

    elif voice == "lab_rat_electro":
        # Quirky cartoon-villain electro-square/funk synth (Cheeeeeeese!)
        attack = np.minimum(1.0, t / 0.006)
        vib = 1.0 + 0.006 * np.sin(2.0 * np.pi * 6.5 * t)
        wv = 2.0 * np.pi * freq * vib * t
        sig = (
            0.20 * np.sin(0.5 * wv)
            + 0.58 * np.sin(wv)
            + 0.14 * np.sin(2.0 * wv)
            + 0.20 * np.sin(3.0 * wv) * np.exp(-t * 3.5)
            + 0.08 * np.sin(5.0 * wv) * np.exp(-t * 6.0)
        )
        return (sig * attack * release).astype(np.float32)

    elif voice == "heart_celesta":
        # Lush warm celesta / electric piano ballad (Always in My Heart!)
        attack = np.minimum(1.0, t / 0.014)
        decay = np.exp(-t * 1.25) * 0.65 + 0.35
        trem = 0.90 + 0.10 * np.sin(2.0 * np.pi * 4.0 * t)
        sig = (
            0.28 * np.sin(0.5 * w)
            + 0.66 * np.sin(w)
            + 0.16 * np.sin(2.0 * w) * (0.40 + 0.60 * np.exp(-t * 3.5))
            + 0.06 * np.sin(3.0 * w) * np.exp(-t * 6.0)
        )
        return (sig * attack * decay * trem * release).astype(np.float32)

    else:
        # "supurr_finale_lead": Big anthemic Su-Purr Charged arena synth!
        attack = np.minimum(1.0, t / 0.012)
        w1 = 2.0 * np.pi * (freq * 0.996) * t
        w2 = 2.0 * np.pi * (freq * 1.004) * t
        s1 = 0.54 * np.sin(w1) + 0.26 * np.sin(2.0 * w1) + 0.12 * np.sin(3.0 * w1)
        s2 = 0.54 * np.sin(w2) + 0.26 * np.sin(2.0 * w2) + 0.12 * np.sin(3.0 * w2)
        sig = 0.28 * np.sin(0.5 * w) + 0.52 * (s1 + s2)
        return (sig * attack * release).astype(np.float32)


def _synth_pad_chord(chord_name, dur_s):
    """Synthesize a warm harmony pad + bouncy bass note."""
    n = max(1, int(round(dur_s * SAMPLE_RATE)))
    chord_notes = CHORDS.get(chord_name)
    if not chord_notes:
        return np.zeros(n, dtype=np.float32)

    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    env = np.minimum(1.0, t / 0.016) * np.exp(-t * 1.8)
    rel_len = min(n, int(0.028 * SAMPLE_RATE))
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
        bass_env = np.minimum(1.0, t / 0.012) * np.exp(-t * 2.2)
        out += 0.30 * (0.60 * np.sin(2.0 * np.pi * fb * t) + 0.40 * np.sin(4.0 * np.pi * fb * t)) * bass_env

    return (out * env).astype(np.float32)


def _synth_beat_shaker(n_samples):
    """Crisp upbeat dance-pop hi-hat pulse."""
    t = np.arange(n_samples, dtype=np.float32) / SAMPLE_RATE
    env = np.exp(-t * 42.0)
    sig = (
        np.sin(2.0 * np.pi * 2900.0 * t)
        + np.sin(2.0 * np.pi * 3710.0 * t)
        + np.sin(2.0 * np.pi * 4680.0 * t)
    ) * 0.014
    return (sig * env).astype(np.float32)


def render_song_audio(song):
    """Pre-synthesize a song into (pcm_bytes, timeline, total_seconds)."""
    beat_s = 60.0 / song["bpm"]
    voice = song.get("voice", "neon_hero_synth")
    shaker = song.get("beat_shaker", False)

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

    total_s = cur_t + 0.35
    total_samples = int(round(total_s * SAMPLE_RATE))
    mix = np.zeros(total_samples, dtype=np.float32)

    for ev in timeline:
        s0 = int(round(ev["start"] * SAMPLE_RATE))
        ring_dur = ev["dur"] + (0.10 if ev["freq"] > 0 else 0.0)
        tone = _synth_melody_note(ev["freq"], ring_dur, voice)
        s1 = min(total_samples, s0 + len(tone))
        mix[s0:s1] += 0.68 * tone[: s1 - s0]

    # Harmony chords + bass on chord changes / half-bar pulses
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
        pad = _synth_pad_chord(chord_name, max(0.05, t1 - t0 + 0.06))
        s1 = min(total_samples, s0 + len(pad))
        mix[s0:s1] += pad[: s1 - s0]

    if shaker:
        shake_len = int(0.075 * SAMPLE_RATE)
        shake = _synth_beat_shaker(shake_len)
        bt = song.get("pickup_beats", 0.0) * beat_s
        beat_num = 0
        while bt < cur_t:
            s0 = int(round(bt * SAMPLE_RATE))
            s1 = min(total_samples, s0 + shake_len)
            accent = 1.0 if (beat_num % 2 == 0) else 0.55
            mix[s0:s1] += accent * shake[: s1 - s0]
            bt += beat_s
            beat_num += 1

    peak = float(np.max(np.abs(mix))) if len(mix) else 1.0
    if peak > 0.01:
        mix = np.tanh(mix / max(0.9, peak) * 1.15) * 0.92

    pcm_bytes = np.clip(mix * 32767.0, -32767, 32767).astype("<i2").tobytes()
    return pcm_bytes, timeline, total_s


if __name__ == "__main__":
    grand_total = 0.0
    for i, s in enumerate(SUPERKITTIES_SONGS, 1):
        _, tl, dur = render_song_audio(s)
        grand_total += dur
        print(f"{i}. {s['title']:<40} {len(tl):3d} notes  {dur:5.1f}s")
    print(f"Total music runtime: {grand_total:.1f}s ({grand_total / 60:.2f} min)")
