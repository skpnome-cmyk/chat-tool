# -*- coding: utf-8 -*-
"""
Tool Chat - Unified Admin Desktop App (WebView2 + Embedded Server + Tray + Tunnel)
==================================================================================
- Auto-starts the embedded FastAPI + WebSocket LAN server (0.0.0.0:8765) unless
  a local server is already listening on port 8765.
- Opens the unified web_chat.html Admin UI natively inside Windows Edge WebView2
  with automatic localhost ADMIN sign-in (?autologin=admin_local).
- Exposes a JS bridge (window.pywebview.api) for 1-click Cloudflare HTTPS Tunnel,
  Fixed Domain configuration, LAN URL copy, and Windows Auto-Start.
- Minimizes cleanly to the Windows System Tray when closed so the Chat Server
  and Public HTTPS link stay online 24/7.
"""

import os
import sys
import threading
import time
import webbrowser

import pystray
import requests
import webview
from PIL import Image

from chat_server import DEFAULT_PORT, get_lan_ip, start_server_in_background
from cloudflare_tunnel import (
    CloudflareTunnelRunner,
    load_tunnel_config,
    save_tunnel_config,
)

try:
    import winreg
except Exception:
    winreg = None

BASE_DIR = os.path.dirname(
    os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)
)
_BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
AUTOSTART_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_APP_NAME = "ToolChatAdmin"


def _find_asset(name: str) -> str:
    for d in (_BUNDLE_DIR, BASE_DIR):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return ""


def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" --minimized'
    py_exe = sys.executable.replace("python.exe", "pythonw.exe")
    if not os.path.exists(py_exe):
        py_exe = sys.executable
    return f'"{py_exe}" "{os.path.abspath(__file__)}" --minimized'


def is_windows_autostart_enabled() -> bool:
    if not winreg:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_KEY, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, AUTOSTART_APP_NAME)
            return bool(val)
    except Exception:
        return False


def set_windows_autostart(enabled: bool) -> bool:
    if not winreg:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, AUTOSTART_APP_NAME, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, AUTOSTART_APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def _copy_to_clipboard(text: str):
    if not text:
        return
    try:
        import subprocess
        p = subprocess.Popen(["clip"], stdin=subprocess.PIPE, creationflags=0x08000000)
        p.communicate(input=text.encode("utf-16le"))
    except Exception:
        pass


class AdminDesktopBridge:
    """JS-accessible API exposed as window.pywebview.api inside web_chat.html."""

    def __init__(self, lan_url: str, local_port: int = DEFAULT_PORT):
        self.lan_url = lan_url
        self.local_port = local_port
        self.tunnel: CloudflareTunnelRunner | None = None
        self.public_url = ""
        self.window = None
        self.tray = None
        self._force_quit = False
        self._tray_notified = False

    def _update_title(self):
        if not self.window:
            return
        try:
            if self.public_url:
                self.window.set_title(f"Tool Chat Admin  |  LAN: {self.lan_url}  |  Public: {self.public_url}")
            else:
                self.window.set_title(f"Tool Chat Admin  |  LAN Server: {self.lan_url}")
        except Exception:
            pass

    def _on_tunnel_ready(self, url: str):
        self.public_url = url
        self._update_title()
        if self.tray:
            try:
                self.tray.notify(f"Public HTTPS ready:\n{url}", "Tool Chat Admin")
            except Exception:
                pass

    def _on_tunnel_stopped(self):
        self.public_url = ""
        self._update_title()

    def auto_start_fixed_tunnel(self):
        cfg = load_tunnel_config()
        if cfg.get("token") and cfg.get("custom_url"):
            self.start_tunnel()

    # ---- Methods callable from JavaScript (window.pywebview.api.*) ----
    def get_tunnel_status(self) -> dict:
        cfg = load_tunnel_config()
        running = bool(self.tunnel and self.tunnel.is_running())
        starting = bool(self.tunnel and self.tunnel.starting)
        custom_url = cfg.get("custom_url", "")
        return {
            "public_url": self.public_url or custom_url,
            "custom_url": custom_url,
            "has_token": bool(cfg.get("token", "")),
            "lan_url": self.lan_url,
            "running": running,
            "starting": starting,
            "autostart": is_windows_autostart_enabled(),
        }

    def open_web_admin(self, url: str = "") -> dict:
        cfg = load_tunnel_config()
        target = (url or self.public_url or cfg.get("custom_url") or f"http://127.0.0.1:{self.local_port}/?autologin=admin_local").strip()
        webbrowser.open(target)
        return {"ok": True, "url": target}

    def start_tunnel(self) -> dict:
        if self.tunnel and self.tunnel.is_running():
            return self.get_tunnel_status()
        cfg = load_tunnel_config()
        self.tunnel = CloudflareTunnelRunner(
            local_port=self.local_port,
            token=cfg.get("token", ""),
            custom_url=cfg.get("custom_url", ""),
            on_ready=self._on_tunnel_ready,
            on_stopped=self._on_tunnel_stopped,
        )
        self.tunnel.start()
        return self.get_tunnel_status()

    def stop_tunnel(self) -> dict:
        if self.tunnel:
            self.tunnel.stop()
            self.tunnel = None
        self.public_url = ""
        self._update_title()
        return self.get_tunnel_status()

    def get_tunnel_config(self) -> dict:
        return load_tunnel_config()

    def save_tunnel_config(self, token: str, custom_url: str) -> dict:
        save_tunnel_config(token, custom_url)
        # Immediately restart tunnel with the new Fixed Domain & Token
        if self.tunnel:
            self.tunnel.stop()
            self.tunnel = None
        self.public_url = ""
        cfg = load_tunnel_config()
        if cfg.get("token") and cfg.get("custom_url"):
            self.start_tunnel()
        self._update_title()
        return {"ok": True, **self.get_tunnel_status()}

    def toggle_autostart(self, enabled: bool) -> dict:
        ok = set_windows_autostart(bool(enabled))
        return {"ok": ok, "autostart": is_windows_autostart_enabled()}

    # ---- Window & System Tray lifecycle ----
    def on_window_closing(self):
        if self._force_quit:
            return True
        if self.window and self.tray:
            try:
                self.window.hide()
                if not self._tray_notified:
                    self._tray_notified = True
                    self.tray.notify(
                        "Minimized to System Tray — Chat Server & Public Link stay online! (Right-click tray icon to Quit)",
                        "Tool Chat Admin",
                    )
            except Exception:
                pass
            return False
        return True

    def show_window(self):
        if self.window:
            try:
                self.window.show()
                self.window.restore()
            except Exception:
                pass

    def quit_completely(self):
        self._force_quit = True
        try:
            self.stop_tunnel()
        except Exception:
            pass
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.window:
            try:
                self.window.destroy()
            except Exception:
                pass
        os._exit(0)


def _start_system_tray(bridge: AdminDesktopBridge):
    icon_path = _find_asset("app_icon.png") or _find_asset("admin.png")
    if icon_path and os.path.exists(icon_path):
        img = Image.open(icon_path).convert("RGBA")
    else:
        img = Image.new("RGBA", (64, 64), (0, 141, 206, 255))

    def _on_show(icon, item):
        bridge.show_window()

    def _on_copy_link(icon, item):
        url = bridge.public_url or bridge.lan_url
        _copy_to_clipboard(url)
        try:
            icon.notify(f"Copied link:\n{url}", "Tool Chat Admin")
        except Exception:
            pass

    def _on_open_browser(icon, item):
        webbrowser.open(f"http://127.0.0.1:{bridge.local_port}/?autologin=admin_local")

    def _on_toggle_auto(icon, item):
        set_windows_autostart(not is_windows_autostart_enabled())

    def _on_quit(icon, item):
        bridge.quit_completely()

    menu = pystray.Menu(
        pystray.MenuItem("Show Admin Window", _on_show, default=True),
        pystray.MenuItem("Copy Public / LAN Link", _on_copy_link),
        pystray.MenuItem("Open in Web Browser", _on_open_browser),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Auto-Start with Windows",
            _on_toggle_auto,
            checked=lambda item: is_windows_autostart_enabled(),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit Server & Exit", _on_quit),
    )
    tray = pystray.Icon("ToolChatAdmin", img, "Tool Chat Admin — Server Running", menu)
    bridge.tray = tray
    threading.Thread(target=tray.run, daemon=True).start()


def _ensure_local_server(local_url: str):
    # If port 8765 is already serving Tool Chat (e.g. Docker or running instance), reuse it cleanly
    try:
        r = requests.get(f"{local_url}/api/ping", timeout=0.6)
        if r.status_code == 200:
            return
    except Exception:
        pass

    start_server_in_background("0.0.0.0", DEFAULT_PORT)
    for _ in range(30):
        try:
            r = requests.get(f"{local_url}/api/ping", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.15)


def main():
    local_url = f"http://127.0.0.1:{DEFAULT_PORT}"
    lan_url = f"http://{get_lan_ip()}:{DEFAULT_PORT}"
    _ensure_local_server(local_url)

    bridge = AdminDesktopBridge(lan_url=lan_url, local_port=DEFAULT_PORT)
    _start_system_tray(bridge)

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    start_hidden = "--minimized" in sys.argv
    storage_dir = os.path.join(
        os.environ.get("LOCALAPPDATA", BASE_DIR), "ToolChatAdmin", "webview"
    )
    os.makedirs(storage_dir, exist_ok=True)

    win = webview.create_window(
        title=f"Tool Chat Admin  |  LAN Server: {lan_url}",
        url=f"{local_url}/?autologin=admin_local",
        js_api=bridge,
        width=1260,
        height=760,
        min_size=(820, 560),
        resizable=True,
        hidden=start_hidden,
        background_color="#0b1623",
        text_select=True,
    )
    bridge.window = win
    win.events.closing += bridge.on_window_closing

    def _on_loaded():
        threading.Timer(0.6, bridge.auto_start_fixed_tunnel).start()

    icon_ico = _find_asset("admin.ico") or _find_asset("app_icon.png")
    webview.start(
        _on_loaded,
        gui="edgechromium",
        private_mode=False,
        storage_path=storage_dir,
        icon=icon_ico or None,
    )


if __name__ == "__main__":
    main()
