#!/usr/bin/env python3
"""SUPER CHRISTMAS SPECTACULAR — 300+ Multi-Genre Holiday Jukebox & 4-Sided Window Show!

Discovers all Christmas/holiday MP3s across ./mp3 and ~/Music (Crooners, Jazz,
Rock, Soul/Motown, Country, Modern Pop, Trans-Siberian Orchestra, Pentatonix,
and more), automatically selects genre-matched 4-sided window choreography, and
runs the full DP Beat-1 + Viterbi HMM + 4096-pt Tonic Resolution engine!

Live Queue & Skip support (used by the Web Control UI at :8080):
  - Checks `--queue-file` before every track so songs queued from the Web UI
    play immediately next!
  - Handles `SIGUSR1` to cleanly skip the current song and jump straight to
    the next queued (or shuffled) song!

Examples:
  python3 super_christmas_spectacular.py --shuffle --loop
  python3 super_christmas_spectacular.py --cast "Main floor speakers" --volume 65 --shuffle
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

from audio_light_show import FPS, collect_tracks
from christmas_pop_spectacular import (
    AUDIO_PIN,
    GPIO_PDM_BIN,
    PDM_BIN,
    UnifiedChristmasPopRenderer,
    _default_mp3_dirs,
    _prepare_track_data,
    play_prepared_track,
)
from first_led_red import (
    GPIO_PIN as LED_PIN,
    HAS_RP1_PIO,
    NUM_LEDS,
    WS2812BStrip,
)

DEFAULT_QUEUE_FILE = (
    "/run/led-web/queue.json" if os.path.isdir("/run/led-web") else "/tmp/led_web_queue.json"
)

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


def discover_super_tracks(mp3_dir=None, shuffle=True):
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
    """Atomically pop the first existing audio path from the JSON queue file, or return None."""
    if not queue_file or not os.path.isfile(queue_file):
        return None
    try:
        with open(queue_file, "r", encoding="utf-8") as f:
            items = json.load(f)
        if not isinstance(items, list) or not items:
            return None
        chosen = None
        remaining = []
        for idx, p in enumerate(items):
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


def _prepare_super_track(path, audio_backend, volume):
    import numpy as np
    from audio_light_show import analyze_audio, decode_audio_ffmpeg
    from christmas_pop_spectacular import analyze_track_complete

    arc_id, scene_seq, meter_hint, bpm_range = classify_super_track(path)
    pcm_bytes = decode_audio_ffmpeg(path)

    # Check persistent beat_cache.json for pre-verified DP Beat-1 & Tonic grid!
    cached = None
    cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "beat_cache.json")
    if os.path.isfile(cache_path):
        try:
            key = f"{os.path.basename(path)}::{os.stat(path).st_size}"
            with open(cache_path, "r", encoding="utf-8") as cf:
                cached = json.load(cf).get(key)
        except (OSError, json.JSONDecodeError):
            cached = None

    if cached is not None:
        basic = analyze_audio(pcm_bytes, fps=FPS)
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
    parser.add_argument("--queue-file", default=DEFAULT_QUEUE_FILE, help="JSON queue file for 'Play Next' song requests")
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
        # SIGUSR1 skips only the current song and advances cleanly to the next queued/shuffled track!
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
    print("  SUPER CHRISTMAS SPECTACULAR — MULTI-GENRE DP BEAT-1 JUKEBOX!")
    print("=" * 72)
    print(f"  LEDs:    GPIO{args.led_pin} x {args.num_leds} @ {args.brightness}% (12A current cap)")
    print(f"  Audio:   {'Google Cast -> ' + args.cast if cast_player else audio_backend} @ volume {args.volume:.0f}/100")
    print(f"  Library: {len(tracks)} Christmas songs across all genres")
    print("=" * 72, flush=True)

    def _prepare_with_interlude(path, min_s=1.2):
        res = {"data": None, "err": None}

        def _w():
            try:
                res["data"] = _prepare_super_track(path, audio_backend, args.volume)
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
    try:
        while not app_stop["stop"]:
            # Always prioritize user-queued songs from the Web UI!
            queued = pop_next_queued_song(args.queue_file)
            if queued is not None:
                path = queued
            else:
                if cursor >= len(tracks):
                    if not args.loop:
                        break
                    if args.shuffle:
                        random.shuffle(tracks)
                    cursor = 0
                path = tracks[cursor]
                cursor += 1

            played += 1
            track_stop["stop"] = False
            data = _prepare_with_interlude(path, min_s=0.6 if played == 1 else 1.4)
            if data is None or app_stop["stop"]:
                continue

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
        strip.clear()
        strip.show()
        strip.close()
        print("\nSuper Christmas Spectacular stopped.", flush=True)


if __name__ == "__main__":
    main()
