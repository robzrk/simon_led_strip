#!/usr/bin/env python3
"""Real-Audio (MP3/WAV/M4A) Beat-Reactive 4-Sided Window Light Show!

Plays any real audio file(s) or folder of songs through:
  - Pi Zero 2 W: 1.92 MHz hardware PCM PDM on GPIO 21 (pin 40) via ./gpio_pdm_audio
  - Pi 5:        4.0 MHz RP1 PIO DMA PDM on GPIO 18 via ./pio_pdm_audio
  - Fallback:    PipeWire (pw-play) or ALSA (aplay)

While driving all 277 WS2812B window LEDs in real-time sync with the actual
music's bass, vocals/mids, highs, and beat onsets across 6 rotating 4-sided
window scenes!

Examples:
  python3 audio_light_show.py ~/Music/superkitties_theme.mp3
  python3 audio_light_show.py ~/Music/superkitties/ --theme superkitties --loop
  python3 audio_light_show.py ~/Music/christmas/ --theme christmas --shuffle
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

from first_led_red import (
    GPIO_PIN as LED_PIN,
    HAS_RP1_PIO,
    NUM_LEDS,
    WS2812BStrip,
    get_window_geometry,
)

SAMPLE_RATE = 22050
FPS = 45
AUDIO_PIN = 18 if HAS_RP1_PIO else 21  # Pi 5: GPIO18 (pin 12); Pi Zero 2 W: GPIO21 (pin 40)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PDM_BIN = os.path.join(SCRIPT_DIR, "pio_pdm_audio")
GPIO_PDM_BIN = os.path.join(SCRIPT_DIR, "gpio_pdm_audio")

AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".opus", ".wma")

OFF = (0, 0, 0)
WHITE = (235, 240, 255)

THEMES = {
    "superkitties": [
        (255, 10, 125),   # Ginny: hot pink
        (255, 185, 0),    # Sparks: electric yellow
        (255, 62, 0),     # Buddy: bright orange
        (0, 235, 195),    # Bitsy: turquoise-teal
    ],
    "christmas": [
        (255, 0, 0),      # Ruby red
        (0, 215, 45),     # Emerald green
        (255, 145, 10),   # Warm gold
        (40, 165, 255),   # Ice blue
    ],
    "party": [
        (255, 0, 140),    # Neon magenta
        (0, 240, 255),    # Cyan
        (60, 255, 20),    # Lime
        (165, 0, 255),    # Electric purple
    ],
    "rainbow": [
        (255, 0, 0),
        (255, 150, 0),
        (0, 230, 50),
        (0, 110, 255),
    ],
}


def scale(rgb, factor):
    if factor <= 0.0:
        return OFF
    if factor >= 1.0:
        return rgb
    return (
        int(rgb[0] * factor),
        int(rgb[1] * factor),
        int(rgb[2] * factor),
    )


def lerp(c1, c2, t):
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def add_rgb(c1, c2):
    return (
        min(255, c1[0] + c2[0]),
        min(255, c1[1] + c2[1]),
        min(255, c1[2] + c2[2]),
    )


def volume_to_pdm_gain(volume):
    v = max(1.0, min(100.0, float(volume)))
    return 0.04 * ((0.62 / 0.04) ** ((v - 1.0) / 99.0))


def collect_tracks(paths, shuffle=False):
    tracks = []
    for p in paths:
        p = os.path.expanduser(p)
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for name in sorted(files):
                    if name.lower().endswith(AUDIO_EXTS):
                        tracks.append(os.path.join(root, name))
        elif os.path.isfile(p):
            tracks.append(p)
        else:
            print(f"Warning: path not found: {p}", file=sys.stderr)
    if shuffle:
        random.shuffle(tracks)
    return tracks


def decode_audio_ffmpeg(path):
    """Decode any audio file to 22,050 Hz 16-bit signed mono PCM using ffmpeg."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required (install with: sudo apt install ffmpeg)")
    cmd = [
        "ffmpeg",
        "-v", "error",
        "-i", path,
        "-ac", "1",
        "-ar", str(SAMPLE_RATE),
        "-f", "s16le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0 or not res.stdout:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg failed on {path}: {err}")
    return res.stdout


def analyze_audio(pcm_bytes, fps=FPS):
    """Precompute per-frame bass, mid, high, overall energy, and beat onsets."""
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
    total_s = len(samples) / float(SAMPLE_RATE)
    hop = max(1, int(round(SAMPLE_RATE / float(fps))))
    n_fft = 1024
    num_frames = max(1, len(samples) // hop)

    freqs = np.fft.rfftfreq(n_fft, d=1.0 / SAMPLE_RATE)
    bass_mask = (freqs >= 35.0) & (freqs < 230.0)
    mid_mask = (freqs >= 230.0) & (freqs < 1800.0)
    high_mask = (freqs >= 1800.0) & (freqs < 8500.0)
    window = np.hanning(n_fft).astype(np.float32)

    bass = np.zeros(num_frames, dtype=np.float32)
    mid = np.zeros(num_frames, dtype=np.float32)
    high = np.zeros(num_frames, dtype=np.float32)
    rms = np.zeros(num_frames, dtype=np.float32)

    padded = np.pad(samples, (0, n_fft), mode="constant")
    for f in range(num_frames):
        s0 = f * hop
        chunk = padded[s0 : s0 + n_fft]
        rms[f] = float(np.sqrt(np.mean(chunk[:hop] ** 2)))
        spec = np.abs(np.fft.rfft(chunk * window))
        bass[f] = float(np.mean(spec[bass_mask])) if np.any(bass_mask) else 0.0
        mid[f] = float(np.mean(spec[mid_mask])) if np.any(mid_mask) else 0.0
        high[f] = float(np.mean(spec[high_mask])) if np.any(high_mask) else 0.0

    # Normalize each band using its 95th percentile so quiet & loud songs both pop
    def _norm(arr):
        p95 = float(np.percentile(arr, 95)) if len(arr) else 1.0
        if p95 < 1e-6:
            return np.zeros_like(arr)
        return np.clip(arr / p95, 0.0, 1.25)

    bass = _norm(bass)
    mid = _norm(mid)
    high = _norm(high)
    energy = _norm(rms)

    # Beat onset detection: bass+energy spike above local 0.45s moving average
    win_frames = max(3, int(round(0.45 * fps)))
    kernel = np.ones(win_frames, dtype=np.float32) / float(win_frames)
    flux = 0.65 * bass + 0.35 * energy
    local_avg = np.convolve(flux, kernel, mode="same")
    beats = np.zeros(num_frames, dtype=np.bool_)
    cooldown = max(4, int(round(0.22 * fps)))
    last_beat = -cooldown
    for f in range(1, num_frames):
        if (
            f - last_beat >= cooldown
            and flux[f] > 0.32
            and flux[f] > local_avg[f] * 1.28
            and flux[f] >= flux[f - 1]
        ):
            beats[f] = True
            last_beat = f

    return {
        "bass": bass,
        "mid": mid,
        "high": high,
        "energy": energy,
        "beats": beats,
        "fps": fps,
        "total_s": total_s,
    }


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


class WindowBeatRenderer:
    """6 rotating 4-sided window scenes driven by live audio FFT + beat onsets."""

    SCENES = (
        "squad_sides",
        "window_eq",
        "corner_nova",
        "radar_pulse",
        "vertical_fireworks",
        "diagonal_wave",
    )

    def __init__(self, num_leds, palette, brightness=0.85):
        self.num_leds = num_leds
        self.geom = get_window_geometry(num_leds)
        self.palette = list(palette)
        self.brightness = brightness
        self.rng = random.Random()
        self.trail = [[0.0, 0.0, 0.0] for _ in range(num_leds)]
        self.beat_count = 0
        self.beat_flash = 0.0
        self.angle_phase = 0.0
        self.peak_l = 0.0
        self.peak_r = 0.0
        self.waves = []
        self.rockets = []

    def reset(self):
        self.trail = [[0.0, 0.0, 0.0] for _ in range(self.num_leds)]
        self.beat_count = 0
        self.beat_flash = 0.0
        self.angle_phase = 0.0
        self.peak_l = 0.0
        self.peak_r = 0.0
        self.waves = []
        self.rockets = []

    def render(self, strip, elapsed, dt, bass, mid, high, energy, is_beat):
        n = self.num_leds
        g = self.geom
        pal = self.palette
        b = self.brightness

        if is_beat:
            self.beat_count += 1
            self.beat_flash = 1.0
            self.waves.append({"r": 0.0, "col": pal[self.beat_count % len(pal)]})
            if len(self.waves) > 4:
                self.waves.pop(0)
            self.rockets.append({
                "side": self.beat_count % 2,
                "pos": 0.0,
                "col": pal[self.beat_count % len(pal)],
            })
            if len(self.rockets) > 6:
                self.rockets.pop(0)
        else:
            self.beat_flash = max(0.0, self.beat_flash - dt * 4.5)

        scene = self.SCENES[int(elapsed // 16.0) % len(self.SCENES)]
        pixels = [OFF] * n
        decay = 0.72

        if scene == "squad_sides":
            # 4 theme colors (e.g. Ginny, Sparks, Buddy, Bitsy) rotate clockwise around the 4 sides on every beat!
            rot = self.beat_count % 4
            lvl = 0.25 + 0.65 * min(1.0, 0.55 * bass + 0.45 * energy) + 0.25 * self.beat_flash
            lvl = min(1.0, lvl)
            for i in range(n):
                col = pal[(g.side_of[i] + rot) % len(pal)]
                shimmer = 0.75 + 0.25 * math.sin(g.side_pos[i] * 10.0 - elapsed * 8.0)
                c = lerp(col, WHITE, 0.28 * self.beat_flash)
                pixels[i] = scale(c, lvl * shimmer * b)
            if high > 0.55:
                for _ in range(int(high * 14)):
                    idx = self.rng.randrange(n)
                    pixels[idx] = scale(WHITE, min(1.0, high) * b)

        elif scene == "window_eq":
            # Bass floor on Bottom, twin vertical VU columns up Left & Right, overflow across Top!
            decay = 0.62
            lvl_l = min(1.0, 0.12 + 0.88 * (0.55 * bass + 0.45 * mid))
            lvl_r = min(1.0, 0.12 + 0.88 * (0.55 * mid + 0.45 * high))
            self.peak_l = max(lvl_l, self.peak_l - dt * 0.55)
            self.peak_r = max(lvl_r, self.peak_r - dt * 0.55)

            bot_col = pal[self.beat_count % len(pal)]
            for idx in g.bottom_l2r:
                pixels[idx] = scale(bot_col, min(1.0, 0.2 + 0.8 * bass) * b)

            for s_idx, (rail, lvl, pk) in enumerate((
                (g.left_b2t, lvl_l, self.peak_l),
                (g.right_b2t, lvl_r, self.peak_r),
            )):
                rlen = len(rail)
                reach = int(round(lvl * rlen))
                for k in range(reach):
                    c = pal[(s_idx * 2 + (k * 2) // max(1, rlen)) % len(pal)]
                    pixels[rail[k]] = scale(c, (0.5 + 0.5 * (k / max(1, rlen))) * b)
                pk_i = min(rlen - 1, int(round(pk * (rlen - 1))))
                for d in range(min(3, rlen - pk_i)):
                    pixels[rail[pk_i + d]] = scale(WHITE, b)

            if energy > 0.72:
                top_reach = int(round(((energy - 0.72) / 0.28) * (len(g.top) // 2)))
                top_c = pal[(self.beat_count + 1) % len(pal)]
                for k in range(min(top_reach, len(g.top) // 2)):
                    pixels[g.top[k]] = scale(top_c, b)
                    pixels[g.top[len(g.top) - 1 - k]] = scale(top_c, b)

        elif scene == "corner_nova":
            # Beat-triggered shockwaves blasting out of all 4 window corners along every side!
            decay = 0.78
            base_c = pal[(self.beat_count + 2) % len(pal)]
            for i in range(n):
                pixels[i] = scale(base_c, (0.10 + 0.22 * mid) * b)
            alive = []
            for w in self.waves:
                w["r"] += dt * 1.9
                if w["r"] < 1.35:
                    alive.append(w)
                    fade = max(0.0, 1.0 - w["r"] / 1.35)
                    for i in range(n):
                        d = abs(g.corner_dist[i] - w["r"])
                        if d < 0.22:
                            f = (1.0 - d / 0.22) * fade
                            c = lerp(w["col"], WHITE, f * 0.45)
                            pixels[i] = add_rgb(pixels[i], scale(c, f * b))
            self.waves = alive

        elif scene == "radar_pulse":
            # Dual 2D searchlight beams spinning around the window, surging on beats!
            decay = 0.76
            self.angle_phase = (self.angle_phase + dt * (2.2 + 4.5 * energy)) % (2.0 * math.pi)
            c1 = pal[self.beat_count % len(pal)]
            c2 = pal[(self.beat_count + 2) % len(pal)]
            for i in range(n):
                diff = abs(g.angle[i] - self.angle_phase)
                if diff > math.pi:
                    diff = 2.0 * math.pi - diff
                f1 = max(0.0, math.cos(min(math.pi * 0.5, diff * 2.2))) ** 2.2
                opp = abs(math.pi - diff)
                f2 = max(0.0, math.cos(min(math.pi * 0.5, opp * 2.2))) ** 2.2
                if f1 > 0.04:
                    pixels[i] = add_rgb(pixels[i], scale(lerp(c1, WHITE, self.beat_flash * 0.35), f1 * b))
                if f2 > 0.04:
                    pixels[i] = add_rgb(pixels[i], scale(c2, f2 * (0.65 + 0.35 * bass) * b))

        elif scene == "vertical_fireworks":
            # Beat rockets shoot UP Left & Right sides and explode across the Top!
            decay = 0.80
            for idx in g.bottom_l2r:
                pixels[idx] = scale(pal[0], (0.18 + 0.65 * bass) * b)
            alive = []
            for rk in self.rockets:
                rk["pos"] += dt * 1.65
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
                        if (k + self.beat_count) % 3 == 0:
                            pixels[idx] = add_rgb(
                                pixels[idx],
                                scale(lerp(rk["col"], WHITE, fade * 0.5), fade * b),
                            )
            self.rockets = alive

        else:  # diagonal_wave
            # Smooth 2D diagonal spectrum wave surging with bass & highs
            decay = 0.74
            for i in range(n):
                p = (g.x[i] * 0.25 + g.y[i] * 0.30 - elapsed * 0.45) % 1.0
                idx0 = int(p * len(pal)) % len(pal)
                idx1 = (idx0 + 1) % len(pal)
                frac = (p * len(pal)) - int(p * len(pal))
                col = lerp(pal[idx0], pal[idx1], frac)
                lvl = min(1.0, 0.22 + 0.58 * energy + 0.35 * self.beat_flash)
                pixels[i] = scale(lerp(col, WHITE, 0.25 * high), lvl * b)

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


def play_track(strip, renderer, path, track_num, total_tracks, audio_backend, audio_pin, volume, stop_flag):
    title = os.path.splitext(os.path.basename(path))[0]
    print(f"\n[{track_num}/{total_tracks}] Decoding & analyzing: {title}...", flush=True)
    pcm_bytes = decode_audio_ffmpeg(path)
    analysis = analyze_audio(pcm_bytes, fps=FPS)
    total_s = analysis["total_s"]
    pdm_gain = volume_to_pdm_gain(volume)

    # Scale PCM volume for pw-play / aplay
    play_bytes = pcm_bytes
    if audio_backend in ("pw-play", "aplay") and volume < 99.5:
        arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
        arr *= max(0.01, min(1.0, volume / 100.0))
        play_bytes = np.clip(arr, -32768, 32767).astype("<i2").tobytes()

    print(f"  Playing ({total_s:.1f}s) with 4-sided beat-reactive window lights!", flush=True)
    renderer.reset()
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
        description="Play real MP3/WAV/M4A songs with 4-sided beat-reactive window LEDs."
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="One or more audio files (MP3/WAV/M4A/FLAC/OGG) or folders of audio files",
    )
    parser.add_argument(
        "--theme",
        choices=list(THEMES.keys()),
        default="superkitties",
        help="Color theme for the light show (default: superkitties)",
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
        "--brightness", type=int, default=85, help="LED brightness 10..100 (default: 85)"
    )
    parser.add_argument("--shuffle", action="store_true", help="Shuffle track order")
    parser.add_argument("--loop", action="store_true", help="Loop playlist until Ctrl+C")
    parser.add_argument("--no-audio", action="store_true", help="Run lights silently without audio")
    args = parser.parse_args()

    tracks = collect_tracks(args.paths, shuffle=args.shuffle)
    if not tracks:
        raise SystemExit("No audio files found in the provided path(s).")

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
    renderer = WindowBeatRenderer(
        args.num_leds,
        palette=THEMES[args.theme],
        brightness=args.brightness / 100.0,
    )

    print("=" * 68)
    print(f"  REAL-AUDIO 4-SIDED WINDOW LIGHT SHOW (theme: {args.theme})")
    print("=" * 68)
    print(f"  LEDs:   GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:  {audio_backend} (pin {args.audio_pin}) @ volume {args.volume:.0f}/100")
    print(f"  Tracks: {len(tracks)} file(s)")
    print("  Press Ctrl+C anytime to stop.")
    print("=" * 68, flush=True)

    try:
        while not stop_flag["stop"]:
            for idx, path in enumerate(tracks, 1):
                if stop_flag["stop"]:
                    break
                play_track(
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
            if not args.loop:
                break
    except KeyboardInterrupt:
        stop_flag["stop"] = True
    finally:
        strip.clear()
        strip.show()
        strip.close()
        print("\nLight show stopped.", flush=True)


if __name__ == "__main__":
    main()
