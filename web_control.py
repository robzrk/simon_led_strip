#!/usr/bin/env python3
"""Simple mobile-friendly Web UI to control the 4-sided window LEDs & spectaculars.

Features:
  - Start / Stop / View Status of `holiday-window.service` (daily sunset->12a)
  - One-tap Play / Shuffle / Stop for any spectacular:
      * Christmas Pop Spectacular (All MP3s, beat/meter/tonic synced)
      * Christmas Classic Synth (8 synthesized Christmas classics)
      * SuperKitties Spectacular
      * Willa (Su-Purr Wild!) Spectacular
      * Super Mario Bros. Spectacular
  - Cleanly stops & waits for GPIO 18 / audio release before launching any show.
  - Uses only Python stdlib (`http.server`) — tiny RAM footprint for Pi Zero 2 W.

Run:
  python3 web_control.py --port 8080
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
HOLIDAY_SERVICE = "holiday-window.service"
SHOW_LOG = "/run/led-web/show.log" if os.path.isdir("/run/led-web") else "/tmp/led_web_show.log"

SHOWS = {
    "christmas_pop": {
        "title": "Christmas Pop Spectacular",
        "subtitle": "All Christmas Pop MP3s (beat, 3/4 & 4/4 meter, phrase & tonic synced)",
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


class ShowController:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.active_show_id = None

    def _run_systemctl(self, *args):
        cmd = ["systemctl", *args]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd]
        return subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )

    def holiday_status(self):
        try:
            res = self._run_systemctl("is-active", HOLIDAY_SERVICE)
            return res.stdout.strip() or "unknown"
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    def _kill_matching_and_wait(self, pattern, exact=False, timeout_s=3.0):
        """Send SIGTERM to matching processes, poll until gone, escalate to SIGKILL."""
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

        # Cleanly stop any stray show processes or orphaned audio helpers & wait for GPIO release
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
            # Open log file and immediately close parent fd after Popen inherits it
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
        holiday = self.holiday_status()
        recent_log = ""
        if os.path.isfile(SHOW_LOG):
            try:
                with open(SHOW_LOG, "r", encoding="utf-8", errors="replace") as f:
                    lines = [ln.strip() for ln in f.readlines() if ln.strip()]
                recent_log = "\n".join(lines[-5:])
            except OSError:
                pass
        return {
            "holiday_service": holiday,
            "active_show_id": active_id,
            "active_show_title": active_title,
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
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f1420; color: #eef2ff; margin: 0; padding: 18px; }}
  .wrap {{ max-width: 680px; margin: 0 auto; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 12px; }}
  .status-box {{ background: #1a2235; border-radius: 12px; padding: 14px 16px; margin-bottom: 18px; }}
  .row {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }}
  .badge {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 0.85rem; font-weight: 600; }}
  .on {{ background: #1b5e20; color: #b9f6ca; }}
  .off {{ background: #374151; color: #d1d5db; }}
  .card {{ background: #1a2235; border-radius: 12px; padding: 14px 16px; margin-bottom: 12px; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }}
  .card-title {{ font-weight: 700; font-size: 1.05rem; }}
  .card-sub {{ color: #94a3b8; font-size: 0.85rem; margin-top: 2px; }}
  .btn-row {{ display: flex; gap: 8px; flex-wrap: wrap; }}
  .btn {{ border: 0; border-radius: 8px; padding: 9px 14px; font-weight: 600; cursor: pointer; font-size: 0.9rem; }}
  .btn:disabled {{ opacity: 0.5; cursor: wait; }}
  .play {{ background: #2563eb; color: #fff; }}
  .start {{ background: #16a34a; color: #fff; }}
  .stop {{ background: #dc2626; color: #fff; }}
  .secondary {{ background: #334155; color: #e2e8f0; }}
  .btn:active {{ transform: scale(0.97); }}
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
        <select id="cast-select" style="margin-top:6px; padding:7px 10px; border-radius:8px; background:#0b0f19; color:#eef2ff; border:1px solid #334155; font-size:0.9rem;">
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
      </div>
      <button class="btn stop" onclick="api('/api/show/stop')">Stop Show</button>
    </div>
    <pre id="log-box">Ready.</pre>
  </div>

  {cards_html}
</div>
<script>
let busy = false;
function setButtonsDisabled(flag) {{
  busy = flag;
  document.querySelectorAll('button.btn').forEach(b => b.disabled = flag);
}}
function applyStatus(s) {{
  const hb = document.getElementById('hol-badge');
  hb.textContent = s.holiday_service || 'unknown';
  hb.className = 'badge ' + (s.holiday_service === 'active' ? 'on' : 'off');
  document.getElementById('now-playing').textContent = s.active_show_title || 'None';
  if (s.recent_log) document.getElementById('log-box').textContent = s.recent_log;
}}
async function refresh() {{
  if (busy) return;
  try {{
    const r = await fetch('/api/status');
    if (r.ok) applyStatus(await r.json());
  }} catch (e) {{}}
}}
document.getElementById('vol-range').addEventListener('input', e => {{
  document.getElementById('vol-val').textContent = e.target.value;
}});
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
async function api(url, body) {{
  if (busy) return;
  setButtonsDisabled(true);
  try {{
    const payload = Object.assign({{}}, body || {{}});
    if (url === '/api/show/start') {{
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
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


class ControlHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Log HTTP errors while keeping normal 200 polling quiet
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
        if self.path in ("/", "/index.html"):
            page = _render_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
        elif self.path == "/api/status":
            self._send_json(CONTROLLER.get_status())
        elif self.path == "/api/speakers":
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
        if length < 0 or length > 4096:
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
    parser = argparse.ArgumentParser(description="Simple Web UI for Window LEDs & Spectaculars.")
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
