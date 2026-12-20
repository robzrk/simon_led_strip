#!/usr/bin/env python3
"""CHRISTMAS POP 4-Sided Window Light & Music Spectacular!

Automatically discovers Christmas pop MP3s in ./mp3 or ~/Music, detects each
song's real tempo (BPM), beat phase, and time signature (4/4 vs 3/4), and
choreographs festive 4-sided window animations synced at 45 FPS to both the
musical beat/bar grid AND live FFT bass, vocals, and sleigh-bell highs:

  - Vintage C9 Beat Twinkle   : Classic red/green/gold/ice/orange bulbs pulsing
                                on every beat with snow-white sleigh-bell glints
  - Candy Cane Beat Reversal  : Smooth peppermint stripes reversing direction on
                                every bar downbeat (Beat 1)
  - Meter-Locked 4-Side Chase : Counts Beats 1-2-3-4 clockwise around Top ->
                                Right -> Bottom -> Left in festive colors
  - Sleigh-Bell Window EQ     : Golden bottom hearth + twin red/green vertical
                                VU columns up Left & Right + snowy Top overflow
  - 4-Corner Starburst        : Beat-locked Christmas star shockwaves colliding
                                at each side's midpoint on Beat 3
  - Winter Aurora Pulse       : Northern Lights draped across Top & upper sides
                                breathing on half-bars with snowfall highs
  - Hearth & Star of Bethlehem: Warm bottom-sill candlelight + blooming Top-
                                Center Star of Bethlehem on vocal swells
  - Grand Finale Fireworks    : Festive rockets launching UP Left & Right sides
                                on beats and bursting across the Top!

Plays real MP3 audio through:
  - Pi Zero 2 W : 1.92 MHz hardware PCM PDM on GPIO 21 (pin 40) via ./gpio_pdm_audio
  - Pi 5        : 4.0 MHz RP1 PIO DMA PDM on GPIO 18 via ./pio_pdm_audio
  - Fallback    : PipeWire (pw-play) or ALSA (aplay)

Examples:
  python3 christmas_pop_spectacular.py            # play all Christmas pop MP3s
  python3 christmas_pop_spectacular.py --song 1   # play just track 1
  python3 christmas_pop_spectacular.py --loop     # loop forever until Ctrl+C
"""

import argparse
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
from willa_spectacular import detect_tempo_and_meter

AUDIO_PIN = 18 if HAS_RP1_PIO else 21  # Pi 5: GPIO18 (pin 12); Pi Zero 2 W: GPIO21 (pin 40)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PDM_BIN = os.path.join(SCRIPT_DIR, "pio_pdm_audio")
GPIO_PDM_BIN = os.path.join(SCRIPT_DIR, "gpio_pdm_audio")

CHRISTMAS_POP_KEYWORDS = (
    "christmas",
    "jingle bell",
    "feliz navidad",
    "santa tell me",
    "underneath the tree",
    "rockin",
    "mariah",
    "wham",
    "bubl",
    "feliciano",
    "bobby helms",
    "brenda lee",
    "kelly clarkson",
)

# WS2812B-tuned festive colors (matching christmas_spectacular.py)
OFF = (0, 0, 0)
RED = (255, 0, 0)
CRIMSON = (230, 0, 32)
GREEN = (0, 220, 0)
EMERALD = (0, 200, 55)
GOLD = (255, 130, 0)
ORANGE = (255, 42, 0)
WARM_WHITE = (255, 150, 55)
CANDLE = (255, 105, 18)
SNOW = (220, 232, 255)
ICE = (0, 145, 255)
DEEP_BLUE = (0, 35, 220)
MIDNIGHT = (8, 16, 85)
CYAN = (0, 230, 210)
PURPLE = (150, 0, 255)

C9_PALETTE = (RED, EMERALD, GOLD, ICE, ORANGE)
CLASSIC_4 = (RED, EMERALD, GOLD, ICE)
FINALE_PALETTE = (RED, GOLD, EMERALD, SNOW, ICE, CRIMSON)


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


def _classify_christmas_track(path):
    """Return (arc_id, sort_rank, scene_sequence) for a Christmas Pop MP3."""
    name = os.path.basename(path).lower()
    if "jingle bell rock" in name or "bobby helms" in name:
        return (
            "rock_classic",
            10,
            ("c9_beat_twinkle", "candy_cane_beat", "meter_christmas_sides", "sleigh_bell_eq"),
        )
    if "beginning to look" in name or "bubl" in name:
        return (
            "cozy_crooner",
            20,
            ("hearth_and_star", "c9_beat_twinkle", "winter_aurora_pulse", "corner_starburst"),
        )
    if "rockin" in name or "brenda lee" in name:
        return (
            "tree_party",
            30,
            ("meter_christmas_sides", "c9_beat_twinkle", "candy_cane_beat", "sleigh_bell_eq"),
        )
    if "last christmas" in name or "wham" in name:
        return (
            "winter_pop",
            40,
            ("winter_aurora_pulse", "corner_starburst", "hearth_and_star", "sleigh_bell_eq"),
        )
    if "santa tell me" in name or "ariana" in name:
        return (
            "pop_sparkle",
            50,
            ("meter_christmas_sides", "corner_starburst", "sleigh_bell_eq", "grand_finale_fireworks"),
        )
    if "underneath the tree" in name or "kelly clarkson" in name:
        return (
            "big_band_pop",
            60,
            ("c9_beat_twinkle", "sleigh_bell_eq", "corner_starburst", "grand_finale_fireworks"),
        )
    if "all i want" in name or "mariah" in name:
        return (
            "mariah_showstopper",
            70,
            ("hearth_and_star", "candy_cane_beat", "sleigh_bell_eq", "grand_finale_fireworks"),
        )
    if "feliz navidad" in name or "feliciano" in name:
        return (
            "feliz_finale",
            80,
            ("meter_christmas_sides", "candy_cane_beat", "sleigh_bell_eq", "grand_finale_fireworks"),
        )
    return (
        "classic_holiday",
        55,
        ("c9_beat_twinkle", "candy_cane_beat", "corner_starburst", "grand_finale_fireworks"),
    )


def discover_christmas_pop_tracks(mp3_dir=None, shuffle=False):
    candidates = [mp3_dir] if mp3_dir else list(_default_mp3_dirs())
    tracks = []
    for d in candidates:
        if d and os.path.isdir(d):
            found = collect_tracks([d], shuffle=False)
            xmas_found = [
                p for p in found
                if any(kw in os.path.basename(p).lower() for kw in CHRISTMAS_POP_KEYWORDS)
            ]
            if xmas_found:
                tracks = xmas_found
                break
    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: (_classify_christmas_track(p)[1], os.path.basename(p).lower()))
    return tracks


class ChristmasPopRenderer:
    """Beat- & bar-synced 4-sided window Christmas Pop light spectacular engine."""

    def __init__(self, num_leds, brightness=0.88):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random(1225)
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(num_leds)]
        self.rates = [self.rng.uniform(0.7, 1.6) for _ in range(num_leds)]
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.reset(("c9_beat_twinkle", "candy_cane_beat"), 120.0, 4, 0.0)

    def reset(self, scene_seq, bpm, beats_per_bar, phase_s):
        self.scene_seq = tuple(scene_seq)
        self.bpm = max(60.0, float(bpm))
        self.beats_per_bar = int(beats_per_bar)
        self.phase_s = float(phase_s)
        self.beat_s = 60.0 / self.bpm
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.last_grid_beat = -1
        self.waves = []
        self.rockets = []
        self.peak_l = 0.0
        self.peak_r = 0.0
        self.cane_dir = 1.0
        self.cane_phase = 0.0

    def render_interlude(self, strip, elapsed, duration):
        """Warm cozy fairy-light interlude between Christmas pop songs."""
        n = self.num_leds
        b = self.brightness
        env = math.sin(math.pi * max(0.0, min(1.0, elapsed / max(0.1, duration))))
        for i in range(n):
            tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 4.5 * self.rates[i] + self.phases[i]))
            c = lerp(CANDLE, WARM_WHITE, tw)
            r, g, bl = scale(c, tw * env * 0.65 * b)
            strip.set_pixel(i, r, g, bl)
        strip.show()

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_audio_beat):
        n = self.num_leds
        g = self.geom
        b = self.brightness

        # Exact musical beat/bar grid from detected BPM + time signature
        beat_float = max(0.0, (elapsed - self.phase_s) / self.beat_s)
        beat_num = int(math.floor(beat_float))
        beat_frac = beat_float - beat_num
        bar_num = beat_num // self.beats_per_bar
        beat_in_bar = beat_num % self.beats_per_bar
        bar_frac = (beat_in_bar + beat_frac) / float(self.beats_per_bar)
        beat_env = math.exp(-beat_frac * 4.5)
        is_downbeat = (beat_in_bar == 0)

        if beat_num > self.last_grid_beat:
            self.last_grid_beat = beat_num
            if is_downbeat:
                self.cane_dir = -self.cane_dir
            if is_downbeat or (is_audio_beat and bass > 0.55):
                self.waves.append({"r": 0.0, "col": CLASSIC_4[beat_num % len(CLASSIC_4)]})
                if len(self.waves) > 4:
                    self.waves.pop(0)
            if is_downbeat or beat_in_bar == 2 or is_audio_beat:
                self.rockets.append({
                    "side": beat_num % 2,
                    "pos": 0.0,
                    "col": FINALE_PALETTE[beat_num % len(FINALE_PALETTE)],
                })
                if len(self.rockets) > 6:
                    self.rockets.pop(0)

        # Rotate choreography cleanly every 8 musical bars!
        scene = self.scene_seq[(bar_num // 8) % len(self.scene_seq)]
        pixels = [OFF] * n
        decay = 0.74

        # ------------------------------------------------------------------
        # 1. VINTAGE C9 BEAT TWINKLE
        # ------------------------------------------------------------------
        if scene == "c9_beat_twinkle":
            decay = 0.74
            beat_pop = 0.58 + 0.42 * beat_env
            for i in range(n):
                bulb = C9_PALETTE[(i // 4) % len(C9_PALETTE)]
                tw = (0.5 + 0.5 * math.sin(elapsed * 3.4 * self.rates[i] + self.phases[i])) ** 1.6
                if tw < 0.15:
                    pixels[i] = scale(WARM_WHITE, 0.12 * b)
                else:
                    c = lerp(bulb, SNOW, max(0.0, tw - 0.78) * 2.8 * beat_env)
                    pixels[i] = scale(c, tw * beat_pop * (0.55 + 0.45 * energy) * b)
            if high > 0.52:
                for _ in range(int(high * 12)):
                    pixels[self.rng.randrange(n)] = scale(SNOW, min(1.0, high) * b)

        # ------------------------------------------------------------------
        # 2. CANDY CANE BEAT REVERSAL (reverses direction on every bar downbeat!)
        # ------------------------------------------------------------------
        elif scene == "candy_cane_beat":
            decay = 0.62
            self.cane_phase += dt * 26.0 * self.cane_dir * (0.65 + 0.75 * energy)
            stripe_w = 10.0
            hit = 0.65 + 0.35 * beat_env
            for i in range(n):
                wave = math.sin(((i + self.cane_phase) / stripe_w) * math.pi)
                if wave > 0.15:
                    pixels[i] = scale(RED, (0.50 + 0.50 * wave) * hit * b)
                elif wave < -0.15:
                    pixels[i] = scale(SNOW, (0.42 + 0.48 * (-wave)) * hit * b)
                else:
                    pixels[i] = scale(EMERALD, 0.45 * hit * b)

        # ------------------------------------------------------------------
        # 3. METER-LOCKED 4-SIDE CHRISTMAS CHASE (Beats 1-2-3-4 clockwise!)
        # ------------------------------------------------------------------
        elif scene == "meter_christmas_sides":
            decay = 0.74
            for i in range(n):
                s = g.side_of[i]
                col = CLASSIC_4[(s + bar_num) % len(CLASSIC_4)]
                if self.beats_per_bar == 4:
                    is_active = (s == beat_in_bar)
                else:
                    is_active = (
                        (beat_in_bar == 0 and s == 0)
                        or (beat_in_bar == 1 and s in (1, 3))
                        or (beat_in_bar == 2 and s == 2)
                    )
                if is_active:
                    c = lerp(col, SNOW, 0.35 * beat_env if is_downbeat else 0.15 * beat_env)
                    lvl = 0.45 + 0.55 * beat_env
                else:
                    c = col
                    lvl = 0.16 + 0.30 * energy
                pixels[i] = scale(c, lvl * b)
            if is_downbeat and beat_env > 0.25:
                for c_idx in g.corners_cw:
                    for d in range(-4, 5):
                        f = (1.0 - abs(d) / 5.0) * beat_env
                        pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(SNOW, f * b))

        # ------------------------------------------------------------------
        # 4. SLEIGH-BELL WINDOW EQ (Gold bottom hearth + Red/Green vertical sides)
        # ------------------------------------------------------------------
        elif scene == "sleigh_bell_eq":
            decay = 0.64
            lvl_l = min(1.0, 0.15 + 0.85 * (0.55 * bass + 0.45 * mid))
            lvl_r = min(1.0, 0.15 + 0.85 * (0.55 * mid + 0.45 * high))
            self.peak_l = max(lvl_l, self.peak_l - dt * 0.55)
            self.peak_r = max(lvl_r, self.peak_r - dt * 0.55)

            for idx in g.bottom_l2r:
                pixels[idx] = scale(GOLD, min(1.0, 0.25 + 0.75 * bass) * b)

            for rail, lvl, pk, col in (
                (g.left_b2t, lvl_l, self.peak_l, RED),
                (g.right_b2t, lvl_r, self.peak_r, EMERALD),
            ):
                rlen = len(rail)
                reach = int(round(lvl * rlen))
                for k in range(reach):
                    c = GOLD if (k % 8 == 0) else col
                    pixels[rail[k]] = scale(c, (0.48 + 0.52 * (k / max(1, rlen))) * b)
                pk_i = min(rlen - 1, int(round(pk * (rlen - 1))))
                for d in range(min(3, rlen - pk_i)):
                    pixels[rail[pk_i + d]] = scale(SNOW, b)

            if energy > 0.65:
                top_reach = int(round(((energy - 0.65) / 0.35) * (len(g.top) // 2)))
                top_c = GOLD if (bar_num % 2 == 0) else SNOW
                for k in range(min(top_reach, len(g.top) // 2)):
                    pixels[g.top[k]] = scale(top_c, b)
                    pixels[g.top[len(g.top) - 1 - k]] = scale(top_c, b)

        # ------------------------------------------------------------------
        # 5. 4-CORNER STARBURST (Beat shockwaves colliding at side centers!)
        # ------------------------------------------------------------------
        elif scene == "corner_starburst":
            decay = 0.80
            for i in range(n):
                tw = (0.5 + 0.5 * math.sin(elapsed * 3.8 + self.phases[i])) ** 2.4
                pixels[i] = scale(MIDNIGHT, 0.28 * b)
                if i % 9 == 0:
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, tw * 0.55 * b))
            wave_speed = 1.0 / max(0.2, 2.0 * self.beat_s)
            alive = []
            for w in self.waves:
                w["r"] += dt * wave_speed
                if w["r"] < 1.35:
                    alive.append(w)
                    fade = max(0.0, 1.0 - w["r"] / 1.35)
                    for i in range(n):
                        d = abs(g.corner_dist[i] - w["r"])
                        if d < 0.22:
                            f = (1.0 - d / 0.22) * fade
                            c = lerp(w["col"], SNOW, f * 0.50)
                            pixels[i] = add_rgb(pixels[i], scale(c, f * b))
            self.waves = alive

        # ------------------------------------------------------------------
        # 6. WINTER AURORA PULSE (Northern Lights across Top & upper sides)
        # ------------------------------------------------------------------
        elif scene == "winter_aurora_pulse":
            decay = 0.84
            swell = 0.65 + 0.35 * math.sin(bar_frac * 2.0 * math.pi)
            for i in range(n):
                x = g.x[i]
                y = g.y[i]
                c1 = 0.5 + 0.5 * math.sin(x * 4.0 + elapsed * 1.1 + y * 0.8)
                c2 = 0.5 + 0.5 * math.sin(x * 7.2 - elapsed * 0.8 + 1.4)
                col = lerp(DEEP_BLUE, EMERALD, c1)
                col = lerp(col, CYAN, c2 * 0.65)
                col = lerp(col, PURPLE, max(0.0, c1 - 0.65) * 2.0)
                sky = 0.30 + 0.70 * ((y + 1.0) * 0.5)
                pixels[i] = scale(col, (0.25 + 0.75 * c1 * swell) * sky * b)
            if high > 0.45:
                for _ in range(int(high * 12)):
                    pixels[self.rng.randrange(n)] = add_rgb(pixels[self.rng.randrange(n)], scale(SNOW, 0.7 * b))

        # ------------------------------------------------------------------
        # 7. HEARTH & STAR OF BETHLEHEM (Warm bottom candles + Top-Center Star)
        # ------------------------------------------------------------------
        elif scene == "hearth_and_star":
            decay = 0.84
            top_c = g.top_center
            star_strength = min(1.0, 0.25 + 0.75 * mid + 0.30 * beat_env)
            for i in range(n):
                fl = 0.58 + 0.24 * math.sin(elapsed * 5.0 * self.rates[i] + self.phases[i]) + 0.18 * math.sin(elapsed * 9.0 + self.phases[i])
                sill = 0.55 + 0.45 * max(0.0, -g.y[i])
                c = lerp(CANDLE, WARM_WHITE, max(0.0, fl - 0.45))
                pixels[i] = scale(c, max(0.18, fl) * sill * 0.82 * b)
                d_top = min(abs(i - top_c), n - abs(i - top_c))
                if d_top < 24:
                    halo = (1.0 - d_top / 24.0) ** 2.0 * star_strength
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, halo * 0.90 * b))

        # ------------------------------------------------------------------
        # 8. GRAND FINALE FIREWORKS (Beat rockets up sides + festive Top bursts!)
        # ------------------------------------------------------------------
        else:
            decay = 0.80
            for k, idx in enumerate(g.bottom_l2r):
                c = RED if ((k // 5 + beat_num) % 2 == 0) else EMERALD
                pixels[idx] = scale(c, (0.25 + 0.70 * bass) * b)
            rocket_speed = 1.0 / max(0.22, 1.8 * self.beat_s)
            alive = []
            for rk in self.rockets:
                rk["pos"] += dt * rocket_speed
                rail = g.left_b2t if rk["side"] == 0 else g.right_b2t
                if rk["pos"] < 1.0:
                    alive.append(rk)
                    p = int(rk["pos"] * max(1, len(rail) - 1))
                    for t in range(8):
                        if p - t >= 0:
                            pixels[rail[p - t]] = add_rgb(
                                pixels[rail[p - t]],
                                scale(rk["col"], (1.0 - t / 8.0) * b),
                            )
                elif rk["pos"] < 1.55:
                    alive.append(rk)
                    fade = max(0.0, 1.0 - (rk["pos"] - 1.0) / 0.55)
                    for k, idx in enumerate(g.top_l2r):
                        if (k + beat_num) % 3 == 0:
                            pixels[idx] = add_rgb(
                                pixels[idx],
                                scale(lerp(rk["col"], SNOW, fade * 0.55), fade * b),
                            )
            self.rockets = alive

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


def play_christmas_track(
    strip,
    renderer,
    path,
    track_num,
    total_tracks,
    audio_backend,
    audio_pin,
    volume,
    stop_flag,
):
    arc_id, _rank, scene_seq = _classify_christmas_track(path)
    title = os.path.splitext(os.path.basename(path))[0]
    print(f"\n[{track_num}/{total_tracks}] {title}", flush=True)

    pcm_bytes = decode_audio_ffmpeg(path)
    bpm, beats_per_bar, phase_s = detect_tempo_and_meter(pcm_bytes, SAMPLE_RATE)
    analysis = analyze_audio(pcm_bytes, fps=FPS)
    total_s = analysis["total_s"]
    pdm_gain = volume_to_pdm_gain(volume)

    play_bytes = pcm_bytes
    if audio_backend in ("pw-play", "aplay") and volume < 99.5:
        arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
        arr *= max(0.01, min(1.0, volume / 100.0))
        play_bytes = np.clip(arr, -32768, 32767).astype("<i2").tobytes()

    print(
        f"  Detected: {bpm:.1f} BPM | {beats_per_bar}/4 | phase {phase_s:.2f}s | {total_s:.1f}s | arc: {arc_id}",
        flush=True,
    )
    renderer.reset(scene_seq, bpm, beats_per_bar, phase_s)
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
        description="Christmas Pop 4-Sided Window Beat-Synced Light & Music Spectacular!"
    )
    parser.add_argument("--mp3-dir", default=None, help="Directory with Christmas Pop MP3s (auto-checks ./mp3 and ~/Music)")
    parser.add_argument("--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})")
    parser.add_argument("--audio-pin", type=int, default=AUDIO_PIN, help=f"PDM audio GPIO pin (default: {AUDIO_PIN})")
    parser.add_argument("--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs (default: {NUM_LEDS})")
    parser.add_argument("--volume", type=float, default=100.0, help="Audio volume 1..100 (default: 100)")
    parser.add_argument("--brightness", type=int, default=88, help="LED brightness 10..100 (default: 88)")
    parser.add_argument("--song", type=int, default=None, help="Play just one Christmas Pop track (1-based index)")
    parser.add_argument("--shuffle", action="store_true", help="Shuffle Christmas Pop tracks")
    parser.add_argument("--loop", action="store_true", help="Loop the show continuously until Ctrl+C")
    parser.add_argument("--no-audio", action="store_true", help="Silent light-show mode")
    args = parser.parse_args()

    tracks = discover_christmas_pop_tracks(args.mp3_dir, shuffle=args.shuffle)
    if not tracks:
        raise SystemExit("No Christmas Pop MP3 files found in ./mp3 or ~/Music.")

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
    renderer = ChristmasPopRenderer(args.num_leds, brightness=args.brightness / 100.0)

    print("=" * 70)
    print("  CHRISTMAS POP 4-SIDED WINDOW LIGHT & MUSIC SPECTACULAR!")
    print("=" * 70)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:  {audio_backend} (GPIO{args.audio_pin}) @ volume {args.volume:.0f}/100")
    print(f"  Tracks: {len(tracks)} Christmas Pop songs from {os.path.dirname(tracks[0])}")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 70, flush=True)

    try:
        while not stop_flag["stop"]:
            for idx, path in enumerate(tracks, 1):
                if stop_flag["stop"]:
                    break
                play_christmas_track(
                    strip,
                    renderer,
                    path,
                    idx,
                    len(tracks),
                    audio_backend,
                    args.audio_pin,
                    args.volume,
                    stop_flag,
                )
                if idx < len(tracks) and not stop_flag["stop"]:
                    t0 = time.monotonic()
                    while not stop_flag["stop"]:
                        el = time.monotonic() - t0
                        if el >= 1.6:
                            break
                        renderer.render_interlude(strip, el, 1.6)
                        time.sleep(0.02)
            if not args.loop:
                break
        print("\nMerry Christmas! Christmas Pop Spectacular complete!", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nChristmas Pop Spectacular stopped.", flush=True)
    finally:
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
