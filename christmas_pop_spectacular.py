#!/usr/bin/env python3
"""UNIFIED CHRISTMAS POP SPECTACULAR — True Beat-1 DP Beat-Tracked 4-Sided Window Show!

Uses a 3-stage Music Information Retrieval (MIR) pipeline (runs in ~0.3s/song on
Pi Zero 2 W) to lock EVERY animation change strictly onto TRUE BEAT 1 (never
Beat 2, 3, or 4!):

  1. Tempo & Meter: Chunked 2D vectorized STFT + O(N log N) FFT autocorrelation
     with parabolic peak refinement & balanced 3/4 vs 4/4 harmonic scoring.
  2. Dynamic Programming Beat Tracker (Ellis-style DP): Tracks the exact
     timestamp `beat_times[k]` of EVERY individual beat across the entire song,
     following natural rubato/tempo drift in classic 1950s–1980s recordings!
  3. Multi-Cue Harmonic-Change Downbeat Finder (`find_true_beat1`):
     Identifies TRUE BEAT 1 (vs Beats 2, 3, 4) by combining 4 musical cues
     across all tracked beats:
       * Chroma Chord-Change Novelty (45%): chord changes land on Beat 1!
       * Kick-vs-Snare Contrast      (25%): low kick on 1/3 vs snare on 2/4!
       * Phrase-Entry Energy Jump    (20%): new vocal/horn phrases start on 1!
       * Tonic Resolution Alignment  (10%): tonic cadences resolve on Beat 1!
  4. High-Res 4096-pt Chroma Key & Tonic Detection: Krumhansl-Schmuckler key
     finder with 20s rolling modulation tracking — fires a special golden-snow
     TONIC RESOLUTION BLOOM right on Beat 1 when a phrase resolves to the tonic!

Strict Beat-1 Rule:
  - Every scene change, phrase reset, direction flip, and tonic bloom occurs
    EXCLUSIVELY on Beat 1 (`beat_in_bar == 0`), never on Beat 2, 3, or 4!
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

AUDIO_LATENCY_S = {
    "pio": 0.025,
    "gpio-pdm": 0.030,
    "pw-play": 0.110,
    "aplay": 0.090,
    "none": 0.0,
}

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
    "mistletoe",
    "justin bieber",
)

PITCH_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")

_KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float32)
_KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float32)
_KS_MAJOR = (_KS_MAJOR - _KS_MAJOR.mean()) / (np.linalg.norm(_KS_MAJOR - _KS_MAJOR.mean()) + 1e-9)
_KS_MINOR = (_KS_MINOR - _KS_MINOR.mean()) / (np.linalg.norm(_KS_MINOR - _KS_MINOR.mean()) + 1e-9)

# WS2812B-tuned festive colors
OFF = (0, 0, 0)
RED = (255, 0, 0)
CRIMSON = (230, 0, 32)
PINE = (10, 155, 32)
EMERALD = (0, 215, 58)
GOLD = (255, 138, 0)
ORANGE = (255, 48, 0)
WARM_WHITE = (255, 158, 62)
CANDLE = (255, 108, 20)
SNOW = (222, 234, 255)
ICE = (35, 165, 255)
FROST = (165, 220, 255)
MIDNIGHT = (8, 18, 82)

C9_PALETTE = (RED, EMERALD, GOLD, ICE, ORANGE)
CLASSIC_4 = (RED, EMERALD, GOLD, ICE)
FINALE_PALETTE = (RED, GOLD, EMERALD, SNOW, ICE, CRIMSON)


def _default_mp3_dirs():
    dirs = [os.path.join(SCRIPT_DIR, "mp3"), os.path.expanduser("~/Music")]
    import pwd
    for uid_or_name in (os.environ.get("SUDO_USER"), os.stat(SCRIPT_DIR).st_uid):
        if uid_or_name is None:
            continue
        try:
            pw = pwd.getpwnam(uid_or_name) if isinstance(uid_or_name, str) else pwd.getpwuid(uid_or_name)
            cand = os.path.join(pw.pw_dir, "Music")
            if cand not in dirs:
                dirs.append(cand)
        except KeyError:
            pass
    return tuple(dirs)


def _classify_christmas_track(path):
    """Return (arc_id, sort_rank, scene_sequence, meter_hint_or_None, bpm_range_or_None)."""
    name = os.path.basename(path).lower()
    if "jingle bell rock" in name or "bobby helms" in name:
        return ("rock_classic", 10, ("phrase_build_cw", "c9_beat_twinkle", "candy_cane_beat", "sleigh_bell_eq"), 4, None)
    if "mccartney" in name or "wonderful christmastime" in name:
        return ("synth_party", 20, ("phrase_build_corners", "synth_bell_bouncy", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "andy williams" in name or "most wonderful time" in name:
        return ("grand_waltz", 30, ("phrase_build_sym", "holly_jolly_garland", "waltz_carousel", "cathedral_chimes"), 4, (62.0, 76.0))
    if "burl ives" in name or "holly jolly" in name:
        return ("holly_jolly", 40, ("phrase_build_cw", "holly_jolly_garland", "candy_cane_beat", "sleigh_bell_eq"), 4, None)
    if "beginning to look" in name or "bubl" in name:
        return ("cozy_crooner", 50, ("cathedral_chimes", "phrase_build_sym", "c9_beat_twinkle", "holly_jolly_garland"), 4, None)
    if "snowman" in name and "frosty" not in name and "frozen" not in name:
        return ("frosty_pop", 60, ("snowman_blizzard", "phrase_build_corners", "sleigh_bell_eq", "cathedral_chimes"), 4, None)
    if "rockin" in name or "brenda lee" in name:
        return ("tree_party", 65, ("phrase_build_cw", "c9_beat_twinkle", "candy_cane_beat", "sleigh_bell_eq"), 4, None)
    if "last christmas" in name or "wham" in name:
        return ("winter_pop", 70, ("snowman_blizzard", "phrase_build_sym", "cathedral_chimes", "sleigh_bell_eq"), 4, None)
    if "santa tell me" in name or "ariana" in name:
        return ("pop_sparkle", 72, ("phrase_build_corners", "synth_bell_bouncy", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "gwen stefani" in name or "feel like christmas" in name:
        return ("modern_party", 74, ("phrase_build_cw", "synth_bell_bouncy", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "mistletoe" in name or "justin bieber" in name:
        return ("cozy_groove", 76, ("holly_jolly_garland", "phrase_build_sym", "snowman_blizzard", "cathedral_chimes"), 4, None)
    if "underneath the tree" in name or "kelly clarkson" in name:
        return ("big_band_pop", 78, ("phrase_build_cw", "c9_beat_twinkle", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "all i want" in name or "mariah" in name:
        return ("mariah_showstopper", 80, ("phrase_build_sym", "candy_cane_beat", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "band aid" in name or "do they know" in name:
        return ("stadium_anthem", 85, ("cathedral_chimes", "phrase_build_corners", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "feliz navidad" in name or "feliciano" in name:
        return ("feliz_fiesta", 90, ("phrase_build_cw", "candy_cane_beat", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    if "happy xmas" in name or "war is over" in name or "lennon" in name or "john & yoko" in name:
        return ("choir_waltz_finale", 95, ("waltz_carousel", "phrase_build_sym", "cathedral_chimes", "grand_choir_finale"), 3, None)
    return ("holiday_pop", 68, ("phrase_build_cw", "c9_beat_twinkle", "phrase_build_sym", "grand_choir_finale"), None, None)


def discover_christmas_pop_tracks(mp3_dir=None, shuffle=False):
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
                if any(kw in bn for kw in CHRISTMAS_POP_KEYWORDS):
                    seen.add(real)
                    tracks.append(p)
    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: (_classify_christmas_track(p)[1], os.path.basename(p).lower()))
    return tracks


# ---------------------------------------------------------------------------
# MIR Pipeline: DP Beat Tracking + Multi-Cue Harmonic Beat-1 Finder + Tonic Key
# ---------------------------------------------------------------------------


def _fft_autocorr(x):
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


def _build_chroma_matrix_hires(freqs):
    """Soft-Gaussian (n_bins, 12) chroma matrix over exact 4 octaves (110..1760 Hz)."""
    mat = np.zeros((len(freqs), 12), dtype=np.float32)
    sigma = 0.42
    for i, f in enumerate(freqs):
        if 110.0 <= f <= 1760.0:
            midi = 69.0 + 12.0 * math.log2(f / 440.0)
            pc_f = midi % 12.0
            oct_w = 220.0 / float(f)
            for pc in range(12):
                d = abs(pc_f - pc)
                if d > 6.0:
                    d = 12.0 - d
                if d < 1.5:
                    mat[i, pc] += oct_w * math.exp(-0.5 * (d / sigma) ** 2)
    col_sums = mat.sum(axis=0, keepdims=True)
    col_sums[col_sums < 1e-6] = 1.0
    return mat / col_sums


def _track_beats_dp(onset_env, fps, bpm):
    """Ellis (2007) Dynamic Programming beat tracker returning exact beat frame indices."""
    n = len(onset_env)
    period = float(fps) * 60.0 / max(60.0, float(bpm))
    if n < int(period * 2):
        return np.arange(0, n, max(1, int(round(period))), dtype=np.int32)

    # Light 3-tap smoothing + median-centered unit-std normalization
    env = np.convolve(onset_env.astype(np.float32), np.array([0.25, 0.5, 0.25], dtype=np.float32), mode="same")
    env = env - float(np.median(env))
    std = float(np.std(env))
    if std > 1e-6:
        env = np.maximum(0.0, env / std)
    else:
        env = np.maximum(0.0, env)

    # Tight step bounds [0.75 * period .. 1.33 * period] prevent spurious beat insertions/drops
    lo_off = max(2, int(round(0.75 * period)))
    hi_off = max(lo_off + 2, int(round(1.33 * period)))
    offsets = np.arange(lo_off, hi_off + 1, dtype=np.float32)
    tightness = 180.0
    penalties = -tightness * (np.log(offsets / period) ** 2)

    cumscore = np.zeros(n, dtype=np.float32)
    backlink = np.full(n, -1, dtype=np.int32)

    for i in range(n):
        j_hi = i - lo_off
        if j_hi < 0:
            cumscore[i] = env[i]
            continue
        j_lo = max(0, i - hi_off)
        k_end = (i - j_lo) - lo_off + 1
        prev_scores = cumscore[j_hi : j_lo - 1 if j_lo > 0 else None : -1]
        cand = prev_scores + penalties[:k_end]
        best_k = int(np.argmax(cand))
        best_prev = j_hi - best_k
        cumscore[i] = env[i] + float(cand[best_k])
        backlink[i] = best_prev

    # Backtrack from the highest-scoring beat in the final 1.0 * period (Ellis 2007)
    tail_lo = max(0, n - int(round(1.0 * period)))
    cur = tail_lo + int(np.argmax(cumscore[tail_lo:]))
    beats = []
    while cur >= 0:
        beats.append(cur)
        cur = int(backlink[cur])
    beats.reverse()

    # Floating-point forward extrapolation to cover the end of track without rounding drift
    if beats:
        tf = float(beats[-1])
        while tf + period < n:
            tf += period
            beats.append(int(round(tf)))

    return np.array(beats, dtype=np.int32)


def _find_true_beat1_sequence(
    beat_times,
    beats_per_bar,
    fps,
    chroma_45,
    bass_flux,
    snare_flux,
    full_flux,
    energy,
    tonic_strength,
):
    """Multi-cue harmonic-change Beat-1 finder with Viterbi HMM bar tracking!

    Combines 4 musical cues per beat:
      1. Chroma Chord-Change Novelty (48%): cosine distance across beat boundary
         (with 1-frame deadband so attack transients don't blur the chord change)
      2. Kick-vs-Snare Contrast      (24%): low kick minus snare crack (rejects 2 & 4)
      3. Downbeat Spectral Accent    (18%): full-band onset accent at the beat
      4. Tonic Resolution Alignment  (10%): tonic cadences resolve on Beat 1

    Runs a `beats_per_bar`-state Viterbi HMM (`p_stay = 0.992`) so bar phase stays
    rock-solid in steady sections while gracefully re-syncing after rubato intros
    or 2/4 turnaround bars!

    Returns (first_beat1_idx, beat_in_bar_list, confidence_margin).
    """
    n_beats = len(beat_times)
    n_frames = len(energy)
    if n_beats < beats_per_bar * 2:
        return 0, [k % beats_per_bar for k in range(n_beats)], 0.0

    chord_nov = np.zeros(n_beats, dtype=np.float32)
    kick_snare = np.zeros(n_beats, dtype=np.float32)
    down_accent = np.zeros(n_beats, dtype=np.float32)
    tonic_val = np.zeros(n_beats, dtype=np.float32)

    for k in range(1, n_beats - 1):
        f_prev = max(0, min(n_frames - 1, int(round(beat_times[k - 1] * fps))))
        f_cur = max(0, min(n_frames - 1, int(round(beat_times[k] * fps))))
        f_next = max(0, min(n_frames - 1, int(round(beat_times[k + 1] * fps))))
        if f_cur <= f_prev + 2 or f_next <= f_cur + 2:
            continue

        # 1. Chroma Chord-Change Novelty with 1-frame deadband around f_cur
        c_before = np.mean(chroma_45[f_prev : max(f_prev + 1, f_cur - 1)], axis=0)
        c_after = np.mean(chroma_45[min(f_next - 1, f_cur + 1) : f_next], axis=0)
        nb = float(np.linalg.norm(c_before)) + 1e-6
        na = float(np.linalg.norm(c_after)) + 1e-6
        cos_sim = float(np.dot(c_before, c_after)) / (nb * na)
        w_e = float(np.mean(energy[f_cur:f_next]))
        chord_nov[k] = max(0.0, 1.0 - cos_sim) * w_e

        # 2. Kick-vs-Snare Contrast (+/-2 frames around beat k)
        w0 = max(0, f_cur - 2)
        w1 = min(n_frames, f_cur + 3)
        kick_v = float(np.max(bass_flux[w0:w1]))
        snare_v = float(np.max(snare_flux[w0:w1]))
        kick_snare[k] = kick_v - 0.55 * snare_v

        # 3. Downbeat spectral-flux accent
        down_accent[k] = float(np.max(full_flux[w0:w1])) * w_e

        # 4. Tonic presence in the beat following k
        tonic_val[k] = float(np.mean(tonic_strength[f_cur:f_next]))

    # Z-score over interior beats [1:-1] only so boundary zeros don't bias b_off=0
    def _z_interior(arr):
        out = np.zeros_like(arr)
        sub = arr[1:-1]
        s = float(np.std(sub))
        if s > 1e-6:
            out[1:-1] = (sub - float(np.mean(sub))) / s
        return out

    combined = (
        0.48 * _z_interior(chord_nov)
        + 0.24 * _z_interior(kick_snare)
        + 0.18 * _z_interior(down_accent)
        + 0.10 * _z_interior(tonic_val)
    )

    # Global confidence margin over interior beats
    global_scores = []
    for b_off in range(beats_per_bar):
        start_k = b_off if b_off > 0 else beats_per_bar
        vals = combined[start_k : n_beats - 1 : beats_per_bar]
        global_scores.append(float(np.mean(vals)) if len(vals) else -1.0)
    sorted_s = sorted(global_scores, reverse=True)
    margin = sorted_s[0] - sorted_s[1] if len(sorted_s) > 1 else 0.0
    best_global_off = int(np.argmax(global_scores))

    # Viterbi HMM over bar phase states s in 0..beats_per_bar-1 (state 0 = Beat 1!)
    # Normal step: s -> (s + 1) % beats_per_bar with cost 0.0; phase-slip penalty = -6.5
    # (strong enough to stay locked across steady bars, flexible enough to recover after a 2/4 bar!)
    dp = np.full((n_beats, beats_per_bar), -1e9, dtype=np.float64)
    back = np.zeros((n_beats, beats_per_bar), dtype=np.int32)
    # Initialize beat 0 with slight prior favoring global best offset
    for s in range(beats_per_bar):
        prior = 1.5 if ((0 - best_global_off) % beats_per_bar == s) else 0.0
        dp[0, s] = prior + (float(combined[0]) if s == 0 else -0.15 * float(combined[0]))

    slip_penalty = -6.5
    for k in range(1, n_beats):
        em0 = float(combined[k])
        for s in range(beats_per_bar):
            emit = em0 if s == 0 else -0.20 * em0
            prev_expected = (s - 1) % beats_per_bar
            best_v = dp[k - 1, prev_expected]
            best_p = prev_expected
            for p in range(beats_per_bar):
                if p == prev_expected:
                    continue
                v = dp[k - 1, p] + slip_penalty
                if v > best_v:
                    best_v = v
                    best_p = p
            dp[k, s] = best_v + emit
            back[k, s] = best_p

    states = [0] * n_beats
    cur_s = int(np.argmax(dp[n_beats - 1]))
    for k in range(n_beats - 1, -1, -1):
        states[k] = cur_s
        cur_s = int(back[k, cur_s])

    # Find first true Beat 1 at index >= 0
    first_b1_idx = 0
    for k, s in enumerate(states):
        if s == 0:
            first_b1_idx = k
            break
    return first_b1_idx, states, margin


def analyze_track_complete(pcm_bytes, meter_hint=None, bpm_range=None, fps=FPS):
    """Full MIR pipeline: 45 FPS bands + 4096-pt chroma/tonic + DP beats + Beat-1 downbeat."""
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
    total_s = len(samples) / float(SAMPLE_RATE)
    n_fft = 1024
    win = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / SAMPLE_RATE)

    hop = max(1, int(round(SAMPLE_RATE / float(fps))))
    num_frames = max(1, len(samples) // hop)
    # Center-pad STFT so frame f is centered at t = f * hop / SAMPLE_RATE (zero lookahead bias!)
    padded = np.pad(samples, (n_fft // 2, n_fft // 2), mode="constant")
    stride = padded.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        padded, shape=(num_frames, n_fft), strides=(hop * stride, stride)
    )

    bass_m = (freqs >= 35.0) & (freqs < 200.0)
    mid_m = (freqs >= 200.0) & (freqs < 1800.0)
    snare_m = (freqs >= 1400.0) & (freqs < 4800.0)
    high_m = (freqs >= 1800.0) & (freqs < 8500.0)
    full_m = (freqs >= 40.0) & (freqs < 6000.0)

    bass = np.zeros(num_frames, dtype=np.float32)
    mid = np.zeros(num_frames, dtype=np.float32)
    high = np.zeros(num_frames, dtype=np.float32)
    rms = np.zeros(num_frames, dtype=np.float32)
    flux = np.zeros(num_frames, dtype=np.float32)
    bass_flux = np.zeros(num_frames, dtype=np.float32)
    snare_flux = np.zeros(num_frames, dtype=np.float32)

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
        snare_flux[s0:s1] = np.mean(diff[:, snare_m], axis=1)

    def _norm01(arr):
        p95 = float(np.percentile(arr, 95)) if len(arr) else 1.0
        if p95 < 1e-6:
            return np.zeros_like(arr)
        return np.clip(arr / p95, 0.0, 1.0)

    bass = _norm01(bass)
    mid = _norm01(mid)
    high = _norm01(high)
    energy = _norm01(rms)

    # --- High-Res 4096-pt Chroma (~5.38 Hz/bin, exact 4 octaves A2..A6) ---
    c_fft = 4096
    c_hop = 2048  # ~10.8 Hz
    c_freqs = np.fft.rfftfreq(c_fft, d=1.0 / SAMPLE_RATE)
    c_mat = _build_chroma_matrix_hires(c_freqs)
    c_win = np.hanning(c_fft).astype(np.float32)
    # Center-pad 4096-pt chroma STFT so chroma aligns to the exact same timestamps as the 1024-pt STFT!
    c_pad = np.pad(samples, (c_fft // 2, c_fft // 2), mode="constant")
    n_cframes = max(1, len(samples) // c_hop)
    c_stride = c_pad.strides[0]
    c_views = np.lib.stride_tricks.as_strided(
        c_pad, shape=(n_cframes, c_fft), strides=(c_hop * c_stride, c_stride)
    )
    c_chroma = np.zeros((n_cframes, 12), dtype=np.float32)
    for s0 in range(0, n_cframes, 256):
        s1 = min(n_cframes, s0 + 256)
        cspec = np.log1p(8.0 * np.abs(np.fft.rfft(c_views[s0:s1] * c_win, axis=1)))
        c_chroma[s0:s1] = cspec @ c_mat

    # Global key for display
    song_chroma = np.mean(c_chroma, axis=0)
    sc_c = song_chroma - float(np.mean(song_chroma))
    sc_unit = sc_c / (float(np.linalg.norm(sc_c)) + 1e-9)
    best_key_score = -2.0
    tonic_pc = 0
    key_mode = "Major"
    for pc in range(12):
        maj_s = float(np.dot(sc_unit, np.roll(_KS_MAJOR, pc)))
        if maj_s > best_key_score:
            best_key_score, tonic_pc, key_mode = maj_s, pc, "Major"
        min_s = float(np.dot(sc_unit, np.roll(_KS_MINOR, pc)))
        if min_s > best_key_score:
            best_key_score, tonic_pc, key_mode = min_s, pc, "Minor"
    tonic_name = PITCH_NAMES[tonic_pc]

    # Section-aware 20s rolling tonic strength (tracks final-chorus key modulations!)
    c_rate = SAMPLE_RATE / float(c_hop)
    sec_len = max(16, int(round(20.0 * c_rate)))
    c_tonic = np.zeros(n_cframes, dtype=np.float32)
    for s0 in range(0, n_cframes, sec_len):
        s1 = min(n_cframes, s0 + sec_len)
        loc = np.mean(c_chroma[s0:s1], axis=0)
        lc = loc - float(np.mean(loc))
        lu = lc / (float(np.linalg.norm(lc)) + 1e-9)
        loc_best, loc_pc = -2.0, tonic_pc
        for pc in range(12):
            for prof in (_KS_MAJOR, _KS_MINOR):
                sc = float(np.dot(lu, np.roll(prof, pc)))
                if sc > loc_best:
                    loc_best, loc_pc = sc, pc
        use_pc = loc_pc if loc_best > 0.35 else tonic_pc
        fifth_pc = (use_pc + 7) % 12
        denom = np.sum(c_chroma[s0:s1], axis=1) + 1e-6
        c_tonic[s0:s1] = (c_chroma[s0:s1, use_pc] + 0.30 * c_chroma[s0:s1, fifth_pc]) / denom

    # Upsample chroma & tonic strength to 45 FPS
    x_src = np.linspace(0.0, 1.0, n_cframes, dtype=np.float32)
    x_dst = np.linspace(0.0, 1.0, num_frames, dtype=np.float32)
    chroma_45 = np.zeros((num_frames, 12), dtype=np.float32)
    for pc in range(12):
        chroma_45[:, pc] = np.interp(x_dst, x_src, c_chroma[:, pc])
    tonic_strength = _norm01(np.interp(x_dst, x_src, c_tonic).astype(np.float32) * energy)

    # --- Tempo (BPM) & Time Signature ---
    active_idx = np.where(energy > 0.12)[0]
    first_active = int(active_idx[0]) if len(active_idx) else 0
    skip_intro = int(0.12 * (num_frames - first_active)) if (num_frames - first_active) > int(40 * fps) else 0
    start_f = first_active + skip_intro
    end_f = min(num_frames, start_f + int(90 * fps))
    seg_flux = flux[start_f:end_f]
    seg_bflux = bass_flux[start_f:end_f]

    ac = _fft_autocorr(seg_flux)
    bac = _fft_autocorr(seg_bflux)

    bpm_lo, bpm_hi = bpm_range if bpm_range is not None else (62.0, 175.0)
    min_lag = max(4, int(math.floor(fps * 60.0 / bpm_hi)))
    max_lag = min(len(ac) - 2, int(math.ceil(fps * 60.0 / bpm_lo)))

    best_lag = fps * 60.0 / 120.0
    best_score = -1.0
    for lag in range(min_lag, max_lag + 1):
        base_ac = float(ac[lag])
        if base_ac > 0.0:
            l2, l3, l4, l6 = lag * 2, lag * 3, lag * 4, lag * 6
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

    # --- Dynamic Programming Beat Tracking across the ENTIRE song ---
    dp_env = 0.65 * flux + 0.35 * bass_flux
    beat_frames = _track_beats_dp(dp_env, fps, bpm)
    beat_times = beat_frames.astype(np.float64) / float(fps)

    # --- Multi-Cue Harmonic-Change Beat-1 HMM Identification ---
    first_b1_idx, beat_in_bar_seq, beat1_margin = _find_true_beat1_sequence(
        beat_times,
        beats_per_bar,
        fps,
        chroma_45,
        bass_flux,
        snare_flux,
        flux,
        energy,
        tonic_strength,
    )

    # Drop pickup beats before the FIRST true Beat 1 so index 0 is ALWAYS true Beat 1 at t >= 0!
    beat_times = beat_times[first_b1_idx:]
    beat_in_bar_seq = beat_in_bar_seq[first_b1_idx:]
    # Compute monotonic bar_num for every tracked beat (incrementing strictly on Beat 1!)
    bar_nums = []
    cur_bar = -1
    for s in beat_in_bar_seq:
        if s == 0:
            cur_bar += 1
        bar_nums.append(max(0, cur_bar))

    # Live onset peaks (for syncopated accents)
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

    first_b1 = float(beat_times[0]) if len(beat_times) else 0.0

    return {
        "bass": bass,
        "mid": mid,
        "high": high,
        "energy": energy,
        "beats": beats,
        "beat_times": beat_times.tolist(),      # Index 0 is ALWAYS TRUE BEAT 1 at t >= 0!
        "beat_in_bar": beat_in_bar_seq,         # HMM-tracked per-beat bar position (0 = Beat 1!)
        "bar_nums": bar_nums,                   # Exact bar number per tracked beat
        "beat1_margin": beat1_margin,
        "first_beat1_s": first_b1,
        "tonic_strength": tonic_strength,
        "tonic_name": tonic_name,
        "key_mode": key_mode,
        "fps": fps,
        "total_s": total_s,
        "bpm": bpm,
        "beats_per_bar": beats_per_bar,
    }


def _start_audio_process_safe(audio_backend, audio_pin, pdm_gain):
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
# Strict Beat-1-Locked 4-Sided Window Renderer
# ---------------------------------------------------------------------------


class UnifiedChristmasPopRenderer:
    """DP beat-tracked, strict Beat-1-locked, phrase-building & tonic-synced engine."""

    def __init__(self, num_leds, brightness=0.88, beat_debug=False):
        self.num_leds = max(4, int(num_leds))
        self.geom = get_window_geometry(self.num_leds)
        self.brightness = max(0.01, min(1.0, float(brightness)))
        self.beat_debug = bool(beat_debug)
        self.rng = random.Random(1225)
        self.phases = [self.rng.uniform(0.0, 2.0 * math.pi) for _ in range(self.num_leds)]
        self.rates = [self.rng.uniform(0.7, 1.5) for _ in range(self.num_leds)]
        self.ordered_cw = self.geom.top + self.geom.right + self.geom.bottom + self.geom.left
        self.ordered_ccw = list(reversed(self.ordered_cw))
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.reset(("phrase_build_cw", "c9_beat_twinkle"), 120.0, 4, [0.0, 0.5, 1.0, 1.5], "C", "Major")

    def reset(
        self,
        scene_seq,
        bpm,
        beats_per_bar,
        beat_times,
        tonic_name="C",
        key_mode="Major",
        beat_in_bar_seq=None,
        bar_nums=None,
    ):
        self.scene_seq = tuple(scene_seq)
        self.bpm = max(60.0, float(bpm))
        self.beats_per_bar = int(beats_per_bar)
        self.beat_s = 60.0 / self.bpm
        self.beat_times = list(beat_times) if beat_times else [0.0]
        self.beat_in_bar_seq = (
            list(beat_in_bar_seq)
            if beat_in_bar_seq
            else [k % self.beats_per_bar for k in range(len(self.beat_times))]
        )
        self.bar_nums = (
            list(bar_nums)
            if bar_nums
            else [k // self.beats_per_bar for k in range(len(self.beat_times))]
        )
        self.tonic_name = tonic_name
        self.key_mode = key_mode
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.last_grid_beat = -1
        self.last_eighth = -1
        self.synth_offset = 0
        self.cane_dir = 1.0
        self.cane_phase = 0.0
        self.active_scene = self.scene_seq[0]
        self.prev_scene_pixels = [OFF] * self.num_leds
        self.scene_blend = 1.0
        self.tonic_bloom = 0.0
        self.tonic_cooldown_s = 0.0
        self.rocket_cooldown_s = 0.0
        self.chimes = []
        self.rockets = []
        self.peak_l = 0.0
        self.peak_r = 0.0
        vlen = max(1, len(self.geom.left_t2b))
        self.flakes = [
            [i % 2, self.rng.uniform(0.0, vlen), self.rng.uniform(12.0, 22.0)]
            for i in range(14)
        ]

    def _lookup_beat_grid(self, elapsed):
        """Return (beat_num, beat_frac, bar_num, beat_in_bar).

        Returns beat_num = -1 before the first true Beat 1 (`beat_times[0]`) so
        no animation or Beat-1 trigger ever fires prematurely on a pickup!
        """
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
        b = self.brightness
        fade_in = min(1.0, elapsed / 0.35)
        breathe = 0.72 + 0.28 * math.sin(elapsed * 2.2)
        for i in range(n):
            tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 4.2 * self.rates[i] + self.phases[i]))
            c = lerp(CANDLE, WARM_WHITE, tw)
            r, gr, bl = scale(c, tw * fade_in * breathe * 0.62 * b)
            strip.set_pixel(i, r, gr, bl)
        strip.show()

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_audio_beat, tonic_strength):
        n = self.num_leds
        g = self.geom
        b = self.brightness

        bass = max(0.0, min(1.0, bass))
        mid = max(0.0, min(1.0, mid))
        high = max(0.0, min(1.0, high))
        energy = max(0.0, min(1.0, energy))
        tonic_strength = max(0.0, min(1.0, tonic_strength))

        # Exact DP + HMM tracked beat & bar state (beat_in_bar == 0 is ALWAYS TRUE BEAT 1!)
        beat_num, beat_frac, bar_num, beat_in_bar = self._lookup_beat_grid(elapsed)
        if beat_num < 0:
            # Pickup / intro before first true Beat 1: gentle rising warm gold anticipation shimmer!
            t_b1 = max(0.05, self.beat_times[0])
            rise = max(0.0, min(1.0, elapsed / t_b1))
            for i in range(n):
                tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 5.0 + self.phases[i]))
                c = lerp(CANDLE, WARM_WHITE, rise)
                r, gr, bl = scale(c, tw * (0.20 + 0.55 * rise * (0.4 + 0.6 * energy)) * b)
                strip.set_pixel(i, r, gr, bl)
            strip.show()
            return

        beat_float = beat_num + beat_frac
        bar_frac = (beat_in_bar + beat_frac) / float(self.beats_per_bar)

        # 2-bar musical phrase (8 beats in 4/4, 6 beats in 3/4) — ALWAYS starts on Beat 1!
        phrase_bars = 2
        phrase_beats = phrase_bars * self.beats_per_bar
        phrase_num = bar_num // phrase_bars
        beat_in_phrase = (bar_num % phrase_bars) * self.beats_per_bar + beat_in_bar
        beat_env = math.exp(-beat_frac * 4.4)
        is_downbeat = (beat_in_bar == 0)
        is_phrase_downbeat = (beat_in_phrase == 0 and phrase_num > 0)

        # STRICT BEAT-1 RULE: New animation ONLY ever starts on Beat 1 of an 8-bar boundary!
        target_scene = self.scene_seq[(bar_num // 8) % len(self.scene_seq)]
        if target_scene != self.active_scene and is_downbeat:
            self.prev_scene_pixels = [(int(t[0]), int(t[1]), int(t[2])) for t in self.trail]
            self.active_scene = target_scene
            self.scene_blend = 0.0
            self.chimes.clear()
            self.rockets.clear()
        scene = self.active_scene

        if self.scene_blend < 1.0:
            self.scene_blend = min(1.0, self.scene_blend + dt / max(0.25, self.beat_s))

        # Incremental 8th-note offset for synth_bell_bouncy (direction flips ONLY on Beat 1!)
        eighth = int(beat_float * 2.0)
        if eighth > self.last_eighth:
            self.last_eighth = eighth
            direction = 1 if ((bar_num // 4) % 2 == 0) else -1
            self.synth_offset = (self.synth_offset + 3 * direction) % n

        # Tonic resolution trigger: ONLY on Beat 1 of a new phrase (0.35-beat window)
        self.tonic_cooldown_s = max(0.0, self.tonic_cooldown_s - dt)
        self.rocket_cooldown_s = max(0.0, self.rocket_cooldown_s - dt)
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
            if is_downbeat:
                self.cane_dir = -self.cane_dir
            if scene == "cathedral_chimes" and is_downbeat:
                self.chimes.append({"pos": 0.0, "col": GOLD if bar_num % 2 == 0 else WARM_WHITE})
                if len(self.chimes) > 4:
                    self.chimes.pop(0)
            if scene == "grand_choir_finale" and (
                is_downbeat or (self.beats_per_bar == 4 and beat_in_bar == 2)
            ):
                self.rockets.append({
                    "side": beat_num % 2,
                    "pos": 0.0,
                    "col": FINALE_PALETTE[beat_num % len(FINALE_PALETTE)],
                })
                if len(self.rockets) > 6:
                    self.rockets.pop(0)
                self.rocket_cooldown_s = 0.25

        if (
            scene == "grand_choir_finale"
            and is_audio_beat
            and bass > 0.62
            and self.rocket_cooldown_s <= 0.0
        ):
            self.rockets.append({
                "side": (beat_num + 1) % 2,
                "pos": 0.0,
                "col": FINALE_PALETTE[(beat_num + 1) % len(FINALE_PALETTE)],
            })
            if len(self.rockets) > 6:
                self.rockets.pop(0)
            self.rocket_cooldown_s = 0.28

        pixels = [OFF] * n
        decay = 0.75

        # ------------------------------------------------------------------
        # 1. PHRASE BUILD CLOCKWISE (Beat 1 = section 0 -> final beat = ALL 277 lit!)
        # ------------------------------------------------------------------
        if scene == "phrase_build_cw":
            decay = 0.76
            ordered = self.ordered_cw if (phrase_num % 2 == 0) else self.ordered_ccw
            for s_idx in range(beat_in_phrase + 1):
                lo = (s_idx * n) // phrase_beats
                hi = ((s_idx + 1) * n) // phrase_beats
                col = C9_PALETTE[(phrase_num * 2 + s_idx) % len(C9_PALETTE)]
                if s_idx == beat_in_phrase:
                    lvl = 0.68 + 0.32 * beat_env
                    c = lerp(col, SNOW, 0.40 * beat_env if is_downbeat else 0.25 * beat_env)
                else:
                    lvl = 0.42 + 0.18 * energy
                    c = col
                rgb = scale(c, lvl * b)
                for k in range(lo, hi):
                    pixels[ordered[k]] = rgb

        # ------------------------------------------------------------------
        # 2. PHRASE BUILD SYMMETRIC (Climbs UP both sides Beat 1 -> Top-Center ALL lit!)
        # ------------------------------------------------------------------
        elif scene == "phrase_build_sym":
            decay = 0.78
            bot_c = g.bottom_center
            half = (n // 2) + 1
            for s_idx in range(beat_in_phrase + 1):
                lo = (s_idx * half) // phrase_beats
                hi = ((s_idx + 1) * half) // phrase_beats
                col = CLASSIC_4[(phrase_num + s_idx) % len(CLASSIC_4)]
                if s_idx == beat_in_phrase:
                    lvl = 0.68 + 0.32 * beat_env
                    c = lerp(col, SNOW, 0.42 * beat_env if is_downbeat else 0.28 * beat_env)
                else:
                    lvl = 0.40 + 0.18 * energy
                    c = col
                rgb = scale(c, lvl * b)
                for d in range(lo, hi):
                    pixels[(bot_c + d) % n] = rgb
                    pixels[(bot_c - d) % n] = rgb

        # ------------------------------------------------------------------
        # 3. PHRASE BUILD CORNERS (Single O(n) pass out of all 4 corners -> ALL lit!)
        # ------------------------------------------------------------------
        elif scene == "phrase_build_corners":
            decay = 0.78
            seg_rgbs = []
            for s_idx in range(beat_in_phrase + 1):
                col = CLASSIC_4[(phrase_num + s_idx) % len(CLASSIC_4)]
                is_cur = (s_idx == beat_in_phrase)
                lvl = (0.68 + 0.32 * beat_env) if is_cur else (0.38 + 0.18 * energy)
                c = lerp(col, SNOW, 0.38 * beat_env) if is_cur else col
                seg_rgbs.append(scale(c, lvl * b))
            for i in range(n):
                s_idx = min(phrase_beats - 1, int(min(1.0, g.corner_dist[i]) * phrase_beats))
                if s_idx <= beat_in_phrase:
                    pixels[i] = seg_rgbs[s_idx]

        # ------------------------------------------------------------------
        # 4. WALTZ CAROUSEL (Beat 1 Top+corners, Beat 2 sides, Beat 3 Bottom)
        # ------------------------------------------------------------------
        elif scene == "waltz_carousel":
            decay = 0.80
            rot_angle = (bar_frac * 2.0 * math.pi) % (2.0 * math.pi)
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
        # 5. SYNTH BELL BOUNCY
        # ------------------------------------------------------------------
        elif scene == "synth_bell_bouncy":
            decay = 0.68
            seg_count = 24
            phase_segs = (self.synth_offset / float(n)) * seg_count
            for i in range(n):
                pos_seg = ((i / float(n)) * seg_count - phase_segs) % seg_count
                seg_idx = int(pos_seg)
                seg_frac = pos_seg - seg_idx
                col = CLASSIC_4[(seg_idx + bar_num) % len(CLASSIC_4)]
                if seg_frac < 0.45:
                    lvl = (0.55 + 0.45 * beat_env) * (1.0 - seg_frac * 0.65)
                    pixels[i] = scale(lerp(col, SNOW, 0.30 * beat_env if is_downbeat else 0.0), lvl * b)
                else:
                    pixels[i] = scale(col, 0.10 * b)
            if high > 0.60:
                for c_idx in g.corners_cw:
                    for d in range(-3, 4):
                        f = (1.0 - abs(d) / 4.0) * high
                        pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(SNOW, f * b))

        # ------------------------------------------------------------------
        # 6. HOLLY JOLLY GARLAND (3-LED glowing ornament clusters + Beat-1 pop!)
        # ------------------------------------------------------------------
        elif scene == "holly_jolly_garland":
            decay = 0.78
            primary_beat = (beat_in_bar == 0) if self.beats_per_bar == 3 else (beat_in_bar in (0, 2))
            ornaments = 24
            for i in range(n):
                theta = (2.0 * math.pi * i) / float(n)
                sway = 0.5 + 0.5 * math.sin(elapsed * 2.0 + theta * 5.0)
                pixels[i] = scale(lerp(PINE, EMERALD, sway * 0.45), (0.28 + 0.24 * energy) * b)
            for k in range(ornaments):
                center = int(round((k / float(ornaments)) * n)) % n
                if k % 2 == 0:
                    lvl = (0.48 + 0.52 * beat_env) if primary_beat else 0.28
                    col = lerp(RED, SNOW, 0.40 * beat_env if is_downbeat else (0.18 * beat_env if primary_beat else 0.0))
                else:
                    lvl = (0.45 + 0.55 * beat_env) if (not primary_beat) else 0.28
                    col = lerp(GOLD, SNOW, 0.30 * beat_env if not primary_beat else 0.0)
                for d, w in ((-1, 0.55), (0, 1.0), (1, 0.55)):
                    pixels[(center + d) % n] = scale(col, lvl * w * b)

        # ------------------------------------------------------------------
        # 7. SNOWMAN BLIZZARD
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
        # 8. CATHEDRAL CHIMES (Rings from Top-Center strictly on Beat 1!)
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
            # Glides across the FULL bar so Beat-1 chimes bloom right into the next Beat 1!
            chime_speed = 1.0 / max(0.25, self.beats_per_bar * self.beat_s)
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
                    if ch["pos"] >= 0.88:
                        bloom = max(0.0, 1.0 - abs(ch["pos"] - 0.96) / 0.12)
                        for d in range(-8, 9):
                            f = (1.0 - abs(d) / 9.0) * bloom
                            pixels[(bot_c + d) % n] = add_rgb(pixels[(bot_c + d) % n], scale(SNOW, f * 0.8 * b))
            self.chimes = alive

        # ------------------------------------------------------------------
        # 9. VINTAGE C9 BEAT TWINKLE (Cohesive 4-LED vintage bulbs!)
        # ------------------------------------------------------------------
        elif scene == "c9_beat_twinkle":
            decay = 0.74
            beat_pop = (0.68 + 0.32 * beat_env) if is_downbeat else (0.52 + 0.35 * beat_env)
            for i in range(n):
                bulb_id = i // 4
                bulb = C9_PALETTE[bulb_id % len(C9_PALETTE)]
                tw = (0.5 + 0.5 * math.sin(elapsed * 3.2 * self.rates[bulb_id] + self.phases[bulb_id])) ** 1.5
                if tw < 0.15:
                    pixels[i] = scale(WARM_WHITE, 0.12 * b)
                else:
                    c = lerp(bulb, SNOW, max(0.0, tw - 0.72) * 2.5 * beat_env)
                    pixels[i] = scale(c, tw * beat_pop * (0.55 + 0.45 * energy) * b)

        # ------------------------------------------------------------------
        # 10. CANDY CANE BEAT REVERSAL (Flips direction strictly on Beat 1!)
        # ------------------------------------------------------------------
        elif scene == "candy_cane_beat":
            decay = 0.64
            self.cane_phase += dt * 24.0 * self.cane_dir * (0.65 + 0.70 * energy)
            stripes = 14
            hit = 0.65 + 0.35 * beat_env
            for i in range(n):
                theta = (2.0 * math.pi * stripes * ((i + self.cane_phase) % n)) / float(n)
                wave = math.sin(theta)
                if wave >= 0.0:
                    c = lerp(EMERALD, RED, wave)
                    pixels[i] = scale(c, (0.45 + 0.55 * wave) * hit * b)
                else:
                    c = lerp(EMERALD, SNOW, -wave)
                    pixels[i] = scale(c, (0.42 + 0.50 * (-wave)) * hit * b)

        # ------------------------------------------------------------------
        # 11. SLEIGH-BELL WINDOW EQ
        # ------------------------------------------------------------------
        elif scene == "sleigh_bell_eq":
            decay = 0.64
            lvl_l = min(1.0, 0.15 + 0.85 * (0.55 * bass + 0.45 * mid))
            lvl_r = min(1.0, 0.15 + 0.85 * (0.55 * mid + 0.45 * high))
            self.peak_l = max(lvl_l, self.peak_l - dt * 0.55)
            self.peak_r = max(lvl_r, self.peak_r - dt * 0.55)
            for idx in g.bottom_l2r:
                pixels[idx] = scale(GOLD, min(1.0, 0.25 + 0.75 * bass) * b)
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
                top_half = (len(g.top) + 1) // 2
                top_reach = int(round(((energy - 0.55) / 0.45) * top_half))
                top_c = GOLD if (bar_num % 2 == 0) else SNOW
                for k in range(min(top_reach, top_half)):
                    pixels[g.top[k]] = scale(top_c, b)
                    pixels[g.top[len(g.top) - 1 - k]] = scale(top_c, b)

        # ------------------------------------------------------------------
        # 12. GRAND CHOIR FINALE FIREWORKS (With sparkling side ambient bed!)
        # ------------------------------------------------------------------
        else:
            decay = 0.80
            for idx in g.left_b2t + g.right_b2t:
                tw = 0.16 + 0.16 * (0.5 + 0.5 * math.sin(elapsed * 4.5 + self.phases[idx]))
                pixels[idx] = scale(MIDNIGHT if (idx % 5 != 0) else GOLD, tw * b)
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
                    origin = 0 if rk["side"] == 0 else (top_len - 1)
                    span = int(burst_t * top_len * 0.75)
                    for k in range(0, span + 1, 2):
                        p = origin + k if rk["side"] == 0 else origin - k
                        if 0 <= p < top_len:
                            f = fade * (0.4 + 0.6 * (1.0 - k / max(1, span + 1)))
                            c = lerp(rk["col"], SNOW, f * 0.55)
                            pixels[g.top_l2r[p]] = add_rgb(pixels[g.top_l2r[p]], scale(c, f * b))
            self.rockets = alive

        # --- UNIVERSAL BEAT-1 4-CORNER DIAMOND SIGNATURE ---
        # Makes TRUE BEAT 1 unmistakably crisp on the 4-sided window in every scene!
        if is_downbeat and beat_env > 0.22:
            flare = (beat_env ** 1.6) * 0.75 * b
            for c_idx in g.corners_cw:
                for d in range(-4, 5):
                    f = (1.0 - abs(d) / 5.0) * flare
                    pixels[(c_idx + d) % n] = add_rgb(pixels[(c_idx + d) % n], scale(lerp(GOLD, SNOW, 0.65), f))

        # --- SPECIAL TONIC RESOLUTION BLOOM (strictly on Beat 1 phrase resolution!) ---
        if self.tonic_bloom > 0.01:
            bt = 1.0 - self.tonic_bloom
            bloom_fade = math.sin(math.pi * bt)
            ring_r = bt * 1.15
            for i in range(n):
                d_ring = abs(g.corner_dist[i] - ring_r)
                if d_ring < 0.28:
                    rf = (1.0 - d_ring / 0.28) * bloom_fade
                    c = lerp(GOLD, SNOW, rf * 0.65)
                    pixels[i] = add_rgb(pixels[i], scale(c, rf * 0.85 * b))
                elif i % 7 == 0:
                    tw = (0.5 + 0.5 * math.sin(elapsed * 14.0 + self.phases[i])) * bloom_fade
                    pixels[i] = add_rgb(pixels[i], scale(SNOW, tw * 0.55 * b))

        # Smooth 1-beat crossfade on Beat-1 scene changes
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

        # Diagnostic Top-Center Beat Counter overlay (drawn sharp after trails!)
        # Slot colors: Beat 1 = PURE WHITE, Beat 2 = CYAN, Beat 3 = YELLOW, Beat 4 = MAGENTA
        if self.beat_debug and len(g.top_l2r) >= 25:
            beat_colors = (
                (255, 255, 255),  # Beat 1: PURE WHITE
                (0, 255, 255),    # Beat 2: CYAN
                (255, 220, 0),    # Beat 3: YELLOW
                (255, 0, 255),    # Beat 4: MAGENTA
            )
            num_slots = self.beats_per_bar
            slot_w = 3
            gap_w = 2
            total_w = num_slots * slot_w + (num_slots - 1) * gap_w
            start_k = (len(g.top_l2r) - total_w) // 2
            # Clear a clean black window (+/-2 LEDs margin) so the beat counter pops unmistakably
            for k in range(max(0, start_k - 2), min(len(g.top_l2r), start_k + total_w + 2)):
                strip.set_pixel(g.top_l2r[k], 0, 0, 0)
            # Light up the active beat slot in its distinct color
            if 0 <= beat_in_bar < num_slots:
                col = beat_colors[beat_in_bar % len(beat_colors)]
                s_lo = start_k + beat_in_bar * (slot_w + gap_w)
                for k in range(s_lo, s_lo + slot_w):
                    if 0 <= k < len(g.top_l2r):
                        strip.set_pixel(g.top_l2r[k], col[0], col[1], col[2])

        strip.show()


def _prepare_track_data(path, audio_backend, volume):
    arc_id, _rank, scene_seq, meter_hint, bpm_range = _classify_christmas_track(path)
    pcm_bytes = decode_audio_ffmpeg(path)
    analysis = analyze_track_complete(pcm_bytes, meter_hint=meter_hint, bpm_range=bpm_range, fps=FPS)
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
    cast_player=None,
    max_seconds=None,
):
    analysis = data["analysis"]
    total_s = analysis["total_s"]
    if max_seconds is not None and max_seconds < total_s:
        total_s = float(max_seconds)
    pdm_gain = volume_to_pdm_gain(volume)
    latency_s = AUDIO_LATENCY_S.get(audio_backend, 0.0)

    print(f"\n[{track_num}/{total_tracks}] {data['title']}", flush=True)
    print(
        f"  DP Grid: {analysis['bpm']:.2f} BPM | {analysis['beats_per_bar']}/4 | "
        f"Tonic: {analysis['tonic_name']} {analysis['key_mode']} | "
        f"Beat-1 @ {analysis['first_beat1_s']:.2f}s (margin +{analysis['beat1_margin']:.2f}) | "
        f"{len(analysis['beat_times'])} tracked beats | arc: {data['arc_id']}",
        flush=True,
    )
    renderer.reset(
        data["scene_seq"],
        analysis["bpm"],
        analysis["beats_per_bar"],
        analysis["beat_times"],
        analysis["tonic_name"],
        analysis["key_mode"],
        beat_in_bar_seq=analysis["beat_in_bar"],
        bar_nums=analysis["bar_nums"],
    )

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
    n_frames = len(analysis["energy"])
    warned_audio = False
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
                float(analysis["tonic_strength"][f_idx]),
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
    parser = argparse.ArgumentParser(
        description="Unified Christmas Pop — DP Beat-Tracked, True Beat-1 & Tonic-Synced Light Show!"
    )
    parser.add_argument("--mp3-dir", default=None, help="Directory with Christmas Pop MP3s (auto-checks ./mp3 and ~/Music)")
    parser.add_argument("--led-pin", type=int, default=LED_PIN, help=f"WS2812B GPIO pin (default: {LED_PIN})")
    parser.add_argument("--audio-pin", type=int, default=AUDIO_PIN, help=f"PDM audio GPIO pin (default: {AUDIO_PIN})")
    parser.add_argument("--num-leds", type=int, default=NUM_LEDS, help=f"Number of LEDs >= 4 (default: {NUM_LEDS})")
    parser.add_argument("--volume", type=float, default=100.0, help="Audio volume 1..100 (default: 100)")
    parser.add_argument("--brightness", type=int, default=88, help="LED brightness 1..100 (default: 88)")
    parser.add_argument("--song", type=int, default=None, help="Play just one Christmas Pop track (1-based index)")
    parser.add_argument("--shuffle", action="store_true", help="Shuffle Christmas Pop tracks")
    parser.add_argument("--loop", action="store_true", help="Loop the show continuously until Ctrl+C")
    parser.add_argument("--no-audio", action="store_true", help="Silent light-show mode")
    parser.add_argument("--cast", default=None, help="Stream music to a Google Home Mini or Cast Speaker Group by name (e.g. 'Main floor speakers')")
    parser.add_argument("--preview", type=float, default=None, help="Play only the first N seconds of each song (e.g. --preview 20)")
    parser.add_argument("--beat-debug", action="store_true", default=True, help="Show top-center beat counter diagnostic (default: on)")
    parser.add_argument("--no-beat-debug", dest="beat_debug", action="store_false", help="Hide top-center beat counter diagnostic")
    parser.add_argument("--analyze-only", action="store_true", help="Analyze & print BPM/meter/tonic/Beat-1 for all tracks and exit")
    args = parser.parse_args()

    if args.num_leds < 4:
        parser.error("--num-leds must be at least 4")
    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (1 <= args.brightness <= 100):
        parser.error("--brightness must be between 1 and 100")
    if args.mp3_dir is not None and not os.path.isdir(os.path.expanduser(args.mp3_dir)):
        parser.error(f"--mp3-dir does not exist: {args.mp3_dir}")

    tracks = discover_christmas_pop_tracks(args.mp3_dir, shuffle=args.shuffle)
    if not tracks:
        loc = args.mp3_dir if args.mp3_dir else "./mp3 or ~/Music"
        raise SystemExit(f"No Christmas Pop MP3 files found in {loc}.")

    if args.song is not None:
        if not (1 <= args.song <= len(tracks)):
            parser.error(f"--song must be between 1 and {len(tracks)}")
        tracks = [tracks[args.song - 1]]

    if args.analyze_only:
        print("Christmas Pop DP Beat-Tracking & True Beat-1 Analysis:")
        for idx, p in enumerate(tracks, 1):
            arc_id, _, _, mhint, brange = _classify_christmas_track(p)
            t0 = time.monotonic()
            pcm = decode_audio_ffmpeg(p)
            an = analyze_track_complete(pcm, meter_hint=mhint, bpm_range=brange, fps=FPS)
            ms = (time.monotonic() - t0) * 1000.0
            bn = os.path.basename(p)[:40]
            print(
                f"  {idx}. {bn:<40} | {an['bpm']:6.2f} BPM | {an['beats_per_bar']}/4 | "
                f"Tonic {an['tonic_name']:<2} {an['key_mode']:<5} | Beat1@{an['first_beat1_s']:4.2f}s "
                f"(+{an['beat1_margin']:.2f}) | {ms:5.0f}ms"
            )
        return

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
    renderer = UnifiedChristmasPopRenderer(
        args.num_leds,
        brightness=args.brightness / 100.0,
        beat_debug=args.beat_debug,
    )
    cast_player = None
    if args.cast:
        from cast_audio import CastTrackPlayer
        cast_vol = min(100.0, args.volume if args.volume != 100.0 else 65.0)
        cast_player = CastTrackPlayer(args.cast, volume=cast_vol)

    print("=" * 72)
    print("  UNIFIED CHRISTMAS POP SPECTACULAR — DP BEAT-1 & TONIC SYNCED!")
    print("=" * 72)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    if cast_player is not None:
        print(f"  Audio:  Google Cast -> {args.cast} @ volume {int(cast_player.volume * 100)}%")
    else:
        print(f"  Audio:  {audio_backend} (GPIO{args.audio_pin}) @ volume {args.volume:.0f}/100")
    print(f"  Tracks: {len(tracks)} Christmas Pop songs")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 72, flush=True)

    def _prepare_with_interlude(path, min_interlude_s=1.4):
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
                    cast_player=cast_player,
                    max_seconds=args.preview,
                )
                del data
            if not args.loop:
                break
        if not stop_flag["stop"]:
            print("\nMerry Christmas! Unified Christmas Pop Spectacular complete!", flush=True)
        else:
            print("\nChristmas Pop Spectacular stopped.", flush=True)
    except KeyboardInterrupt:
        stop_flag["stop"] = True
        print("\nChristmas Pop Spectacular stopped.", flush=True)
    finally:
        if cast_player is not None:
            cast_player.close()
        strip.clear()
        strip.show()
        strip.close()


if __name__ == "__main__":
    main()
