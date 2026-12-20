#!/usr/bin/env python3
"""Simple mobile-friendly Web UI to control the 4-sided window LEDs, spectaculars & Song Queue!

Features:
  - Start / Stop / View Status of `holiday-window.service` (daily sunset->12a)
  - Choose Audio Output: Pi Speaker (GPIO 21) OR any Google Home Mini / Cast Speaker Group!
  - One-tap Play / Shuffle / Skip / Stop for any spectacular:
      * Super Christmas Spectacular (300+ multi-genre Christmas songs + live queue!)
      * Christmas Pop Spectacular
      * Christmas Classic Synth
      * SuperKitties Spectacular
      * Willa (Su-Purr Wild!) Spectacular
      * Super Mario Bros. Spectacular
  - Live Song Search across all available MP3s in ~/Music & ./mp3 with
    "Play Next" and "+ Queue" buttons + "Up Next" queue viewer!
"""

import argparse
import html
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
HOLIDAY_SERVICE = "holiday-window.service"
RUN_DIR = "/run/led-web" if os.path.isdir("/run/led-web") else "/tmp"
SHOW_LOG = os.path.join(RUN_DIR, "show.log" if RUN_DIR == "/run/led-web" else "led_web_show.log")
QUEUE_FILE = os.path.join(RUN_DIR, "queue.json" if RUN_DIR == "/run/led-web" else "led_web_queue.json")
CURRENT_SONG_FILE = os.path.join(RUN_DIR, "current_song.json" if RUN_DIR == "/run/led-web" else "led_web_current_song.json")
BEAT_DEBUG_FLAG = os.path.join(RUN_DIR, "beat_debug" if RUN_DIR == "/run/led-web" else "led_web_beat_debug")
BLACKLIST_FILE = os.path.join(SCRIPT_DIR, "blacklist.json")
FLAGGED_FILE = os.path.join(SCRIPT_DIR, "flagged_songs.json")
AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".opus")

SHOWS = {
    "super_christmas": {
        "title": "Super Christmas Spectacular",
        "subtitle": "300+ multi-genre Christmas songs (Rock, Jazz, Soul, Country, Pop, TSO) + Live Queue!",
        "script": "super_christmas_spectacular.py",
        "accent": "#c62828",
        "supports_shuffle": True,
        "supports_cast": True,
        "supports_queue": True,
    },
    "christmas_pop": {
        "title": "Christmas Pop Spectacular",
        "subtitle": "Top Christmas Pop hits (DP Beat-1, 3/4 & 4/4 meter, phrase & tonic synced)",
        "script": "christmas_pop_spectacular.py",
        "accent": "#e53935",
        "supports_shuffle": True,
        "supports_cast": True,
    },
    "christmas_classic": {
        "title": "Christmas Classic Synth",
        "subtitle": "8 synthesized Christmas classics",
        "script": "christmas_spectacular.py",
        "accent": "#2e7d32",
        "supports_shuffle": False,
        "supports_cast": False,
    },
    "superkitties": {
        "title": "SuperKitties Spectacular",
        "subtitle": "Real SuperKitties MP3s with DP Beat-1 4-Kitty window choreography",
        "script": "superkitties_spectacular.py",
        "accent": "#ec407a",
        "supports_shuffle": True,
        "supports_cast": True,
    },
    "willa": {
        "title": "Willa Su-Purr Wild Spectacular",
        "subtitle": "Willa MP3s with DP Beat-1, meter & tonic locked jungle/glam lights",
        "script": "willa_spectacular.py",
        "accent": "#8e24aa",
        "supports_shuffle": True,
        "supports_cast": True,
    },
    "mario": {
        "title": "Super Mario Bros. Spectacular",
        "subtitle": "Overworld, Underground, Starman & Bowser Peaches (DP Beat-1 synced!)",
        "script": "mario_spectacular.py",
        "accent": "#f57c00",
        "supports_shuffle": True,
        "supports_cast": True,
    },
}


def _music_dirs():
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
    return dirs


def read_blacklist():
    if not os.path.isfile(BLACKLIST_FILE):
        return []
    try:
        with open(BLACKLIST_FILE, "r", encoding="utf-8") as f:
            items = json.load(f)
        return sorted(set(str(x) for x in items)) if isinstance(items, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def write_blacklist(items):
    tmp = BLACKLIST_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sorted(set(items)), f, indent=2)
    os.replace(tmp, BLACKLIST_FILE)


def read_flagged():
    if not os.path.isfile(FLAGGED_FILE):
        return []
    try:
        with open(FLAGGED_FILE, "r", encoding="utf-8") as f:
            items = json.load(f)
        return items if isinstance(items, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def write_flagged(items):
    tmp = FLAGGED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)
    os.replace(tmp, FLAGGED_FILE)


def list_all_songs(query=""):
    """Return sorted list of available non-blacklisted audio files matching `query`."""
    q = (query or "").strip().lower()
    bl = set(read_blacklist())
    seen = set()
    songs = []
    for d in _music_dirs():
        if not os.path.isdir(d):
            continue
        for root, _dirs, files in os.walk(d):
            for name in files:
                if not name.lower().endswith(AUDIO_EXTS):
                    continue
                if name in bl:
                    continue
                full = os.path.realpath(os.path.join(root, name))
                if full in seen:
                    continue
                seen.add(full)
                title = os.path.splitext(name)[0]
                if not q or q in title.lower():
                    songs.append({"path": full, "title": title})
    songs.sort(key=lambda s: s["title"].lower())
    return songs


class ShowController:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.active_show_id = None

    def _run_systemctl(self, *args):
        cmd = ["systemctl", *args]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd]
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)

    def holiday_status(self):
        try:
            res = self._run_systemctl("is-active", HOLIDAY_SERVICE)
            return res.stdout.strip() or "unknown"
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    def _read_queue_locked(self):
        if not os.path.isfile(QUEUE_FILE):
            return []
        try:
            with open(QUEUE_FILE, "r", encoding="utf-8") as f:
                items = json.load(f)
            return [p for p in items if isinstance(p, str) and os.path.isfile(p)]
        except (OSError, json.JSONDecodeError):
            return []

    def _write_queue_locked(self, items):
        qdir = os.path.dirname(QUEUE_FILE)
        if qdir and not os.path.isdir(qdir):
            os.makedirs(qdir, exist_ok=True)
        tmp = QUEUE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f)
        os.replace(tmp, QUEUE_FILE)

    def enqueue_song(self, path, play_next=False, cast_device=None, volume=None):
        real = os.path.realpath(path)
        allowed = any(real.startswith(os.path.realpath(d) + os.sep) for d in _music_dirs() if os.path.isdir(d))
        if not allowed or not os.path.isfile(real):
            raise ValueError("Invalid song path")
        auto_start = False
        with self.lock:
            items = self._read_queue_locked()
            if play_next:
                items.insert(0, real)
            else:
                items.append(real)
            self._write_queue_locked(items)
            # If no queue-capable show is running yet, auto-start Super Christmas Spectacular!
            if self.proc is None or self.proc.poll() is not None or self.active_show_id != "super_christmas":
                auto_start = play_next
        if auto_start:
            self.start_show("super_christmas", shuffle=True, loop=True, cast_device=cast_device, volume=volume)

    def clear_queue(self):
        with self.lock:
            self._write_queue_locked([])

    def _current_song_info(self):
        if not os.path.isfile(CURRENT_SONG_FILE):
            return None
        try:
            with open(CURRENT_SONG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def _send_skip_locked(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.kill(self.proc.pid, signal.SIGUSR1)
            except OSError:
                pass
        # Also signal any child python3 running super_christmas_spectacular.py
        subprocess.run(
            ["pkill", "-USR1", "-f", "python3.*super_christmas_spectacular.py"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def skip_current_song(self):
        with self.lock:
            self._send_skip_locked()

    def blacklist_current_and_skip(self):
        with self.lock:
            info = self._current_song_info()
            if not info or not info.get("filename"):
                raise RuntimeError("No song is currently playing to blacklist.")
            fname = str(info["filename"])
            bl = read_blacklist()
            if fname not in bl:
                bl.append(fname)
                write_blacklist(bl)
            # Remove from queue if also queued
            q = [p for p in self._read_queue_locked() if os.path.basename(p) != fname]
            self._write_queue_locked(q)
            self._send_skip_locked()
            return fname

    def unblacklist_song(self, filename):
        with self.lock:
            bl = [x for x in read_blacklist() if x != filename]
            write_blacklist(bl)

    def flag_current_song(self, issue="wrong_time_signature_or_beat"):
        with self.lock:
            info = self._current_song_info()
            if not info or not info.get("filename"):
                raise RuntimeError("No song is currently playing to flag.")
            fname = str(info["filename"])
            flagged = read_flagged()
            # Update existing entry or append new one
            entry = {
                "filename": fname,
                "title": info.get("title") or os.path.splitext(fname)[0],
                "bpm": info.get("bpm"),
                "beats_per_bar": info.get("beats_per_bar"),
                "beat1_margin": info.get("beat1_margin"),
                "tonic": info.get("tonic"),
                "issue": issue,
                "flagged_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            flagged = [x for x in flagged if x.get("filename") != fname]
            flagged.append(entry)
            write_flagged(flagged)
            return entry

    def unflag_song(self, filename):
        with self.lock:
            flagged = [x for x in read_flagged() if x.get("filename") != filename]
            write_flagged(flagged)

    def toggle_beat_debug(self):
        with self.lock:
            if os.path.exists(BEAT_DEBUG_FLAG):
                try:
                    os.remove(BEAT_DEBUG_FLAG)
                except OSError:
                    pass
                return False
            else:
                d = os.path.dirname(BEAT_DEBUG_FLAG)
                if d and not os.path.isdir(d):
                    os.makedirs(d, exist_ok=True)
                with open(BEAT_DEBUG_FLAG, "w", encoding="utf-8") as f:
                    f.write("1\n")
                return True

    def _kill_matching_and_wait(self, pattern, exact=False, timeout_s=3.0):
        pgrep_cmd = ["pgrep", "-x", pattern] if exact else ["pgrep", "-f", pattern]
        def _pids():
            res = subprocess.run(pgrep_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            out = []
            for tok in res.stdout.split():
                try:
                    pid = int(tok)
                    if pid != os.getpid():
                        out.append(pid)
                except ValueError:
                    pass
            return out
        pids = _pids()
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not _pids():
                return
            time.sleep(0.1)
        for pid in _pids():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def _stop_active_show_locked(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                except OSError:
                    self.proc.terminate()
                try:
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    except OSError:
                        self.proc.kill()
                    try:
                        self.proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
            self.proc = None
        self.active_show_id = None
        for meta in SHOWS.values():
            self._kill_matching_and_wait(f"python3.*{meta['script']}", exact=False, timeout_s=2.5)
        self._kill_matching_and_wait("gpio_pdm_audio", exact=True, timeout_s=1.0)
        self._kill_matching_and_wait("pio_pdm_audio", exact=True, timeout_s=1.0)

    def stop_all_shows(self):
        with self.lock:
            self._stop_active_show_locked()

    def start_holiday(self):
        with self.lock:
            self._stop_active_show_locked()
            res = self._run_systemctl("start", HOLIDAY_SERVICE)
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip() or f"Failed to start {HOLIDAY_SERVICE}")

    def stop_holiday(self):
        with self.lock:
            res = self._run_systemctl("stop", HOLIDAY_SERVICE)
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip() or f"Failed to stop {HOLIDAY_SERVICE}")

    def start_show(self, show_id, shuffle=False, loop=False, cast_device=None, volume=None):
        meta = SHOWS.get(show_id)
        if not meta:
            raise ValueError(f"Unknown show: {show_id}")
        script_path = os.path.join(SCRIPT_DIR, meta["script"])
        if not os.path.isfile(script_path):
            raise FileNotFoundError(f"Missing script: {script_path}")

        with self.lock:
            self._stop_active_show_locked()
            self._run_systemctl("stop", HOLIDAY_SERVICE)
            time.sleep(0.25)

            cmd = [sys.executable, "-u", script_path]
            if shuffle and meta.get("supports_shuffle"):
                cmd.append("--shuffle")
            if loop:
                cmd.append("--loop")
            if meta.get("supports_queue"):
                cmd.extend(["--queue-file", QUEUE_FILE])
            if cast_device and meta.get("supports_cast"):
                cmd.extend(["--cast", str(cast_device)])
            if volume is not None:
                try:
                    v = max(5, min(100, int(volume)))
                    cmd.extend(["--volume", str(v)])
                except (TypeError, ValueError):
                    pass

            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            log_dir = os.path.dirname(SHOW_LOG)
            if log_dir and not os.path.isdir(log_dir):
                os.makedirs(log_dir, exist_ok=True)
            with open(SHOW_LOG, "w", encoding="utf-8") as lf:
                self.proc = subprocess.Popen(
                    cmd,
                    cwd=SCRIPT_DIR,
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=env,
                )
            self.active_show_id = show_id

    def get_status(self):
        with self.lock:
            if self.proc is not None and self.proc.poll() is not None:
                self.proc = None
                self.active_show_id = None
            active_id = self.active_show_id
            active_title = SHOWS[active_id]["title"] if active_id in SHOWS else None
            queue = [os.path.splitext(os.path.basename(p))[0] for p in self._read_queue_locked()]
        holiday = self.holiday_status()
        recent_log = ""
        if os.path.isfile(SHOW_LOG):
            try:
                with open(SHOW_LOG, "r", encoding="utf-8", errors="replace") as f:
                    lines = [ln.strip() for ln in f.readlines() if ln.strip()]
                recent_log = "\n".join(lines[-5:])
            except OSError:
                pass
        cur = self._current_song_info() if active_id == "super_christmas" else None
        return {
            "holiday_service": holiday,
            "active_show_id": active_id,
            "active_show_title": active_title,
            "current_song": cur.get("title") if cur else None,
            "beat_debug": os.path.exists(BEAT_DEBUG_FLAG),
            "queue": queue,
            "blacklist": read_blacklist(),
            "flagged": read_flagged(),
            "recent_log": recent_log,
        }


CONTROLLER = ShowController()


def _render_html():
    cards = []
    for sid, meta in SHOWS.items():
        shuf_btn = (
            f"""<button class="btn secondary" onclick="api('/api/show/start', {{show:'{sid}', shuffle:true}})">Shuffle</button>"""
            if meta.get("supports_shuffle")
            else ""
        )
        cards.append(
            f"""
            <div class="card" style="border-left: 5px solid {meta['accent']}">
              <div class="card-head">
                <div>
                  <div class="card-title">{html.escape(meta['title'])}</div>
                  <div class="card-sub">{html.escape(meta['subtitle'])}</div>
                </div>
                <div class="btn-row">
                  <button class="btn play" onclick="api('/api/show/start', {{show:'{sid}'}})">Play</button>
                  {shuf_btn}
                </div>
              </div>
            </div>
            """
        )
    cards_html = "\n".join(cards)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Window LED Control</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f1420; color: #eef2ff; margin: 0; padding: 16px; }}
  .wrap {{ max-width: 720px; margin: 0 auto; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 12px; }}
  h2 {{ font-size: 1.1rem; margin: 18px 0 8px; color: #cbd5e1; }}
  .status-box {{ background: #1a2235; border-radius: 12px; padding: 14px 16px; margin-bottom: 14px; }}
  .row {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }}
  .badge {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 0.85rem; font-weight: 600; }}
  .on {{ background: #1b5e20; color: #b9f6ca; }}
  .off {{ background: #374151; color: #d1d5db; }}
  .card {{ background: #1a2235; border-radius: 12px; padding: 14px 16px; margin-bottom: 10px; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }}
  .card-title {{ font-weight: 700; font-size: 1.02rem; }}
  .card-sub {{ color: #94a3b8; font-size: 0.84rem; margin-top: 2px; }}
  .btn-row {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
  .btn {{ border: 0; border-radius: 8px; padding: 8px 13px; font-weight: 600; cursor: pointer; font-size: 0.88rem; }}
  .btn:disabled {{ opacity: 0.5; cursor: wait; }}
  .play {{ background: #2563eb; color: #fff; }}
  .start {{ background: #16a34a; color: #fff; }}
  .stop {{ background: #dc2626; color: #fff; }}
  .secondary {{ background: #334155; color: #e2e8f0; }}
  .btn:active {{ transform: scale(0.97); }}
  input[type=search], select {{ padding: 8px 11px; border-radius: 8px; background: #0b0f19; color: #eef2ff; border: 1px solid #334155; font-size: 0.92rem; }}
  input[type=search] {{ width: 100%; box-sizing: border-box; margin-bottom: 10px; }}
  .song-list {{ max-height: 290px; overflow-y: auto; border-top: 1px solid #263149; }}
  .song-item {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 7px 2px; border-bottom: 1px solid #1f293d; font-size: 0.88rem; }}
  .song-name {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }}
  .queue-item {{ font-size: 0.85rem; color: #fde68a; padding: 2px 0; }}
  pre {{ background: #0b0f19; color: #93c5fd; padding: 10px; border-radius: 8px; font-size: 0.78rem; overflow-x: auto; margin: 10px 0 0; min-height: 44px; white-space: pre-wrap; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Window LED Control</h1>

  <div class="status-box">
    <div class="row">
      <div>
        <strong>Holiday Window Service</strong> (Sunset &rarr; 12:00 AM)<br>
        Status: <span id="hol-badge" class="badge off">...</span>
      </div>
      <div class="btn-row">
        <button class="btn start" onclick="api('/api/holiday/start')">Start Service</button>
        <button class="btn stop" onclick="api('/api/holiday/stop')">Stop Service</button>
      </div>
    </div>
  </div>

  <div class="status-box">
    <div class="row">
      <div>
        <strong>Audio Output (Google Home Minis)</strong><br>
        <select id="cast-select" style="margin-top:6px;">
          <option value="">Pi Speaker (GPIO 21)</option>
        </select>
      </div>
      <div class="btn-row">
        <label style="font-size:0.85rem; color:#94a3b8;">Vol <input id="vol-range" type="range" min="15" max="100" value="65" style="vertical-align:middle; width:90px;"> <span id="vol-val">65</span>%</label>
        <button class="btn secondary" onclick="loadSpeakers()">Refresh</button>
      </div>
    </div>
  </div>

  <div class="status-box">
    <div class="row">
      <div>
        <strong>Now Playing:</strong> <span id="now-playing">None</span>
        <div id="cur-song" style="color:#93c5fd; font-size:0.88rem; margin-top:3px;"></div>
      </div>
      <div class="btn-row">
        <button class="btn play" onclick="api('/api/show/skip')">Skip</button>
        <button class="btn" style="background:#b45309; color:#fff;" onclick="api('/api/blacklist/current')">Blacklist &amp; Skip</button>
        <button class="btn" style="background:#7c3aed; color:#fff;" onclick="api('/api/flag/current')">Flag Beat/Meter</button>
        <button id="dbg-btn" class="btn secondary" onclick="api('/api/debug/toggle')">Beat Debug: OFF</button>
        <button class="btn stop" onclick="api('/api/show/stop')">Stop</button>
      </div>
    </div>
    <div id="queue-wrap" style="margin-top:8px; display:none;">
      <div class="row">
        <strong style="font-size:0.85rem; color:#fde68a;">Up Next Queue:</strong>
        <button class="btn secondary" style="padding:4px 9px; font-size:0.78rem;" onclick="api('/api/queue/clear')">Clear</button>
      </div>
      <div id="queue-list"></div>
    </div>
    <pre id="log-box">Ready.</pre>
  </div>

  <h2>Search &amp; Queue Next Song (<span id="song-count">...</span> available)</h2>
  <div class="status-box">
    <input id="song-search" type="search" placeholder="Search by artist or song title (e.g. Mariah, Sinatra, TSO, Mario, Willa)...">
    <div id="song-list" class="song-list">Loading library...</div>
  </div>

  <h2>Spectaculars</h2>
  {cards_html}

  <div id="flag-section" style="display:none;">
    <h2>Flagged Beat / Time Signature Issues (<span id="flag-count">0</span>)</h2>
    <div class="status-box" id="flag-list"></div>
  </div>

  <div id="bl-section" style="display:none;">
    <h2>Blacklisted Songs (<span id="bl-count">0</span>)</h2>
    <div class="status-box" id="bl-list"></div>
  </div>
</div>
<script>
let busy = false;
let searchTimer = null;
document.getElementById('vol-range').addEventListener('input', e => {{
  document.getElementById('vol-val').textContent = e.target.value;
}});
function setButtonsDisabled(flag) {{
  busy = flag;
  document.querySelectorAll('button.btn').forEach(b => b.disabled = flag);
}}
function applyStatus(s) {{
  const hb = document.getElementById('hol-badge');
  hb.textContent = s.holiday_service || 'unknown';
  hb.className = 'badge ' + (s.holiday_service === 'active' ? 'on' : 'off');
  document.getElementById('now-playing').textContent = s.active_show_title || 'None';
  document.getElementById('cur-song').textContent = s.current_song ? ('Track: ' + s.current_song) : '';
  const db = document.getElementById('dbg-btn');
  if (db) {{
    db.textContent = s.beat_debug ? 'Beat Debug: ON' : 'Beat Debug: OFF';
    db.style.background = s.beat_debug ? '#0284c7' : '#334155';
  }}
  if (s.recent_log) document.getElementById('log-box').textContent = s.recent_log;
  const blSec = document.getElementById('bl-section');
  const blList = document.getElementById('bl-list');
  const bl = s.blacklist || [];
  document.getElementById('bl-count').textContent = bl.length;
  if (bl.length > 0) {{
    blSec.style.display = 'block';
    blList.innerHTML = '';
    bl.forEach(fn => {{
      const row = document.createElement('div');
      row.className = 'song-item';
      const nm = document.createElement('div');
      nm.className = 'song-name';
      nm.textContent = fn.replace(/\\.[^.]+$/, '');
      const btn = document.createElement('button');
      btn.className = 'btn secondary';
      btn.style.padding = '4px 9px';
      btn.style.fontSize = '0.78rem';
      btn.textContent = 'Restore';
      btn.onclick = () => api('/api/blacklist/remove', {{filename: fn}});
      row.appendChild(nm);
      row.appendChild(btn);
      blList.appendChild(row);
    }});
  }} else {{
    blSec.style.display = 'none';
  }}
  const flSec = document.getElementById('flag-section');
  const flList = document.getElementById('flag-list');
  const fl = s.flagged || [];
  document.getElementById('flag-count').textContent = fl.length;
  if (fl.length > 0) {{
    flSec.style.display = 'block';
    flList.innerHTML = '';
    fl.forEach(item => {{
      const row = document.createElement('div');
      row.className = 'song-item';
      const nm = document.createElement('div');
      nm.className = 'song-name';
      const meta = (item.bpm ? item.bpm.toFixed(1) + ' BPM' : '') + (item.beats_per_bar ? ' | ' + item.beats_per_bar + '/4' : '');
      nm.textContent = item.title + (meta ? ' (' + meta + ')' : '');
      nm.title = nm.textContent;
      const btn = document.createElement('button');
      btn.className = 'btn secondary';
      btn.style.padding = '4px 9px';
      btn.style.fontSize = '0.78rem';
      btn.textContent = 'Clear';
      btn.onclick = () => api('/api/flag/remove', {{filename: item.filename}});
      row.appendChild(nm);
      row.appendChild(btn);
      flList.appendChild(row);
    }});
  }} else {{
    flSec.style.display = 'none';
  }}
  const qw = document.getElementById('queue-wrap');
  const ql = document.getElementById('queue-list');
  if (s.queue && s.queue.length > 0) {{
    qw.style.display = 'block';
    ql.innerHTML = '';
    s.queue.forEach((t, i) => {{
      const d = document.createElement('div');
      d.className = 'queue-item';
      d.textContent = (i + 1) + '. ' + t;
      ql.appendChild(d);
    }});
  }} else {{
    qw.style.display = 'none';
    ql.innerHTML = '';
  }}
}}
async function loadSpeakers() {{
  try {{
    const r = await fetch('/api/speakers');
    if (!r.ok) return;
    const data = await r.json();
    const sel = document.getElementById('cast-select');
    const prev = sel.value;
    sel.innerHTML = '<option value="">Pi Speaker (GPIO 21)</option>';
    (data.devices || []).forEach(d => {{
      const opt = document.createElement('option');
      opt.value = d.name;
      opt.textContent = d.name + (d.type === 'group' ? ' (Group)' : '');
      sel.appendChild(opt);
    }});
    if (prev) sel.value = prev;
  }} catch (e) {{}}
}}
async function searchSongs(q) {{
  try {{
    const r = await fetch('/api/songs?q=' + encodeURIComponent(q || ''));
    if (!r.ok) return;
    const data = await r.json();
    document.getElementById('song-count').textContent = data.total;
    const box = document.getElementById('song-list');
    box.innerHTML = '';
    if (!data.songs.length) {{
      box.textContent = 'No matching songs.';
      return;
    }}
    data.songs.slice(0, 60).forEach(s => {{
      const row = document.createElement('div');
      row.className = 'song-item';
      const nm = document.createElement('div');
      nm.className = 'song-name';
      nm.textContent = s.title;
      nm.title = s.title;
      const btns = document.createElement('div');
      btns.className = 'btn-row';
      const bNext = document.createElement('button');
      bNext.className = 'btn play';
      bNext.style.padding = '5px 9px';
      bNext.style.fontSize = '0.78rem';
      bNext.textContent = 'Play Next';
      bNext.onclick = () => api('/api/queue/add', {{path: s.path, play_next: true}});
      const bAdd = document.createElement('button');
      bAdd.className = 'btn secondary';
      bAdd.style.padding = '5px 9px';
      bAdd.style.fontSize = '0.78rem';
      bAdd.textContent = '+ Queue';
      bAdd.onclick = () => api('/api/queue/add', {{path: s.path, play_next: false}});
      btns.appendChild(bNext);
      btns.appendChild(bAdd);
      row.appendChild(nm);
      row.appendChild(btns);
      box.appendChild(row);
    }});
  }} catch (e) {{}}
}}
document.getElementById('song-search').addEventListener('input', e => {{
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => searchSongs(e.target.value), 160);
}});
async function refresh() {{
  if (busy) return;
  try {{
    const r = await fetch('/api/status');
    if (r.ok) applyStatus(await r.json());
  }} catch (e) {{}}
}}
async function api(url, body) {{
  if (busy) return;
  setButtonsDisabled(true);
  try {{
    const payload = Object.assign({{}}, body || {{}});
    if (url === '/api/show/start' || url === '/api/queue/add') {{
      const spk = document.getElementById('cast-select').value;
      if (spk) {{
        payload.cast = spk;
        payload.volume = parseInt(document.getElementById('vol-range').value, 10);
      }}
    }}
    const r = await fetch(url, {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(payload)
    }});
    const data = await r.json();
    if (!r.ok || data.ok === false) {{
      document.getElementById('log-box').textContent = 'Error: ' + (data.error || r.statusText);
    }} else {{
      applyStatus(data);
    }}
  }} catch (e) {{
    document.getElementById('log-box').textContent = 'Network error: ' + e;
  }} finally {{
    setButtonsDisabled(false);
  }}
}}
loadSpeakers();
searchSongs('');
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


class ControlHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write(f"[web_control] {self.address_string()} - {fmt % args}\n")

    def _send_json(self, obj, code=200):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path in ("/", "/index.html"):
            page = _render_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
        elif parsed.path == "/api/status":
            self._send_json(CONTROLLER.get_status())
        elif parsed.path == "/api/songs":
            qs = urllib.parse.parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            songs = list_all_songs(q)
            self._send_json({"ok": True, "total": len(songs), "songs": songs})
        elif parsed.path == "/api/speakers":
            try:
                from cast_audio import list_cast_devices
                self._send_json({"ok": True, "devices": list_cast_devices(timeout=4.0)})
            except Exception as exc:
                self._send_json({"ok": False, "devices": [], "error": str(exc)})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send_json({"ok": False, "error": "Content-Type must be application/json"}, 415)
            return

        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._send_json({"ok": False, "error": "Invalid Content-Length"}, 400)
            return
        if length < 0 or length > 8192:
            self._send_json({"ok": False, "error": "Content-Length out of range"}, 400)
            return

        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"ok": False, "error": "Invalid JSON body"}, 400)
            return

        try:
            if self.path == "/api/holiday/start":
                CONTROLLER.start_holiday()
            elif self.path == "/api/holiday/stop":
                CONTROLLER.stop_holiday()
            elif self.path == "/api/show/stop":
                CONTROLLER.stop_all_shows()
            elif self.path == "/api/show/skip":
                CONTROLLER.skip_current_song()
            elif self.path == "/api/blacklist/current":
                CONTROLLER.blacklist_current_and_skip()
            elif self.path == "/api/blacklist/remove":
                CONTROLLER.unblacklist_song(body.get("filename", ""))
            elif self.path == "/api/flag/current":
                CONTROLLER.flag_current_song()
            elif self.path == "/api/flag/remove":
                CONTROLLER.unflag_song(body.get("filename", ""))
            elif self.path == "/api/debug/toggle":
                CONTROLLER.toggle_beat_debug()
            elif self.path == "/api/queue/add":
                CONTROLLER.enqueue_song(
                    body.get("path", ""),
                    play_next=bool(body.get("play_next", False)),
                    cast_device=body.get("cast") or None,
                    volume=body.get("volume"),
                )
            elif self.path == "/api/queue/clear":
                CONTROLLER.clear_queue()
            elif self.path == "/api/show/start":
                CONTROLLER.start_show(
                    body.get("show", ""),
                    shuffle=bool(body.get("shuffle", False)),
                    loop=bool(body.get("loop", False)),
                    cast_device=body.get("cast") or None,
                    volume=body.get("volume"),
                )
            else:
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            self._send_json({"ok": True, **CONTROLLER.get_status()})
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)


def main():
    parser = argparse.ArgumentParser(description="Simple Web UI for Window LEDs, Spectaculars & Song Queue.")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), ControlHandler)

    def _on_sig(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    print(f"LED Web Control listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        CONTROLLER.stop_all_shows()
        server.server_close()


if __name__ == "__main__":
    main()
