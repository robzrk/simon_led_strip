#!/usr/bin/env python3
"""Batch Beat-1, Tempo, Meter & Tonic Analyzer + Persistent Cache Builder.

Analyzes every audio file in ~/Music and ./mp3 using the Ellis DP Beat Tracker
+ 4-Cue Harmonic-Change Viterbi HMM Beat-1 Finder + 4096-pt Chroma Tonic Key
detector, saving verified Beat-1 grids to `beat_cache.json` and writing a full
confidence audit report to `/tmp/beat_audit_report.txt`.

Once cached, `super_christmas_spectacular.py` and `christmas_pop_spectacular.py`
skip the heavy DP Beat-1 search and start songs in ~1 second!

Usage:
  python3 analyze_library.py              # analyze all uncached songs (2 workers)
  python3 analyze_library.py --workers 1  # single-worker low-RAM mode
  python3 analyze_library.py --force      # re-analyze all songs
"""

import argparse
import concurrent.futures
import gc
import json
import os
import sys
import time

from audio_light_show import FPS, collect_tracks, decode_audio_ffmpeg
from christmas_pop_spectacular import _default_mp3_dirs, analyze_track_complete
from super_christmas_spectacular import classify_super_track

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(SCRIPT_DIR, "beat_cache.json")
REPORT_PATH = "/tmp/beat_audit_report.txt"


def cache_key_for(path):
    st = os.stat(path)
    return f"{os.path.basename(path)}::{st.st_size}"


def load_cache(cache_path=CACHE_PATH):
    if not os.path.isfile(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_cache(cache, cache_path=CACHE_PATH):
    tmp = cache_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    os.replace(tmp, cache_path)


def _analyze_one(path):
    key = cache_key_for(path)
    arc_id, _seq, meter_hint, bpm_range = classify_super_track(path)
    t0 = time.monotonic()
    pcm = decode_audio_ffmpeg(path)
    an = analyze_track_complete(pcm, meter_hint=meter_hint, bpm_range=bpm_range, fps=FPS)
    elapsed_s = time.monotonic() - t0
    entry = {
        "title": os.path.splitext(os.path.basename(path))[0],
        "arc_id": arc_id,
        "bpm": an["bpm"],
        "beats_per_bar": an["beats_per_bar"],
        "tonic_name": an["tonic_name"],
        "key_mode": an["key_mode"],
        "first_beat1_s": round(an["first_beat1_s"], 3),
        "beat1_margin": round(an["beat1_margin"], 3),
        "total_s": round(an["total_s"], 2),
        "beat_times": [round(x, 3) for x in an["beat_times"]],
        "beat_in_bar": an["beat_in_bar"],
        "bar_nums": an["bar_nums"],
    }
    return key, entry, elapsed_s


def main():
    parser = argparse.ArgumentParser(description="Batch Beat-1 analyzer & cache builder.")
    parser.add_argument("--workers", type=int, default=2, help="Parallel worker processes (default: 2 for 512MB Pi Zero 2 W)")
    parser.add_argument("--force", action="store_true", help="Re-analyze songs already in beat_cache.json")
    parser.add_argument("--limit", type=int, default=None, help="Analyze at most N songs (for testing)")
    args = parser.parse_args()

    seen = set()
    tracks = []
    for d in _default_mp3_dirs():
        if d and os.path.isdir(d):
            for p in collect_tracks([d], shuffle=False):
                real = os.path.realpath(p)
                if real not in seen:
                    seen.add(real)
                    tracks.append(p)
    tracks.sort(key=lambda p: os.path.basename(p).lower())

    cache = {} if args.force else load_cache()
    todo = [
        p for p in tracks
        if cache_key_for(p) not in cache
        and "compilation" not in os.path.basename(p).lower()
        and os.path.getsize(p) <= 10 * 1024 * 1024
    ]
    if args.limit is not None:
        todo = todo[: args.limit]

    print(f"Library: {len(tracks)} total tracks | {len(cache)} cached | {len(todo)} to analyze (workers={args.workers})", flush=True)

    errors = []
    done = 0
    t_start = time.monotonic()

    if todo:
        if args.workers <= 1:
            # In-process mode: half the RAM footprint on a 512MB Pi Zero 2 W!
            for p in todo:
                done += 1
                try:
                    key, entry, sec = _analyze_one(p)
                    cache[key] = entry
                    flag = " [LOW-MARGIN]" if entry["beat1_margin"] < 0.08 else ""
                    print(
                        f"  [{done}/{len(todo)}] {entry['title'][:42]:<42} | "
                        f"{entry['bpm']:6.2f} BPM | {entry['beats_per_bar']}/4 | "
                        f"{entry['tonic_name']:<2} {entry['key_mode']:<5} | "
                        f"B1@{entry['first_beat1_s']:4.2f}s (+{entry['beat1_margin']:.2f}){flag} ({sec:.1f}s)",
                        flush=True,
                    )
                    if done % 10 == 0:
                        save_cache(cache)
                except Exception as exc:
                    errors.append((os.path.basename(p), str(exc)))
                    print(f"  [{done}/{len(todo)}] ERROR {os.path.basename(p)}: {exc}", file=sys.stderr, flush=True)
                gc.collect()
        else:
            with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
                futs = {pool.submit(_analyze_one, p): p for p in todo}
                for fut in concurrent.futures.as_completed(futs):
                    p = futs[fut]
                    done += 1
                    try:
                        key, entry, sec = fut.result()
                        cache[key] = entry
                        flag = " [LOW-MARGIN]" if entry["beat1_margin"] < 0.08 else ""
                        print(
                            f"  [{done}/{len(todo)}] {entry['title'][:42]:<42} | "
                            f"{entry['bpm']:6.2f} BPM | {entry['beats_per_bar']}/4 | "
                            f"{entry['tonic_name']:<2} {entry['key_mode']:<5} | "
                            f"B1@{entry['first_beat1_s']:4.2f}s (+{entry['beat1_margin']:.2f}){flag} ({sec:.1f}s)",
                            flush=True,
                        )
                        if done % 10 == 0:
                            save_cache(cache)
                    except Exception as exc:
                        errors.append((os.path.basename(p), str(exc)))
                        print(f"  [{done}/{len(todo)}] ERROR {os.path.basename(p)}: {exc}", file=sys.stderr, flush=True)

        save_cache(cache)

    # Write summary audit report
    entries = list(cache.values())
    low_margin = [e for e in entries if e.get("beat1_margin", 0.0) < 0.08]
    waltzes = [e for e in entries if e.get("beats_per_bar") == 3]
    avg_margin = (
        sum(e.get("beat1_margin", 0.0) for e in entries) / max(1, len(entries))
    )
    elapsed_min = (time.monotonic() - t_start) / 60.0

    lines = [
        f"Beat-1 Library Audit Report ({len(entries)} analyzed songs, {len(errors)} errors, {elapsed_min:.1f} min)",
        f"  Average Beat-1 confidence margin : +{avg_margin:.3f}",
        f"  Meter breakdown                  : {len(entries) - len(waltzes)} in 4/4, {len(waltzes)} in 3/4",
        f"  Low-margin (< +0.08) tracks      : {len(low_margin)}",
        "",
        "Low-margin tracks (candidate for manual meter/BPM hint if any sound off):",
    ]
    for e in sorted(low_margin, key=lambda x: x.get("beat1_margin", 0.0)):
        lines.append(
            f"  - {e['title'][:52]:<52} | {e['bpm']:6.2f} BPM | {e['beats_per_bar']}/4 | margin +{e['beat1_margin']:.3f}"
        )
    if errors:
        lines.append("")
        lines.append("Errors:")
        for name, err in errors:
            lines.append(f"  - {name}: {err}")

    with open(REPORT_PATH, "w", encoding="utf-8") as rf:
        rf.write("\n".join(lines) + "\n")

    print(f"\nDone! Saved {len(entries)} tracks to {CACHE_PATH} and report to {REPORT_PATH}.", flush=True)


if __name__ == "__main__":
    main()
