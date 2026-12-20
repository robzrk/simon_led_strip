#!/usr/bin/env python3
"""CHRISTMAS POP SPECTACULAR VOL. 2 — 4-Sided Window Beat-Synced Light & Music Show!

Automatically discovers the Vol. 2 Christmas Pop MP3s in ./mp3 and ~/Music
(Paul McCartney, Andy Williams, Burl Ives, Sia, Band Aid, John Lennon,
Gwen Stefani, Justin Bieber), runs a fast vectorized FFT tempo/meter/downbeat
analyzer (with parabolic BPM refinement, true 3/4 & 4/4 bar-level downbeat
detection, and gentle live PLL beat-locking so 1960s/70s live recordings never
drift off the beat!), and drives 8 bespoke beat- & bar-locked 4-sided window
animations at 45 FPS with smooth scene crossfades and zero dark gaps between
songs (next track decodes in the background while the fairy-light interlude
plays!):

  1. waltz_carousel       : True 3/4 waltz choreography (Beat 1 corners+Top,
                            Beat 2 Left+Right sweep, Beat 3 Bottom lift)
  2. synth_bell_bouncy    : 8th-note bouncy synth blocks smoothly reversing
                            every 4 bars (made for Wonderful Christmastime!)
  3. holly_jolly_garland  : Emerald pine garland with ruby holly berries & gold
                            ornaments synced to 3/4 or 4/4 bar beats
  4. snowman_blizzard     : Tempo-drifting snowflakes falling down Left & Right
                            onto a bass-pulsing snowdrift + backbeat icicles
  5. cathedral_chimes     : Downbeat golden chime waves ringing from Top-Center
                            down both sides to bloom at Bottom-Center on Beat 3
  6. sleigh_bell_eq       : Golden bottom hearth + twin red/green vertical VU
                            columns + floating snow peak-hold caps + full Top
  7. meter_christmas_sides: Counts 1-2-3-4 clockwise around the 4 window sides
  8. grand_choir_finale   : Beat-locked festive rockets up Left & Right + corner
                            expanding Top fireworks bursts!

Examples:
  python3 christmas_pop_spectacular_2.py            # play all Vol. 2 tracks
  python3 christmas_pop_spectacular_2.py --song 1   # play just track 1
  python3 christmas_pop_spectacular_2.py --loop     # loop forever until Ctrl+C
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
    add_rgb,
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

# Per-backend audio pipeline startup latency compensation (seconds)
AUDIO_LATENCY_S = {
    "pio": 0.025,
    "gpio-pdm": 0.030,
    "pw-play": 0.110,
    "aplay": 0.090,
    "none": 0.0,
}

VOL2_KEYWORDS = (
    "mccartney",
    "wonderful christmastime",
    "andy williams",
    "most wonderful time",
    "burl ives",
    "holly jolly",
    "sia - snowman",
    "sia – snowman",
    "band aid",
    "do they know",
    "happy xmas",
    "war is over",
    "john & yoko",
    "john lennon",
    "gwen stefani",
    "feel like christmas",
    "mistletoe",
    "justin bieber",
)

# WS2812B-tuned festive colors
OFF = (0, 0, 0)
RED = (255, 0, 0)
CRIMSON = (230, 0, 32)
PINE = (10, 155, 32)
EMERALD = (0, 215, 58)
GOLD = (255, 138, 0)
WARM_WHITE = (255, 158, 62)
CANDLE = (255, 108, 20)
SNOW = (222, 234, 255)
ICE = (35, 165, 255)
FROST = (165, 220, 255)
MIDNIGHT = (8, 18, 82)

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


def _classify_vol2_track(path):
    """Return (arc_id, sort_rank, scene_sequence, meter_hint_or_None)."""
    name = os.path.basename(path).lower()
    if "mccartney" in name or "wonderful christmastime" in name:
        return (
            "synth_party",
            10,
            ("synth_bell_bouncy", "meter_christmas_sides", "sleigh_bell_eq", "grand_choir_finale"),
            4,
        )
    if "andy williams" in name or "most wonderful time" in name:
        return (
            "grand_waltz",
            20,
            ("waltz_carousel", "holly_jolly_garland", "cathedral_chimes", "grand_choir_finale"),
            3,
        )
    if "burl ives" in name or "holly jolly" in name:
        return (
            "holly_jolly",
            30,
            ("holly_jolly_garland", "meter_christmas_sides", "sleigh_bell_eq", "grand_choir_finale"),
            4,
        )
    if "snowman" in name and "frosty" not in name and "frozen" not in name:
        return (
            "frosty_pop",
            40,
            ("snowman_blizzard", "meter_christmas_sides", "sleigh_bell_eq", "cathedral_chimes"),
            4,
        )
    if "gwen stefani" in name or "feel like christmas" in name:
        return (
            "modern_party",
            50,
            ("meter_christmas_sides", "synth_bell_bouncy", "sleigh_bell_eq", "grand_choir_finale"),
            4,
        )
    if "mistletoe" in name or "justin bieber" in name:
        return (
            "cozy_groove",
            60,
            ("holly_jolly_garland", "snowman_blizzard", "sleigh_bell_eq", "cathedral_chimes"),
            4,
        )
    if "band aid" in name or "do they know" in name:
        return (
            "stadium_anthem",
            70,
            ("cathedral_chimes", "meter_christmas_sides", "sleigh_bell_eq", "grand_choir_finale"),
            4,
        )
    if "happy xmas" in name or "war is over" in name or "lennon" in name or "john & yoko" in name:
        return (
            "choir_waltz_finale",
            80,
            ("waltz_carousel", "cathedral_chimes", "holly_jolly_garland", "grand_choir_finale"),
            3,
        )
    return (
        "holiday_pop",
        55,
        ("holly_jolly_garland", "meter_christmas_sides", "sleigh_bell_eq", "grand_choir_finale"),
        None,
    )


def discover_vol2_tracks(mp3_dir=None, shuffle=False):
    """Merge and deduplicate Vol. 2 tracks across ./mp3 and ~/Music (or explicit --mp3-dir)."""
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
                if "frosty" in bn or "frozen" in bn:
                    continue
                if any(kw in bn for kw in VOL2_KEYWORDS):
                    seen.add(real)
                    tracks.append(p)
    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: (_classify_vol2_track(p)[1], os.path.basename(p).lower()))
    return tracks


# ---------------------------------------------------------------------------
# Fast Vectorized DSP: FFT Autocorrelation + Parabolic BPM + Bar Downbeat
# ---------------------------------------------------------------------------


def _fft_autocorr(x):
    """O(N log N) normalized autocorrelation via FFT (100x faster than np.correlate)."""
    n = len(x)
    if n < 2:
        return np.ones(1, dtype=np.float32)
    xc = x - float(np.mean(x))
    n_fft = 1 << (2 * n - 1).bit_length()
    spec = np.fft.rfft(xc, n=n_fft)
    ac = np.fft.irfft(spec * np.conj(spec), n=n_fft)[:n]
    if ac[0] > 1e-9:
        ac = ac / ac[0]
    return ac.astype(np.float32)


def analyze_track_fast(pcm_bytes, meter_hint=None, fps=FPS):
    """Vectorized 45 FPS band FFT + FFT-autocorrelation BPM, meter, and bar-level downbeat."""
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
    total_s = len(samples) / float(SAMPLE_RATE)
    n_fft = 1024
    win = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / SAMPLE_RATE)

    # --- 1. Vectorized 45 FPS playback band features ---
    hop = max(1, int(round(SAMPLE_RATE / float(fps))))
    num_frames = max(1, len(samples) // hop)
    padded = np.pad(samples, (0, n_fft), mode="constant")
    # Build strided 2D view (num_frames, n_fft) in zero-copy memory
    stride = padded.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        padded, shape=(num_frames, n_fft), strides=(hop * stride, stride)
    )
    # Process in chunks of 2048 frames to keep Pi Zero 2 W RAM usage tiny (<15 MB)
    bass_m = (freqs >= 35.0) & (freqs < 230.0)
    mid_m = (freqs >= 230.0) & (freqs < 1800.0)
    high_m = (freqs >= 1800.0) & (freqs < 8500.0)
    full_m = (freqs >= 40.0) & (freqs < 6000.0)

    bass = np.zeros(num_frames, dtype=np.float32)
    mid = np.zeros(num_frames, dtype=np.float32)
    high = np.zeros(num_frames, dtype=np.float32)
    rms = np.zeros(num_frames, dtype=np.float32)
    flux = np.zeros(num_frames, dtype=np.float32)
    bass_flux = np.zeros(num_frames, dtype=np.float32)

    prev_log_spec = None
    chunk_sz = 1024
    for s0 in range(0, num_frames, chunk_sz):
        s1 = min(num_frames, s0 + chunk_sz)
        blk = frames[s0:s1]
        rms[s0:s1] = np.sqrt(np.mean(blk[:, :hop] ** 2, axis=1))
        spec = np.abs(np.fft.rfft(blk * win, axis=1))
        bass[s0:s1] = np.mean(spec[:, bass_m], axis=1)
        mid[s0:s1] = np.mean(spec[:, mid_m], axis=1)
        high[s0:s1] = np.mean(spec[:, high_m], axis=1)

        log_spec = np.log1p(10.0 * spec)
        if prev_log_spec is None:
            shifted = np.vstack([log_spec[0:1], log_spec[:-1]])
        else:
            shifted = np.vstack([prev_log_spec, log_spec[:-1]])
        prev_log_spec = log_spec[-1:]
        diff = np.maximum(0.0, log_spec - shifted)
        flux[s0:s1] = np.mean(diff[:, full_m], axis=1)
        bass_flux[s0:s1] = np.mean(diff[:, bass_m], axis=1)

    def _norm01(arr):
        p95 = float(np.percentile(arr, 95)) if len(arr) else 1.0
        if p95 < 1e-6:
            return np.zeros_like(arr)
        return np.clip(arr / p95, 0.0, 1.0)

    bass = _norm01(bass)
    mid = _norm01(mid)
    high = _norm01(high)
    energy = _norm01(rms)

    # Live beat onset detection
    win_f = max(3, int(round(0.45 * fps)))
    kernel = np.ones(win_f, dtype=np.float32) / float(win_f)
    onset_sig = 0.65 * bass + 0.35 * energy
    local_avg = np.convolve(onset_sig, kernel, mode="same")
    beats = np.zeros(num_frames, dtype=np.bool_)
    cooldown = max(4, int(round(0.22 * fps)))
    last_b = -cooldown
    for f in range(1, num_frames):
        if (
            f - last_b >= cooldown
            and onset_sig[f] > 0.30
            and onset_sig[f] > local_avg[f] * 1.25
            and onset_sig[f] >= onset_sig[f - 1]
        ):
            beats[f] = True
            last_b = f

    # --- 2. Accurate Tempo (parabolic peak interpolation) & 3/4 vs 4/4 Meter ---
    # Skip leading silence (< 10% energy) before analyzing tempo/phase
    active_idx = np.where(energy > 0.12)[0]
    start_f = int(active_idx[0]) if len(active_idx) else 0
    end_f = min(num_frames, start_f + int(90 * fps))
    seg_flux = flux[start_f:end_f]
    seg_bflux = bass_flux[start_f:end_f]

    ac = _fft_autocorr(seg_flux)
    bac = _fft_autocorr(seg_bflux)

    min_lag = max(4, int(math.floor(fps * 60.0 / 175.0)))
    max_lag = min(len(ac) - 2, int(math.ceil(fps * 60.0 / 78.0)))

    best_lag = fps * 60.0 / 120.0
    best_score = -1.0
    for lag in range(min_lag, max_lag + 1):
        base_ac = float(ac[lag])
        if base_ac > 0.0:
            l2 = lag * 2
            l3 = lag * 3
            l4 = lag * 4
            l6 = lag * 6
            s4_h = (max(0.0, float(ac[l2])) if l2 < len(ac) else 0.0) * 0.60 + (max(0.0, float(ac[l4])) if l4 < len(ac) else 0.0) * 0.35
            s3_h = (max(0.0, float(ac[l3])) if l3 < len(ac) else 0.0) * 0.60 + (max(0.0, float(ac[l6])) if l6 < len(ac) else 0.0) * 0.35
            score = base_ac + base_ac * max(s4_h, s3_h)
        else:
            score = base_ac
        bpm_cand = fps * 60.0 / float(lag)
        if 92.0 <= bpm_cand <= 158.0:
            score *= 1.10
        if score > best_score:
            best_score = score
            best_lag = float(lag)

    # Parabolic interpolation around best_lag for sub-0.1 BPM precision!
    li = int(round(best_lag))
    if 1 <= li < len(ac) - 1:
        y0, y1, y2 = float(ac[li - 1]), float(ac[li]), float(ac[li + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-9:
            delta = max(-0.5, min(0.5, 0.5 * (y0 - y2) / denom))
            best_lag = float(li) + delta
    bpm = round(fps * 60.0 / best_lag, 2)

    if meter_hint is not None:
        beats_per_bar = int(meter_hint)
    else:
        def _lag_pk(mult):
            idx = int(round(best_lag * mult))
            if 2 <= idx < len(bac) - 2:
                return float(np.max(bac[idx - 2 : idx + 3]))
            return 0.0
        s3 = _lag_pk(3.0) + 0.5 * _lag_pk(6.0)
        s4 = _lag_pk(4.0) + 0.5 * _lag_pk(8.0)
        beats_per_bar = 3 if (s3 > s4 * 1.12) else 4

    # --- 3. Fractional-index bar-level downbeat comb filter (finds true Beat 1!) ---
    bar_lag = best_lag * beats_per_bar
    n_seg = len(seg_flux)
    n_beats_seg = max(1, int(n_seg / best_lag))
    n_bars_seg = max(1, int(n_seg / bar_lag))
    beat_offsets = np.arange(n_beats_seg, dtype=np.float32) * best_lag
    bar_offsets = np.arange(n_bars_seg, dtype=np.float32) * bar_lag

    # First lock fractional beat phase (0 .. best_lag)
    best_bph = 0.0
    best_be = -1.0
    steps = max(8, int(round(best_lag * 2)))
    for k in range(steps):
        ph = (k / float(steps)) * best_lag
        idxs = np.round(ph + beat_offsets).astype(np.int32)
        idxs = idxs[idxs < n_seg]
        e = float(np.sum(seg_flux[idxs]))
        if e > best_be:
            best_be = e
            best_bph = ph

    # Then pick which beat within the bar (0..beats_per_bar-1) has strongest bass downbeat!
    best_bar_shift = 0
    best_down_e = -1.0
    for b_idx in range(beats_per_bar):
        ph = best_bph + b_idx * best_lag
        idxs = np.round(ph + bar_offsets).astype(np.int32)
        idxs = idxs[idxs < n_seg]
        e = float(np.sum(seg_bflux[idxs]) + 0.35 * np.sum(seg_flux[idxs]))
        if e > best_down_e:
            best_down_e = e
            best_bar_shift = b_idx

    phase_s = (start_f + best_bph + best_bar_shift * best_lag) / float(fps)

    return {
        "bass": bass,
        "mid": mid,
        "high": high,
        "energy": energy,
        "beats": beats,
        "fps": fps,
        "total_s": total_s,
        "bpm": bpm,
        "beats_per_bar": beats_per_bar,
        "phase_s": phase_s,
    }


def _start_audio_process_safe(audio_backend, audio_pin, pdm_gain):
    """Spawn audio subprocess in its own process group so Ctrl+C kills it cleanly."""
    if audio_backend == "none":
        return None
    if audio_backend == "pio":
        return subprocess.Popen(
            [PDM_BIN, str(audio_pin), str(SAMPLE_RATE), f"{pdm_gain:.4f}"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )
    if audio_backend == "gpio-pdm":
        return subprocess.Popen(
            [GPIO_PDM_BIN, str(audio_pin), str(SAMPLE_RATE), f"{pdm_gain:.4f}"],
            stdin=subprocess.PIPE,
            start_new_session=True,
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
        return subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, start_new_session=True
        )
    if audio_backend == "aplay":
        return subprocess.Popen(
            ["aplay", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    return None


def _stop_audio_process(proc, immediate=False):
    if proc is None:
        return
    if immediate and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.terminate()
    try:
        proc.wait(timeout=0.5 if immediate else 2.0)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass


# ---------------------------------------------------------------------------
# 8-Scene Beat- & Meter-Synced 4-Sided Window Choreography Engine
# ---------------------------------------------------------------------------


class ChristmasPopVol2Renderer:
    """8-scene beat- & meter-synced 4-sided window choreography with smooth transitions."""

    def __init__(self, num_leds, brightness=0.88):
        self.num_leds = max(4, int(num_leds))
        self.geom = get_window_geometry(self.num_leds)
        self.brightness = max(0.01, min(1.0, float(brightness)))
        self.rng = random.Random(2026)
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.num_leds)]
        self.rates = [self.rng.uniform(0.7, 1.5) for _ in range(self.num_leds)]
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.reset(("holly_jolly_garland", "meter_christmas_sides"), 120.0, 4, 0.0)

    def reset(self, scene_seq, bpm, beats_per_bar, phase_s):
        self.scene_seq = tuple(scene_seq)
        self.bpm = max(60.0, float(bpm))
        self.beats_per_bar = int(beats_per_bar)
        self.phase_s = float(phase_s)
        self.beat_s = 60.0 / self.bpm
        self.pll_offset_s = 0.0  # Gentle phase-locked-loop nudge for live recordings
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.last_grid_beat = -1
        self.last_eighth = -1
        self.synth_offset = 0
        self.active_scene = self.scene_seq[0]
        self.prev_scene_pixels = [OFF] * self.num_leds
        self.scene_blend = 1.0  # 0..1 smooth 1-beat transition crossfade
        self.chimes = []
        self.rockets = []
        self.peak_l = 0.0
        self.peak_r = 0.0
        vlen = max(1, len(self.geom.left_t2b))
        self.flakes = [
            [i % 2, self.rng.uniform(0.0, vlen), self.rng.uniform(12.0, 22.0)]
            for i in range(14)
        ]

    def render_interlude(self, strip, elapsed, duration):
        """Warm golden fairy-light interlude (loops smoothly while next track decodes)."""
        n = self.num_leds
        b = self.brightness
        # Gentle breathing envelope (never drops to dead black while waiting for decode!)
        fade_in = min(1.0, elapsed / 0.35)
        breathe = 0.72 + 0.28 * math.sin(elapsed * 2.2)
        for i in range(n):
            tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 4.2 * self.rates[i] + self.phases[i]))
            c = lerp(CANDLE, WARM_WHITE, tw)
            r, gr, bl = scale(c, tw * fade_in * breathe * 0.62 * b)
            strip.set_pixel(i, r, gr, bl)
        strip.show()

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_audio_beat):
        n = self.num_leds
        g = self.geom
        b = self.brightness

        # Clamp band inputs to [0, 1]
        bass = max(0.0, min(1.0, bass))
        mid = max(0.0, min(1.0, mid))
        high = max(0.0, min(1.0, high))
        energy = max(0.0, min(1.0, energy))

        # Musical beat/bar grid with gentle PLL lock to live audio beat onsets
        raw_beat_f = (elapsed - self.phase_s + self.pll_offset_s) / self.beat_s
        if is_audio_beat and raw_beat_f >= 0.0:
            nearest = round(raw_beat_f)
            err_beats = nearest - raw_beat_f
            # Gently nudge grid toward real beat if within +/- 20% of a beat
            if abs(err_beats) < 0.20:
                self.pll_offset_s += err_beats * self.beat_s * 0.18
                raw_beat_f = (elapsed - self.phase_s + self.pll_offset_s) / self.beat_s

        beat_float = max(0.0, raw_beat_f)
        beat_num = int(math.floor(beat_float))
        beat_frac = beat_float - beat_num
        bar_num = beat_num // self.beats_per_bar
        beat_in_bar = beat_num % self.beats_per_bar
        bar_frac = (beat_in_bar + beat_frac) / float(self.beats_per_bar)
        beat_env = math.exp(-beat_frac * 4.4)
        is_downbeat = (beat_in_bar == 0)

        # Determine active scene on exact 8-bar boundaries + smooth 1-beat crossfade
        scene = self.scene_seq[(bar_num // 8) % len(self.scene_seq)]
        if scene != self.active_scene:
            self.prev_scene_pixels = [(int(t[0]), int(t[1]), int(t[2])) for t in self.trail]
            self.active_scene = scene
            self.scene_blend = 0.0
            # Clear scene-local particle lists so stale particles never pile up!
            self.chimes.clear()
            self.rockets.clear()

        if self.scene_blend < 1.0:
            self.scene_blend = min(1.0, self.scene_blend + dt / max(0.25, self.beat_s))

        # Incremental 8th-note offset for synth_bell_bouncy (no 4-bar teleport!)
        eighth = int(beat_float * 2.0)
        if eighth > self.last_eighth:
            self.last_eighth = eighth
            direction = 1 if ((bar_num // 4) % 2 == 0) else -1
            self.synth_offset = (self.synth_offset + 3 * direction) % n

        # Gate particle spawning strictly on the active scene!
        if beat_num > self.last_grid_beat:
            self.last_grid_beat = beat_num
            if scene == "cathedral_chimes" and is_downbeat:
                self.chimes.append({"pos": 0.0, "col": GOLD if bar_num % 2 == 0 else WARM_WHITE})
                if len(self.chimes) > 4:
                    self.chimes.pop(0)
            if scene == "grand_choir_finale":
                fire_rocket = (
                    is_downbeat
                    or (self.beats_per_bar == 4 and beat_in_bar == 2)
                    or (is_audio_beat and bass > 0.55)
                )
                if fire_rocket:
                    self.rockets.append({
                        "side": beat_num % 2,
                        "pos": 0.0,
                        "col": FINALE_PALETTE[beat_num % len(FINALE_PALETTE)],
                    })
                    if len(self.rockets) > 6:
                        self.rockets.pop(0)

        pixels = [OFF] * n
        decay = 0.75

        # ------------------------------------------------------------------
        # 1. WALTZ CAROUSEL (Smooth 3/4 & 4/4 carousel!)
        # ------------------------------------------------------------------
        if scene == "waltz_carousel":
            decay = 0.80
            rot_angle = (bar_frac * 2.0 * math.pi) % (2.0 * math.pi)
            # Smooth RED <-> EMERALD blend across bars (no hard bar-line color snap)
            color_mix = 0.5 + 0.5 * math.sin((bar_num + bar_frac) * math.pi * 0.5)
            bar_base = lerp(RED, EMERALD, color_mix)
            for i in range(n):
                s = g.side_of[i]
                diff = abs(g.angle[i] - rot_angle)
                if diff > math.pi:
                    diff = 2.0 * math.pi - diff
                carousel = max(0.0, math.cos(min(math.pi * 0.5, diff * 1.8))) ** 1.8
                base_col = lerp(bar_base, GOLD, carousel)
                if beat_in_bar == 0 and s == 0:
                    lvl = 0.45 + 0.55 * beat_env
                    c = lerp(GOLD, SNOW, 0.45 * beat_env)
                elif beat_in_bar == 1 and s in (1, 3):
                    lvl = 0.35 + 0.55 * beat_env
                    c = lerp(base_col, WARM_WHITE, 0.25 * beat_env)
                elif beat_in_bar == 2 and s == 2:
                    lvl = 0.35 + 0.55 * beat_env
                    c = lerp(CANDLE, GOLD, 0.5 * beat_env)
                elif beat_in_bar == 3 and s in (1, 3):
                    lvl = 0.35 + 0.50 * beat_env
                    c = lerp(base_col, GOLD, 0.35 * beat_env)
                else:
                    lvl = 0.16 + 0.42 * carousel * (0.5 + 0.5 * energy)
                    c = base_col
                pixels[i] = scale(c, lvl * b)
            if is_downbeat and beat_env > 0.2:
                for c_idx in g.corners_cw:
                    for d in range(-5, 6):
                        f = (1.0 - abs(d) / 6.0) * beat_env
                        pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(SNOW, f * b))

        # ------------------------------------------------------------------
        # 2. SYNTH BELL BOUNCY (Seamless incremental 8th-note blocks!)
        # ------------------------------------------------------------------
        elif scene == "synth_bell_bouncy":
            decay = 0.68
            # Divide full perimeter into 24 seamless equal-angle segments (zero seam at LED 276<->0!)
            seg_count = 24
            phase_segs = (self.synth_offset / float(n)) * seg_count
            for i in range(n):
                pos_seg = ((i / float(n)) * seg_count - phase_segs) % seg_count
                seg_idx = int(pos_seg)
                seg_frac = pos_seg - seg_idx
                col = CLASSIC_4[(seg_idx + bar_num) % len(CLASSIC_4)]
                if seg_frac < 0.45:
                    lvl = (0.55 + 0.45 * beat_env) * (1.0 - seg_frac * 0.65)
                    pixels[i] = scale(lerp(col, SNOW, 0.25 * beat_env if is_downbeat else 0.0), lvl * b)
                else:
                    pixels[i] = scale(col, 0.10 * b)
            if high > 0.50:
                for _ in range(int(high * 12)):
                    pixels[self.rng.randrange(n)] = scale(SNOW, high * b)

        # ------------------------------------------------------------------
        # 3. HOLLY JOLLY GARLAND (3/4 & 4/4 meter-aware + seamless wrap!)
        # ------------------------------------------------------------------
        elif scene == "holly_jolly_garland":
            decay = 0.78
            primary_beat = (beat_in_bar == 0) if self.beats_per_bar == 3 else (beat_in_bar in (0, 2))
            ornaments = 28  # Even count distributed seamlessly around 2*pi
            for i in range(n):
                theta = (2.0 * math.pi * i) / float(n)
                sway = 0.5 + 0.5 * math.sin(elapsed * 2.0 + theta * 5.0)
                pixels[i] = scale(lerp(PINE, EMERALD, sway * 0.45), (0.30 + 0.25 * energy) * b)
            for k in range(ornaments):
                idx = int(round((k / float(ornaments)) * n)) % n
                if k % 2 == 0:
                    lvl = (0.40 + 0.60 * beat_env) if primary_beat else 0.28
                    pixels[idx] = scale(lerp(RED, SNOW, 0.25 * beat_env if primary_beat else 0.0), lvl * b)
                else:
                    lvl = (0.40 + 0.60 * beat_env) if (not primary_beat) else 0.28
                    pixels[idx] = scale(lerp(GOLD, SNOW, 0.30 * beat_env if not primary_beat else 0.0), lvl * b)

        # ------------------------------------------------------------------
        # 4. SNOWMAN BLIZZARD (Smooth fade-in/out snowflakes + backbeat icicles!)
        # ------------------------------------------------------------------
        elif scene == "snowman_blizzard":
            decay = 0.78
            is_backbeat = (beat_in_bar in (1, 3)) if self.beats_per_bar == 4 else (beat_in_bar == 2)
            for idx in g.bottom_l2r:
                pixels[idx] = scale(lerp(ICE, SNOW, 0.55 + 0.35 * bass), (0.35 + 0.60 * bass) * b)
            for k, idx in enumerate(g.top_l2r):
                shimmer = 0.5 + 0.5 * math.sin(elapsed * 3.0 + k * 0.5)
                lvl = (0.45 + 0.55 * beat_env) if is_backbeat else (0.28 + 0.25 * shimmer)
                pixels[idx] = scale(lerp(ICE, SNOW, lvl), lvl * b)
            for idx in g.left_t2b + g.right_t2b:
                pixels[idx] = scale(MIDNIGHT, 0.26 * b)
            speed_mult = 0.65 + 0.85 * energy
            for fl in self.flakes:
                rail = g.left_t2b if fl[0] == 0 else g.right_t2b
                rlen = len(rail)
                if rlen == 0:
                    continue
                fl[1] = (fl[1] + fl[2] * speed_mult * dt) % (rlen + 4.0)
                pos = fl[1] - 2.0
                edge = min(1.0, max(0.0, pos / 4.0)) * min(1.0, max(0.0, (rlen - 1 - pos) / 4.0))
                if edge <= 0.0:
                    continue
                p0 = int(math.floor(pos))
                for d in (-2, -1, 0, 1, 2):
                    if 0 <= p0 + d < rlen:
                        dist = abs((p0 + d) - pos)
                        if dist < 2.0:
                            w = (math.cos((dist / 2.0) * (math.pi * 0.5)) ** 2.0) * edge
                            pixels[rail[p0 + d]] = add_rgb(pixels[rail[p0 + d]], scale(FROST, w * b))

        # ------------------------------------------------------------------
        # 5. CATHEDRAL CHIMES (Deduplicated Top-Center -> Bottom-Center bloom!)
        # ------------------------------------------------------------------
        elif scene == "cathedral_chimes":
            decay = 0.84
            top_c = g.top_center
            bot_c = g.bottom_center
            star_lvl = min(1.0, 0.25 + 0.75 * mid + 0.30 * beat_env)
            for i in range(n):
                pixels[i] = scale(MIDNIGHT, 0.24 * b)
                d_top = min(abs(i - top_c), n - abs(i - top_c))
                if d_top < 22:
                    halo = (1.0 - d_top / 22.0) ** 2.0 * star_lvl
                    pixels[i] = add_rgb(pixels[i], scale(WARM_WHITE, halo * 0.85 * b))
            half = max(1, n // 2)
            chime_speed = 1.0 / max(0.25, 2.0 * self.beat_s)
            alive = []
            for ch in self.chimes:
                ch["pos"] += dt * chime_speed
                if ch["pos"] <= 1.05:
                    alive.append(ch)
                    clamped_pos = min(1.0, ch["pos"])
                    fade = max(0.0, 1.0 - ch["pos"] / 1.08)
                    dist_leds = int(clamped_pos * half)
                    written = set()
                    for d in range(-6, 7):
                        off = dist_leds + d
                        if 0 <= off <= half:
                            f = (1.0 - abs(d) / 7.0) ** 1.4 * fade
                            c = lerp(ch["col"], SNOW, f * 0.45)
                            for sign in (-1, 1):
                                idx = (top_c + sign * off) % n
                                if idx not in written:
                                    written.add(idx)
                                    pixels[idx] = add_rgb(pixels[idx], scale(c, f * b))
                    # Soft golden bloom at Bottom-Center when the twin waves meet!
                    if ch["pos"] >= 0.88:
                        bloom = max(0.0, 1.0 - abs(ch["pos"] - 0.96) / 0.12)
                        for d in range(-8, 9):
                            f = (1.0 - abs(d) / 9.0) * bloom
                            pixels[(bot_c + d) % n] = add_rgb(pixels[(bot_c + d) % n], scale(SNOW, f * 0.8 * b))
            self.chimes = alive

        # ------------------------------------------------------------------
        # 6. SLEIGH-BELL WINDOW EQ (Ambient top glow + full center pixel!)
        # ------------------------------------------------------------------
        elif scene == "sleigh_bell_eq":
            decay = 0.64
            lvl_l = min(1.0, 0.15 + 0.85 * (0.55 * bass + 0.45 * mid))
            lvl_r = min(1.0, 0.15 + 0.85 * (0.55 * mid + 0.45 * high))
            self.peak_l = max(lvl_l, self.peak_l - dt * 0.55)
            self.peak_r = max(lvl_r, self.peak_r - dt * 0.55)
            for idx in g.bottom_l2r:
                pixels[idx] = scale(GOLD, min(1.0, 0.25 + 0.75 * bass) * b)
            # Subtle warm golden top shimmer even at lower energy
            for k, idx in enumerate(g.top_l2r):
                tw = 0.15 + 0.18 * (0.5 + 0.5 * math.sin(elapsed * 3.0 + k * 0.4))
                pixels[idx] = scale(WARM_WHITE, tw * b)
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
            if energy > 0.55:
                top_half = (len(g.top) + 1) // 2  # Includes exact center pixel g.top[29]!
                top_reach = int(round(((energy - 0.55) / 0.45) * top_half))
                top_c = GOLD if (bar_num % 2 == 0) else SNOW
                for k in range(min(top_reach, top_half)):
                    pixels[g.top[k]] = scale(top_c, b)
                    pixels[g.top[len(g.top) - 1 - k]] = scale(top_c, b)

        # ------------------------------------------------------------------
        # 7. METER-LOCKED 4-SIDE CHRISTMAS CHASE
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
        # 8. GRAND CHOIR FINALE FIREWORKS (Corner-originating Top bursts!)
        # ------------------------------------------------------------------
        else:
            decay = 0.80
            for k, idx in enumerate(g.bottom_l2r):
                c = RED if ((k // 5 + beat_num) % 2 == 0) else EMERALD
                pixels[idx] = scale(c, (0.25 + 0.70 * bass) * b)
            rocket_speed = 1.0 / max(0.22, 1.8 * self.beat_s)
            top_len = len(g.top_l2r)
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
                elif rk["pos"] < 1.65 and top_len > 0:
                    alive.append(rk)
                    burst_t = (rk["pos"] - 1.0) / 0.65
                    fade = max(0.0, 1.0 - burst_t)
                    # Expand outward along Top from the corner where the rocket arrived!
                    origin = 0 if rk["side"] == 0 else (top_len - 1)
                    span = int(burst_t * top_len * 0.75)
                    for k in range(0, span + 1, 2):
                        p = origin + k if rk["side"] == 0 else origin - k
                        if 0 <= p < top_len:
                            f = fade * (0.4 + 0.6 * (1.0 - k / max(1, span + 1)))
                            c = lerp(rk["col"], SNOW, f * 0.55)
                            pixels[g.top_l2r[p]] = add_rgb(pixels[g.top_l2r[p]], scale(c, f * b))
            self.rockets = alive

        # Smooth 1-beat crossfade on 8-bar scene changes
        if self.scene_blend < 1.0:
            mix = 0.5 - 0.5 * math.cos(math.pi * self.scene_blend)
            pixels = [lerp(a, c, mix) for a, c in zip(self.prev_scene_pixels, pixels)]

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


def _prepare_track_data(path, audio_backend, volume):
    """Decode & analyze a track (safe to call in a background prefetch thread)."""
    arc_id, _rank, scene_seq, meter_hint = _classify_vol2_track(path)
    pcm_bytes = decode_audio_ffmpeg(path)
    analysis = analyze_track_fast(pcm_bytes, meter_hint=meter_hint, fps=FPS)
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
        "arc_id": arc_id,
        "scene_seq": scene_seq,
        "analysis": analysis,
        "play_bytes": play_bytes,
    }


def play_prepared_track(
    strip,
    renderer,
    data,
    track_num,
    total_tracks,
    audio_backend,
    audio_pin,
    volume,
    stop_flag,
):
    analysis = data["analysis"]
    total_s = analysis["total_s"]
    pdm_gain = volume_to_pdm_gain(volume)
    latency_s = AUDIO_LATENCY_S.get(audio_backend, 0.0)

    print(f"\n[{track_num}/{total_tracks}] {data['title']}", flush=True)
    print(
        f"  Detected: {analysis['bpm']:.2f} BPM | {analysis['beats_per_bar']}/4 | "
        f"downbeat {analysis['phase_s']:.2f}s | {total_s:.1f}s | arc: {data['arc_id']}",
        flush=True,
    )
    renderer.reset(data["scene_seq"], analysis["bpm"], analysis["beats_per_bar"], analysis["phase_s"])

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
    n_frames = len(analysis["energy"])
    warned_audio = False
    early_exit = False
    try:
        while not stop_flag["stop"]:
            now = time.monotonic()
            elapsed = (now - t0) - latency_s
            if elapsed >= total_s:
                break
            if elapsed < 0.0:
                time.sleep(0.005)
                continue
            dt = max(0.001, min(0.1, now - last_t))
            last_t = now

            if proc is not None and not warned_audio and elapsed > 1.0:
                rc = proc.poll()
                if rc is not None and rc != 0:
                    print(f"  Warning: audio backend exited early (code {rc}); continuing lights.", file=sys.stderr, flush=True)
                    warned_audio = True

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
        early_exit = stop_flag["stop"]
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        early_exit = True
        raise
    finally:
        _stop_audio_process(proc, immediate=early_exit)
        feeder.join(timeout=0.5)


def main():
    parser = argparse.ArgumentParser(
        description="Christmas Pop Spectacular Vol. 2 — 4-Sided Window Beat-Synced Light & Music Show!"
    )
    parser.add_argument("--mp3-dir", default=None, help="Directory with Vol. 2 MP3s (auto-checks ./mp3 and ~/Music)")
    parser.add_argument("--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})")
    parser.add_argument("--audio-pin", type=int, default=AUDIO_PIN, help=f"PDM audio GPIO pin (default: {AUDIO_PIN})")
    parser.add_argument("--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs >= 4 (default: {NUM_LEDS})")
    parser.add_argument("--volume", type=float, default=100.0, help="Audio volume 1..100 (default: 100)")
    parser.add_argument("--brightness", type=int, default=88, help="LED brightness 1..100 (default: 88)")
    parser.add_argument("--song", type=int, default=None, help="Play just one Vol. 2 track (1-based index)")
    parser.add_argument("--shuffle", action="store_true", help="Shuffle Vol. 2 tracks")
    parser.add_argument("--loop", action="store_true", help="Loop the show continuously until Ctrl+C")
    parser.add_argument("--no-audio", action="store_true", help="Silent light-show mode")
    args = parser.parse_args()

    if args.num_leds < 4:
        parser.error("--num-leds must be at least 4")
    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (1 <= args.brightness <= 100):
        parser.error("--brightness must be between 1 and 100")
    if args.mp3_dir is not None and not os.path.isdir(os.path.expanduser(args.mp3_dir)):
        parser.error(f"--mp3-dir does not exist: {args.mp3_dir}")

    tracks = discover_vol2_tracks(args.mp3_dir, shuffle=args.shuffle)
    if not tracks:
        loc = args.mp3_dir if args.mp3_dir else "./mp3 or ~/Music"
        raise SystemExit(f"No Vol. 2 Christmas Pop MP3 files found in {loc}.")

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
    signal.signal(signal.SIGINT, _on_sig)

    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = ChristmasPopVol2Renderer(args.num_leds, brightness=args.brightness / 100.0)

    print("=" * 70)
    print("  CHRISTMAS POP SPECTACULAR VOL. 2 — 4-SIDED WINDOW LIGHT SHOW!")
    print("=" * 70)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:  {audio_backend} (GPIO{args.audio_pin}) @ volume {args.volume:.0f}/100")
    print(f"  Tracks: {len(tracks)} Christmas Pop Vol. 2 songs")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 70, flush=True)

    def _prepare_with_interlude(path, min_interlude_s=1.4):
        """Decode/analyze `path` on a worker thread while rendering the warm interlude."""
        result = {"data": None, "err": None}

        def _worker():
            try:
                result["data"] = _prepare_track_data(path, audio_backend, args.volume)
            except Exception as exc:
                result["err"] = exc

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        t0 = time.monotonic()
        while not stop_flag["stop"] and (th.is_alive() or (time.monotonic() - t0) < min_interlude_s):
            el = time.monotonic() - t0
            renderer.render_interlude(strip, el, max(min_interlude_s, el + 0.1))
            time.sleep(0.02)
        th.join(timeout=0.5)
        if result["err"] is not None:
            print(f"  Skipping unreadable track {os.path.basename(path)}: {result['err']}", file=sys.stderr, flush=True)
            return None
        return result["data"]

    try:
        while not stop_flag["stop"]:
            for idx, path in enumerate(tracks, 1):
                if stop_flag["stop"]:
                    break
                min_gap = 0.6 if idx == 1 else 1.5
                data = _prepare_with_interlude(path, min_interlude_s=min_gap)
                if data is None or stop_flag["stop"]:
                    continue
                play_prepared_track(
                    strip,
                    renderer,
                    data,
                    idx,
                    len(tracks),
                    audio_backend,
                    args.audio_pin,
                    args.volume,
                    stop_flag,
                )
                del data
            if not args.loop:
                break
        if not stop_flag["stop"]:
            print("\nMerry Christmas! Vol. 2 Spectacular complete!", flush=True)
        else:
            print("\nChristmas Pop Vol. 2 Spectacular stopped.", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nChristmas Pop Vol. 2 Spectacular stopped.", flush=True)
    finally:
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
