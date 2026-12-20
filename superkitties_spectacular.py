#!/usr/bin/env python3
"""5-Minute SuperKitties Light & Music Spectacular on Raspberry Pi 5!

Drives BOTH simultaneously via RP1 PIO (/dev/pio0):
  - 277-LED WS2812B window strip on GPIO17 (PIO SM 0, automatic 12A current cap)
  - Hardware-DMA 1-bit Sigma-Delta PDM Polyphonic Audio DAC on GPIO18
    (PIO SM 1 via `./pio_pdm_audio`) -> RC filter -> LM386 -> speaker

Lineup (~5.0 minutes total including Kittydale neon interludes):
  1. SuperKitties Theme Song          (Kittydale neon lasers & 4-kitty callouts!)
  2. SuperKitty Call                  (Flashing SuperKitty Comm alert & suit-up!)
  3. Oopsie Kitty (Bitsy's Dance)     (Turquoise Bitsy Boots super-speed blasts!)
  4. Paws Out, Claws Out              (Ginny's hot-pink triple-claw slashes!)
  5. Come on and Roll (Buddy's Jam)   (Orange/gold rolling furball yarn chase!)
  6. Cheeeeeeese! (Lab Rat's Jam)     (Electric-lime & cheddar villain lab zaps!)
  7. Always in My Heart               (Warm starry Kittydale night heart glow!)
  8. No Stoppin' Us Meow (Finale!)    (Su-Purr Charged neon supernova fireworks!)
"""

import argparse
import bisect
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
import time

from audio_light_show import (
    FPS as AUDIO_FPS,
    WindowBeatRenderer,
    analyze_audio,
    collect_tracks,
    decode_audio_ffmpeg,
    play_track,
)
from first_led_red import (
    GPIO_PIN as LED_PIN,
    HAS_RP1_PIO,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)
from superkitties_songs import SAMPLE_RATE, SUPERKITTIES_SONGS, render_song_audio

AUDIO_PIN = 18 if HAS_RP1_PIO else 21  # Pi 5: GPIO18 (pin 12); Pi Zero 2 W: GPIO21 (pin 40)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PDM_BIN = os.path.join(SCRIPT_DIR, "pio_pdm_audio")
GPIO_PDM_BIN = os.path.join(SCRIPT_DIR, "gpio_pdm_audio")
def _default_mp3_dirs():
    dirs = [os.path.join(SCRIPT_DIR, "mp3"), os.path.expanduser("~/Music")]
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user:
        import pwd
        try:
            sudo_music = os.path.join(pwd.getpwnam(sudo_user).pw_dir, "Music")
            if sudo_music not in dirs:
                dirs.append(sudo_music)
        except KeyError:
            pass
    return tuple(dirs)


DEFAULT_MP3_DIRS = _default_mp3_dirs()

# Vibrant WS2812B-tuned SuperKitties character & Kittydale colors
GINNY_PINK = (255, 10, 125)      # Ginny: hot magenta-pink
SPARKS_YELLOW = (255, 185, 0)    # Sparks: electric yellow
BUDDY_ORANGE = (255, 62, 0)      # Buddy: bright hero orange
BITSY_TEAL = (0, 235, 195)       # Bitsy: turquoise-cyan
KITTY_PURPLE = (155, 0, 255)     # Kittydale neon purple
DEEP_PURPLE = (48, 0, 110)       # Kittydale night skyline
LIME_LAB = (85, 255, 0)          # Lab Rat: electric lime
CHEDDAR_GOLD = (255, 140, 0)     # Lab Rat: cheesy gold
ROSE_HEART = (255, 45, 130)      # Always in My Heart: warm rose
WARM_GOLD = (255, 135, 20)
CYAN = (0, 215, 255)
VIOLET = (115, 20, 255)
RED = (255, 0, 35)
SNOW = (220, 235, 255)
OFF = (0, 0, 0)

SHOW_PALETTES = {
    "superkitties": [GINNY_PINK, SPARKS_YELLOW, BUDDY_ORANGE, BITSY_TEAL, KITTY_PURPLE],
    "kitty_call": [GINNY_PINK, CYAN, SPARKS_YELLOW, KITTY_PURPLE, SNOW],
    "bitsy": [BITSY_TEAL, CYAN, SNOW, SPARKS_YELLOW, GINNY_PINK],
    "ginny": [GINNY_PINK, RED, SPARKS_YELLOW, KITTY_PURPLE, SNOW],
    "buddy": [BUDDY_ORANGE, CHEDDAR_GOLD, SPARKS_YELLOW, GINNY_PINK, SNOW],
    "lab_rat": [LIME_LAB, CHEDDAR_GOLD, KITTY_PURPLE, SPARKS_YELLOW, GINNY_PINK],
    "heart": [ROSE_HEART, WARM_GOLD, VIOLET, SNOW, BITSY_TEAL],
    "finale": [GINNY_PINK, SPARKS_YELLOW, BUDDY_ORANGE, BITSY_TEAL, KITTY_PURPLE, SNOW, LIME_LAB],
}

FINALE_PALETTE = SHOW_PALETTES["finale"]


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


class SuperKittiesRenderer:
    """277-LED 4-sided window SuperKitties neon superhero light spectacular engine."""

    def __init__(self, num_leds, brightness=0.85):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random(2026)
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(num_leds)]
        self.rates = [self.rng.uniform(0.6, 1.9) for _ in range(num_leds)]
        self.palette = SHOW_PALETTES["superkitties"]
        self.palette_name = "superkitties"
        self.canvas = [GINNY_PINK for _ in range(num_leds)]
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.last_note_idx = -1
        self.ripples = []
        self.bursts = []
        self.lasers = []
        self.song_arc = "neon_pounce"
        self.reveal_style = "neon_pounce"
        self.star_rank = list(range(num_leds))
        self._reset_fireworks()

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

    def _pitch_norm(self, freq):
        if freq <= 1.0:
            return 0.5
        val = (math.log2(freq) - math.log2(220.0)) / 2.35
        return max(0.05, min(0.95, val))

    def _spawn_ripple(self, center, color, speed=170.0, width=16.0, intensity=0.92):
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

    def _spawn_laser(self, color, direction=1, speed_mul=1.0):
        n = self.num_leds
        self.lasers.append({
            "pos": 0.0 if direction > 0 else float(n - 1),
            "vel": direction * self.rng.uniform(230.0, 350.0) * speed_mul,
            "color": color,
            "life": 1.0,
        })
        if len(self.lasers) > 10:
            self.lasers.pop(0)

    def reset_for_song(self, palette_name, song_num=1):
        self.last_note_idx = -1
        self.ripples = []
        self.lasers = []
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.palette_name = palette_name
        self.palette = SHOW_PALETTES.get(palette_name, SHOW_PALETTES["superkitties"])
        self._reset_fireworks()

        arc_map = {
            "superkitties": "neon_pounce",
            "kitty_call": "comm_alert_open",
            "bitsy": "pop_open",
            "ginny": "neon_pounce",
            "buddy": "pop_open",
            "lab_rat": "comm_alert_open",
            "heart": "starlight_bloom",
            "finale": "pop_open",
        }
        self.song_arc = arc_map.get(palette_name, "neon_pounce")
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

        if eff == "kitty_callout_ginny":
            self._spawn_ripple(n // 2, GINNY_PINK, speed=270.0, width=28.0, intensity=1.0)
        elif eff == "kitty_callout_sparks":
            self._spawn_ripple(n // 2, SPARKS_YELLOW, speed=270.0, width=28.0, intensity=1.0)
        elif eff == "kitty_callout_buddy":
            self._spawn_ripple(n // 2, BUDDY_ORANGE, speed=270.0, width=28.0, intensity=1.0)
        elif eff == "kitty_callout_bitsy":
            self._spawn_ripple(n // 2, BITSY_TEAL, speed=290.0, width=30.0, intensity=1.0)
        elif eff == "kitty_comm_alert" and ev["freq"] > 0:
            self._spawn_ripple(n // 2, GINNY_PINK if (note_idx % 2 == 0) else BITSY_TEAL, speed=250.0, width=20.0, intensity=0.95)
        elif eff == "kitty_laser" and ev["freq"] > 0:
            self._spawn_laser(primary, direction=1 if (note_idx % 2 == 0) else -1)
            self._spawn_ripple(pitch_pos, accent, speed=155.0, width=10.0, intensity=0.75)
        elif eff == "bitsy_boots_blast" and ev["freq"] > 0:
            self._spawn_laser(BITSY_TEAL if (note_idx % 2 == 0) else CYAN, direction=1 if (note_idx % 2 == 0) else -1, speed_mul=1.45)
            self._spawn_ripple(pitch_pos, SNOW, speed=190.0, width=10.0, intensity=0.80)
        elif eff == "paws_claws_slash" and ev["freq"] > 0:
            self._spawn_laser(GINNY_PINK, direction=1 if (note_idx % 2 == 0) else -1, speed_mul=1.2)
            self._spawn_ripple(pitch_pos, SPARKS_YELLOW, speed=170.0, width=14.0, intensity=0.85)
        elif eff == "cheese_lab_zap" and ev["freq"] > 0:
            self._spawn_ripple(pitch_pos, LIME_LAB if (note_idx % 2 == 0) else CHEDDAR_GOLD, speed=180.0, width=12.0, intensity=0.85)
        elif eff == "whole_strip_snap":
            for i in range(n):
                self.canvas[i] = primary
            self._spawn_ripple(n // 2, SNOW, speed=250.0, width=20.0, intensity=1.0)
        elif eff == "supurr_charge_rise":
            self._spawn_ripple(n // 2, SPARKS_YELLOW, speed=210.0, width=22.0, intensity=0.90)
        elif eff in ("fireworks_starburst", "tonic_finale", "grand_finale"):
            self.bursts[note_idx % len(self.bursts)] = self._make_burst(
                center=pitch_pos if (note_idx % 2 == 0) else self.rng.randrange(n),
                color=primary,
                age=0.0,
            )
            self._spawn_ripple(pitch_pos, accent, speed=180.0, width=14.0, intensity=0.82)

    def render_interlude(self, strip, elapsed, duration):
        """Neon Kittydale 4-kitty comet sweep between songs!"""
        n = self.num_leds
        u = min(1.0, elapsed / max(0.01, duration))
        env = math.sin(math.pi * u)
        sweep = u * (n - 1)
        b = self.brightness * 0.76 * env
        squad = [GINNY_PINK, SPARKS_YELLOW, BUDDY_ORANGE, BITSY_TEAL, KITTY_PURPLE]
        for i in range(n):
            c_base = squad[((i // 14) + int(elapsed * 9)) % len(squad)]
            tw = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(elapsed * 4.8 * self.rates[i] + self.phases[i])) ** 1.8
            glint = max(0.0, 1.0 - abs(i - sweep) / 28.0) ** 2.0
            c = lerp(c_base, SNOW, glint * 0.85)
            r, g, bl = scale(c, min(1.0, tw * 0.55 + glint * 0.95) * b)
            strip.set_pixel(i, r, g, bl)
        strip.show()

    def _apply_theatrical_arc(self, pixels, song_progress, b):
        n = self.num_leds
        arc = self.song_arc

        if arc == "pop_open":
            return pixels

        if arc in ("neon_pounce", "comm_alert_open"):
            if song_progress >= 0.06:
                return pixels
            t = song_progress / 0.06
            half = max(6, int((0.12 + 0.88 * t) * (n // 2)))
            center = n // 2
            out = [OFF] * n
            for i in range(max(0, center - half), min(n, center + half + 1)):
                out[i] = pixels[i]
            return out

        if arc == "starlight_bloom":
            # Always in My Heart: starry sky opening softly, then gentle close!
            if song_progress < 0.18:
                t = song_progress / 0.18
                allowed = max(12, int((0.06 + 0.94 * (t ** 1.5)) * n))
                out = [OFF] * n
                for i in range(n):
                    if self.star_rank[i] < allowed:
                        out[i] = pixels[i]
                return out
            if song_progress > 0.88:
                t = (song_progress - 0.88) / 0.12
                center = n // 2
                keep_span = max(8, int(((1.0 - t) ** 1.3) * (n // 2)))
                out = [OFF] * n
                for i in range(max(0, center - keep_span), min(n, center + keep_span + 1)):
                    edge = min(1.0, (keep_span - abs(i - center) + 3) / 14.0)
                    out[i] = scale(pixels[i], max(0.0, edge) * (1.0 - 0.3 * t))
                return out
            return pixels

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
        trail_decay = 0.74

        if eff == "rest":
            trail_decay = 0.85
            for i in range(0, n, 10):
                tw = 0.25 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 5.0 + self.phases[i]))
                pixels[i] = scale(self.palette[i % len(self.palette)], tw * 0.45 * b)

        elif eff == "kitty_comm_alert":
            trail_decay = 0.64
            # Urgent 4-corner flashing SuperKitty Comm alert beacon!
            pulse = 0.55 + 0.45 * math.sin(elapsed * 18.0)
            hero = GINNY_PINK if (int(elapsed * 6.0) % 2 == 0) else BITSY_TEAL
            for i in range(n):
                d = self.geom.corner_dist[i]
                ring = 0.5 + 0.5 * math.sin(d * 10.0 - elapsed * 14.0)
                c = lerp(DEEP_PURPLE, hero, ring * pulse)
                pixels[i] = scale(c, (0.25 + 0.75 * ring * (0.65 + 0.35 * attack)) * b)

        elif eff == "kitty_laser":
            trail_decay = 0.84
            # Kittydale neon night skyline + blazing superhero laser beams + triple claw spark!
            for i in range(n):
                glow = 0.14 + 0.18 * (0.5 + 0.5 * math.sin(i * 0.06 + elapsed * 2.6))
                pixels[i] = scale(KITTY_PURPLE, glow * b)
            next_lasers = []
            for lz in self.lasers:
                lz["pos"] += lz["vel"] * dt
                lz["life"] -= dt * 1.1
                if 0 <= lz["pos"] < n and lz["life"] > 0:
                    next_lasers.append(lz)
                    p = int(lz["pos"])
                    for d in range(-16, 17):
                        idx = p + d
                        if 0 <= idx < n:
                            f = (1.0 - abs(d) / 17.0) ** 1.7 * lz["life"]
                            c = lerp(lz["color"], SNOW, max(0.0, 1.0 - abs(d) / 4.0))
                            pixels[idx] = add_rgb(pixels[idx], scale(c, f * b))
            self.lasers = next_lasers
            for offset in (-12, 0, 12):
                p = pitch_pos + offset
                if 0 <= p < n:
                    pixels[p] = add_rgb(pixels[p], scale(SNOW, attack * b))

        elif eff == "kittydale_squad":
            trail_decay = 0.72
            # 4-Kitty Hero Parade: each SuperKitty owns one of the 4 window sides & rotates clockwise!
            squad = (GINNY_PINK, SPARKS_YELLOW, BUDDY_ORANGE, BITSY_TEAL)
            rot = note_idx % 4
            hit = 0.76 + 0.24 * attack
            for i in range(n):
                c = squad[(self.geom.side_of[i] + rot) % 4]
                shimmer = 0.78 + 0.22 * math.sin(self.geom.side_pos[i] * 10.0 - elapsed * 8.0)
                pixels[i] = scale(c, hit * shimmer * b)
            for d in range(-12, 13):
                idx = (pitch_pos + d) % n
                pixels[idx] = add_rgb(pixels[idx], scale(SNOW, (1.0 - abs(d) / 13.0) * attack * b))

        elif eff.startswith("kitty_callout_"):
            trail_decay = 0.78
            col_map = {
                "kitty_callout_ginny": GINNY_PINK,
                "kitty_callout_sparks": SPARKS_YELLOW,
                "kitty_callout_buddy": BUDDY_ORANGE,
                "kitty_callout_bitsy": BITSY_TEAL,
            }
            hero = col_map.get(eff, GINNY_PINK)
            hit = 0.68 + 0.32 * attack
            for i in range(n):
                if (i + int(elapsed * 30)) % 9 == 0:
                    pixels[i] = scale(SNOW, hit * b)
                else:
                    pixels[i] = scale(lerp(hero, SNOW, 0.32 * attack), hit * b)

        elif eff == "bitsy_boots_blast":
            trail_decay = 0.80
            # Bitsy's turquoise super-speed boot blasts & sparkly pop bounce!
            shift = int(elapsed * 42.0) + note_idx * 6
            for i in range(n):
                w = 0.5 + 0.5 * math.sin((i + shift) * 0.10)
                c = lerp(BITSY_TEAL, CYAN, w)
                pixels[i] = scale(c, (0.28 + 0.45 * w) * b)
            next_lasers = []
            for lz in self.lasers:
                lz["pos"] += lz["vel"] * dt
                lz["life"] -= dt * 1.25
                if 0 <= lz["pos"] < n and lz["life"] > 0:
                    next_lasers.append(lz)
                    p = int(lz["pos"])
                    for d in range(-14, 15):
                        idx = p + d
                        if 0 <= idx < n:
                            f = (1.0 - abs(d) / 15.0) ** 1.5 * lz["life"]
                            pixels[idx] = add_rgb(pixels[idx], scale(lerp(lz["color"], SNOW, 0.6), f * b))
            self.lasers = next_lasers
            for d in range(-12, 13):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    pixels[idx] = add_rgb(pixels[idx], scale(SPARKS_YELLOW, (1.0 - abs(d) / 13.0) * attack * b))

        elif eff == "paws_claws_slash":
            trail_decay = 0.82
            # Ginny's hot-pink & gold triple-claw slashes sweeping across the strip!
            head = int(progress * (n - 1))
            if note_idx % 2 == 1:
                head = n - 1 - head
            for i in range(n):
                pixels[i] = scale(DEEP_PURPLE, 0.30 * b)
            for claw_off, col in ((-22, GINNY_PINK), (0, SNOW), (22, SPARKS_YELLOW)):
                ch = head + claw_off
                for d in range(-14, 15):
                    idx = ch + d
                    if 0 <= idx < n:
                        f = (1.0 - abs(d) / 15.0) ** 1.6 * (0.65 + 0.35 * attack)
                        pixels[idx] = add_rgb(pixels[idx], scale(col, f * b))

        elif eff == "yarn_roll_chase":
            trail_decay = 0.85
            # Buddy's orange & gold rolling furball / yarn-ball twin comets!
            head1 = int(progress * (n - 1))
            if note_idx % 2 == 1:
                head1 = n - 1 - head1
            head2 = n - 1 - head1
            for i in range(n):
                d1 = abs(i - head1)
                d2 = abs(i - head2)
                if d1 < 42:
                    pixels[i] = add_rgb(pixels[i], scale(lerp(BUDDY_ORANGE, SNOW, max(0.0, 1.0 - d1 / 8.0)), (1.0 - d1 / 42.0) ** 1.6 * b))
                if d2 < 32:
                    pixels[i] = add_rgb(pixels[i], scale(lerp(CHEDDAR_GOLD, SNOW, max(0.0, 1.0 - d2 / 6.0)), (1.0 - d2 / 32.0) ** 1.7 * 0.88 * b))

        elif eff == "cheese_lab_zap":
            trail_decay = 0.72
            # Lab Rat's goofy electric-lime & cheddar-gold mad-scientist lab!
            hit = 0.70 + 0.30 * attack
            for i in range(n):
                wave = 0.5 + 0.5 * math.sin(i * 0.14 - elapsed * 9.0)
                c = lerp(LIME_LAB, CHEDDAR_GOLD, wave)
                if (i + int(elapsed * 32)) % 17 == 0:
                    c = KITTY_PURPLE
                pixels[i] = scale(c, (0.35 + 0.65 * wave) * hit * b)
            for d in range(-12, 13):
                idx = pitch_pos + d
                if 0 <= idx < n:
                    pixels[idx] = add_rgb(pixels[idx], scale(SNOW, (1.0 - abs(d) / 13.0) * attack * b))

        elif eff == "heart_starlight":
            trail_decay = 0.88
            # Warm pulsing rose-pink heart glow at center + gentle golden Kittydale stars!
            center = n // 2
            heartbeat = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(elapsed * 3.2)) ** 2.0
            for i in range(n):
                d = abs(i - center)
                if d < 65:
                    f = (1.0 - d / 65.0) ** 1.7 * heartbeat
                    c = lerp(VIOLET, ROSE_HEART, 1.0 - d / 65.0)
                    pixels[i] = scale(c, (0.20 + 0.80 * f) * b)
                else:
                    tw = 0.15 + 0.70 * (0.5 + 0.5 * math.sin(elapsed * 2.8 * self.rates[i] + self.phases[i])) ** 2.4
                    c = WARM_GOLD if (i % 7 == 0) else SNOW
                    pixels[i] = scale(c, tw * 0.45 * b)

        elif eff == "aurora_kittydale":
            trail_decay = 0.86
            for i in range(n):
                x = i / max(1, n)
                c1 = 0.5 + 0.5 * math.sin(x * 8.5 + elapsed * 1.3)
                c2 = 0.5 + 0.5 * math.sin(x * 16.0 - elapsed * 1.0 + 1.4)
                col = lerp(DEEP_PURPLE, ROSE_HEART, c1)
                col = lerp(col, BITSY_TEAL, c2 * 0.65)
                pixels[i] = scale(col, (0.28 + 0.72 * c1) * b)
                if i % 15 == 0:
                    star = (0.5 + 0.5 * math.sin(elapsed * 4.5 + self.phases[i])) ** 3.0
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, star * 0.75 * b))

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

        elif eff == "whole_strip_snap":
            trail_decay = 0.68
            hit = 0.68 + 0.32 * attack
            for i in range(n):
                wave = 0.70 + 0.30 * math.sin(i * 0.12 - elapsed * 11.0)
                if (i + int(elapsed * 28)) % 14 == 0:
                    pixels[i] = scale(SNOW, hit * b)
                else:
                    pixels[i] = scale(lerp(primary, accent, 0.3 * (0.5 + 0.5 * math.sin(i * 0.05 + elapsed * 4.0))), hit * wave * b)

        elif eff == "supurr_charge_rise":
            trail_decay = 0.78
            # Supurr-charge rising symmetrically from Bottom -> UP Left & Right -> Top!
            rise_y = -1.0 + 2.0 * (0.15 + 0.85 * (progress ** 0.85))
            for i in range(n):
                y = self.geom.y[i]
                if y <= rise_y:
                    shimmer = 0.62 + 0.38 * math.sin((y + 1.0) * 14.0 - elapsed * 14.0)
                    edge = max(0.0, 1.0 - abs(rise_y - y) / 0.25)
                    c = SNOW if (i % 7 == 0 or edge > 0.4) else lerp(GINNY_PINK, SPARKS_YELLOW, (y + 1.0) * 0.5)
                    pixels[i] = scale(c, min(1.0, shimmer + edge * 0.5) * b)
                else:
                    pixels[i] = scale(self.canvas[i], 0.26 * b)

        elif eff == "fireworks_starburst":
            trail_decay = 0.82
            for i in range(0, n, 12):
                tw = (0.5 + 0.5 * math.sin(elapsed * 4.2 + self.phases[i])) ** 3.0
                pixels[i] = scale(WARM_GOLD, tw * 0.22 * b)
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


def _start_audio_process(audio_backend, audio_pin, pdm_gain):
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
            "pw-play", "--raw", "--rate", str(SAMPLE_RATE),
            "--channels", "1", "--format", "s16", "-",
        ]
        env = os.environ.copy()
        sudo_user = os.environ.get("SUDO_USER")
        sudo_uid = os.environ.get("SUDO_UID")
        if os.geteuid() == 0 and sudo_user and sudo_uid:
            env["XDG_RUNTIME_DIR"] = f"/run/user/{sudo_uid}"
            cmd = ["sudo", "-u", sudo_user, f"XDG_RUNTIME_DIR=/run/user/{sudo_uid}", *cmd]
        else:
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    if audio_backend == "aplay":
        return subprocess.Popen(
            ["aplay", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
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
    volume=100.0,
):
    """Synthesize and play one SuperKitties song with synchronized audio + 277 LEDs."""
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

    if audio_backend in ("pw-play", "aplay") and volume < 99.5:
        import numpy as np
        arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
        arr *= max(0.01, min(1.0, volume / 100.0))
        pcm_bytes = np.clip(arr, -32768, 32767).astype("<i2").tobytes()

    starts = [ev["start"] for ev in timeline]
    renderer.reset_for_song(song.get("palette", "superkitties"), song_num=song_num)

    strip.clear()
    strip.show()

    print(
        f"\n[{song_num}/{total_songs}] {song['title']} "
        f"({total_s:.0f}s | {song['voice']} | {song['bpm']:.0f} BPM | arc: {renderer.reveal_style})",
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


def _order_superkitties_tracks(tracks):
    """Order real MP3 tracks like a real SuperKitties concert (Theme first, Call second, etc.)."""
    priority_keywords = (
        "theme song",
        "super kitty call",
        "superkitty call",
        "paws out",
        "oopsie kitty",
        "su-purr charge",
        "supurr charge",
    )

    def _sort_key(path):
        name = os.path.basename(path).lower()
        for rank, kw in enumerate(priority_keywords):
            if kw in name:
                return (rank, name)
        return (len(priority_keywords), name)

    return sorted(tracks, key=_sort_key)


def _palette_for_track(path):
    """Pick a character-matched SuperKitties palette based on the MP3 filename."""
    name = os.path.basename(path).lower()
    if "paws out" in name or "ginny" in name:
        return [GINNY_PINK, (255, 70, 185), SPARKS_YELLOW, KITTY_PURPLE]
    if "oopsie" in name or "bitsy" in name:
        return [BITSY_TEAL, (0, 175, 255), GINNY_PINK, SPARKS_YELLOW]
    if "call" in name:
        return [GINNY_PINK, BITSY_TEAL, KITTY_PURPLE, SPARKS_YELLOW]
    if "heart" in name or "home" in name:
        return [GINNY_PINK, WARM_GOLD, (255, 85, 160), KITTY_PURPLE]
    if "burglar" in name or "cheese" in name:
        return [LIME_LAB, CHEDDAR_GOLD, KITTY_PURPLE, GINNY_PINK]
    if "seed" in name:
        return [LIME_LAB, BITSY_TEAL, SPARKS_YELLOW, BUDDY_ORANGE]
    # Default 4-Kitty Hero Squad palette (Ginny, Sparks, Buddy, Bitsy)
    return [GINNY_PINK, SPARKS_YELLOW, BUDDY_ORANGE, BITSY_TEAL]


NON_SUPERKITTIES_KEYWORDS = (
    "mario", "bowser", "peaches", "luigi", "yoshi", "koopa", "starman",
    "christmas", "jingle bell", "feliz navidad", "snowman", "happy xmas",
    "war is over", "mccartney", "andy williams", "burl ives", "band aid",
    "bubl", "mistletoe", "santa tell me", "underneath the tree", "compilation",
)


def _discover_mp3_tracks(mp3_dir=None, shuffle=False):
    from christmas_pop_spectacular import _default_mp3_dirs
    candidates = [mp3_dir] if mp3_dir else list(_default_mp3_dirs())
    seen = set()
    tracks = []
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            for p in collect_tracks([candidate], shuffle=False):
                real = os.path.realpath(p)
                if real in seen:
                    continue
                if not any(kw in os.path.basename(p).lower() for kw in NON_SUPERKITTIES_KEYWORDS):
                    seen.add(real)
                    tracks.append(p)
    if not tracks:
        return []
    if shuffle:
        random.shuffle(tracks)
        return tracks
    return _order_superkitties_tracks(tracks)


def main():
    parser = argparse.ArgumentParser(
        description="SuperKitties Light & Music Spectacular (uses real MP3s in ./mp3 or ~/Music when present)."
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
        help="Play just one song by 1-based track number instead of the full show",
    )
    parser.add_argument(
        "--preview",
        type=float,
        default=None,
        help="Preview mode: play only this many seconds of each synth song",
    )
    parser.add_argument(
        "--mp3-dir",
        default=None,
        help="Directory of MP3/audio files (auto-checks ./mp3 and ~/Music by default)",
    )
    parser.add_argument(
        "--shuffle",
        action="store_true",
        help="Shuffle MP3 track order",
    )
    parser.add_argument(
        "--synth",
        action="store_true",
        help="Force built-in synthesizer mode instead of MP3 playback",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Loop the SuperKitties spectacular continuously until Ctrl+C",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Run synchronized light show silently without audio playback",
    )
    parser.add_argument(
        "--cast",
        default=None,
        help="Stream music to a Google Home Mini or Cast Speaker Group by name",
    )
    args = parser.parse_args()

    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (1 <= args.brightness <= 100):
        parser.error("--brightness must be between 1 and 100")

    if args.no_audio:
        audio_backend = "none"
    elif args.cast:
        audio_backend = "cast"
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

    mp3_tracks = [] if args.synth else _discover_mp3_tracks(args.mp3_dir, shuffle=args.shuffle)
    use_mp3 = len(mp3_tracks) > 0

    if args.song is not None:
        max_n = len(mp3_tracks) if use_mp3 else len(SUPERKITTIES_SONGS)
        if not (1 <= args.song <= max_n):
            parser.error(f"--song must be between 1 and {max_n}")

    stop_flag = {"stop": False}

    def _on_sig(signum, frame):
        stop_flag["stop"] = True

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    pdm_gain = volume_to_pdm_gain(args.volume)
    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = SuperKittiesRenderer(args.num_leds, brightness=args.brightness / 100.0)
    cast_player = None
    if args.cast and use_mp3:
        from cast_audio import CastTrackPlayer
        cast_player = CastTrackPlayer(args.cast, volume=args.volume if args.volume != 100.0 else 65.0)

    print("=" * 68)
    print("  SUPERKITTIES LIGHT & MUSIC SPECTACULAR — MEOW!")
    print("=" * 68)
    print(
        f"  LEDs:  GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)"
    )
    if cast_player is not None:
        audio_desc = f"Google Cast -> {args.cast} @ volume {int(cast_player.volume * 100)}%"
    elif audio_backend == "pio":
        audio_desc = f"GPIO{args.audio_pin} 4 MHz DMA PDM @ volume {args.volume:.0f}/100 (gain {pdm_gain:.2f})"
    elif audio_backend == "gpio-pdm":
        audio_desc = f"GPIO{args.audio_pin} (pin 40) 1.92 MHz HW PCM PDM @ volume {args.volume:.0f}/100 (gain {pdm_gain:.2f})"
    elif audio_backend in ("pw-play", "aplay"):
        audio_desc = f"{audio_backend} (HDMI/Bluetooth/USB) @ volume {args.volume:.0f}/100"
    else:
        audio_desc = "silent (--no-audio / no audio backend)"
    print(f"  Audio: {audio_desc}")
    if use_mp3:
        src_dir = os.path.dirname(mp3_tracks[0])
        print(f"  Mode:  REAL MP3 DP Beat-1 Show ({len(mp3_tracks)} tracks from {src_dir})")
    else:
        print(f"  Mode:  Built-in Synthesizer ({len(SUPERKITTIES_SONGS)} songs)")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 68, flush=True)

    try:
        if use_mp3:
            import numpy as np
            from christmas_pop_spectacular import (
                AUDIO_LATENCY_S,
                _start_audio_process_safe,
                _stop_audio_process,
                analyze_track_complete,
            )
            tracks = [mp3_tracks[args.song - 1]] if args.song is not None else mp3_tracks
            beat_renderer = WindowBeatRenderer(
                args.num_leds,
                palette=[GINNY_PINK, SPARKS_YELLOW, BUDDY_ORANGE, BITSY_TEAL],
                brightness=args.brightness / 100.0,
            )

            def _prep_sk(path, min_s=1.4):
                res = {"data": None, "err": None}

                def _w():
                    try:
                        pcm = decode_audio_ffmpeg(path)
                        an = analyze_track_complete(pcm, meter_hint=4, fps=AUDIO_FPS)
                        if audio_backend in ("pw-play", "aplay") and args.volume < 99.5:
                            arr = np.frombuffer(pcm, dtype="<i2").astype(np.float32) * max(0.01, min(1.0, args.volume / 100.0))
                            pb = np.clip(arr, -32768, 32767).astype("<i2").tobytes()
                            del pcm
                        else:
                            pb = pcm
                        res["data"] = {"path": path, "title": os.path.splitext(os.path.basename(path))[0], "an": an, "pb": pb}
                    except Exception as exc:
                        res["err"] = exc

                th = threading.Thread(target=_w, daemon=True)
                th.start()
                t0 = time.monotonic()
                while not stop_flag["stop"] and (th.is_alive() or (time.monotonic() - t0) < min_s):
                    el = (time.monotonic() - t0) % 1.8
                    renderer.render_interlude(strip, el, 1.8)
                    time.sleep(0.02)
                th.join(timeout=0.5)
                if res["err"] is not None:
                    print(f"  Skipping {os.path.basename(path)}: {res['err']}", file=sys.stderr, flush=True)
                    return None
                return res["data"]

            while not stop_flag["stop"]:
                for idx, path in enumerate(tracks, 1):
                    if stop_flag["stop"]:
                        break
                    data = _prep_sk(path, min_s=0.6 if idx == 1 else 1.5)
                    if data is None or stop_flag["stop"]:
                        continue
                    an = data["an"]
                    total_s = min(an["total_s"], float(args.preview)) if args.preview is not None else an["total_s"]
                    print(f"\n[{idx}/{len(tracks)}] {data['title']}", flush=True)
                    print(
                        f"  DP Grid: {an['bpm']:.2f} BPM | {an['beats_per_bar']}/4 | "
                        f"Tonic: {an['tonic_name']} {an['key_mode']} | Beat-1 @ {an['first_beat1_s']:.2f}s",
                        flush=True,
                    )
                    beat_renderer.palette = _palette_for_track(path)
                    beat_renderer.reset()
                    proc, feeder = None, None
                    if cast_player is not None:
                        print(f"  Casting to Google Home: {cast_player.device_name}...", flush=True)
                        cast_player.start_track(path, title=data["title"])
                        t0 = time.monotonic()
                    else:
                        proc = _start_audio_process_safe(audio_backend, args.audio_pin, pdm_gain)

                        def _feed():
                            if proc is None or proc.stdin is None:
                                return
                            try:
                                proc.stdin.write(data["pb"])
                                proc.stdin.close()
                            except (BrokenPipeError, OSError):
                                pass

                        feeder = threading.Thread(target=_feed, daemon=True)
                        t0 = time.monotonic()
                        feeder.start()

                    last_t = t0
                    last_dp = -1
                    bt_arr = an["beat_times"]
                    n_frames = len(an["energy"])
                    lat_s = AUDIO_LATENCY_S.get(audio_backend, 0.0)
                    early = False
                    try:
                        while not stop_flag["stop"]:
                            now = time.monotonic()
                            if cast_player is not None:
                                if cast_player.is_finished():
                                    break
                                elapsed = cast_player.get_elapsed()
                            else:
                                elapsed = (now - t0) - lat_s
                            if elapsed >= total_s:
                                break
                            if elapsed < 0.0:
                                time.sleep(0.005)
                                continue
                            dt = max(0.001, min(0.1, now - last_t))
                            last_t = now
                            f_idx = min(n_frames - 1, int(elapsed * an["fps"]))
                            dp_k = bisect.bisect_right(bt_arr, elapsed) - 1
                            is_beat = dp_k > last_dp and dp_k >= 0
                            if is_beat:
                                last_dp = dp_k
                            beat_renderer.render(
                                strip, elapsed, dt,
                                float(an["bass"][f_idx]), float(an["mid"][f_idx]),
                                float(an["high"][f_idx]), float(an["energy"][f_idx]),
                                is_beat,
                            )
                            slp = (1.0 / AUDIO_FPS) - (time.monotonic() - now)
                            if slp > 0.002:
                                time.sleep(slp)
                        early = stop_flag["stop"]
                    except KeyboardInterrupt:
                        stop_flag["stop"] = True
                        early = True
                        raise
                    finally:
                        if cast_player is not None:
                            cast_player.stop_track()
                        _stop_audio_process(proc, immediate=early)
                        if feeder is not None:
                            feeder.join(timeout=0.5)
                    del data
                if not args.loop:
                    break
        else:
            playlist = (
                [SUPERKITTIES_SONGS[args.song - 1]]
                if args.song is not None
                else list(SUPERKITTIES_SONGS)
            )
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
        print("\nSuperKitties Spectacular complete! Paws out, claws out — MEOW!", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nShow stopped.", flush=True)
    finally:
        if cast_player is not None:
            cast_player.close()
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
