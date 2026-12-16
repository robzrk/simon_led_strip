#!/usr/bin/env python3
"""5-Minute Christmas Light & Music Spectacular on Raspberry Pi 5!

Drives BOTH simultaneously via RP1 PIO (/dev/pio0):
  - 277-LED WS2812B window strip on GPIO17 (PIO SM 0, automatic 12A current cap)
  - Hardware-DMA 2 MHz 1-bit Sigma-Delta PDM Polyphonic Audio DAC on GPIO18
    (PIO SM 1 via `./pio_pdm_audio`) -> 100k + 10nF RC filter -> LM386N-1 -> speaker

Features:
  - 8 kid-favorite Christmas classics (~5 minutes total):
      1. Jingle Bells
      2. Rudolph the Red-Nosed Reindeer
      3. Frosty the Snowman
      4. Deck the Halls
      5. Up on the Housetop
      6. Santa Claus Is Comin' to Town
      7. Silent Night
      8. We Wish You a Merry Christmas (Grand Finale!)
  - Polyphonic glockenspiel / celesta / festive organ chimes + harmony chords
    + bassline + subtle sleigh-bell shimmer
  - 16 crowd-favorite WLED / FastLED-inspired LED effects synced in real time
    to every note, beat, and musical phrase.
"""

import argparse
import bisect
import math
import os
import random
import shutil
import signal
import subprocess
import threading
import time

from christmas_songs import SAMPLE_RATE, SPECTACULAR_SONGS, render_song_audio
from first_led_red import (
    GPIO_PIN as LED_PIN,
    HAS_RP1_PIO,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)

AUDIO_PIN = 18 if HAS_RP1_PIO else 21  # Pi 5: GPIO18 (pin 12); Pi Zero 2 W: GPIO21 (pin 40)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PDM_BIN = os.path.join(SCRIPT_DIR, "pio_pdm_audio")
GPIO_PDM_BIN = os.path.join(SCRIPT_DIR, "gpio_pdm_audio")

# WS2812B-tuned festive colors (warm gold & orange so they never look greenish)
RED = (255, 0, 0)
CRIMSON = (230, 0, 32)
GREEN = (0, 220, 0)
EMERALD = (0, 200, 55)
GOLD = (255, 130, 0)
AMBER = (255, 85, 0)
ORANGE = (255, 42, 0)
WARM_WHITE = (255, 140, 45)  # Classic incandescent C9 / fairy-light warm white
CANDLE = (255, 105, 18)      # Rich warm candlelight amber
SNOW = (210, 225, 255)
ICE = (0, 145, 255)
DEEP_BLUE = (0, 35, 220)
MIDNIGHT = (6, 12, 75)
CYAN = (0, 230, 210)
PURPLE = (150, 0, 255)
MAGENTA = (240, 0, 140)
OFF = (0, 0, 0)

C9_PALETTE = [RED, GREEN, GOLD, ICE, ORANGE]
FINALE_PALETTE = [RED, GOLD, EMERALD, SNOW, ICE, MAGENTA, PURPLE]

NOTE_COLORS = {
    "C": EMERALD,
    "D": ICE,
    "E": RED,
    "F": GOLD,
    "G": SNOW,
    "A": ORANGE,
    "B": CYAN,
}

REPEAT_CYCLE = [RED, EMERALD, GOLD, ICE, MAGENTA, SNOW, ORANGE]


def scale(rgb, factor):
    f = max(0.0, min(1.0, factor))
    return (int(rgb[0] * f), int(rgb[1] * f), int(rgb[2] * f))


def add_rgb(c1, c2):
    return (
        min(255, c1[0] + c2[0]),
        min(255, c1[1] + c2[1]),
        min(255, c1[2] + c2[2]),
    )


def lerp(c1, c2, t):
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def volume_to_pdm_gain(volume):
    """Map 1..100 volume slider logarithmically to 0.04..0.62 2nd-order PDM gain."""
    v = max(1.0, min(100.0, float(volume)))
    return 0.04 * ((0.62 / 0.04) ** ((v - 1.0) / 99.0))


class SpectacularRenderer:
    """Expert-choreographed 277-LED 4-sided window Christmas spectacular engine.

    Features:
      - Song-specific theatrical arcs (intimate cathedral candle, Rudolph
        spotlight, Broadway curtain-raise, full-throttle grand finale)
      - Pitch-reactive spatial choreography (melodies physically dance up and
        down the strip)
      - Persistent phosphor afterglow trails & expanding beat shockwaves
      - Multi-stage physics fireworks with air drag and glittering ember tails
    """

    def __init__(self, num_leds, brightness=0.85):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random(1225)
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(num_leds)]
        self.rates = [self.rng.uniform(0.6, 1.8) for _ in range(num_leds)]
        self.canvas = [GREEN if (i // 10) % 2 == 0 else RED for i in range(num_leds)]
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.active_indices = set()
        self.last_note_idx = -1
        self.ripples = []
        self.bursts = []
        self.song_arc = "broadway_curtain"
        self.reveal_style = "broadway_curtain"
        self.star_rank = list(range(num_leds))
        self.snowflakes = []
        self._reset_fireworks()
        self._reset_snowflakes()

    def _reset_fireworks(self):
        n = self.num_leds
        self.bursts = [
            self._make_burst(age=self.rng.uniform(0.0, 0.95))
            for _ in range(6)
        ]

    def _make_burst(self, center=None, color=None, age=0.0):
        n = self.num_leds
        return {
            "center": self.rng.randrange(n) if center is None else center,
            "age": age,
            "color": self.rng.choice(FINALE_PALETTE) if color is None else color,
            "accent": self.rng.choice([SNOW, GOLD, WARM_WHITE]),
            "spread": self.rng.uniform(26.0, min(72.0, max(28.0, n / 3.8))),
            "sparks": [
                (self.rng.uniform(-1.0, 1.0), self.rng.uniform(0.55, 1.15))
                for _ in range(22)
            ],
        }

    def _reset_snowflakes(self):
        n = self.num_leds
        self.snowflakes = [
            {
                "pos": self.rng.uniform(0.0, n),
                "speed": self.rng.uniform(9.0, 34.0),
                "bright": self.rng.uniform(0.45, 1.0),
                "layer": self.rng.choice((0, 1)),
            }
            for _ in range(44)
        ]

    def _pitch_norm(self, freq):
        """Map musical frequency (~C4 261Hz .. C6 1046Hz) to 0.0..1.0."""
        if freq <= 1.0:
            return 0.5
        # Log-pitch mapping (2 octaves C4..C6)
        val = (math.log2(freq) - math.log2(246.94)) / 2.15
        return max(0.05, min(0.95, val))

    def _spawn_ripple(self, center, color, speed=145.0, width=16.0, intensity=0.9):
        self.ripples.append({
            "center": float(center),
            "radius": 0.0,
            "speed": speed,
            "width": width,
            "color": color,
            "life": 1.0,
            "decay": 1.65,
            "intensity": intensity,
        })
        if len(self.ripples) > 10:
            self.ripples.pop(0)

    def reset_for_song(self, palette_name, song_num=1):
        self.last_note_idx = -1
        self.active_indices = set()
        self.ripples = []
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self._reset_fireworks()
        self._reset_snowflakes()

        # Assign a distinct theatrical arc tailored to each song's character!
        arc_by_palette = {
            "candlelight": "cathedral_candle",
            "rudolph": "spotlight_story",
            "winter": "whisper_to_bloom",
            "finale": "grand_finale",
        }
        if palette_name in arc_by_palette:
            self.song_arc = arc_by_palette[palette_name]
        elif song_num == 1:
            self.song_arc = "whisper_to_bloom"
        else:
            self.song_arc = "broadway_curtain"
        self.reveal_style = self.song_arc

        # Deterministic shuffled star order for organic awakening
        order = list(range(self.num_leds))
        self.rng.shuffle(order)
        self.star_rank = [0] * self.num_leds
        for rank, idx in enumerate(order):
            self.star_rank[idx] = rank

        if palette_name == "winter":
            self.canvas = [ICE if (i // 10) % 2 == 0 else SNOW for i in range(self.num_leds)]
        elif palette_name == "candlelight":
            self.canvas = [WARM_WHITE for _ in range(self.num_leds)]
        elif palette_name == "finale":
            self.canvas = [FINALE_PALETTE[(i // 6) % len(FINALE_PALETTE)] for i in range(self.num_leds)]
        else:
            self.canvas = [EMERALD if (i // 10) % 2 == 0 else RED for i in range(self.num_leds)]

    def _note_color(self, note_idx, note_name, timeline):
        if note_name == "REST":
            return OFF, SNOW
        prev_note = timeline[note_idx - 1]["note"] if note_idx > 0 else None
        if note_name == prev_note:
            primary = REPEAT_CYCLE[note_idx % len(REPEAT_CYCLE)]
        else:
            primary = NOTE_COLORS.get(note_name[0], RED)
        accent = REPEAT_CYCLE[(note_idx + 2) % len(REPEAT_CYCLE)]
        if accent == primary:
            accent = REPEAT_CYCLE[(note_idx + 3) % len(REPEAT_CYCLE)]
        return primary, accent

    def _phrase_info(self, note_idx, timeline):
        eff = timeline[note_idx]["effect"]
        start = note_idx
        while start > 0 and timeline[start - 1]["effect"] == eff:
            start -= 1
        end = note_idx
        while end + 1 < len(timeline) and timeline[end + 1]["effect"] == eff:
            end += 1
        return note_idx - start, (end - start + 1), start

    def _on_new_note(self, note_idx, ev, timeline):
        n = self.num_leds
        eff = ev["effect"]
        primary, accent = self._note_color(note_idx, ev["note"], timeline)
        step_in, phrase_len, _ = self._phrase_info(note_idx, timeline)
        pitch_pos = int(self._pitch_norm(ev["freq"]) * (n - 1))
        active = set()

        if eff in ("chorus_lr", "chorus_rl", "chorus_5"):
            slot = step_in if eff != "chorus_rl" else (phrase_len - 1 - step_in)
            lo = (slot * n) // phrase_len
            hi = ((slot + 1) * n) // phrase_len
            for i in range(lo, hi):
                self.canvas[i] = primary
                active.add(i)
            mid = (lo + hi) // 2
            self._spawn_ripple(mid, SNOW, speed=170.0, width=12.0, intensity=0.85)
        elif eff == "whole_strip_snap":
            for i in range(n):
                self.canvas[i] = primary
            active = set(range(n))
            self._spawn_ripple(n // 2, SNOW, speed=230.0, width=18.0, intensity=1.0)
            self._spawn_ripple(pitch_pos, GOLD, speed=150.0, width=12.0, intensity=0.75)
        elif eff in ("fireworks_starburst", "tonic_finale", "grand_finale"):
            self.bursts[note_idx % len(self.bursts)] = self._make_burst(
                center=pitch_pos if (note_idx % 2 == 0) else self.rng.randrange(n),
                color=primary,
                age=0.0,
            )
            self._spawn_ripple(pitch_pos, accent, speed=165.0, width=14.0, intensity=0.80)
        elif eff == "snowfall" and ev["freq"] > 0:
            self._spawn_ripple(pitch_pos, CYAN, speed=95.0, width=14.0, intensity=0.65)
        elif eff == "fa_la_la_cascade":
            self._spawn_ripple(pitch_pos, GOLD, speed=130.0, width=10.0, intensity=0.70)
        elif eff == "single_spark" and ev["freq"] > 0:
            self._spawn_ripple(pitch_pos, primary, speed=110.0, width=10.0, intensity=0.85)
        elif eff == "rudolph_nose" and ev["beats"] >= 2.0:
            self._spawn_ripple(n // 2, RED, speed=120.0, width=20.0, intensity=0.65)
        elif eff in ("way_sparkle", "sleigh_rise"):
            self._spawn_ripple(n // 2, GOLD, speed=190.0, width=22.0, intensity=0.85)

        self.active_indices = active

    def render_interlude(self, strip, elapsed, duration):
        """Magical harp-glissando warm champagne fairy curtain between songs."""
        n = self.num_leds
        u = min(1.0, elapsed / max(0.01, duration))
        env = math.sin(math.pi * u)
        sweep = u * (n - 1)
        b = self.brightness * 0.72 * env
        for i in range(n):
            tw = 0.20 + 0.80 * (0.5 + 0.5 * math.sin(elapsed * 3.8 * self.rates[i] + self.phases[i])) ** 1.8
            glint = max(0.0, 1.0 - abs(i - sweep) / 28.0) ** 2.0
            c = lerp(WARM_WHITE, SNOW, glint * 0.7)
            r, g, bl = scale(c, min(1.0, tw * 0.65 + glint * 0.95) * b)
            strip.set_pixel(i, r, g, bl)
        strip.show()

    def _apply_theatrical_arc(self, pixels, song_progress, note_idx, primary, b, elapsed):
        """Shape each song's dramatic opening & closing arc instead of a single formula."""
        n = self.num_leds
        arc = self.song_arc

        # 1. Grand Finale: full 277-LED window glory from note 1!
        if arc == "grand_finale":
            return pixels

        # 2. Broadway Curtain-Raise: brisk, punchy symmetric reveal in the first 7%
        if arc == "broadway_curtain":
            if song_progress >= 0.08:
                return pixels
            t = song_progress / 0.08
            half = max(4, int((0.08 + 0.92 * (t ** 1.3)) * (n // 2)))
            center = n // 2
            out = [OFF] * n
            lo = max(0, center - half)
            hi = min(n, center + half + 1)
            for i in range(lo, hi):
                out[i] = pixels[i]
            # Bright golden curtain-edge tassels
            if 0 <= lo < n:
                out[lo] = scale(GOLD, b)
            if 0 <= hi - 1 < n:
                out[hi - 1] = scale(GOLD, b)
            return out

        # 3. Cathedral Candle (Silent Night): single flame -> cathedral -> starlight -> single ember
        if arc == "cathedral_candle":
            center = n // 2
            if song_progress < 0.24:
                t = song_progress / 0.24
                half_span = max(3, int((t ** 1.6) * (n // 2)))
                out = [OFF] * n
                for i in range(max(0, center - half_span), min(n, center + half_span + 1)):
                    edge_fade = min(1.0, (half_span - abs(i - center) + 3) / 10.0)
                    out[i] = scale(pixels[i], max(0.0, edge_fade))
                return out
            if song_progress > 0.86:
                # Reverent closing: gently contract back to one warm glowing candle at center
                t = (song_progress - 0.86) / 0.14
                keep_span = max(2, int(((1.0 - t) ** 1.4) * (n // 2)))
                out = [OFF] * n
                for i in range(max(0, center - keep_span), min(n, center + keep_span + 1)):
                    edge_fade = min(1.0, (keep_span - abs(i - center) + 2) / 12.0)
                    out[i] = scale(pixels[i], max(0.0, edge_fade) * (1.0 - 0.35 * t))
                return out
            return pixels

        # 4. Rudolph Spotlight: lone glowing nose in a starry night, blooming by 16%
        if arc == "spotlight_story":
            if song_progress >= 0.16:
                return pixels
            t = song_progress / 0.16
            allowed = max(14, int((0.06 + 0.94 * (t ** 1.5)) * n))
            out = [OFF] * n
            for i in range(n):
                # Always keep Rudolph's bright red nose pixels visible!
                if pixels[i][0] > 140 and pixels[i][1] < 40:
                    out[i] = pixels[i]
                elif self.star_rank[i] < allowed:
                    out[i] = pixels[i]
            return out

        # 5. Whisper-to-Bloom (Jingle Bells, Frosty): poetic starry awakening by 22%
        if song_progress >= 0.22:
            return pixels
        out = [OFF] * n
        if song_progress < 0.045:
            # 3..7 twinkling jewel notes dancing in the dark
            count = 3 + min(4, note_idx)
            for k in range(count):
                pos = (note_idx * 43 + k * 71 + n // 2) % n
                c = pixels[pos] if any(pixels[pos]) else scale(primary, b)
                out[pos] = c
                if pos > 0:
                    out[pos - 1] = scale(c, 0.35)
                if pos + 1 < n:
                    out[pos + 1] = scale(c, 0.35)
            return out
        t = (song_progress - 0.045) / 0.175
        allowed = max(8, int((0.03 + 0.97 * (t ** 1.8)) * n))
        for i in range(n):
            if self.star_rank[i] < allowed:
                out[i] = pixels[i]
        return out

    def render_song_frame(self, strip, ev, timeline, elapsed, dt, total_s=30.0):
        """Render one 277-LED window frame synchronized to `ev` at `elapsed` seconds."""
        n = self.num_leds
        note_idx = ev["idx"]
        eff = ev["effect"]
        progress = max(0.0, min(1.0, (elapsed - ev["start"]) / max(0.01, ev["dur"])))
        song_progress = max(0.0, min(1.0, elapsed / max(1.0, total_s)))
        attack = math.exp(-progress * 4.8)  # Crisp musical strike envelope

        if note_idx != self.last_note_idx:
            self.last_note_idx = note_idx
            self._on_new_note(note_idx, ev, timeline)

        primary, accent = self._note_color(note_idx, ev["note"], timeline)
        step_in, phrase_len, phrase_start = self._phrase_info(note_idx, timeline)
        pitch_pos = int(self._pitch_norm(ev["freq"]) * (n - 1))
        b = self.brightness
        pixels = [OFF] * n
        trail_decay = 0.72  # Default phosphor smoothness

        if eff == "rest":
            trail_decay = 0.86
            for i in range(n):
                if i % 8 == 0:
                    tw = 0.25 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 5.2 + self.phases[i]))
                    pixels[i] = scale(WARM_WHITE, tw * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.18 * b)

        elif eff == "single_spark":
            trail_decay = 0.84
            # Pitch-mapped jewel fountain + symmetric fairy echoes
            mirror = n - 1 - pitch_pos
            for center_p, col, rad in ((pitch_pos, primary, 14), (mirror, accent, 8)):
                for d in range(-rad, rad + 1):
                    idx = center_p + d
                    if 0 <= idx < n:
                        f = (1.0 - abs(d) / (rad + 1)) ** 1.8 * (0.55 + 0.45 * attack)
                        c = lerp(col, SNOW, max(0.0, 1.0 - abs(d) / 3.0) * attack)
                        pixels[idx] = add_rgb(pixels[idx], scale(c, f * b))

        elif eff == "fairytwinkle_warm":
            trail_decay = 0.82
            pulse = 0.82 + 0.18 * attack
            for i in range(n):
                breathe = 0.65 + 0.35 * math.sin(i * 0.04 - elapsed * 1.4)
                tw = 0.18 + 0.82 * (0.5 + 0.5 * math.sin(elapsed * 2.9 * self.rates[i] + self.phases[i])) ** 1.8
                c = lerp(CANDLE, WARM_WHITE, tw)
                if tw > 0.94:
                    c = lerp(c, SNOW, 0.55)
                pixels[i] = scale(c, tw * breathe * pulse * b)

        elif eff == "twinklefox_c9":
            trail_decay = 0.74
            beat_pop = 0.78 + 0.22 * attack
            for i in range(n):
                bulb = C9_PALETTE[(i // 4) % len(C9_PALETTE)]
                tw = (0.5 + 0.5 * math.sin(elapsed * 3.6 * self.rates[i] + self.phases[i])) ** 2.0
                if tw < 0.16:
                    pixels[i] = scale(WARM_WHITE, 0.10 * b)
                else:
                    c = lerp(bulb, SNOW, max(0.0, tw - 0.82) * 3.0 * attack)
                    pixels[i] = scale(c, tw * beat_pop * b)

        elif eff == "candy_cane_chase":
            trail_decay = 0.55
            direction = 1 if (step_in % 2 == 0) else -1
            phase_shift = elapsed * 30.0 * direction + note_idx * 4.0
            stripe_w = 10.0
            hit = 0.80 + 0.20 * attack
            for i in range(n):
                # Smooth anti-aliased peppermint stripes + subtle emerald glint thread
                wave = math.sin(((i + phase_shift) / stripe_w) * math.pi)
                if wave > 0.15:
                    pixels[i] = scale(RED, (0.55 + 0.45 * wave) * hit * b)
                elif wave < -0.15:
                    pixels[i] = scale(SNOW, (0.45 + 0.40 * (-wave)) * hit * b)
                else:
                    pixels[i] = scale(EMERALD, 0.35 * hit * b)

        elif eff == "rudolph_nose":
            trail_decay = 0.84
            # Smooth gliding Rudolph beacon with stardust wake + midnight starry sky
            cycle = (elapsed * 0.26) % 2.0
            u = cycle if cycle <= 1.0 else (2.0 - cycle)
            # Ease-in-out glide so Rudolph accelerates gracefully across the sky
            eased = 0.5 - 0.5 * math.cos(u * math.pi)
            nose = int(eased * (n - 1))
            beat_glow = 0.78 + 0.22 * attack
            for i in range(n):
                dist = abs(i - nose)
                if dist < 18:
                    f = (1.0 - dist / 18.0) ** 1.35
                    core = lerp(RED, WARM_WHITE, max(0.0, 1.0 - dist / 3.5) * attack * 0.65)
                    pixels[i] = scale(core, f * beat_glow * b)
                elif i % 10 == 0:
                    tw = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(elapsed * 4.8 + self.phases[i])) ** 2.0
                    c = GOLD if (i % 20 == 0) else SNOW
                    pixels[i] = scale(c, tw * 0.58 * b)
                else:
                    pixels[i] = scale(MIDNIGHT, 0.35 * b)

        elif eff == "snowfall":
            trail_decay = 0.78
            # Advance parallax snowflakes
            for flake in self.snowflakes:
                flake["pos"] = (flake["pos"] + flake["speed"] * dt) % n
            for i in range(n):
                drift = 0.14 + 0.24 * (0.5 + 0.5 * math.sin(i * 0.065 - elapsed * 1.9))
                pixels[i] = scale(lerp(DEEP_BLUE, ICE, drift * 2.2), drift * b)
            for flake in self.snowflakes:
                p = int(flake["pos"])
                c = SNOW if flake["layer"] == 1 else CYAN
                pixels[p] = add_rgb(pixels[p], scale(c, flake["bright"] * b))
                if p > 0:
                    pixels[p - 1] = add_rgb(pixels[p - 1], scale(ICE, flake["bright"] * 0.45 * b))

        elif eff == "pacifica_ice":
            trail_decay = 0.80
            for i in range(n):
                x = i / max(1, n)
                w1 = 0.5 + 0.5 * math.sin(x * 11.0 - elapsed * 2.3)
                w2 = 0.5 + 0.5 * math.sin(x * 19.0 + elapsed * 1.8 + 1.2)
                w3 = 0.5 + 0.5 * math.sin(x * 31.0 - elapsed * 3.4 + 2.5)
                mix = 0.45 * w1 + 0.35 * w2 + 0.20 * w3
                if mix > 0.76:
                    c = lerp(CYAN, SNOW, (mix - 0.76) / 0.24)
                else:
                    c = lerp(DEEP_BLUE, CYAN, mix / 0.76)
                # Pitch-reactive diamond crest
                pitch_boost = max(0.0, 1.0 - abs(i - pitch_pos) / 22.0) * attack * 0.55
                c = lerp(c, SNOW, pitch_boost)
                pixels[i] = scale(c, min(1.0, 0.32 + 0.68 * mix + pitch_boost) * b)

        elif eff == "juggle_balls":
            trail_decay = 0.84
            # 7 luminous acrobatic comets weaving in harmonic Lissajous paths
            positions = []
            for k in range(7):
                freq = 0.32 + k * 0.085
                pos = int((0.5 + 0.48 * math.sin(elapsed * freq * 2.0 * math.pi + k * 0.9)) * (n - 1))
                positions.append(pos)
                c = FINALE_PALETTE[k % len(FINALE_PALETTE)]
                for d in range(-8, 9):
                    idx = pos + d
                    if 0 <= idx < n:
                        f = (1.0 - abs(d) / 9.0) ** 1.5 * b
                        pixels[idx] = add_rgb(pixels[idx], scale(c, f))
            # White-gold collision flash whenever two comets cross!
            for a_idx in range(len(positions)):
                for b_idx in range(a_idx + 1, len(positions)):
                    if abs(positions[a_idx] - positions[b_idx]) < 5:
                        mid = (positions[a_idx] + positions[b_idx]) // 2
                        for d in range(-5, 6):
                            if 0 <= mid + d < n:
                                pixels[mid + d] = add_rgb(
                                    pixels[mid + d], scale(SNOW, (1.0 - abs(d) / 6.0) * b)
                                )

        elif eff == "theater_christmas":
            trail_decay = 0.62
            offset = int(elapsed * 16.0) + note_idx * 2
            hit = 0.76 + 0.24 * attack
            for i in range(n):
                slot = (i + offset) % 10
                if slot < 3:
                    c = (RED, EMERALD, GOLD)[((i + offset) // 10) % 3]
                    pixels[i] = scale(c, hit * b)
                elif slot == 5:
                    pixels[i] = scale(WARM_WHITE, (0.20 + 0.30 * attack) * b)
                # Sweeping Broadway spotlight centered on pitch
                spot = max(0.0, 1.0 - abs(i - pitch_pos) / 18.0) ** 1.6
                if spot > 0.05:
                    pixels[i] = add_rgb(pixels[i], scale(GOLD, spot * 0.55 * b))

        elif eff == "fa_la_la_cascade":
            trail_decay = 0.78
            # Pitch-mapped fountain climbing & cascading with the melody!
            lo = (step_in * n) // phrase_len
            hi = ((step_in + 1) * n) // phrase_len
            for i in range(n):
                if lo <= i < hi:
                    c = lerp(primary, SNOW, 0.35 * attack)
                    pixels[i] = scale(c, b)
                elif i < lo:
                    pixels[i] = scale(accent, 0.42 * b)
                else:
                    pixels[i] = scale(GOLD, 0.14 * b)
            # Radiant pitch-tracking beacon riding on top of the cascade
            for d in range(-10, 11):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    f = (1.0 - abs(d) / 11.0) ** 1.5
                    pixels[idx] = add_rgb(pixels[idx], scale(SNOW, f * (0.45 + 0.55 * attack) * b))

        elif eff == "candle_multi":
            trail_decay = 0.85
            # Warm glowing window candles along the bottom sill + Star of Bethlehem at top-center!
            star_strength = max(0.0, (self._pitch_norm(ev["freq"]) - 0.35) * 1.4)
            top_c = self.geom.top_center
            for i in range(n):
                flicker = (
                    0.52
                    + 0.26 * math.sin(elapsed * 6.8 * self.rates[i] + self.phases[i])
                    + 0.22 * math.sin(elapsed * 12.2 + self.phases[i] * 2.1)
                )
                # Brightest warm hearth along bottom & lower sides
                sill_boost = 0.65 + 0.35 * max(0.0, -self.geom.y[i])
                c = lerp(CANDLE, WARM_WHITE, max(0.0, flicker - 0.42))
                pixels[i] = scale(c, max(0.16, flicker) * sill_boost * b * 0.85)
                d_top = min(abs(i - top_c), n - abs(i - top_c))
                if d_top < 26 and star_strength > 0.05:
                    halo = (1.0 - d_top / 26.0) ** 2.2 * star_strength
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, halo * 0.90 * b))

        elif eff == "aurora_winter":
            trail_decay = 0.86
            # Northern Lights draped across the Top & upper Left/Right sides of the window!
            for i in range(n):
                x = self.geom.x[i]
                y = self.geom.y[i]
                c1 = 0.5 + 0.5 * math.sin(x * 4.2 + elapsed * 1.15 + y * 0.9)
                c2 = 0.5 + 0.5 * math.sin(x * 7.5 - elapsed * 0.85 + 1.4)
                c3 = 0.5 + 0.5 * math.sin(x * 11.5 + y * 4.0 + elapsed * 1.9 + 2.7)
                col = lerp(DEEP_BLUE, EMERALD, c1)
                col = lerp(col, CYAN, c2 * 0.65)
                col = lerp(col, PURPLE, max(0.0, c3 - 0.65) * 2.2)
                sky_weight = 0.32 + 0.68 * ((y + 1.0) * 0.5)
                pixels[i] = scale(col, (0.20 + 0.80 * c1 * (0.55 + 0.45 * c3)) * sky_weight * b)
                if i % 17 == 0:
                    star = (0.5 + 0.5 * math.sin(elapsed * 4.2 + self.phases[i])) ** 3.0
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, star * 0.65 * b))

        elif eff in ("chorus_lr", "chorus_rl", "chorus_5"):
            trail_decay = 0.72
            active_lvl = 0.78 + 0.22 * attack
            for i in range(n):
                if i in self.active_indices:
                    if (i + int(elapsed * 24)) % 10 == 0:
                        pixels[i] = scale(SNOW, b)
                    else:
                        c = lerp(self.canvas[i], SNOW, 0.28 * attack)
                        pixels[i] = scale(c, active_lvl * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.42 * b)

        elif eff == "dark_ends_to_mid":
            trail_decay = 0.76
            half = max(1, n // 2)
            for s in range(step_in + 1):
                r_lo = (s * half) // phrase_len
                r_hi = ((s + 1) * half) // phrase_len
                seg_c, _ = self._note_color(phrase_start + s, timeline[phrase_start + s]["note"], timeline)
                lvl = (0.80 + 0.20 * attack) if (s == step_in) else 0.44
                rgb = scale(lerp(seg_c, SNOW, 0.25 * attack if s == step_in else 0.0), lvl * b)
                for d in range(r_lo, r_hi):
                    if d < n:
                        pixels[d] = rgb
                    if n - 1 - d >= 0:
                        pixels[n - 1 - d] = rgb
            # Golden collision flare at center on the final note of the convergence!
            if step_in == phrase_len - 1:
                center = n // 2
                for d in range(-22, 23):
                    idx = center + d
                    if 0 <= idx < n:
                        f = (1.0 - abs(d) / 23.0) ** 1.8 * (0.4 + 0.6 * attack)
                        pixels[idx] = add_rgb(pixels[idx], scale(GOLD, f * b))

        elif eff == "sleigh_comet":
            trail_decay = 0.85
            # Twin counter-racing sleigh comets shedding golden stardust!
            head1 = int(progress * (n - 1))
            if note_idx % 2 == 1:
                head1 = n - 1 - head1
            head2 = n - 1 - head1
            for i in range(n):
                d1 = abs(i - head1)
                d2 = abs(i - head2)
                if d1 < 44:
                    f1 = (1.0 - d1 / 44.0) ** 1.6
                    c1 = lerp(primary, SNOW, max(0.0, 1.0 - d1 / 8.0))
                    pixels[i] = add_rgb(pixels[i], scale(c1, f1 * b))
                if d2 < 32:
                    f2 = (1.0 - d2 / 32.0) ** 1.7
                    c2 = lerp(GOLD, WARM_WHITE, max(0.0, 1.0 - d2 / 6.0))
                    pixels[i] = add_rgb(pixels[i], scale(c2, f2 * 0.85 * b))
                if i % 13 == 0 and not any(pixels[i]):
                    tw = 0.3 + 0.7 * (0.5 + 0.5 * math.sin(elapsed * 5.0 + self.phases[i]))
                    pixels[i] = scale(WARM_WHITE, tw * 0.28 * b)

        elif eff == "whole_strip_snap":
            trail_decay = 0.68
            hit = 0.68 + 0.32 * attack
            for i in range(n):
                wave = 0.70 + 0.30 * math.sin(i * 0.12 - elapsed * 11.0)
                if (i + int(elapsed * 28)) % 14 == 0:
                    pixels[i] = scale(SNOW, hit * b)
                else:
                    c = lerp(primary, accent, 0.30 * (0.5 + 0.5 * math.sin(i * 0.05 + elapsed * 4.0)))
                    pixels[i] = scale(c, hit * wave * b)

        elif eff == "fireworks_starburst":
            trail_decay = 0.82
            # Subtle midnight-gold background shimmer so aerial shells pop dramatically
            for i in range(0, n, 12):
                tw = (0.5 + 0.5 * math.sin(elapsed * 4.0 + self.phases[i])) ** 3.0
                pixels[i] = scale(WARM_WHITE, tw * 0.22 * b)
            for idx_b, burst in enumerate(self.bursts):
                burst["age"] += dt * 1.05
                if burst["age"] >= 1.0:
                    self.bursts[idx_b] = self._make_burst(age=0.0)
                    burst = self.bursts[idx_b]
                t = burst["age"]
                fade = (1.0 - t) ** 1.45
                # Physics drag curve: fast explosive launch, graceful deceleration
                rad = burst["spread"] * (1.0 - (1.0 - t) ** 2.6)
                if t < 0.14:
                    flash = (1.0 - t / 0.14)
                    for d in range(-4, 5):
                        idx = burst["center"] + d
                        if 0 <= idx < n:
                            pixels[idx] = add_rgb(
                                pixels[idx], scale(SNOW, flash * (1.0 - abs(d) / 5.0) * b)
                            )
                for vel, speed_mul in burst["sparks"]:
                    pos = int(round(burst["center"] + vel * speed_mul * rad))
                    if 0 <= pos < n:
                        crackle = 0.55 + 0.45 * ((int(elapsed * 34) + pos) % 2)
                        # Sparks cool from white-hot -> vivid color -> warm gold ember!
                        if t < 0.25:
                            col = lerp(SNOW, burst["color"], t / 0.25)
                        elif t < 0.70:
                            col = burst["color"]
                        else:
                            col = lerp(burst["color"], GOLD, (t - 0.70) / 0.30)
                        pixels[pos] = add_rgb(pixels[pos], scale(col, fade * crackle * b))

        elif eff == "way_sparkle":
            trail_decay = 0.76
            wave = 0.65 + 0.35 * math.sin(progress * math.pi)
            sweep = int(progress * (n - 1))
            for i in range(n):
                tw = 0.35 + 0.65 * math.sin(elapsed * 16.0 + self.phases[i])
                c = SNOW if ((i + int(elapsed * 26)) % 8 == 0) else self.canvas[i]
                glint = max(0.0, 1.0 - abs(i - sweep) / 24.0) ** 2.0
                c = lerp(c, SNOW, glint * 0.75)
                pixels[i] = scale(c, min(1.0, max(0.0, tw) * wave + glint * 0.5) * b)

        elif eff == "sleigh_rise":
            trail_decay = 0.78
            # Rising golden sleigh wave climbing symmetrically from Bottom -> UP Left & Right -> Top!
            rise_y = -1.0 + 2.0 * (0.15 + 0.85 * (progress ** 0.85))
            for i in range(n):
                y = self.geom.y[i]
                if y <= rise_y:
                    shimmer = 0.62 + 0.38 * math.sin((y + 1.0) * 14.0 - elapsed * 14.0)
                    edge = max(0.0, 1.0 - abs(rise_y - y) / 0.25)
                    c = SNOW if (i % 7 == 0 or edge > 0.4) else lerp(GOLD, WARM_WHITE, shimmer * 0.4)
                    pixels[i] = scale(c, min(1.0, shimmer + edge * 0.5) * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.28 * b)

        elif eff in ("tonic_finale", "grand_finale"):
            trail_decay = 0.84
            # Symphonic Supernova Finale: sweeping festive plasma + overlapping fireworks + center nova!
            fade_out = 1.0 if progress < 0.74 else max(0.0, (1.0 - progress) / 0.26)
            center = n // 2
            frame_tick = int(elapsed * 26.0)
            for i in range(n):
                tw = 0.45 + 0.55 * math.sin(elapsed * 18.0 + self.phases[i])
                c = FINALE_PALETTE[(i // 3 + frame_tick // 2) % len(FINALE_PALETTE)]
                if (i + frame_tick * 3) % 13 == 0:
                    c = SNOW
                    tw = 1.0
                # Expanding white-gold supernova from center on the final sustained chord!
                if eff == "grand_finale" and progress < 0.55:
                    nova_r = (progress / 0.55) * (n * 0.6)
                    ring = max(0.0, 1.0 - abs(abs(i - center) - nova_r) / 18.0) ** 1.6
                    c = lerp(c, SNOW, ring * 0.9)
                    tw = min(1.0, tw + ring)
                pixels[i] = scale(c, max(0.0, tw) * fade_out * b)
            # Layer crackling fireworks bursts right on top of the grand finale!
            for idx_b, burst in enumerate(self.bursts):
                burst["age"] += dt * 1.25
                if burst["age"] >= 1.0 and progress < 0.70:
                    self.bursts[idx_b] = self._make_burst(age=0.0)
                    burst = self.bursts[idx_b]
                if burst["age"] < 1.0:
                    t = burst["age"]
                    rad = burst["spread"] * (1.0 - (1.0 - t) ** 2.4)
                    fade = (1.0 - t) ** 1.3 * fade_out
                    for vel, speed_mul in burst["sparks"]:
                        pos = int(round(burst["center"] + vel * speed_mul * rad))
                        if 0 <= pos < n:
                            pixels[pos] = add_rgb(pixels[pos], scale(SNOW, fade * 0.85 * b))

        # Overlay active beat/note shockwave ripples!
        if self.ripples:
            next_ripples = []
            for rip in self.ripples:
                rip["radius"] += rip["speed"] * dt
                rip["life"] -= rip["decay"] * dt
                if rip["life"] <= 0.0:
                    continue
                next_ripples.append(rip)
                r_cur = rip["radius"]
                w = rip["width"]
                amp = rip["life"] * rip["intensity"] * b
                c_pos = rip["center"]
                # Only iterate near the two expanding wavefronts for speed
                for sign in (-1.0, 1.0):
                    front = int(round(c_pos + sign * r_cur))
                    lo = max(0, front - int(w))
                    hi = min(n, front + int(w) + 1)
                    for idx in range(lo, hi):
                        f = (1.0 - abs(idx - front) / w) ** 1.8 * amp
                        if f > 0.02:
                            pixels[idx] = add_rgb(pixels[idx], scale(rip["color"], f))
            self.ripples = next_ripples

        # Apply song-specific theatrical arc (opening/closing pacing)
        pixels = self._apply_theatrical_arc(pixels, song_progress, note_idx, primary, b, elapsed)

        # Blend with persistent phosphor trail buffer for silky, cinema-grade motion!
        keep = trail_decay ** (dt * 55.0)
        for idx in range(n):
            pr, pg, pb = pixels[idx]
            tr = self.trail[idx]
            tr[0] = max(float(pr), tr[0] * keep)
            tr[1] = max(float(pg), tr[1] * keep)
            tr[2] = max(float(pb), tr[2] * keep)
            strip.set_pixel(idx, int(tr[0]), int(tr[1]), int(tr[2]))
        strip.show()


def _start_audio_process(audio_backend, audio_pin, pdm_gain):
    """Start the appropriate audio playback subprocess, or return None for silent mode."""
    if audio_backend == "none":
        return None
    if audio_backend == "pio":
        return subprocess.Popen(
            [PDM_BIN, str(audio_pin), str(SAMPLE_RATE), f"{pdm_gain:.4f}"],
            stdin=subprocess.PIPE,
        )
    if audio_backend == "gpio-pdm":
        return subprocess.Popen(
            [GPIO_PDM_BIN, str(audio_pin), str(SAMPLE_RATE), f"{pdm_gain:.4f}"],
            stdin=subprocess.PIPE,
        )
    if audio_backend == "pw-play":
        cmd = [
            "pw-play",
            "--raw",
            "--rate",
            str(SAMPLE_RATE),
            "--channels",
            "1",
            "--format",
            "s16",
            "-",
        ]
        env = os.environ.copy()
        sudo_user = os.environ.get("SUDO_USER")
        sudo_uid = os.environ.get("SUDO_UID")
        if os.geteuid() == 0 and sudo_user and sudo_uid:
            env["XDG_RUNTIME_DIR"] = f"/run/user/{sudo_uid}"
            cmd = ["sudo", "-u", sudo_user, f"XDG_RUNTIME_DIR=/run/user/{sudo_uid}", *cmd]
        else:
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    if audio_backend == "aplay":
        return subprocess.Popen(
            ["aplay", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1"],
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    return None


def play_song(
    strip,
    renderer,
    song,
    song_num,
    total_songs,
    audio_pin,
    pdm_gain,
    stop_flag,
    max_seconds=None,
    audio_backend="pio",
    volume=85.0,
):
    """Synthesize and play one song with synchronized audio + 277 LEDs."""
    pcm_bytes, timeline, total_s = render_song_audio(song)
    full_song_s = total_s
    if max_seconds is not None and max_seconds < total_s:
        total_s = max_seconds
        max_samples = int(round(total_s * SAMPLE_RATE))
        import numpy as np
        arr = np.frombuffer(pcm_bytes[: max_samples * 2], dtype="<i2").astype(np.float32)
        fade_len = min(len(arr), int(0.15 * SAMPLE_RATE))
        if fade_len > 1:
            arr[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
        pcm_bytes = arr.astype("<i2").tobytes()

    # For PipeWire / ALSA backends, apply volume scaling directly to PCM samples
    if audio_backend in ("pw-play", "aplay") and volume < 99.5:
        import numpy as np
        arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
        arr *= max(0.01, min(1.0, volume / 100.0))
        pcm_bytes = np.clip(arr, -32768, 32767).astype("<i2").tobytes()

    starts = [ev["start"] for ev in timeline]
    renderer.reset_for_song(song.get("palette", "classic"), song_num=song_num)

    # Always start every song in complete darkness (0 LEDs lit)!
    strip.clear()
    strip.show()

    print(
        f"\n[{song_num}/{total_songs}] {song['title']} "
        f"({total_s:.0f}s | {song['voice']} | {song['bpm']:.0f} BPM | reveal: {renderer.reveal_style})",
        flush=True,
    )

    proc = _start_audio_process(audio_backend, audio_pin, pdm_gain)

    def _feed_audio():
        if proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(pcm_bytes)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    feeder = threading.Thread(target=_feed_audio, daemon=True)
    song_start = time.monotonic()
    feeder.start()

    last_t = song_start
    try:
        while not stop_flag["stop"]:
            now = time.monotonic()
            elapsed = now - song_start
            if elapsed >= total_s:
                break
            dt = max(0.001, min(0.1, now - last_t))
            last_t = now

            idx = bisect.bisect_right(starts, elapsed) - 1
            if idx < 0:
                idx = 0
            ev = timeline[idx]
            renderer.render_song_frame(strip, ev, timeline, elapsed, dt, total_s=full_song_s)

            sleep_for = 0.018 - (time.monotonic() - now)
            if sleep_for > 0.002:
                time.sleep(sleep_for)
    finally:
        if proc is not None:
            if stop_flag["stop"] and proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        feeder.join(timeout=1.0)


def main():
    parser = argparse.ArgumentParser(
        description="5-Minute Christmas Light & Music Spectacular on Raspberry Pi 5."
    )
    parser.add_argument(
        "--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})"
    )
    parser.add_argument(
        "--audio-pin", type=int, default=AUDIO_PIN, help=f"LM386 PDM audio GPIO pin (default: {AUDIO_PIN})"
    )
    parser.add_argument(
        "--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs (default: {NUM_LEDS})"
    )
    parser.add_argument(
        "--volume",
        type=float,
        default=100.0,
        help="Polyphonic PDM audio volume from 1 (quietest) to 100 (loudest), default: 100",
    )
    parser.add_argument(
        "--brightness",
        type=int,
        default=85,
        help="LED brightness 10-100%% (default: 85)",
    )
    parser.add_argument(
        "--song",
        type=int,
        default=None,
        choices=range(1, len(SPECTACULAR_SONGS) + 1),
        help=f"Play just one song (1-{len(SPECTACULAR_SONGS)}) instead of the full 5-minute show",
    )
    parser.add_argument(
        "--preview",
        type=float,
        default=None,
        help="Preview mode: play only this many seconds of each song (e.g. --preview 5)",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Loop the 5-minute spectacular continuously until Ctrl+C",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Run synchronized light show silently without audio playback",
    )
    args = parser.parse_args()

    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (10 <= args.brightness <= 100):
        parser.error("--brightness must be between 10 and 100")

    # Select audio backend automatically:
    #   - Pi 5: RP1 PIO PDM (pio_pdm_audio)
    #   - Pi Zero 2 W: real-time /dev/gpiomem PDM (gpio_pdm_audio) on GPIO17 (pin 11),
    #     falling back to PipeWire / ALSA if gpio_pdm_audio is not built.
    if args.no_audio:
        audio_backend = "none"
    elif HAS_RP1_PIO and os.path.exists(PDM_BIN):
        audio_backend = "pio"
    elif os.path.exists("/dev/gpiomem") and os.path.exists(GPIO_PDM_BIN):
        audio_backend = "gpio-pdm"
    elif shutil.which("pw-play"):
        audio_backend = "pw-play"
    elif shutil.which("aplay"):
        audio_backend = "aplay"
    else:
        audio_backend = "none"

    stop_flag = {"stop": False}

    def _on_sig(signum, frame):
        stop_flag["stop"] = True

    signal.signal(signal.SIGTERM, _on_sig)

    pdm_gain = volume_to_pdm_gain(args.volume)
    playlist = (
        [SPECTACULAR_SONGS[args.song - 1]]
        if args.song is not None
        else list(SPECTACULAR_SONGS)
    )

    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = SpectacularRenderer(args.num_leds, brightness=args.brightness / 100.0)

    print("=" * 68)
    print("  5-MINUTE CHRISTMAS LIGHT & MUSIC SPECTACULAR")
    print("=" * 68)
    print(
        f"  LEDs:  GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)"
    )
    if audio_backend == "pio":
        audio_desc = f"GPIO{args.audio_pin} 4 MHz DMA PDM @ volume {args.volume:.0f}/100 (gain {pdm_gain:.2f})"
    elif audio_backend == "gpio-pdm":
        audio_desc = f"GPIO{args.audio_pin} (pin 40) 1.92 MHz HW PCM PDM @ volume {args.volume:.0f}/100 (gain {pdm_gain:.2f})"
    elif audio_backend in ("pw-play", "aplay"):
        audio_desc = f"{audio_backend} (HDMI/Bluetooth/USB) @ volume {args.volume:.0f}/100"
    else:
        audio_desc = "silent (--no-audio / no audio backend)"
    print(f"  Audio: {audio_desc}")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 68, flush=True)

    try:
        while not stop_flag["stop"]:
            for idx, song in enumerate(playlist, 1):
                if stop_flag["stop"]:
                    break
                play_song(
                    strip,
                    renderer,
                    song,
                    idx,
                    len(playlist),
                    args.audio_pin,
                    pdm_gain,
                    stop_flag,
                    max_seconds=args.preview,
                    audio_backend=audio_backend,
                    volume=args.volume,
                )
                # Cozy warm fairy-light interlude between songs (shorter in preview mode)
                if idx < len(playlist) and not stop_flag["stop"]:
                    t0 = time.monotonic()
                    interlude_s = 0.8 if args.preview else 1.8
                    while not stop_flag["stop"]:
                        el = time.monotonic() - t0
                        if el >= interlude_s:
                            break
                        renderer.render_interlude(strip, el, interlude_s)
                        time.sleep(0.02)

            if not args.loop:
                break
        print("\nMerry Christmas! Show complete.", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nShow stopped.", flush=True)
    finally:
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
