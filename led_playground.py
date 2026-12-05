#!/usr/bin/env python3
"""Interactive WS2812B playground for kids.

Controls while the program is running:
  a-z        choose a pattern (26 patterns, one for every letter!)
  Enter      cycle to the next pattern
  0-9        choose a single LED color
  F1-F12     choose a color palette (Rainbow, Cool, Warm, Pastel, etc.)
  + / -      faster / slower (up to turbo speed with 1-5 LED block steps)
  Space      pause / resume the current pattern
  Ctrl       turn off all LEDs & pause; press Ctrl again to turn back on & resume
  Left/Right stop the pattern and move one LED left or right
  Up/Down    cycle through colors
  Esc        quit (Ctrl+C also quits)

Reads both terminal input (stdin, including Kitty/xterm modifyOtherKeys for
standalone Ctrl) and Linux /dev/input/event* keyboard devices (so Left/Right
Ctrl and all keys work even when running headless or as a background startup
service).

Safety: the strip is powered from the Pi's 5V rail, so no pattern ever lights
more than MAX_ACTIVE_LEDS (5) pixels at once.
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

from first_led_red import GPIO_PIN, MAX_ACTIVE_LEDS, NUM_LEDS, WS2812BStrip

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
    (255, 0, 0),
    (255, 128, 0),
    (255, 255, 0),
    (0, 255, 0),
    (0, 255, 255),
    (0, 0, 255),
    (128, 0, 255),
    (255, 0, 255),
    (255, 105, 180),
    (255, 255, 255),
]

PALETTES = {
    "F1": (
        "Rainbow",
        [
            (255, 0, 0),
            (255, 128, 0),
            (255, 255, 0),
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
            (255, 60, 0),
            (255, 128, 0),
            (255, 200, 0),
            (255, 40, 80),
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
            (255, 255, 0),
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
# Speeds 11..14 engage chase-style block steps (--step 2..5) at zero delay so
# the pattern sweeps across the strip up to 5x faster while covering every LED!
MIN_SPEED = 1
MAX_BASE_SPEED = 10
MAX_SPEED = 14
BASE_INTERVAL = 0.30  # seconds per frame at speed 1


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
    """Return the chase --step size (1..5) for the current speed setting."""
    if speed <= MAX_BASE_SPEED:
        return 1
    return min(MAX_ACTIVE_LEDS, 1 + (speed - MAX_BASE_SPEED))


def expand_block(position, step_size, color, num_leds, limit=MAX_ACTIVE_LEDS):
    """Expand a single pixel at `position` into a block of `step_size` LEDs."""
    count = max(1, min(step_size, limit, num_leds))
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
        # Classic arcade pac-pellet chase: a chaser pursuing glowing dots
        lead = (step * step_size) % num_leds
        if step_size > 1:
            return expand_block(lead, step_size, color, num_leds)
        entries = [(lead, color)]
        for i in range(1, MAX_ACTIVE_LEDS):
            pellet = ((step // 3) * step_size + lead + i * 6) % num_leds
            brightness = 0.85 if (step + i) % 2 == 0 else 0.35
            entries.append((pellet, scale(color, brightness)))
        return entries


class Bouncer(Pattern):
    key = "b"
    name = "Bouncer"

    def render(self, step, color, num_leds, step_size=1):
        span = max(0, num_leds - step_size)
        start = pingpong(step * step_size, span)
        return [
            (min(num_leds - 1, start + i), color) for i in range(step_size)
        ]


class Caterpillar(Pattern):
    key = "c"
    name = "Caterpillar"

    def render(self, step, color, num_leds, step_size=1):
        head = (step * step_size) % num_leds
        inching = 1 + (step // 2) % MAX_ACTIVE_LEDS
        length = min(max(step_size, inching), MAX_ACTIVE_LEDS, num_leds)
        return [
            ((head - i) % num_leds, scale(color, 1.0 - i * 0.12))
            for i in range(length)
        ]


class Dash(Pattern):
    key = "d"
    name = "Dash"

    def render(self, step, color, num_leds, step_size=1):
        # High-speed 5-LED block dash across the strip (like chase.py --step 5)
        length = min(MAX_ACTIVE_LEDS, num_leds)
        span = max(0, num_leds - length)
        start = pingpong(step * step_size, span)
        return [((start + i) % num_leds, color) for i in range(length)]


class Echo(Pattern):
    key = "e"
    name = "Echo"

    def render(self, step, color, num_leds, step_size=1):
        # Bouncing pulse with spaced echoing afterimages behind it
        lead = pingpong(step * step_size, num_leds - 1)
        spacing = max(2, step_size * 2)
        factors = (1.0, 0.65, 0.4, 0.25, 0.14)
        return [
            ((lead - i * spacing) % num_leds, scale(color, factor))
            for i, factor in enumerate(factors)
        ]


class Fireflies(Pattern):
    key = "f"
    name = "Fireflies"

    def __init__(self):
        self.rng = random.Random()
        self.slots = []

    def _new_drift(self):
        return self.rng.choice((-1, 1)) * self.rng.uniform(0.15, 0.6)

    def reset(self, num_leds):
        self.slots = []
        for _ in range(MAX_ACTIVE_LEDS):
            self.slots.append(
                {
                    "position": self.rng.uniform(0, num_leds),
                    "phase": self.rng.random(),
                    "rate": self.rng.uniform(0.025, 0.06),
                    "drift": self._new_drift(),
                }
            )

    def render(self, step, color, num_leds, step_size=1):
        if not self.slots:
            self.reset(num_leds)
        entries = []
        for slot in self.slots:
            slot["phase"] += slot["rate"] * step_size
            if slot["phase"] >= 1.0:
                slot["phase"] %= 1.0
                slot["drift"] = self._new_drift()
            slot["position"] = (
                slot["position"] + slot["drift"] * step_size
            ) % num_leds
            brightness = 0.1 + 0.9 * math.sin(math.pi * slot["phase"])
            entries.append(
                (int(slot["position"]) % num_leds, scale(color, brightness))
            )
        return entries


class Gallop(Pattern):
    key = "g"
    name = "Gallop"

    def render(self, step, color, num_leds, step_size=1):
        # Rhythmic horse-gallop cadence: quick-quick-pause stride
        cycle = step // 4
        phase = step % 4
        offsets = (0, 2, 5, 5)
        stride = (cycle * 6 + offsets[phase]) * step_size
        head = stride % num_leds
        if step_size >= 3:
            return expand_block(head, step_size, color, num_leds)
        return [
            (head, color),
            ((head - 1) % num_leds, scale(color, 0.7)),
            ((head - 3) % num_leds, scale(color, 0.45)),
            ((head - 4) % num_leds, scale(color, 0.25)),
        ]


class Heartbeat(Pattern):
    key = "h"
    name = "Heartbeat"

    def render(self, step, color, num_leds, step_size=1):
        # Lub-dub pulse that can also drift along the strip when step_size > 1
        center = (num_leds // 2 + (step * (step_size - 1))) % num_leds
        start = (center - 2) % num_leds
        length = min(MAX_ACTIVE_LEDS, num_leds)
        phase = (step * step_size) % 28
        if phase < 3:
            brightness = 1.0
        elif phase < 5:
            brightness = 0.25
        elif phase < 8:
            brightness = 0.9
        elif phase < 11:
            brightness = 0.2
        else:
            brightness = 0.06
        return [
            ((start + i) % num_leds, scale(color, brightness))
            for i in range(length)
        ]


class Inchworm(Pattern):
    key = "i"
    name = "Inchworm"

    def render(self, step, color, num_leds, step_size=1):
        # Stretches its head forward, then pulls its tail up to meet the head
        cycle = step // 8
        phase = step % 8
        base = (cycle * 4 * step_size) % num_leds
        if phase < 4:
            # Stretching out from 1 to 5 LEDs
            length = min(MAX_ACTIVE_LEDS, 1 + phase)
            start = base
        else:
            # Pulling the tail forward
            shift = phase - 3
            length = max(1, MAX_ACTIVE_LEDS - shift)
            start = (base + shift * step_size) % num_leds
        return [
            ((start + i * step_size) % num_leds, color) for i in range(length)
        ]


class Juggle(Pattern):
    key = "j"
    name = "Juggle"

    def render(self, step, color, num_leds, step_size=1):
        # Three balls being juggled out of phase across the strip
        entries = []
        for i in range(3):
            position = pingpong(
                step * step_size * (i + 1) + i * (num_leds // 3), num_leds - 1
            )
            entries.append((position, scale(color, 1.0 - i * 0.22)))
        return entries


class Kaleidoscope(Pattern):
    key = "k"
    name = "Kaleidoscope"

    def render(self, step, color, num_leds, step_size=1):
        # Four-way symmetric mirrored reflections with a glowing center jewel
        quarter = max(1, num_leds // 4)
        offset = pingpong(step * step_size, quarter - 1)
        center = num_leds // 2
        entries = [
            (offset, color),
            (num_leds - 1 - offset, color),
            ((center - offset) % num_leds, scale(color, 0.7)),
            ((center + offset) % num_leds, scale(color, 0.7)),
            (center, scale(color, 0.45)),
        ]
        return entries


class Lighthouse(Pattern):
    key = "l"
    name = "Lighthouse"

    def render(self, step, color, num_leds, step_size=1):
        # Rotating beacon beam with bright core and soft side glow
        center = (step * step_size) % num_leds
        profile = ((-2, 0.18), (-1, 0.55), (0, 1.0), (1, 0.55), (2, 0.18))
        return [
            ((center + offset) % num_leds, scale(color, factor))
            for offset, factor in profile
        ]


class Meteor(Pattern):
    key = "m"
    name = "Meteor"
    TRAIL = (1.0, 0.65, 0.4, 0.22, 0.1)

    def render(self, step, color, num_leds, step_size=1):
        head = (step * step_size) % num_leds
        return [
            ((head - offset) % num_leds, scale(color, factor))
            for offset, factor in enumerate(self.TRAIL)
        ]


class Nova(Pattern):
    key = "n"
    name = "Nova"

    def render(self, step, color, num_leds, step_size=1):
        # Supernova: bright core star that blasts shockwave rings outward
        span = max(1, num_leds // 2)
        radius = (step * step_size) % span
        center = num_leds // 2
        fade = max(0.15, 1.0 - (radius / span) * 0.85)
        return [
            (center, scale(color, 0.5 + 0.5 * (1.0 - fade))),
            ((center - radius) % num_leds, scale(color, fade)),
            ((center + radius) % num_leds, scale(color, fade)),
            ((center - radius // 2) % num_leds, scale(color, fade * 0.6)),
            ((center + radius // 2) % num_leds, scale(color, fade * 0.6)),
        ]


class Orbit(Pattern):
    key = "o"
    name = "Orbit"

    def render(self, step, color, num_leds, step_size=1):
        base = (step * 2 * step_size) % num_leds
        return [
            (
                (base + i * num_leds // MAX_ACTIVE_LEDS) % num_leds,
                color if i % 2 == 0 else scale(color, 0.55),
            )
            for i in range(MAX_ACTIVE_LEDS)
        ]


class Prism(Pattern):
    key = "p"
    name = "Prism"

    def render(self, step, color, num_leds, step_size=1):
        red, green, blue = color
        hue, saturation, value = colorsys.rgb_to_hsv(
            red / 255.0, green / 255.0, blue / 255.0
        )
        length = min(MAX_ACTIVE_LEDS, num_leds)
        start = (step * step_size) % num_leds
        entries = []
        for i in range(length):
            if saturation < 0.05:
                factor = 0.45 + 0.55 * (i + 1) / length
                rgb = scale(color, factor)
            else:
                shifted = (
                    hue + (i - 2) * 0.05 + step * step_size * 0.004
                ) % 1.0
                r, g, b = colorsys.hsv_to_rgb(shifted, saturation, value)
                rgb = (
                    int(round(r * 255)),
                    int(round(g * 255)),
                    int(round(b * 255)),
                )
            entries.append(((start + i) % num_leds, rgb))
        return entries


class Quantum(Pattern):
    key = "q"
    name = "Quantum"

    def __init__(self):
        self.rng = random.Random()
        self.particles = []

    def reset(self, num_leds):
        self.particles = [
            self.rng.randrange(num_leds) for _ in range(MAX_ACTIVE_LEDS)
        ]

    def render(self, step, color, num_leds, step_size=1):
        # Quantum particles that tunnel/teleport across the strip
        if not self.particles:
            self.reset(num_leds)
        jumps = min(MAX_ACTIVE_LEDS, step_size)
        for _ in range(jumps):
            idx = self.rng.randrange(len(self.particles))
            self.particles[idx] = self.rng.randrange(num_leds)
        return [
            (pos, scale(color, 1.0 - i * 0.15))
            for i, pos in enumerate(self.particles)
        ]


class Runner(Pattern):
    key = "r"
    name = "Runner"

    def render(self, step, color, num_leds, step_size=1):
        start = (step * step_size) % num_leds
        return expand_block(start, step_size, color, num_leds)


class Sparkle(Pattern):
    key = "s"
    name = "Sparkle"

    def __init__(self):
        self.rng = random.Random()
        self.slots = []

    def _spawn(self, num_leds):
        return [self.rng.randrange(num_leds), self.rng.randint(4, 14), 0]

    def reset(self, num_leds):
        self.slots = [self._spawn(num_leds) for _ in range(MAX_ACTIVE_LEDS)]

    def render(self, step, color, num_leds, step_size=1):
        if not self.slots:
            self.reset(num_leds)
        entries = []
        for slot in self.slots:
            slot[2] += step_size
            if slot[2] >= slot[1]:
                slot[:] = self._spawn(num_leds)
            position, lifetime, age = slot
            brightness = math.sin(
                math.pi * min(age, lifetime) / max(1, lifetime)
            )
            entries.append((position, scale(color, brightness)))
        return entries


class Twinkle(Pattern):
    key = "t"
    name = "Twinkle"

    def render(self, step, color, num_leds, step_size=1):
        entries = []
        for i in range(MAX_ACTIVE_LEDS):
            position = (
                (i * num_leds) // MAX_ACTIVE_LEDS + step * (step_size - 1)
            ) % num_leds
            brightness = 0.5 + 0.5 * math.sin(step * step_size * 0.18 + i * 1.9)
            if brightness < 0.15:
                brightness = 0.0
            entries.append((position, scale(color, brightness)))
        return entries


class UFO(Pattern):
    key = "u"
    name = "UFO"

    def render(self, step, color, num_leds, step_size=1):
        # Hovering saucer that glides, pauses to beam, and zips away
        saucer = int(
            (num_leds - 1)
            * (
                0.5
                + 0.45 * math.sin(step * step_size * 0.04)
                + 0.05 * math.sin(step * step_size * 0.23)
            )
        )
        pulse = 0.4 + 0.6 * (0.5 + 0.5 * math.sin(step * step_size * 0.5))
        return [
            ((saucer - 2) % num_leds, scale(color, 0.25 * pulse)),
            ((saucer - 1) % num_leds, scale(color, 0.65)),
            (saucer % num_leds, color),
            ((saucer + 1) % num_leds, scale(color, 0.65)),
            ((saucer + 2) % num_leds, scale(color, 0.25 * pulse)),
        ]


class Vortex(Pattern):
    key = "v"
    name = "Vortex"

    def render(self, step, color, num_leds, step_size=1):
        # Two lights spiraling inward from the ends toward the center vortex
        span = max(1, (num_leds - 1) // 2)
        offset = (step * step_size) % (span + 1)
        left = offset
        right = num_leds - 1 - offset
        entries = [(left, color), (right, color)]
        if left > 0:
            entries.append((left - 1, scale(color, 0.4)))
        if right < num_leds - 1:
            entries.append((right + 1, scale(color, 0.4)))
        entries.append((num_leds // 2, scale(color, 0.35)))
        return entries


class Wave(Pattern):
    key = "w"
    name = "Wave"

    def render(self, step, color, num_leds, step_size=1):
        entries = []
        for i in range(MAX_ACTIVE_LEDS):
            position = (
                (i * num_leds) // MAX_ACTIVE_LEDS + step * (step_size - 1)
            ) % num_leds
            brightness = 0.5 + 0.5 * math.sin(
                step * step_size * 0.22 - i * 2 * math.pi / MAX_ACTIVE_LEDS
            )
            entries.append((position, scale(color, 0.08 + 0.92 * brightness)))
        return entries


class XRay(Pattern):
    key = "x"
    name = "X-Ray"

    def render(self, step, color, num_leds, step_size=1):
        # Two crossing scanner beams that pass through each other in an X
        span = max(1, num_leds - 1)
        pos = pingpong(step * step_size, span)
        mirror = num_leds - 1 - pos
        entries = [
            (pos, color),
            (mirror, color),
        ]
        if pos + 1 < num_leds:
            entries.append((pos + 1, scale(color, 0.35)))
        if mirror - 1 >= 0:
            entries.append((mirror - 1, scale(color, 0.35)))
        return entries


class YoYo(Pattern):
    key = "y"
    name = "Yo-Yo"

    def render(self, step, color, num_leds, step_size=1):
        # Throws out to increasing distances and snaps back to index 0
        throws = (
            num_leds // 4,
            num_leds // 2,
            (3 * num_leds) // 4,
            num_leds - 1,
        )
        period = 60
        scaled_step = step * step_size
        throw_idx = (scaled_step // period) % len(throws)
        reach = max(1, throws[throw_idx])
        phase = (scaled_step % period) / period
        tip = int(round(reach * math.sin(math.pi * phase)))
        entries = [(0, scale(color, 0.45)), (tip, color)]
        if tip > 0:
            entries.append((max(0, tip - 1), scale(color, 0.55)))
            entries.append((max(0, tip // 2), scale(color, 0.25)))
        return entries


class Zipper(Pattern):
    key = "z"
    name = "Zipper"

    def render(self, step, color, num_leds, step_size=1):
        span = max(0, (num_leds - 2) // 2)
        offset = pingpong(step * step_size, span)
        return [
            (offset, color),
            (min(num_leds - 1, offset + 1), color),
            (max(0, num_leds - 1 - offset), scale(color, 0.6)),
            (max(0, num_leds - 2 - offset), scale(color, 0.6)),
        ]


PATTERNS = [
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
    44: "z",
    45: "x",
    46: "c",
    47: "v",
    48: "b",
    49: "n",
    50: "m",
    57: " ",  # Space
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
    105: "LEFT",
    106: "RIGHT",
    108: "DOWN",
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
        self.last_rescan = 0.0
        self.ctrl_held = False
        self.ctrl_combo_used = False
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
        current_paths = set(glob.glob("/dev/input/event*"))
        for path in list(self.evdev_files):
            if path not in current_paths:
                try:
                    self.evdev_files.pop(path).close()
                except OSError:
                    pass
        for path in sorted(current_paths):
            if path in self.evdev_files:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                if self._is_keyboard_device(fd):
                    self.evdev_files[path] = os.fdopen(fd, "rb", buffering=0)
                else:
                    os.close(fd)
            except OSError:
                pass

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

        # Only trigger on key press (1) or autorepeat (2) for arrows / + / -
        if value == 1 or (value == 2 and mapped in ("LEFT", "RIGHT", "UP", "DOWN", "+", "-")):
            if self.ctrl_held and mapped == "c":
                self.ctrl_combo_used = True
                raise KeyboardInterrupt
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

        try:
            readable, _, _ = select.select(watch_list, [], [], timeout)
        except (OSError, ValueError):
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
        return None


def apply_palette(entries, palette_colors, step, num_leds):
    """Recolor pattern entries using the active color palette."""
    if not palette_colors or not entries:
        return entries
    recolored = []
    total = len(entries)
    for idx, (position, rgb) in enumerate(entries):
        # Preserve each pixel's relative brightness from the pattern
        brightness = max(rgb) / 255.0 if rgb else 1.0
        # Spread palette colors across both the strip and the active pixels
        pos_norm = (
            position / max(1, num_leds)
            + idx / max(1, total * 2)
            + step * 0.015
        ) % 1.0
        base_color = sample_palette(palette_colors, pos_norm)
        recolored.append((position, scale(base_color, brightness)))
    return recolored


def draw(strip, entries, num_leds):
    """Show the brightest color for each lit pixel, never more than 5."""
    frame = {}
    # Draw dimmer pixels first so a brighter overlapping pixel wins.
    for index, rgb in sorted(entries, key=lambda item: sum(item[1])):
        if 0 <= index < num_leds:
            frame[index] = rgb
    if len(frame) > MAX_ACTIVE_LEDS:
        raise RuntimeError(
            f"Pattern tried to light {len(frame)} LEDs; "
            f"the safety limit is {MAX_ACTIVE_LEDS}."
        )
    strip.clear()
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
    manual_pos=None,
    blackout=False,
):
    step_size = step_size_for_speed(speed)
    step_note = f" (step {step_size})" if step_size > 1 else ""
    if palette_key is not None:
        palette_name, _ = PALETTES[palette_key]
        color_desc = f"palette {palette_key} {palette_name:<8}"
    else:
        red, green, blue = color
        color_desc = (
            f"color {color_index} {COLOR_NAMES[color_index]:<7} "
            f"RGB {red},{green},{blue}"
        )

    if blackout:
        mode_desc = (
            f"[OFF / PAUSED] ({pattern.key.upper()}:{pattern.name}) "
            f"- press Ctrl to turn LEDs back on & resume"
        )
    elif manual_pos is not None:
        mode_desc = f"[MANUAL] LED {manual_pos + 1}/{NUM_LEDS} (index {manual_pos})"
    else:
        state_note = " [PAUSED]" if paused else ""
        mode_desc = (
            f"[{pattern.key.upper()}] {pattern.name:<13} "
            f"speed {speed}/{MAX_SPEED}{step_note}{state_note}"
        )
    print(f"{mode_desc}  |  {color_desc}", flush=True)


def print_help():
    print("=" * 74)
    print(" LED Playground")
    print("=" * 74)
    print(" a-z          choose pattern (26 patterns, A to Z!)")
    print(" Enter        next pattern")
    print(" 0-9          choose solid color")
    print(" Up / Down    cycle through colors")
    print(" F1-F12       choose color palette:")
    print("                F1 Rainbow   F2 Cool     F3 Warm     F4 Pastel")
    print("                F5 Ocean     F6 Forest   F7 Sunset   F8 Neon")
    print("                F9 Candy     F10 Fire    F11 Ice     F12 Galaxy")
    print(" + / -        faster / slower (speeds 11-14 use --step 2..5 block boost!)")
    print(" Space        pause / resume pattern")
    print(" Ctrl         turn OFF all LEDs & pause; Ctrl again turns ON & resumes")
    print(" Left / Right stop pattern and step one LED left or right")
    print(" Esc          quit (or Ctrl+C)")
    print("-" * 74)
    row = []
    for p in PATTERNS:
        row.append(f"{p.key.upper()}:{p.name:<12}")
        if len(row) == 4:
            print(" " + " ".join(row))
            row = []
    if row:
        print(" " + " ".join(row))
    print("-" * 74)
    print(f" Safety: never more than {MAX_ACTIVE_LEDS} LEDs are lit at once.")
    print(flush=True)


def main():
    parser = argparse.ArgumentParser(
        description="Interactive LED playground: letters pick patterns, F-keys pick palettes, Ctrl toggles LEDs on/off."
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
    args = parser.parse_args()

    if args.num_leds < 1:
        parser.error("--num-leds must be at least 1")

    num_leds = args.num_leds
    speed = args.speed
    color_index = 0
    color = COLORS[color_index]
    palette_key = None  # None when using a single color, or "F1".."F12"
    pattern_index = 0
    pattern = PATTERNS[pattern_index]
    pattern.reset(num_leds)
    step = 0
    paused = False
    blackout = False  # True when Ctrl has turned off all LEDs & paused
    manual_pos = None  # Set to an LED index when arrow keys take over
    last_entries = [(0, color)]

    strip = WS2812BStrip(
        pin=args.pin, num_leds=num_leds, max_active=MAX_ACTIVE_LEDS
    )
    next_frame = time.monotonic()

    running = True

    def _handle_sigterm(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _handle_sigterm)

    print_help()
    print_status(
        pattern,
        color_index,
        color,
        palette_key,
        speed,
        paused,
        manual_pos,
        blackout,
    )

    def current_active_led():
        if manual_pos is not None:
            return manual_pos
        if last_entries:
            # Pick the brightest lit LED as the starting point for arrow stepping
            brightest = max(last_entries, key=lambda item: sum(item[1]))
            return brightest[0] % num_leds
        return 0

    def render_current_frame():
        nonlocal last_entries
        if blackout:
            strip.clear()
            strip.show()
            return
        if manual_pos is not None:
            if palette_key is not None:
                _, palette_colors = PALETTES[palette_key]
                active_color = sample_palette(
                    palette_colors, manual_pos / max(1, num_leds)
                )
            else:
                active_color = color
            entries = [(manual_pos, active_color)]
        else:
            step_size = step_size_for_speed(speed)
            if palette_key is not None:
                _, palette_colors = PALETTES[palette_key]
                base_color = sample_palette(palette_colors, (step * 0.02) % 1.0)
                entries = pattern.render(step, base_color, num_leds, step_size)
                entries = apply_palette(entries, palette_colors, step, num_leds)
            else:
                entries = pattern.render(step, color, num_leds, step_size)
        last_entries = entries
        draw(strip, entries, num_leds)

    try:
        strip.clear()
        strip.show()
        with Keyboard() as keyboard:
            while running:
                key = keyboard.read_key(timeout=0.005)
                if key is not None:
                    if key == "ESC":
                        running = False
                        continue
                    elif key == "CTRL":
                        blackout = not blackout
                        if blackout:
                            strip.clear()
                            strip.show()
                        else:
                            # Turn everything back on and resume running pattern
                            paused = False
                            manual_pos = None
                            render_current_frame()
                            next_frame = time.monotonic() + interval_for_speed(
                                speed
                            )
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                    elif key in "0123456789":
                        color_index = int(key)
                        color = COLORS[color_index]
                        palette_key = None
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        render_current_frame()
                        next_frame = time.monotonic() + interval_for_speed(speed)
                    elif key in PALETTES:
                        palette_key = key
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        render_current_frame()
                        next_frame = time.monotonic() + interval_for_speed(speed)
                    elif len(key) == 1 and key.lower() in PATTERN_BY_LETTER:
                        pattern_index, pattern = PATTERN_BY_LETTER[key.lower()]
                        pattern.reset(num_leds)
                        step = 0
                        paused = False
                        blackout = False
                        manual_pos = None
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        next_frame = time.monotonic()
                    elif key in ("\r", "\n"):
                        pattern_index = (pattern_index + 1) % len(PATTERNS)
                        pattern = PATTERNS[pattern_index]
                        pattern.reset(num_leds)
                        step = 0
                        paused = False
                        blackout = False
                        manual_pos = None
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        next_frame = time.monotonic()
                    elif key == " ":
                        if blackout:
                            blackout = False
                            paused = False
                            manual_pos = None
                        elif manual_pos is not None:
                            # Resume pattern animation from manual mode
                            manual_pos = None
                            paused = False
                        else:
                            paused = not paused
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        next_frame = time.monotonic()
                    elif key in ("+", "="):
                        speed = min(MAX_SPEED, speed + 1)
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        next_frame = time.monotonic()
                    elif key in ("-", "_"):
                        speed = max(MIN_SPEED, speed - 1)
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        next_frame = time.monotonic()
                    elif key == "RIGHT":
                        base_pos = current_active_led()
                        manual_pos = (base_pos + 1) % num_leds
                        paused = True
                        blackout = False
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        render_current_frame()
                    elif key == "LEFT":
                        base_pos = current_active_led()
                        manual_pos = (base_pos - 1) % num_leds
                        paused = True
                        blackout = False
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        render_current_frame()
                    elif key == "UP":
                        color_index = (color_index + 1) % len(COLORS)
                        color = COLORS[color_index]
                        palette_key = None
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        render_current_frame()
                    elif key == "DOWN":
                        color_index = (color_index - 1) % len(COLORS)
                        color = COLORS[color_index]
                        palette_key = None
                        print_status(
                            pattern,
                            color_index,
                            color,
                            palette_key,
                            speed,
                            paused,
                            manual_pos,
                            blackout,
                        )
                        render_current_frame()

                now = time.monotonic()
                if (
                    not blackout
                    and not paused
                    and manual_pos is None
                    and now >= next_frame
                ):
                    render_current_frame()
                    step += 1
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
