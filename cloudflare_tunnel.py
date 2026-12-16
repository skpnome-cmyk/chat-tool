# -*- coding: utf-8 -*-
"""
Tool Chat - One-Click Cloudflare Tunnel Manager (Free HTTPS for 4G/5G Phone & Remote PC)
========================================================================================
- Uses official Cloudflare `cloudflared.exe` (auto-downloads from GitHub Releases if missing).
- Quick Tunnel mode (0$, no account needed): generates instant `https://xxxx.trycloudflare.com`
  forwarding to local FastAPI + WebSocket server (supports HTTPS + WSS automatically!).
- Optional Fixed Domain mode: accepts a Cloudflare Zero Trust Tunnel Token so your custom
  domain (e.g. https://chat.yourdomain.com) never changes!
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

try:
    from PyQt6 import QtCore
except Exception:
    QtCore = None

BASE_DIR = os.path.dirname(
    os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)
)
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
TUNNEL_CONFIG_PATH = os.path.join(BASE_DIR, "cloudflare_config.json")
_TRY_URL_RE = re.compile(r"https://[a-zA-Z0-9\-]+\.trycloudflare\.com")


def load_tunnel_config() -> dict:
    if os.path.exists(TUNNEL_CONFIG_PATH):
        try:
            with open(TUNNEL_CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {"token": "", "custom_url": ""}


def save_tunnel_config(token: str, custom_url: str):
    clean_url = (custom_url or "").strip().rstrip("/")
    if clean_url and not clean_url.startswith(("http://", "https://")):
        clean_url = "https://" + clean_url
    try:
        with open(TUNNEL_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"token": (token or "").strip(), "custom_url": clean_url}, f, indent=2)
    except Exception:
        pass


def find_cloudflared() -> str:
    local_bin = os.path.join(BASE_DIR, "cloudflared.exe")
    if os.path.exists(local_bin) and os.path.getsize(local_bin) > 1_000_000:
        return local_bin
    in_path = shutil.which("cloudflared")
    if in_path:
        return in_path
    return ""


def download_cloudflared(dest_path: str, progress_cb=None) -> str:
    tmp_path = dest_path + ".downloading"
    req = urllib.request.Request(CLOUDFLARED_URL, headers={"User-Agent": "ToolChat/1.0"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(tmp_path, "wb") as f:
            while True:
                chunk = resp.read(131072)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress_cb and total > 0:
                    pct = int((done / total) * 100)
                    progress_cb(f"Downloading cloudflared... {pct}%")
    os.replace(tmp_path, dest_path)
    return dest_path


class CloudflareTunnelRunner:
    """Pure-Python threaded Cloudflare Tunnel manager (zero Qt dependency, ideal for pywebview/tray)."""

    def __init__(self, local_port: int = 8765, token: str = "", custom_url: str = "", on_ready=None, on_error=None, on_stopped=None):
        self.local_port = local_port
        raw_tok = (token or "").strip()
        if raw_tok and " " in raw_tok:
            raw_tok = raw_tok.split()[-1].strip()
        self.token = raw_tok
        raw_url = (custom_url or "").strip().rstrip("/")
        if raw_url and not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url
        self.custom_url = raw_url
        self._on_ready = on_ready
        self._on_error = on_error
        self._on_stopped = on_stopped
        self._proc = None
        self._running = False
        self.starting = False
        self.public_url = ""
        self._thread = None

    def is_running(self) -> bool:
        return bool(self._running and self._thread and self._thread.is_alive())

    def start(self):
        if self.is_running():
            return
        self._running = True
        self.starting = True
        self.public_url = ""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            exe = find_cloudflared()
            if not exe:
                dest = os.path.join(BASE_DIR, "cloudflared.exe")
                exe = download_cloudflared(dest)
            if not self._running:
                return

            if self.token:
                cmd = [exe, "tunnel", "--no-autoupdate", "--protocol", "http2", "run", "--token", self.token]
            else:
                cmd = [exe, "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://127.0.0.1:{self.local_port}"]

            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            startupinfo = None
            if os.name == "nt":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0

            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,
                startupinfo=startupinfo,
            )

            announced = False
            pending_url = self.custom_url if (self.token and self.custom_url) else ""

            for line in iter(self._proc.stdout.readline, ""):
                if not self._running:
                    break
                if not announced:
                    if not pending_url:
                        m = _TRY_URL_RE.search(line)
                        if m:
                            pending_url = m.group(0)
                    if pending_url and "Registered tunnel connection" in line:
                        for _ in range(6):
                            if not self._running:
                                break
                            try:
                                req = urllib.request.Request(f"{pending_url}/api/ping", headers={"User-Agent": "ToolChat/1.0"})
                                with urllib.request.urlopen(req, timeout=3) as resp:
                                    if resp.status == 200:
                                        break
                            except Exception:
                                time.sleep(1.2)
                        if self._running:
                            self.public_url = pending_url
                            self.starting = False
                            announced = True
                            if self._on_ready:
                                self._on_ready(self.public_url)

            if self._running and not announced and self._on_error:
                self._on_error("Cloudflare Tunnel stopped before link was ready.")
        except Exception as e:
            if self._running and self._on_error:
                self._on_error(f"Cloudflare Tunnel Error: {e}")
        finally:
            self.starting = False
            self._running = False
            self._terminate_proc()
            if self._on_stopped:
                self._on_stopped()

    def _terminate_proc(self):
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def stop(self):
        self._running = False
        self.starting = False
        self.public_url = ""
        self._terminate_proc()


_QThreadBase = QtCore.QThread if QtCore is not None else object


class CloudflareTunnelWorker(_QThreadBase):
    status_changed = QtCore.pyqtSignal(str) if QtCore is not None else None
    url_ready = QtCore.pyqtSignal(str) if QtCore is not None else None
    error_occurred = QtCore.pyqtSignal(str) if QtCore is not None else None
    stopped = QtCore.pyqtSignal() if QtCore is not None else None

    def __init__(self, local_port: int = 8765, token: str = "", custom_url: str = "", parent=None):
        super().__init__(parent)
        self.local_port = local_port
        raw_tok = (token or "").strip()
        if raw_tok and " " in raw_tok:
            # Automatically extract token if user pasted "cloudflared.exe service install eyJ..."
            raw_tok = raw_tok.split()[-1].strip()
        self.token = raw_tok
        raw_url = (custom_url or "").strip().rstrip("/")
        if raw_url and not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url
        self.custom_url = raw_url
        self._proc = None
        self._running = True
        self.public_url = ""

    def run(self):
        try:
            exe = find_cloudflared()
            if not exe:
                self.status_changed.emit("Downloading cloudflared.exe (one-time)...")
                dest = os.path.join(BASE_DIR, "cloudflared.exe")
                exe = download_cloudflared(dest, progress_cb=self.status_changed.emit)

            if not self._running:
                return

            if self.token:
                self.status_changed.emit("Starting Fixed Cloudflare Tunnel...")
                cmd = [
                    exe,
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    "http2",
                    "run",
                    "--token",
                    self.token,
                ]
            else:
                self.status_changed.emit("Starting Free HTTPS Tunnel...")
                cmd = [
                    exe,
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    "http2",
                    "--url",
                    f"http://127.0.0.1:{self.local_port}",
                ]

            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            startupinfo = None
            if os.name == "nt":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0

            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,
                startupinfo=startupinfo,
            )

            announced = False
            pending_url = self.custom_url if (self.token and self.custom_url) else ""

            for line in iter(self._proc.stdout.readline, ""):
                if not self._running:
                    break
                if not announced:
                    if not pending_url:
                        m = _TRY_URL_RE.search(line)
                        if m:
                            pending_url = m.group(0)
                            self.status_changed.emit("Connecting edge...")
                    if pending_url and "Registered tunnel connection" in line:
                        self.status_changed.emit("Waiting DNS ready...")
                        # Wait briefly for Cloudflare edge DNS propagation so link works on 1st click
                        for _ in range(6):
                            if not self._running:
                                break
                            try:
                                req = urllib.request.Request(
                                    f"{pending_url}/api/ping",
                                    headers={"User-Agent": "ToolChat/1.0"},
                                )
                                with urllib.request.urlopen(req, timeout=3) as resp:
                                    if resp.status == 200:
                                        break
                            except Exception:
                                self.msleep(1500)
                        if self._running:
                            self.public_url = pending_url
                            announced = True
                            self.url_ready.emit(self.public_url)

            if self._running and not announced:
                self.error_occurred.emit(
                    "Cloudflare Tunnel ឈប់ដំណើរការមុនពេលចេញ Link!\nសូមពិនិត្យអ៊ីនធឺណិតរបស់កុំព្យូទ័រ។"
                )
        except Exception as e:
            if self._running:
                self.error_occurred.emit(f"Cloudflare Tunnel Error: {e}")
        finally:
            self._terminate_proc()
            self.stopped.emit()

    def _terminate_proc(self):
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop(self):
        self._running = False
        self._terminate_proc()
        self.wait(2500)
