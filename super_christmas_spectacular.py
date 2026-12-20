#!/usr/bin/env python3
"""SUPER CHRISTMAS SPECTACULAR — 300+ Multi-Genre Holiday Jukebox & 4-Sided Window Show!

Fast zero-dead-air architecture for Raspberry Pi Zero 2 W:
  - Loads `beat_cache.json` ONCE at startup into RAM (337 pre-verified DP Beat-1
    & Tonic grids — zero JSON re-parsing between songs!).
  - Uses chunked 2D vectorized STFT (`_analyze_bands_fast`) — ~8x faster than
    per-frame Python FFT loops!
  - Background-prefetches the NEXT song during the current song so transitions
    have virtually ZERO dead air!
  - Live Web UI queue (`--queue-file`) + instant `SIGUSR1` Skip support +
    Google Home Mini / Cast Speaker Group streaming (`--cast`).
"""

import argparse
import json
import os
import random
import shutil
import signal
import sys
import threading
import time

import numpy as np

from audio_light_show import FPS, SAMPLE_RATE, collect_tracks, decode_audio_ffmpeg
from christmas_pop_spectacular import (
    AUDIO_PIN,
    GPIO_PDM_BIN,
    PDM_BIN,
    UnifiedChristmasPopRenderer,
    _default_mp3_dirs,
    analyze_track_complete,
    play_prepared_track,
)
from first_led_red import (
    GPIO_PIN as LED_PIN,
    HAS_RP1_PIO,
    NUM_LEDS,
    WS2812BStrip,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(SCRIPT_DIR, "beat_cache.json")
BLACKLIST_PATH = os.path.join(SCRIPT_DIR, "blacklist.json")
RUN_DIR = "/run/led-web" if os.path.isdir("/run/led-web") else "/tmp"
CURRENT_SONG_FILE = os.path.join(RUN_DIR, "current_song.json" if RUN_DIR == "/run/led-web" else "led_web_current_song.json")
DEFAULT_QUEUE_FILE = os.path.join(RUN_DIR, "queue.json" if RUN_DIR == "/run/led-web" else "led_web_queue.json")

EXCLUDE_KEYWORDS = (
    "superkitties",
    "superkitty",
    "super kitty",
    "willa",
    "oopsie kitty",
    "paws out",
    "su-purr",
    "mario",
    "bowser",
    "peaches",
    "starman",
    "better burglar",
    "it starts with a seed",
    "compilation",
    "playlist intro",
)

# Precomputed FFT constants for ultra-fast vectorized band analysis
_N_FFT = 1024
_WIN = np.hanning(_N_FFT).astype(np.float32)
_FREQS = np.fft.rfftfreq(_N_FFT, d=1.0 / SAMPLE_RATE)
_BASS_M = (_FREQS >= 35.0) & (_FREQS < 230.0)
_MID_M = (_FREQS >= 230.0) & (_FREQS < 1800.0)
_HIGH_M = (_FREQS >= 1800.0) & (_FREQS < 8500.0)


def _analyze_bands_fast(pcm_bytes, fps=FPS):
    """Chunked 2D vectorized 45 FPS band FFT (~8x faster than Python-loop analyze_audio)."""
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
    total_s = len(samples) / float(SAMPLE_RATE)
    hop = max(1, int(round(SAMPLE_RATE / float(fps))))
    num_frames = max(1, len(samples) // hop)
    padded = np.pad(samples, (_N_FFT // 2, _N_FFT // 2), mode="constant")
    stride = padded.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        padded, shape=(num_frames, _N_FFT), strides=(hop * stride, stride)
    )

    bass = np.zeros(num_frames, dtype=np.float32)
    mid = np.zeros(num_frames, dtype=np.float32)
    high = np.zeros(num_frames, dtype=np.float32)
    rms = np.zeros(num_frames, dtype=np.float32)

    for s0 in range(0, num_frames, 1024):
        s1 = min(num_frames, s0 + 1024)
        blk = frames[s0:s1]
        rms[s0:s1] = np.sqrt(np.mean(blk[:, :hop] ** 2, axis=1))
        spec = np.abs(np.fft.rfft(blk * _WIN, axis=1))
        bass[s0:s1] = np.mean(spec[:, _BASS_M], axis=1)
        mid[s0:s1] = np.mean(spec[:, _MID_M], axis=1)
        high[s0:s1] = np.mean(spec[:, _HIGH_M], axis=1)

    def _norm01(arr):
        p95 = float(np.percentile(arr, 95)) if len(arr) else 1.0
        return np.clip(arr / p95, 0.0, 1.0) if p95 > 1e-6 else np.zeros_like(arr)

    bass = _norm01(bass)
    mid = _norm01(mid)
    high = _norm01(high)
    energy = _norm01(rms)

    win_f = max(3, int(round(0.45 * fps)))
    kernel = np.ones(win_f, dtype=np.float32) / float(win_f)
    onset = 0.65 * bass + 0.35 * energy
    local_avg = np.convolve(onset, kernel, mode="same")
    beats = np.zeros(num_frames, dtype=np.bool_)
    cooldown = max(4, int(round(0.22 * fps)))
    last_b = -cooldown
    for f in range(1, num_frames):
        if (
            f - last_b >= cooldown
            and onset[f] > 0.30
            and onset[f] > local_avg[f] * 1.25
            and onset[f] >= onset[f - 1]
        ):
            beats[f] = True
            last_b = f

    return {
        "bass": bass,
        "mid": mid,
        "high": high,
        "energy": energy,
        "beats": beats,
        "fps": fps,
        "total_s": total_s,
    }


def _load_beat_cache():
    if not os.path.isfile(CACHE_PATH):
        return {}
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as cf:
            data = json.load(cf)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def classify_super_track(path):
    """Genre-aware choreography selector for any Christmas song in the 300+ library."""
    name = os.path.basename(path).lower()
    if any(k in name for k in ("andy williams", "most wonderful time")):
        return ("grand_sway", ("phrase_build_sym", "holly_jolly_garland", "waltz_carousel", "cathedral_chimes"), 4, (62.0, 76.0))
    if any(k in name for k in ("silent night", "o holy night", "happy xmas", "war is over", "first noel", "away in a manger", "what child is this")):
        return ("cathedral_waltz", ("waltz_carousel", "cathedral_chimes", "phrase_build_sym", "holly_jolly_garland"), 3, None)
    if any(k in name for k in ("trans-siberian", "sarajevo", "wizards", "carol of the bells", "canon", "run rudolph", "springsteen", "squier", "queen", "rock")):
        return ("epic_rock", ("phrase_build_corners", "grand_choir_finale", "sleigh_bell_eq", "candy_cane_beat"), 4, None)
    if any(k in name for k in ("vince guaraldi", "charlie brown", "linus", "bill evans", "ella fitzgerald", "sinatra", "nat king cole", "bing crosby", "dean martin", "bubl", "perry como")):
        return ("classic_jazz_crooner", ("c9_beat_twinkle", "holly_jolly_garland", "cathedral_chimes", "phrase_build_sym"), 4, None)
    if any(k in name for k in ("stevie wonder", "donny hathaway", "jackson 5", "temptations", "boyz ii men", "naturally 7", "jill scott", "pj morton", "otis redding", "soul", "ghetto")):
        return ("motown_soul", ("phrase_build_cw", "sleigh_bell_eq", "holly_jolly_garland", "grand_choir_finale"), 4, None)
    if any(k in name for k in ("blake shelton", "alan jackson", "dolly parton", "kacey musgraves", "george strait", "honky tonk", "oklahoma", "country", "reindeer", "dominick")):
        return ("country_festive", ("holly_jolly_garland", "phrase_build_cw", "candy_cane_beat", "c9_beat_twinkle"), 4, None)
    if any(k in name for k in ("snowman", "let it snow", "winter wonderland", "frosty", "cold outside", "white christmas")):
        return ("winter_wonderland", ("snowman_blizzard", "phrase_build_corners", "cathedral_chimes", "sleigh_bell_eq"), 4, None)
    if any(k in name for k in ("mccartney", "wonderful christmastime", "mariah", "ariana", "taylor swift", "sabrina", "kelly clarkson", "pentatonix", "abba", "alessia", "feliz")):
        return ("pop_showstopper", ("phrase_build_cw", "synth_bell_bouncy", "sleigh_bell_eq", "grand_choir_finale"), 4, None)
    return ("holiday_super", ("phrase_build_cw", "c9_beat_twinkle", "phrase_build_sym", "grand_choir_finale"), None, None)


def load_blacklist():
    if not os.path.isfile(BLACKLIST_PATH):
        return set()
    try:
        with open(BLACKLIST_PATH, "r", encoding="utf-8") as f:
            items = json.load(f)
        return set(items) if isinstance(items, list) else set()
    except (OSError, json.JSONDecodeError):
        return set()


def _write_current_song(path, title, analysis=None):
    try:
        payload = {"path": path, "title": title, "filename": os.path.basename(path)}
        if analysis:
            payload["bpm"] = analysis.get("bpm")
            payload["beats_per_bar"] = analysis.get("beats_per_bar")
            payload["beat1_margin"] = analysis.get("beat1_margin")
            payload["tonic"] = f"{analysis.get('tonic_name', '')} {analysis.get('key_mode', '')}".strip()
        tmp = CURRENT_SONG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, CURRENT_SONG_FILE)
    except OSError:
        pass


def discover_super_tracks(mp3_dir=None, shuffle=True):
    candidates = [mp3_dir] if mp3_dir else list(_default_mp3_dirs())
    bl = load_blacklist()
    seen = set()
    tracks = []
    for d in candidates:
        if d and os.path.isdir(d):
            for p in collect_tracks([d], shuffle=False):
                real = os.path.realpath(p)
                if real in seen:
                    continue
                base = os.path.basename(p)
                if base in bl:
                    continue
                bn = base.lower()
                if any(ex in bn for ex in EXCLUDE_KEYWORDS):
                    continue
                seen.add(real)
                tracks.append(p)
    if shuffle:
        random.shuffle(tracks)
    else:
        tracks.sort(key=lambda p: os.path.basename(p).lower())
    return tracks


def pop_next_queued_song(queue_file):
    if not queue_file or not os.path.isfile(queue_file):
        return None
    try:
        with open(queue_file, "r", encoding="utf-8") as f:
            items = json.load(f)
        if not isinstance(items, list) or not items:
            return None
        chosen = None
        remaining = []
        for p in items:
            if chosen is None and isinstance(p, str) and os.path.isfile(p):
                chosen = p
            elif chosen is not None:
                remaining.append(p)
        tmp = queue_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(remaining, f)
        os.replace(tmp, queue_file)
        return chosen
    except (OSError, json.JSONDecodeError):
        return None


def _prepare_super_track(path, audio_backend, volume, beat_cache):
    arc_id, scene_seq, meter_hint, bpm_range = classify_super_track(path)
    pcm_bytes = decode_audio_ffmpeg(path)

    key = f"{os.path.basename(path)}::{os.stat(path).st_size}"
    cached = beat_cache.get(key)
    if cached is not None:
        basic = _analyze_bands_fast(pcm_bytes, fps=FPS)
        analysis = {
            **basic,
            "beat_times": cached["beat_times"],
            "beat_in_bar": cached["beat_in_bar"],
            "bar_nums": cached["bar_nums"],
            "beat1_margin": cached["beat1_margin"],
            "first_beat1_s": cached["first_beat1_s"],
            "tonic_name": cached["tonic_name"],
            "key_mode": cached["key_mode"],
            "tonic_strength": basic["energy"],
            "bpm": cached["bpm"],
            "beats_per_bar": cached["beats_per_bar"],
        }
    else:
        analysis = analyze_track_complete(pcm_bytes, meter_hint=meter_hint, bpm_range=bpm_range, fps=FPS)

    # When casting to Google Home, Cast streams the MP3 file directly — free PCM RAM right away!
    if audio_backend == "cast":
        play_bytes = b""
        del pcm_bytes
    elif audio_backend in ("pw-play", "aplay") and volume < 99.5:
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


def main():
    parser = argparse.ArgumentParser(
        description="Super Christmas Spectacular — 300+ Multi-Genre Holiday Jukebox & 4-Sided Window Show!"
    )
    parser.add_argument("--mp3-dir", default=None)
    parser.add_argument("--led-pin", type=int, default=LED_PIN)
    parser.add_argument("--audio-pin", type=int, default=AUDIO_PIN)
    parser.add_argument("--num-leds", type=int, default=NUM_LEDS)
    parser.add_argument("--volume", type=float, default=100.0)
    parser.add_argument("--brightness", type=int, default=88)
    parser.add_argument("--shuffle", action="store_true", default=True)
    parser.add_argument("--no-shuffle", dest="shuffle", action="store_false")
    parser.add_argument("--loop", action="store_true", default=True)
    parser.add_argument("--no-loop", dest="loop", action="store_false")
    parser.add_argument("--no-audio", action="store_true")
    parser.add_argument("--cast", default=None, help="Google Home Mini / Cast Speaker Group name")
    parser.add_argument("--preview", type=float, default=None)
    parser.add_argument("--queue-file", default=DEFAULT_QUEUE_FILE)
    args = parser.parse_args()

    if args.num_leds < 4:
        parser.error("--num-leds must be at least 4")
    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if not (1 <= args.brightness <= 100):
        parser.error("--brightness must be between 1 and 100")

    tracks = discover_super_tracks(args.mp3_dir, shuffle=args.shuffle)
    if not tracks:
        raise SystemExit("No Christmas MP3 files found in ./mp3 or ~/Music.")

    beat_cache = _load_beat_cache()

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

    app_stop = {"stop": False}
    track_stop = {"stop": False}

    def _on_term(signum, frame):
        app_stop["stop"] = True
        track_stop["stop"] = True

    def _on_skip(signum, frame):
        track_stop["stop"] = True

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    signal.signal(signal.SIGUSR1, _on_skip)

    strip = WS2812BStrip(pin=args.led_pin, num_leds=args.num_leds)
    renderer = UnifiedChristmasPopRenderer(args.num_leds, brightness=args.brightness / 100.0)
    cast_player = None
    if args.cast:
        from cast_audio import CastTrackPlayer
        cast_player = CastTrackPlayer(args.cast, volume=args.volume if args.volume != 100.0 else 65.0)

    print("=" * 72)
    print("  SUPER CHRISTMAS SPECTACULAR — ZERO-GAP DP BEAT-1 JUKEBOX!")
    print("=" * 72)
    print(f"  LEDs:    GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:   {'Google Cast -> ' + args.cast if cast_player else audio_backend} @ volume {args.volume:.0f}/100")
    print(f"  Library: {len(tracks)} Christmas songs ({len(beat_cache)} pre-analyzed in RAM cache)")
    print("=" * 72, flush=True)

    def _prepare_with_interlude(path, min_s=0.35):
        res = {"data": None, "err": None}

        def _w():
            try:
                res["data"] = _prepare_super_track(path, audio_backend, args.volume, beat_cache)
            except Exception as exc:
                res["err"] = exc

        th = threading.Thread(target=_w, daemon=True)
        th.start()
        t0 = time.monotonic()
        while not app_stop["stop"] and (th.is_alive() or (time.monotonic() - t0) < min_s):
            el = time.monotonic() - t0
            renderer.render_interlude(strip, el, max(min_s, el + 0.1))
            time.sleep(0.02)
        th.join(timeout=0.5)
        if res["err"] is not None:
            print(f"  Skipping {os.path.basename(path)}: {res['err']}", file=sys.stderr, flush=True)
            return None
        return res["data"]

    played = 0
    cursor = 0
    prefetch_path = None
    prefetch_box = None
    prefetch_thread = None

    def _peek_next_default_path():
        nonlocal cursor
        bl = load_blacklist()
        for _ in range(len(tracks) + 1):
            if cursor >= len(tracks):
                if not args.loop:
                    return None
                if args.shuffle:
                    random.shuffle(tracks)
                cursor = 0
            p = tracks[cursor]
            cursor += 1
            if os.path.basename(p) not in bl:
                return p
        return None

    def _start_prefetch(path):
        nonlocal prefetch_path, prefetch_box, prefetch_thread
        if not path:
            prefetch_path, prefetch_box, prefetch_thread = None, None, None
            return
        box = {"data": None, "err": None}

        def _w():
            try:
                # Delay 1.5s so current song's Cast/audio startup gets 100% CPU first!
                time.sleep(1.5)
                if not app_stop["stop"]:
                    box["data"] = _prepare_super_track(path, audio_backend, args.volume, beat_cache)
            except Exception as exc:
                box["err"] = exc

        th = threading.Thread(target=_w, daemon=True)
        prefetch_path, prefetch_box, prefetch_thread = path, box, th
        th.start()

    try:
        while not app_stop["stop"]:
            # 1. Check if the user queued a song from the Web UI!
            queued = pop_next_queued_song(args.queue_file)
            data = None
            if queued is not None:
                if prefetch_path == queued and prefetch_thread is not None:
                    while not app_stop["stop"] and prefetch_thread.is_alive():
                        renderer.render_interlude(strip, 0.4, 1.0)
                        time.sleep(0.02)
                    data = prefetch_box["data"]
                    prefetch_path, prefetch_box, prefetch_thread = None, None, None
                else:
                    data = _prepare_with_interlude(queued, min_s=0.25)
            elif prefetch_thread is not None:
                # Use the already-prefetched next song — ZERO dead air!
                t_wait = time.monotonic()
                while not app_stop["stop"] and prefetch_thread.is_alive():
                    renderer.render_interlude(strip, time.monotonic() - t_wait, 1.0)
                    time.sleep(0.02)
                if prefetch_box["err"] is not None:
                    print(f"  Skipping {os.path.basename(prefetch_path)}: {prefetch_box['err']}", file=sys.stderr, flush=True)
                    data = None
                else:
                    data = prefetch_box["data"]
                prefetch_path, prefetch_box, prefetch_thread = None, None, None
            else:
                first_path = _peek_next_default_path()
                if first_path is None:
                    break
                data = _prepare_with_interlude(first_path, min_s=0.35)

            if data is None or app_stop["stop"]:
                continue

            # Skip if this song was blacklisted while prefetching
            if os.path.basename(data["path"]) in load_blacklist():
                del data
                continue

            # 2. Immediately begin prefetching the NEXT song in the background while THIS song plays!
            next_default = _peek_next_default_path()
            if next_default is not None:
                _start_prefetch(next_default)

            played += 1
            track_stop["stop"] = False
            _write_current_song(data["path"], data["title"], data.get("analysis"))
            play_prepared_track(
                strip,
                renderer,
                data,
                played,
                len(tracks),
                audio_backend,
                args.audio_pin,
                args.volume,
                track_stop,
                cast_player=cast_player,
                max_seconds=args.preview,
            )
            del data
    except KeyboardInterrupt:
        app_stop["stop"] = True
    finally:
        if cast_player is not None:
            cast_player.close()
        try:
            if os.path.isfile(CURRENT_SONG_FILE):
                os.remove(CURRENT_SONG_FILE)
        except OSError:
            pass
        strip.clear()
        strip.show()
        strip.close()
        print("\nSuper Christmas Spectacular stopped.", flush=True)


if __name__ == "__main__":
    main()
