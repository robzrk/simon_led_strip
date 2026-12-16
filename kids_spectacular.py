#!/usr/bin/env python3
"""5-Minute Kids TV Theme Song Light & Music Spectacular on Raspberry Pi 5!

Drives BOTH simultaneously via RP1 PIO (/dev/pio0):
  - 277-LED WS2812B window strip on GPIO17 (PIO SM 0, automatic 12A current cap)
  - Hardware-DMA 1-bit Sigma-Delta PDM Polyphonic Audio DAC on GPIO18
    (PIO SM 1 via `./pio_pdm_audio`) -> RC filter -> LM386 -> speaker

Lineup (~5.0 minutes total including rainbow interludes):
  1. Bluey Theme Song           (Bluey & Bingo freeze-frame callout light show!)
  2. PAW Patrol Opening Theme   (Chase/Marshall rescue sirens + 6-pup squad!)
  3. Mickey Mouse — Hot Dog!    (Clubhouse red/yellow/white polka dance!)
  4. Peppa Pig Theme Song       (Playful pastel muddy-puddle splash ripples!)
  5. SpongeBob SquarePants      (Bikini Bottom ocean caustics & rising bubbles!)
  6. Baby Shark                 (Twin shark-fin chomp-chomp reef chase!)
  7. Sesame Street (Sunny Days) (Warm sunrise swell into Sesame rainbow!)
  8. Frozen — Let It Go         (Snowy mountain -> Ice Palace Supernova Finale!)
"""

import argparse
import bisect
import math
import os
import random
import signal
import subprocess
import threading
import time

from first_led_red import (
    GPIO_PIN as LED_PIN,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)
from kids_songs import KIDS_SONGS, SAMPLE_RATE, render_song_audio

AUDIO_PIN = 18
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PDM_BIN = os.path.join(SCRIPT_DIR, "pio_pdm_audio")

# Vibrant WS2812B-tuned character & show colors
RED = (255, 0, 0)
ELMO_RED = (255, 10, 10)
ORANGE = (255, 55, 0)
BINGO_ORANGE = (255, 78, 0)
GOLD = (255, 135, 0)
YELLOW = (255, 195, 0)
WARM_WHITE = (255, 145, 50)
GREEN = (0, 220, 0)
EMERALD = (0, 210, 60)
TURQUOISE = (0, 235, 185)
CYAN = (0, 225, 255)
SKY_BLUE = (20, 155, 255)
BLUEY_BLUE = (10, 115, 255)
DEEP_BLUE = (0, 35, 235)
MIDNIGHT = (6, 12, 70)
PURPLE = (155, 0, 255)
VIOLET = (110, 20, 255)
PINK = (255, 35, 145)
MAGENTA = (255, 0, 120)
SNOW = (215, 230, 255)
OFF = (0, 0, 0)

SHOW_PALETTES = {
    "bluey": [BLUEY_BLUE, SKY_BLUE, BINGO_ORANGE, GOLD, SNOW],
    "paw_patrol": [DEEP_BLUE, RED, PINK, YELLOW, GREEN, ORANGE],
    "mickey": [RED, YELLOW, SNOW, SKY_BLUE, GOLD],
    "peppa": [PINK, SKY_BLUE, YELLOW, EMERALD, GOLD],
    "spongebob": [YELLOW, CYAN, PINK, DEEP_BLUE, SNOW],
    "shark": [YELLOW, PINK, SKY_BLUE, ORANGE, EMERALD, CYAN],
    "sesame": [YELLOW, ELMO_RED, BLUEY_BLUE, GREEN, GOLD],
    "frozen": [CYAN, SNOW, SKY_BLUE, VIOLET, DEEP_BLUE],
}

FINALE_PALETTE = [CYAN, SNOW, SKY_BLUE, VIOLET, MAGENTA, GOLD, EMERALD]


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


class KidsSpectacularRenderer:
    """Expert-choreographed 277-LED 4-sided window kids-show light spectacular engine."""

    def __init__(self, num_leds, brightness=0.85):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random(2026)
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(num_leds)]
        self.rates = [self.rng.uniform(0.6, 1.9) for _ in range(num_leds)]
        self.palette = SHOW_PALETTES["bluey"]
        self.palette_name = "bluey"
        self.canvas = [BLUEY_BLUE for _ in range(num_leds)]
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.last_note_idx = -1
        self.ripples = []
        self.bursts = []
        self.particles = []
        self.lasers = []
        self.song_arc = "pop_open"
        self.reveal_style = "pop_open"
        self.star_rank = list(range(num_leds))
        self._reset_fireworks()
        self._reset_particles()

    def _make_burst(self, center=None, color=None, age=0.0):
        n = self.num_leds
        return {
            "center": self.rng.randrange(n) if center is None else center,
            "age": age,
            "color": self.rng.choice(self.palette) if color is None else color,
            "spread": self.rng.uniform(26.0, min(72.0, max(28.0, n / 3.8))),
            "sparks": [
                (self.rng.uniform(-1.0, 1.0), self.rng.uniform(0.55, 1.15))
                for _ in range(22)
            ],
        }

    def _reset_fireworks(self):
        self.bursts = [
            self._make_burst(age=self.rng.uniform(0.0, 0.95))
            for _ in range(6)
        ]

    def _reset_particles(self):
        n = self.num_leds
        self.particles = [
            {
                "pos": self.rng.uniform(0.0, n),
                "speed": self.rng.uniform(11.0, 38.0),
                "bright": self.rng.uniform(0.45, 1.0),
                "layer": self.rng.choice((0, 1)),
            }
            for _ in range(44)
        ]

    def _pitch_norm(self, freq):
        if freq <= 1.0:
            return 0.5
        val = (math.log2(freq) - math.log2(220.0)) / 2.35
        return max(0.05, min(0.95, val))

    def _spawn_ripple(self, center, color, speed=160.0, width=16.0, intensity=0.92):
        self.ripples.append({
            "center": float(center),
            "radius": 0.0,
            "speed": speed,
            "width": width,
            "color": color,
            "life": 1.0,
            "decay": 1.7,
            "intensity": intensity,
        })
        if len(self.ripples) > 12:
            self.ripples.pop(0)

    def _spawn_laser(self, color, direction=1):
        n = self.num_leds
        self.lasers.append({
            "pos": 0.0 if direction > 0 else float(n - 1),
            "vel": direction * self.rng.uniform(220.0, 340.0),
            "color": color,
            "life": 1.0,
        })
        if len(self.lasers) > 8:
            self.lasers.pop(0)

    def reset_for_song(self, palette_name, song_num=1):
        self.last_note_idx = -1
        self.ripples = []
        self.lasers = []
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.palette_name = palette_name
        self.palette = SHOW_PALETTES.get(palette_name, SHOW_PALETTES["bluey"])
        self._reset_fireworks()
        self._reset_particles()

        # Assign each show its own theatrical opening/closing arc!
        arc_map = {
            "bluey": "pop_open",
            "paw_patrol": "siren_curtain",
            "mickey": "clubhouse_curtain",
            "peppa": "pop_open",
            "spongebob": "wave_rise",
            "shark": "chomp_open",
            "sesame": "sunrise_swell",
            "frozen": "mountain_to_palace",
        }
        self.song_arc = arc_map.get(palette_name, "pop_open")
        self.reveal_style = self.song_arc

        order = list(range(self.num_leds))
        self.rng.shuffle(order)
        self.star_rank = [0] * self.num_leds
        for rank, idx in enumerate(order):
            self.star_rank[idx] = rank

        self.canvas = [
            self.palette[(i // 12) % len(self.palette)]
            for i in range(self.num_leds)
        ]

    def _note_color(self, note_idx, note_name):
        if note_name == "REST":
            return OFF, SNOW
        pal = self.palette
        primary = pal[note_idx % len(pal)]
        accent = pal[(note_idx + 2) % len(pal)]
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
        primary, accent = self._note_color(note_idx, ev["note"])
        pitch_pos = int(self._pitch_norm(ev["freq"]) * (n - 1))

        if eff == "bluey_callout_mum":
            self._spawn_ripple(n // 2, BINGO_ORANGE, speed=260.0, width=28.0, intensity=1.0)
        elif eff == "bluey_callout_dad":
            self._spawn_ripple(n // 2, DEEP_BLUE, speed=260.0, width=28.0, intensity=1.0)
        elif eff == "bluey_callout_bingo":
            self._spawn_ripple(n // 2, GOLD, speed=260.0, width=28.0, intensity=1.0)
        elif eff == "bluey_callout_bluey":
            self._spawn_ripple(n // 2, BLUEY_BLUE, speed=290.0, width=32.0, intensity=1.0)
        elif eff == "mickey_bounce" and ev["freq"] > 0:
            self._spawn_laser(primary, direction=1 if (note_idx % 2 == 0) else -1)
            self._spawn_ripple(pitch_pos, YELLOW if (note_idx % 2 == 0) else SNOW, speed=165.0, width=12.0, intensity=0.80)
        elif eff == "muddy_splash" and ev["freq"] > 0:
            self._spawn_ripple(pitch_pos, primary, speed=130.0, width=14.0, intensity=0.90)
        elif eff == "whole_strip_snap":
            for i in range(n):
                self.canvas[i] = primary
            self._spawn_ripple(n // 2, SNOW, speed=240.0, width=20.0, intensity=1.0)
        elif eff in ("fireworks_starburst", "tonic_finale", "grand_finale", "ice_palace"):
            self.bursts[note_idx % len(self.bursts)] = self._make_burst(
                center=pitch_pos if (note_idx % 2 == 0) else self.rng.randrange(n),
                color=primary,
                age=0.0,
            )
            self._spawn_ripple(pitch_pos, SNOW if eff == "ice_palace" else accent, speed=175.0, width=14.0, intensity=0.80)
        elif eff in ("sleigh_rise", "way_sparkle"):
            self._spawn_ripple(n // 2, GOLD if self.palette_name != "frozen" else SNOW, speed=200.0, width=22.0, intensity=0.85)
        elif eff == "snowfall" and ev["freq"] > 0:
            self._spawn_ripple(pitch_pos, CYAN, speed=95.0, width=14.0, intensity=0.60)
        elif eff == "shark_chomp" and ev["freq"] > 0:
            self._spawn_ripple(n // 2, primary, speed=190.0, width=16.0, intensity=0.80)

    def render_interlude(self, strip, elapsed, duration):
        """Playful rainbow-sparkle curtain sweep between shows!"""
        n = self.num_leds
        u = min(1.0, elapsed / max(0.01, duration))
        env = math.sin(math.pi * u)
        sweep = u * (n - 1)
        b = self.brightness * 0.72 * env
        rainbow = [RED, ORANGE, YELLOW, EMERALD, CYAN, BLUEY_BLUE, PURPLE, PINK]
        for i in range(n):
            c_base = rainbow[((i // 12) + int(elapsed * 8)) % len(rainbow)]
            tw = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(elapsed * 4.5 * self.rates[i] + self.phases[i])) ** 1.8
            glint = max(0.0, 1.0 - abs(i - sweep) / 28.0) ** 2.0
            c = lerp(c_base, SNOW, glint * 0.85)
            r, g, bl = scale(c, min(1.0, tw * 0.55 + glint * 0.95) * b)
            strip.set_pixel(i, r, g, bl)
        strip.show()

    def _apply_theatrical_arc(self, pixels, song_progress, b):
        n = self.num_leds
        arc = self.song_arc

        if arc == "pop_open":
            # Immediate joyful burst!
            return pixels

        if arc in ("siren_curtain", "clubhouse_curtain", "wave_rise", "chomp_open"):
            # Crisp 6% center-out theatrical curtain raise
            if song_progress >= 0.06:
                return pixels
            t = song_progress / 0.06
            half = max(6, int((0.12 + 0.88 * t) * (n // 2)))
            center = n // 2
            out = [OFF] * n
            lo = max(0, center - half)
            hi = min(n, center + half + 1)
            for i in range(lo, hi):
                out[i] = pixels[i]
            return out

        if arc == "sunrise_swell":
            # Sesame Street: warm golden sunrise blooming from center over first 14%
            if song_progress >= 0.14:
                return pixels
            t = song_progress / 0.14
            center = n // 2
            half = max(5, int((t ** 1.35) * (n // 2)))
            out = [OFF] * n
            for i in range(max(0, center - half), min(n, center + half + 1)):
                edge = min(1.0, (half - abs(i - center) + 3) / 10.0)
                out[i] = scale(pixels[i], max(0.0, edge))
            return out

        if arc == "mountain_to_palace":
            # Frozen: delicate starry snowflakes on a dark mountaintop, opening to full Ice Palace by 20%!
            if song_progress >= 0.20:
                return pixels
            t = song_progress / 0.20
            allowed = max(12, int((0.05 + 0.95 * (t ** 1.6)) * n))
            out = [OFF] * n
            for i in range(n):
                if self.star_rank[i] < allowed:
                    out[i] = pixels[i]
            return out

        return pixels

    def render_song_frame(self, strip, ev, timeline, elapsed, dt, total_s=30.0):
        """Render one 277-LED window frame synchronized to `ev` at `elapsed` seconds."""
        n = self.num_leds
        note_idx = ev["idx"]
        eff = ev["effect"]
        progress = max(0.0, min(1.0, (elapsed - ev["start"]) / max(0.01, ev["dur"])))
        song_progress = max(0.0, min(1.0, elapsed / max(1.0, total_s)))
        attack = math.exp(-progress * 4.8)

        if note_idx != self.last_note_idx:
            self.last_note_idx = note_idx
            self._on_new_note(note_idx, ev, timeline)

        primary, accent = self._note_color(note_idx, ev["note"])
        step_in, phrase_len, phrase_start = self._phrase_info(note_idx, timeline)
        pitch_pos = int(self._pitch_norm(ev["freq"]) * (n - 1))
        b = self.brightness
        pixels = [OFF] * n
        trail_decay = 0.72

        if eff == "rest":
            trail_decay = 0.85
            for i in range(0, n, 10):
                tw = 0.25 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 5.0 + self.phases[i]))
                pixels[i] = scale(self.palette[i % len(self.palette)], tw * 0.45 * b)

        elif eff == "bluey_bounce":
            trail_decay = 0.68
            # Playful Heeler blue & Bingo orange ska bounce + pitch-tracking pup jump!
            shift = int(elapsed * 26.0) + note_idx * 4
            hit = 0.76 + 0.24 * attack
            for i in range(n):
                band = ((i + shift) // 14) % 4
                c = (BLUEY_BLUE, SKY_BLUE, BINGO_ORANGE, GOLD)[band]
                wave = 0.65 + 0.35 * math.sin(i * 0.08 - elapsed * 7.0)
                pixels[i] = scale(c, hit * wave * b)
            for d in range(-14, 15):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    f = (1.0 - abs(d) / 15.0) ** 1.6 * (0.4 + 0.6 * attack)
                    pixels[idx] = add_rgb(pixels[idx], scale(SNOW, f * b))

        elif eff.startswith("bluey_callout_"):
            trail_decay = 0.78
            # Freeze-frame character spotlight!
            col_map = {
                "bluey_callout_mum": BINGO_ORANGE,
                "bluey_callout_dad": DEEP_BLUE,
                "bluey_callout_bingo": GOLD,
                "bluey_callout_bluey": BLUEY_BLUE,
            }
            hero = col_map.get(eff, BLUEY_BLUE)
            hit = 0.65 + 0.35 * attack
            for i in range(n):
                if (i + int(elapsed * 28)) % 9 == 0:
                    pixels[i] = scale(SNOW, hit * b)
                else:
                    pixels[i] = scale(lerp(hero, SNOW, 0.30 * attack), hit * b)

        elif eff == "paw_siren":
            trail_decay = 0.60
            # 4-sided rescue lightbar: Left side vs Right side alternating Chase-blue & Marshall-red + rotating beacon!
            flip = int(elapsed * 7.5) % 2 == 0
            left_c = DEEP_BLUE if flip else RED
            right_c = RED if flip else DEEP_BLUE
            strobe = 0.72 + 0.28 * attack
            beacon_angle = (elapsed * 7.0) % (2.0 * math.pi)
            for i in range(n):
                base = left_c if self.geom.x[i] <= 0.0 else right_c
                diff = abs(self.geom.angle[i] - beacon_angle)
                if diff > math.pi:
                    diff = 2.0 * math.pi - diff
                if diff < 0.28 or abs(math.pi - diff) < 0.28:
                    pixels[i] = scale(SNOW, strobe * b)
                else:
                    pixels[i] = scale(base, strobe * b)

        elif eff == "paw_squad":
            trail_decay = 0.70
            # 6-Pup Rescue Squad parade (Chase, Marshall, Skye, Rubble, Rocky, Zuma)!
            squad = SHOW_PALETTES["paw_patrol"]
            shift = int(elapsed * 32.0) + note_idx * 5
            hit = 0.78 + 0.22 * attack
            for i in range(n):
                pup = squad[((i + shift) // 16) % len(squad)]
                pixels[i] = scale(pup, hit * b)
            for d in range(-12, 13):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    pixels[idx] = add_rgb(pixels[idx], scale(SNOW, (1.0 - abs(d) / 13.0) * attack * b))

        elif eff == "mickey_bounce":
            trail_decay = 0.76
            # Joyful Mickey Mouse Clubhouse red/yellow/white polka bounce + twin-ear spotlights!
            shift = int(elapsed * 28.0) + note_idx * 4
            hit = 0.76 + 0.24 * attack
            for i in range(n):
                band = ((i + shift) // 12) % 4
                c = (RED, YELLOW, RED, SNOW)[band]
                wave = 0.55 + 0.45 * math.sin(i * 0.09 - elapsed * 7.5)
                pixels[i] = scale(c, hit * wave * b)
            next_lasers = []
            for lz in self.lasers:
                lz["pos"] += lz["vel"] * dt
                lz["life"] -= dt * 1.15
                if 0 <= lz["pos"] < n and lz["life"] > 0:
                    next_lasers.append(lz)
                    p = int(lz["pos"])
                    for d in range(-14, 15):
                        idx = p + d
                        if 0 <= idx < n:
                            f = (1.0 - abs(d) / 15.0) ** 1.7 * lz["life"]
                            c = lerp(lz["color"], SNOW, max(0.0, 1.0 - abs(d) / 4.0))
                            pixels[idx] = add_rgb(pixels[idx], scale(c, f * b))
            self.lasers = next_lasers
            # Mickey-ears twin-circle sparkle at pitch_pos!
            for offset in (-14, 0, 14):
                p = pitch_pos + offset
                if 0 <= p < n:
                    pixels[p] = add_rgb(pixels[p], scale(SNOW if offset == 0 else YELLOW, attack * b))

        elif eff == "muddy_splash":
            trail_decay = 0.80
            # Cheerful Peppa pastel meadow + bouncing muddy-puddle splash!
            for i in range(n):
                wave = 0.35 + 0.35 * math.sin(i * 0.05 - elapsed * 3.0)
                c = lerp(PINK, SKY_BLUE, 0.5 + 0.5 * math.sin(i * 0.03 + elapsed * 1.5))
                pixels[i] = scale(c, wave * b)
            for d in range(-15, 16):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    f = (1.0 - abs(d) / 16.0) ** 1.5 * (0.45 + 0.55 * attack)
                    pixels[idx] = add_rgb(pixels[idx], scale(lerp(primary, YELLOW, 0.4), f * b))

        elif eff == "ocean_bubbles":
            trail_decay = 0.80
            for pt in self.particles:
                pt["pos"] = (pt["pos"] + pt["speed"] * dt) % n
            for i in range(n):
                x = i / max(1, n)
                w1 = 0.5 + 0.5 * math.sin(x * 13.0 - elapsed * 2.8)
                w2 = 0.5 + 0.5 * math.sin(x * 21.0 + elapsed * 2.1)
                mix = 0.55 * w1 + 0.45 * w2
                c = lerp(DEEP_BLUE, CYAN, mix)
                pixels[i] = scale(c, (0.30 + 0.55 * mix) * b)
            for pt in self.particles:
                p = int(pt["pos"])
                c = SNOW if pt["layer"] == 1 else YELLOW
                pixels[p] = add_rgb(pixels[p], scale(c, pt["bright"] * b))

        elif eff == "shark_chomp":
            trail_decay = 0.78
            # Top & Bottom shark jaws chomping together vertically along Left & Right window sides!
            jaw_y = 1.0 - progress  # 1.0 (top/bottom) -> 0.0 (meeting at middle!)
            for i in range(n):
                pixels[i] = scale(DEEP_BLUE, 0.22 * b)
                # Upper jaw descends from +1 -> 0; lower jaw rises from -1 -> 0
                d_upper = abs(self.geom.y[i] - jaw_y)
                d_lower = abs(self.geom.y[i] + jaw_y)
                d_min = min(d_upper, d_lower)
                if d_min < 0.34:
                    f = (1.0 - d_min / 0.34) ** 1.5
                    c = lerp(primary, SNOW, max(0.0, 1.0 - d_min / 0.10))
                    pixels[i] = add_rgb(pixels[i], scale(c, f * b))

        elif eff == "sunny_rainbow":
            trail_decay = 0.80
            # Warm Sesame Street primary-color rainbow gently gliding!
            pal = SHOW_PALETTES["sesame"]
            for i in range(n):
                pos = (i / 18.0 - elapsed * 1.4) % len(pal)
                idx0 = int(pos)
                idx1 = (idx0 + 1) % len(pal)
                frac = pos - idx0
                c = lerp(pal[idx0], pal[idx1], frac)
                shimmer = 0.72 + 0.28 * math.sin(elapsed * 4.0 + self.phases[i])
                pixels[i] = scale(c, shimmer * (0.80 + 0.20 * attack) * b)

        elif eff == "ice_palace":
            trail_decay = 0.84
            # Elsa's crystalline ice palace fractals + diamond aurora!
            for i in range(n):
                x = i / max(1, n)
                w1 = 0.5 + 0.5 * math.sin(x * 14.0 - elapsed * 3.0)
                w2 = 0.5 + 0.5 * math.sin(x * 27.0 + elapsed * 2.2)
                c = lerp(DEEP_BLUE, CYAN, w1)
                c = lerp(c, VIOLET, max(0.0, w2 - 0.55) * 1.8)
                if (i + int(elapsed * 22)) % 14 == 0:
                    c = SNOW
                pixels[i] = scale(c, (0.35 + 0.65 * w1) * (0.78 + 0.22 * attack) * b)
            for d in range(-18, 19):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    f = (1.0 - abs(d) / 19.0) ** 1.6 * attack
                    pixels[idx] = add_rgb(pixels[idx], scale(SNOW, f * b))

        elif eff == "snowfall":
            trail_decay = 0.80
            for pt in self.particles:
                pt["pos"] = (pt["pos"] + pt["speed"] * dt) % n
            for i in range(n):
                drift = 0.14 + 0.22 * (0.5 + 0.5 * math.sin(i * 0.065 - elapsed * 1.8))
                pixels[i] = scale(lerp(MIDNIGHT, SKY_BLUE, drift * 2.4), drift * b)
            for pt in self.particles:
                p = int(pt["pos"])
                c = SNOW if pt["layer"] == 1 else CYAN
                pixels[p] = add_rgb(pixels[p], scale(c, pt["bright"] * b))

        elif eff == "pacifica_ice":
            trail_decay = 0.80
            for i in range(n):
                x = i / max(1, n)
                w1 = 0.5 + 0.5 * math.sin(x * 11.0 - elapsed * 2.3)
                w2 = 0.5 + 0.5 * math.sin(x * 19.0 + elapsed * 1.8 + 1.2)
                mix = 0.55 * w1 + 0.45 * w2
                c = lerp(DEEP_BLUE, CYAN, mix) if mix < 0.78 else lerp(CYAN, SNOW, (mix - 0.78) / 0.22)
                pixels[i] = scale(c, (0.35 + 0.65 * mix) * b)

        elif eff == "aurora_winter":
            trail_decay = 0.86
            for i in range(n):
                x = i / max(1, n)
                c1 = 0.5 + 0.5 * math.sin(x * 8.5 + elapsed * 1.2)
                c2 = 0.5 + 0.5 * math.sin(x * 16.0 - elapsed * 0.9 + 1.4)
                col = lerp(DEEP_BLUE, CYAN, c1)
                col = lerp(col, VIOLET, c2 * 0.7)
                pixels[i] = scale(col, (0.25 + 0.75 * c1) * b)
                if i % 15 == 0:
                    star = (0.5 + 0.5 * math.sin(elapsed * 4.5 + self.phases[i])) ** 3.0
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, star * 0.7 * b))

        elif eff == "fairytwinkle_warm":
            trail_decay = 0.82
            for i in range(n):
                tw = 0.22 + 0.78 * (0.5 + 0.5 * math.sin(elapsed * 3.0 * self.rates[i] + self.phases[i])) ** 1.8
                pixels[i] = scale(lerp(GOLD, WARM_WHITE, tw), tw * b)

        elif eff == "twinklefox_c9":
            trail_decay = 0.74
            for i in range(n):
                bulb = self.palette[(i // 4) % len(self.palette)]
                tw = (0.5 + 0.5 * math.sin(elapsed * 3.8 * self.rates[i] + self.phases[i])) ** 2.0
                pixels[i] = scale(bulb, max(0.08, tw) * (0.80 + 0.20 * attack) * b)

        elif eff == "candy_cane_chase":
            trail_decay = 0.60
            direction = 1 if (step_in % 2 == 0) else -1
            phase_shift = elapsed * 30.0 * direction + note_idx * 4.0
            for i in range(n):
                wave = math.sin(((i + phase_shift) / 10.0) * math.pi)
                c = self.palette[0] if wave > 0 else self.palette[1 % len(self.palette)]
                pixels[i] = scale(c, (0.45 + 0.55 * abs(wave)) * (0.8 + 0.2 * attack) * b)

        elif eff == "juggle_balls":
            trail_decay = 0.84
            positions = []
            for k in range(7):
                freq = 0.34 + k * 0.085
                pos = int((0.5 + 0.48 * math.sin(elapsed * freq * 2.0 * math.pi + k * 0.9)) * (n - 1))
                positions.append(pos)
                c = self.palette[k % len(self.palette)]
                for d in range(-8, 9):
                    idx = pos + d
                    if 0 <= idx < n:
                        pixels[idx] = add_rgb(pixels[idx], scale(c, (1.0 - abs(d) / 9.0) ** 1.5 * b))
            for a_i in range(len(positions)):
                for b_i in range(a_i + 1, len(positions)):
                    if abs(positions[a_i] - positions[b_i]) < 5:
                        mid = (positions[a_i] + positions[b_i]) // 2
                        for d in range(-5, 6):
                            if 0 <= mid + d < n:
                                pixels[mid + d] = add_rgb(pixels[mid + d], scale(SNOW, (1.0 - abs(d) / 6.0) * b))

        elif eff == "dark_ends_to_mid":
            trail_decay = 0.76
            half = max(1, n // 2)
            for s in range(step_in + 1):
                r_lo = (s * half) // phrase_len
                r_hi = ((s + 1) * half) // phrase_len
                seg_c, _ = self._note_color(phrase_start + s, timeline[phrase_start + s]["note"])
                lvl = (0.80 + 0.20 * attack) if (s == step_in) else 0.44
                rgb = scale(seg_c, lvl * b)
                for d in range(r_lo, r_hi):
                    if d < n:
                        pixels[d] = rgb
                    if n - 1 - d >= 0:
                        pixels[n - 1 - d] = rgb

        elif eff == "sleigh_comet":
            trail_decay = 0.85
            head1 = int(progress * (n - 1))
            if note_idx % 2 == 1:
                head1 = n - 1 - head1
            head2 = n - 1 - head1
            for i in range(n):
                d1 = abs(i - head1)
                d2 = abs(i - head2)
                if d1 < 44:
                    pixels[i] = add_rgb(pixels[i], scale(lerp(primary, SNOW, max(0.0, 1.0 - d1 / 8.0)), (1.0 - d1 / 44.0) ** 1.6 * b))
                if d2 < 32:
                    pixels[i] = add_rgb(pixels[i], scale(lerp(accent, SNOW, max(0.0, 1.0 - d2 / 6.0)), (1.0 - d2 / 32.0) ** 1.7 * 0.85 * b))

        elif eff == "whole_strip_snap":
            trail_decay = 0.68
            hit = 0.68 + 0.32 * attack
            for i in range(n):
                wave = 0.70 + 0.30 * math.sin(i * 0.12 - elapsed * 11.0)
                if (i + int(elapsed * 28)) % 14 == 0:
                    pixels[i] = scale(SNOW, hit * b)
                else:
                    pixels[i] = scale(lerp(primary, accent, 0.3 * (0.5 + 0.5 * math.sin(i * 0.05 + elapsed * 4.0))), hit * wave * b)

        elif eff == "fireworks_starburst":
            trail_decay = 0.82
            for i in range(0, n, 12):
                tw = (0.5 + 0.5 * math.sin(elapsed * 4.2 + self.phases[i])) ** 3.0
                pixels[i] = scale(WARM_WHITE, tw * 0.22 * b)
            for idx_b, burst in enumerate(self.bursts):
                burst["age"] += dt * 1.08
                if burst["age"] >= 1.0:
                    self.bursts[idx_b] = self._make_burst(age=0.0)
                    burst = self.bursts[idx_b]
                t = burst["age"]
                fade = (1.0 - t) ** 1.45
                rad = burst["spread"] * (1.0 - (1.0 - t) ** 2.6)
                if t < 0.14:
                    flash = 1.0 - t / 0.14
                    for d in range(-4, 5):
                        idx = burst["center"] + d
                        if 0 <= idx < n:
                            pixels[idx] = add_rgb(pixels[idx], scale(SNOW, flash * (1.0 - abs(d) / 5.0) * b))
                for vel, speed_mul in burst["sparks"]:
                    pos = int(round(burst["center"] + vel * speed_mul * rad))
                    if 0 <= pos < n:
                        crackle = 0.55 + 0.45 * ((int(elapsed * 34) + pos) % 2)
                        col = lerp(SNOW, burst["color"], t / 0.25) if t < 0.25 else burst["color"]
                        pixels[pos] = add_rgb(pixels[pos], scale(col, fade * crackle * b))

        elif eff == "way_sparkle":
            trail_decay = 0.76
            wave = 0.65 + 0.35 * math.sin(progress * math.pi)
            sweep = int(progress * (n - 1))
            for i in range(n):
                tw = 0.35 + 0.65 * math.sin(elapsed * 16.0 + self.phases[i])
                c = SNOW if ((i + int(elapsed * 26)) % 8 == 0) else self.canvas[i]
                glint = max(0.0, 1.0 - abs(i - sweep) / 24.0) ** 2.0
                pixels[i] = scale(lerp(c, SNOW, glint * 0.75), min(1.0, max(0.0, tw) * wave + glint * 0.5) * b)

        elif eff == "sleigh_rise":
            trail_decay = 0.78
            center = n // 2
            reach = int((0.15 + 0.85 * (progress ** 0.85)) * center)
            base_c = CYAN if self.palette_name == "frozen" else GOLD
            for i in range(n):
                d = abs(i - center)
                if d <= reach:
                    shimmer = 0.62 + 0.38 * math.sin(d * 0.32 - elapsed * 14.0)
                    edge = max(0.0, 1.0 - abs(d - reach) / 10.0)
                    c = SNOW if (d % 7 == 0 or edge > 0.4) else base_c
                    pixels[i] = scale(c, min(1.0, shimmer + edge * 0.5) * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.26 * b)

        elif eff in ("tonic_finale", "grand_finale"):
            trail_decay = 0.84
            fade_out = 1.0 if progress < 0.74 else max(0.0, (1.0 - progress) / 0.26)
            center = n // 2
            frame_tick = int(elapsed * 26.0)
            pal = FINALE_PALETTE if eff == "grand_finale" else self.palette
            for i in range(n):
                tw = 0.45 + 0.55 * math.sin(elapsed * 18.0 + self.phases[i])
                c = pal[(i // 3 + frame_tick // 2) % len(pal)]
                if (i + frame_tick * 3) % 13 == 0:
                    c = SNOW
                    tw = 1.0
                if eff == "grand_finale" and progress < 0.55:
                    nova_r = (progress / 0.55) * (n * 0.6)
                    ring = max(0.0, 1.0 - abs(abs(i - center) - nova_r) / 18.0) ** 1.6
                    c = lerp(c, SNOW, ring * 0.9)
                    tw = min(1.0, tw + ring)
                pixels[i] = scale(c, max(0.0, tw) * fade_out * b)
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

        # Overlay active shockwave ripples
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
                for sign in (-1.0, 1.0):
                    front = int(round(c_pos + sign * r_cur))
                    lo = max(0, front - int(w))
                    hi = min(n, front + int(w) + 1)
                    for idx in range(lo, hi):
                        f = (1.0 - abs(idx - front) / w) ** 1.8 * amp
                        if f > 0.02:
                            pixels[idx] = add_rgb(pixels[idx], scale(rip["color"], f))
            self.ripples = next_ripples

        pixels = self._apply_theatrical_arc(pixels, song_progress, b)

        # Blend with persistent phosphor trail buffer
        keep = trail_decay ** (dt * 55.0)
        for idx in range(n):
            pr, pg, pb = pixels[idx]
            tr = self.trail[idx]
            tr[0] = max(float(pr), tr[0] * keep)
            tr[1] = max(float(pg), tr[1] * keep)
            tr[2] = max(float(pb), tr[2] * keep)
            strip.set_pixel(idx, int(tr[0]), int(tr[1]), int(tr[2]))
        strip.show()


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
):
    """Synthesize and play one kids-show theme with synchronized PDM audio + 277 LEDs."""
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

    starts = [ev["start"] for ev in timeline]
    renderer.reset_for_song(song.get("palette", "bluey"), song_num=song_num)

    strip.clear()
    strip.show()

    print(
        f"\n[{song_num}/{total_songs}] {song['title']} "
        f"({total_s:.0f}s | {song['voice']} | {song['bpm']:.0f} BPM | arc: {renderer.reveal_style})",
        flush=True,
    )

    proc = subprocess.Popen(
        [PDM_BIN, str(audio_pin), str(SAMPLE_RATE), f"{pdm_gain:.4f}"],
        stdin=subprocess.PIPE,
    )

    def _feed_audio():
        try:
            proc.stdin.write(pcm_bytes)
            proc.stdin.close()
        except BrokenPipeError:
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
        if stop_flag["stop"] and proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        feeder.join(timeout=1.0)


def main():
    parser = argparse.ArgumentParser(
        description="5-Minute Kids TV Theme Song Light & Music Spectacular on Raspberry Pi 5."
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
        default=85.0,
        help="Polyphonic PDM audio volume from 1 (quietest) to 100 (loudest), default: 85",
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
        choices=range(1, len(KIDS_SONGS) + 1),
        help=f"Play just one song (1-{len(KIDS_SONGS)}) instead of the full 5-minute show",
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
        help="Loop the 5-minute kids spectacular continuously until Ctrl+C",
    )
    args = parser.parse_args()

    if not os.path.exists(PDM_BIN):
        raise SystemExit(
            f"Missing {PDM_BIN}. Compile it with:\n"
            f"  gcc -O3 -I/usr/include/piolib pio_pdm_audio.c -lpio -lm -o pio_pdm_audio"
        )
    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (10 <= args.brightness <= 100):
        parser.error("--brightness must be between 10 and 100")

    stop_flag = {"stop": False}

    def _on_sig(signum, frame):
        stop_flag["stop"] = True

    signal.signal(signal.SIGTERM, _on_sig)

    pdm_gain = volume_to_pdm_gain(args.volume)
    playlist = (
        [KIDS_SONGS[args.song - 1]]
        if args.song is not None
        else list(KIDS_SONGS)
    )

    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = KidsSpectacularRenderer(args.num_leds, brightness=args.brightness / 100.0)

    print("=" * 68)
    print("  5-MINUTE KIDS SHOW LIGHT & MUSIC SPECTACULAR")
    print("=" * 68)
    print(
        f"  LEDs:  GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)"
    )
    print(
        f"  Audio: GPIO{args.audio_pin} 4 MHz 2nd-Order DMA PDM @ volume {args.volume:.0f}/100 (gain {pdm_gain:.2f})"
    )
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
                )
                if idx < len(playlist) and not stop_flag["stop"]:
                    t0 = time.monotonic()
                    interlude_s = 0.8 if args.preview else 2.0
                    while not stop_flag["stop"]:
                        el = time.monotonic() - t0
                        if el >= interlude_s:
                            break
                        renderer.render_interlude(strip, el, interlude_s)
                        time.sleep(0.02)

            if not args.loop:
                break
        print("\nKids Show Spectacular complete! Yay!", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nShow stopped.", flush=True)
    finally:
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
