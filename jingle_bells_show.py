#!/usr/bin/env python3
"""Synchronized Jingle Bells light & music show on Raspberry Pi 5.

Drives BOTH:
  - WS2812B 277-LED window strip on GPIO17 (RP1 PIO SM 0, 12A current cap)
  - LM386N-1 + 8 ohm speaker on GPIO18 (RP1 PIO SM 1, hardware-timed tones)

Rule:
  - The chorus ("Jingle bells, jingle bells, jingle all the way!") always uses
    the same signature festive choreography.
  - Each non-chorus section chooses a different effect from a varied pool
    (persistent canvas repaint, whole-strip note snaps, dark ends-to-middle
    build, dark center-outward build, piano spotlight, candy march, sleigh
    comets, and twinkling zones).
  - Resolving back to the tonic ("way!", turnaround "sleigh!", and final C5)
    keeps the big signature sparkle / rise / grand finale payoffs!
"""

import argparse
import math
import random
import time

from first_led_red import (
    GPIO_PIN as LED_PIN,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)
from jingle_bells import GPIO_PIN as AUDIO_PIN, NOTES, PIOTonePlayer, volume_to_duty

# Christmas color palette (WS2812B-tuned gold/yellow so it stays warm, not green)
RED = (255, 0, 0)
GREEN = (0, 220, 0)
GOLD = (255, 130, 0)
ORANGE = (255, 42, 0)
SNOW = (220, 220, 255)
ICE = (0, 140, 255)
OFF = (0, 0, 0)

FESTIVE_COLORS = [RED, GREEN, GOLD, SNOW, ICE]

# Distinct color per musical pitch so pitch changes always snap to a new color
NOTE_COLORS = {
    "C5": GREEN,   # Tonic C5: Pine Green
    "D5": ICE,     # D5: Ice Blue
    "E5": RED,     # E5: Christmas Red
    "F5": GOLD,    # F5: Warm Gold
    "G5": SNOW,    # G5: Snow White
    "REST": OFF,
}

# Contrasting cycle for repeated same-pitch notes (e.g. "Jin-gle bells" E-E-E)
REPEAT_CYCLE = [RED, GREEN, GOLD, ICE, SNOW, ORANGE]

# Tiered non-chorus effect pools: start ultra-simple, build to full-strip spectacle!
TIER_1_SIMPLE = [
    "single_light",     # literally 1 single LED lit at a time per note!
    "single_pair",      # 2 mirrored single LEDs stepping inward per note
    "piano_spotlight",  # one clean lit block at a time on a dark strip
]

TIER_2_MEDIUM = [
    "dark_ends_to_mid",  # strip off, light sets of LEDs from both ends -> middle
    "dark_center_out",   # strip off, light sets of LEDs from center -> ends
    "paint_canvas",      # whole strip stays lit; repaint next slice per note
    "sleigh_comet",      # bright comet streaking across the strip on every note
]

TIER_3_COMPLEX = [
    "whole_strip_snap",  # change the entire 277-LED window strip color on every note
    "candy_march",       # full-strip candy stripes flipping color & direction per note
    "twinkle_zones",     # alternating twinkling Christmas zones flipping every note
    "ripple_burst",      # expanding glowing ripple rings bursting from new spots per note
    "checker_flip",      # alternating festive checker blocks inverting colors per note
]

# Maps each non-chorus sub-phrase to its complexity tier (1 -> 2 -> 3)
SECTION_TIERS = {
    "verse_1a1": 1,
    "verse_1a2": 1,
    "verse_1b": 2,
    "verse_2a1": 2,
    "verse_2a2": 3,
    "verse_2b": 3,
}

# Full Jingle Bells score:
# (note_name, beats, role, step_in_phrase, phrase_len)
#
# Roles:
#   chorus_lr / chorus_rl / chorus_5 / way_sparkle  -> consistent signature chorus
#   verse_*                                         -> non-chorus sub-phrases (each picks a different effect!)
#   sleigh_rise / grand_finale                      -> signature tonic/cadence resolutions
SHOW_SCORE = [
    # --- CHORUS 1: "Jin-gle bells, jin-gle bells, jin-gle all the way!" ---
    ("E5", 1.0, "chorus_lr", 0, 3), ("E5", 1.0, "chorus_lr", 1, 3), ("E5", 2.0, "chorus_lr", 2, 3),
    ("E5", 1.0, "chorus_rl", 0, 3), ("E5", 1.0, "chorus_rl", 1, 3), ("E5", 2.0, "chorus_rl", 2, 3),
    ("E5", 1.0, "chorus_5", 0, 5), ("G5", 1.0, "chorus_5", 1, 5),
    ("C5", 1.5, "chorus_5", 2, 5), ("D5", 0.5, "chorus_5", 3, 5),
    ("E5", 3.5, "way_sparkle", 4, 5), ("REST", 0.5, "rest", 0, 1),

    # --- NON-CHORUS 1A-1: "Oh what fun it" (4 notes -> pattern 1) ---
    ("F5", 1.0, "verse_1a1", 0, 4), ("F5", 1.0, "verse_1a1", 1, 4),
    ("F5", 1.5, "verse_1a1", 2, 4), ("F5", 0.5, "verse_1a1", 3, 4),
    # --- NON-CHORUS 1A-2: "is to ride in a" (5 notes -> pattern 2) ---
    ("F5", 1.0, "verse_1a2", 0, 5), ("E5", 1.0, "verse_1a2", 1, 5),
    ("E5", 1.0, "verse_1a2", 2, 5), ("E5", 0.5, "verse_1a2", 3, 5),
    ("E5", 0.5, "verse_1a2", 4, 5),

    # --- NON-CHORUS 1B: "one-horse o-pen sleigh!" (5 notes -> pattern 3 + sleigh_rise) ---
    ("E5", 1.0, "verse_1b", 0, 5), ("D5", 1.0, "verse_1b", 1, 5),
    ("D5", 1.0, "verse_1b", 2, 5), ("E5", 1.0, "verse_1b", 3, 5),
    ("D5", 2.0, "verse_1b", 4, 5),
    ("G5", 2.0, "sleigh_rise", 0, 1),

    # --- CHORUS 2 (same signature chorus effect!): "Jin-gle bells, jin-gle bells, jin-gle all the way!" ---
    ("E5", 1.0, "chorus_lr", 0, 3), ("E5", 1.0, "chorus_lr", 1, 3), ("E5", 2.0, "chorus_lr", 2, 3),
    ("E5", 1.0, "chorus_rl", 0, 3), ("E5", 1.0, "chorus_rl", 1, 3), ("E5", 2.0, "chorus_rl", 2, 3),
    ("E5", 1.0, "chorus_5", 0, 5), ("G5", 1.0, "chorus_5", 1, 5),
    ("C5", 1.5, "chorus_5", 2, 5), ("D5", 0.5, "chorus_5", 3, 5),
    ("E5", 3.5, "way_sparkle", 4, 5), ("REST", 0.5, "rest", 0, 1),

    # --- NON-CHORUS 2A-1: "Oh what fun it" (4 notes -> pattern 4) ---
    ("F5", 1.0, "verse_2a1", 0, 4), ("F5", 1.0, "verse_2a1", 1, 4),
    ("F5", 1.5, "verse_2a1", 2, 4), ("F5", 0.5, "verse_2a1", 3, 4),
    # --- NON-CHORUS 2A-2: "is to ride in a" (5 notes -> pattern 5) ---
    ("F5", 1.0, "verse_2a2", 0, 5), ("E5", 1.0, "verse_2a2", 1, 5),
    ("E5", 1.0, "verse_2a2", 2, 5), ("E5", 0.5, "verse_2a2", 3, 5),
    ("E5", 0.5, "verse_2a2", 4, 5),

    # --- NON-CHORUS 2B: "one-horse o-pen" (4 notes -> pattern 6) + Grand Finale on Tonic C5! ---
    ("G5", 1.0, "verse_2b", 0, 4), ("G5", 1.0, "verse_2b", 1, 4),
    ("F5", 1.0, "verse_2b", 2, 4), ("D5", 1.0, "verse_2b", 3, 4),
    ("C5", 4.0, "grand_finale", 0, 1),
]


def scale(rgb, factor):
    f = max(0.0, min(1.0, factor))
    return (int(rgb[0] * f), int(rgb[1] * f), int(rgb[2] * f))


class ShowRenderer:
    """Renders real-time Christmas light frames synced to every note change."""

    def __init__(self, num_leds, brightness=0.8):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random()
        self.sparkles = [self.rng.random() for _ in range(num_leds)]
        # Persistent 277-LED canvas for the signature chorus & paint_canvas effect
        self.canvas = [GREEN if (i // 10) % 2 == 0 else RED for i in range(num_leds)]
        self.active_indices = set()
        self.last_note_idx = -1
        self._tier_bags = {1: [], 2: [], 3: []}
        self._section_effects = {}

    def pick_section_effect(self, role):
        """Pick a non-chorus effect from the appropriate complexity tier (1 -> 2 -> 3)."""
        if role not in self._section_effects:
            if role == "verse_1a1":
                # Always kick off the first non-chorus phrase with the ultra-simple 1-LED pattern
                chosen = "single_light"
            else:
                tier = SECTION_TIERS.get(role, 2)
                pools = {
                    1: [e for e in TIER_1_SIMPLE if e != "single_light"],
                    2: TIER_2_MEDIUM,
                    3: TIER_3_COMPLEX,
                }
                bag = self._tier_bags[tier]
                if not bag:
                    bag[:] = list(pools[tier])
                    self.rng.shuffle(bag)
                chosen = bag.pop()
            self._section_effects[role] = chosen
            tier_num = SECTION_TIERS.get(role, 2)
            print(f"  [{role}] (tier {tier_num}) -> {chosen}", flush=True)
        return self._section_effects[role]

    def reset_pass(self):
        """Clear per-pass section assignments so repeats pick fresh non-chorus effects."""
        self._section_effects.clear()
        self.last_note_idx = -1

    def note_palette(self, note_idx, note_name):
        """Return (primary, accent) colors that change sharply on every note."""
        prev_note = SHOW_SCORE[note_idx - 1][0] if note_idx > 0 else None
        if note_name == "REST":
            return OFF, SNOW
        if note_name == prev_note:
            primary = REPEAT_CYCLE[note_idx % len(REPEAT_CYCLE)]
        else:
            primary = NOTE_COLORS.get(note_name, RED)
        accent = REPEAT_CYCLE[(note_idx + 2) % len(REPEAT_CYCLE)]
        if accent == primary:
            accent = REPEAT_CYCLE[(note_idx + 3) % len(REPEAT_CYCLE)]
        return primary, accent

    def segment_color(self, note_idx):
        note_name = SHOW_SCORE[note_idx][0]
        primary, _ = self.note_palette(note_idx, note_name)
        return primary

    def _apply_canvas_paint(self, note_idx, note_name, mode, phrase_step, phrase_len):
        """Repaint only the active slice of `self.canvas` when a new note starts."""
        n = self.num_leds
        primary, _ = self.note_palette(note_idx, note_name)
        active = set()

        if mode in ("chorus_lr", "chorus_rl", "chorus_5", "paint_canvas"):
            slot = phrase_step if mode != "chorus_rl" else (phrase_len - 1 - phrase_step)
            lo = (slot * n) // phrase_len
            hi = ((slot + 1) * n) // phrase_len
            for i in range(lo, hi):
                self.canvas[i] = primary
                active.add(i)
        elif mode == "whole_strip_snap":
            for i in range(n):
                self.canvas[i] = primary
            active = set(range(n))
        elif mode in ("way_sparkle", "sleigh_rise", "grand_finale"):
            active = set(range(n))

        self.active_indices = active

    def render_frame(
        self,
        strip,
        note_idx,
        note_name,
        role,
        phrase_step,
        phrase_len,
        progress,
        frame_num,
        is_gap=False,
    ):
        """Fill `strip` pixels for the current note, role, and progress (0..1)."""
        n = self.num_leds
        # Resolve non-chorus sections to their chosen effect
        mode = self.pick_section_effect(role) if role.startswith("verse_") else role

        if note_idx != self.last_note_idx:
            self.last_note_idx = note_idx
            self._apply_canvas_paint(note_idx, note_name, mode, phrase_step, phrase_len)

        # Keep canvas modes lush during gaps; give whole-strip/dark modes crisper pops
        gap_factor = 0.55 if mode in ("chorus_lr", "chorus_rl", "chorus_5", "paint_canvas") else 0.22
        b = self.brightness * (gap_factor if is_gap else 1.0)
        primary, accent = self.note_palette(note_idx, note_name)
        pixels = [OFF] * n
        phrase_start_idx = note_idx - phrase_step

        if mode == "rest":
            for i in range(n):
                if i % 10 == 0:
                    tw = 0.35 + 0.45 * math.sin(frame_num * 0.5 + i)
                    pixels[i] = scale(SNOW, tw * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.35 * b)

        # --- SIGNATURE CHORUS & PERSISTENT CANVAS REPAINT ---
        elif mode in ("chorus_lr", "chorus_rl", "chorus_5", "paint_canvas"):
            active_lvl = 1.0 - 0.20 * progress
            for i in range(n):
                if i in self.active_indices:
                    if (i + frame_num) % 12 == 0:
                        pixels[i] = scale(SNOW, 0.9 * b)
                    else:
                        pixels[i] = scale(self.canvas[i], active_lvl * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.48 * b)

        # --- NON-CHORUS EFFECT: WHOLE STRIP SNAP ON EVERY NOTE ---
        elif mode == "whole_strip_snap":
            attack = 1.0 - 0.30 * progress
            for i in range(n):
                wave = 0.72 + 0.28 * math.sin(i * 0.12 - frame_num * 0.6)
                c = accent if ((i + frame_num) % 18 == 0) else primary
                pixels[i] = scale(c, attack * wave * b)

        # --- NON-CHORUS EFFECT: DARK STRIP, LIGHTING FROM BOTH ENDS -> MIDDLE ---
        elif mode == "dark_ends_to_mid":
            half = max(1, n // 2)
            for s in range(phrase_step + 1):
                r_lo = (s * half) // phrase_len
                r_hi = ((s + 1) * half) // phrase_len
                seg_color = self.segment_color(phrase_start_idx + s)
                lvl = (1.0 - 0.18 * progress) if (s == phrase_step) else 0.45
                rgb = scale(seg_color, lvl * b)
                for d in range(r_lo, r_hi):
                    if d < n:
                        pixels[d] = rgb
                    if n - 1 - d >= 0:
                        pixels[n - 1 - d] = rgb

        # --- NON-CHORUS EFFECT: DARK STRIP, LIGHTING FROM CENTER -> ENDS ---
        elif mode == "dark_center_out":
            center = n // 2
            half = max(1, n // 2)
            for s in range(phrase_step + 1):
                r_lo = (s * half) // phrase_len
                r_hi = ((s + 1) * half) // phrase_len
                seg_color = self.segment_color(phrase_start_idx + s)
                lvl = (1.0 - 0.18 * progress) if (s == phrase_step) else 0.45
                rgb = scale(seg_color, lvl * b)
                for d in range(r_lo, r_hi):
                    if center + d < n:
                        pixels[center + d] = rgb
                    if center - 1 - d >= 0:
                        pixels[center - 1 - d] = rgb

        # --- TIER 1 (SIMPLE): LITERALLY ONE SINGLE LED AT A TIME ---
        elif mode == "single_light":
            if not is_gap:
                pos = ((phrase_step * 2 + 1) * n) // (phrase_len * 2)
                pixels[pos] = scale(primary, self.brightness)

        # --- TIER 1 (SIMPLE): TWO MIRRORED SINGLE LEDS STEPPING INWARD ---
        elif mode == "single_pair":
            if not is_gap:
                half = max(1, n // 2)
                offset = ((phrase_step * 2 + 1) * half) // (phrase_len * 2)
                rgb = scale(primary, self.brightness)
                if 0 <= offset < n:
                    pixels[offset] = rgb
                if 0 <= n - 1 - offset < n:
                    pixels[n - 1 - offset] = rgb

        # --- TIER 1 (SIMPLE): PIANO SPOTLIGHT ---
        elif mode == "piano_spotlight":
            lo = (phrase_step * n) // phrase_len
            hi = ((phrase_step + 1) * n) // phrase_len
            lvl = 1.0 - 0.22 * progress
            for i in range(lo, hi):
                pixels[i] = scale(primary, lvl * b)

        # --- NON-CHORUS EFFECT: CANDY MARCH ---
        elif mode == "candy_march":
            direction = 1 if (note_idx % 2 == 0) else -1
            shift = direction * (frame_num * 2 + note_idx * 7)
            pulse = 1.0 - 0.25 * progress
            for i in range(n):
                band = ((i + shift) // 10) % 3
                c = primary if band == 0 else (accent if band == 1 else SNOW)
                pixels[i] = scale(c, pulse * (0.85 if band != 2 else 0.45) * b)

        # --- NON-CHORUS EFFECT: SLEIGH COMET ---
        elif mode == "sleigh_comet":
            head = int(progress * (n - 1))
            if note_idx % 2 == 1:
                head = n - 1 - head
            for i in range(n):
                dist = abs(i - head)
                if dist < 48:
                    falloff = (1.0 - dist / 48.0) ** 1.4
                    pixels[i] = scale(primary, falloff * b)
                elif i % 14 == 0:
                    pixels[i] = scale(accent, 0.28 * b)

        # --- NON-CHORUS EFFECT: TWINKLE ZONES ---
        elif mode == "twinkle_zones":
            zones = 8
            z_len = max(1, n // zones)
            attack = 1.0 - 0.30 * progress
            for i in range(n):
                z = i // z_len
                tw = 0.5 + 0.5 * math.sin(frame_num * 0.7 + self.sparkles[i] * 25.0)
                if (z + note_idx) % 2 == 0:
                    pixels[i] = scale(primary, attack * b)
                else:
                    c = SNOW if (i % 7 == 0) else accent
                    pixels[i] = scale(c, tw * 0.45 * b)

        # --- NON-CHORUS EFFECT: RIPPLE BURST ---
        elif mode == "ripple_burst":
            # Expanding glowing ripple ring bursting from a new center on every note
            center = ((phrase_step * 2 + 1) * n) // (phrase_len * 2)
            radius = int(progress * (n // 3))
            for i in range(n):
                dist = abs(i - center)
                ring_d = abs(dist - radius)
                if ring_d < 16:
                    f = (1.0 - ring_d / 16.0) ** 1.3
                    pixels[i] = scale(primary, f * b)
                elif dist < radius:
                    pixels[i] = scale(accent, 0.25 * (1.0 - progress * 0.5) * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.18 * b)

        # --- NON-CHORUS EFFECT: CHECKER FLIP ---
        elif mode == "checker_flip":
            # 4-sided window checker flip: alternates Top+Bottom vs Left+Right every note!
            attack = 1.0 - 0.25 * progress
            for i in range(n):
                parity = (self.geom.side_of[i] + note_idx) % 2
                c = primary if parity == 0 else accent
                lvl = attack if parity == 0 else 0.35
                pixels[i] = scale(c, lvl * b)

        # --- SIGNATURE TONIC / CADENCE RESOLUTIONS ---
        elif mode == "way_sparkle":
            # Chorus "way!" — all 5 painted chorus blocks burst into sleigh-bell sparkles!
            wave = 0.65 + 0.35 * math.sin(progress * math.pi)
            for i in range(n):
                twinkle = 0.45 + 0.55 * math.sin(frame_num * 0.8 + self.sparkles[i] * 25.0)
                c = SNOW if ((i + frame_num) % 9 == 0) else self.canvas[i]
                pixels[i] = scale(c, twinkle * wave * b)

        elif mode == "sleigh_rise":
            # Turnaround "sleigh!" (G5) — rising wave climbing symmetrically from Bottom -> UP Left & Right -> Top!
            rise_y = -1.0 + 2.0 * (0.25 + 0.75 * progress)
            for i in range(n):
                y = self.geom.y[i]
                if y <= rise_y:
                    shimmer = 0.65 + 0.35 * math.sin((y + 1.0) * 14.0 - frame_num * 0.8)
                    c = accent if (i % 6 == 0) else primary
                    pixels[i] = scale(c, shimmer * b)
                    self.canvas[i] = primary
                else:
                    pixels[i] = scale(self.canvas[i], 0.42 * b)

        elif mode == "grand_finale":
            # Final Tonic C5 — shimmering Christmas fireworks + gentle fade out!
            fade_out = 1.0 if progress < 0.75 else max(0.0, (1.0 - progress) / 0.25)
            for i in range(n):
                tw = 0.5 + 0.5 * math.sin(frame_num * 0.9 + self.sparkles[i] * 40.0)
                c = FESTIVE_COLORS[(i // 2 + frame_num // 3) % len(FESTIVE_COLORS)]
                if (i + frame_num * 3) % 19 == 0:
                    c = SNOW
                    tw = 1.0
                pixels[i] = scale(c, tw * fade_out * b)

        for idx, (r, g, b_ch) in enumerate(pixels):
            strip.set_pixel(idx, r, g, b_ch)
        strip.show()


def main():
    parser = argparse.ArgumentParser(
        description="Synchronized Jingle Bells light & music show on Raspberry Pi 5."
    )
    parser.add_argument(
        "--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})"
    )
    parser.add_argument(
        "--audio-pin", type=int, default=AUDIO_PIN, help=f"LM386 audio GPIO pin (default: {AUDIO_PIN})"
    )
    parser.add_argument(
        "--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs (default: {NUM_LEDS})"
    )
    parser.add_argument(
        "--volume",
        type=float,
        default=25.0,
        help="Audio volume from 1 (quietest) to 100 (loudest), default: 25",
    )
    parser.add_argument(
        "--duty",
        type=float,
        default=None,
        help="Optional explicit audio PWM duty cycle 0.15-50%% (overrides --volume)",
    )
    parser.add_argument(
        "--tempo", type=float, default=140.0, help="Tempo in BPM (default: 140)"
    )
    parser.add_argument(
        "--brightness", type=int, default=80, help="LED brightness 10-100%% (default: 80)"
    )
    parser.add_argument(
        "--repeat", type=int, default=1, help="Number of times to play (0 = loop until Ctrl+C)"
    )
    args = parser.parse_args()

    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if args.duty is not None and not (0.15 <= args.duty <= 50.0):
        parser.error("--duty must be between 0.15 and 50.0")
    if not (10 <= args.brightness <= 100):
        parser.error("--brightness must be between 10 and 100")

    duty = args.duty if args.duty is not None else volume_to_duty(args.volume)
    beat_s = 60.0 / args.tempo
    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    player = PIOTonePlayer(pin=args.audio_pin, duty_cycle=duty)
    renderer = ShowRenderer(args.num_leds, brightness=args.brightness / 100.0)

    try:
        strip.clear()
        strip.show()
        print(
            f"Starting Jingle Bells Light Show! "
            f"(LEDs: GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}%, "
            f"Audio: GPIO{args.audio_pin} @ {args.tempo:.0f} BPM, "
            f"volume {args.volume:.0f}, duty {player.actual_duty:.2f}%)",
            flush=True,
        )

        played = 0
        frame_num = 0
        while args.repeat == 0 or played < args.repeat:
            renderer.reset_pass()
            for note_idx, (note_name, beats, role, phrase_step, phrase_len) in enumerate(
                SHOW_SCORE
            ):
                freq = NOTES[note_name]
                duration_s = beats * beat_s
                gap_s = 0.0 if freq <= 0.0 else min(0.075, duration_s * 0.16)
                sound_s = max(0.01, duration_s - gap_s)

                note_start = time.monotonic()
                sound_end = note_start + sound_s
                note_end = note_start + duration_s

                # Start audio tone in hardware PIO
                player.set_frequency(freq)

                # Animate LEDs continuously in sync while the note plays
                while True:
                    now = time.monotonic()
                    if now >= sound_end:
                        break
                    progress = min(1.0, (now - note_start) / sound_s)
                    renderer.render_frame(
                        strip,
                        note_idx,
                        note_name,
                        role,
                        phrase_step,
                        phrase_len,
                        progress,
                        frame_num,
                        is_gap=False,
                    )
                    frame_num += 1
                    remaining = sound_end - time.monotonic()
                    if remaining > 0.015:
                        time.sleep(0.012)
                    elif remaining > 0:
                        time.sleep(remaining)
                        break

                # Silence audio for the crisp articulation gap
                player.silence()
                if gap_s > 0:
                    renderer.render_frame(
                        strip,
                        note_idx,
                        note_name,
                        role,
                        phrase_step,
                        phrase_len,
                        1.0,
                        frame_num,
                        is_gap=True,
                    )
                    frame_num += 1
                    remaining = note_end - time.monotonic()
                    if remaining > 0:
                        time.sleep(remaining)

            played += 1
            if args.repeat == 0 or played < args.repeat:
                strip.clear()
                strip.show()
                time.sleep(beat_s * 2.0)

        strip.clear()
        strip.show()
        print("Show complete!", flush=True)
    except KeyboardInterrupt:
        print("\nShow stopped.", flush=True)
    finally:
        player.silence()
        player.close()
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
