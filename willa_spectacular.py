#!/usr/bin/env python3
"""SUPERKITTIES: WILLA (SU-PURR WILD!) 4-Sided Window Light & Music Spectacular!

Automatically discovers Willa's MP3 tracks in ./mp3 or ~/Music, analyzes each
song's real tempo (BPM), downbeat phase offset, and time signature (4/4 vs 3/4)
via spectral-flux onset autocorrelation, and drives tempo- & bar-locked 4-sided
window choreography synced at 45 FPS to both the musical grid AND live FFT
bass/vocal/high energy:

  - Meter-Locked 4-Side Stepper : Literally counts Beats 1-2-3-4 clockwise
    around Top -> Right -> Bottom -> Left in exact lockstep with the BPM!
  - Tempo Pendulum Searchlight  : Swings across the window in exact 1-beat /
    1-bar lockstep with a bright Beat-1 downbeat flare.
  - Su-Purr Wild Jungle EQ      : Dual vertical emerald/purple EQ bars with
    8th-note scrolling golden tiger stripes & bar-downbeat Top roar bursts.
  - So Glam Runway              : 8th-note glam runway bulbs + snare-backbeat
    (Beats 2 & 4) 4-corner camera flashes + high-frequency diamond sparkles.
  - 4-Corner Roar Supernova     : Downbeat shockwaves blasting out of all 4
    window corners and colliding at side midpoints on Beat 3!
  - New Traditions Glow         : Half-bar breathing warm gold & lavender glow
    with bar-locked celebratory rockets up Left & Right sides.

Plays real MP3 audio through:
  - Pi Zero 2 W : 1.92 MHz hardware PCM PDM on GPIO 21 (pin 40) via ./gpio_pdm_audio
  - Pi 5        : 4.0 MHz RP1 PIO DMA PDM on GPIO 18 via ./pio_pdm_audio
  - Fallback    : PipeWire (pw-play) or ALSA (aplay)

Examples:
  python3 willa_spectacular.py               # full 5-song Willa show (~8.5 min)
  python3 willa_spectacular.py --song 1      # play just Su-Purr Wild
  python3 willa_spectacular.py --loop        # loop forever until Ctrl+C
  python3 willa_spectacular.py --analyze-only # print detected BPM & time sigs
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

AUDIO_PIN = 18 if HAS_RP1_PIO else 21  # Pi 5: GPIO18 (pin 12); Pi Zero 2 W: GPIO21 (pin 40)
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

# Willa / Su-Purr Wild signature colors (WS2812B-tuned)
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


def _classify_willa_track(path):
    """Return (style_id, label, sort_rank, palette) for a Willa MP3."""
    name = os.path.basename(path).lower()
    if "having a blast" in name:
        return (
            "blast",
            "Having a Blast (Party Jam)",
            40,
            [WILLA_PURPLE, GLAM_MAGENTA, JUNGLE_TEAL, ROAR_GOLD],
        )
    if "su-purr roar" in name:
        return (
            "roar",
            "Ready to Su-Purr Roar!",
            20,
            [WILLA_PURPLE, ROAR_GOLD, TIGER_AMBER, JUNGLE_EMERALD],
        )
    if "so glam" in name:
        return (
            "glam",
            "So Glam (Runway Sparkle)",
            30,
            [GLAM_MAGENTA, WILLA_LAVENDER, ROAR_GOLD, JUNGLE_TEAL],
        )
    if "new traditions" in name:
        return (
            "traditions",
            "New Traditions (Warm Finale)",
            50,
            [WARM_GOLD, WILLA_LAVENDER, GLAM_ROSE, JUNGLE_EMERALD],
        )
    if "su-purr wild" in name and "compilation" not in name:
        return (
            "wild",
            "Su-Purr Wild (Jungle Opener)",
            10,
            [JUNGLE_EMERALD, WILLA_PURPLE, ROAR_GOLD, JUNGLE_TEAL],
        )
    return (
        "wild",
        "Willa Su-Purr Wild",
        60,
        [WILLA_PURPLE, JUNGLE_EMERALD, GLAM_MAGENTA, ROAR_GOLD],
    )


def discover_willa_tracks(mp3_dir=None, include_compilation=False, include_dups=False, shuffle=False):
    candidates = [mp3_dir] if mp3_dir else list(_default_mp3_dirs())
    tracks = []
    for d in candidates:
        if d and os.path.isdir(d):
            found = collect_tracks([d], shuffle=False)
            willa_found = [
                p for p in found
                if any(kw in os.path.basename(p).lower() for kw in WILLA_KEYWORDS)
            ]
            if willa_found:
                tracks = willa_found
                break

    if not include_compilation:
        tracks = [p for p in tracks if "compilation" not in os.path.basename(p).lower()]

    if not include_dups:
        # Prefer "(Extended)" when both short & extended versions of Ready to Su-Purr Roar exist
        has_ext_roar = any(
            "su-purr roar" in os.path.basename(p).lower()
            and "extended" in os.path.basename(p).lower()
            for p in tracks
        )
        if has_ext_roar:
            tracks = [
                p for p in tracks
                if not (
                    "su-purr roar" in os.path.basename(p).lower()
                    and "extended" not in os.path.basename(p).lower()
                )
            ]

    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: (_classify_willa_track(p)[2], os.path.basename(p).lower()))
    return tracks


def detect_tempo_and_meter(pcm_bytes, sample_rate=SAMPLE_RATE):
    """Estimate (bpm, beats_per_bar, phase_offset_s) from 16-bit mono PCM.

    Uses half-wave rectified log spectral-flux onset autocorrelation for BPM,
    bass-onset periodicity at 3-beat vs 4-beat lags for time signature, and
    comb-filter phase alignment for the downbeat offset.
    """
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
    # Analyze up to the first 90 seconds for fast, accurate estimation
    y_seg = samples[: int(min(len(samples), 90 * sample_rate))]
    hop = 256
    n_fft = 1024
    env_fps = sample_rate / float(hop)
    n_frames = max(1, (len(y_seg) - n_fft) // hop)
    if n_frames < 64:
        return 128.0, 4, 0.0

    win = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sample_rate)
    low_m = (freqs >= 40.0) & (freqs < 300.0)
    full_m = (freqs >= 40.0) & (freqs < 6000.0)

    flux = np.zeros(n_frames, dtype=np.float32)
    bass_flux = np.zeros(n_frames, dtype=np.float32)
    prev_spec = None
    for i in range(n_frames):
        frame = y_seg[i * hop : i * hop + n_fft] * win
        spec = np.log1p(10.0 * np.abs(np.fft.rfft(frame)))
        if prev_spec is not None:
            diff = np.maximum(0.0, spec - prev_spec)
            flux[i] = float(np.mean(diff[full_m]))
            bass_flux[i] = float(np.mean(diff[low_m]))
        prev_spec = spec

    f_centered = flux - np.mean(flux)
    ac = np.correlate(f_centered, f_centered, mode="full")[n_frames - 1 :]
    if ac[0] > 0:
        ac /= ac[0]

    best_bpm = 130.0
    best_score = -1.0
    for bpm_x2 in range(160, 351):  # 80.0 .. 175.0 BPM in 0.5 BPM steps
        bpm = bpm_x2 * 0.5
        lag = env_fps * 60.0 / bpm
        l0 = int(round(lag))
        l2 = int(round(lag * 2.0))
        l4 = int(round(lag * 4.0))
        score = 0.0
        if l0 < len(ac):
            score += ac[l0]
        if l2 < len(ac):
            score += 0.65 * ac[l2]
        if l4 < len(ac):
            score += 0.40 * ac[l4]
        if 95.0 <= bpm <= 155.0:
            score *= 1.12
        if score > best_score:
            best_score = score
            best_bpm = bpm

    # Time signature: compare 3-beat (3/4) vs 4-beat (4/4) bass-onset autocorrelation
    bf_centered = bass_flux - np.mean(bass_flux)
    bac = np.correlate(bf_centered, bf_centered, mode="full")[n_frames - 1 :]
    if bac[0] > 0:
        bac /= bac[0]
    beat_lag = env_fps * 60.0 / best_bpm

    def _lag_peak(mult):
        idx = int(round(beat_lag * mult))
        if 2 <= idx < len(bac) - 2:
            return float(np.max(bac[idx - 2 : idx + 3]))
        return 0.0

    s3 = _lag_peak(3.0) + 0.5 * _lag_peak(6.0)
    s4 = _lag_peak(4.0) + 0.5 * _lag_peak(8.0)
    beats_per_bar = 3 if (s3 > s4 * 1.15) else 4

    # Phase alignment: find the beat phase offset that maximizes onset energy
    period_frames = max(4, int(round(beat_lag)))
    best_phase_f = 0
    best_phase_e = -1.0
    for ph in range(period_frames):
        e = float(np.sum(flux[ph::period_frames]))
        if e > best_phase_e:
            best_phase_e = e
            best_phase_f = ph
    phase_s = best_phase_f / env_fps

    return round(best_bpm, 1), beats_per_bar, phase_s


class WillaTempoRenderer:
    """Tempo- & time-signature-locked 4-sided window choreography for Willa!"""

    STYLE_SCENES = {
        "wild": ("meter_sides", "wild_jungle_eq", "roar_nova", "tempo_pendulum"),
        "roar": ("roar_nova", "meter_sides", "wild_jungle_eq", "tempo_pendulum"),
        "glam": ("so_glam_runway", "meter_sides", "tempo_pendulum", "roar_nova"),
        "blast": ("meter_sides", "so_glam_runway", "roar_nova", "wild_jungle_eq"),
        "traditions": ("traditions_glow", "tempo_pendulum", "meter_sides", "roar_nova"),
    }

    def __init__(self, num_leds, brightness=0.88):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.brightness = brightness
        self.rng = random.Random()
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.reset("wild", [WILLA_PURPLE, JUNGLE_EMERALD, ROAR_GOLD, JUNGLE_TEAL], 134.0, 4, 0.0)

    def reset(self, style, palette, bpm, beats_per_bar, phase_s):
        self.style = style
        self.palette = list(palette)
        self.bpm = max(60.0, float(bpm))
        self.beats_per_bar = int(beats_per_bar)
        self.phase_s = float(phase_s)
        self.beat_s = 60.0 / self.bpm
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.last_grid_beat = -1
        self.roar_waves = []
        self.rockets = []

    def render_interlude(self, strip, elapsed, duration):
        """Willa's purple & emerald jungle shimmer between songs."""
        n = self.num_leds
        g = self.geom
        b = self.brightness
        env = math.sin(math.pi * max(0.0, min(1.0, elapsed / max(0.1, duration))))
        for i in range(n):
            w = 0.5 + 0.5 * math.sin(g.angle[i] * 3.0 - elapsed * 4.0)
            c = lerp(WILLA_PURPLE, JUNGLE_EMERALD, w)
            r, gr, bl = scale(c, (0.25 + 0.55 * w) * env * b)
            strip.set_pixel(i, r, gr, bl)
        strip.show()

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_audio_beat):
        n = self.num_leds
        g = self.geom
        pal = self.palette
        b = self.brightness

        # Exact musical grid coordinates derived from detected BPM + time signature!
        beat_float = max(0.0, (elapsed - self.phase_s) / self.beat_s)
        beat_num = int(math.floor(beat_float))
        beat_frac = beat_float - beat_num                  # 0.0 .. 1.0 within current beat
        bar_num = beat_num // self.beats_per_bar           # 0, 1, 2, ...
        beat_in_bar = beat_num % self.beats_per_bar        # 0..3 (4/4) or 0..2 (3/4)
        bar_frac = (beat_in_bar + beat_frac) / float(self.beats_per_bar)
        beat_env = math.exp(-beat_frac * 4.2)              # crisp per-beat attack
        is_downbeat = (beat_in_bar == 0)

        new_grid_beat = beat_num > self.last_grid_beat
        if new_grid_beat:
            self.last_grid_beat = beat_num
            if is_downbeat or (is_audio_beat and bass > 0.6):
                self.roar_waves.append({"r": 0.0, "col": pal[bar_num % len(pal)]})
                if len(self.roar_waves) > 4:
                    self.roar_waves.pop(0)
            if is_downbeat or beat_in_bar == 2:
                self.rockets.append({
                    "side": (beat_num // 2) % 2,
                    "pos": 0.0,
                    "col": pal[beat_num % len(pal)],
                })
                if len(self.rockets) > 6:
                    self.rockets.pop(0)

        # Change choreography cleanly on exact 4-bar / 8-bar musical boundaries!
        scene_list = self.STYLE_SCENES.get(self.style, self.STYLE_SCENES["wild"])
        scene = scene_list[(bar_num // 8) % len(scene_list)]

        pixels = [OFF] * n
        decay = 0.72

        # ------------------------------------------------------------------
        # 1. METER-LOCKED 4-SIDE STEPPER (Counts 1-2-3-4 clockwise around the window!)
        # ------------------------------------------------------------------
        if scene == "meter_sides":
            decay = 0.74
            for i in range(n):
                s = g.side_of[i]
                col = pal[(s + bar_num) % len(pal)]
                if self.beats_per_bar == 4:
                    active_side = beat_in_bar  # 0=Top, 1=Right, 2=Bottom, 3=Left!
                    is_active = (s == active_side)
                else:
                    # 3/4 waltz mapping: Beat 1=Top+Corners, Beat 2=Left+Right, Beat 3=Bottom
                    is_active = (
                        (beat_in_bar == 0 and s == 0)
                        or (beat_in_bar == 1 and s in (1, 3))
                        or (beat_in_bar == 2 and s == 2)
                    )
                if is_active:
                    c = lerp(col, WHITE, 0.35 * beat_env if is_downbeat else 0.15 * beat_env)
                    lvl = 0.45 + 0.55 * beat_env
                else:
                    c = col
                    lvl = 0.14 + 0.28 * energy
                pixels[i] = scale(c, lvl * b)
            # Downbeat corner sparkle on Beat 1 of every bar
            if is_downbeat and beat_env > 0.25:
                for c_idx in g.corners_cw:
                    for d in range(-4, 5):
                        f = (1.0 - abs(d) / 5.0) * beat_env
                        pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(WHITE, f * b))

        # ------------------------------------------------------------------
        # 2. TEMPO PENDULUM SEARCHLIGHT (1 exact revolution per bar!)
        # ------------------------------------------------------------------
        elif scene == "tempo_pendulum":
            decay = 0.78
            beam_angle = (bar_frac * 2.0 * math.pi) % (2.0 * math.pi)
            c1 = pal[bar_num % len(pal)]
            c2 = pal[(bar_num + 2) % len(pal)]
            for i in range(n):
                diff = abs(g.angle[i] - beam_angle)
                if diff > math.pi:
                    diff = 2.0 * math.pi - diff
                f1 = max(0.0, math.cos(min(math.pi * 0.5, diff * 2.1))) ** 2.0
                opp = abs(math.pi - diff)
                f2 = max(0.0, math.cos(min(math.pi * 0.5, opp * 2.3))) ** 2.2
                bg = scale(MIDNIGHT_JUNGLE, (0.18 + 0.25 * mid) * b)
                px = bg
                if f1 > 0.04:
                    px = add_rgb(px, scale(lerp(c1, WHITE, 0.4 * beat_env if is_downbeat else 0.15 * beat_env), f1 * b))
                if f2 > 0.04:
                    px = add_rgb(px, scale(c2, f2 * (0.6 + 0.4 * bass) * b))
                pixels[i] = px

        # ------------------------------------------------------------------
        # 3. SU-PURR WILD JUNGLE EQ (8th-note tiger stripes + vertical VU sides)
        # ------------------------------------------------------------------
        elif scene == "wild_jungle_eq":
            decay = 0.66
            # Bottom bass floor pulsing with live bass + downbeat flash
            bot_col = pal[bar_num % len(pal)]
            for k, idx in enumerate(g.bottom_l2r):
                stripe = 0.55 + 0.45 * math.sin(k * 0.6 - beat_float * math.pi)
                pixels[idx] = scale(bot_col, min(1.0, (0.25 + 0.75 * bass) * stripe) * b)

            # Left & Right vertical EQ bars with 8th-note scrolling golden tiger stripes
            lvl_l = min(1.0, 0.18 + 0.82 * (0.55 * bass + 0.45 * mid))
            lvl_r = min(1.0, 0.18 + 0.82 * (0.55 * mid + 0.45 * high))
            eighth_step = int(beat_float * 2.0)
            for s_idx, (rail, lvl) in enumerate(((g.left_b2t, lvl_l), (g.right_b2t, lvl_r))):
                rlen = len(rail)
                reach = int(round(lvl * rlen))
                base_c = pal[0] if s_idx == 0 else pal[1]
                for k in range(reach):
                    is_stripe = ((k - eighth_step) % 7) == 0
                    c = ROAR_GOLD if is_stripe else base_c
                    pixels[rail[k]] = scale(c, (0.5 + 0.5 * (k / max(1, rlen))) * b)

            # Top edge: Beat-1 roar flare across the top!
            top_lvl = (0.35 + 0.65 * beat_env) if is_downbeat else (0.18 + 0.35 * high)
            for k, idx in enumerate(g.top_l2r):
                c = lerp(pal[2], WHITE, 0.45 * beat_env if is_downbeat else 0.0)
                pixels[idx] = scale(c, top_lvl * b)

        # ------------------------------------------------------------------
        # 4. SO GLAM RUNWAY (8th-note chasing bulbs + Beats 2 & 4 corner flashes!)
        # ------------------------------------------------------------------
        elif scene == "so_glam_runway":
            decay = 0.70
            eighth = int(beat_float * 2.0)
            is_backbeat = (beat_in_bar in (1, 3)) if self.beats_per_bar == 4 else (beat_in_bar == 2)
            for i in range(n):
                bulb = (i - eighth * 2) % 8
                col = pal[(i // 8 + bar_num) % len(pal)]
                if bulb < 3:
                    lvl = (0.65 + 0.35 * beat_env) * (1.0 - bulb * 0.25)
                    pixels[i] = scale(col, lvl * b)
                else:
                    pixels[i] = scale(col, 0.10 * b)
            # Backbeat (snare on Beats 2 & 4) 4-corner glam camera flashes!
            if is_backbeat and beat_env > 0.20:
                for c_idx in g.corners_cw:
                    for d in range(-7, 8):
                        f = (1.0 - abs(d) / 8.0) ** 1.4 * beat_env
                        pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(WHITE, f * b))
            # High-frequency diamond sparkles
            if high > 0.50:
                for _ in range(int(high * 14)):
                    pixels[self.rng.randrange(n)] = scale(WHITE, min(1.0, high) * b)

        # ------------------------------------------------------------------
        # 5. 4-CORNER ROAR SUPERNOVA (Downbeat corner bursts colliding on Beat 3!)
        # ------------------------------------------------------------------
        elif scene == "roar_nova":
            decay = 0.80
            bg_c = pal[(bar_num + 1) % len(pal)]
            for i in range(n):
                pixels[i] = scale(bg_c, (0.12 + 0.25 * mid) * b)
            # Travel speed locked so corner wave reaches side midpoint (r=1.0) in exactly 2 beats!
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
                            c = lerp(w["col"], WHITE, f * 0.45)
                            pixels[i] = add_rgb(pixels[i], scale(c, f * b))
            self.roar_waves = alive

        # ------------------------------------------------------------------
        # 6. NEW TRADITIONS GLOW (Half-bar breathing gold/lavender + bar rockets!)
        # ------------------------------------------------------------------
        else:
            decay = 0.82
            breathe = 0.55 + 0.45 * math.sin(bar_frac * 2.0 * math.pi)
            for i in range(n):
                h_norm = (g.y[i] + 1.0) * 0.5
                c = lerp(WARM_GOLD, WILLA_LAVENDER, h_norm)
                pixels[i] = scale(c, (0.25 + 0.55 * breathe * (0.4 + 0.6 * energy)) * b)
            alive = []
            rocket_speed = 1.0 / max(0.25, 2.0 * self.beat_s)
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
                elif rk["pos"] < 1.5:
                    alive.append(rk)
                    fade = max(0.0, 1.0 - (rk["pos"] - 1.0) / 0.5)
                    for k, idx in enumerate(g.top_l2r):
                        if (k + bar_num) % 3 == 0:
                            pixels[idx] = add_rgb(
                                pixels[idx],
                                scale(lerp(rk["col"], WHITE, fade * 0.5), fade * b),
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


def play_willa_track(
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
    style, label, _rank, palette = _classify_willa_track(path)
    title = os.path.splitext(os.path.basename(path))[0]
    print(f"\n[{track_num}/{total_tracks}] {label}", flush=True)
    print(f"  Track: {title}", flush=True)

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
        f"  Detected: {bpm:.1f} BPM | {beats_per_bar}/4 time | phase {phase_s:.2f}s | {total_s:.1f}s",
        flush=True,
    )
    renderer.reset(style, palette, bpm, beats_per_bar, phase_s)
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
        description="SuperKitties Willa (Su-Purr Wild!) Tempo- & Meter-Synced 4-Sided Window Spectacular!"
    )
    parser.add_argument("--mp3-dir", default=None, help="Directory with Willa MP3s (auto-checks ./mp3 and ~/Music)")
    parser.add_argument("--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})")
    parser.add_argument("--audio-pin", type=int, default=AUDIO_PIN, help=f"PDM audio GPIO pin (default: {AUDIO_PIN})")
    parser.add_argument("--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs (default: {NUM_LEDS})")
    parser.add_argument("--volume", type=float, default=100.0, help="Audio volume 1..100 (default: 100)")
    parser.add_argument("--brightness", type=int, default=88, help="LED brightness 10..100 (default: 88)")
    parser.add_argument("--song", type=int, default=None, help="Play just one Willa track (1-based index)")
    parser.add_argument("--include-compilation", action="store_true", help="Include the 14-min compilation MP3")
    parser.add_argument("--shuffle", action="store_true", help="Shuffle Willa tracks")
    parser.add_argument("--loop", action="store_true", help="Loop the Willa spectacular until Ctrl+C")
    parser.add_argument("--no-audio", action="store_true", help="Silent light-show mode")
    parser.add_argument("--analyze-only", action="store_true", help="Detect & print BPM/time signature for each song and exit")
    args = parser.parse_args()

    tracks = discover_willa_tracks(
        args.mp3_dir,
        include_compilation=args.include_compilation,
        shuffle=args.shuffle,
    )
    if not tracks:
        raise SystemExit("No Willa MP3 files found in ./mp3 or ~/Music.")

    if args.song is not None:
        if not (1 <= args.song <= len(tracks)):
            parser.error(f"--song must be between 1 and {len(tracks)}")
        tracks = [tracks[args.song - 1]]

    if args.analyze_only:
        print("Detected Willa Track Tempos & Time Signatures:")
        for idx, p in enumerate(tracks, 1):
            pcm = decode_audio_ffmpeg(p)
            bpm, bpb, ph = detect_tempo_and_meter(pcm)
            dur = len(pcm) / (2.0 * SAMPLE_RATE)
            _, label, _, _ = _classify_willa_track(p)
            print(f"  {idx}. {label:<32} | {bpm:5.1f} BPM | {bpb}/4 | phase {ph:.2f}s | {dur:5.1f}s")
        return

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
    renderer = WillaTempoRenderer(args.num_leds, brightness=args.brightness / 100.0)

    print("=" * 70)
    print("  SUPERKITTIES: WILLA (SU-PURR WILD!) 4-SIDED WINDOW SPECTACULAR!")
    print("=" * 70)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:  {audio_backend} (GPIO{args.audio_pin}) @ volume {args.volume:.0f}/100")
    print(f"  Tracks: {len(tracks)} Willa songs from {os.path.dirname(tracks[0])}")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 70, flush=True)

    try:
        while not stop_flag["stop"]:
            for idx, path in enumerate(tracks, 1):
                if stop_flag["stop"]:
                    break
                play_willa_track(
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
                        if el >= 1.5:
                            break
                        renderer.render_interlude(strip, el, 1.5)
                        time.sleep(0.02)
            if not args.loop:
                break
        print("\nWilla Su-Purr Wild Spectacular complete — ROAR!", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nWilla Spectacular stopped.", flush=True)
    finally:
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
