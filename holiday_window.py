#!/usr/bin/env python3
"""Chill, evolving 4-sided holiday window light display for a 277-LED WS2812B strip.

Designed for all-day / all-evening holiday ambience:
  - Calm, cozy, non-flashy animations crafted for the 4-sided window layout
    (40 left-upper + 59 top + 79 right + 59 bottom + 40 left-lower).
  - 12 distinct scenes that slowly evolve internally and crossfade smoothly
    into one another (no abrupt cuts, no repetitive loops).
  - Automatically adapts mood, scene selection, and brightness throughout the
    day (morning frost -> golden twilight -> cozy evening -> peaceful night).
  - Cleanly fades out and clears the strip on Ctrl+C / SIGTERM.

Examples:
  python3 holiday_window.py                       # auto all-day holiday mode
  python3 holiday_window.py --brightness 75       # set max brightness (default 65%)
  python3 holiday_window.py --scene-minutes 5     # hold each scene ~5 minutes
  python3 holiday_window.py --scene winter_aurora # lock to a single scene
  python3 holiday_window.py --list-scenes         # list all available scenes
"""

import argparse
import datetime
import math
import random
import signal
import sys
import time

from first_led_red import GPIO_PIN, NUM_LEDS, WS2812BStrip, get_window_geometry

# Default coordinates for local sunset calculation (America/Chicago; override with --lat/--lon)
DEFAULT_LAT = 44.9124
DEFAULT_LON = -93.3188


def compute_sunset_local(date_obj, lat=DEFAULT_LAT, lon=DEFAULT_LON):
    """Return local timezone-aware datetime of sunset for `date_obj` (NOAA algorithm)."""
    local_tz = datetime.datetime.now().astimezone().tzinfo
    # Day of year (1..366)
    n = date_obj.timetuple().tm_yday
    # Approximate solar noon in UTC hours
    lng_hour = lon / 15.0
    t = n + ((18.0 - lng_hour) / 24.0)

    # Sun's mean anomaly (degrees)
    m = (0.9856 * t) - 3.289
    m_rad = math.radians(m)

    # Sun's true longitude (degrees)
    l = m + (1.916 * math.sin(m_rad)) + (0.020 * math.sin(2.0 * m_rad)) + 282.634
    l %= 360.0
    l_rad = math.radians(l)

    # Sun's right ascension (hours)
    ra = math.degrees(math.atan(0.91764 * math.tan(l_rad))) % 360.0
    l_quad = math.floor(l / 90.0) * 90.0
    ra_quad = math.floor(ra / 90.0) * 90.0
    ra = (ra + (l_quad - ra_quad)) / 15.0

    # Sun's declination
    sin_dec = 0.39782 * math.sin(l_rad)
    cos_dec = math.cos(math.asin(sin_dec))

    # Sun's local hour angle for official sunset (zenith = 90.833 deg)
    cos_h = (
        math.cos(math.radians(90.833)) - (sin_dec * math.sin(math.radians(lat)))
    ) / (cos_dec * math.cos(math.radians(lat)))
    cos_h = max(-1.0, min(1.0, cos_h))
    h_hours = math.degrees(math.acos(cos_h)) / 15.0

    # Local mean time of setting -> UTC
    local_mean_t = h_hours + ra - (0.06571 * t) - 6.622
    utc_hours = (local_mean_t - lng_hour) % 24.0

    utc_midnight = datetime.datetime(
        date_obj.year, date_obj.month, date_obj.day, tzinfo=datetime.timezone.utc
    )
    sunset_utc = utc_midnight + datetime.timedelta(hours=utc_hours)
    sunset_local = sunset_utc.astimezone(local_tz)
    # Handle UTC date rollover for western longitudes (e.g. 00:30 UTC next day = 18:30 CST today)
    if sunset_local.date() < date_obj:
        sunset_local += datetime.timedelta(days=1)
    elif sunset_local.date() > date_obj:
        sunset_local -= datetime.timedelta(days=1)
    return sunset_local


def is_in_sunset_schedule(now_local, lat=DEFAULT_LAT, lon=DEFAULT_LON, sunset_offset_min=0.0):
    """Return (active_bool, today_sunset_dt) for the daily sunset -> 12:00 AM schedule."""
    sunset = compute_sunset_local(now_local.date(), lat=lat, lon=lon)
    start_dt = sunset + datetime.timedelta(minutes=sunset_offset_min)
    # Active from sunset until 12:00 AM (end of the same calendar day)
    return (now_local >= start_dt), start_dt

# ---------------------------------------------------------------------------
# Color helpers & holiday palettes (gamma-friendly for WS2812B)
# ---------------------------------------------------------------------------

OFF = (0, 0, 0)
WARM_WHITE = (255, 195, 110)
CHAMPAGNE = (255, 175, 85)
CANDLE = (255, 115, 22)
DEEP_EMBER = (210, 48, 6)
GOLD = (255, 150, 18)
CRANBERRY = (225, 18, 28)
RUBY = (240, 10, 14)
PINE = (12, 140, 32)
EMERALD = (18, 190, 58)
ICE_BLUE = (115, 200, 255)
FROST = (185, 225, 255)
SNOW = (235, 240, 255)
MIDNIGHT = (16, 36, 110)
SAPPHIRE = (24, 72, 225)
TEAL = (18, 175, 165)
PLUM = (135, 32, 165)
SOFT_VIOLET = (110, 55, 185)
TWILIGHT_AMBER = (255, 92, 24)
TWILIGHT_ROSE = (215, 48, 82)

C9_VINTAGE = (RUBY, EMERALD, GOLD, SAPPHIRE, CANDLE, WARM_WHITE)
SOLSTICE_PALETTE = (CRANBERRY, GOLD, PINE, TEAL, SAPPHIRE, PLUM)


def clamp_byte(v):
    if v <= 0.0:
        return 0
    if v >= 255.0:
        return 255
    return int(round(v))


def scale(color, factor):
    if factor <= 0.0:
        return OFF
    if factor >= 1.0:
        return color
    return (
        clamp_byte(color[0] * factor),
        clamp_byte(color[1] * factor),
        clamp_byte(color[2] * factor),
    )


def lerp(c1, c2, t):
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return (
        clamp_byte(c1[0] + (c2[0] - c1[0]) * t),
        clamp_byte(c1[1] + (c2[1] - c1[1]) * t),
        clamp_byte(c1[2] + (c2[2] - c1[2]) * t),
    )


def add_rgb(c1, c2):
    return (
        min(255, c1[0] + c2[0]),
        min(255, c1[1] + c2[1]),
        min(255, c1[2] + c2[2]),
    )


def sample_palette(palette, pos):
    count = len(palette)
    p = (pos % 1.0) * count
    idx = int(p) % count
    frac = p - int(p)
    return lerp(palette[idx], palette[(idx + 1) % count], frac)


def cosine_ease(t):
    t = max(0.0, min(1.0, t))
    return 0.5 - 0.5 * math.cos(math.pi * t)


# ---------------------------------------------------------------------------
# Time-of-day mood & brightness schedule
# ---------------------------------------------------------------------------

PERIOD_SCENES = {
    "morning": [
        "gentle_snowfall",
        "icicle_frost",
        "champagne_fairy",
        "winter_aurora",
        "moonlit_horizon",
        "evergreen_berries",
    ],
    "twilight": [
        "hearth_sill",
        "candlelit_window",
        "winter_aurora",
        "evergreen_berries",
        "corner_lanterns",
        "solstice_prism",
        "vintage_c9",
    ],
    "evening": [
        "vintage_c9",
        "hearth_sill",
        "gentle_snowfall",
        "winter_aurora",
        "evergreen_berries",
        "candlelit_window",
        "peppermint_drift",
        "corner_lanterns",
        "icicle_frost",
        "champagne_fairy",
        "solstice_prism",
        "moonlit_horizon",
    ],
    "night": [
        "candlelit_window",
        "champagne_fairy",
        "moonlit_horizon",
        "hearth_sill",
        "gentle_snowfall",
        "corner_lanterns",
    ],
}


def get_time_period(now=None):
    """Return (period_name, brightness_multiplier, warmth_tint) for local time.

    Both brightness and warmth vary continuously with cosine easing so there are
    never abrupt steps at hour boundaries.
    """
    if now is None:
        now = datetime.datetime.now()
    hour = now.hour + now.minute / 60.0 + now.second / 3600.0

    if 6.0 <= hour < 16.0:
        period = "morning"
        bright_mult = 0.65
        warmth = 0.0
    elif 16.0 <= hour < 19.0:
        period = "twilight"
        t = cosine_ease((hour - 16.0) / 3.0)
        bright_mult = 0.65 + 0.35 * t
        warmth = 0.12 * t
    elif 19.0 <= hour < 22.5:
        period = "evening"
        bright_mult = 1.0
        warmth = 0.12
    else:
        period = "night"
        if hour >= 22.5:
            t = cosine_ease(min(1.0, (hour - 22.5) / 1.0))
            bright_mult = 1.0 - 0.58 * t
            warmth = 0.12 + 0.08 * t
        elif hour < 5.0:
            bright_mult = 0.42
            warmth = 0.20
        else:
            t = cosine_ease((hour - 5.0) / 1.0)
            bright_mult = 0.42 + 0.23 * t
            warmth = 0.20 * (1.0 - t)

    return period, bright_mult, warmth


# ---------------------------------------------------------------------------
# Chill 4-sided window holiday scenes
# ---------------------------------------------------------------------------


class HolidayScene:
    name = "scene"
    title = "Scene"

    def __init__(self, geom, rng):
        self.geom = geom
        self.rng = rng
        self.n = geom.num_leds
        self.variant = {}

    def prepare(self):
        """Randomize subtle per-run variations so the scene never feels identical."""
        self.variant = {
            "dir": self.rng.choice((-1.0, 1.0)),
            "phase": self.rng.uniform(0.0, 2.0 * math.pi),
            "speed": self.rng.uniform(0.85, 1.15),
        }

    def render(self, t, dt):
        raise NotImplementedError


class HearthSillScene(HolidayScene):
    name = "hearth_sill"
    title = "Hearth & Sill"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]
        self.rates = [rng.uniform(0.45, 1.25) for _ in range(self.n)]

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        spd = self.variant.get("speed", 1.0)
        for i in range(self.n):
            y = g.y[i]
            x = g.x[i]
            w = 0.5 + 0.5 * math.sin(t * 1.1 * self.rates[i] * spd + self.phases[i])
            w2 = 0.5 + 0.5 * math.sin(t * 0.45 + x * 2.5 - y * 1.8)
            if y < -0.7:
                # Cozy glowing ember bed along the bottom sill
                col = lerp(DEEP_EMBER, CANDLE, 0.35 + 0.65 * w)
                col = lerp(col, GOLD, max(0.0, w - 0.72) * 2.5)
                out[i] = scale(col, 0.55 + 0.40 * w2)
            elif y < 0.35:
                # Warm firelight gently rising up the left & right sides
                height_fade = max(0.0, 1.0 - (y + 0.7) / 1.15) ** 1.3
                col = lerp(DEEP_EMBER, WARM_WHITE, 0.25 + 0.55 * w * height_fade)
                out[i] = scale(col, (0.14 + 0.62 * height_fade) * (0.7 + 0.3 * w))
            else:
                # Peaceful midnight sky with occasional soft starlight along the top
                tw = (0.5 + 0.5 * math.sin(t * 0.75 * self.rates[i] + self.phases[i])) ** 3.0
                base = scale(MIDNIGHT, 0.35 + 0.20 * w2)
                if i % 6 == 0:
                    base = add_rgb(base, scale(WARM_WHITE, tw * 0.65))
                out[i] = base
        return out


class GentleSnowfallScene(HolidayScene):
    name = "gentle_snowfall"
    title = "Gentle Snowfall"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]
        self.flakes = []

    def prepare(self):
        super().prepare()
        vlen = max(1, len(self.geom.left_t2b))
        # Snowflakes drifting slowly down left (0) and right (1) sides
        self.flakes = [
            [
                i % 2,
                self.rng.uniform(0.0, vlen),
                self.rng.uniform(1.8, 4.0),   # ultra-gentle drifting snowflakes
                self.rng.uniform(0.45, 0.80),
            ]
            for i in range(12)
        ]

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        # Calm winter blue-indigo background across the frame
        for i in range(self.n):
            y = g.y[i]
            x = g.x[i]
            shimmer = 0.5 + 0.5 * math.sin(t * 0.6 + x * 2.2 + self.phases[i] * 0.3)
            if g.side_of[i] == 2:
                # Softly accumulated snowdrift along the bottom sill
                drift = 0.45 + 0.30 * math.sin(x * 3.0 + t * 0.15)
                col = lerp(ICE_BLUE, SNOW, 0.55 + 0.35 * shimmer)
                out[i] = scale(col, drift)
            elif g.side_of[i] == 0:
                # Soft starry frost along the top
                col = lerp(MIDNIGHT, ICE_BLUE, 0.25 + 0.35 * shimmer)
                out[i] = scale(col, 0.45)
                if i % 7 == 0:
                    tw = (0.5 + 0.5 * math.sin(t * 1.1 + self.phases[i])) ** 2.5
                    out[i] = add_rgb(out[i], scale(SNOW, tw * 0.6))
            else:
                # Quiet midnight blue on the vertical sides
                out[i] = scale(MIDNIGHT, 0.30 + 0.15 * ((y + 1.0) * 0.5))

        # Advance snowflakes drifting smoothly down left & right sides (fade in at top, fade out at bottom)
        for fl in self.flakes:
            rail = g.left_t2b if fl[0] == 0 else g.right_t2b
            rlen = len(rail)
            if rlen == 0:
                continue
            fl[1] = (fl[1] + fl[2] * dt) % (rlen + 6.0)
            pos = fl[1] - 3.0
            # Smooth fade-in over top 5 pixels and fade-out over bottom 5 pixels
            edge_fade = min(1.0, max(0.0, pos / 5.0)) * min(1.0, max(0.0, (rlen - 1 - pos) / 5.0))
            if edge_fade <= 0.0:
                continue
            bright = fl[3] * edge_fade
            p0 = int(math.floor(pos))
            for offset in (-3, -2, -1, 0, 1, 2, 3):
                idx_r = p0 + offset
                if 0 <= idx_r < rlen:
                    dist = abs(idx_r - pos)
                    if dist < 3.0:
                        w = math.cos((dist / 3.0) * (math.pi * 0.5)) ** 2.0
                        led = rail[idx_r]
                        out[led] = add_rgb(out[led], scale(FROST, bright * w))
        return out


class VintageC9Scene(HolidayScene):
    name = "vintage_c9"
    title = "Vintage C9 Glow"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]
        self.rates = [rng.uniform(0.28, 0.72) for _ in range(self.n)]

    def prepare(self):
        super().prepare()
        self.variant["bulb_spacing"] = self.rng.choice((5, 6, 7))
        self.variant["offset"] = self.rng.randrange(len(C9_VINTAGE))

    def render(self, t, dt):
        out = [OFF] * self.n
        spacing = self.variant.get("bulb_spacing", 6)
        offset = self.variant.get("offset", 0)
        for i in range(self.n):
            slot = i % spacing
            bulb_idx = (i // spacing + offset) % len(C9_VINTAGE)
            bulb_col = C9_VINTAGE[bulb_idx]
            # Slow organic breathing per bulb so no two bulbs stay in sync
            anchor = (i // spacing) * spacing
            breathe = 0.42 + 0.58 * (
                0.5 + 0.5 * math.sin(t * self.rates[anchor] + self.phases[anchor])
            ) ** 1.4
            if slot == 1 or slot == 2:
                # Warm glowing C9 bulb core (2 adjacent LEDs)
                col = lerp(bulb_col, WARM_WHITE, 0.14 * breathe)
                out[i] = scale(col, breathe * 0.92)
            elif slot == 0 or slot == 3:
                # Soft halo next to the bulb
                out[i] = scale(bulb_col, breathe * 0.22)
            else:
                # Subtle warm pine wire glow between bulbs
                out[i] = scale(PINE, 0.10)
        return out


class WinterAuroraScene(HolidayScene):
    name = "winter_aurora"
    title = "Winter Aurora"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        d = self.variant.get("dir", 1.0)
        p = self.variant.get("phase", 0.0)
        for i in range(self.n):
            x = g.x[i]
            y = g.y[i]
            c1 = 0.5 + 0.5 * math.sin(x * 3.1 + t * 0.35 * d + y * 0.8 + p)
            c2 = 0.5 + 0.5 * math.sin(x * 5.4 - t * 0.24 * d + 1.7)
            c3 = 0.5 + 0.5 * math.sin(x * 8.2 + y * 2.5 + t * 0.48)
            col = lerp(MIDNIGHT, EMERALD, c1)
            col = lerp(col, TEAL, c2 * 0.65)
            col = lerp(col, SOFT_VIOLET, max(0.0, c3 - 0.55) * 1.8)
            # Draped brightest across the top & upper sides, soft reflection on bottom
            sky = 0.28 + 0.72 * ((y + 1.0) * 0.5) ** 0.85
            out[i] = scale(col, (0.28 + 0.72 * c1 * (0.55 + 0.45 * c2)) * sky)
        return out


class IcicleFrostScene(HolidayScene):
    name = "icicle_frost"
    title = "Icicle Frost"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]
        self.drops = []

    def prepare(self):
        super().prepare()
        vlen = max(1, len(self.geom.left_t2b))
        self.drops = [
            [0, self.rng.uniform(0, vlen), self.rng.uniform(3.0, 5.2)],
            [1, self.rng.uniform(0, vlen), self.rng.uniform(3.0, 5.2)],
            [0, self.rng.uniform(0, vlen), self.rng.uniform(2.6, 4.5)],
            [1, self.rng.uniform(0, vlen), self.rng.uniform(2.6, 4.5)],
        ]

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        # Glistening icicle fringe across the entire top
        for k, idx in enumerate(g.top_l2r):
            glint = 0.5 + 0.5 * math.sin(t * 0.9 + k * 0.55 + self.phases[idx] * 0.4)
            col = lerp(ICE_BLUE, SNOW, glint ** 1.6)
            out[idx] = scale(col, 0.42 + 0.52 * glint)

        # Hanging corner icicles along top of left & right sides
        for rail in (g.left_t2b, g.right_t2b):
            icicle_len = min(18, len(rail) // 4)
            for k in range(icicle_len):
                taper = (1.0 - k / max(1, icicle_len)) ** 1.25
                shimmer = 0.65 + 0.35 * math.sin(t * 0.8 + k * 0.4)
                out[rail[k]] = scale(lerp(ICE_BLUE, SNOW, taper * 0.6), taper * shimmer * 0.85)

        # Soft icy sheen on the bottom sill
        for idx in g.bottom:
            w = 0.5 + 0.5 * math.sin(t * 0.4 + g.x[idx] * 3.0)
            out[idx] = scale(lerp(MIDNIGHT, ICE_BLUE, 0.4 + 0.3 * w), 0.32)

        # Delicate slow melting droplets gliding smoothly down left & right sides
        for dr in self.drops:
            rail = g.left_t2b if dr[0] == 0 else g.right_t2b
            rlen = len(rail)
            if rlen == 0:
                continue
            dr[1] = (dr[1] + dr[2] * dt) % (rlen + 24.0)
            pos = dr[1] - 3.0
            edge_fade = min(1.0, max(0.0, pos / 5.0)) * min(1.0, max(0.0, (rlen - 1 - pos) / 5.0))
            if edge_fade <= 0.0:
                continue
            p0 = int(math.floor(pos))
            for offset in (-3, -2, -1, 0, 1, 2, 3):
                idx_r = p0 + offset
                if 0 <= idx_r < rlen:
                    dist = abs(idx_r - pos)
                    if dist < 3.2:
                        w = (math.cos((dist / 3.2) * (math.pi * 0.5)) ** 2.0) * edge_fade
                        col = lerp(ICE_BLUE, SNOW, max(0.0, 1.0 - dist / 2.0))
                        out[rail[idx_r]] = add_rgb(out[rail[idx_r]], scale(col, 0.72 * w))
        return out


class CandlelitWindowScene(HolidayScene):
    name = "candlelit_window"
    title = "Candlelit Window"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        # Warm soft ambient base
        for i in range(self.n):
            breathe = 0.5 + 0.5 * math.sin(t * 0.35 + g.x[i] * 1.4 + g.y[i] * 1.2)
            out[i] = scale(CANDLE, 0.10 + 0.08 * breathe)

        # 3 cozy candles along the bottom sill (left, center, right)
        candles = (
            (-0.68, -1.0, 0.0),
            (0.0, -1.0, 2.1),
            (0.68, -1.0, 4.3),
        )
        for cx, cy, ph in candles:
            # Slow, velvety candle breathing (no harsh rapid flicker)
            glow = (
                0.86
                + 0.09 * math.sin(t * 0.85 + ph)
                + 0.05 * math.sin(t * 1.45 + ph * 1.7)
            )
            for i in range(self.n):
                d = math.hypot((g.x[i] - cx) * 1.1, (g.y[i] - cy) * 0.85)
                if d < 0.72:
                    f = (1.0 - d / 0.72) ** 1.9 * glow
                    col = lerp(CANDLE, WARM_WHITE, max(0.0, 1.0 - d / 0.25))
                    out[i] = add_rgb(out[i], scale(col, f * 0.92))

        # Gentle Star of Bethlehem halo at top-center
        star_breathe = 0.55 + 0.45 * math.sin(t * 0.55)
        for i in range(self.n):
            d_star = math.hypot(g.x[i], g.y[i] - 1.0)
            if d_star < 0.58:
                f = (1.0 - d_star / 0.58) ** 2.2 * star_breathe
                out[i] = add_rgb(out[i], scale(CHAMPAGNE, f * 0.85))
        return out


class EvergreenBerriesScene(HolidayScene):
    name = "evergreen_berries"
    title = "Evergreen & Berries"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]
        self.rates = [rng.uniform(0.3, 0.85) for _ in range(self.n)]

    def render(self, t, dt):
        out = [OFF] * self.n
        for i in range(self.n):
            sway = 0.5 + 0.5 * math.sin(t * 0.45 + i * 0.09)
            base = lerp(PINE, EMERALD, sway * 0.45)
            out[i] = scale(base, 0.42 + 0.22 * sway)
            # Slowly breathing cranberry holly berries
            if i % 11 == 3:
                b = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * self.rates[i] + self.phases[i]))
                out[i] = lerp(out[i], CRANBERRY, b * 0.92)
            # Delicate warm-gold fairy lights tucked into the garland
            elif i % 13 == 8:
                g = (0.5 + 0.5 * math.sin(t * 0.9 * self.rates[i] + self.phases[i])) ** 2.0
                out[i] = add_rgb(out[i], scale(CHAMPAGNE, g * 0.78))
        return out


class PeppermintDriftScene(HolidayScene):
    name = "peppermint_drift"
    title = "Peppermint Drift"

    def render(self, t, dt):
        out = [OFF] * self.n
        d = self.variant.get("dir", 1.0)
        shift = t * 2.8 * d + self.variant.get("phase", 0.0) * 10.0
        stripe_w = 16.0
        for i in range(self.n):
            # Continuous smooth blend: WARM_WHITE <-> GOLD <-> RUBY (zero abrupt threshold jumps!)
            wave = math.sin(((i + shift) / stripe_w) * math.pi)
            if wave >= 0.0:
                u = cosine_ease(wave)
                col = lerp(GOLD, RUBY, u)
                lvl = 0.42 + 0.42 * u
            else:
                u = cosine_ease(-wave)
                col = lerp(GOLD, WARM_WHITE, u)
                lvl = 0.42 + 0.38 * u
            out[i] = scale(col, lvl)
        return out


class CornerLanternsScene(HolidayScene):
    name = "corner_lanterns"
    title = "Corner Lanterns"

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        # Alternate gentle breathing between diagonal / top-bottom corner pairs
        top_pulse = 0.62 + 0.38 * math.sin(t * 0.48)
        bot_pulse = 0.62 + 0.38 * math.sin(t * 0.48 + math.pi * 0.65)
        for i in range(self.n):
            cd = g.corner_dist[i]
            # Soft cool frost along side centers
            mid_glow = 0.22 + 0.14 * math.sin(t * 0.3 + g.angle[i] * 2.0)
            base = scale(lerp(MIDNIGHT, ICE_BLUE, 0.55), mid_glow)
            if cd < 0.75:
                pulse = top_pulse if g.y[i] >= 0.0 else bot_pulse
                f = (1.0 - cd / 0.75) ** 1.75 * pulse
                lantern = lerp(CANDLE, WARM_WHITE, max(0.0, 1.0 - cd / 0.25))
                out[i] = add_rgb(base, scale(lantern, f * 0.92))
            else:
                out[i] = base
        return out


class MoonlitHorizonScene(HolidayScene):
    name = "moonlit_horizon"
    title = "Moonlit Horizon"

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        # Slowly tilting 2D horizon across the window
        tilt = 0.32 * math.sin(t * 0.14 + self.variant.get("phase", 0.0))
        shift = 0.18 * math.sin(t * 0.09)
        for i in range(self.n):
            h = (g.y[i] + tilt * g.x[i] + shift + 1.0) * 0.5
            h = max(0.0, min(1.0, h))
            if h < 0.38:
                col = lerp(CANDLE, CHAMPAGNE, h / 0.38)
                lvl = 0.55 + 0.20 * math.sin(t * 0.4 + g.x[i] * 2.0)
            elif h < 0.68:
                col = lerp(CHAMPAGNE, ICE_BLUE, (h - 0.38) / 0.30)
                lvl = 0.48
            else:
                col = lerp(ICE_BLUE, MIDNIGHT, (h - 0.68) / 0.32)
                lvl = 0.45
            out[i] = scale(col, lvl)
        return out


class ChampagneFairyScene(HolidayScene):
    name = "champagne_fairy"
    title = "Champagne Fairy Lights"

    def __init__(self, geom, rng):
        super().__init__(geom, rng)
        self.phases = [rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.n)]
        self.rates = [rng.uniform(0.35, 1.05) for _ in range(self.n)]

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        for i in range(self.n):
            wave = 0.60 + 0.40 * math.sin(g.angle[i] * 2.0 - t * 0.32)
            tw = (0.5 + 0.5 * math.sin(t * self.rates[i] + self.phases[i])) ** 1.8
            col = lerp(CHAMPAGNE, WARM_WHITE, tw)
            if tw > 0.90:
                col = lerp(col, SNOW, (tw - 0.90) * 4.5)
            out[i] = scale(col, (0.14 + 0.80 * tw) * wave)
        return out


class SolsticePrismScene(HolidayScene):
    name = "solstice_prism"
    title = "Solstice Jewel Wash"

    def render(self, t, dt):
        g = self.geom
        out = [OFF] * self.n
        d = self.variant.get("dir", 1.0)
        p = self.variant.get("phase", 0.0) / (2.0 * math.pi)
        for i in range(self.n):
            pos = (g.x[i] * 0.16 + g.y[i] * 0.22 + t * 0.022 * d + p) % 1.0
            col = sample_palette(SOLSTICE_PALETTE, pos)
            breathe = 0.62 + 0.28 * math.sin(t * 0.35 + g.angle[i] * 2.0)
            out[i] = scale(col, breathe)
        return out


SCENE_CLASSES = [
    HearthSillScene,
    GentleSnowfallScene,
    VintageC9Scene,
    WinterAuroraScene,
    IcicleFrostScene,
    CandlelitWindowScene,
    EvergreenBerriesScene,
    PeppermintDriftScene,
    CornerLanternsScene,
    MoonlitHorizonScene,
    ChampagneFairyScene,
    SolsticePrismScene,
]


# ---------------------------------------------------------------------------
# Engine: non-repeating shuffle bag + smooth crossfading + time-of-day mood
# ---------------------------------------------------------------------------


class HolidayWindowEngine:
    def __init__(
        self,
        num_leds=NUM_LEDS,
        max_brightness=0.65,
        scene_seconds=240.0,
        fade_seconds=6.0,
        locked_scene=None,
        forced_period=None,
        time_dim=True,
        seed=None,
    ):
        self.geom = get_window_geometry(num_leds)
        self.rng = random.Random(seed)
        self.max_brightness = max(0.05, min(1.0, max_brightness))
        self.scene_seconds = max(5.0, float(scene_seconds))
        self.fade_seconds = max(0.5, min(self.scene_seconds * 0.45, float(fade_seconds)))
        self.locked_scene = locked_scene
        self.forced_period = forced_period
        self.time_dim = time_dim

        self.scenes = {cls.name: cls(self.geom, self.rng) for cls in SCENE_CLASSES}
        self.bag = []
        self.current_period = None
        self.current_scene = None
        self.next_scene = None
        self.scene_elapsed = 0.0
        self.fade_elapsed = 0.0
        self.total_time = 0.0
        # Per-pixel floating-point temporal low-pass buffer (prevents any sudden
        # flicker or abrupt single-frame color jump across all scenes & transitions)
        self.smooth_buf = [[0.0, 0.0, 0.0] for _ in range(self.geom.num_leds)]
        self.smooth_tau = 0.22  # ~220ms exponential smoothing time constant

        self._pick_initial_scene()

    def _active_period(self):
        period, mult, warmth = get_time_period()
        if self.forced_period is not None:
            period = self.forced_period
        if not self.time_dim:
            mult = 1.0
        return period, mult, warmth

    def _refill_bag(self, period, avoid_name=None):
        pool = list(PERIOD_SCENES.get(period, list(self.scenes.keys())))
        self.rng.shuffle(pool)
        if avoid_name and len(pool) > 1 and pool[0] == avoid_name:
            pool[0], pool[-1] = pool[-1], pool[0]
        self.bag = pool

    def _next_from_bag(self, period):
        if self.locked_scene:
            return self.scenes[self.locked_scene]
        if not self.bag or period != self.current_period:
            avoid = self.current_scene.name if self.current_scene else None
            self._refill_bag(period, avoid_name=avoid)
            self.current_period = period
        name = self.bag.pop(0)
        return self.scenes[name]

    def _pick_initial_scene(self):
        period, _, _ = self._active_period()
        self.current_period = period
        self.current_scene = self._next_from_bag(period)
        self.current_scene.prepare()
        print(
            f"[{datetime.datetime.now().strftime('%H:%M:%S')}] "
            f"Period: {period:<8} | Scene: {self.current_scene.title} ({self.current_scene.name})",
            flush=True,
        )

    def render_frame(self, dt):
        self.total_time += dt
        self.scene_elapsed += dt
        period, bright_mult, warmth = self._active_period()

        # Start a smooth crossfade when the current scene's duration has elapsed
        if (
            self.locked_scene is None
            and self.next_scene is None
            and self.scene_elapsed >= self.scene_seconds
        ):
            self.next_scene = self._next_from_bag(period)
            self.next_scene.prepare()
            self.fade_elapsed = 0.0
            print(
                f"[{datetime.datetime.now().strftime('%H:%M:%S')}] "
                f"Period: {period:<8} | Transitioning -> {self.next_scene.title} ({self.next_scene.name})",
                flush=True,
            )

        frame_a = self.current_scene.render(self.total_time, dt)

        if self.next_scene is not None:
            self.fade_elapsed += dt
            mix = cosine_ease(self.fade_elapsed / self.fade_seconds)
            frame_b = self.next_scene.render(self.total_time, dt)
            blended = [lerp(a, b, mix) for a, b in zip(frame_a, frame_b)]
            if self.fade_elapsed >= self.fade_seconds:
                self.current_scene = self.next_scene
                self.next_scene = None
                self.scene_elapsed = 0.0
                self.fade_elapsed = 0.0
        else:
            blended = frame_a

        # Apply subtle time-of-day warmth & brightness scaling + per-pixel temporal smoothing
        final_bright = self.max_brightness * bright_mult
        g_scale = final_bright * (1.0 - warmth * 0.12)
        b_scale = final_bright * (1.0 - warmth * 0.25)
        alpha = 1.0 - math.exp(-max(0.001, dt) / self.smooth_tau)
        out = [OFF] * self.geom.num_leds
        for i, (r, g, b) in enumerate(blended):
            tr = r * final_bright
            tg = g * g_scale
            tb = b * b_scale
            sb = self.smooth_buf[i]
            sb[0] += (tr - sb[0]) * alpha
            sb[1] += (tg - sb[1]) * alpha
            sb[2] += (tb - sb[2]) * alpha
            out[i] = (clamp_byte(sb[0]), clamp_byte(sb[1]), clamp_byte(sb[2]))
        return out


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main():
    scene_names = [cls.name for cls in SCENE_CLASSES]
    parser = argparse.ArgumentParser(
        description="Chill, evolving 4-sided holiday window LED display."
    )
    parser.add_argument(
        "--pin",
        type=int,
        default=GPIO_PIN,
        help=f"BCM GPIO pin connected to strip DIN (default: {GPIO_PIN})",
    )
    parser.add_argument(
        "--num-leds",
        type=int,
        default=NUM_LEDS,
        help=f"Number of LEDs in the window strip (default: {NUM_LEDS})",
    )
    parser.add_argument(
        "--brightness",
        type=int,
        default=65,
        help="Maximum brightness percentage 10..100 (default: 65)",
    )
    parser.add_argument(
        "--scene-minutes",
        type=float,
        default=4.0,
        help="Minutes to stay on each scene before crossfading (default: 4.0)",
    )
    parser.add_argument(
        "--fade-seconds",
        type=float,
        default=10.0,
        help="Crossfade duration in seconds between scenes (default: 10.0)",
    )
    parser.add_argument(
        "--scene",
        choices=scene_names,
        default=None,
        help="Lock to a specific scene instead of rotating",
    )
    parser.add_argument(
        "--period",
        choices=("morning", "twilight", "evening", "night"),
        default=None,
        help="Force a time-of-day mood instead of using the local clock",
    )
    parser.add_argument(
        "--no-time-dim",
        action="store_true",
        help="Disable automatic daytime/late-night brightness scaling",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=30.0,
        help="Target frames per second (default: 30)",
    )
    parser.add_argument(
        "--list-scenes",
        action="store_true",
        help="List all available holiday scenes and exit",
    )
    parser.add_argument(
        "--schedule",
        choices=("always", "sunset-midnight"),
        default="always",
        help="Run 'always' (default) or automatically daily from local sunset until 12:00 AM ('sunset-midnight')",
    )
    parser.add_argument(
        "--lat",
        type=float,
        default=DEFAULT_LAT,
        help=f"Latitude for sunset calculation (default: {DEFAULT_LAT})",
    )
    parser.add_argument(
        "--lon",
        type=float,
        default=DEFAULT_LON,
        help=f"Longitude for sunset calculation (default: {DEFAULT_LON})",
    )
    parser.add_argument(
        "--sunset-offset",
        type=float,
        default=0.0,
        help="Minutes before (negative) or after (positive) sunset to turn on (default: 0)",
    )
    args = parser.parse_args()

    if args.list_scenes:
        print("Available holiday window scenes:")
        for cls in SCENE_CLASSES:
            print(f"  {cls.name:<20} {cls.title}")
        return

    if not 10 <= args.brightness <= 100:
        parser.error("--brightness must be between 10 and 100")
    if args.scene_minutes <= 0:
        parser.error("--scene-minutes must be positive")
    if args.fps <= 0:
        parser.error("--fps must be positive")

    engine = HolidayWindowEngine(
        num_leds=args.num_leds,
        max_brightness=args.brightness / 100.0,
        scene_seconds=args.scene_minutes * 60.0,
        fade_seconds=args.fade_seconds,
        locked_scene=args.scene,
        forced_period=args.period,
        time_dim=not args.no_time_dim,
    )

    running = True

    def _handle_stop(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _handle_stop)

    sched_desc = (
        f"daily sunset ({args.lat:.2f}, {args.lon:.2f}) -> 12:00 AM"
        if args.schedule == "sunset-midnight"
        else "always on"
    )
    print(
        f"Holiday Window starting on GPIO{args.pin} x {args.num_leds} LEDs "
        f"(max {args.brightness}%, {args.scene_minutes:g} min/scene, {args.fade_seconds:g}s crossfade, "
        f"schedule: {sched_desc}).",
        flush=True,
    )

    frame_interval = 1.0 / args.fps
    strip = None
    last_frame = [OFF] * args.num_leds
    last_t = time.monotonic()
    fade_in_elapsed = 0.0
    fade_in_duration = 2.0
    announced_sleep_date = None

    def _fade_out_and_close():
        nonlocal strip, last_frame
        if strip is None:
            return
        try:
            steps = 20
            for s in range(steps - 1, -1, -1):
                factor = s / float(steps)
                for i, px in enumerate(last_frame):
                    r, g, b = scale(px, factor)
                    strip.set_pixel(i, r, g, b)
                strip.show()
                time.sleep(0.05)
            strip.clear()
            strip.show()
        finally:
            strip.close()
            strip = None
            last_frame = [OFF] * args.num_leds
            engine.smooth_buf = [[0.0, 0.0, 0.0] for _ in range(args.num_leds)]

    try:
        while running:
            if args.schedule == "sunset-midnight":
                now_local = datetime.datetime.now().astimezone()
                active, start_dt = is_in_sunset_schedule(
                    now_local,
                    lat=args.lat,
                    lon=args.lon,
                    sunset_offset_min=args.sunset_offset,
                )
                if not active:
                    if strip is not None:
                        print(
                            f"[{now_local.strftime('%H:%M:%S')}] Midnight reached — fading holiday lights OFF.",
                            flush=True,
                        )
                        _fade_out_and_close()
                    if announced_sleep_date != now_local.date():
                        announced_sleep_date = now_local.date()
                        print(
                            f"[{now_local.strftime('%H:%M:%S')}] Waiting for today's sunset at "
                            f"{start_dt.strftime('%H:%M:%S %Z')}...",
                            flush=True,
                        )
                    time.sleep(1.0)
                    last_t = time.monotonic()
                    continue

            if strip is None:
                now_local = datetime.datetime.now().astimezone()
                if args.schedule == "sunset-midnight":
                    print(
                        f"[{now_local.strftime('%H:%M:%S')}] Active window (sunset -> 12:00 AM) — fading holiday lights ON.",
                        flush=True,
                    )
                strip = WS2812BStrip(pin=args.pin, num_leds=args.num_leds)
                fade_in_elapsed = 0.0
                last_t = time.monotonic()

            now = time.monotonic()
            dt = min(0.2, max(0.001, now - last_t))
            last_t = now

            pixels = engine.render_frame(dt)
            if fade_in_elapsed < fade_in_duration:
                fade_in_elapsed = min(fade_in_duration, fade_in_elapsed + dt)
                fi = cosine_ease(fade_in_elapsed / fade_in_duration)
                pixels = [scale(px, fi) for px in pixels]
            last_frame = pixels
            for i, (r, g, b) in enumerate(pixels):
                strip.set_pixel(i, r, g, b)
            strip.show()

            sleep_for = frame_interval - (time.monotonic() - now)
            if sleep_for > 0:
                time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass
    finally:
        _fade_out_and_close()
        print("\nHoliday Window stopped cleanly.", flush=True)


if __name__ == "__main__":
    main()
