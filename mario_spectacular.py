#!/usr/bin/env python3
"""SUPER MARIO BROS. 4-Sided Window Light & Music Spectacular!

Automatically discovers Super Mario Bros. MP3/audio tracks in ./mp3 or ~/Music
and choreographs each song with its own iconic 4-sided window world synced at
45 FPS to the real music's bass, melodies, highs, and beats:

  - World 1-1 Overworld   : Sky-blue top with flashing ? Question Blocks,
                            green Warp Pipe corners, jumping Mario/Luigi sides,
                            bouncing Fire Flower fireballs!
  - World 1-2 Underground : Deep cavern bricks, cyan/teal subterranean pulses,
                            secret Warp Zone pipes & rhythmic bassline marches!
  - STARMAN Invincibility : Blazing high-speed rainbow starpower racing around
                            all 4 sides with 4-corner white-gold star bursts!
  - Hurried Overworld     : High-adrenaline red/gold 100-second rush with
                            turbo Fire-Mario streaks & rapid coin pops!
  - Bowser — Peaches      : Tender Princess Peach pink/gold piano glow that
                            erupts into Bowser's molten lava & Peach fireworks
                            on the big chorus belts!

Plays real MP3 audio through:
  - Pi Zero 2 W : 1.92 MHz hardware PCM PDM on GPIO 21 (pin 40) via ./gpio_pdm_audio
  - Pi 5        : 4.0 MHz RP1 PIO DMA PDM on GPIO 18 via ./pio_pdm_audio
  - Fallback    : PipeWire (pw-play) or ALSA (aplay)

Examples:
  python3 mario_spectacular.py               # full Mario World tour (~6 min)
  python3 mario_spectacular.py --full        # play every 3-min NES loop uncut
  python3 mario_spectacular.py --song 3      # jump straight to Starman!
  python3 mario_spectacular.py --loop        # loop forever until Ctrl+C
"""

import argparse
import colorsys
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
import time

import numpy as np

from audio_light_show import (
    FPS,
    SAMPLE_RATE,
    _start_audio_process,
    add_rgb,
    analyze_audio,
    collect_tracks,
    decode_audio_ffmpeg,
    lerp,
    scale,
    volume_to_pdm_gain,
)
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

MARIO_KEYWORDS = ("mario", "bowser", "peaches", "luigi", "yoshi", "koopa", "starman")

# Iconic Mario colors (WS2812B-tuned)
OFF = (0, 0, 0)
WHITE = (240, 245, 255)
MARIO_RED = (255, 0, 0)
LUIGI_GREEN = (0, 225, 35)
PIPE_GREEN = (0, 185, 28)
PIPE_BRIGHT = (45, 255, 65)
COIN_GOLD = (255, 160, 0)
QBLOCK_AMBER = (255, 110, 0)
SKY_BLUE = (25, 125, 255)
BRICK_BROWN = (195, 58, 8)
FIRE_ORANGE = (255, 55, 0)
LAVA_RED = (240, 12, 0)
CAVERN_BLUE = (8, 35, 140)
CAVERN_TEAL = (0, 195, 220)
UNDER_CYAN = (0, 235, 255)
PEACH_PINK = (255, 55, 145)
PEACH_GOLD = (255, 170, 90)
BOWSER_PURPLE = (145, 0, 230)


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


def _classify_world(path):
    """Map an MP3 filename to its Mario World choreography & concert order."""
    name = os.path.basename(path).lower()
    is_smb3 = "bros. 3" in name or "bros 3" in name or "smb3" in name
    if "peaches" in name or "bowser" in name:
        return ("peaches", "Bowser's Castle — Peaches Finale", 90, True)
    if "hurried" in name or "hurry" in name:
        return ("hurried", "HURRY UP! 100-Second Rush", 40, False)
    if "star" in name:
        rank = 60 if is_smb3 else 30
        return ("starman", "STARMAN INVINCIBILITY!", rank, False)
    if "underground" in name or "underworld" in name:
        return ("underground", "World 1-2: Underground Cavern", 20, False)
    if "underwater" in name:
        return ("underwater", "World 2-2: Underwater Reef", 25, False)
    if is_smb3 and "overworld" in name:
        return ("overworld3", "SMB3 World 1: Grass Land", 50, False)
    return ("overworld", "World 1-1: Mushroom Kingdom", 10, False)


def discover_mario_tracks(mp3_dir=None, shuffle=False):
    candidates = [mp3_dir] if mp3_dir else list(_default_mp3_dirs())
    tracks = []
    for d in candidates:
        if d and os.path.isdir(d):
            found = collect_tracks([d], shuffle=False)
            mario_found = [
                p for p in found
                if any(kw in os.path.basename(p).lower() for kw in MARIO_KEYWORDS)
            ]
            if mario_found:
                tracks = mario_found
                break
    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: (_classify_world(p)[2], os.path.basename(p).lower()))
    return tracks


def hsv_rgb(h, s=1.0, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return (int(r * 255), int(g * 255), int(b * 255))


class MarioSpectacularRenderer:
    """Custom 4-sided window choreography for every Super Mario Bros. world!"""

    def __init__(self, num_leds, brightness=0.88):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random()
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.reset("overworld")

    def reset(self, world):
        self.world = world
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.beat_count = 0
        self.beat_flash = 0.0
        self.fireballs = []
        self.coins = []
        self.star_bursts = []
        self.lava_bombs = []
        self.angle_phase = 0.0
        self.qblock_flash = [0.0, 0.0, 0.0, 0.0]

    def render_warp_pipe_interlude(self, strip, elapsed, duration):
        """Classic green Warp Pipe transition between Mario worlds!"""
        n = self.num_leds
        g = self.geom
        b = self.brightness
        t = max(0.0, min(1.0, elapsed / max(0.1, duration)))
        pixels = [OFF] * n
        # Green warp-pipe energy sliding down both Left & Right sides
        drop_y = 1.0 - 2.0 * t
        for i in range(n):
            d = abs(g.y[i] - drop_y)
            if d < 0.35:
                f = (1.0 - d / 0.35) ** 1.4
                c = lerp(PIPE_GREEN, PIPE_BRIGHT, f * 0.7)
                pixels[i] = scale(c, f * b)
            elif g.corner_dist[i] < 0.25:
                pixels[i] = scale(PIPE_GREEN, 0.45 * b)
        for i, (r, gr, bl) in enumerate(pixels):
            strip.set_pixel(i, r, gr, bl)
        strip.show()

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_beat):
        n = self.num_leds
        g = self.geom
        b = self.brightness

        if is_beat:
            self.beat_count += 1
            self.beat_flash = 1.0
            # Pop a random ? Question Block on the top edge
            qb = self.beat_count % 4
            self.qblock_flash[qb] = 1.0
            # Launch a bouncing Fire Flower fireball around the perimeter
            self.fireballs.append({
                "pos": float(g.corners_cw[self.beat_count % 4]),
                "vel": (1.0 if self.beat_count % 2 == 0 else -1.0) * (120.0 + 90.0 * energy),
                "life": 1.0,
            })
            if len(self.fireballs) > 5:
                self.fireballs.pop(0)
            # Launch a Starman 4-corner shockwave
            self.star_bursts.append({"r": 0.0, "hue": (self.beat_count * 0.17) % 1.0})
            if len(self.star_bursts) > 4:
                self.star_bursts.pop(0)
            # Launch Bowser lava bombs up Left/Right sides
            self.lava_bombs.append({
                "side": self.beat_count % 2,
                "pos": 0.0,
                "col": PEACH_PINK if (self.beat_count % 3 == 0) else FIRE_ORANGE,
            })
            if len(self.lava_bombs) > 6:
                self.lava_bombs.pop(0)
        else:
            self.beat_flash = max(0.0, self.beat_flash - dt * 5.0)

        for k in range(4):
            self.qblock_flash[k] = max(0.0, self.qblock_flash[k] - dt * 3.8)

        pixels = [OFF] * n
        decay = 0.72
        w = self.world

        # ------------------------------------------------------------------
        # WORLD 1-1 & SMB3 OVERWORLD: Mushroom Kingdom + ? Blocks + Fireballs
        # ------------------------------------------------------------------
        if w in ("overworld", "overworld3"):
            phase_mode = int(elapsed // 14.0) % 3
            # Bottom: Brick ground + Green Warp Pipes at both bottom corners
            bot_len = len(g.bottom_l2r)
            pipe_w = max(5, bot_len // 7)
            for k, idx in enumerate(g.bottom_l2r):
                if k < pipe_w or k >= bot_len - pipe_w:
                    c = lerp(PIPE_GREEN, PIPE_BRIGHT, 0.35 * self.beat_flash)
                    pixels[idx] = scale(c, (0.65 + 0.35 * bass) * b)
                else:
                    brick = 0.55 if (k % 4 != 3) else 0.22
                    pixels[idx] = scale(BRICK_BROWN, brick * (0.6 + 0.4 * bass) * b)

            # Top: Bright Mushroom Kingdom sky + 4 glowing ? Question Blocks!
            top_len = len(g.top_l2r)
            for k, idx in enumerate(g.top_l2r):
                cloud = 0.5 + 0.5 * math.sin(k * 0.35 - elapsed * 1.4)
                sky_c = lerp(SKY_BLUE, WHITE, 0.20 * cloud)
                pixels[idx] = scale(sky_c, (0.30 + 0.22 * mid) * b)
            for qb_i in range(4):
                center = int((qb_i + 0.5) * top_len / 4.0)
                fl = self.qblock_flash[qb_i]
                for d in range(-3, 4):
                    p = center + d
                    if 0 <= p < top_len:
                        col = lerp(QBLOCK_AMBER, COIN_GOLD, 0.5 + 0.5 * fl)
                        if fl > 0.45 and abs(d) <= 1:
                            col = lerp(col, WHITE, fl)
                        pixels[g.top_l2r[p]] = scale(col, (0.55 + 0.45 * fl) * b)

            # Left & Right sides: Mario (red) & Luigi (green) jumping VU columns!
            jump_l = min(1.0, 0.15 + 0.85 * (0.55 * bass + 0.45 * mid))
            jump_r = min(1.0, 0.15 + 0.85 * (0.55 * mid + 0.45 * high))
            for rail, lvl, hero_col in (
                (g.left_b2t, jump_l, MARIO_RED),
                (g.right_b2t, jump_r, LUIGI_GREEN if w == "overworld" else COIN_GOLD),
            ):
                rlen = len(rail)
                reach = int(round(lvl * rlen))
                for k in range(reach):
                    c = COIN_GOLD if (k % 9 == 0 and high > 0.45) else hero_col
                    pixels[rail[k]] = scale(c, (0.45 + 0.55 * (k / max(1, rlen))) * b)
                if reach > 0:
                    cap = min(rlen - 1, reach)
                    pixels[rail[cap]] = scale(WHITE, b)

            # Phase 1: Bouncing Fire Flower fireballs orbiting the window!
            if phase_mode == 1:
                decay = 0.80
                alive = []
                for fb in self.fireballs:
                    fb["pos"] = (fb["pos"] + fb["vel"] * dt) % n
                    fb["life"] -= dt * 0.45
                    if fb["life"] > 0.05:
                        alive.append(fb)
                        p = int(fb["pos"]) % n
                        for d in range(-6, 7):
                            f = (1.0 - abs(d) / 7.0) ** 1.4 * fb["life"]
                            c = lerp(FIRE_ORANGE, COIN_GOLD, max(0.0, 1.0 - abs(d) / 3.0))
                            pixels[(p + d) % n] = add_rgb(pixels[(p + d) % n], scale(c, f * b))
                self.fireballs = alive

            # Phase 2: Coin sparkle shower across the entire frame!
            elif phase_mode == 2 and high > 0.4:
                for _ in range(int(high * 18)):
                    idx = self.rng.randrange(n)
                    pixels[idx] = add_rgb(pixels[idx], scale(COIN_GOLD, min(1.0, high) * b))

        # ------------------------------------------------------------------
        # WORLD 1-2: UNDERGROUND CAVERN (Deep blue bricks + cyan bass march)
        # ------------------------------------------------------------------
        elif w == "underground":
            decay = 0.78
            # Deep cavern blue-brick background on all 4 sides
            for i in range(n):
                brick = 0.75 if (i % 5 != 0) else 0.20
                pixels[i] = scale(CAVERN_BLUE, brick * (0.28 + 0.40 * energy) * b)
            # Glowing secret Warp Zone green pipes at top corners
            for c_idx in (g.corner_tl, g.corner_tr):
                for d in range(-6, 7):
                    f = 1.0 - abs(d) / 7.0
                    pixels[(c_idx + d) % n] = add_rgb(
                        pixels[(c_idx + d) % n],
                        scale(PIPE_GREEN, f * (0.45 + 0.55 * self.beat_flash) * b),
                    )
            # Iconic subterranean bassline waves marching up both sides from bottom!
            for s_idx, rail in enumerate((g.left_b2t, g.right_b2t)):
                rlen = len(rail)
                lvl = min(1.0, 0.1 + 0.9 * (bass if s_idx == 0 else mid))
                reach = int(round(lvl * rlen))
                for k in range(reach):
                    c = lerp(CAVERN_TEAL, UNDER_CYAN, k / max(1, rlen))
                    pixels[rail[k]] = add_rgb(pixels[rail[k]], scale(c, 0.85 * b))
            # Beat shockwaves racing across bottom & top cavern floor/ceiling
            if self.beat_flash > 0.15:
                for idx in g.bottom_l2r:
                    if (idx + self.beat_count) % 3 == 0:
                        pixels[idx] = add_rgb(pixels[idx], scale(UNDER_CYAN, self.beat_flash * b))
            # Golden underground coin glints on highs
            if high > 0.45:
                for _ in range(int(high * 12)):
                    idx = self.rng.choice(g.top_l2r)
                    pixels[idx] = scale(COIN_GOLD, min(1.0, high) * b)

        # ------------------------------------------------------------------
        # STARMAN INVINCIBILITY!! (Turbo Rainbow + 4-Corner Star Bursts!)
        # ------------------------------------------------------------------
        elif w == "starman":
            decay = 0.65
            # Blazing high-speed rainbow spinning around all 4 sides!
            speed = 2.6 + 2.8 * energy
            for i in range(n):
                hue = (g.angle[i] / (2.0 * math.pi) * 2.0 - elapsed * speed) % 1.0
                col = hsv_rgb(hue, 1.0, 1.0)
                pulse = 0.55 + 0.45 * min(1.0, energy + 0.35 * self.beat_flash)
                pixels[i] = scale(col, pulse * b)
            # Expanding white-gold star shockwaves blasting from all 4 corners!
            alive = []
            for sb in self.star_bursts:
                sb["r"] += dt * 2.6
                if sb["r"] < 1.3:
                    alive.append(sb)
                    fade = max(0.0, 1.0 - sb["r"] / 1.3)
                    for i in range(n):
                        d = abs(g.corner_dist[i] - sb["r"])
                        if d < 0.20:
                            f = (1.0 - d / 0.20) * fade
                            pixels[i] = add_rgb(pixels[i], scale(WHITE, f * b))
            self.star_bursts = alive
            # Sparkling white invincibility stars popping everywhere!
            for _ in range(10 + int(high * 18)):
                idx = self.rng.randrange(n)
                pixels[idx] = scale(WHITE, b)

        # ------------------------------------------------------------------
        # HURRIED OVERWORLD: 100-Second Turbo Rush!
        # ------------------------------------------------------------------
        elif w == "hurried":
            decay = 0.64
            # Urgent flashing red/gold Top timer bar
            urgent = 0.5 + 0.5 * math.sin(elapsed * 18.0)
            for k, idx in enumerate(g.top_l2r):
                c = MARIO_RED if ((k // 6 + self.beat_count) % 2 == 0) else COIN_GOLD
                pixels[idx] = scale(c, (0.45 + 0.55 * urgent) * b)
            # Turbo racing Fire-Mario streaks zooming clockwise around all 4 sides!
            for r in range(6):
                head = int((elapsed * 210.0 + r * (n / 6.0))) % n
                col = (MARIO_RED, COIN_GOLD, WHITE, FIRE_ORANGE, LUIGI_GREEN, SKY_BLUE)[r]
                for t in range(18):
                    f = (1.0 - t / 18.0) ** 1.4
                    pixels[(head - t) % n] = add_rgb(pixels[(head - t) % n], scale(col, f * b))
            # Beat corner flashes
            if self.beat_flash > 0.2:
                for c_idx in g.corners_cw:
                    for d in range(-5, 6):
                        pixels[(c_idx + d) % n] = add_rgb(
                            pixels[(c_idx + d) % n],
                            scale(WHITE, self.beat_flash * (1.0 - abs(d) / 6.0) * b),
                        )

        # ------------------------------------------------------------------
        # BOWSER — PEACHES GRAND FINALE!! (Peach Piano -> Bowser Lava Chorus!)
        # ------------------------------------------------------------------
        elif w == "peaches":
            decay = 0.82
            # Smoothly transition from tender Peach pink piano glow -> fiery Bowser lava on loud chorus!
            intensity = min(1.0, max(0.0, (energy - 0.35) / 0.55))
            # Bottom sill: Warm Peach gold candlelight -> roaring Bowser molten lava!
            for k, idx in enumerate(g.bottom_l2r):
                fl = 0.65 + 0.35 * math.sin(elapsed * 7.0 + k * 0.45)
                col = lerp(PEACH_GOLD, LAVA_RED, intensity)
                col = lerp(col, FIRE_ORANGE, 0.45 * bass)
                pixels[idx] = scale(col, (0.45 + 0.55 * fl) * b)

            # Top edge: Royal Princess Peach pink & gold heart halo at top-center!
            for i in g.top_l2r:
                d_mid = abs(g.x[i])
                halo = max(0.0, 1.0 - d_mid * 0.85)
                c = lerp(PEACH_PINK, PEACH_GOLD, 0.35 * math.sin(elapsed * 2.5 + g.x[i] * 3.0) + 0.35)
                c = lerp(c, WHITE, 0.35 * self.beat_flash * halo)
                pixels[i] = scale(c, (0.32 + 0.68 * halo * (0.5 + 0.5 * mid)) * b)

            # Left & Right sides: Soft Peach/Purple piano waves + Bowser lava/Peach rockets on beats!
            for i in g.left_b2t + g.right_b2t:
                h_norm = (g.y[i] + 1.0) * 0.5
                wave = 0.5 + 0.5 * math.sin(h_norm * 7.0 - elapsed * 3.2)
                c = lerp(FIRE_ORANGE if intensity > 0.45 else BOWSER_PURPLE, PEACH_PINK, h_norm)
                pixels[i] = scale(c, (0.20 + 0.55 * wave * (0.4 + 0.6 * energy)) * b)

            alive = []
            for lb in self.lava_bombs:
                lb["pos"] += dt * (1.25 + 0.9 * energy)
                rail = g.left_b2t if lb["side"] == 0 else g.right_b2t
                if lb["pos"] < 1.0:
                    alive.append(lb)
                    p = int(lb["pos"] * max(1, len(rail) - 1))
                    for t in range(9):
                        if p - t >= 0:
                            pixels[rail[p - t]] = add_rgb(
                                pixels[rail[p - t]],
                                scale(lb["col"], (1.0 - t / 9.0) * (0.5 + 0.5 * energy) * b),
                            )
                elif lb["pos"] < 1.5:
                    alive.append(lb)
                    fade = max(0.0, 1.0 - (lb["pos"] - 1.0) / 0.5)
                    for k, idx in enumerate(g.top_l2r):
                        if (k + self.beat_count) % 3 == 0:
                            pixels[idx] = add_rgb(
                                pixels[idx],
                                scale(lerp(PEACH_PINK, WHITE, fade * 0.5), fade * b),
                            )
            self.lava_bombs = alive

        # ------------------------------------------------------------------
        # WORLD 2-2: UNDERWATER REEF (fallback if added later)
        # ------------------------------------------------------------------
        else:
            decay = 0.80
            for i in range(n):
                w1 = 0.5 + 0.5 * math.sin(g.x[i] * 4.0 + g.y[i] * 3.0 - elapsed * 2.5)
                c = lerp(CAVERN_BLUE, UNDER_CYAN, w1)
                pixels[i] = scale(c, (0.30 + 0.60 * energy) * b)

        # Phosphor trail smoothing
        keep = decay ** (dt * 30.0)
        for i in range(n):
            pr, pg, pb = pixels[i]
            tr = self.trail[i]
            tr[0] = max(float(pr), tr[0] * keep)
            tr[1] = max(float(pg), tr[1] * keep)
            tr[2] = max(float(pb), tr[2] * keep)
            strip.set_pixel(i, int(tr[0]), int(tr[1]), int(tr[2]))
        strip.show()


def play_mario_track(
    strip,
    renderer,
    path,
    track_num,
    total_tracks,
    audio_backend,
    audio_pin,
    volume,
    stop_flag,
    max_loop_seconds=55.0,
    play_full=False,
):
    world_id, world_label, _rank, always_full = _classify_world(path)
    title = os.path.splitext(os.path.basename(path))[0]
    print(f"\n[{track_num}/{total_tracks}] {world_label}", flush=True)
    print(f"  Track: {title}", flush=True)

    pcm_bytes = decode_audio_ffmpeg(path)

    # Trim long 3-minute NES loops cleanly with a 2-second fade-out unless --full is set
    if not play_full and not always_full and max_loop_seconds is not None:
        max_samples = int(round(max_loop_seconds * SAMPLE_RATE))
        if len(pcm_bytes) > max_samples * 2:
            arr = np.frombuffer(pcm_bytes[: max_samples * 2], dtype="<i2").astype(np.float32)
            fade_len = min(len(arr), int(2.0 * SAMPLE_RATE))
            if fade_len > 1:
                arr[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
            pcm_bytes = arr.astype("<i2").tobytes()

    analysis = analyze_audio(pcm_bytes, fps=FPS)
    total_s = analysis["total_s"]
    pdm_gain = volume_to_pdm_gain(volume)

    play_bytes = pcm_bytes
    if audio_backend in ("pw-play", "aplay") and volume < 99.5:
        arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
        arr *= max(0.01, min(1.0, volume / 100.0))
        play_bytes = np.clip(arr, -32768, 32767).astype("<i2").tobytes()

    print(f"  Playing ({total_s:.1f}s) | World choreography: {world_id}", flush=True)
    renderer.reset(world_id)
    strip.clear()
    strip.show()

    proc = _start_audio_process(audio_backend, audio_pin, pdm_gain)

    def _feed():
        if proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(play_bytes)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    feeder = threading.Thread(target=_feed, daemon=True)
    t0 = time.monotonic()
    feeder.start()

    last_t = t0
    last_frame_idx = -1
    n_frames = len(analysis["energy"])
    try:
        while not stop_flag["stop"]:
            now = time.monotonic()
            elapsed = now - t0
            if elapsed >= total_s:
                break
            dt = max(0.001, min(0.1, now - last_t))
            last_t = now

            f_idx = min(n_frames - 1, int(elapsed * analysis["fps"]))
            is_beat = False
            if f_idx > last_frame_idx:
                lo = max(0, last_frame_idx + 1)
                is_beat = bool(np.any(analysis["beats"][lo : f_idx + 1]))
                last_frame_idx = f_idx

            renderer.render(
                strip,
                elapsed,
                dt,
                float(analysis["bass"][f_idx]),
                float(analysis["mid"][f_idx]),
                float(analysis["high"][f_idx]),
                float(analysis["energy"][f_idx]),
                is_beat,
            )

            sleep_for = (1.0 / FPS) - (time.monotonic() - now)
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
        description="Super Mario Bros. 4-Sided Window Light & Music Spectacular!"
    )
    parser.add_argument(
        "--mp3-dir", default=None, help="Directory with Mario MP3s (auto-checks ./mp3 and ~/Music)"
    )
    parser.add_argument(
        "--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})"
    )
    parser.add_argument(
        "--audio-pin", type=int, default=AUDIO_PIN, help=f"PDM audio GPIO pin (default: {AUDIO_PIN})"
    )
    parser.add_argument(
        "--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs (default: {NUM_LEDS})"
    )
    parser.add_argument(
        "--volume", type=float, default=100.0, help="Audio volume 1..100 (default: 100)"
    )
    parser.add_argument(
        "--brightness", type=int, default=88, help="LED brightness 10..100 (default: 88)"
    )
    parser.add_argument(
        "--song", type=int, default=None, help="Play just one Mario track (1-based index)"
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=55.0,
        help="Trim long 3-min NES loops to this many seconds with smooth fade-out (default: 55; Peaches always plays full)",
    )
    parser.add_argument(
        "--full", action="store_true", help="Play every track full-length without trimming NES loops"
    )
    parser.add_argument("--shuffle", action="store_true", help="Shuffle Mario tracks")
    parser.add_argument("--loop", action="store_true", help="Loop the Mario spectacular until Ctrl+C")
    parser.add_argument("--no-audio", action="store_true", help="Silent light-show mode")
    args = parser.parse_args()

    tracks = discover_mario_tracks(args.mp3_dir, shuffle=args.shuffle)
    if not tracks:
        raise SystemExit("No Mario MP3 files found in ./mp3 or ~/Music.")

    if args.song is not None:
        if not (1 <= args.song <= len(tracks)):
            parser.error(f"--song must be between 1 and {len(tracks)}")
        tracks = [tracks[args.song - 1]]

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

    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = MarioSpectacularRenderer(args.num_leds, brightness=args.brightness / 100.0)

    print("=" * 70)
    print("  SUPER MARIO BROS. 4-SIDED WINDOW LIGHT & MUSIC SPECTACULAR!")
    print("=" * 70)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:  {audio_backend} (GPIO{args.audio_pin}) @ volume {args.volume:.0f}/100")
    print(f"  Worlds: {len(tracks)} Mario tracks from {os.path.dirname(tracks[0])}")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 70, flush=True)

    try:
        while not stop_flag["stop"]:
            for idx, path in enumerate(tracks, 1):
                if stop_flag["stop"]:
                    break
                play_mario_track(
                    strip,
                    renderer,
                    path,
                    idx,
                    len(tracks),
                    audio_backend,
                    args.audio_pin,
                    args.volume,
                    stop_flag,
                    max_loop_seconds=args.max_seconds,
                    play_full=args.full,
                )
                if idx < len(tracks) and not stop_flag["stop"]:
                    t0 = time.monotonic()
                    while not stop_flag["stop"]:
                        el = time.monotonic() - t0
                        if el >= 1.4:
                            break
                        renderer.render_warp_pipe_interlude(strip, el, 1.4)
                        time.sleep(0.02)
            if not args.loop:
                break
        print("\nThank you Mario! Our show is complete — WAHOO!", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nMario Spectacular stopped.", flush=True)
    finally:
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
