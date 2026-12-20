#!/usr/bin/env python3
"""SUPERKITTIES: WILLA (SU-PURR WILD!) — DP Beat-1 & Tonic-Synced 4-Sided Window Show!

Upgraded with the full MIR pipeline from christmas_pop_spectacular.py:
  - Ellis DP Beat Tracker + 4-Cue Harmonic-Change Viterbi HMM Beat-1 Finder
  - 4096-pt Hi-Res Chroma Key & Tonic Resolution Bloom (on Beat-1 phrase ends!)
  - Strict Beat-1-Only scene switches & phrase builds (never on Beat 2, 3, or 4!)
  - Zero dark gaps between songs (background decode during Willa jungle interlude)
  - Full Google Home Mini / Cast Speaker Group support (`--cast`) + `--preview`!

Examples:
  python3 willa_spectacular.py
  python3 willa_spectacular.py --cast "Main floor speakers" --volume 65
  python3 willa_spectacular.py --preview 20 --beat-debug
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

import numpy as np

from audio_light_show import (
    FPS,
    SAMPLE_RATE,
    add_rgb,
    collect_tracks,
    decode_audio_ffmpeg,
    lerp,
    scale,
    volume_to_pdm_gain,
)
from christmas_pop_spectacular import (
    AUDIO_LATENCY_S,
    _default_mp3_dirs,
    _start_audio_process_safe,
    _stop_audio_process,
    analyze_track_complete,
)
from first_led_red import (
    GPIO_PIN as LED_PIN,
    HAS_RP1_PIO,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)

AUDIO_PIN = 18 if HAS_RP1_PIO else 21
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PDM_BIN = os.path.join(SCRIPT_DIR, "pio_pdm_audio")
GPIO_PDM_BIN = os.path.join(SCRIPT_DIR, "gpio_pdm_audio")

WILLA_KEYWORDS = (
    "willa",
    "su-purr wild",
    "su-purr roar",
    "so glam",
    "having a blast",
    "new traditions",
)

OFF = (0, 0, 0)
WHITE = (240, 245, 255)
WILLA_PURPLE = (165, 25, 255)
WILLA_LAVENDER = (210, 110, 255)
JUNGLE_EMERALD = (0, 225, 65)
JUNGLE_TEAL = (0, 235, 190)
ROAR_GOLD = (255, 165, 0)
TIGER_AMBER = (255, 85, 0)
GLAM_MAGENTA = (255, 15, 150)
GLAM_ROSE = (255, 75, 185)
WARM_GOLD = (255, 145, 35)
MIDNIGHT_JUNGLE = (18, 12, 72)


def _classify_willa_track(path):
    name = os.path.basename(path).lower()
    if "having a blast" in name:
        return ("blast", "Having a Blast (Party Jam)", 40, [WILLA_PURPLE, GLAM_MAGENTA, JUNGLE_TEAL, ROAR_GOLD])
    if "su-purr roar" in name:
        return ("roar", "Ready to Su-Purr Roar!", 20, [WILLA_PURPLE, ROAR_GOLD, TIGER_AMBER, JUNGLE_EMERALD])
    if "so glam" in name:
        return ("glam", "So Glam (Runway Sparkle)", 30, [GLAM_MAGENTA, WILLA_LAVENDER, ROAR_GOLD, JUNGLE_TEAL])
    if "new traditions" in name:
        return ("traditions", "New Traditions (Warm Finale)", 50, [WARM_GOLD, WILLA_LAVENDER, GLAM_ROSE, JUNGLE_EMERALD])
    if "su-purr wild" in name and "compilation" not in name:
        return ("wild", "Su-Purr Wild (Jungle Opener)", 10, [JUNGLE_EMERALD, WILLA_PURPLE, ROAR_GOLD, JUNGLE_TEAL])
    return ("wild", "Willa Su-Purr Wild", 60, [WILLA_PURPLE, JUNGLE_EMERALD, GLAM_MAGENTA, ROAR_GOLD])


def discover_willa_tracks(mp3_dir=None, include_compilation=False, include_dups=False, shuffle=False):
    candidates = [mp3_dir] if mp3_dir else list(_default_mp3_dirs())
    seen = set()
    tracks = []
    for d in candidates:
        if d and os.path.isdir(d):
            for p in collect_tracks([d], shuffle=False):
                real = os.path.realpath(p)
                if real in seen:
                    continue
                bn = os.path.basename(p).lower()
                if any(kw in bn for kw in WILLA_KEYWORDS):
                    seen.add(real)
                    tracks.append(p)

    if not include_compilation:
        tracks = [p for p in tracks if "compilation" not in os.path.basename(p).lower()]
    if not include_dups:
        has_ext_roar = any(
            "su-purr roar" in os.path.basename(p).lower() and "extended" in os.path.basename(p).lower()
            for p in tracks
        )
        if has_ext_roar:
            tracks = [
                p for p in tracks
                if not ("su-purr roar" in os.path.basename(p).lower() and "extended" not in os.path.basename(p).lower())
            ]
    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: (_classify_willa_track(p)[2], os.path.basename(p).lower()))
    return tracks


class WillaTempoRenderer:
    """DP Beat-1, phrase-building & tonic-synced 4-sided window choreography for Willa!"""

    STYLE_SCENES = {
        "wild": ("phrase_build_wild", "meter_sides", "wild_jungle_eq", "roar_nova"),
        "roar": ("roar_nova", "phrase_build_wild", "wild_jungle_eq", "tempo_pendulum"),
        "glam": ("so_glam_runway", "phrase_build_wild", "meter_sides", "tempo_pendulum"),
        "blast": ("meter_sides", "so_glam_runway", "phrase_build_wild", "roar_nova"),
        "traditions": ("traditions_glow", "phrase_build_wild", "tempo_pendulum", "roar_nova"),
    }

    def __init__(self, num_leds, brightness=0.88, beat_debug=False):
        self.num_leds = max(4, int(num_leds))
        self.geom = get_window_geometry(self.num_leds)
        self.brightness = max(0.01, min(1.0, float(brightness)))
        self.beat_debug = bool(beat_debug)
        self.rng = random.Random()
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.num_leds)]
        self.ordered_cw = self.geom.top + self.geom.right + self.geom.bottom + self.geom.left
        self.ordered_ccw = list(reversed(self.ordered_cw))
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.reset("wild", [WILLA_PURPLE, JUNGLE_EMERALD, ROAR_GOLD, JUNGLE_TEAL], 134.0, 4, [0.0, 0.45])

    def reset(self, style, palette, bpm, beats_per_bar, beat_times, beat_in_bar_seq=None, bar_nums=None):
        self.style = style
        self.palette = list(palette)
        self.bpm = max(60.0, float(bpm))
        self.beats_per_bar = int(beats_per_bar)
        self.beat_s = 60.0 / self.bpm
        self.beat_times = list(beat_times) if beat_times else [0.0]
        self.beat_in_bar_seq = (
            list(beat_in_bar_seq) if beat_in_bar_seq else [k % self.beats_per_bar for k in range(len(self.beat_times))]
        )
        self.bar_nums = (
            list(bar_nums) if bar_nums else [k // self.beats_per_bar for k in range(len(self.beat_times))]
        )
        self.scene_seq = self.STYLE_SCENES.get(style, self.STYLE_SCENES["wild"])
        self.active_scene = self.scene_seq[0]
        self.prev_scene_pixels = [OFF] * self.num_leds
        self.scene_blend = 1.0
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.last_grid_beat = -1
        self.tonic_bloom = 0.0
        self.tonic_cooldown_s = 0.0
        self.roar_waves = []
        self.rockets = []

    def _lookup_beat_grid(self, elapsed):
        bt = self.beat_times
        k = bisect.bisect_right(bt, elapsed) - 1
        if k < 0:
            return -1, 0.0, -1, -1
        if k >= len(bt) - 1:
            extra = (elapsed - bt[-1]) / self.beat_s
            add_b = int(math.floor(max(0.0, extra)))
            last_k = len(bt) - 1
            b_in_bar = (self.beat_in_bar_seq[last_k] + add_b) % self.beats_per_bar
            bar_n = self.bar_nums[last_k] + ((self.beat_in_bar_seq[last_k] + add_b) // self.beats_per_bar)
            return last_k + add_b, max(0.0, extra - add_b), bar_n, b_in_bar
        span = max(0.05, bt[k + 1] - bt[k])
        frac = max(0.0, min(0.999, (elapsed - bt[k]) / span))
        return k, frac, self.bar_nums[k], self.beat_in_bar_seq[k]

    def render_interlude(self, strip, elapsed, duration):
        n = self.num_leds
        g = self.geom
        b = self.brightness
        fade_in = min(1.0, elapsed / 0.35)
        breathe = 0.72 + 0.28 * math.sin(elapsed * 2.4)
        for i in range(n):
            w = 0.5 + 0.5 * math.sin(g.angle[i] * 3.0 - elapsed * 3.5)
            c = lerp(WILLA_PURPLE, JUNGLE_EMERALD, w)
            r, gr, bl = scale(c, (0.25 + 0.50 * w) * fade_in * breathe * b)
            strip.set_pixel(i, r, gr, bl)
        strip.show()

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_audio_beat, tonic_strength=0.0):
        n = self.num_leds
        g = self.geom
        pal = self.palette
        b = self.brightness
        bass = max(0.0, min(1.0, bass))
        mid = max(0.0, min(1.0, mid))
        high = max(0.0, min(1.0, high))
        energy = max(0.0, min(1.0, energy))
        tonic_strength = max(0.0, min(1.0, tonic_strength))

        beat_num, beat_frac, bar_num, beat_in_bar = self._lookup_beat_grid(elapsed)
        if beat_num < 0:
            t_b1 = max(0.05, self.beat_times[0])
            rise = max(0.0, min(1.0, elapsed / t_b1))
            for i in range(n):
                tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 5.0 + self.phases[i]))
                c = lerp(WILLA_PURPLE, ROAR_GOLD, rise)
                r, gr, bl = scale(c, tw * (0.20 + 0.55 * rise * (0.4 + 0.6 * energy)) * b)
                strip.set_pixel(i, r, gr, bl)
            strip.show()
            return

        beat_float = beat_num + beat_frac
        bar_frac = (beat_in_bar + beat_frac) / float(self.beats_per_bar)
        phrase_bars = 2
        phrase_beats = phrase_bars * self.beats_per_bar
        phrase_num = bar_num // phrase_bars
        beat_in_phrase = (bar_num % phrase_bars) * self.beats_per_bar + beat_in_bar
        beat_env = math.exp(-beat_frac * 4.2)
        is_downbeat = (beat_in_bar == 0)
        is_phrase_downbeat = (beat_in_phrase == 0 and phrase_num > 0)

        # Strict Beat-1-only scene switching
        target_scene = self.scene_seq[(bar_num // 8) % len(self.scene_seq)]
        if target_scene != self.active_scene and is_downbeat:
            self.prev_scene_pixels = [(int(t[0]), int(t[1]), int(t[2])) for t in self.trail]
            self.active_scene = target_scene
            self.scene_blend = 0.0
            self.roar_waves.clear()
            self.rockets.clear()
        scene = self.active_scene
        if self.scene_blend < 1.0:
            self.scene_blend = min(1.0, self.scene_blend + dt / max(0.25, self.beat_s))

        # Tonic resolution bloom on Beat 1 of phrase
        self.tonic_cooldown_s = max(0.0, self.tonic_cooldown_s - dt)
        if self.tonic_bloom > 0.0:
            self.tonic_bloom = max(0.0, self.tonic_bloom - dt / max(0.6, 2.2 * self.beat_s))
        if (
            self.tonic_cooldown_s <= 0.0
            and is_phrase_downbeat
            and beat_frac < 0.35
            and tonic_strength >= 0.56
            and energy >= 0.30
        ):
            self.tonic_bloom = 1.0
            self.tonic_cooldown_s = phrase_beats * self.beat_s * 0.75

        if beat_num > self.last_grid_beat:
            self.last_grid_beat = beat_num
            if scene == "roar_nova" and is_downbeat:
                self.roar_waves.append({"r": 0.0, "col": pal[bar_num % len(pal)]})
                if len(self.roar_waves) > 4:
                    self.roar_waves.pop(0)
            if scene == "traditions_glow" and (is_downbeat or (self.beats_per_bar == 4 and beat_in_bar == 2)):
                self.rockets.append({"side": (beat_num // 2) % 2, "pos": 0.0, "col": pal[beat_num % len(pal)]})
                if len(self.rockets) > 6:
                    self.rockets.pop(0)

        pixels = [OFF] * n
        decay = 0.74

        if scene == "phrase_build_wild":
            ordered = self.ordered_cw if (phrase_num % 2 == 0) else self.ordered_ccw
            for s_idx in range(beat_in_phrase + 1):
                lo = (s_idx * n) // phrase_beats
                hi = ((s_idx + 1) * n) // phrase_beats
                col = pal[(phrase_num + s_idx) % len(pal)]
                if s_idx == beat_in_phrase:
                    lvl = 0.68 + 0.32 * beat_env
                    c = lerp(col, WHITE, 0.35 * beat_env)
                else:
                    lvl = 0.42 + 0.18 * energy
                    c = col
                rgb = scale(c, lvl * b)
                for k in range(lo, hi):
                    pixels[ordered[k]] = rgb

        elif scene == "meter_sides":
            for i in range(n):
                s = g.side_of[i]
                col = pal[(s + bar_num) % len(pal)]
                is_active = (s == beat_in_bar) if self.beats_per_bar == 4 else (
                    (beat_in_bar == 0 and s == 0) or (beat_in_bar == 1 and s in (1, 3)) or (beat_in_bar == 2 and s == 2)
                )
                if is_active:
                    c = lerp(col, WHITE, 0.35 * beat_env if is_downbeat else 0.15 * beat_env)
                    lvl = 0.45 + 0.55 * beat_env
                else:
                    c = col
                    lvl = 0.16 + 0.28 * energy
                pixels[i] = scale(c, lvl * b)

        elif scene == "tempo_pendulum":
            decay = 0.78
            beam_angle = (bar_frac * 2.0 * math.pi) % (2.0 * math.pi)
            c1, c2 = pal[bar_num % len(pal)], pal[(bar_num + 2) % len(pal)]
            for i in range(n):
                diff = abs(g.angle[i] - beam_angle)
                if diff > math.pi:
                    diff = 2.0 * math.pi - diff
                f1 = max(0.0, math.cos(min(math.pi * 0.5, diff * 2.1))) ** 2.0
                f2 = max(0.0, math.cos(min(math.pi * 0.5, abs(math.pi - diff) * 2.3))) ** 2.2
                px = scale(MIDNIGHT_JUNGLE, (0.18 + 0.25 * mid) * b)
                if f1 > 0.04:
                    px = add_rgb(px, scale(lerp(c1, WHITE, 0.35 * beat_env if is_downbeat else 0.12 * beat_env), f1 * b))
                if f2 > 0.04:
                    px = add_rgb(px, scale(c2, f2 * (0.6 + 0.4 * bass) * b))
                pixels[i] = px

        elif scene == "wild_jungle_eq":
            decay = 0.66
            bot_col = pal[bar_num % len(pal)]
            for k, idx in enumerate(g.bottom_l2r):
                stripe = 0.55 + 0.45 * math.sin(k * 0.6 - beat_float * math.pi)
                pixels[idx] = scale(bot_col, min(1.0, (0.25 + 0.75 * bass) * stripe) * b)
            lvl_l = min(1.0, 0.18 + 0.82 * (0.55 * bass + 0.45 * mid))
            lvl_r = min(1.0, 0.18 + 0.82 * (0.55 * mid + 0.45 * high))
            eighth_step = int(beat_float * 2.0)
            for s_idx, (rail, lvl) in enumerate(((g.left_b2t, lvl_l), (g.right_b2t, lvl_r))):
                rlen = len(rail)
                for k in range(int(round(lvl * rlen))):
                    c = ROAR_GOLD if ((k - eighth_step) % 7) == 0 else pal[s_idx]
                    pixels[rail[k]] = scale(c, (0.5 + 0.5 * (k / max(1, rlen))) * b)
            top_lvl = (0.35 + 0.65 * beat_env) if is_downbeat else (0.20 + 0.35 * high)
            for idx in g.top_l2r:
                pixels[idx] = scale(lerp(pal[2], WHITE, 0.45 * beat_env if is_downbeat else 0.0), top_lvl * b)

        elif scene == "so_glam_runway":
            decay = 0.70
            eighth = int(beat_float * 2.0)
            is_backbeat = (beat_in_bar in (1, 3)) if self.beats_per_bar == 4 else (beat_in_bar == 2)
            for i in range(n):
                bulb = (i - eighth * 2) % 8
                col = pal[(i // 8 + bar_num) % len(pal)]
                pixels[i] = scale(col, ((0.65 + 0.35 * beat_env) * (1.0 - bulb * 0.25) if bulb < 3 else 0.10) * b)
            if is_backbeat and beat_env > 0.20:
                for c_idx in g.corners_cw:
                    for d in range(-7, 8):
                        pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(WHITE, (1.0 - abs(d) / 8.0) ** 1.4 * beat_env * b))

        elif scene == "roar_nova":
            decay = 0.80
            bg_c = pal[(bar_num + 1) % len(pal)]
            for i in range(n):
                pixels[i] = scale(bg_c, (0.14 + 0.25 * mid) * b)
            wave_speed = 1.0 / max(0.2, 2.0 * self.beat_s)
            alive = []
            for w in self.roar_waves:
                w["r"] += dt * wave_speed
                if w["r"] < 1.35:
                    alive.append(w)
                    fade = max(0.0, 1.0 - w["r"] / 1.35)
                    for i in range(n):
                        d = abs(g.corner_dist[i] - w["r"])
                        if d < 0.22:
                            f = (1.0 - d / 0.22) * fade
                            pixels[i] = add_rgb(pixels[i], scale(lerp(w["col"], WHITE, f * 0.45), f * b))
            self.roar_waves = alive

        else:  # traditions_glow
            decay = 0.82
            breathe = 0.55 + 0.45 * math.sin(bar_frac * 2.0 * math.pi)
            for i in range(n):
                c = lerp(WARM_GOLD, WILLA_LAVENDER, (g.y[i] + 1.0) * 0.5)
                pixels[i] = scale(c, (0.25 + 0.55 * breathe * (0.4 + 0.6 * energy)) * b)
            rocket_speed = 1.0 / max(0.25, 2.0 * self.beat_s)
            alive = []
            for rk in self.rockets:
                rk["pos"] += dt * rocket_speed
                rail = g.left_b2t if rk["side"] == 0 else g.right_b2t
                if rk["pos"] < 1.0:
                    alive.append(rk)
                    p = int(rk["pos"] * max(1, len(rail) - 1))
                    for t in range(8):
                        if p - t >= 0:
                            pixels[rail[p - t]] = add_rgb(pixels[rail[p - t]], scale(rk["col"], (1.0 - t / 8.0) * b))
                elif rk["pos"] < 1.5:
                    alive.append(rk)
                    fade = max(0.0, 1.0 - (rk["pos"] - 1.0) / 0.5)
                    for k, idx in enumerate(g.top_l2r):
                        if (k + bar_num) % 3 == 0:
                            pixels[idx] = add_rgb(pixels[idx], scale(lerp(rk["col"], WHITE, fade * 0.5), fade * b))
            self.rockets = alive

        # Universal Beat-1 4-Corner Diamond Signature
        if is_downbeat and beat_env > 0.22:
            flare = (beat_env ** 1.6) * 0.75 * b
            for c_idx in g.corners_cw:
                for d in range(-4, 5):
                    pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(lerp(ROAR_GOLD, WHITE, 0.65), (1.0 - abs(d) / 5.0) * flare))

        # Tonic Resolution Bloom on Beat 1
        if self.tonic_bloom > 0.01:
            bt_p = 1.0 - self.tonic_bloom
            bf = math.sin(math.pi * bt_p)
            rr = bt_p * 1.15
            for i in range(n):
                dr = abs(g.corner_dist[i] - rr)
                if dr < 0.28:
                    rf = (1.0 - dr / 0.28) * bf
                    pixels[i] = add_rgb(pixels[i], scale(lerp(ROAR_GOLD, WHITE, rf * 0.65), rf * 0.85 * b))

        if self.scene_blend < 1.0:
            mix = 0.5 - 0.5 * math.cos(math.pi * self.scene_blend)
            pixels = [lerp(a, c, mix) for a, c in zip(self.prev_scene_pixels, pixels)]

        keep = decay ** (dt * 30.0)
        for i in range(n):
            pr, pg, pb = pixels[i]
            tr = self.trail[i]
            tr[0] = max(float(pr), tr[0] * keep)
            tr[1] = max(float(pg), tr[1] * keep)
            tr[2] = max(float(pb), tr[2] * keep)
            strip.set_pixel(i, int(tr[0]), int(tr[1]), int(tr[2]))
        strip.show()


def _prepare_willa_data(path, audio_backend, volume):
    style, label, _rank, palette = _classify_willa_track(path)
    pcm_bytes = decode_audio_ffmpeg(path)
    analysis = analyze_track_complete(pcm_bytes, meter_hint=4, fps=FPS)
    if audio_backend in ("pw-play", "aplay") and volume < 99.5:
        arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
        arr *= max(0.01, min(1.0, volume / 100.0))
        play_bytes = np.clip(arr, -32768, 32767).astype("<i2").tobytes()
        del pcm_bytes
    else:
        play_bytes = pcm_bytes
    return {
        "path": path,
        "title": os.path.splitext(os.path.basename(path))[0],
        "style": style,
        "label": label,
        "palette": palette,
        "analysis": analysis,
        "play_bytes": play_bytes,
    }


def play_prepared_willa(strip, renderer, data, track_num, total_tracks, audio_backend, audio_pin, volume, stop_flag, cast_player=None, max_seconds=None):
    an = data["analysis"]
    total_s = min(an["total_s"], float(max_seconds)) if max_seconds is not None else an["total_s"]
    pdm_gain = volume_to_pdm_gain(volume)
    latency_s = AUDIO_LATENCY_S.get(audio_backend, 0.0)

    print(f"\n[{track_num}/{total_tracks}] {data['label']} — {data['title']}", flush=True)
    print(
        f"  DP Grid: {an['bpm']:.2f} BPM | {an['beats_per_bar']}/4 | "
        f"Tonic: {an['tonic_name']} {an['key_mode']} | Beat-1 @ {an['first_beat1_s']:.2f}s (+{an['beat1_margin']:.2f})",
        flush=True,
    )
    renderer.reset(data["style"], data["palette"], an["bpm"], an["beats_per_bar"], an["beat_times"], an["beat_in_bar"], an["bar_nums"])

    proc = None
    feeder = None
    if cast_player is not None:
        print(f"  Casting to Google Home: {cast_player.device_name}...", flush=True)
        cast_player.start_track(data["path"], title=data["title"])
        t0 = time.monotonic()
    else:
        proc = _start_audio_process_safe(audio_backend, audio_pin, pdm_gain)
        def _feed():
            if proc is None or proc.stdin is None:
                return
            try:
                proc.stdin.write(data["play_bytes"])
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        feeder = threading.Thread(target=_feed, daemon=True)
        t0 = time.monotonic()
        feeder.start()

    last_t = t0
    last_frame_idx = -1
    n_frames = len(an["energy"])
    early_exit = False
    try:
        while not stop_flag["stop"]:
            now = time.monotonic()
            if cast_player is not None:
                if cast_player.is_finished():
                    break
                elapsed = cast_player.get_elapsed()
            else:
                elapsed = (now - t0) - latency_s
            if elapsed >= total_s:
                break
            if elapsed < 0.0:
                time.sleep(0.005)
                continue
            dt = max(0.001, min(0.1, now - last_t))
            last_t = now
            f_idx = min(n_frames - 1, int(elapsed * an["fps"]))
            is_beat = False
            if f_idx > last_frame_idx:
                is_beat = bool(np.any(an["beats"][max(0, last_frame_idx + 1) : f_idx + 1]))
                last_frame_idx = f_idx
            renderer.render(
                strip, elapsed, dt,
                float(an["bass"][f_idx]), float(an["mid"][f_idx]),
                float(an["high"][f_idx]), float(an["energy"][f_idx]),
                is_beat, float(an["tonic_strength"][f_idx]),
            )
            sleep_for = (1.0 / FPS) - (time.monotonic() - now)
            if sleep_for > 0.002:
                time.sleep(sleep_for)
        early_exit = stop_flag["stop"]
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        early_exit = True
        raise
    finally:
        if cast_player is not None:
            cast_player.stop_track()
        _stop_audio_process(proc, immediate=early_exit)
        if feeder is not None:
            feeder.join(timeout=0.5)


def main():
    parser = argparse.ArgumentParser(description="SuperKitties Willa — DP Beat-1 & Tonic-Synced 4-Sided Window Show!")
    parser.add_argument("--mp3-dir", default=None)
    parser.add_argument("--led-pin", type=int, default=LED_PIN)
    parser.add_argument("--audio-pin", type=int, default=AUDIO_PIN)
    parser.add_argument("--num-leds", type=int, default=NUM_LEDS)
    parser.add_argument("--volume", type=float, default=100.0)
    parser.add_argument("--brightness", type=int, default=88)
    parser.add_argument("--song", type=int, default=None)
    parser.add_argument("--include-compilation", action="store_true")
    parser.add_argument("--shuffle", action="store_true")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--no-audio", action="store_true")
    parser.add_argument("--cast", default=None, help="Google Home Mini / Cast Speaker Group name")
    parser.add_argument("--preview", type=float, default=None)
    parser.add_argument("--beat-debug", action="store_true", default=False)
    args = parser.parse_args()

    if args.num_leds < 4:
        parser.error("--num-leds must be at least 4")
    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (1 <= args.brightness <= 100):
        parser.error("--brightness must be between 1 and 100")

    tracks = discover_willa_tracks(args.mp3_dir, include_compilation=args.include_compilation, shuffle=args.shuffle)
    if not tracks:
        raise SystemExit("No Willa MP3 files found in ./mp3 or ~/Music.")
    if args.song is not None:
        if not (1 <= args.song <= len(tracks)):
            parser.error(f"--song must be between 1 and {len(tracks)}")
        tracks = [tracks[args.song - 1]]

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

    stop_flag = {"stop": False}
    def _on_sig(signum, frame):
        stop_flag["stop"] = True
    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = WillaTempoRenderer(args.num_leds, brightness=args.brightness / 100.0, beat_debug=args.beat_debug)
    cast_player = None
    if args.cast:
        from cast_audio import CastTrackPlayer
        cast_player = CastTrackPlayer(args.cast, volume=args.volume if args.volume != 100.0 else 65.0)

    print("=" * 72)
    print("  SUPERKITTIES: WILLA (SU-PURR WILD!) — DP BEAT-1 & TONIC SYNCED!")
    print("=" * 72)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:  {'Google Cast -> ' + args.cast if cast_player else audio_backend} @ volume {args.volume:.0f}/100")
    print(f"  Tracks: {len(tracks)} Willa songs")
    print("=" * 72, flush=True)

    def _prepare_with_interlude(path, min_s=1.4):
        res = {"data": None, "err": None}
        def _w():
            try:
                res["data"] = _prepare_willa_data(path, audio_backend, args.volume)
            except Exception as exc:
                res["err"] = exc
        th = threading.Thread(target=_w, daemon=True)
        th.start()
        t0 = time.monotonic()
        while not stop_flag["stop"] and (th.is_alive() or (time.monotonic() - t0) < min_s):
            el = time.monotonic() - t0
            renderer.render_interlude(strip, el, max(min_s, el + 0.1))
            time.sleep(0.02)
        th.join(timeout=0.5)
        if res["err"] is not None:
            print(f"  Skipping {os.path.basename(path)}: {res['err']}", file=sys.stderr, flush=True)
            return None
        return res["data"]

    try:
        while not stop_flag["stop"]:
            for idx, path in enumerate(tracks, 1):
                if stop_flag["stop"]:
                    break
                data = _prepare_with_interlude(path, min_s=0.6 if idx == 1 else 1.5)
                if data is None or stop_flag["stop"]:
                    continue
                play_prepared_willa(
                    strip, renderer, data, idx, len(tracks),
                    audio_backend, args.audio_pin, args.volume, stop_flag,
                    cast_player=cast_player, max_seconds=args.preview,
                )
                del data
            if not args.loop:
                break
        print("\nWilla Su-Purr Wild Spectacular complete — ROAR!", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
    finally:
        if cast_player is not None:
            cast_player.close()
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
