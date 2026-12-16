#!/usr/bin/env python3
"""Interactive WS2812B playground for kids.

Controls while the program is running:
  a-z            choose a lowercase pattern (26 patterns!)
  A-Z (Shift)    choose an uppercase pattern (26 more patterns! 52 total!)
  Enter          cycle to the next pattern
  1-9, 0         choose a single LED color (1 red .. 9 pink, 0 white)
  F1-F12         choose a color palette (Rainbow, Cool, Warm, Pastel, etc.)
  + / -          faster / slower (speeds 11-14 engage turbo stepping)
  PgUp / PgDn    brighter / dimmer (10%-100%; ] / [ also work)
  Space          pause / resume the current pattern
  Ctrl           turn off all LEDs & pause; press Ctrl again to turn back on & resume
  Left/Right     stop the pattern and shift all lit LEDs left or right
  Up/Down        cycle through colors
  Ctrl+C         quit

Reads both terminal input (stdin, including Kitty/xterm modifyOtherKeys for
standalone Ctrl) and Linux /dev/input/event* keyboard devices (so Left/Right
Ctrl and all keys work even when running headless or as a background startup
service).

Power safety: the strip is powered from an external 5V 15A supply, and
WS2812BStrip enforces a 12A software current cap so all 277 LEDs can light
safely without overloading the supply.
"""

import argparse
import colorsys
import fcntl
import glob
import math
import os
import random
import select
import signal
import struct
import sys
import termios
import time
import tty

from first_led_red import (
    GPIO_PIN,
    MAX_CURRENT_MA,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)

COLOR_KEYS = "1234567890"
COLOR_NAMES = [
    "red",
    "orange",
    "yellow",
    "green",
    "cyan",
    "blue",
    "purple",
    "magenta",
    "pink",
    "white",
]
COLORS = [
    (255, 0, 0),      # 1: red
    (255, 42, 0),     # 2: orange (gamma-tuned for WS2812B so it doesn't look yellow)
    (255, 130, 0),    # 3: yellow (reduced green so it doesn't look greenish on WS2812B)
    (0, 255, 0),      # 4: green
    (0, 255, 255),    # 5: cyan
    (0, 0, 255),      # 6: blue
    (128, 0, 255),    # 7: purple
    (255, 0, 255),    # 8: magenta
    (255, 105, 180),  # 9: pink
    (255, 255, 255),  # 0: white
]

PALETTES = {
    "F1": (
        "Rainbow",
        [
            (255, 0, 0),
            (255, 42, 0),
            (255, 130, 0),
            (0, 255, 0),
            (0, 255, 255),
            (0, 0, 255),
            (148, 0, 211),
        ],
    ),
    "F2": (
        "Cool",
        [
            (0, 255, 255),
            (0, 180, 255),
            (0, 80, 255),
            (80, 0, 255),
            (0, 255, 160),
        ],
    ),
    "F3": (
        "Warm",
        [
            (255, 0, 0),
            (255, 24, 0),
            (255, 48, 0),
            (255, 160, 0),
            (255, 30, 60),
        ],
    ),
    "F4": (
        "Pastel",
        [
            (255, 150, 180),
            (255, 210, 140),
            (160, 255, 180),
            (150, 220, 255),
            (200, 160, 255),
        ],
    ),
    "F5": (
        "Ocean",
        [
            (0, 40, 180),
            (0, 110, 255),
            (0, 200, 220),
            (0, 255, 180),
            (140, 240, 255),
        ],
    ),
    "F6": (
        "Forest",
        [
            (0, 160, 0),
            (50, 220, 30),
            (140, 255, 0),
            (0, 200, 90),
            (200, 240, 60),
        ],
    ),
    "F7": (
        "Sunset",
        [
            (255, 30, 0),
            (255, 90, 0),
            (255, 170, 0),
            (255, 0, 100),
            (160, 0, 180),
        ],
    ),
    "F8": (
        "Neon",
        [
            (255, 0, 128),
            (57, 255, 20),
            (0, 255, 255),
            (255, 130, 0),
            (180, 0, 255),
        ],
    ),
    "F9": (
        "Candy",
        [
            (255, 40, 140),
            (255, 130, 200),
            (0, 230, 255),
            (255, 230, 50),
            (190, 90, 255),
        ],
    ),
    "F10": (
        "Fire",
        [
            (255, 0, 0),
            (255, 45, 0),
            (255, 100, 0),
            (255, 165, 0),
            (255, 230, 60),
        ],
    ),
    "F11": (
        "Ice",
        [
            (255, 255, 255),
            (180, 235, 255),
            (90, 200, 255),
            (0, 140, 255),
            (130, 170, 255),
        ],
    ),
    "F12": (
        "Galaxy",
        [
            (110, 0, 255),
            (200, 0, 255),
            (255, 0, 130),
            (0, 80, 255),
            (220, 180, 255),
        ],
    ),
}

# Speeds 1..10 adjust the frame delay (1 = slowest, 10 = zero added delay).
# Speeds 11..14 engage turbo stepping (2, 4, 7, 10 LEDs/frame) at zero delay.
MIN_SPEED = 1
MAX_BASE_SPEED = 10
MAX_SPEED = 14
TURBO_STEPS = (2, 4, 7, 10)
BASE_INTERVAL = 0.25  # seconds per frame at speed 1

# User brightness control (10%..100% in 10% steps)
MIN_BRIGHTNESS = 10
MAX_BRIGHTNESS = 100
DEFAULT_BRIGHTNESS = 70
BRIGHTNESS_STEP = 10


def scale(color, factor):
    """Return a brightness-scaled copy of an RGB color."""
    return tuple(
        max(0, min(255, int(round(channel * factor)))) for channel in color
    )


def lerp_color(color_a, color_b, t):
    """Linearly interpolate between two RGB colors."""
    return tuple(
        max(0, min(255, int(round(a + (b - a) * t))))
        for a, b in zip(color_a, color_b)
    )


def sample_palette(palette_colors, position):
    """Sample a smooth color from a palette list at normalized position."""
    count = len(palette_colors)
    if count == 0:
        return (255, 0, 0)
    if count == 1:
        return palette_colors[0]
    pos = (position % 1.0) * count
    index = int(pos) % count
    frac = pos - int(pos)
    return lerp_color(
        palette_colors[index], palette_colors[(index + 1) % count], frac
    )


def pingpong(step, span):
    """Move from 0 to span and back, without repeating the endpoints."""
    if span <= 0:
        return 0
    period = 2 * span
    position = step % period
    if position > span:
        position = period - position
    return position


def interval_for_speed(speed):
    """Frame interval in seconds. Speeds >= 10 run with 0 extra delay."""
    if speed >= MAX_BASE_SPEED:
        return 0.0
    return BASE_INTERVAL * (MAX_BASE_SPEED - speed) / (MAX_BASE_SPEED - 1)


def step_size_for_speed(speed):
    """Return the step size for the current speed setting."""
    if speed <= MAX_BASE_SPEED:
        return 1
    idx = min(len(TURBO_STEPS) - 1, speed - MAX_BASE_SPEED - 1)
    return TURBO_STEPS[idx]


def expand_block(position, length, color, num_leds):
    """Expand a single pixel at `position` into a block of `length` LEDs."""
    count = max(1, min(length, num_leds))
    return [((position + i) % num_leds, color) for i in range(count)]


class Pattern:
    key = "?"
    name = "Pattern"
    supports_step = True

    def reset(self, num_leds):
        """Called when this pattern is selected."""

    def render(self, step, color, num_leds, step_size=1):
        raise NotImplementedError


class ArcadePattern(Pattern):
    key = "a"
    name = "Arcade"

    def render(self, step, color, num_leds, step_size=1):
        # Classic arcade pac-chaser gobbling glowing pellets across the strip
        head = step % num_leds
        entries = []
        pellet_spacing = 10
        for pos in range(0, num_leds, pellet_spacing):
            dist_ahead = (pos - head) % num_leds
            # Pellets behind the chaser (within 40 LEDs) have been eaten
            if 2 <= dist_ahead <= max(2, num_leds - 40):
                pulse = 0.7 if ((step // 3 + pos) % 2 == 0) else 0.35
                entries.append((pos, scale(color, pulse)))
                if pos + 1 < num_leds:
                    entries.append((pos + 1, scale(color, pulse * 0.5)))
        # Bright 8-LED chaser with fading tail
        chaser_len = min(8, num_leds)
        for i in range(chaser_len):
            factor = 1.0 - (i / chaser_len) * 0.75
            entries.append(((head - i) % num_leds, scale(color, factor)))
        return entries


class Bouncer(Pattern):
    key = "b"
    name = "Bouncer"

    def render(self, step, color, num_leds, step_size=1):
        # Big glowing 18-LED bar bouncing back and forth with soft feathered edges
        width = min(18, num_leds)
        span = max(0, num_leds - width)
        start = pingpong(step, span)
        entries = []
        for i in range(width):
            edge = min(i, width - 1 - i)
            factor = min(1.0, 0.25 + edge * 0.25)
            entries.append((start + i, scale(color, factor)))
        return entries


class Caterpillar(Pattern):
    key = "c"
    name = "Caterpillar"

    def __init__(self):
        self.frame = 0

    def reset(self, num_leds):
        self.frame = 0

    def render(self, step, color, num_leds, step_size=1):
        # Long segmented caterpillar inching along the strip
        head = step % num_leds
        wave = 0.5 + 0.5 * math.sin(self.frame * 0.28)
        self.frame += 1
        length = min(num_leds, int(round(18 + wave * 22)))
        entries = []
        for i in range(length):
            # Segmented stripes along the body
            stripe = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(i * 0.9))
            taper = 1.0 - 0.5 * (i / max(1, length))
            entries.append(
                ((head - i) % num_leds, scale(color, stripe * taper))
            )
        return entries


class Dash(Pattern):
    key = "d"
    name = "Dash"

    def render(self, step, color, num_leds, step_size=1):
        # 5 high-speed racing light streaks zooming across the full strip
        racers = 5
        streak_len = min(16, max(1, num_leds // 10))
        entries = []
        for r in range(racers):
            head = (step * 2 + (r * num_leds) // racers) % num_leds
            for i in range(streak_len):
                factor = (1.0 - i / streak_len) ** 1.6
                entries.append(((head - i) % num_leds, scale(color, factor)))
        return entries


class Echo(Pattern):
    key = "e"
    name = "Echo"

    def render(self, step, color, num_leds, step_size=1):
        # Bouncing pulse with 8 spaced echoing afterimages across the strip
        lead = pingpong(step, num_leds - 1)
        spacing = max(8, num_leds // 25)
        entries = []
        for echo_idx in range(8):
            strength = 0.78 ** echo_idx
            center = (lead - echo_idx * spacing) % num_leds
            for offset, falloff in ((-2, 0.25), (-1, 0.65), (0, 1.0), (1, 0.65), (2, 0.25)):
                entries.append(
                    ((center + offset) % num_leds, scale(color, strength * falloff))
                )
        return entries


class Fireflies(Pattern):
    key = "f"
    name = "Fireflies"

    def __init__(self):
        self.rng = random.Random()
        self.slots = []

    def _new_drift(self):
        return self.rng.choice((-1, 1)) * self.rng.uniform(0.15, 0.65)

    def reset(self, num_leds):
        count = min(30, max(5, num_leds // 10))
        self.slots = []
        for _ in range(count):
            self.slots.append(
                {
                    "position": self.rng.uniform(0, num_leds),
                    "phase": self.rng.random(),
                    "rate": self.rng.uniform(0.02, 0.055),
                    "drift": self._new_drift(),
                }
            )

    def render(self, step, color, num_leds, step_size=1):
        if not self.slots:
            self.reset(num_leds)
        entries = []
        for slot in self.slots:
            slot["phase"] += slot["rate"] * min(step_size, 4)
            if slot["phase"] >= 1.0:
                slot["phase"] %= 1.0
                slot["drift"] = self._new_drift()
            slot["position"] = (
                slot["position"] + slot["drift"] * min(step_size, 4)
            ) % num_leds
            brightness = 0.08 + 0.92 * math.sin(math.pi * slot["phase"])
            pos = int(slot["position"]) % num_leds
            entries.append((pos, scale(color, brightness)))
            entries.append(((pos - 1) % num_leds, scale(color, brightness * 0.35)))
            entries.append(((pos + 1) % num_leds, scale(color, brightness * 0.35)))
        return entries


class Gallop(Pattern):
    key = "g"
    name = "Gallop"

    def render(self, step, color, num_leds, step_size=1):
        # Herd of 3 galloping light horses charging down the strip in cadence
        cycle = step // 4
        phase = step % 4
        offsets = (0, 2, 5, 5)
        stride = cycle * 6 + offsets[phase]
        entries = []
        for horse in range(3):
            head = (stride + (horse * num_leds) // 3) % num_leds
            for i in range(12):
                factor = (1.0 - i / 12.0) ** 1.4
                entries.append(((head - i) % num_leds, scale(color, factor)))
        return entries


class Heartbeat(Pattern):
    key = "h"
    name = "Heartbeat"

    def render(self, step, color, num_leds, step_size=1):
        # 4-sided lub-dub pulse radiating outward from all 4 window corners
        geom = get_window_geometry(num_leds)
        phase = step % 32
        if phase < 3:
            pulse = 1.0
            reach = (phase + 1) / 3.0
        elif phase < 6:
            pulse = 0.35
            reach = 1.0
        elif phase < 9:
            pulse = 0.9
            reach = (phase - 5) / 3.0
        elif phase < 15:
            pulse = max(0.12, 0.85 * (1.0 - (phase - 8) / 7.0))
            reach = 1.0
        else:
            pulse = 0.1
            reach = 1.0
        entries = []
        for i in range(num_leds):
            # Normalized distance from nearest corner (0 at corner, 1 at side center)
            dist = min(1.0, geom.corner_dist[i])
            if dist <= reach:
                falloff = max(0.08, 1.0 - 0.75 * dist)
                entries.append((i, scale(color, pulse * falloff)))
            else:
                entries.append((i, scale(color, 0.06)))
        return entries


class Inchworm(Pattern):
    key = "i"
    name = "Inchworm"

    def render(self, step, color, num_leds, step_size=1):
        # 3 inchworms stretching out and pulling their tails forward in formation
        cycle = step // 16
        phase = step % 16
        max_len = min(28, max(4, num_leds // 8))
        min_len = min(8, max(2, max_len // 3))
        span_len = max(1, max_len - min_len)
        entries = []
        for w in range(3):
            base = (cycle * span_len + (w * num_leds) // 3) % num_leds
            if phase < 8:
                length = min_len + (span_len * phase) // 7
                start = base
            else:
                shift = (span_len * (phase - 7)) // 8
                length = max(min_len, max_len - shift)
                start = (base + shift) % num_leds
            for i in range(length):
                factor = 0.55 + 0.45 * (i / max(1, length - 1))
                entries.append(((start + i) % num_leds, scale(color, factor)))
        return entries


class Juggle(Pattern):
    key = "j"
    name = "Juggle"

    def render(self, step, color, num_leds, step_size=1):
        # 8 glowing balls juggled out of phase around the window perimeter
        entries = []
        for i in range(8):
            speed_mult = 1 + (i % 4)
            position = pingpong(
                step * speed_mult + (i * num_leds) // 8, num_leds - 1
            )
            base_bright = 1.0 - (i % 3) * 0.15
            for offset, falloff in ((-2, 0.2), (-1, 0.6), (0, 1.0), (1, 0.6), (2, 0.2)):
                idx = position + offset
                if 0 <= idx < num_leds:
                    entries.append((idx, scale(color, base_bright * falloff)))
        return entries


class Kaleidoscope(Pattern):
    key = "k"
    name = "Kaleidoscope"

    def render(self, step, color, num_leds, step_size=1):
        # True 4-sided window kaleidoscope: mirrored symmetrically on all 4 sides
        geom = get_window_geometry(num_leds)
        entries = []
        for side in geom.sides_cw:
            slen = len(side)
            half = max(1, (slen + 1) // 2)
            for k in range(half):
                norm = k / half
                w1 = 0.5 + 0.5 * math.sin(norm * 10.0 - step * 0.14)
                w2 = 0.5 + 0.5 * math.sin(norm * 6.5 + step * 0.09)
                brightness = (w1 * w2) ** 1.15
                if brightness > 0.06:
                    rgb = scale(color, brightness)
                    entries.append((side[k], rgb))
                    entries.append((side[slen - 1 - k], rgb))
        return entries


class Lighthouse(Pattern):
    key = "l"
    name = "Lighthouse"

    def render(self, step, color, num_leds, step_size=1):
        # 360-degree rotating 2D searchlight beam sweeping clockwise around the window
        geom = get_window_geometry(num_leds)
        beam_angle = (step * 0.065) % (2.0 * math.pi)
        entries = []
        for i in range(num_leds):
            diff = abs(geom.angle[i] - beam_angle)
            if diff > math.pi:
                diff = 2.0 * math.pi - diff
            # Primary bright beam + softer opposite counter-beam
            primary = max(0.0, math.cos(min(math.pi * 0.5, diff * 2.4))) ** 2.6
            opp_diff = abs(math.pi - diff)
            secondary = 0.35 * (max(0.0, math.cos(min(math.pi * 0.5, opp_diff * 3.0))) ** 2.6)
            factor = max(primary, secondary)
            if factor > 0.03:
                entries.append((i, scale(color, factor)))
        return entries


class Meteor(Pattern):
    key = "m"
    name = "Meteor"

    def render(self, step, color, num_leds, step_size=1):
        # 3 blazing meteors with long 40-LED exponential fading tails
        tail_len = min(40, max(5, num_leds // 6))
        entries = []
        for m in range(3):
            head = (step + (m * num_leds) // 3) % num_leds
            for offset in range(tail_len):
                factor = 0.89 ** offset
                entries.append(((head - offset) % num_leds, scale(color, factor)))
        return entries


class Nova(Pattern):
    key = "n"
    name = "Nova"

    def render(self, step, color, num_leds, step_size=1):
        # 4-corner supernova blasting shockwaves inward along every side of the window
        geom = get_window_geometry(num_leds)
        entries = []
        core_pulse = 0.6 + 0.4 * math.sin(step * 0.3)
        for side in geom.sides_cw:
            slen = len(side)
            half = max(1, slen // 2)
            # Pulsing corner stars at both ends of each side
            for d in range(min(4, half)):
                falloff = 1.0 - d * 0.22
                c = scale(color, core_pulse * falloff)
                entries.append((side[d], c))
                entries.append((side[slen - 1 - d], c))
            # 2 concentric shockwave rings racing from corners to side midpoint
            for ring in range(2):
                radius = (step + (ring * half) // 2) % half
                fade = max(0.2, 1.0 - (radius / half) * 0.8)
                for dr, f in ((-2, 0.3), (-1, 0.75), (0, 1.0), (1, 0.7), (2, 0.25)):
                    p = radius + dr
                    if 0 <= p < half:
                        c = scale(color, fade * f)
                        entries.append((side[p], c))
                        entries.append((side[slen - 1 - p], c))
        return entries


class Orbit(Pattern):
    key = "o"
    name = "Orbit"

    def render(self, step, color, num_leds, step_size=1):
        # 12 orbiting satellites with soft 5-LED trails spinning around the strip
        satellites = 12
        base = (step * 2) % num_leds
        entries = []
        for i in range(satellites):
            head = (base + (i * num_leds) // satellites) % num_leds
            bright = 1.0 if i % 2 == 0 else 0.6
            for t in range(5):
                entries.append(
                    ((head - t) % num_leds, scale(color, bright * (0.65 ** t)))
                )
        return entries


class Prism(Pattern):
    key = "p"
    name = "Prism"

    def render(self, step, color, num_leds, step_size=1):
        # Full-strip flowing rainbow/hue-shifted spectrum ribbon covering all LEDs
        red, green, blue = color
        hue, saturation, value = colorsys.rgb_to_hsv(
            red / 255.0, green / 255.0, blue / 255.0
        )
        entries = []
        for i in range(num_leds):
            if saturation < 0.05:
                # White selected: flowing silky shimmer wave
                wave = 0.25 + 0.75 * (
                    0.5 + 0.5 * math.sin((i / max(1, num_leds)) * 6 * math.pi - step * 0.15)
                )
                rgb = scale(color, wave)
            else:
                shifted = (hue + (i / max(1, num_leds)) + step * 0.008) % 1.0
                r, g, b = colorsys.hsv_to_rgb(shifted, saturation, value)
                rgb = (
                    int(round(r * 255)),
                    int(round(g * 255)),
                    int(round(b * 255)),
                )
            entries.append((i, rgb))
        return entries


class Quantum(Pattern):
    key = "q"
    name = "Quantum"

    def __init__(self):
        self.rng = random.Random()
        self.particles = []

    def reset(self, num_leds):
        count = min(30, max(5, num_leds // 10))
        self.particles = [self.rng.randrange(num_leds) for _ in range(count)]

    def render(self, step, color, num_leds, step_size=1):
        # 30 quantum particles teleporting and flickering across the strip
        if not self.particles:
            self.reset(num_leds)
        jumps = min(len(self.particles), max(2, step_size * 2))
        for _ in range(jumps):
            idx = self.rng.randrange(len(self.particles))
            self.particles[idx] = self.rng.randrange(num_leds)
        entries = []
        for i, pos in enumerate(self.particles):
            bright = 0.4 + 0.6 * ((i % 5) / 4.0)
            entries.append((pos, scale(color, bright)))
            entries.append(((pos - 1) % num_leds, scale(color, bright * 0.3)))
            entries.append(((pos + 1) % num_leds, scale(color, bright * 0.3)))
        return entries


class Runner(Pattern):
    key = "r"
    name = "Runner"

    def render(self, step, color, num_leds, step_size=1):
        # Fast-moving train of glowing 12-LED cars chasing around the strip
        cars = 6
        car_len = min(12, max(2, num_leds // 20))
        entries = []
        for c in range(cars):
            start = (step + (c * num_leds) // cars) % num_leds
            for i in range(car_len):
                factor = 0.3 + 0.7 * (i / max(1, car_len - 1))
                entries.append(((start + i) % num_leds, scale(color, factor)))
        return entries


class Sparkle(Pattern):
    key = "s"
    name = "Sparkle"

    def __init__(self):
        self.rng = random.Random()
        self.slots = []

    def _spawn(self, num_leds):
        return [self.rng.randrange(num_leds), self.rng.randint(8, 22), 0]

    def reset(self, num_leds):
        count = min(45, max(8, num_leds // 7))
        self.slots = [self._spawn(num_leds) for _ in range(count)]
        # Stagger initial ages so they don't all pop in unison
        for slot in self.slots:
            slot[2] = self.rng.randrange(slot[1])

    def render(self, step, color, num_leds, step_size=1):
        if not self.slots:
            self.reset(num_leds)
        entries = []
        for slot in self.slots:
            slot[2] += min(step_size, 4)
            if slot[2] >= slot[1]:
                slot[:] = self._spawn(num_leds)
            position, lifetime, age = slot
            brightness = math.sin(
                math.pi * min(age, lifetime) / max(1, lifetime)
            )
            entries.append((position, scale(color, brightness)))
            if brightness > 0.5:
                halo = (brightness - 0.5) * 0.6
                entries.append(((position - 1) % num_leds, scale(color, halo)))
                entries.append(((position + 1) % num_leds, scale(color, halo)))
        return entries


class Twinkle(Pattern):
    key = "t"
    name = "Twinkle"

    def render(self, step, color, num_leds, step_size=1):
        # Starry night sky: 60 stars gently twinkling across the full strip
        stars = min(60, max(6, num_leds // 5))
        drift = (step // 2) if step_size > 1 else 0
        entries = []
        for i in range(stars):
            position = ((i * num_leds) // stars + drift) % num_leds
            brightness = 0.5 + 0.5 * math.sin(step * 0.14 + i * 2.39996)
            if brightness > 0.15:
                entries.append((position, scale(color, brightness ** 1.5)))
        return entries


class UFO(Pattern):
    key = "u"
    name = "UFO"

    def render(self, step, color, num_leds, step_size=1):
        # 25-LED hovering flying saucer with pulsing rim lights
        saucer = int(
            (num_leds - 1)
            * (
                0.5
                + 0.42 * math.sin(step * 0.035)
                + 0.06 * math.sin(step * 0.19)
            )
        )
        pulse = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(step * 0.45))
        radius = min(12, max(2, num_leds // 20))
        entries = []
        for offset in range(-radius, radius + 1):
            dist = abs(offset) / max(1, radius)
            if abs(offset) <= 3:
                # Bright dome center
                factor = 1.0 - dist * 0.3
            elif abs(offset) % 3 == 0:
                # Pulsing rim lights
                factor = (1.0 - dist * 0.5) * pulse
            else:
                factor = (1.0 - dist) * 0.45
            entries.append(((saucer + offset) % num_leds, scale(color, factor)))
        return entries


class Vortex(Pattern):
    key = "v"
    name = "Vortex"

    def render(self, step, color, num_leds, step_size=1):
        # Dual spiraling energy streams rushing inward from both ends to the center
        half = max(1, num_leds // 2)
        center = num_leds // 2
        tail = min(28, max(4, half // 4))
        entries = []
        # Pulsing center vortex core
        core = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(step * 0.25))
        for d in range(-3, 4):
            idx = center + d
            if 0 <= idx < num_leds:
                entries.append((idx, scale(color, core * (1.0 - abs(d) * 0.22))))
        # 3 pairs of streams spiraling inward
        for stream in range(3):
            offset = (step + (stream * half) // 3) % half
            for t in range(tail):
                pos = offset - t
                if 0 <= pos < half:
                    factor = (0.9 ** t) * (0.4 + 0.6 * (pos / half))
                    entries.append((pos, scale(color, factor)))
                    entries.append((num_leds - 1 - pos, scale(color, factor)))
        return entries


class Wave(Pattern):
    key = "w"
    name = "Wave"

    def render(self, step, color, num_leds, step_size=1):
        # Smooth 2D diagonal wave rolling across the 4-sided window frame
        geom = get_window_geometry(num_leds)
        entries = []
        phase = step * 0.14
        for i in range(num_leds):
            proj = geom.x[i] * 2.4 + geom.y[i] * 3.0
            brightness = (0.5 + 0.5 * math.sin(proj - phase)) ** 1.8
            entries.append((i, scale(color, 0.05 + 0.95 * brightness)))
        return entries


class XRay(Pattern):
    key = "x"
    name = "X-Ray"

    def render(self, step, color, num_leds, step_size=1):
        # Dual 2D X-ray scanner bars: one horizontal (top<->bottom) + one vertical (left<->right)
        geom = get_window_geometry(num_leds)
        scan_y = math.sin(step * 0.06)          # -1..+1
        scan_x = math.cos(step * 0.047)         # -1..+1
        band = 0.28
        entries = []
        for i in range(num_leds):
            dy = abs(geom.y[i] - scan_y)
            dx = abs(geom.x[i] - scan_x)
            fy = math.cos((min(dy, band) / band) * (math.pi * 0.5)) ** 2.0 if dy < band else 0.0
            fx = math.cos((min(dx, band) / band) * (math.pi * 0.5)) ** 2.0 if dx < band else 0.0
            factor = max(fy, fx)
            if factor > 0.04:
                entries.append((i, scale(color, factor)))
        return entries


class YoYo(Pattern):
    key = "y"
    name = "Yo-Yo"

    def render(self, step, color, num_leds, step_size=1):
        # Glowing yo-yo with lit string throwing out to increasing distances
        throws = (
            num_leds // 4,
            num_leds // 2,
            (3 * num_leds) // 4,
            num_leds - 1,
        )
        period = 80
        throw_idx = (step // period) % len(throws)
        reach = max(1, throws[throw_idx])
        phase = (step % period) / period
        tip = int(round(reach * math.sin(math.pi * phase)))
        entries = []
        # Soft glowing string from index 0 to tip
        for i in range(0, tip, 2):
            entries.append((i, scale(color, 0.14)))
        # Bright yo-yo puck at the tip
        for offset in range(-5, 6):
            idx = tip + offset
            if 0 <= idx < num_leds:
                factor = 1.0 - abs(offset) * 0.16
                entries.append((idx, scale(color, factor)))
        entries.append((0, scale(color, 0.6)))
        return entries


class Zipper(Pattern):
    key = "z"
    name = "Zipper"

    def render(self, step, color, num_leds, step_size=1):
        # Vertical window zipper: zips up from bottom-center along both left & right sides to top-center
        geom = get_window_geometry(num_leds)
        half = max(1, num_leds // 2)
        filled = pingpong(step, half)
        bot_mid = geom.bottom_center
        entries = []
        for d in range(filled):
            tooth = 0.78 if (d % 3 != 0) else 0.32
            if filled - d <= 4:
                tooth = 1.0
            entries.append(((bot_mid + d) % num_leds, scale(color, tooth)))
            entries.append(((bot_mid - d) % num_leds, scale(color, tooth * 0.88)))
        return entries


class Aurora(Pattern):
    key = "A"
    name = "Aurora"

    def render(self, step, color, num_leds, step_size=1):
        # Northern Lights curtains draped across the top of the window & cascading down both sides
        geom = get_window_geometry(num_leds)
        entries = []
        for i in range(num_leds):
            x = geom.x[i]
            y = geom.y[i]
            curtain1 = 0.5 + 0.5 * math.sin(x * 4.5 + step * 0.06 + y * 1.2)
            curtain2 = 0.5 + 0.5 * math.sin(x * 8.0 - step * 0.045 + 1.3)
            shimmer = 0.5 + 0.5 * math.sin(x * 16.0 + y * 6.0 + step * 0.11)
            # Brightest along top & upper sides, soft shimmering reflection on bottom
            height_weight = 0.25 + 0.75 * ((y + 1.0) * 0.5) ** 0.8
            brightness = (0.55 * curtain1 + 0.45 * curtain2) * (0.55 + 0.45 * shimmer) * height_weight
            entries.append((i, scale(color, max(0.05, brightness ** 1.25))))
        return entries


class Blizzard(Pattern):
    key = "B"
    name = "Blizzard"

    def __init__(self):
        self.rng = random.Random()
        self.flakes = []

    def reset(self, num_leds):
        # Each flake: [x in -1.2..1.2, y in -1.2..1.2, vx, vy, brightness]
        count = 28
        self.flakes = [
            [
                self.rng.uniform(-1.1, 1.1),
                self.rng.uniform(-1.1, 1.1),
                self.rng.uniform(0.04, 0.10),
                self.rng.uniform(-0.11, -0.05),
                self.rng.uniform(0.45, 1.0),
            ]
            for _ in range(count)
        ]

    def render(self, step, color, num_leds, step_size=1):
        # 2D blowing snowstorm sweeping diagonally across the window with a bottom snowdrift
        geom = get_window_geometry(num_leds)
        if not self.flakes:
            self.reset(num_leds)
        gust = 1.0 + 0.65 * math.sin(step * 0.05)
        speed_mult = min(step_size, 3)
        entries = []
        # Soft glowing snowdrift along the bottom sill
        for k, idx in enumerate(geom.bottom_l2r):
            drift = 0.25 + 0.20 * math.sin(k * 0.25 + step * 0.03)
            entries.append((idx, scale(color, drift)))
        # Advance 2D snow flakes and illuminate nearby perimeter LEDs
        for flake in self.flakes:
            flake[0] += flake[2] * gust * speed_mult
            flake[1] += flake[3] * speed_mult
            if flake[0] > 1.2:
                flake[0] -= 2.4
            if flake[1] < -1.2:
                flake[1] += 2.4
                flake[0] = self.rng.uniform(-1.1, 1.1)
            fx, fy, bright = flake[0], flake[1], flake[4]
            # Only check perimeter if flake is near the frame border
            if abs(fx) > 0.72 or abs(fy) > 0.72:
                for i in range(num_leds):
                    d = abs(geom.x[i] - fx) + abs(geom.y[i] - fy)
                    if d < 0.22:
                        entries.append((i, scale(color, bright * (1.0 - d / 0.22))))
        return entries


class Campfire(Pattern):
    key = "C"
    name = "Campfire"

    def __init__(self):
        self.rng = random.Random()
        self.left_heat = []
        self.right_heat = []
        self.bottom_heat = []

    def reset(self, num_leds):
        geom = get_window_geometry(num_leds)
        self.left_heat = [0.0] * len(geom.left_b2t)
        self.right_heat = [0.0] * len(geom.right_b2t)
        self.bottom_heat = [0.6] * len(geom.bottom)

    def _step_flame(self, heat, step_size):
        n = len(heat)
        if n == 0:
            return
        for _ in range(min(step_size, 3)):
            # Cool each cell slightly more higher up
            for i in range(n):
                cool = self.rng.uniform(0.015, 0.075) * (0.6 + 1.1 * (i / max(1, n)))
                heat[i] = max(0.0, heat[i] - cool)
            # Drift heat upward from bottom to top
            for i in range(n - 1, 1, -1):
                heat[i] = (heat[i - 1] + heat[i - 2] + heat[i] * 0.5) / 2.5
            if n > 1:
                heat[1] = (heat[0] + heat[1]) * 0.5
            # Ignite new flame tongues at the bottom corners
            for k in range(min(6, n)):
                if self.rng.random() < 0.65:
                    heat[k] = min(1.0, heat[k] + self.rng.uniform(0.35, 0.9))

    def render(self, step, color, num_leds, step_size=1):
        # Crackling window hearth: glowing ember bed along the bottom, flames licking up left & right sides
        geom = get_window_geometry(num_leds)
        if (
            len(self.left_heat) != len(geom.left_b2t)
            or len(self.right_heat) != len(geom.right_b2t)
            or len(self.bottom_heat) != len(geom.bottom)
        ):
            self.reset(num_leds)

        self._step_flame(self.left_heat, step_size)
        self._step_flame(self.right_heat, step_size)
        # Flicker the bottom ember bed
        for i in range(len(self.bottom_heat)):
            self.bottom_heat[i] = max(
                0.35,
                min(1.0, self.bottom_heat[i] + self.rng.uniform(-0.18, 0.18)),
            )

        entries = []
        for idx, h in zip(geom.bottom, self.bottom_heat):
            entries.append((idx, scale(color, h)))
        for idx, h in zip(geom.left_b2t, self.left_heat):
            if h > 0.04:
                entries.append((idx, scale(color, h)))
        for idx, h in zip(geom.right_b2t, self.right_heat):
            if h > 0.04:
                entries.append((idx, scale(color, h)))
        # Occasional rising embers floating across the top
        for idx in geom.top:
            if self.rng.random() < 0.04:
                entries.append((idx, scale(color, self.rng.uniform(0.3, 0.75))))
        return entries


class Dominoes(Pattern):
    key = "D"
    name = "Dominoes"

    def render(self, step, color, num_leds, step_size=1):
        # 4-sided domino cascade: tips clockwise Top -> Right -> Bottom -> Left with corner flashes
        geom = get_window_geometry(num_leds)
        tile = 5
        ordered = geom.top + geom.right + geom.bottom + geom.left
        total = len(ordered)
        num_tiles = max(1, total // tile)
        cycle = num_tiles * 2
        pos = step % cycle
        entries = []
        for t in range(num_tiles):
            start = t * tile
            if pos < num_tiles:
                if t < pos:
                    bright = 0.22
                elif t == pos:
                    bright = 1.0
                elif t == pos + 1:
                    bright = 0.65
                else:
                    bright = 0.0
            else:
                back = cycle - 1 - pos
                if t > back:
                    bright = 0.22
                elif t == back:
                    bright = 1.0
                else:
                    bright = 0.0
            if bright > 0.0:
                for j in range(tile - 1):
                    k = start + j
                    if k < total:
                        entries.append((ordered[k], scale(color, bright)))
        # Highlight the 4 window corners softly as landmarks
        for c_idx in geom.corners_cw:
            entries.append((c_idx, scale(color, 0.55)))
        return entries


class Equalizer(Pattern):
    key = "E"
    name = "EQ"

    def render(self, step, color, num_leds, step_size=1):
        # Dual vertical window EQ bars rising up Left & Right sides from a pulsing Bottom bass floor!
        geom = get_window_geometry(num_leds)
        left_lvl = (
            0.38
            + 0.30 * math.sin(step * 0.23)
            + 0.18 * math.sin(step * 0.47 + 0.9)
            + 0.14 * math.sin(step * 0.79 + 2.1)
        )
        right_lvl = (
            0.38
            + 0.30 * math.sin(step * 0.23 + 0.55)
            + 0.18 * math.sin(step * 0.51 + 1.7)
            + 0.14 * math.sin(step * 0.73 + 0.4)
        )
        left_lvl = max(0.08, min(1.0, left_lvl))
        right_lvl = max(0.08, min(1.0, right_lvl))
        bass = 0.5 * (left_lvl + right_lvl)

        entries = []
        # Pulsing bass floor along the bottom
        for k, idx in enumerate(geom.bottom_l2r):
            seg = 0.9 if (k % 4 != 3) else 0.3
            entries.append((idx, scale(color, bass * seg * 0.85)))

        # Left and right vertical VU columns (bottom -> top)
        for side_leds, lvl in ((geom.left_b2t, left_lvl), (geom.right_b2t, right_lvl)):
            slen = len(side_leds)
            reach = int(round(lvl * slen))
            peak = min(slen - 1, int(round(min(1.0, lvl + 0.12 + 0.06 * math.sin(step * 0.15)) * (slen - 1))))
            for d in range(reach):
                seg = 0.95 if (d % 5 != 4) else 0.25
                factor = seg * (0.45 + 0.55 * (d / max(1, slen)))
                entries.append((side_leds[d], scale(color, factor)))
            # Floating peak-hold cap
            for dp in range(3):
                p = min(slen - 1, peak + dp)
                entries.append((side_leds[p], color))

        # High-energy overflow across the top from both corners toward top center
        if bass > 0.72:
            top_reach = int(round(((bass - 0.72) / 0.28) * (len(geom.top) // 2)))
            for d in range(top_reach):
                entries.append((geom.top[d], scale(color, 0.9)))
                entries.append((geom.top[len(geom.top) - 1 - d], scale(color, 0.9)))
        return entries


class Fireworks(Pattern):
    key = "F"
    name = "Fireworks"

    def __init__(self):
        self.rng = random.Random()
        self.bursts = []

    def _spawn(self, num_leds):
        geom = get_window_geometry(num_leds)
        # Launch up either left or right side, then explode near the top!
        side = self.rng.choice(("left", "right"))
        top_target = self.rng.choice(geom.top) if geom.top else self.rng.randrange(num_leds)
        return {
            "side": side,
            "launch_pos": 0.0,
            "phase": "launch",
            "center": top_target,
            "age": 0,
            "life": self.rng.randint(18, 32),
            "spread": self.rng.uniform(12.0, min(32.0, max(13.0, len(geom.top) * 0.55))),
            "sparks": [self.rng.uniform(-1.0, 1.0) for _ in range(14)],
        }

    def reset(self, num_leds):
        self.bursts = [self._spawn(num_leds) for _ in range(4)]
        for i, b in enumerate(self.bursts):
            if i % 2 == 0:
                b["phase"] = "burst"
                b["age"] = self.rng.randrange(b["life"])
            else:
                b["launch_pos"] = self.rng.uniform(0.0, 0.8)

    def render(self, step, color, num_leds, step_size=1):
        # Rockets launch UP the Left & Right sides and explode in bursts across the Top!
        geom = get_window_geometry(num_leds)
        if not self.bursts:
            self.reset(num_leds)
        entries = []
        speed_mult = min(step_size, 3)
        for burst in self.bursts:
            if burst["phase"] == "launch":
                side_leds = geom.left_b2t if burst["side"] == "left" else geom.right_b2t
                burst["launch_pos"] += 0.065 * speed_mult
                if burst["launch_pos"] >= 1.0:
                    burst["phase"] = "burst"
                    burst["age"] = 0
                else:
                    idx_pos = int(burst["launch_pos"] * max(1, len(side_leds) - 1))
                    for t in range(6):
                        p = idx_pos - t
                        if 0 <= p < len(side_leds):
                            entries.append((side_leds[p], scale(color, 1.0 - t * 0.16)))
            else:
                burst["age"] += speed_mult
                if burst["age"] >= burst["life"]:
                    burst.update(self._spawn(num_leds))
                    continue
                t = burst["age"] / max(1, burst["life"])
                fade = (1.0 - t) ** 1.4
                radius = burst["spread"] * (1.0 - (1.0 - t) ** 2.2)
                if burst["age"] < 3:
                    for d in range(-2, 3):
                        entries.append(((burst["center"] + d) % num_leds, color))
                for vel in burst["sparks"]:
                    pos = (burst["center"] + int(round(vel * radius))) % num_leds
                    twinkle = 0.65 + 0.35 * ((burst["age"] + pos) % 2)
                    entries.append((pos, scale(color, fade * twinkle)))
        return entries


class Glitch(Pattern):
    key = "G"
    name = "Glitch"

    def __init__(self):
        self.rng = random.Random()

    def render(self, step, color, num_leds, step_size=1):
        # Cyberpunk digital glitch bands flickering and jumping across the strip
        entries = []
        # Deterministic-ish flicker bursts
        bands = self.rng.randint(3, 9)
        for _ in range(bands):
            start = self.rng.randrange(num_leds)
            width = self.rng.randint(4, min(35, max(5, num_leds // 8)))
            bright = self.rng.choice((0.25, 0.55, 0.85, 1.0))
            for i in range(width):
                entries.append(((start + i) % num_leds, scale(color, bright)))
        return entries


class Hyperspace(Pattern):
    key = "H"
    name = "Hyperspace"

    def __init__(self):
        self.rng = random.Random()
        self.stars = []

    def reset(self, num_leds):
        # [progress 0..1, side_idx 0..3, direction +-1, base_speed]
        self.stars = [
            [
                self.rng.uniform(0.02, 1.0),
                self.rng.randrange(4),
                self.rng.choice((-1, 1)),
                self.rng.uniform(0.02, 0.055),
            ]
            for _ in range(28)
        ]

    def render(self, step, color, num_leds, step_size=1):
        # Warp-speed star streaks blasting out of the midpoint of each window side toward the 4 corners!
        geom = get_window_geometry(num_leds)
        if not self.stars:
            self.reset(num_leds)
        entries = []
        speed_mult = min(step_size, 3)
        for star in self.stars:
            star[0] += star[3] * (0.4 + 2.8 * star[0]) * speed_mult
            if star[0] >= 1.0:
                star[0] = self.rng.uniform(0.01, 0.08)
                star[1] = self.rng.randrange(4)
                star[2] = self.rng.choice((-1, 1))
            side_leds = geom.sides_cw[star[1]]
            slen = len(side_leds)
            mid = slen // 2
            half = max(1, slen // 2)
            streak = max(2, int(round(2 + star[0] * 10)))
            head = mid + star[2] * int(round(star[0] * (half - 1)))
            for t in range(streak):
                p = head - star[2] * t
                if 0 <= p < slen:
                    factor = (1.0 - t / streak) * (0.25 + 0.75 * star[0])
                    entries.append((side_leds[p], scale(color, factor)))
        return entries


class Icicles(Pattern):
    key = "I"
    name = "Icicles"

    def render(self, step, color, num_leds, step_size=1):
        # Shimmering icicles hanging across the Top with glowing drops dripping DOWN Left & Right sides!
        geom = get_window_geometry(num_leds)
        entries = []
        # Shimmering icicle fringe along the entire top edge
        for k, idx in enumerate(geom.top_l2r):
            shimmer = 0.55 + 0.45 * math.sin(step * 0.16 + k * 0.55)
            entries.append((idx, scale(color, shimmer)))

        # Dripping drops falling down both Left and Right sides (top -> bottom)
        for side_idx, side_leds in enumerate((geom.left_t2b, geom.right_t2b)):
            slen = len(side_leds)
            if slen == 0:
                continue
            # Hanging corner icicle at top of each vertical side
            icicle_len = min(14, slen // 4)
            for k in range(icicle_len):
                taper = 1.0 - (k / max(1, icicle_len)) * 0.75
                shimmer = 0.65 + 0.35 * math.sin(step * 0.14 + k + side_idx * 2.0)
                entries.append((side_leds[k], scale(color, taper * shimmer)))
            # 3 falling water/ice drops accelerating downward
            for d in range(3):
                phase = ((step * 1.4 + d * (slen / 3.0) + side_idx * 17.0) % slen) / max(1, slen)
                pos = int((phase ** 1.35) * (slen - 1))
                entries.append((side_leds[pos], color))
                if pos - 1 >= 0:
                    entries.append((side_leds[pos - 1], scale(color, 0.45)))
                if pos - 2 >= 0:
                    entries.append((side_leds[pos - 2], scale(color, 0.18)))
                # Splash at the bottom corner when a drop lands
                if pos >= slen - 3 and geom.bottom:
                    splash_base = geom.bottom_l2r[0] if side_idx == 0 else geom.bottom_l2r[-1]
                    for s in range(-3, 4):
                        entries.append(((splash_base + s) % num_leds, scale(color, 0.7 * (1.0 - abs(s) / 4.0))))
        return entries


class Jellyfish(Pattern):
    key = "J"
    name = "Jellyfish"

    def render(self, step, color, num_leds, step_size=1):
        # 4 bioluminescent jellyfish pulsing and drifting with trailing tentacles
        entries = []
        for j in range(4):
            phase = step * 0.08 + j * 1.6
            # Pulsing propulsion burst
            swim = step * 0.55 + 3.5 * math.sin(phase)
            bell = int(round((swim + (j * num_leds) / 4.0))) % num_leds
            pulse = 0.55 + 0.45 * math.sin(phase)
            # Glowing bell
            for d in range(-4, 5):
                factor = pulse * (1.0 - abs(d) * 0.18)
                entries.append(((bell + d) % num_leds, scale(color, factor)))
            # Trailing wavy tentacles
            for t in range(5, 22):
                wave = 0.5 + 0.5 * math.sin(t * 0.6 - step * 0.25 + j)
                fade = (1.0 - (t - 4) / 18.0) * 0.7
                entries.append(((bell - t) % num_leds, scale(color, fade * wave)))
        return entries


class KnightRider(Pattern):
    key = "K"
    name = "Knight"

    def render(self, step, color, num_leds, step_size=1):
        # Synchronized 4-side Knight Rider scanner: Top & Bottom sweep Left<->Right, Left & Right sweep Top<->Bottom!
        geom = get_window_geometry(num_leds)
        entries = []

        def _draw_rail(rail, s_offset):
            rlen = len(rail)
            if rlen < 2:
                return
            span = rlen - 1
            pos = pingpong(step * 2 + s_offset, span)
            prev = pingpong(max(0, (step - 1) * 2 + s_offset), span)
            direction = 1 if pos >= prev else -1
            for d in range(-3, 4):
                p = pos + d
                if 0 <= p < rlen:
                    entries.append((rail[p], scale(color, 1.0 - abs(d) * 0.2)))
            trail = min(22, max(6, rlen // 3))
            for t in range(1, trail):
                p = pos - direction * t
                if 0 <= p < rlen:
                    entries.append((rail[p], scale(color, 0.88 ** t)))

        _draw_rail(geom.top_l2r, 0)
        _draw_rail(geom.bottom_l2r, 0)
        _draw_rail(geom.left_t2b, len(geom.top_l2r))
        _draw_rail(geom.right_t2b, len(geom.top_l2r))
        return entries


class Lava(Pattern):
    key = "L"
    name = "Lava"

    def render(self, step, color, num_leds, step_size=1):
        # Slow hypnotic lava lamp blobs merging and drifting around the window frame
        entries = []
        inv = 1.0 / max(1, num_leds)
        t = step * 0.035
        for i in range(num_leds):
            x = i * inv * 2.0 * math.pi
            blob = (
                math.sin(x * 2.0 + t)
                + math.sin(x * 3.0 - t * 1.3 + 1.1)
                + math.sin(x * 5.0 + t * 0.7 + 2.4)
            ) / 3.0
            bright = max(0.06, (0.5 + 0.5 * blob) ** 2.0)
            entries.append((i, scale(color, bright)))
        return entries


class Matrix(Pattern):
    key = "M"
    name = "Matrix"

    def __init__(self):
        self.rng = random.Random()
        self.drops = []

    def reset(self, num_leds):
        geom = get_window_geometry(num_leds)
        # Drops fall vertically DOWN both Left and Right sides from Top to Bottom
        vlen = max(1, len(geom.left_t2b))
        self.drops = [
            [
                i % 2,  # 0=left side, 1=right side
                self.rng.uniform(0, vlen),
                self.rng.uniform(0.7, 2.0),
                self.rng.randint(10, 22),
            ]
            for i in range(10)
        ]

    def render(self, step, color, num_leds, step_size=1):
        # Digital rain cascading vertically DOWN both Left and Right sides of the window!
        geom = get_window_geometry(num_leds)
        if not self.drops:
            self.reset(num_leds)
        entries = []
        # Subtle flickering data stream across the top header
        for k, idx in enumerate(geom.top_l2r):
            if (k + step) % 5 == 0:
                entries.append((idx, scale(color, 0.35)))
        speed_mult = min(step_size, 3)
        for drop in self.drops:
            rail = geom.left_t2b if drop[0] == 0 else geom.right_t2b
            rlen = len(rail)
            if rlen == 0:
                continue
            drop[1] = (drop[1] + drop[2] * speed_mult) % (rlen + drop[3])
            head = int(drop[1])
            length = drop[3]
            if 0 <= head < rlen:
                entries.append((rail[head], color))
            for t in range(1, length):
                p = head - t
                if 0 <= p < rlen:
                    flicker = 0.7 + 0.3 * math.sin(step * 0.7 + t * 1.9 + head)
                    fade = (1.0 - t / length) ** 1.5
                    entries.append((rail[p], scale(color, fade * flicker * 0.85)))
        return entries


class Nebula(Pattern):
    key = "N"
    name = "Nebula"

    def render(self, step, color, num_leds, step_size=1):
        # Deep-space glowing cloud wisps breathing slowly across the full strip
        entries = []
        inv = 1.0 / max(1, num_leds)
        t = step * 0.025
        for i in range(num_leds):
            x = i * inv
            cloud = (
                0.5 + 0.5 * math.sin(x * 7.0 + t)
            ) * (
                0.5 + 0.5 * math.sin(x * 13.0 - t * 1.4 + 0.7)
            )
            breathe = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 2.0 + x * 3.0))
            entries.append((i, scale(color, 0.06 + 0.94 * cloud * breathe)))
        return entries


class Ocean(Pattern):
    key = "O"
    name = "Ocean"

    def render(self, step, color, num_leds, step_size=1):
        # 2D sloshing ocean porthole: water fills the bottom & rocks back and forth up Left & Right sides!
        geom = get_window_geometry(num_leds)
        entries = []
        base_level = -0.05 + 0.45 * math.sin(step * 0.032)
        tilt = 0.48 * math.sin(step * 0.075)
        for i in range(num_leds):
            surface_y = base_level + tilt * geom.x[i] + 0.08 * math.sin(geom.x[i] * 5.0 - step * 0.16)
            depth = surface_y - geom.y[i]
            if depth >= -0.06:
                if depth < 0.16:
                    # Bright foamy crest at the waterline
                    foam = 1.0 - abs(depth - 0.05) / 0.14
                    bright = min(1.0, 0.55 + 0.45 * max(0.0, foam))
                else:
                    swell = 0.32 + 0.38 * (0.5 + 0.5 * math.sin(geom.x[i] * 6.0 + geom.y[i] * 4.0 - step * 0.12))
                    bright = swell
                entries.append((i, scale(color, bright)))
        return entries


class Pinball(Pattern):
    key = "P"
    name = "Pinball"

    def __init__(self):
        self.pos = 0.0
        self.vel = 2.6
        self.bumpers = []
        self.flashes = []

    def reset(self, num_leds):
        geom = get_window_geometry(num_leds)
        self.pos = float(geom.corner_tl)
        self.vel = 2.6
        # Place the 4 glowing bumpers right at the 4 actual window corners!
        self.bumpers = list(geom.corners_cw)
        self.flashes = [0.0] * len(self.bumpers)

    def render(self, step, color, num_leds, step_size=1):
        # Pinball ricocheting around the 4 window sides, flashing the 4 corner bumpers on impact!
        if not self.bumpers:
            self.reset(num_leds)
        prev_pos = self.pos
        self.pos = (self.pos + self.vel * min(step_size, 3)) % num_leds
        # Check corner bumper hits (handling wrap-around)
        for idx, b in enumerate(self.bumpers):
            self.flashes[idx] = max(0.0, self.flashes[idx] - 0.08)
            dist = min(abs(self.pos - b), num_leds - abs(self.pos - b))
            prev_dist = min(abs(prev_pos - b), num_leds - abs(prev_pos - b))
            if dist <= abs(self.vel) * 1.6 and prev_dist > dist:
                self.flashes[idx] = 1.0
                if (step + idx) % 3 == 0:
                    self.vel = -self.vel
        entries = []
        # Draw the 4 corner bumpers
        for b, flash in zip(self.bumpers, self.flashes):
            b_bright = 0.28 + 0.72 * flash
            radius = 7 if flash > 0.2 else 2
            for d in range(-radius, radius + 1):
                entries.append(((b + d) % num_leds, scale(color, b_bright * (1.0 - abs(d) / (radius + 1)))))
        # Draw pinball + speed trail
        ball = int(round(self.pos)) % num_leds
        direction = 1 if self.vel >= 0 else -1
        for t in range(8):
            entries.append(((ball - direction * t) % num_leds, scale(color, 1.0 - t * 0.11)))
        return entries


class Quake(Pattern):
    key = "Q"
    name = "Quake"

    def __init__(self):
        self.rng = random.Random()

    def render(self, step, color, num_leds, step_size=1):
        # 4-sided seismic shockwaves alternating Top/Bottom vs Left/Right with corner tremors
        geom = get_window_geometry(num_leds)
        intensity = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(step * 0.07)) ** 2
        horiz_phase = (step // 4) % 2 == 0
        jitter = self.rng.randint(-4, 4)
        entries = []
        for side_idx, side_leds in enumerate(geom.sides_cw):
            is_horiz = side_idx in (0, 2)
            side_boost = 1.0 if (is_horiz == horiz_phase) else 0.35
            for k in range(0, len(side_leds), 2):
                wave = 0.5 + 0.5 * math.sin((k + jitter) * 0.3 + step * 0.4)
                rumble = self.rng.uniform(0.55, 1.0)
                bright = intensity * side_boost * wave * rumble
                if bright > 0.08:
                    entries.append((side_leds[k], scale(color, bright)))
                    if k + 1 < len(side_leds):
                        entries.append((side_leds[k + 1], scale(color, bright * 0.65)))
        return entries


class Ripple(Pattern):
    key = "R"
    name = "Ripple"

    def __init__(self):
        self.rng = random.Random()
        self.ripples = []

    def _spawn(self, num_leds):
        geom = get_window_geometry(num_leds)
        # Splash at a random point on the window perimeter (or corner)
        idx = self.rng.randrange(num_leds)
        return [geom.x[idx], geom.y[idx], 0.0, self.rng.uniform(1.4, 2.8)]

    def reset(self, num_leds):
        self.ripples = [self._spawn(num_leds) for _ in range(4)]
        for r in self.ripples:
            r[2] = self.rng.uniform(0.0, r[3])

    def render(self, step, color, num_leds, step_size=1):
        # True 2D circular ripples expanding across the (x, y) window plane!
        geom = get_window_geometry(num_leds)
        if not self.ripples:
            self.reset(num_leds)
        entries = []
        speed_mult = min(step_size, 3)
        band = 0.16
        for r in self.ripples:
            r[2] += 0.065 * speed_mult
            if r[2] >= r[3]:
                r[:] = self._spawn(num_leds)
            cx, cy, radius, max_r = r
            fade = (1.0 - radius / max_r) ** 1.25
            for i in range(num_leds):
                dist = math.hypot(geom.x[i] - cx, geom.y[i] - cy)
                diff = abs(dist - radius)
                if diff < band:
                    ring_f = (1.0 - diff / band) * fade
                    entries.append((i, scale(color, ring_f)))
        return entries


class Strobe(Pattern):
    key = "S"
    name = "Strobe"

    def render(self, step, color, num_leds, step_size=1):
        # 4-sided window disco strobe: Top+Bottom vs Left+Right, then rotating clockwise side-by-side!
        geom = get_window_geometry(num_leds)
        phase = step % 24
        entries = []
        if phase in (0, 2):
            # Top & Bottom flash
            for idx in geom.top + geom.bottom:
                entries.append((idx, color))
        elif phase in (6, 8):
            # Left & Right flash
            for idx in geom.left + geom.right:
                entries.append((idx, color))
        elif phase in (12, 14, 16, 18, 20, 22):
            # Clockwise single-side chase: Top -> Right -> Bottom -> Left
            side_idx = ((phase - 12) // 2) % 4
            for idx in geom.sides_cw[side_idx]:
                entries.append((idx, color))
        else:
            # Corner sparkle between beats
            for c in geom.corners_cw:
                for d in range(-2, 3):
                    entries.append(((c + d) % num_leds, scale(color, 0.35)))
        return entries


class Tornado(Pattern):
    key = "T"
    name = "Tornado"

    def render(self, step, color, num_leds, step_size=1):
        # Tight whirling funnel sweeping across the strip with spinning debris
        center = pingpong(step, num_leds - 1)
        entries = []
        # Fast-spinning funnel core
        for d in range(-18, 19):
            idx = center + d
            if 0 <= idx < num_leds:
                swirl = 0.5 + 0.5 * math.sin(d * 0.7 - step * 0.9)
                envelope = (1.0 - abs(d) / 19.0) ** 1.3
                entries.append((idx, scale(color, envelope * (0.3 + 0.7 * swirl))))
        # Whipping debris sparks orbiting wider around the funnel
        for s in range(10):
            offset = int(round(36 * math.sin(step * 0.28 + s * 0.9)))
            idx = center + offset
            if 0 <= idx < num_leds:
                entries.append((idx, scale(color, 0.75)))
        return entries


class Underwater(Pattern):
    key = "U"
    name = "Underwater"

    def render(self, step, color, num_leds, step_size=1):
        # Sunbeams streaming down from the Top + rising air bubbles floating UP Left & Right sides!
        geom = get_window_geometry(num_leds)
        entries = []
        t = step * 0.06
        for i in range(num_leds):
            x = geom.x[i]
            y = geom.y[i]
            c1 = math.sin(x * 4.5 + t)
            c2 = math.sin(x * 7.5 - t * 1.2 + 0.8 + y * 1.5)
            caustic = max(0.0, (c1 + c2) * 0.5)
            # Brighter sunbeams near the top surface, deeper calmer glow at the bottom
            depth_glow = 0.14 + 0.55 * ((y + 1.0) * 0.5)
            bright = min(1.0, depth_glow + 0.65 * (caustic ** 1.5))
            entries.append((i, scale(color, bright)))
        # Rising bubbles floating UP both Left and Right sides (bottom -> top)
        for s_idx, side_leds in enumerate((geom.left_b2t, geom.right_b2t)):
            slen = len(side_leds)
            if slen == 0:
                continue
            for b in range(4):
                pos = int((step * 0.9 + b * (slen / 4.0) + s_idx * 11.0)) % slen
                entries.append((side_leds[pos], color))
                if pos - 1 >= 0:
                    entries.append((side_leds[pos - 1], scale(color, 0.5)))
        return entries


class Volcano(Pattern):
    key = "V"
    name = "Volcano"

    def __init__(self):
        self.rng = random.Random()
        self.bombs = []

    def reset(self, num_leds):
        self.bombs = []

    def render(self, step, color, num_leds, step_size=1):
        # Molten crater along the Bottom erupts lava bombs UP Left & Right sides and over the Top!
        geom = get_window_geometry(num_leds)
        entries = []
        cycle = step % 70
        rumble = 0.35 + 0.65 * (cycle / 25.0) if cycle < 25 else 0.35
        # Glowing rumbling magma pool along the bottom sill
        for k, idx in enumerate(geom.bottom_l2r):
            flicker = 0.75 + 0.25 * math.sin(k * 0.6 + step * 0.5)
            entries.append((idx, scale(color, rumble * flicker)))

        # Eruption phase launches lava bombs up both vertical sides!
        if cycle == 25:
            for _ in range(10):
                # [side 0=left/1=right, pos_along_path, vel, heat]
                self.bombs.append(
                    [self.rng.choice((0, 1)), 0.0, self.rng.uniform(2.2, 4.8), 1.0]
                )

        left_arc = geom.left_b2t + geom.top_l2r
        right_arc = geom.right_b2t + geom.top_r2l
        alive = []
        speed_mult = min(step_size, 3)
        for bomb in self.bombs:
            arc = left_arc if bomb[0] == 0 else right_arc
            bomb[1] += bomb[2] * speed_mult
            bomb[2] *= 0.978  # gravity drag
            bomb[3] *= 0.965  # cooling fade
            pos = int(round(bomb[1]))
            if 0 <= pos < len(arc) and bomb[3] > 0.06:
                for t in range(6):
                    p = pos - t
                    if 0 <= p < len(arc):
                        entries.append((arc[p], scale(color, bomb[3] * (1.0 - t * 0.16))))
                alive.append(bomb)
        self.bombs = alive
        return entries


class Warp(Pattern):
    key = "W"
    name = "Warp"

    def render(self, step, color, num_leds, step_size=1):
        # Double-helix twin waves twisting in opposite directions around the window
        entries = []
        inv = 1.0 / max(1, num_leds)
        for i in range(num_leds):
            x = i * inv * 6.0 * math.pi
            strand1 = (0.5 + 0.5 * math.sin(x - step * 0.18)) ** 3.0
            strand2 = (0.5 + 0.5 * math.sin(x + step * 0.18 + math.pi)) ** 3.0
            bright = min(1.0, strand1 + strand2 * 0.65)
            if bright > 0.05:
                entries.append((i, scale(color, bright)))
        return entries


class Xenon(Pattern):
    key = "X"
    name = "Xenon"

    def render(self, step, color, num_leds, step_size=1):
        # 4-sided emergency lightbar: Left side triple-flashes vs Right side triple-flashes, Top/Bottom beacons!
        geom = get_window_geometry(num_leds)
        phase = step % 16
        entries = []
        if phase in (0, 2, 4):
            # Full Left side + left half of Top & Bottom triple-flash
            for i in range(num_leds):
                if geom.x[i] <= 0.0:
                    edge = 1.0 - 0.25 * abs(geom.y[i])
                    entries.append((i, scale(color, edge)))
        elif phase in (8, 10, 12):
            # Full Right side + right half of Top & Bottom triple-flash
            for i in range(num_leds):
                if geom.x[i] >= 0.0:
                    edge = 1.0 - 0.25 * abs(geom.y[i])
                    entries.append((i, scale(color, edge)))
        else:
            # Top-center and Bottom-center beacon glow between flashes
            for center in (geom.top_center, geom.bottom_center):
                for d in range(-5, 6):
                    entries.append(((center + d) % num_leds, scale(color, 0.4 * (1.0 - abs(d) / 6.0))))
        return entries


class YinYang(Pattern):
    key = "Y"
    name = "Yin-Yang"

    def render(self, step, color, num_leds, step_size=1):
        # Smoothly rotating 2D Yin-Yang wheel around the window center with opposing accent dots!
        geom = get_window_geometry(num_leds)
        rot = (step * 0.055) % (2.0 * math.pi)
        entries = []
        for i in range(num_leds):
            rel = (geom.angle[i] - rot) % (2.0 * math.pi)
            if rel < math.pi:
                # Bright half with a dim dot at its center (pi/2)
                if abs(rel - math.pi * 0.5) < 0.22:
                    bright = 0.08
                else:
                    bright = 0.92
            else:
                # Dim half with a bright dot at its center (3*pi/2)
                if abs(rel - math.pi * 1.5) < 0.22:
                    bright = 1.0
                else:
                    bright = 0.12
            entries.append((i, scale(color, bright)))
        return entries


class Zapper(Pattern):
    key = "Z"
    name = "Zapper"

    def __init__(self):
        self.rng = random.Random()
        self.glow = []

    def reset(self, num_leds):
        self.glow = [0.0] * num_leds

    def render(self, step, color, num_leds, step_size=1):
        # Electric lightning bolts snapping between the 4 window corners and crackling across sides!
        geom = get_window_geometry(num_leds)
        if len(self.glow) != num_leds:
            self.reset(num_leds)
        for i in range(num_leds):
            self.glow[i] *= 0.66
        if self.rng.random() < 0.48:
            # 50% chance to strike an entire side from corner to corner, 50% random arc
            if self.rng.random() < 0.5:
                side_leds = self.rng.choice(geom.sides_cw)
                for idx in side_leds:
                    self.glow[idx] = max(self.glow[idx], self.rng.uniform(0.55, 1.0))
            else:
                start = self.rng.choice(geom.corners_cw)
                bolt_len = self.rng.randint(15, min(65, max(16, num_leds // 4)))
                direction = self.rng.choice((-1, 1))
                for k in range(bolt_len):
                    idx = (start + direction * k) % num_leds
                    self.glow[idx] = max(self.glow[idx], self.rng.uniform(0.6, 1.0))
        entries = []
        for i, g in enumerate(self.glow):
            if g > 0.04:
                entries.append((i, scale(color, g)))
        return entries


LOWER_PATTERNS = [
    ArcadePattern(),
    Bouncer(),
    Caterpillar(),
    Dash(),
    Echo(),
    Fireflies(),
    Gallop(),
    Heartbeat(),
    Inchworm(),
    Juggle(),
    Kaleidoscope(),
    Lighthouse(),
    Meteor(),
    Nova(),
    Orbit(),
    Prism(),
    Quantum(),
    Runner(),
    Sparkle(),
    Twinkle(),
    UFO(),
    Vortex(),
    Wave(),
    XRay(),
    YoYo(),
    Zipper(),
]

UPPER_PATTERNS = [
    Aurora(),
    Blizzard(),
    Campfire(),
    Dominoes(),
    Equalizer(),
    Fireworks(),
    Glitch(),
    Hyperspace(),
    Icicles(),
    Jellyfish(),
    KnightRider(),
    Lava(),
    Matrix(),
    Nebula(),
    Ocean(),
    Pinball(),
    Quake(),
    Ripple(),
    Strobe(),
    Tornado(),
    Underwater(),
    Volcano(),
    Warp(),
    Xenon(),
    YinYang(),
    Zapper(),
]

PATTERNS = LOWER_PATTERNS + UPPER_PATTERNS

PATTERN_BY_LETTER = {
    pattern.key: (idx, pattern) for idx, pattern in enumerate(PATTERNS)
}


# ANSI escape sequences after ESC (\x1b) for special keys across common terminals
ESCAPE_SEQUENCES = {
    # Arrow keys
    "[A": "UP",
    "[B": "DOWN",
    "[C": "RIGHT",
    "[D": "LEFT",
    "OA": "UP",
    "OB": "DOWN",
    "OC": "RIGHT",
    "OD": "LEFT",
    # PageUp / PageDown for brightness
    "[5~": "BRIGHT_UP",
    "[6~": "BRIGHT_DOWN",
    # Function keys (xterm / VT / Linux console)
    "OP": "F1",
    "OQ": "F2",
    "OR": "F3",
    "OS": "F4",
    "[11~": "F1",
    "[12~": "F2",
    "[13~": "F3",
    "[14~": "F4",
    "[15~": "F5",
    "[17~": "F6",
    "[18~": "F7",
    "[19~": "F8",
    "[20~": "F9",
    "[21~": "F10",
    "[23~": "F11",
    "[24~": "F12",
    "[[A": "F1",
    "[[B": "F2",
    "[[C": "F3",
    "[[D": "F4",
    "[[E": "F5",
    # Kitty keyboard protocol / xterm modifyOtherKeys sequences for Left/Right Ctrl
    "[57442u": "CTRL",
    "[57448u": "CTRL",
    "[57442;2u": "CTRL",
    "[57448;2u": "CTRL",
    "[27;2;65507~": "CTRL",
    "[27;2;65508~": "CTRL",
}

# Linux evdev (<linux/input-event-codes.h>) keycodes for direct /dev/input/event*
EV_KEY = 0x01
EVDEV_EVENT_STRUCT = struct.Struct("llHHi")
EVIOCGBIT_KEY = (2 << 30) | (96 << 16) | (ord("E") << 8) | 0x21

EVDEV_KEYMAP = {
    1: "ESC",
    2: "1",
    3: "2",
    4: "3",
    5: "4",
    6: "5",
    7: "6",
    8: "7",
    9: "8",
    10: "9",
    11: "0",
    12: "-",
    13: "+",  # '=' / '+' key
    16: "q",
    17: "w",
    18: "e",
    19: "r",
    20: "t",
    21: "y",
    22: "u",
    23: "i",
    24: "o",
    25: "p",
    26: "[",  # KEY_LEFTBRACE (dimmer)
    27: "]",  # KEY_RIGHTBRACE (brighter)
    28: "\n",  # Enter
    29: "CTRL",  # KEY_LEFTCTRL
    30: "a",
    31: "s",
    32: "d",
    33: "f",
    34: "g",
    35: "h",
    36: "j",
    37: "k",
    38: "l",
    42: "LSHIFT",  # KEY_LEFTSHIFT
    44: "z",
    45: "x",
    46: "c",
    47: "v",
    48: "b",
    49: "n",
    50: "m",
    54: "RSHIFT",  # KEY_RIGHTSHIFT
    57: " ",  # Space
    58: "CAPSLOCK",  # KEY_CAPSLOCK
    59: "F1",
    60: "F2",
    61: "F3",
    62: "F4",
    63: "F5",
    64: "F6",
    65: "F7",
    66: "F8",
    67: "F9",
    68: "F10",
    71: "7",
    72: "8",
    73: "9",
    74: "-",  # Keypad -
    75: "4",
    76: "5",
    77: "6",
    78: "+",  # Keypad +
    79: "1",
    80: "2",
    81: "3",
    82: "0",
    87: "F11",
    88: "F12",
    96: "\n",  # Keypad Enter
    97: "CTRL",  # KEY_RIGHTCTRL
    103: "UP",
    104: "BRIGHT_UP",    # KEY_PAGEUP
    105: "LEFT",
    106: "RIGHT",
    108: "DOWN",
    109: "BRIGHT_DOWN",  # KEY_PAGEDOWN
}


class Keyboard:
    """Read keypresses from both terminal stdin and Linux /dev/input/event* keyboards.

    Reading /dev/input/event* allows detecting standalone Left/Right Ctrl key
    presses directly from any attached USB/Bluetooth keyboard, and also allows
    the playground to respond to keyboard input when launched automatically at
    system startup without an active terminal window.
    """

    def __init__(self):
        self.stdin_fd = None
        self.old_settings = None
        self.tty_protocol_enabled = False
        self.evdev_files = {}  # path -> file object
        self.ignored_evdev_paths = set()  # non-keyboard paths already probed
        self.last_rescan = 0.0
        self.ctrl_held = False
        self.ctrl_combo_used = False
        self.left_shift_held = False
        self.right_shift_held = False
        self.caps_lock = False
        self.last_emit_key = None
        self.last_emit_time = 0.0

    def __enter__(self):
        try:
            if sys.stdin and sys.stdin.isatty():
                self.stdin_fd = sys.stdin.fileno()
                self.old_settings = termios.tcgetattr(self.stdin_fd)
                tty.setcbreak(self.stdin_fd)
                # Ask terminals supporting Kitty / xterm modifyOtherKeys to
                # report standalone modifier keys (Left/Right Ctrl) over SSH/PTY.
                try:
                    sys.stdout.write("\x1b[>1u\x1b[>4;2m")
                    sys.stdout.flush()
                    self.tty_protocol_enabled = True
                except OSError:
                    pass
        except (OSError, ValueError, termios.error):
            self.stdin_fd = None

        self._rescan_evdev()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.tty_protocol_enabled:
            try:
                sys.stdout.write("\x1b[<u\x1b[>4;0m")
                sys.stdout.flush()
            except OSError:
                pass
        if self.old_settings is not None and self.stdin_fd is not None:
            try:
                termios.tcsetattr(
                    self.stdin_fd, termios.TCSADRAIN, self.old_settings
                )
            except termios.error:
                pass
        for f in list(self.evdev_files.values()):
            try:
                f.close()
            except OSError:
                pass
        self.evdev_files.clear()

    def _is_keyboard_device(self, fd):
        """Return True if the evdev device reports standard keyboard keys."""
        try:
            keybits = bytearray(96)
            fcntl.ioctl(fd, EVIOCGBIT_KEY, keybits)
            # Check for KEY_A (30), KEY_SPACE (57), or KEY_LEFTCTRL (29)
            for code in (29, 30, 57):
                if keybits[code // 8] & (1 << (code % 8)):
                    return True
        except OSError:
            pass
        return False

    def _rescan_evdev(self):
        """Discover any newly plugged-in keyboards in /dev/input/event*."""
        now = time.monotonic()
        if now - self.last_rescan < 2.0:
            return
        self.last_rescan = now
        try:
            current_paths = {
                f"/dev/input/{name}"
                for name in os.listdir("/dev/input")
                if name.startswith("event")
            }
        except OSError:
            return
        self.ignored_evdev_paths &= current_paths
        for path in list(self.evdev_files):
            if path not in current_paths:
                try:
                    self.evdev_files.pop(path).close()
                except OSError:
                    pass
        new_paths = current_paths - self.evdev_files.keys() - self.ignored_evdev_paths
        for path in sorted(new_paths):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                if self._is_keyboard_device(fd):
                    self.evdev_files[path] = os.fdopen(fd, "rb", buffering=0)
                else:
                    os.close(fd)
                    self.ignored_evdev_paths.add(path)
            except OSError:
                self.ignored_evdev_paths.add(path)

    def _dedup(self, key):
        """Prevent duplicate key events when both stdin and evdev see the same press."""
        if key is None:
            return None
        now = time.monotonic()
        if key == self.last_emit_key and (now - self.last_emit_time) < 0.035:
            return None
        self.last_emit_key = key
        self.last_emit_time = now
        return key

    def _read_stdin_char(self, timeout=0.0):
        if self.stdin_fd is None:
            return None
        readable, _, _ = select.select([self.stdin_fd], [], [], timeout)
        if not readable:
            return None
        try:
            data = os.read(self.stdin_fd, 1)
        except OSError:
            return None
        if not data:
            self.stdin_fd = None
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def _parse_stdin(self):
        ch = self._read_stdin_char(0.0)
        if ch is None:
            return None
        # Ctrl+Space sends NUL (\x00); treat as CTRL toggle in plain terminals
        if ch == "\x00":
            return "CTRL"
        if ch != "\x1b":
            return ch

        # Read trailing bytes of an escape sequence (arrows, F1-F12, Kitty Ctrl, etc.)
        seq = ""
        while len(seq) < 16:
            next_ch = self._read_stdin_char(timeout=0.015)
            if next_ch is None:
                break
            seq += next_ch
            if seq in ESCAPE_SEQUENCES:
                return ESCAPE_SEQUENCES[seq]
            if (
                len(seq) >= 2
                and seq[0] == "["
                and (next_ch.isalpha() or next_ch == "~")
            ):
                break
        if not seq:
            return "ESC"
        # Check Kitty/modifyOtherKeys with modifier params for Left/Right Ctrl
        if seq.startswith("[57442") or seq.startswith("[57448"):
            return "CTRL"
        if "65507~" in seq or "65508~" in seq:
            return "CTRL"
        return ESCAPE_SEQUENCES.get(seq, None)

    def _parse_evdev(self, f):
        try:
            data = f.read(EVDEV_EVENT_STRUCT.size)
        except BlockingIOError:
            return None
        except OSError:
            for path, file_obj in list(self.evdev_files.items()):
                if file_obj is f:
                    self.evdev_files.pop(path, None)
                    try:
                        file_obj.close()
                    except OSError:
                        pass
            return None

        if not data or len(data) < EVDEV_EVENT_STRUCT.size:
            return None
        _sec, _usec, ev_type, code, value = EVDEV_EVENT_STRUCT.unpack(data)
        if ev_type != EV_KEY:
            return None

        mapped = EVDEV_KEYMAP.get(code)
        if mapped == "LSHIFT":
            if value == 1:
                self.left_shift_held = True
            elif value == 0:
                self.left_shift_held = False
            return None
        if mapped == "RSHIFT":
            if value == 1:
                self.right_shift_held = True
            elif value == 0:
                self.right_shift_held = False
            return None
        if mapped == "CAPSLOCK":
            if value == 1:
                self.caps_lock = not self.caps_lock
            return None
        if mapped == "CTRL":
            # value 1 = key press, 0 = key release, 2 = autorepeat
            if value == 1:
                self.ctrl_held = True
                self.ctrl_combo_used = False
                return "CTRL"
            elif value == 0:
                self.ctrl_held = False
                self.ctrl_combo_used = False
            return None

        # Only trigger on key press (1) or autorepeat (2) for arrows / + / - / brightness
        if value == 1 or (
            value == 2
            and mapped in ("LEFT", "RIGHT", "UP", "DOWN", "+", "-", "[", "]", "BRIGHT_UP", "BRIGHT_DOWN")
        ):
            if self.ctrl_held and mapped == "c":
                self.ctrl_combo_used = True
                raise KeyboardInterrupt
            if mapped and len(mapped) == 1 and "a" <= mapped <= "z":
                shifted = (self.left_shift_held or self.right_shift_held) ^ self.caps_lock
                if shifted:
                    return mapped.upper()
            return mapped
        return None

    def read_key(self, timeout=0.0):
        self._rescan_evdev()
        watch_list = list(self.evdev_files.values())
        if self.stdin_fd is not None:
            watch_list.append(self.stdin_fd)

        if not watch_list:
            if timeout > 0:
                time.sleep(timeout)
            return None

        deadline = time.monotonic() + timeout
        wait = timeout
        while True:
            try:
                readable, _, _ = select.select(watch_list, [], [], max(0.0, wait))
            except (OSError, ValueError):
                return None

            if not readable:
                return None

            for source in readable:
                if source == self.stdin_fd:
                    key = self._parse_stdin()
                    deduped = self._dedup(key)
                    if deduped is not None:
                        return deduped
                else:
                    key = self._parse_evdev(source)
                    deduped = self._dedup(key)
                    if deduped is not None:
                        return deduped

            wait = deadline - time.monotonic()
            if wait <= 0:
                return None


def apply_palette(entries, palette_colors, step, num_leds):
    """Recolor pattern entries using the active color palette."""
    if not palette_colors or not entries:
        return entries
    recolored = []
    inv_num_leds = 1.0 / max(1, num_leds)
    phase = step * 0.012
    for position, rgb in entries:
        # Preserve each pixel's relative brightness from the pattern
        brightness = max(rgb) / 255.0 if rgb else 1.0
        pos_norm = (position * inv_num_leds + phase) % 1.0
        base_color = sample_palette(palette_colors, pos_norm)
        recolored.append((position, scale(base_color, brightness)))
    return recolored


def draw(strip, entries, num_leds, brightness=MAX_BRIGHTNESS):
    """Show the brightest color for each lit pixel, scaled by user brightness."""
    frame = {}
    for index, rgb in entries:
        if 0 <= index < num_leds:
            prev = frame.get(index)
            if prev is None or (rgb[0] + rgb[1] + rgb[2]) > (
                prev[0] + prev[1] + prev[2]
            ):
                frame[index] = rgb
    factor = max(0.0, min(1.0, brightness / 100.0))
    strip.clear()
    if factor < 1.0:
        for index, (red, green, blue) in frame.items():
            strip.set_pixel(
                index,
                int(round(red * factor)),
                int(round(green * factor)),
                int(round(blue * factor)),
            )
    else:
        for index, (red, green, blue) in frame.items():
            strip.set_pixel(index, red, green, blue)
    strip.show()


def print_status(
    pattern,
    color_index,
    color,
    palette_key,
    speed,
    paused=False,
    manual_entries=None,
    blackout=False,
    num_leds=NUM_LEDS,
    brightness=DEFAULT_BRIGHTNESS,
):
    step_size = step_size_for_speed(speed)
    step_note = f" (step {step_size})" if step_size > 1 else ""
    if palette_key is not None:
        palette_name, _ = PALETTES[palette_key]
        color_desc = f"palette {palette_key} {palette_name:<8}"
    else:
        red, green, blue = color
        color_desc = (
            f"color {COLOR_KEYS[color_index]} {COLOR_NAMES[color_index]:<7} "
            f"RGB {red},{green},{blue}"
        )

    if blackout:
        mode_desc = (
            f"[OFF / PAUSED] ({pattern.key}:{pattern.name}) "
            f"- press Ctrl to turn LEDs back on & resume"
        )
    elif manual_entries is not None:
        brightest = max(manual_entries, key=lambda item: sum(item[1]))
        lead = brightest[0] % num_leds
        if len(manual_entries) == 1:
            mode_desc = f"[MANUAL] LED {lead + 1}/{num_leds} (index {lead})"
        else:
            mode_desc = (
                f"[MANUAL] {len(manual_entries)} LEDs "
                f"(lead {lead + 1}/{num_leds})"
            )
    else:
        state_note = " [PAUSED]" if paused else ""
        mode_desc = (
            f"[{pattern.key}] {pattern.name:<13} "
            f"speed {speed}/{MAX_SPEED}{step_note}{state_note}"
        )
    print(f"{mode_desc}  |  bright {brightness:3d}%  |  {color_desc}", flush=True)


def print_help():
    print("=" * 74)
    print(f" LED Playground ({NUM_LEDS}-LED 4-Sided Window Edition - 52 Patterns!)")
    print("=" * 74)
    print(" a-z          choose lowercase pattern (26 patterns)")
    print(" A-Z (Shift)  choose uppercase pattern (26 more patterns)")
    print(" Enter        next pattern")
    print(" 1-9, 0       choose solid color (1 red .. 9 pink, 0 white)")
    print(" Up / Down    cycle through colors")
    print(" F1-F12       choose color palette:")
    print("                F1 Rainbow   F2 Cool     F3 Warm     F4 Pastel")
    print("                F5 Ocean     F6 Forest   F7 Sunset   F8 Neon")
    print("                F9 Candy     F10 Fire    F11 Ice     F12 Galaxy")
    print(" + / -        faster / slower (speeds 11-14 engage turbo stepping!)")
    print(" PgUp / PgDn  brighter / dimmer (10%-100%)")
    print(" Space        pause / resume pattern")
    print(" Ctrl         turn OFF all LEDs & pause; Ctrl again turns ON & resumes")
    print(" Left / Right stop pattern and shift all lit LEDs left or right")
    print(" Ctrl+C       quit")
    print("-" * 74)
    print(" Lowercase (a-z):")
    row = []
    for p in LOWER_PATTERNS:
        row.append(f"{p.key}:{p.name:<12}")
        if len(row) == 4:
            print("  " + " ".join(row))
            row = []
    if row:
        print("  " + " ".join(row))
    print("-" * 74)
    print(" Uppercase (Shift + A-Z):")
    row = []
    for p in UPPER_PATTERNS:
        row.append(f"{p.key}:{p.name:<12}")
        if len(row) == 4:
            print("  " + " ".join(row))
            row = []
    if row:
        print("  " + " ".join(row))
    print("-" * 74)
    print(
        f" Power: external 5V 15A supply with automatic {MAX_CURRENT_MA / 1000:.0f}A current cap."
    )
    print(flush=True)


def main():
    parser = argparse.ArgumentParser(
        description="Interactive LED playground: letters pick patterns, F-keys pick palettes, [ / ] adjust brightness, Ctrl toggles LEDs on/off."
    )
    parser.add_argument(
        "--pin", type=int, default=GPIO_PIN, help=f"GPIO pin (default: {GPIO_PIN})"
    )
    parser.add_argument(
        "--num-leds",
        type=int,
        default=NUM_LEDS,
        help=f"number of LEDs in the strip (default: {NUM_LEDS})",
    )
    parser.add_argument(
        "--speed",
        type=int,
        default=5,
        choices=range(MIN_SPEED, MAX_SPEED + 1),
        help=f"starting speed from {MIN_SPEED} to {MAX_SPEED} (default: 5)",
    )
    parser.add_argument(
        "--brightness",
        type=int,
        default=DEFAULT_BRIGHTNESS,
        help=f"starting brightness percentage ({MIN_BRIGHTNESS}..{MAX_BRIGHTNESS}, default: {DEFAULT_BRIGHTNESS})",
    )
    args = parser.parse_args()

    if args.num_leds < 1:
        parser.error("--num-leds must be at least 1")
    if not MIN_BRIGHTNESS <= args.brightness <= MAX_BRIGHTNESS:
        parser.error(
            f"--brightness must be between {MIN_BRIGHTNESS} and {MAX_BRIGHTNESS}"
        )

    try:
        current_nice = os.nice(0)
        if current_nice > -10:
            os.nice(-10 - current_nice)
    except OSError:
        pass

    num_leds = args.num_leds
    speed = args.speed
    brightness = args.brightness
    color_index = 0
    color = COLORS[color_index]
    palette_key = None  # None when using a single color, or "F1".."F12"
    pattern_index = 0
    pattern = PATTERNS[pattern_index]
    pattern.reset(num_leds)
    step = 0
    shift_offset = 0  # Cumulative Left/Right shift preserved across Space resume
    paused = False
    blackout = False  # True when Ctrl has turned off all LEDs & paused
    manual_entries = None  # List of (index, rgb) when arrow keys take over
    last_entries = [(0, color)]

    strip = WS2812BStrip(pin=args.pin, num_leds=num_leds)
    next_frame = time.monotonic()

    running = True

    def _handle_sigterm(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _handle_sigterm)

    def show_status():
        print_status(
            pattern,
            color_index,
            color,
            palette_key,
            speed,
            paused,
            manual_entries,
            blackout,
            num_leds,
            brightness,
        )

    print_help()
    show_status()

    def snapshot_active_entries():
        if manual_entries is not None:
            return manual_entries
        frame = {}
        for index, rgb in sorted(last_entries, key=lambda item: sum(item[1])):
            if 0 <= index < num_leds and any(rgb):
                frame[index] = rgb
        if frame:
            return list(frame.items())
        return [(0, color)]

    def recolor_manual_entries():
        nonlocal manual_entries
        if manual_entries is None:
            return
        if palette_key is not None:
            _, palette_colors = PALETTES[palette_key]
            manual_entries = apply_palette(
                manual_entries, palette_colors, step, num_leds
            )
        else:
            manual_entries = [
                (idx, scale(color, max(rgb) / 255.0 if any(rgb) else 1.0))
                for idx, rgb in manual_entries
            ]

    def render_current_frame():
        nonlocal last_entries
        if blackout:
            strip.clear()
            strip.show()
            return
        if manual_entries is not None:
            entries = manual_entries
        else:
            step_size = step_size_for_speed(speed)
            if palette_key is not None:
                _, palette_colors = PALETTES[palette_key]
                base_color = sample_palette(palette_colors, (step * 0.02) % 1.0)
                entries = pattern.render(step, base_color, num_leds, step_size)
                if shift_offset:
                    entries = [
                        ((idx + shift_offset) % num_leds, rgb)
                        for idx, rgb in entries
                    ]
                entries = apply_palette(entries, palette_colors, step, num_leds)
            else:
                entries = pattern.render(step, color, num_leds, step_size)
                if shift_offset:
                    entries = [
                        ((idx + shift_offset) % num_leds, rgb)
                        for idx, rgb in entries
                    ]
        last_entries = entries
        draw(strip, entries, num_leds, brightness)

    try:
        strip.clear()
        strip.show()
        with Keyboard() as keyboard:
            while running:
                if blackout or paused or manual_entries is not None:
                    wait = 0.05
                else:
                    wait = max(0.0, min(0.05, next_frame - time.monotonic()))
                while running:
                    key = keyboard.read_key(timeout=wait)
                    wait = 0.0
                    if key is None:
                        break
                    if key == "CTRL":
                        blackout = not blackout
                        if blackout:
                            strip.clear()
                            strip.show()
                        else:
                            # Turn everything back on and resume running pattern
                            paused = False
                            manual_entries = None
                            render_current_frame()
                            next_frame = time.monotonic() + interval_for_speed(
                                speed
                            )
                        show_status()
                    elif key in COLOR_KEYS:
                        color_index = COLOR_KEYS.index(key)
                        color = COLORS[color_index]
                        palette_key = None
                        recolor_manual_entries()
                        show_status()
                        render_current_frame()
                        next_frame = time.monotonic() + interval_for_speed(speed)
                    elif key in PALETTES:
                        palette_key = key
                        recolor_manual_entries()
                        show_status()
                        render_current_frame()
                        next_frame = time.monotonic() + interval_for_speed(speed)
                    elif len(key) == 1 and key in PATTERN_BY_LETTER:
                        pattern_index, pattern = PATTERN_BY_LETTER[key]
                        pattern.reset(num_leds)
                        step = 0
                        shift_offset = 0
                        paused = False
                        blackout = False
                        manual_entries = None
                        show_status()
                        next_frame = time.monotonic()
                    elif key in ("\r", "\n"):
                        pattern_index = (pattern_index + 1) % len(PATTERNS)
                        pattern = PATTERNS[pattern_index]
                        pattern.reset(num_leds)
                        step = 0
                        shift_offset = 0
                        paused = False
                        blackout = False
                        manual_entries = None
                        show_status()
                        next_frame = time.monotonic()
                    elif key == " ":
                        if blackout:
                            blackout = False
                            paused = False
                            manual_entries = None
                        elif manual_entries is not None:
                            # Resume pattern animation from manual mode
                            manual_entries = None
                            paused = False
                        else:
                            paused = not paused
                        show_status()
                        next_frame = time.monotonic()
                    elif key in ("+", "="):
                        speed = min(MAX_SPEED, speed + 1)
                        show_status()
                        if paused:
                            render_current_frame()
                        next_frame = time.monotonic()
                    elif key in ("-", "_"):
                        speed = max(MIN_SPEED, speed - 1)
                        show_status()
                        if paused:
                            render_current_frame()
                        next_frame = time.monotonic()
                    elif key in ("]", "}", "BRIGHT_UP"):
                        brightness = min(
                            MAX_BRIGHTNESS, brightness + BRIGHTNESS_STEP
                        )
                        show_status()
                        if not blackout:
                            render_current_frame()
                    elif key in ("[", "{", "BRIGHT_DOWN"):
                        brightness = max(
                            MIN_BRIGHTNESS, brightness - BRIGHTNESS_STEP
                        )
                        show_status()
                        if not blackout:
                            render_current_frame()
                    elif key == "RIGHT":
                        base_entries = snapshot_active_entries()
                        shift_offset = (shift_offset + 1) % num_leds
                        manual_entries = [
                            ((idx + 1) % num_leds, rgb)
                            for idx, rgb in base_entries
                        ]
                        paused = True
                        blackout = False
                        show_status()
                        render_current_frame()
                    elif key == "LEFT":
                        base_entries = snapshot_active_entries()
                        shift_offset = (shift_offset - 1) % num_leds
                        manual_entries = [
                            ((idx - 1) % num_leds, rgb)
                            for idx, rgb in base_entries
                        ]
                        paused = True
                        blackout = False
                        show_status()
                        render_current_frame()
                    elif key == "UP":
                        color_index = (color_index + 1) % len(COLORS)
                        color = COLORS[color_index]
                        palette_key = None
                        recolor_manual_entries()
                        show_status()
                        render_current_frame()
                    elif key == "DOWN":
                        color_index = (color_index - 1) % len(COLORS)
                        color = COLORS[color_index]
                        palette_key = None
                        recolor_manual_entries()
                        show_status()
                        render_current_frame()

                if not running:
                    break

                now = time.monotonic()
                if (
                    not blackout
                    and not paused
                    and manual_entries is None
                    and now >= next_frame
                ):
                    render_current_frame()
                    step += step_size_for_speed(speed)
                    next_frame = now + interval_for_speed(speed)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            strip.clear()
            strip.show()
        finally:
            strip.close()
        print("\nGoodbye!", flush=True)


if __name__ == "__main__":
    main()
