#!/usr/bin/env python3
"""Google Home Mini / Chromecast Audio streamer with synced playback clock.

Serves a local MP3 file over a tiny ephemeral HTTP server on the Pi's LAN IP
and casts it to any Google Home Mini or Cast Speaker Group via `pychromecast`,
exposing `get_elapsed()` synced to the Cast device's `adjusted_current_time`
so the 277-LED 4-sided window stays locked to the room audio!
"""

import os
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _import_pychromecast():
    """Import pychromecast, checking SUDO_USER / repo-owner user site-packages."""
    try:
        import pychromecast
        return pychromecast
    except ImportError:
        import pwd
        script_dir = os.path.dirname(os.path.abspath(__file__))
        ver = f"{sys.version_info.major}.{sys.version_info.minor}"
        for uid_or_name in (os.environ.get("SUDO_USER"), os.stat(script_dir).st_uid):
            if uid_or_name is None:
                continue
            try:
                pw = pwd.getpwnam(uid_or_name) if isinstance(uid_or_name, str) else pwd.getpwuid(uid_or_name)
                site = os.path.join(pw.pw_dir, ".local", "lib", f"python{ver}", "site-packages")
                if os.path.isdir(site) and site not in sys.path:
                    sys.path.insert(0, site)
                import pychromecast
                return pychromecast
            except (KeyError, ImportError):
                pass
        raise


def get_lan_ip(target_host="8.8.8.8"):
    """Return this Pi's LAN IP address reachable by Google Home devices."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_host, 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def list_cast_devices(timeout=5.0):
    """Discover Google Home / Cast speakers and speaker groups on the local LAN."""
    pychromecast = _import_pychromecast()
    casts, browser = pychromecast.get_chromecasts(timeout=timeout)
    out = []
    try:
        for c in casts:
            out.append({
                "name": c.name,
                "model": c.model_name,
                "type": c.cast_type,
                "host": c.cast_info.host,
                "port": c.cast_info.port,
            })
    finally:
        browser.stop_discovery()
    # Sort groups first, then audio speakers, then TVs/displays
    order = {"group": 0, "audio": 1, "cast": 2}
    out.sort(key=lambda d: (order.get(d["type"], 3), d["name"].lower()))
    return out


class _SingleFileHandler(BaseHTTPRequestHandler):
    file_path = None

    def log_message(self, fmt, *args):
        pass

    def _serve(self, head_only=False):
        path = self.file_path
        if not path or not os.path.isfile(path):
            self.send_error(404)
            return
        size = os.path.getsize(path)
        start = 0
        end = size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            try:
                part = rng.split("=", 1)[1].split(",")[0].strip()
                lo_s, hi_s = part.split("-", 1)
                if lo_s:
                    start = int(lo_s)
                if hi_s:
                    end = min(size - 1, int(hi_s))
                if 0 <= start <= end < size:
                    status = 206
            except ValueError:
                start, end, status = 0, size - 1, 200

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head_only:
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                rem = length
                while rem > 0:
                    chunk = f.read(min(65536, rem))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    rem -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_HEAD(self):
        self._serve(head_only=True)

    def do_GET(self):
        self._serve(head_only=False)


class CastTrackPlayer:
    """Streams an MP3 to a Google Home Mini / Speaker Group with live clock sync."""

    def __init__(self, device_name, volume=80.0, latency_offset_s=0.12):
        self.device_name = device_name
        self.volume = max(0.05, min(1.0, float(volume) / 100.0))
        self.latency_offset_s = float(latency_offset_s)
        self.cast = None
        self.browser = None
        self.httpd = None
        self.http_thread = None
        self.local_start_t = None
        self.started_playing = False
        self._connect()

    def _connect(self):
        pychromecast = _import_pychromecast()
        casts, browser = pychromecast.get_listed_chromecasts(
            friendly_names=[self.device_name],
            discovery_timeout=6.0,
        )
        self.browser = browser
        if not casts:
            browser.stop_discovery()
            self.browser = None
            raise RuntimeError(f"Cast device not found on LAN: {self.device_name!r}")
        self.cast = casts[0]
        self.cast.wait(timeout=10.0)
        try:
            self.cast.set_volume(self.volume)
        except Exception:
            pass

    def _stop_http(self):
        if self.httpd is not None:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except OSError:
                pass
            self.httpd = None
        if self.http_thread is not None:
            self.http_thread.join(timeout=1.0)
            self.http_thread = None

    def start_track(self, file_path, title="LED Window Show", timeout_s=12.0):
        self._stop_http()
        handler_cls = type("TrackHandler", (_SingleFileHandler,), {"file_path": file_path})
        self.httpd = ThreadingHTTPServer(("0.0.0.0", 0), handler_cls)
        port = self.httpd.server_address[1]
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.http_thread.start()

        lan_ip = get_lan_ip(self.cast.cast_info.host)
        encoded = urllib.parse.quote(os.path.basename(file_path))
        url = f"http://{lan_ip}:{port}/{encoded}"

        mc = self.cast.media_controller
        mc.play_media(url, "audio/mpeg", title=title)
        mc.block_until_active(timeout=timeout_s)

        # Wait until Cast actually enters PLAYING state so LEDs & room audio start together!
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            st = mc.status
            if st and st.player_state == "PLAYING":
                self.started_playing = True
                self.local_start_t = time.monotonic() - float(st.adjusted_current_time or 0.0)
                return
            time.sleep(0.05)

        self.started_playing = True
        self.local_start_t = time.monotonic()

    def get_elapsed(self):
        """Return synchronized playback timestamp in seconds."""
        mc = self.cast.media_controller if self.cast else None
        st = mc.status if mc else None
        if st and st.player_state == "PLAYING" and st.adjusted_current_time is not None:
            return max(0.0, float(st.adjusted_current_time) - self.latency_offset_s)
        if self.local_start_t is not None:
            return max(0.0, (time.monotonic() - self.local_start_t) - self.latency_offset_s)
        return 0.0

    def is_finished(self):
        mc = self.cast.media_controller if self.cast else None
        st = mc.status if mc else None
        if not self.started_playing or not st:
            return False
        return st.player_state == "IDLE" and st.idle_reason in ("FINISHED", "CANCELLED", "ERROR")

    def stop_track(self):
        if self.cast is not None:
            try:
                self.cast.media_controller.stop()
            except Exception:
                pass
        self._stop_http()
        self.started_playing = False

    def close(self):
        self.stop_track()
        if self.cast is not None:
            try:
                self.cast.disconnect(timeout=2.0)
            except Exception:
                pass
            self.cast = None
        if self.browser is not None:
            try:
                self.browser.stop_discovery()
            except Exception:
                pass
            self.browser = None
