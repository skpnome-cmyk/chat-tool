# -*- coding: utf-8 -*-
"""
Tool Chat - Shared Client Components (Phase 1+ Upgraded)
========================================================
Features:
- Responsive full-resize chat panel (QScrollArea + real ChatBubbleWidget cards)
- Inline Image display (QPixmap) + Built-in Full-Size Zoomable ImageViewerDialog
- Inline Video preview (OpenCV frame thumbnail + Play overlay + duration) +
  Built-in In-App VideoPlayerDialog (PyQt6 QtMultimedia)
- Right-Click Context Menu on ANY chat message:
    Reply, Copy Text, View Image / Play Video / Open File, Save As,
    Delete Message (real-time for all), Search Chat, Clear Chat History
- Real-time WebSocket auto-reconnect, Emoji picker, Add Friend, Create Group, Profile Edit
"""

import datetime
import html as html_lib
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import wave
import webbrowser

import requests
import websocket
from PyQt6 import QtCore, QtGui, QtWidgets
from chat_media import (
    CallDialog,
    FloatingVolumeHUD,
    IncomingCallDialog,
    InlineVoicePlayerWidget,
    OneShotSoundPlayer,
    RingtonePlayer,
    VoiceRecorderDialog,
)

try:
    import cv2
except Exception:
    cv2 = None

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_MULTIMEDIA = True
except Exception:
    HAS_MULTIMEDIA = False

BASE_DIR = os.path.dirname(
    os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)
)
_BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
ICON_DIR = os.path.join(_BUNDLE_DIR, "icon") if os.path.isdir(os.path.join(_BUNDLE_DIR, "icon")) else os.path.join(BASE_DIR, "icon")
CONFIG_PATH = os.path.join(BASE_DIR, "chat_config.json")
CACHE_DIR = os.path.join(tempfile.gettempdir(), "tool_chat_cache")
os.makedirs(CACHE_DIR, exist_ok=True)

DEFAULT_SERVER_URL = "https://chat.bongpechchat.site"

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv"}

EMOJI_LIST = [
    "😀", "😃", "😄", "😁", "😂", "🤣", "😊", "😍",
    "🥰", "😘", "😎", "🤩", "🤔", "😮", "😢", "😭",
    "😡", "😱", "👍", "👎", "👌", "🙏", "👏", "🤝",
    "❤️", "💔", "🔥", "⭐", "✨", "🎉", "🎊", "✅",
    "❌", "⚠️", "📌", "📍", "📞", "💬", "📷", "📎",
]


def _load_chat_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _save_chat_config(data: dict):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def load_server_url() -> str:
    url = str(_load_chat_config().get("server_url", "")).strip().rstrip("/")
    return url if url else DEFAULT_SERVER_URL


def save_server_url(url: str):
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        clean = DEFAULT_SERVER_URL
    if not clean.startswith(("http://", "https://")):
        clean = "http://" + clean
    cfg = _load_chat_config()
    cfg["server_url"] = clean
    _save_chat_config(cfg)
    return clean


def load_remembered_account() -> dict:
    cfg = _load_chat_config()
    return {
        "remember": bool(cfg.get("remember_account", False)),
        "user_id": str(cfg.get("remembered_user_id", "")).strip(),
        "token": str(cfg.get("remembered_token", "")).strip(),
    }


def save_remembered_account(user_id: str, token: str, remember: bool):
    cfg = _load_chat_config()
    if remember and user_id and token:
        cfg["remember_account"] = True
        cfg["remembered_user_id"] = user_id.strip().upper()
        cfg["remembered_token"] = token.strip()
    else:
        cfg["remember_account"] = False
        cfg["remembered_user_id"] = ""
        cfg["remembered_token"] = ""
    _save_chat_config(cfg)


_RING_EXTS = {".m4r", ".m4a", ".mp3", ".wav", ".ogg", ".aac"}


def _get_local_ring_dirs() -> list:
    dirs = []
    for d in (
        os.path.join(BASE_DIR, "Ring"),
        os.path.join(_BUNDLE_DIR, "Ring"),
    ):
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


def _probe_local_audio_duration(path: str):
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".m4r", ".m4a", ".mp4"):
            with open(path, "rb") as f:
                data = f.read()
            idx = data.find(b"mvhd")
            if idx >= 4 and idx + 24 <= len(data):
                ver = data[idx + 4]
                if ver == 0:
                    timescale, duration = struct.unpack(">II", data[idx + 16 : idx + 24])
                elif ver == 1 and idx + 36 <= len(data):
                    timescale, duration = struct.unpack(">IQ", data[idx + 24 : idx + 36])
                else:
                    return None
                return (duration / timescale) if timescale else None
        elif ext == ".wav":
            with wave.open(path, "rb") as wf:
                fr = wf.getframerate()
                return (wf.getnframes() / fr) if fr else None
    except Exception:
        pass
    return None


def scan_ring_catalog() -> dict:
    """Scans Ring/ folder and splits sounds by duration:
    - <= 0:00:02 (< 3.0s): Message / Notification Sounds
    - >= 0:00:02 (>= 2.0s): Call & Video Call Ringtones
    """
    seen = {}
    for rdir in _get_local_ring_dirs():
        try:
            for fn in sorted(os.listdir(rdir)):
                fp = os.path.join(rdir, fn)
                ext = os.path.splitext(fn)[1].lower()
                if fn not in seen and os.path.isfile(fp) and ext in _RING_EXTS:
                    seen[fn] = fp
        except Exception:
            pass

    msg_sounds = []
    call_rings = []
    for fn, fp in sorted(seen.items(), key=lambda kv: kv[0].lower()):
        dur = _probe_local_audio_duration(fp)
        s_int = max(0, int(dur)) if dur is not None else 0
        m_v, s_v = divmod(s_int, 60)
        lbl = f"0:{m_v:02d}:{s_v:02d}" if dur is not None else ""
        item = {
            "file": fn,
            "name": os.path.splitext(fn)[0].strip(),
            "path": fp,
            "duration": round(dur, 2) if dur is not None else 0.0,
            "dur_label": lbl,
        }
        if dur is not None and dur < 3.0:
            msg_sounds.append(item)
        if dur is None or dur >= 2.0:
            call_rings.append(item)

    def _pick_def(items, prefs):
        for pf in prefs:
            for it in items:
                if it["file"].lower() == pf.lower():
                    return it["path"]
        return items[0]["path"] if items else ""

    return {
        "message_sounds": msg_sounds,
        "call_ringtones": call_rings,
        "default_message_sound": _pick_def(msg_sounds, ["message.m4r", "Whistle.m4r", "ICQ sms sound.m4r"]),
        "default_call_ringtone": _pick_def(call_rings, ["iphone-x-reflection-ringtone.m4r", "Apple Iphone.m4r", "iphone.m4r"]),
    }


def load_ui_prefs() -> dict:
    cfg = _load_chat_config()
    aliases = cfg.get("contact_aliases", {})
    if not isinstance(aliases, dict):
        aliases = {}
    return {
        "chat_bg_color": str(cfg.get("chat_bg_color", "#f8fafc") or "#f8fafc"),
        "chat_wallpaper": str(cfg.get("chat_wallpaper", "") or ""),
        "ringtone_path": str(cfg.get("ringtone_path", "") or ""),
        "msg_sound_path": str(cfg.get("msg_sound_path", "") or ""),
        "night_mode": bool(cfg.get("night_mode", False)),
        "contact_aliases": aliases,
    }


def save_ui_prefs(
    chat_bg_color: str = None,
    chat_wallpaper: str = None,
    ringtone_path: str = None,
    msg_sound_path: str = None,
    night_mode: bool = None,
    contact_aliases: dict = None,
):
    cfg = _load_chat_config()
    if chat_bg_color is not None:
        cfg["chat_bg_color"] = chat_bg_color
    if chat_wallpaper is not None:
        cfg["chat_wallpaper"] = chat_wallpaper
    if ringtone_path is not None:
        cfg["ringtone_path"] = ringtone_path
    if msg_sound_path is not None:
        cfg["msg_sound_path"] = msg_sound_path
    if night_mode is not None:
        cfg["night_mode"] = bool(night_mode)
    if contact_aliases is not None:
        cfg["contact_aliases"] = contact_aliases
    _save_chat_config(cfg)


def get_effective_msg_sound() -> str:
    p = load_ui_prefs().get("msg_sound_path", "")
    if p and os.path.exists(p):
        return p
    return scan_ring_catalog().get("default_message_sound", "")


def get_effective_call_ringtone() -> str:
    p = load_ui_prefs().get("ringtone_path", "")
    if p and os.path.exists(p):
        return p
    return scan_ring_catalog().get("default_call_ringtone", "")


def load_media_volume() -> int:
    try:
        v = int(_load_chat_config().get("media_volume", 90))
        return max(0, min(100, v))
    except Exception:
        return 90


def save_media_volume(vol: int):
    cfg = _load_chat_config()
    cfg["media_volume"] = max(0, min(100, int(vol)))
    _save_chat_config(cfg)


class _WallpaperScrollArea(QtWidgets.QScrollArea):
    """QScrollArea whose viewport paints a custom background color or smoothly scaled wallpaper."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bg_color = QtGui.QColor("#f8fafc")
        self._wallpaper_pix = QtGui.QPixmap()
        self.viewport().setAutoFillBackground(False)

    def set_theme(self, color_hex: str = "#f8fafc", wallpaper_path: str = ""):
        c = QtGui.QColor(color_hex or "#f8fafc")
        self._bg_color = c if c.isValid() else QtGui.QColor("#f8fafc")
        if wallpaper_path and os.path.exists(wallpaper_path):
            pix = QtGui.QPixmap(wallpaper_path)
            self._wallpaper_pix = pix if not pix.isNull() else QtGui.QPixmap()
        else:
            self._wallpaper_pix = QtGui.QPixmap()
        self.viewport().update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), self._bg_color)
        if not self._wallpaper_pix.isNull():
            vr = self.viewport().rect()
            scaled = self._wallpaper_pix.scaled(
                vr.size(),
                QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            x = (scaled.width() - vr.width()) // 2
            y = (scaled.height() - vr.height()) // 2
            painter.drawPixmap(0, 0, scaled, x, y, vr.width(), vr.height())
        painter.end()
        super().paintEvent(event)


def http_to_ws_url(http_url: str, user_id: str) -> str:
    base = http_url.rstrip("/")
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://"):]
    else:
        ws_base = "ws://" + base
    return f"{ws_base}/ws/{urllib.parse.quote(user_id)}"


def icon_path(name: str) -> str:
    return os.path.join(ICON_DIR, name)


def make_icon(name: str) -> QtGui.QIcon:
    p = icon_path(name)
    if os.path.exists(p):
        return QtGui.QIcon(p)
    return QtGui.QIcon()


def make_tinted_icon(name: str, color_hex: str, size: int = 24) -> QtGui.QIcon:
    """Renders a transparent PNG icon tinted cleanly to a vibrant color_hex."""
    p = icon_path(name)
    if not os.path.exists(p):
        return QtGui.QIcon()
    src = QtGui.QPixmap(p)
    if src.isNull():
        return QtGui.QIcon()
    scaled = src.scaled(
        size, size,
        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
        QtCore.Qt.TransformationMode.SmoothTransformation,
    )
    tinted = QtGui.QPixmap(scaled.size())
    tinted.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(tinted)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.drawPixmap(0, 0, scaled)
    painter.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), QtGui.QColor(color_hex))
    painter.end()
    return QtGui.QIcon(tinted)


def _make_three_dots_icon(color_hex: str = "#00557f", size: int = 22) -> QtGui.QIcon:
    """Draws a crisp 3-vertical-dot (⋮) menu icon matching the user's reference."""
    pix = QtGui.QPixmap(size, size)
    pix.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QBrush(QtGui.QColor(color_hex)))
    r = size * 0.11
    cx = size / 2.0
    for cy in (size * 0.24, size * 0.50, size * 0.76):
        p.drawEllipse(QtCore.QPointF(cx, cy), r, r)
    p.end()
    return QtGui.QIcon(pix)


def detect_media_type(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return "file"


def format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def build_video_thumbnail_pixmap(video_path: str, max_w: int = 260, max_h: int = 180) -> tuple:
    """
    Extracts first valid video frame using OpenCV, paints a sleek Play button overlay + duration badge.
    Returns (QPixmap, duration_str).
    """
    dur_str = ""
    base_pix = None

    if cv2 is not None and os.path.exists(video_path):
        thumb_cache = video_path + ".thumb.jpg"
        try:
            cap = cv2.VideoCapture(video_path)
            if cap.isOpened():
                fps = cap.get(cv2.CAP_PROP_FPS) or 0
                frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
                if fps > 0 and frames > 0:
                    dur_str = format_duration(frames / fps)
                if os.path.exists(thumb_cache):
                    base_pix = QtGui.QPixmap(thumb_cache)
                else:
                    # Grab frame slightly past 0 to avoid black fade-in if long enough
                    if frames > 15:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, min(10, int(frames // 4)))
                    ok, frame = cap.read()
                    if not ok:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ok, frame = cap.read()
                    if ok and frame is not None:
                        cv2.imwrite(thumb_cache, frame)
                        base_pix = QtGui.QPixmap(thumb_cache)
            cap.release()
        except Exception:
            pass

    if base_pix is None or base_pix.isNull():
        base_pix = QtGui.QPixmap(max_w, 145)
        base_pix.fill(QtGui.QColor("#0f172a"))
    else:
        base_pix = base_pix.scaled(
            max_w,
            max_h,
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )

    # Paint play circle + triangle + duration badge onto pixmap
    result = QtGui.QPixmap(base_pix)
    painter = QtGui.QPainter(result)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

    # Subtle dark scrim
    painter.fillRect(result.rect(), QtGui.QColor(0, 0, 0, 55))

    cx, cy = result.width() // 2, result.height() // 2
    r = 24
    painter.setBrush(QtGui.QBrush(QtGui.QColor(0, 0, 0, 165)))
    painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 230), 2))
    painter.drawEllipse(QtCore.QPoint(cx, cy), r, r)

    # Play triangle
    tri = QtGui.QPolygon([
        QtCore.QPoint(cx - 7, cy - 10),
        QtCore.QPoint(cx - 7, cy + 10),
        QtCore.QPoint(cx + 12, cy),
    ])
    painter.setBrush(QtGui.QBrush(QtGui.QColor("#ffffff")))
    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.drawPolygon(tri)

    # Duration badge in bottom-right corner
    if dur_str:
        font = QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Bold)
        painter.setFont(font)
        fm = QtGui.QFontMetrics(font)
        tw = fm.horizontalAdvance(dur_str) + 10
        th = fm.height() + 4
        rect = QtCore.QRect(result.width() - tw - 6, result.height() - th - 6, tw, th)
        painter.setBrush(QtGui.QBrush(QtGui.QColor(0, 0, 0, 180)))
        painter.drawRoundedRect(rect, 4, 4)
        painter.setPen(QtGui.QColor("#ffffff"))
        painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, dur_str)

    painter.end()
    return result, dur_str


# ==============================================================================
# BUILT-IN FULL-SIZE ZOOMABLE IMAGE VIEWER DIALOG
# ==============================================================================
class ImageViewerDialog(QtWidgets.QDialog):
    def __init__(
        self,
        image_path: str,
        title: str = "Image Viewer",
        parent=None,
        album_items: list = None,
        start_index: int = 0,
    ):
        super().__init__(parent)
        self.album_items = album_items if (album_items and len(album_items) > 1) else [(image_path, title)]
        self.album_idx = max(0, min(start_index, len(self.album_items) - 1))
        self.image_path, cur_title = self.album_items[self.album_idx]
        self.orig_pixmap = QtGui.QPixmap(self.image_path)
        self.zoom_factor = 1.0

        self.setWindowTitle(self._fmt_title(cur_title))
        self.resize(860, 620)
        self.setWindowFlags(
            self.windowFlags()
            | QtCore.Qt.WindowType.WindowMaximizeButtonHint
            | QtCore.Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setStyleSheet("QDialog { background-color: #0b1120; color: #f8fafc; }")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)

        # Toolbar
        bar = QtWidgets.QHBoxLayout()
        btns_def = []
        if len(self.album_items) > 1:
            btns_def.append(("◀ Prev", lambda: self._step_album(-1)))
            btns_def.append(("Next ▶", lambda: self._step_album(1)))
        btns_def.extend([
            ("➕ Zoom In", lambda: self._zoom(1.25)),
            ("➖ Zoom Out", lambda: self._zoom(0.8)),
            ("🔲 Fit", self._fit),
            ("1:1 Original", self._orig),
            ("💾 Save As", self._save_as),
            ("📂 Open External", self._open_ext),
        ])
        for label, cb in btns_def:
            b = QtWidgets.QPushButton(label)
            b.setStyleSheet(
                "QPushButton { background: #1e293b; color: #f8fafc; padding: 6px 12px; border-radius: 5px; font-weight: bold; }"
                "QPushButton:hover { background: #0284c7; }"
            )
            b.clicked.connect(cb)
            bar.addWidget(b)
        self.lbl_counter = QtWidgets.QLabel(
            f"  {self.album_idx + 1} / {len(self.album_items)}" if len(self.album_items) > 1 else ""
        )
        self.lbl_counter.setStyleSheet("color: #7dd3fc; font-weight: bold; font-size: 9.5pt;")
        bar.addWidget(self.lbl_counter)
        bar.addStretch()
        lay.addLayout(bar)

        # Scrollable Image area
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: #0b1120; }")
        self.img_lbl = QtWidgets.QLabel()
        self.img_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.scroll.setWidget(self.img_lbl)
        lay.addWidget(self.scroll, 1)

        QtCore.QTimer.singleShot(50, self._fit)

    def _fmt_title(self, t: str) -> str:
        if len(self.album_items) > 1:
            return f"🖼️ {t} ({self.album_idx + 1}/{len(self.album_items)})"
        return f"🖼️ {t}"

    def _step_album(self, delta: int):
        if len(self.album_items) <= 1:
            return
        self.album_idx = (self.album_idx + delta) % len(self.album_items)
        self.image_path, cur_title = self.album_items[self.album_idx]
        self.orig_pixmap = QtGui.QPixmap(self.image_path)
        self.setWindowTitle(self._fmt_title(cur_title))
        self.lbl_counter.setText(f"  {self.album_idx + 1} / {len(self.album_items)}")
        self._fit()

    def keyPressEvent(self, event):
        if len(self.album_items) > 1:
            if event.key() == QtCore.Qt.Key.Key_Left:
                self._step_album(-1)
                return
            if event.key() == QtCore.Qt.Key.Key_Right:
                self._step_album(1)
                return
        super().keyPressEvent(event)

    def _render(self):
        if self.orig_pixmap.isNull():
            self.img_lbl.setText("Cannot load image.")
            return
        w = max(40, int(self.orig_pixmap.width() * self.zoom_factor))
        h = max(40, int(self.orig_pixmap.height() * self.zoom_factor))
        scaled = self.orig_pixmap.scaled(
            w, h,
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        self.img_lbl.setPixmap(scaled)

    def _zoom(self, mult: float):
        self.zoom_factor = max(0.1, min(6.0, self.zoom_factor * mult))
        self._render()

    def _fit(self):
        if self.orig_pixmap.isNull():
            return
        vp = self.scroll.viewport().size()
        if vp.width() <= 0 or vp.height() <= 0:
            return
        zx = (vp.width() - 20) / max(1, self.orig_pixmap.width())
        zy = (vp.height() - 20) / max(1, self.orig_pixmap.height())
        self.zoom_factor = min(1.0, zx, zy)
        self._render()

    def _orig(self):
        self.zoom_factor = 1.0
        self._render()

    def _save_as(self):
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Image As", os.path.basename(self.image_path), "Images (*.png *.jpg *.jpeg *.webp);;All Files (*)"
        )
        if dest:
            shutil.copy2(self.image_path, dest)
            QtWidgets.QMessageBox.information(self, "Saved", f"✅ Saved to:\n{dest}")

    def _open_ext(self):
        try:
            os.startfile(self.image_path)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Error", str(e))


# ==============================================================================
# BUILT-IN IN-APP VIDEO PLAYER DIALOG (PyQt6 QtMultimedia)
# ==============================================================================
class VideoPlayerDialog(QtWidgets.QDialog):
    def __init__(self, video_path: str, title: str = "Video Player", parent=None):
        super().__init__(parent)
        self.video_path = video_path
        self.setWindowTitle(f"🎬 {title}")
        self.resize(840, 560)
        self.setWindowFlags(
            self.windowFlags()
            | QtCore.Qt.WindowType.WindowMaximizeButtonHint
            | QtCore.Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setStyleSheet("QDialog { background-color: #0b1120; color: #f8fafc; }")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        self.player = None
        if HAS_MULTIMEDIA:
            self.video_widget = QVideoWidget()
            self.video_widget.setStyleSheet("background-color: #000000;")
            lay.addWidget(self.video_widget, 1)

            self.player = QMediaPlayer(self)
            self.audio_out = QAudioOutput(self)
            init_vol = load_media_volume()
            self.audio_out.setVolume(init_vol / 100.0)
            self.player.setAudioOutput(self.audio_out)
            self.player.setVideoOutput(self.video_widget)

            # Floating auto-hide Volume HUD (briefly shown when video starts playing & saves level!)
            self.vol_hud = FloatingVolumeHUD(initial_vol=init_vol, parent=self)
            self.vol_hud.volume_changed.connect(save_media_volume)

            # Controls bar
            ctrl = QtWidgets.QHBoxLayout()
            self.btn_play = QtWidgets.QPushButton("⏸ Pause")
            self.btn_play.setStyleSheet(
                "QPushButton { background: #0284c7; color: #fff; padding: 6px 14px; border-radius: 5px; font-weight: bold; }"
                "QPushButton:hover { background: #0369a1; }"
            )
            self.btn_play.clicked.connect(self._toggle_play)

            self.slider_pos = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
            self.slider_pos.setRange(0, 0)
            self.slider_pos.sliderMoved.connect(self.player.setPosition)

            self.lbl_time = QtWidgets.QLabel("00:00 / 00:00")
            self.lbl_time.setStyleSheet("color: #cbd5e1; font-weight: bold;")

            btn_vol = QtWidgets.QPushButton("🔊")
            btn_vol.setToolTip("Show Volume Level")
            btn_vol.setStyleSheet("background: #1e293b; color: #38bdf8; padding: 6px 10px; border-radius: 5px; font-weight: bold;")
            btn_vol.clicked.connect(lambda: self.vol_hud.show_for_audio(self.audio_out, self, load_media_volume()))

            btn_save = QtWidgets.QPushButton("💾 Save")
            btn_save.setStyleSheet("background: #1e293b; color: #fff; padding: 6px 10px; border-radius: 5px; font-weight: bold;")
            btn_save.clicked.connect(self._save_as)

            btn_ext = QtWidgets.QPushButton("📂 External")
            btn_ext.setStyleSheet("background: #1e293b; color: #fff; padding: 6px 10px; border-radius: 5px; font-weight: bold;")
            btn_ext.clicked.connect(self._open_ext)

            ctrl.addWidget(self.btn_play)
            ctrl.addWidget(self.slider_pos, 1)
            ctrl.addWidget(self.lbl_time)
            ctrl.addWidget(btn_vol)
            ctrl.addWidget(btn_save)
            ctrl.addWidget(btn_ext)
            lay.addLayout(ctrl)

            self.player.positionChanged.connect(self._on_pos_changed)
            self.player.durationChanged.connect(self._on_dur_changed)
            self.player.playbackStateChanged.connect(self._on_state_changed)
            self.player.errorOccurred.connect(self._on_error)

            self.player.setSource(QtCore.QUrl.fromLocalFile(video_path))
            self.player.play()
            QtCore.QTimer.singleShot(120, lambda: self.vol_hud.show_for_audio(self.audio_out, self, load_media_volume()))
        else:
            lbl = QtWidgets.QLabel("PyQt6 QtMultimedia not available. Click below to open with Windows Media Player.")
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(lbl, 1)
            btn_ext = QtWidgets.QPushButton("📂 Open in System Player")
            btn_ext.clicked.connect(self._open_ext)
            lay.addWidget(btn_ext)

    def _toggle_play(self):
        if not self.player:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_state_changed(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText("⏸ Pause")
        else:
            self.btn_play.setText("▶ Play")

    def _on_dur_changed(self, dur_ms: int):
        self.slider_pos.setRange(0, max(0, dur_ms))
        self._update_time_label(self.player.position(), dur_ms)

    def _on_pos_changed(self, pos_ms: int):
        if not self.slider_pos.isSliderDown():
            self.slider_pos.setValue(pos_ms)
        self._update_time_label(pos_ms, self.player.duration())

    def _update_time_label(self, pos_ms: int, dur_ms: int):
        self.lbl_time.setText(f"{format_duration(pos_ms / 1000.0)} / {format_duration(dur_ms / 1000.0)}")

    def _on_error(self, err, err_str):
        QtWidgets.QMessageBox.warning(
            self,
            "Video Codec Notice",
            f"មិនអាចចាក់ Codec វីដេអូនេះក្នុង App បានទេ ({err_str})!\nសូមចុច '📂 External' ដើម្បីបើកតាម Windows Player។",
        )

    def _save_as(self):
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Video As", os.path.basename(self.video_path), "Videos (*.mp4 *.mov *.mkv *.avi);;All Files (*)"
        )
        if dest:
            shutil.copy2(self.video_path, dest)
            QtWidgets.QMessageBox.information(self, "Saved", f"✅ Saved to:\n{dest}")

    def _open_ext(self):
        try:
            os.startfile(self.video_path)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Error", str(e))

    def closeEvent(self, event):
        if self.player:
            self.player.stop()
        super().closeEvent(event)


# ==============================================================================
# CLICKABLE MEDIA LABEL HELPER
# ==============================================================================
class _ClickableLabel(QtWidgets.QLabel):
    clicked = QtCore.pyqtSignal()

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


# ==============================================================================
# REAL-TIME WEBSOCKET BACKGROUND THREAD
# ==============================================================================
class WebSocketWorker(QtCore.QThread):
    connected = QtCore.pyqtSignal()
    disconnected = QtCore.pyqtSignal()
    event_received = QtCore.pyqtSignal(dict)

    def __init__(self, server_url: str, user_id: str, parent=None):
        super().__init__(parent)
        self.server_url = server_url
        self.user_id = user_id
        self._running = True
        self._ws = None
        self._send_lock = threading.Lock()

    def run(self):
        ws_url = http_to_ws_url(self.server_url, self.user_id)
        while self._running:
            try:
                self._ws = websocket.WebSocketApp(
                    ws_url,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_close=self._on_close,
                    on_error=self._on_error,
                )
                self._ws.run_forever(ping_interval=25, ping_timeout=10)
            except Exception:
                pass
            if self._running:
                time.sleep(2.5)

    def _on_open(self, ws):
        self.connected.emit()

    def _on_message(self, ws, message: str):
        try:
            data = json.loads(message)
            if isinstance(data, dict):
                self.event_received.emit(data)
        except Exception:
            pass

    def _on_close(self, ws, close_status_code, close_msg):
        self.disconnected.emit()

    def _on_error(self, ws, error):
        pass

    def send_json(self, payload: dict) -> bool:
        with self._send_lock:
            try:
                if self._ws and self._ws.sock and self._ws.sock.connected:
                    self._ws.send(json.dumps(payload, ensure_ascii=False))
                    return True
            except Exception:
                pass
        return False

    def stop(self):
        self._running = False
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass
        self.wait(1500)


def _make_circular_avatar_pixmap(image_path: str, name: str, size: int = 32, bg_hex: str = "#00557f") -> QtGui.QPixmap:
    """Creates a crisp anti-aliased circular avatar QPixmap from image_path or initial letter."""
    out = QtGui.QPixmap(size, size)
    out.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(out)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

    clip = QtGui.QPainterPath()
    clip.addEllipse(0.0, 0.0, float(size), float(size))
    painter.setClipPath(clip)

    loaded = False
    if image_path and os.path.exists(image_path):
        src = QtGui.QPixmap(image_path)
        if not src.isNull():
            scaled = src.scaled(
                size, size,
                QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            x = (scaled.width() - size) // 2
            y = (scaled.height() - size) // 2
            painter.drawPixmap(0, 0, scaled, x, y, size, size)
            loaded = True

    if not loaded:
        painter.fillRect(0, 0, size, size, QtGui.QColor(bg_hex))
        initial = (name or "?").strip()[:1].upper() or "?"
        painter.setPen(QtGui.QColor("#ffffff"))
        painter.setFont(QtGui.QFont("Segoe UI", max(9, size // 3), QtGui.QFont.Weight.Bold))
        painter.drawText(QtCore.QRect(0, 0, size, size), QtCore.Qt.AlignmentFlag.AlignCenter, initial)

    # Subtle white ring border
    painter.setClipping(False)
    painter.setPen(QtGui.QPen(QtGui.QColor("#cbd5e1"), 1.2))
    painter.drawEllipse(QtCore.QRectF(0.6, 0.6, size - 1.2, size - 1.2))
    painter.end()
    return out


def _make_status_avatar_pixmap(
    image_path: str,
    name: str,
    size: int = 42,
    is_group: bool = False,
    show_dot: bool = True,
    online: bool = False,
    ring_hex: str = "#7dd3fc",
    dot_border_hex: str = "#00557f",
) -> QtGui.QPixmap:
    """Creates a crisp circular avatar with sky-blue ring & bottom-right Online/Offline status dot."""
    out = QtGui.QPixmap(size, size)
    out.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(out)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

    pad = 1.5
    d = float(size) - pad * 2
    clip = QtGui.QPainterPath()
    clip.addEllipse(pad, pad, d, d)
    painter.setClipPath(clip)

    loaded = False
    if image_path and os.path.exists(image_path):
        src = QtGui.QPixmap(image_path)
        if not src.isNull():
            scaled = src.scaled(
                size, size,
                QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            x = (scaled.width() - size) // 2
            y = (scaled.height() - size) // 2
            painter.drawPixmap(0, 0, scaled, x, y, size, size)
            loaded = True

    if not loaded:
        bg_color = "#0284c7" if is_group else "#008dce"
        painter.fillRect(0, 0, size, size, QtGui.QColor(bg_color))
        painter.setPen(QtGui.QColor("#ffffff"))
        if is_group:
            painter.setFont(QtGui.QFont("Segoe UI Emoji", max(11, int(size * 0.40))))
            painter.drawText(QtCore.QRect(0, 0, size, size), QtCore.Qt.AlignmentFlag.AlignCenter, "👥")
        else:
            initial = (name or "?").strip()[:1].upper() or "?"
            painter.setFont(QtGui.QFont("Segoe UI", max(11, int(size * 0.36)), QtGui.QFont.Weight.Bold))
            painter.drawText(QtCore.QRect(0, 0, size, size), QtCore.Qt.AlignmentFlag.AlignCenter, initial)

    # Crisp outer ring
    painter.setClipping(False)
    painter.setPen(QtGui.QPen(QtGui.QColor(ring_hex), 1.8))
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QtCore.QRectF(pad, pad, d, d))

    # Bottom-right online/offline status dot (matches Web Chat style)
    if show_dot and not is_group:
        dot_d = max(10.0, size * 0.28)
        dx = float(size) - dot_d - 0.5
        dy = float(size) - dot_d - 0.5
        painter.setPen(QtGui.QPen(QtGui.QColor(dot_border_hex), 2.2))
        painter.setBrush(QtGui.QBrush(QtGui.QColor("#22c55e" if online else "#94a3b8")))
        painter.drawEllipse(QtCore.QRectF(dx, dy, dot_d, dot_d))

    painter.end()
    return out


class ContactItemWidget(QtWidgets.QWidget):
    """Modern Telegram/Web-Chat-style contact card with circular avatar + online dot, time & unread badge."""

    def __init__(self, contact: dict, avatar_path: str = "", selected: bool = False, my_user_id: str = "", parent=None):
        super().__init__(parent)
        self.contact = contact
        self._selected = selected
        self._pinned = bool(contact.get("pinned", False))
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(4, 2, 4, 2)
        outer.setSpacing(0)

        self.card = QtWidgets.QFrame()
        self.card.setObjectName("ContactCard")
        outer.addWidget(self.card)

        row = QtWidgets.QHBoxLayout(self.card)
        row.setContentsMargins(9, 7, 10, 7)
        row.setSpacing(10)

        # Left: Circular Avatar + Online Dot
        ctype = contact.get("type", "user")
        cname = contact.get("name") or contact.get("id", "")
        is_grp = (ctype == "group")
        is_online = bool(contact.get("online", False))
        av_lbl = QtWidgets.QLabel()
        av_lbl.setFixedSize(42, 42)
        av_lbl.setStyleSheet("background: transparent;")
        av_lbl.setPixmap(
            _make_status_avatar_pixmap(
                avatar_path,
                cname,
                size=42,
                is_group=is_grp,
                show_dot=(not is_grp),
                online=is_online,
                ring_hex="#bae6fd",
                dot_border_hex="#00557f",
            )
        )
        row.addWidget(av_lbl, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        # Right column: Name + Time (top) | Preview + Unread badge (bottom)
        col = QtWidgets.QVBoxLayout()
        col.setContentsMargins(0, 1, 0, 1)
        col.setSpacing(3)

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        pin_prefix = "📌 " if self._pinned else ""
        mute_suffix = " 🔇" if contact.get("muted") else ""
        lbl_name = QtWidgets.QLabel(f"{pin_prefix}{cname}{mute_suffix}")
        lbl_name.setStyleSheet(
            "color: #ffffff; font-family: 'Segoe UI', 'Khmer OS Siemreap', sans-serif; "
            "font-size: 10pt; font-weight: 800; background: transparent;"
        )
        lbl_name.setMinimumWidth(40)
        top.addWidget(lbl_name, 1)

        t_str = contact.get("last_time", "")
        lbl_time = QtWidgets.QLabel(t_str)
        lbl_time.setStyleSheet(
            "color: #dbeafe; font-family: 'Segoe UI', sans-serif; font-size: 8.5pt; background: transparent;"
        )
        top.addWidget(lbl_time, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        col.addLayout(top)

        bot = QtWidgets.QHBoxLayout()
        bot.setContentsMargins(0, 0, 0, 0)
        bot.setSpacing(6)

        preview = contact.get("last_msg", "")
        if not preview:
            preview = f"ID: {contact.get('id', '')}" if not is_grp else f"{contact.get('member_count', '')} members"
        if len(preview) > 30:
            preview = preview[:29] + "…"
        lbl_prev = QtWidgets.QLabel(preview)
        lbl_prev.setStyleSheet(
            "color: #e2e8f0; font-family: 'Segoe UI Emoji', 'Segoe UI', 'Khmer OS Siemreap', sans-serif; "
            "font-size: 9pt; background: transparent;"
        )
        bot.addWidget(lbl_prev, 1)

        unread = int(contact.get("unread_count", 0) or 0)
        if unread > 0:
            badge_bg = "#64748b" if contact.get("muted") else "#ef4444"
            lbl_unread = QtWidgets.QLabel(str(unread))
            lbl_unread.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            lbl_unread.setMinimumSize(20, 20)
            lbl_unread.setStyleSheet(
                f"background-color: {badge_bg}; color: #ffffff; border-radius: 10px; "
                f"padding: 0 5px; font-size: 8pt; font-weight: 800;"
            )
            bot.addWidget(lbl_unread, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        elif my_user_id and str(contact.get("last_sender_id", "")).upper() == my_user_id.upper():
            is_seen = bool(contact.get("last_seen", False))
            lbl_st = QtWidgets.QLabel("✓✓ Seen" if is_seen else "✓ Sent")
            lbl_st.setStyleSheet(
                ("color: #a7f3d0; font-size: 8pt; font-weight: 800; background: transparent;"
                 if is_seen else
                 "color: #dbeafe; font-size: 8pt; font-weight: 700; background: transparent;")
            )
            bot.addWidget(lbl_st, 0, QtCore.Qt.AlignmentFlag.AlignRight)

        col.addLayout(bot)
        row.addLayout(col, 1)

        self.set_selected(selected)

    def set_selected(self, selected: bool):
        self._selected = selected
        if selected:
            self.card.setStyleSheet(
                "QFrame#ContactCard { background-color: #008dce; border-radius: 10px; border: 1px solid #38bdf8; }"
            )
        elif self._pinned:
            self.card.setStyleSheet(
                "QFrame#ContactCard { background-color: rgba(56, 189, 248, 0.20); border-radius: 10px; "
                "border-left: 3px solid #38bdf8; }"
                "QFrame#ContactCard:hover { background-color: rgba(56, 189, 248, 0.30); }"
            )
        else:
            self.card.setStyleSheet(
                "QFrame#ContactCard { background-color: rgba(255, 255, 255, 0.08); border-radius: 10px; }"
                "QFrame#ContactCard:hover { background-color: rgba(255, 255, 255, 0.16); }"
            )


# ==============================================================================
# CHAT BUBBLE WIDGET (SHOWS PROFILE AVATAR + CONTENT + SEEN STATUS + RIGHT-CLICK)
# ==============================================================================
class ChatBubbleWidget(QtWidgets.QWidget):
    def __init__(
        self,
        msg: dict,
        is_me: bool,
        local_media_path: str,
        sender_avatar_path: str,
        on_open_image,
        on_play_video,
        on_open_file,
        on_context_menu,
        on_voice_play=None,
        parent=None,
    ):
        super().__init__(parent)
        self.msg = msg
        self.is_me = is_me
        self.local_media_path = local_media_path
        self.on_context_menu = on_context_menu
        self.lbl_seen = None

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(8, 3, 8, 3)
        outer.setSpacing(6)

        # Circular Profile Avatar beside the chat card
        sender_name = str(msg.get("sender_name") or msg.get("sender_id") or "")
        avatar_bg = "#008dce" if is_me else "#00557f"
        av_lbl = QtWidgets.QLabel()
        av_lbl.setFixedSize(32, 32)
        av_lbl.setToolTip(f"{sender_name} (ID: {msg.get('sender_id', '')})")
        av_lbl.setPixmap(_make_circular_avatar_pixmap(sender_avatar_path, sender_name, 32, avatar_bg))

        card = QtWidgets.QFrame()
        card.setMaximumWidth(460)
        bg = "#008dce" if is_me else "#e2e8f0"
        fg = "#ffffff" if is_me else "#0f172a"
        meta_fg = "#dff4ff" if is_me else "#475569"

        card.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border-radius: 10px; }}"
        )
        card_lay = QtWidgets.QVBoxLayout(card)
        card_lay.setContentsMargins(10, 6, 10, 6)
        card_lay.setSpacing(4)

        # Header (Sender Name)
        t_short = str(msg.get("time_short") or "")
        lbl_meta = QtWidgets.QLabel(sender_name)
        lbl_meta.setStyleSheet(
            f"color: {meta_fg}; font-size: 8pt; font-weight: bold; background: transparent;"
        )
        card_lay.addWidget(lbl_meta)

        m_type = msg.get("msg_type", "text")
        content = str(msg.get("content", ""))
        file_name = str(msg.get("file_name", ""))

        # Auto-upgrade file to image/video by extension if needed
        if m_type == "file" and file_name:
            detected = detect_media_type(file_name)
            if detected in ("image", "video"):
                m_type = detected

        # Body content
        if m_type == "image" and local_media_path and os.path.exists(local_media_path):
            pix = QtGui.QPixmap(local_media_path)
            img_lbl = _ClickableLabel()
            img_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            img_lbl.setToolTip("ចុចដើម្បីមើលរូបភាពពេញ (Click to view full image)")
            if not pix.isNull():
                scaled = pix.scaled(
                    260, 220,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
                img_lbl.setPixmap(scaled)
            else:
                img_lbl.setText(f"🖼️ {file_name or 'View Image'}")
                img_lbl.setStyleSheet(f"color: {fg}; font-weight: bold; background: transparent;")
            img_lbl.clicked.connect(lambda: on_open_image(local_media_path, file_name or "Image"))
            card_lay.addWidget(img_lbl)

            cap = QtWidgets.QLabel(f"🖼️ {file_name}")
            cap.setStyleSheet(f"color: {meta_fg}; font-size: 8pt; background: transparent;")
            card_lay.addWidget(cap)

        elif m_type == "video" and local_media_path and os.path.exists(local_media_path):
            v_pix, dur_str = build_video_thumbnail_pixmap(local_media_path, max_w=260, max_h=180)
            vid_lbl = _ClickableLabel()
            vid_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            vid_lbl.setToolTip("ចុចដើម្បីចាក់វីដេអូ (Click to play video)")
            vid_lbl.setPixmap(v_pix)
            vid_lbl.clicked.connect(lambda: on_play_video(local_media_path, file_name or "Video"))
            card_lay.addWidget(vid_lbl)

            cap_txt = f"🎬 {file_name}" + (f" ({dur_str})" if dur_str else "")
            cap = QtWidgets.QLabel(cap_txt)
            cap.setStyleSheet(f"color: {fg}; font-size: 8.5pt; font-weight: bold; background: transparent;")
            card_lay.addWidget(cap)

        elif m_type == "voice" and local_media_path and os.path.exists(local_media_path):
            vp = InlineVoicePlayerWidget(
                local_media_path,
                duration_label=content,
                is_me=is_me,
                get_volume_cb=load_media_volume,
                on_play_started=on_voice_play,
            )
            card_lay.addWidget(vp)

        elif m_type == "file" and local_media_path:
            file_lbl = _ClickableLabel(f"📎  {file_name or 'Download File'}")
            file_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            file_lbl.setStyleSheet(
                f"color: {fg}; font-size: 9.5pt; font-weight: bold; text-decoration: underline; background: transparent; padding: 3px 0;"
            )
            file_lbl.setToolTip("ចុចដើម្បីបើក File")
            file_lbl.clicked.connect(lambda: on_open_file(local_media_path))
            card_lay.addWidget(file_lbl)

        elif m_type == "call":
            is_missed = ("Missed" in content) or ("Declined" in content)
            pill_bg = "rgba(239, 68, 68, 0.22)" if is_missed else ("rgba(255, 255, 255, 0.18)" if is_me else "#e0f2fe")
            pill_fg = "#fecaca" if (is_missed and is_me) else ("#dc2626" if is_missed else ("#ffffff" if is_me else "#0369a1"))
            call_lbl = QtWidgets.QLabel(content or "📞 Call")
            call_lbl.setWordWrap(True)
            call_lbl.setStyleSheet(
                f"background-color: {pill_bg}; color: {pill_fg}; "
                f"font-size: 9.5pt; font-weight: 800; padding: 6px 10px; border-radius: 8px;"
            )
            card_lay.addWidget(call_lbl)

        elif m_type == "location":
            loc_lbl = _ClickableLabel(f"📍  {content}")
            loc_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            loc_lbl.setWordWrap(True)
            loc_lbl.setStyleSheet(
                f"color: {fg}; font-size: 9.5pt; font-weight: bold; text-decoration: underline; background: transparent;"
            )
            maps_url = (
                content
                if content.startswith(("http://", "https://"))
                else f"https://www.google.com/maps/search/{urllib.parse.quote(content)}"
            )
            loc_lbl.clicked.connect(lambda u=maps_url: webbrowser.open(u))
            card_lay.addWidget(loc_lbl)

        else:
            # Handle optional quoted reply or forwarded header line
            if content.startswith(("↩ ", "↪ ")):
                lines = content.split("\n", 1)
                quote_lbl = QtWidgets.QLabel(lines[0])
                quote_lbl.setWordWrap(True)
                quote_lbl.setStyleSheet(
                    f"background-color: rgba(0, 0, 0, 0.14); color: {meta_fg}; "
                    f"border-left: 3px solid #38bdf8; padding: 3px 6px; border-radius: 3px; font-size: 8.5pt;"
                )
                card_lay.addWidget(quote_lbl)
                content_body = lines[1] if len(lines) > 1 else ""
            else:
                content_body = content

            txt_lbl = QtWidgets.QLabel(content_body)
            txt_lbl.setWordWrap(True)
            txt_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            txt_lbl.setStyleSheet(f"color: {fg}; font-size: 9.5pt; background: transparent;")
            card_lay.addWidget(txt_lbl)

        # Footer inside card: Time + Seen Status (✓ Sent / ✓✓ Seen)
        foot_row = QtWidgets.QHBoxLayout()
        foot_row.setContentsMargins(0, 2, 0, 0)
        foot_row.setSpacing(6)
        foot_row.addStretch(1)
        lbl_t = QtWidgets.QLabel(t_short)
        lbl_t.setStyleSheet(f"color: {meta_fg}; font-size: 7.5pt; background: transparent;")
        foot_row.addWidget(lbl_t)

        if is_me:
            self.lbl_seen = QtWidgets.QLabel()
            foot_row.addWidget(self.lbl_seen)
            self.update_seen_status(msg.get("seen_by") or [])

        card_lay.addLayout(foot_row)

        if is_me:
            outer.addStretch(1)
            outer.addWidget(card)
            outer.addWidget(av_lbl, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        else:
            outer.addWidget(av_lbl, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
            outer.addWidget(card)
            outer.addStretch(1)

        # Right-click context menu on the bubble and its children
        self.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._emit_menu)
        card.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        card.customContextMenuRequested.connect(
            lambda pos, c=card: self.on_context_menu(self.msg, self.local_media_path, c.mapToGlobal(pos))
        )

    def update_seen_status(self, seen_by: list):
        if not self.is_me or self.lbl_seen is None:
            return
        sender_id = str(self.msg.get("sender_id", "")).upper()
        readers = [str(u).upper() for u in (seen_by or []) if str(u).upper() != sender_id]
        self.msg["seen_by"] = seen_by or []
        if readers:
            txt = f"✓✓ Seen ({len(readers)})" if len(readers) > 1 else "✓✓ Seen"
            self.lbl_seen.setText(txt)
            self.lbl_seen.setStyleSheet(
                "color: #a7f3d0; font-size: 7.5pt; font-weight: bold; background: transparent;"
            )
            self.lbl_seen.setToolTip("Seen by: " + ", ".join(readers))
        else:
            self.lbl_seen.setText("✓ Sent")
            self.lbl_seen.setStyleSheet(
                "color: #dff4ff; font-size: 7.5pt; background: transparent;"
            )

    def _emit_menu(self, pos):
        self.on_context_menu(self.msg, self.local_media_path, self.mapToGlobal(pos))

    def set_highlight(self, highlighted: bool):
        if highlighted:
            self.setStyleSheet("ChatBubbleWidget { background-color: rgba(250, 204, 21, 0.35); border-radius: 6px; }")
        else:
            self.setStyleSheet("")


def _effective_media_kind(msg: dict) -> str:
    mt = str(msg.get("msg_type", "text") or "text")
    if mt in ("image", "video"):
        return mt
    if mt == "file" and msg.get("file_name"):
        det = detect_media_type(str(msg.get("file_name", "")))
        if det in ("image", "video"):
            return det
    return mt


def _parse_msg_ts(ts_str: str) -> float:
    try:
        return datetime.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").timestamp()
    except Exception:
        return 0.0


def _can_merge_into_album(prev_msgs: list, new_msg: dict) -> bool:
    """True if new_msg (image/video) belongs in the same compact album as prev_msgs."""
    if not prev_msgs:
        return False
    if _effective_media_kind(new_msg) not in ("image", "video"):
        return False
    first = prev_msgs[0]
    last = prev_msgs[-1]
    if _effective_media_kind(first) not in ("image", "video"):
        return False
    if str(first.get("sender_id", "")).upper() != str(new_msg.get("sender_id", "")).upper():
        return False
    a1 = str(first.get("album_id", "") or "").strip()
    a2 = str(new_msg.get("album_id", "") or "").strip()
    if a1 or a2:
        return bool(a1 and a1 == a2)
    # Legacy / untagged consecutive media within <= 10s (cap at 10 per auto-album)
    if len(prev_msgs) >= 10:
        return False
    t1 = _parse_msg_ts(str(last.get("created_at", "")))
    t2 = _parse_msg_ts(str(new_msg.get("created_at", "")))
    return t1 > 0 and t2 > 0 and abs(t2 - t1) <= 10.0


def _compute_album_rows(count: int) -> list:
    """Returns exact row column counts so ANY count >= 2 forms a balanced compact grid with zero empty gaps."""
    if count <= 1:
        return [1]
    if count == 2:
        return [2]
    if count == 3:
        return [1, 2]
    if count == 4:
        return [2, 2]
    rem = count % 3
    if rem == 0:
        return [3] * (count // 3)
    if rem == 2:
        return [2] + [3] * ((count - 2) // 3)
    return [2, 2] + [3] * ((count - 4) // 3)


def _make_album_tile_pixmap(local_path: str, is_video: bool, w: int, h: int) -> QtGui.QPixmap:
    """Renders a crisp center-cropped, rounded-corner thumbnail tile for Photo or Video albums."""
    dur_str = ""
    src = QtGui.QPixmap()
    if local_path and os.path.exists(local_path):
        if is_video:
            if cv2 is not None:
                try:
                    cap = cv2.VideoCapture(local_path)
                    if cap.isOpened():
                        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
                        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                        if fps > 0 and frames > 0:
                            dur_str = format_duration(frames / fps)
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                            fh, fw, ch = rgb.shape
                            qimg = QtGui.QImage(rgb.data, fw, fh, ch * fw, QtGui.QImage.Format.Format_RGB888).copy()
                            src = QtGui.QPixmap.fromImage(qimg)
                    cap.release()
                except Exception:
                    pass
        else:
            src = QtGui.QPixmap(local_path)

    out = QtGui.QPixmap(w, h)
    out.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(out)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

    path = QtGui.QPainterPath()
    path.addRoundedRect(0.0, 0.0, float(w), float(h), 7.0, 7.0)
    p.setClipPath(path)

    if not src.isNull():
        scaled = src.scaled(
            w, h,
            QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        sx = max(0, (scaled.width() - w) // 2)
        sy = max(0, (scaled.height() - h) // 2)
        p.drawPixmap(0, 0, scaled, sx, sy, w, h)
    else:
        p.fillRect(0, 0, w, h, QtGui.QColor("#1e293b"))
        p.setPen(QtGui.QColor("#94a3b8"))
        p.setFont(QtGui.QFont("Segoe UI Emoji", 18))
        p.drawText(QtCore.QRect(0, 0, w, h), QtCore.Qt.AlignmentFlag.AlignCenter, "🎬" if is_video else "🖼️")

    if is_video:
        p.fillRect(0, 0, w, h, QtGui.QColor(0, 0, 0, 62))
        cx, cy = w // 2, h // 2
        rad = 18 if min(w, h) >= 110 else 15
        p.setBrush(QtGui.QBrush(QtGui.QColor(0, 0, 0, 170)))
        p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 235), 1.8))
        p.drawEllipse(QtCore.QPoint(cx, cy), rad, rad)
        tri_s = 7 if rad >= 18 else 6
        tri = QtGui.QPolygon([
            QtCore.QPoint(cx - tri_s + 2, cy - tri_s),
            QtCore.QPoint(cx - tri_s + 2, cy + tri_s),
            QtCore.QPoint(cx + tri_s + 2, cy),
        ])
        p.setBrush(QtGui.QBrush(QtGui.QColor("#ffffff")))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.drawPolygon(tri)

        badge = dur_str or "VIDEO"
        font = QtGui.QFont("Segoe UI", 7, QtGui.QFont.Weight.Bold)
        p.setFont(font)
        fm = QtGui.QFontMetrics(font)
        tw = fm.horizontalAdvance(badge) + 8
        th = fm.height() + 2
        rect = QtCore.QRect(w - tw - 4, h - th - 4, tw, th)
        p.setBrush(QtGui.QBrush(QtGui.QColor(0, 0, 0, 185)))
        p.drawRoundedRect(rect, 4, 4)
        p.setPen(QtGui.QColor("#ffffff"))
        p.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, badge)

    p.end()
    return out


class AlbumBubbleWidget(QtWidgets.QWidget):
    """Compact Telegram/Messenger-style Photo & Video Album card for 2+ media items."""

    def __init__(
        self,
        items: list,  # list of (msg_dict, local_media_path)
        is_me: bool,
        sender_avatar_path: str,
        on_open_album_image,
        on_play_video,
        on_context_menu,
        parent=None,
    ):
        super().__init__(parent)
        self.items = list(items)
        self.msgs = [m for m, _ in self.items]
        self.msg = self.msgs[-1]
        self.is_me = is_me
        self.on_context_menu = on_context_menu
        self.lbl_seen = None

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(6, 3, 6, 3)
        outer.setSpacing(6)

        sender_name = str(self.msg.get("sender_name") or self.msg.get("sender_id") or "")
        av_lbl = QtWidgets.QLabel()
        av_lbl.setFixedSize(32, 32)
        av_lbl.setStyleSheet("background: transparent;")
        avatar_bg = "#0078b5" if is_me else "#475569"
        av_lbl.setPixmap(_make_circular_avatar_pixmap(sender_avatar_path, sender_name, 32, avatar_bg))

        card = QtWidgets.QFrame()
        card.setMaximumWidth(320)
        bg = "#008dce" if is_me else "#e2e8f0"
        meta_fg = "#dff4ff" if is_me else "#475569"
        card.setStyleSheet(f"QFrame {{ background-color: {bg}; border-radius: 10px; }}")
        card_lay = QtWidgets.QVBoxLayout(card)
        card_lay.setContentsMargins(8, 6, 8, 6)
        card_lay.setSpacing(5)

        # Header row: Sender name + exact album count pill
        img_cnt = sum(1 for m, _ in self.items if _effective_media_kind(m) == "image")
        vid_cnt = sum(1 for m, _ in self.items if _effective_media_kind(m) == "video")
        parts = []
        if img_cnt:
            parts.append(f"🖼️ {img_cnt}")
        if vid_cnt:
            parts.append(f"🎬 {vid_cnt}")
        hdr_row = QtWidgets.QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        lbl_meta = QtWidgets.QLabel(sender_name)
        lbl_meta.setStyleSheet(f"color: {meta_fg}; font-size: 8pt; font-weight: bold; background: transparent;")
        lbl_cnt = QtWidgets.QLabel(" • ".join(parts))
        lbl_cnt.setStyleSheet(
            f"color: {meta_fg}; font-size: 7.5pt; font-weight: bold; "
            f"background-color: rgba(0,0,0,0.14); padding: 1px 6px; border-radius: 7px;"
        )
        hdr_row.addWidget(lbl_meta)
        hdr_row.addStretch(1)
        hdr_row.addWidget(lbl_cnt)
        card_lay.addLayout(hdr_row)

        # Precompute image gallery list for Prev/Next navigation inside ImageViewerDialog
        album_images = [
            (lp, m.get("file_name") or "Image")
            for m, lp in self.items
            if _effective_media_kind(m) == "image" and lp and os.path.exists(lp)
        ]

        # Compact mosaic QGridLayout (6 virtual columns -> span 6/3/2 for 1/2/3 tiles per row!)
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)

        rows_spec = _compute_album_rows(len(self.items))
        total_w = 290
        idx = 0
        for r_idx, cols_in_row in enumerate(rows_spec):
            col_span = 6 // cols_in_row
            tile_w = (total_w - (cols_in_row - 1) * 3) // cols_in_row
            if cols_in_row == 1:
                tile_h = 148
            elif cols_in_row == 2:
                tile_h = 136 if len(rows_spec) <= 2 else 116
            else:
                tile_h = 94

            for c_i in range(cols_in_row):
                if idx >= len(self.items):
                    break
                m, lp = self.items[idx]
                idx += 1
                is_vid = (_effective_media_kind(m) == "video")
                fname = str(m.get("file_name") or ("Video" if is_vid else "Image"))

                tile = _ClickableLabel()
                tile.setFixedSize(tile_w, tile_h)
                tile.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                tile.setToolTip(f"{'🎬 Play' if is_vid else '🖼️ View'}: {fname}")
                tile.setPixmap(_make_album_tile_pixmap(lp, is_vid, tile_w, tile_h))

                if is_vid:
                    tile.clicked.connect(lambda p=lp, fn=fname: on_play_video(p, fn))
                else:
                    gal_idx = next((gi for gi, (gp, _) in enumerate(album_images) if gp == lp), 0)
                    tile.clicked.connect(
                        lambda p=lp, fn=fname, gal=album_images, gi=gal_idx: on_open_album_image(p, fn, gal, gi)
                    )

                tile.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
                tile.customContextMenuRequested.connect(
                    lambda pos, tl=tile, mm=m, pp=lp: self.on_context_menu(mm, pp, tl.mapToGlobal(pos))
                )
                grid.addWidget(tile, r_idx, c_i * col_span, 1, col_span)

        card_lay.addLayout(grid)

        # Footer inside card: Time + Seen Status
        t_short = str(self.msg.get("time_short") or "")
        foot_row = QtWidgets.QHBoxLayout()
        foot_row.setContentsMargins(0, 2, 0, 0)
        foot_row.setSpacing(6)
        foot_row.addStretch(1)
        lbl_t = QtWidgets.QLabel(t_short)
        lbl_t.setStyleSheet(f"color: {meta_fg}; font-size: 7.5pt; background: transparent;")
        foot_row.addWidget(lbl_t)
        if is_me:
            self.lbl_seen = QtWidgets.QLabel()
            foot_row.addWidget(self.lbl_seen)
            self.update_seen_status(self.msg.get("seen_by") or [])
        card_lay.addLayout(foot_row)

        if is_me:
            outer.addStretch(1)
            outer.addWidget(card)
            outer.addWidget(av_lbl, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        else:
            outer.addWidget(av_lbl, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
            outer.addWidget(card)
            outer.addStretch(1)

    def update_seen_status(self, seen_by: list):
        if not self.is_me or self.lbl_seen is None:
            return
        sender_id = str(self.msg.get("sender_id", "")).upper()
        readers = [str(u).upper() for u in (seen_by or []) if str(u).upper() != sender_id]
        for m in self.msgs:
            m["seen_by"] = seen_by or []
        if readers:
            txt = f"✓✓ Seen ({len(readers)})" if len(readers) > 1 else "✓✓ Seen"
            self.lbl_seen.setText(txt)
            self.lbl_seen.setStyleSheet("color: #a7f3d0; font-size: 7.5pt; font-weight: bold; background: transparent;")
        else:
            self.lbl_seen.setText("✓ Sent")
            self.lbl_seen.setStyleSheet("color: #dff4ff; font-size: 7.5pt; background: transparent;")

    def set_highlight(self, highlighted: bool):
        if highlighted:
            self.setStyleSheet("AlbumBubbleWidget { background-color: rgba(250, 204, 21, 0.35); border-radius: 6px; }")
        else:
            self.setStyleSheet("")


# ==============================================================================
# SHARED CHAT CONTROLLER (FOR BOTH ADMIN AND AGENT UIs)
# ==============================================================================
class ChatPanelController(QtCore.QObject):
    def __init__(
        self,
        window: QtWidgets.QWidget,
        ui,
        server_url: str,
        user_info: dict,
        on_extra_ws_event=None,
    ):
        super().__init__(window)
        self.win = window
        self.ui = ui
        self.server_url = server_url.rstrip("/")
        self.user_id = str(user_info["user_id"]).upper()
        self.username = user_info.get("username", self.user_id)
        self.role = user_info.get("role", "agent")
        self.avatar_url = user_info.get("avatar_url", "")
        self.phone = user_info.get("phone", "")
        self.on_extra_ws_event = on_extra_ws_event

        self.contacts = []
        self.active_target = None
        self.current_messages = []
        self._bubble_widgets = {}  # msg_id -> ChatBubbleWidget
        self._downloaded_files = {}  # file_url -> local_path
        self._reply_to = None  # {"sender_name": ..., "preview": ...}
        self._pending_attachments = []  # [{"path": ..., "msg_type": ...}, ...]
        self._pending_requests = []  # incoming friend requests
        self._global_search_results = []
        self._active_call_dlg = None
        self._incoming_call_dlg = None
        self._incoming_call_room = ""
        self._ui_prefs = load_ui_prefs()
        self._night_mode = bool(self._ui_prefs.get("night_mode", False))
        self._msg_sound_player = OneShotSoundPlayer(parent=self.win)
        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._run_global_search)

        self._apply_clean_popup_theme()
        self._fix_icons()
        self._build_responsive_sublayouts()
        self._connect_signals()
        self._apply_theme_mode()
        self._update_profile_header()

        # Start WebSocket worker
        self.ws = WebSocketWorker(self.server_url, self.user_id, parent=self.win)
        self.ws.connected.connect(self._on_ws_connected)
        self.ws.disconnected.connect(self._on_ws_disconnected)
        self.ws.event_received.connect(self._on_ws_event)
        self.ws.start()

        QtCore.QTimer.singleShot(250, self.refresh_contacts)
        QtCore.QTimer.singleShot(450, self.refresh_friend_requests)

    def shutdown(self):
        try:
            if self._active_call_dlg is not None:
                self._active_call_dlg.close()
                self._active_call_dlg = None
        except Exception:
            pass
        try:
            self.ws.stop()
        except Exception:
            pass

    # --------------------------------------------------------------------------
    # CLEAN HIGH-CONTRAST POPUP THEME (FIXES BLACK TEXT ON DARK BLUE DIALOGS)
    # --------------------------------------------------------------------------
    def _apply_clean_popup_theme(self):
        """Scopes main window background to #Form and styles all child popups cleanly (Light / Night Mode)."""
        if getattr(self, "_night_mode", False):
            self.win.setStyleSheet("""
                QWidget#Form {
                    background-color: #08121e;
                }
                QDialog, QMessageBox, QInputDialog {
                    background-color: #0f1c2e;
                    color: #f1f5f9;
                    font-family: 'Segoe UI', 'Khmer OS Siemreap', sans-serif;
                }
                QDialog QLabel, QMessageBox QLabel, QInputDialog QLabel {
                    background-color: transparent;
                    color: #f1f5f9;
                    font-size: 9.5pt;
                }
                QDialog QGroupBox {
                    background-color: #132337;
                    color: #38bdf8;
                    border: 1px solid #1e3a5f;
                    border-radius: 8px;
                    margin-top: 10px;
                    padding-top: 12px;
                    font-weight: 700;
                }
                QDialog QGroupBox::title {
                    subcontrol-origin: margin;
                    left: 10px;
                    padding: 0 6px;
                    color: #38bdf8;
                    background-color: #0f1c2e;
                }
                QDialog QLineEdit, QInputDialog QLineEdit, QDialog QTextEdit, QDialog QComboBox {
                    background-color: #162942;
                    color: #f8fafc;
                    border: 1.5px solid #26466d;
                    border-radius: 6px;
                    padding: 6px 10px;
                    font-size: 9.5pt;
                    selection-background-color: #008dce;
                    selection-color: #ffffff;
                }
                QDialog QLineEdit:focus, QInputDialog QLineEdit:focus, QDialog QTextEdit:focus, QDialog QComboBox:focus {
                    border-color: #38bdf8;
                }
                QDialog QListWidget, QDialog QTabWidget::pane {
                    background-color: #132337;
                    color: #f1f5f9;
                    border: 1px solid #1e3a5f;
                    border-radius: 6px;
                    padding: 4px;
                }
                QDialog QTabBar::tab {
                    background-color: #132337;
                    color: #94a3b8;
                    padding: 6px 12px;
                    border-top-left-radius: 6px;
                    border-top-right-radius: 6px;
                    font-weight: 700;
                }
                QDialog QTabBar::tab:selected {
                    background-color: #008dce;
                    color: #ffffff;
                }
                QDialog QListWidget::item:selected {
                    background-color: #008dce;
                    color: #ffffff;
                    border-radius: 4px;
                }
                QDialog QCheckBox, QDialog QRadioButton {
                    background-color: transparent;
                    color: #f1f5f9;
                }
                QDialog QPushButton, QMessageBox QPushButton, QInputDialog QPushButton {
                    background-color: #008dce;
                    color: #ffffff;
                    border: none;
                    border-radius: 6px;
                    padding: 6px 16px;
                    font-weight: 700;
                    font-size: 9pt;
                    min-width: 72px;
                }
                QDialog QPushButton:hover, QMessageBox QPushButton:hover, QInputDialog QPushButton:hover {
                    background-color: #0284c7;
                }
                QDialog QPushButton:pressed, QMessageBox QPushButton:pressed, QInputDialog QPushButton:pressed {
                    background-color: #00557f;
                }
            """)
            return

        self.win.setStyleSheet("""
            QWidget#Form {
                background-color: rgb(0, 85, 127);
            }
            QDialog, QMessageBox, QInputDialog {
                background-color: #ffffff;
                color: #0f172a;
                font-family: 'Segoe UI', 'Khmer OS Siemreap', sans-serif;
            }
            QDialog QLabel, QMessageBox QLabel, QInputDialog QLabel {
                background-color: transparent;
                color: #0f172a;
                font-size: 9.5pt;
            }
            QDialog QGroupBox {
                background-color: #f8fafc;
                color: #00557f;
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 12px;
                font-weight: 700;
            }
            QDialog QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 6px;
                color: #00557f;
                background-color: #ffffff;
            }
            QDialog QLineEdit, QInputDialog QLineEdit, QDialog QTextEdit, QDialog QComboBox {
                background-color: #ffffff;
                color: #0f172a;
                border: 1.5px solid #cbd5e1;
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 9.5pt;
                selection-background-color: #008dce;
                selection-color: #ffffff;
            }
            QDialog QLineEdit:focus, QInputDialog QLineEdit:focus, QDialog QTextEdit:focus, QDialog QComboBox:focus {
                border-color: #008dce;
            }
            QDialog QListWidget, QDialog QTabWidget::pane {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 4px;
            }
            QDialog QTabBar::tab {
                background-color: #f1f5f9;
                color: #475569;
                padding: 6px 12px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                font-weight: 700;
            }
            QDialog QTabBar::tab:selected {
                background-color: #008dce;
                color: #ffffff;
            }
            QDialog QListWidget::item:selected {
                background-color: #008dce;
                color: #ffffff;
                border-radius: 4px;
            }
            QDialog QCheckBox, QDialog QRadioButton {
                background-color: transparent;
                color: #0f172a;
            }
            QDialog QPushButton, QMessageBox QPushButton, QInputDialog QPushButton {
                background-color: #008dce;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 6px 16px;
                font-weight: 700;
                font-size: 9pt;
                min-width: 72px;
            }
            QDialog QPushButton:hover, QMessageBox QPushButton:hover, QInputDialog QPushButton:hover {
                background-color: #0072a8;
            }
            QDialog QPushButton:pressed, QMessageBox QPushButton:pressed, QInputDialog QPushButton:pressed {
                background-color: #00557f;
            }
        """)

    def toggle_night_mode(self, enabled: bool = None):
        self._night_mode = (not self._night_mode) if enabled is None else bool(enabled)
        save_ui_prefs(night_mode=self._night_mode)
        self._apply_clean_popup_theme()
        self._apply_theme_mode()

    def _apply_theme_mode(self):
        dark = bool(getattr(self, "_night_mode", False))
        prof_box = self.ui.groupBox_profile
        hdr_box = self.ui.groupBox_name
        foot_box = self.ui.groupBox_footer_chat
        if dark:
            prof_box.setStyleSheet(
                "QGroupBox { background-color: #0f1c2e; border: 1px solid #1e3a5f; border-radius: 8px; }"
            )
            self.ui.label_username.setStyleSheet("color: #f8fafc; font-size: 10pt; font-weight: 800; background: transparent;")
            self.ui.label_id.setStyleSheet("color: #38bdf8; font-size: 8.5pt; font-weight: 700; background: transparent;")
            if hasattr(self, "btn_left_menu"):
                self.btn_left_menu.setStyleSheet(
                    "QToolButton { background-color: #162942; color: #f8fafc; border: none; border-radius: 8px; font-size: 15px; font-weight: 800; }"
                    "QToolButton:hover { background-color: #008dce; }"
                )
            if hasattr(self, "search_input"):
                self.search_input.setStyleSheet(
                    "QLineEdit { background-color: #0f1c2e; color: #f8fafc; border: 1px solid #1e3a5f; border-radius: 14px; padding: 5px 12px; font-size: 9pt; }"
                    "QLineEdit:focus { border-color: #38bdf8; }"
                )
            self.contact_list.setStyleSheet("""
                QListWidget { background-color: #0b1623; border: none; border-radius: 6px; color: #ffffff; outline: none; padding: 4px 2px; }
                QListWidget::item { background: transparent; border: none; padding: 0px; margin: 0px; }
                QListWidget::item:selected, QListWidget::item:hover { background: transparent; }
            """)
            hdr_box.setStyleSheet(
                "QGroupBox { background-color: #0f1c2e; border: none; border-bottom: 1px solid #1e3a5f; }"
            )
            self.ui.label_name.setStyleSheet(
                "color: #f8fafc; font-family: 'Segoe UI', 'Khmer OS Siemreap', sans-serif; "
                "font-size: 11pt; font-weight: 800; background: transparent;"
            )
            foot_box.setStyleSheet(
                "QGroupBox { background-color: #0f1c2e; border: none; border-top: 1px solid #1e3a5f; }"
            )
            self.ui.lineEdit_message.setStyleSheet(
                "QLineEdit { background-color: #162942; color: #f8fafc; padding: 4px 12px; "
                "border: 1.5px solid #26466d; border-radius: 16px; font-size: 9.5pt; }"
                "QLineEdit:focus { border-color: #38bdf8; background-color: #1c3554; }"
            )
            self.chat_panel_widget.setStyleSheet("background-color: #08121e;")
            if hasattr(self, "btn_chat_info"):
                self.btn_chat_info.setStyleSheet(
                    "QToolButton { background-color: #162942; color: #38bdf8; border: none; border-radius: 9px; font-size: 14px; font-weight: 800; }"
                    "QToolButton:hover { background-color: #008dce; color: #ffffff; }"
                )
            if hasattr(self, "btn_chat_menu"):
                self.btn_chat_menu.setIcon(_make_three_dots_icon("#e2e8f0", size=22))
                self.btn_chat_menu.setStyleSheet(
                    "QToolButton { background-color: #162942; border: none; border-radius: 9px; }"
                    "QToolButton:hover { background-color: #008dce; }"
                )
        else:
            prof_box.setStyleSheet(
                "QGroupBox { background-color: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; }"
            )
            self.ui.label_username.setStyleSheet("color: #00557f; font-size: 10pt; font-weight: 800; background: transparent;")
            self.ui.label_id.setStyleSheet("color: #0284c7; font-size: 8.5pt; font-weight: 700; background: transparent;")
            if hasattr(self, "btn_left_menu"):
                self.btn_left_menu.setStyleSheet(
                    "QToolButton { background-color: #f1f5f9; color: #00557f; border: none; border-radius: 8px; font-size: 15px; font-weight: 800; }"
                    "QToolButton:hover { background-color: #bae6fd; }"
                )
            if hasattr(self, "search_input"):
                self.search_input.setStyleSheet(
                    "QLineEdit { background-color: rgba(255,255,255,0.14); color: #ffffff; border: 1px solid rgba(186,230,253,0.45); border-radius: 14px; padding: 5px 12px; font-size: 9pt; }"
                    "QLineEdit:focus { border-color: #38bdf8; background-color: rgba(255,255,255,0.22); }"
                )
            self.contact_list.setStyleSheet("""
                QListWidget { background-color: #00557f; border: none; border-radius: 6px; color: #ffffff; outline: none; padding: 4px 2px; }
                QListWidget::item { background: transparent; border: none; padding: 0px; margin: 0px; }
                QListWidget::item:selected, QListWidget::item:hover { background: transparent; }
            """)
            hdr_box.setStyleSheet(
                "QGroupBox { background-color: #ffffff; border: none; border-bottom: 1px solid #cbd5e1; }"
            )
            self.ui.label_name.setStyleSheet(
                "color: #00557f; font-family: 'Segoe UI', 'Khmer OS Siemreap', sans-serif; "
                "font-size: 11pt; font-weight: 800; background: transparent;"
            )
            foot_box.setStyleSheet(
                "QGroupBox { background-color: #ffffff; border: none; border-top: 1px solid #cbd5e1; }"
            )
            self.ui.lineEdit_message.setStyleSheet(
                "QLineEdit { background-color: #f8fafc; color: #0f172a; padding: 4px 12px; "
                "border: 1.5px solid #cbd5e1; border-radius: 16px; font-size: 9.5pt; }"
                "QLineEdit:focus { border-color: #008dce; background-color: #ffffff; }"
            )
            self.chat_panel_widget.setStyleSheet("background-color: rgb(232, 232, 232);")
            if hasattr(self, "btn_chat_info"):
                self.btn_chat_info.setStyleSheet(
                    "QToolButton { background-color: #e0f2fe; color: #00557f; border: none; border-radius: 9px; font-size: 14px; font-weight: 800; }"
                    "QToolButton:hover { background-color: #bae6fd; }"
                )
            if hasattr(self, "btn_chat_menu"):
                self.btn_chat_menu.setIcon(_make_three_dots_icon("#00557f", size=22))
                self.btn_chat_menu.setStyleSheet(
                    "QToolButton { background-color: #f1f5f9; border: none; border-radius: 9px; }"
                    "QToolButton:hover { background-color: #e0f2fe; }"
                )
        self._apply_chat_background()

    # --------------------------------------------------------------------------
    # ICONS & RESPONSIVE SUB-LAYOUTS (FULL RESIZE READY!)
    # --------------------------------------------------------------------------
    def _fix_icons(self):
        # Vibrant tinted color palette for every toolbar & composer icon
        icon_bindings = [
            ("toolButton_profile", "man-avatar.png", None),
            ("toolButton_add_group", "add.png", "#0284c7"),
            ("toolButton_fri", "add-contact.png", "#0d9488"),
            ("toolButton_16", "seach.png", "#2563eb"),                       # Indigo Blue
            ("toolButton_line_on_off", "on line.png", None),
            ("toolButton_location", "location.png", "#ef4444"),              # Vibrant Red
            ("toolButton_video_call", "facetime-button.png", "#7c3aed"),     # Vivid Purple
            ("toolButton_call", "telephone-handle-silhouette.png", "#16a34a"),  # Emerald Green
            ("toolButton_image", "picture.png", "#0284c7"),                  # Sky Blue
            ("toolButton_file", "chain.png", "#0d9488"),                     # Teal
            ("toolButton_send_message", "send.png", "#ffffff"),              # White on Blue Send pill
            ("toolButton_emuji", "hand.png", "#f59e0b"),                     # Warm Amber
            ("toolButton_voice", "microphone.png", "#e11d48"),               # Rose Red
        ]
        for attr, fname, color_hex in icon_bindings:
            btn = getattr(self.ui, attr, None)
            if btn is not None:
                ico = make_tinted_icon(fname, color_hex, size=24) if color_hex else make_icon(fname)
                if not ico.isNull():
                    btn.setIcon(ico)

        tooltips = {
            "toolButton_profile": "Edit Profile & Security",
            "toolButton_add_group": "Create Group Chat",
            "toolButton_fri": "Add Friend by ID",
            "toolButton_16": "Search in Chat",
            "toolButton_line_on_off": "Online / Offline Status",
            "toolButton_image": "Send Photo / Video",
            "toolButton_file": "Attach File",
            "toolButton_location": "Share Auto-Detected Location",
            "toolButton_emuji": "Emoji Picker",
            "toolButton_send_message": "Send Message (Enter)",
            "toolButton_call": "Voice Call",
            "toolButton_video_call": "Video Call",
            "toolButton_voice": "Record Voice Message",
        }
        for attr, tip in tooltips.items():
            w = getattr(self.ui, attr, None)
            if w is not None:
                w.setToolTip(tip)

    def _build_responsive_sublayouts(self):
        """Converts profile card, contact list, chat header, chat scroll area, and footer into responsive layouts."""
        # 1. Profile Box (fixed height, responsive width)
        prof_box = self.ui.groupBox_profile
        prof_box.setFixedHeight(68)
        prof_box.setStyleSheet(
            "QGroupBox { background-color: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; }"
        )
        prof_lay = QtWidgets.QHBoxLayout(prof_box)
        prof_lay.setContentsMargins(6, 4, 8, 4)
        prof_lay.setSpacing(6)

        # Telegram-style Menu button (☰)
        self.btn_left_menu = QtWidgets.QToolButton()
        self.btn_left_menu.setText("☰")
        self.btn_left_menu.setFixedSize(32, 32)
        self.btn_left_menu.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_left_menu.setToolTip("Menu (New Group, Add Friend, Notifications, Night Mode, Settings)")
        self.btn_left_menu.setStyleSheet(
            "QToolButton { background-color: #f1f5f9; color: #00557f; border: none; border-radius: 8px; font-size: 15px; font-weight: 800; }"
            "QToolButton:hover { background-color: #bae6fd; }"
        )
        self.btn_left_menu.clicked.connect(self.show_left_drawer_menu)
        prof_lay.addWidget(self.btn_left_menu, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        self.ui.toolButton_profile.setFixedSize(48, 48)
        self.ui.toolButton_profile.setIconSize(QtCore.QSize(46, 46))
        self.ui.toolButton_profile.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.ui.toolButton_profile.setStyleSheet(
            "QToolButton { border: none; background: transparent; border-radius: 24px; }"
            "QToolButton:hover { background-color: #e0f2fe; }"
        )
        prof_lay.addWidget(self.ui.toolButton_profile)

        id_name_lay = QtWidgets.QVBoxLayout()
        id_name_lay.setSpacing(2)
        id_name_lay.addStretch()
        self.ui.label_id.setStyleSheet("color: #0284c7; font-size: 8.5pt; font-weight: 700; background: transparent;")
        self.ui.label_username.setStyleSheet("color: #00557f; font-size: 10pt; font-weight: 800; background: transparent;")
        id_name_lay.addWidget(self.ui.label_username)
        id_name_lay.addWidget(self.ui.label_id)
        id_name_lay.addStretch()
        prof_lay.addLayout(id_name_lay, 1)

        # Hide legacy tiny buttons in prof_box; replaced by sleek 3-button action bar below (like web_chat)
        for btn_attr in ("toolButton_add_group", "toolButton_fri"):
            b = getattr(self.ui, btn_attr, None)
            if b is not None:
                b.hide()

        # 1B. Quick Action Bar (+ Friend | + Group | Notification)
        quick_bar = QtWidgets.QHBoxLayout()
        quick_bar.setContentsMargins(0, 0, 0, 0)
        quick_bar.setSpacing(4)
        _qbtn_ss = (
            "QPushButton { background-color: #008dce; color: #ffffff; border: none; border-radius: 7px; "
            "padding: 5px 4px; font-size: 8pt; font-weight: 800; }"
            "QPushButton:hover { background-color: #0284c7; }"
        )
        self.btn_quick_friend = QtWidgets.QPushButton("👤+ Friend")
        self.btn_quick_friend.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_quick_friend.setToolTip("Add Friend by ID or Phone Number")
        self.btn_quick_friend.setStyleSheet(_qbtn_ss)
        self.btn_quick_friend.clicked.connect(self.add_friend_dialog)

        self.btn_quick_group = QtWidgets.QPushButton("👥+ Group")
        self.btn_quick_group.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_quick_group.setToolTip("Create New Group Chat")
        self.btn_quick_group.setStyleSheet(_qbtn_ss)
        self.btn_quick_group.clicked.connect(self.create_group_dialog)

        self.btn_quick_notif = QtWidgets.QPushButton("🔔Notification")
        self.btn_quick_notif.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_quick_notif.setToolTip("Friend Requests & Notifications")
        self.btn_quick_notif.setStyleSheet(_qbtn_ss)
        self.btn_quick_notif.clicked.connect(self.open_notifications_dialog)

        quick_bar.addWidget(self.btn_quick_friend, 1)
        quick_bar.addWidget(self.btn_quick_group, 1)
        quick_bar.addWidget(self.btn_quick_notif, 1)

        # 1C. Global Search ID / Name / Phone Bar
        self.search_input = QtWidgets.QLineEdit()
        self.search_input.setPlaceholderText("🔍 Search ID, Name, Phone...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumHeight(30)
        self.search_input.setStyleSheet(
            "QLineEdit { background-color: rgba(255,255,255,0.14); color: #ffffff; border: 1px solid rgba(186,230,253,0.45); "
            "border-radius: 14px; padding: 4px 12px; font-size: 9pt; }"
            "QLineEdit:focus { border-color: #38bdf8; background-color: rgba(255,255,255,0.22); }"
        )
        self.search_input.textChanged.connect(self._on_search_text_changed)

        # 2. Left Contacts Panel (groupBox_left)
        if hasattr(self.ui, "groupBox_fri_chat"):
            self.ui.groupBox_fri_chat.hide()

        self.contact_list = QtWidgets.QListWidget()
        self.contact_list.setSpacing(2)
        self.contact_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.contact_list.setStyleSheet("""
            QListWidget {
                background-color: #00557f;
                border: none;
                border-radius: 6px;
                color: #ffffff;
                outline: none;
                padding: 4px 2px;
            }
            QListWidget::item {
                background: transparent;
                border: none;
                padding: 0px;
                margin: 0px;
            }
            QListWidget::item:selected {
                background: transparent;
            }
            QListWidget::item:hover {
                background: transparent;
            }
        """)
        self.contact_list.itemClicked.connect(self._on_contact_item_clicked)
        self.contact_list.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.contact_list.customContextMenuRequested.connect(self._show_contact_context_menu)

        left_lay = QtWidgets.QVBoxLayout(self.ui.groupBox_left)
        left_lay.setContentsMargins(5, 5, 5, 5)
        left_lay.setSpacing(5)
        left_lay.addWidget(prof_box)
        left_lay.addLayout(quick_bar)
        left_lay.addWidget(self.search_input)
        left_lay.addWidget(self.contact_list, 1)

        # 3. Chat Header Bar (groupBox_name) — Modern Avatar + Name + Online Status Style
        hdr_box = self.ui.groupBox_name
        hdr_box.setFixedHeight(58)
        hdr_box.setStyleSheet(
            "QGroupBox { background-color: #ffffff; border: none; border-bottom: 1px solid #cbd5e1; }"
        )
        hdr_lay = QtWidgets.QHBoxLayout(hdr_box)
        hdr_lay.setContentsMargins(12, 6, 10, 6)
        hdr_lay.setSpacing(10)

        self.hdr_avatar_lbl = _ClickableLabel()
        self.hdr_avatar_lbl.setFixedSize(42, 42)
        self.hdr_avatar_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.hdr_avatar_lbl.setToolTip("Click to view Profile / Group Info")
        self.hdr_avatar_lbl.setStyleSheet("background: transparent;")
        self.hdr_avatar_lbl.setPixmap(
            _make_status_avatar_pixmap("", "?", size=42, show_dot=False, ring_hex="#7dd3fc")
        )
        self.hdr_avatar_lbl.clicked.connect(self.open_active_info_dialog)
        hdr_lay.addWidget(self.hdr_avatar_lbl, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        hdr_info_lay = QtWidgets.QVBoxLayout()
        hdr_info_lay.setContentsMargins(0, 1, 0, 1)
        hdr_info_lay.setSpacing(1)

        self.ui.label_name.setText("Select a chat...")
        self.ui.label_name.setStyleSheet(
            "color: #00557f; font-family: 'Segoe UI', 'Khmer OS Siemreap', sans-serif; "
            "font-size: 11pt; font-weight: 800; background: transparent;"
        )
        self.hdr_status_lbl = QtWidgets.QLabel("Select a chat")
        self.hdr_status_lbl.setStyleSheet(
            "color: #64748b; font-family: 'Segoe UI Emoji', 'Segoe UI', 'Khmer OS Siemreap', sans-serif; "
            "font-size: 8.5pt; font-weight: 600; background: transparent;"
        )
        hdr_info_lay.addWidget(self.ui.label_name)
        hdr_info_lay.addWidget(self.hdr_status_lbl)
        hdr_lay.addLayout(hdr_info_lay, 1)

        if hasattr(self.ui, "label_time"):
            self.ui.label_time.hide()
        if hasattr(self.ui, "toolButton_line_on_off"):
            self.ui.toolButton_line_on_off.hide()
        if hasattr(self.ui, "toolButton_16"):
            self.ui.toolButton_16.hide()

        hdr_btn_styles = {
            "toolButton_location": ("#fef2f2", "#fee2e2"),    # Red soft tint
            "toolButton_video_call": ("#f5f3ff", "#ede9fe"),  # Purple soft tint
            "toolButton_call": ("#f0fdf4", "#dcfce7"),        # Green soft tint
        }
        for attr in (
            "toolButton_location",
            "toolButton_video_call",
            "toolButton_call",
        ):
            b = getattr(self.ui, attr, None)
            if b is not None:
                bg, hov = hdr_btn_styles[attr]
                b.setFixedSize(34, 34)
                b.setIconSize(QtCore.QSize(18, 18))
                b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QToolButton {{ background-color: {bg}; border: none; border-radius: 9px; }}"
                    f"QToolButton:hover {{ background-color: {hov}; }}"
                )
                hdr_lay.addWidget(b)

        # Group Info / Contact Profile Button (matches web_chat right sidebar trigger!)
        self.btn_chat_info = QtWidgets.QToolButton()
        self.btn_chat_info.setText("👥")
        self.btn_chat_info.setFixedSize(34, 34)
        self.btn_chat_info.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_chat_info.setToolTip("Group Info & Management / Contact Profile")
        self.btn_chat_info.setStyleSheet(
            "QToolButton { background-color: #e0f2fe; color: #00557f; border: none; border-radius: 9px; font-size: 14px; font-weight: 800; }"
            "QToolButton:hover { background-color: #bae6fd; }"
        )
        self.btn_chat_info.clicked.connect(self.open_active_info_dialog)
        hdr_lay.addWidget(self.btn_chat_info)

        # Far-right 3-dot Menu button (⋮) in Chat Header (matches Web & Phone!)
        self.btn_chat_menu = QtWidgets.QToolButton()
        self.btn_chat_menu.setIcon(_make_three_dots_icon("#00557f", size=22))
        self.btn_chat_menu.setIconSize(QtCore.QSize(20, 20))
        self.btn_chat_menu.setFixedSize(34, 34)
        self.btn_chat_menu.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_chat_menu.setToolTip("Chat Menu (Volume, Wallpaper, Ringtone, Pin, Mute, Export, Clear, Delete)")
        self.btn_chat_menu.setStyleSheet(
            "QToolButton { background-color: #f1f5f9; border: none; border-radius: 9px; }"
            "QToolButton:hover { background-color: #e0f2fe; }"
        )
        self.btn_chat_menu.clicked.connect(self._show_header_chat_menu)
        hdr_lay.addWidget(self.btn_chat_menu)

        # 4. Widget-based Scrollable Chat Area (supports custom Color & Wallpaper!)
        self.ui.textEdit_chat.hide()
        self.chat_scroll = _WallpaperScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: 1px solid #cbd5e1; }"
        )
        self.chat_container = QtWidgets.QWidget()
        self.chat_container.setStyleSheet("background: transparent;")
        self.chat_vbox = QtWidgets.QVBoxLayout(self.chat_container)
        self.chat_vbox.setContentsMargins(4, 8, 4, 8)
        self.chat_vbox.setSpacing(2)
        self.chat_vbox.addStretch(1)
        self.chat_scroll.setWidget(self.chat_container)
        self._apply_chat_background()

        # Single shared auto-hide Volume HUD for Voice playback (brief popup + saves level)
        self.media_vol_hud = FloatingVolumeHUD(initial_vol=load_media_volume(), parent=self.chat_scroll.viewport())
        self.media_vol_hud.volume_changed.connect(save_media_volume)

        # Right-click on empty chat area
        self.chat_container.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.chat_container.customContextMenuRequested.connect(self._show_empty_chat_menu)

        # 5. Reply Preview Banner (hidden unless replying)
        self.reply_banner = QtWidgets.QFrame()
        self.reply_banner.setVisible(False)
        self.reply_banner.setStyleSheet(
            "QFrame { background-color: #e0f2fe; border-left: 4px solid #0284c7; padding: 2px 6px; }"
        )
        rep_lay = QtWidgets.QHBoxLayout(self.reply_banner)
        rep_lay.setContentsMargins(6, 2, 6, 2)
        self.lbl_reply_preview = QtWidgets.QLabel()
        self.lbl_reply_preview.setStyleSheet("color: #0369a1; font-size: 8.5pt; font-weight: bold;")
        btn_cancel_reply = QtWidgets.QToolButton()
        btn_cancel_reply.setText("✕")
        btn_cancel_reply.setAutoRaise(True)
        btn_cancel_reply.clicked.connect(self._clear_reply)
        rep_lay.addWidget(self.lbl_reply_preview, 1)
        rep_lay.addWidget(btn_cancel_reply)

        # 5B. Pending Attachment Preview Bar (requires pressing Send before uploading!)
        self.attach_banner = QtWidgets.QFrame()
        self.attach_banner.setVisible(False)
        self.attach_banner.setStyleSheet(
            "QFrame { background-color: #f0f9ff; border-top: 1px solid #bae6fd; border-left: 4px solid #008dce; }"
        )
        att_lay = QtWidgets.QHBoxLayout(self.attach_banner)
        att_lay.setContentsMargins(8, 5, 8, 5)
        att_lay.setSpacing(8)
        self.lbl_attach_thumb = QtWidgets.QLabel()
        self.lbl_attach_thumb.setFixedSize(40, 40)
        self.lbl_attach_thumb.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_attach_thumb.setStyleSheet(
            "background-color: #e0f2fe; border-radius: 6px; color: #0284c7; font-size: 16px;"
        )
        self.lbl_attach_info = QtWidgets.QLabel()
        self.lbl_attach_info.setStyleSheet("color: #0f172a; font-size: 8.5pt; font-weight: 700; background: transparent;")
        btn_clear_att = QtWidgets.QToolButton()
        btn_clear_att.setText("✕")
        btn_clear_att.setToolTip("Remove pending attachments")
        btn_clear_att.setAutoRaise(True)
        btn_clear_att.setStyleSheet("QToolButton { color: #dc2626; font-weight: 800; font-size: 13px; }")
        btn_clear_att.clicked.connect(self._clear_pending_attachments)
        att_lay.addWidget(self.lbl_attach_thumb)
        att_lay.addWidget(self.lbl_attach_info, 1)
        att_lay.addWidget(btn_clear_att)

        # 6. Footer Message Input Bar (groupBox_footer_chat)
        foot_box = self.ui.groupBox_footer_chat
        foot_box.setFixedHeight(46)
        foot_box.setStyleSheet(
            "QGroupBox { background-color: #ffffff; border: none; border-top: 1px solid #cbd5e1; }"
        )
        foot_lay = QtWidgets.QHBoxLayout(foot_box)
        foot_lay.setContentsMargins(8, 5, 8, 5)
        foot_lay.setSpacing(6)

        self.ui.lineEdit_message.setMinimumHeight(32)
        self.ui.lineEdit_message.setStyleSheet(
            "QLineEdit { background-color: #f8fafc; color: #0f172a; padding: 4px 12px; "
            "border: 1.5px solid #cbd5e1; border-radius: 16px; font-size: 9.5pt; }"
            "QLineEdit:focus { border-color: #008dce; background-color: #ffffff; }"
        )

        foot_btn_styles = {
            "toolButton_file": ("#f0fdfa", "#ccfbf1", "9px"),          # Teal soft pill
            "toolButton_image": ("#e0f2fe", "#bae6fd", "9px"),         # Sky soft pill (moved to footer!)
            "toolButton_send_message": ("#008dce", "#0072a8", "16px"), # Brand Blue Send circle
            "toolButton_emuji": ("#fffbeb", "#fef3c7", "9px"),         # Warm Amber soft pill
            "toolButton_voice": ("#fff1f2", "#ffe4e6", "9px"),         # Coral Red soft pill
        }
        for attr, (bg, hov, rad) in foot_btn_styles.items():
            b = getattr(self.ui, attr, None)
            if b is not None:
                b.setFixedSize(34, 34)
                b.setIconSize(QtCore.QSize(18, 18))
                b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QToolButton {{ background-color: {bg}; border: none; border-radius: {rad}; }}"
                    f"QToolButton:hover {{ background-color: {hov}; }}"
                )

        foot_lay.addWidget(self.ui.toolButton_file)
        foot_lay.addWidget(self.ui.toolButton_image)
        foot_lay.addWidget(self.ui.lineEdit_message, 1)
        foot_lay.addWidget(self.ui.toolButton_emuji)
        foot_lay.addWidget(self.ui.toolButton_voice)
        foot_lay.addWidget(self.ui.toolButton_send_message)

        # 4B. Inbox Friend Request Confirm Bar (visible when viewing someone who sent you a request)
        self.fr_confirm_bar = QtWidgets.QFrame()
        self.fr_confirm_bar.setVisible(False)
        self.fr_confirm_bar.setStyleSheet(
            "QFrame { background-color: #eff6ff; border-bottom: 1px solid #bfdbfe; }"
        )
        frb_lay = QtWidgets.QHBoxLayout(self.fr_confirm_bar)
        frb_lay.setContentsMargins(12, 6, 12, 6)
        frb_lay.setSpacing(8)
        self.lbl_fr_confirm = QtWidgets.QLabel("👋 Sent you a friend request")
        self.lbl_fr_confirm.setStyleSheet("color: #1e3a8a; font-size: 9pt; font-weight: 700; background: transparent;")
        self.btn_fr_confirm = QtWidgets.QPushButton("✅ Confirm")
        self.btn_fr_confirm.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_fr_confirm.setStyleSheet(
            "QPushButton { background-color: #16a34a; color: #ffffff; border: none; border-radius: 6px; padding: 4px 12px; font-size: 8.5pt; font-weight: 700; }"
            "QPushButton:hover { background-color: #15803d; }"
        )
        self.btn_fr_confirm.clicked.connect(self._confirm_active_fr_bar)
        self.btn_fr_decline = QtWidgets.QPushButton("✕ Decline")
        self.btn_fr_decline.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_fr_decline.setStyleSheet(
            "QPushButton { background-color: #dc2626; color: #ffffff; border: none; border-radius: 6px; padding: 4px 12px; font-size: 8.5pt; font-weight: 700; }"
            "QPushButton:hover { background-color: #b91c1c; }"
        )
        self.btn_fr_decline.clicked.connect(self._decline_active_fr_bar)
        frb_lay.addWidget(self.lbl_fr_confirm, 1)
        frb_lay.addWidget(self.btn_fr_confirm)
        frb_lay.addWidget(self.btn_fr_decline)

        # Assemble right chat panel widget for host window (admin_app / agent_app)
        self.chat_panel_widget = QtWidgets.QWidget()
        self.chat_panel_widget.setStyleSheet("background-color: rgb(232, 232, 232);")
        cp_lay = QtWidgets.QVBoxLayout(self.chat_panel_widget)
        cp_lay.setContentsMargins(0, 0, 0, 0)
        cp_lay.setSpacing(2)
        cp_lay.addWidget(hdr_box)
        cp_lay.addWidget(self.fr_confirm_bar)
        cp_lay.addWidget(self.chat_scroll, 1)
        cp_lay.addWidget(self.reply_banner)
        cp_lay.addWidget(self.attach_banner)
        cp_lay.addWidget(foot_box)

        # Reparent single shared auto-hide Volume HUD onto chat_panel_widget so it floats cleanly above composer
        self.media_vol_hud.setParent(self.chat_panel_widget)

    def _apply_chat_background(self):
        self._ui_prefs = load_ui_prefs()
        bg_col = self._ui_prefs.get("chat_bg_color", "#f8fafc")
        if getattr(self, "_night_mode", False) and bg_col.lower() in ("#f8fafc", "#ffffff", ""):
            bg_col = "#0d1b2a"
        self.chat_scroll.set_theme(
            bg_col,
            self._ui_prefs.get("chat_wallpaper", ""),
        )

    def _queue_attachments(self, paths: list):
        added = 0
        for p in paths:
            if p and os.path.exists(p):
                self._pending_attachments.append({"path": p, "msg_type": detect_media_type(p)})
                added += 1
        if added > 0:
            self._refresh_attach_banner()
            self.ui.lineEdit_message.setFocus()

    def _clear_pending_attachments(self):
        self._pending_attachments.clear()
        self.attach_banner.setVisible(False)
        self.lbl_attach_thumb.clear()
        self.lbl_attach_info.clear()

    def _refresh_attach_banner(self):
        if not self._pending_attachments:
            self.attach_banner.setVisible(False)
            return
        first = self._pending_attachments[0]
        fp = first["path"]
        mt = first["msg_type"]
        cnt = len(self._pending_attachments)
        if mt == "image":
            pix = QtGui.QPixmap(fp)
            if not pix.isNull():
                self.lbl_attach_thumb.setPixmap(
                    pix.scaled(38, 38, QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding, QtCore.Qt.TransformationMode.SmoothTransformation)
                )
            else:
                self.lbl_attach_thumb.setText("🖼️")
        elif mt == "video":
            self.lbl_attach_thumb.setPixmap(QtGui.QPixmap())
            self.lbl_attach_thumb.setText("🎬")
        else:
            self.lbl_attach_thumb.setPixmap(QtGui.QPixmap())
            self.lbl_attach_thumb.setText("📎")

        names = ", ".join(os.path.basename(x["path"]) for x in self._pending_attachments[:2])
        if cnt > 2:
            names += f" (+{cnt - 2} more)"
        self.lbl_attach_info.setText(f"Ready to send ({cnt}): {names}\nPress ➤ Send (or Enter) to send")
        self.attach_banner.setVisible(True)

    def _connect_signals(self):
        self.ui.toolButton_send_message.clicked.connect(self.send_text_message)
        self.ui.lineEdit_message.returnPressed.connect(self.send_text_message)
        self.ui.toolButton_image.clicked.connect(self.send_image_or_video)
        self.ui.toolButton_file.clicked.connect(self.send_file)
        self.ui.toolButton_emuji.clicked.connect(self.show_emoji_picker)
        self.ui.toolButton_location.clicked.connect(self.send_location)
        self.ui.toolButton_16.clicked.connect(self.search_in_chat)
        self.ui.toolButton_fri.clicked.connect(self.add_friend_dialog)
        self.ui.toolButton_add_group.clicked.connect(self.create_group_dialog)
        self.ui.toolButton_profile.clicked.connect(self.edit_profile_dialog)

        self.ui.toolButton_voice.clicked.connect(self.send_voice_message)
        self.ui.toolButton_call.clicked.connect(lambda: self.start_call("voice"))
        self.ui.toolButton_video_call.clicked.connect(lambda: self.start_call("video"))

    def _update_profile_header(self):
        self.ui.label_id.setText(f"ID: {self.user_id}")
        self.ui.label_username.setText(self.username)
        local_p = self._download_to_cache(self.avatar_url) if self.avatar_url else ""
        pix = _make_status_avatar_pixmap(
            local_p,
            self.username,
            size=48,
            is_group=False,
            show_dot=True,
            online=True,
            ring_hex="#7dd3fc",
            dot_border_hex="#ffffff",
        )
        self.ui.toolButton_profile.setIcon(QtGui.QIcon(pix))

    # --------------------------------------------------------------------------
    # WEBSOCKET EVENTS
    # --------------------------------------------------------------------------
    def _on_ws_connected(self):
        self.refresh_contacts()
        self.refresh_friend_requests()
        if self.on_extra_ws_event:
            self.on_extra_ws_event({"event": "ws_connected"})

    def _on_ws_disconnected(self):
        if self.on_extra_ws_event:
            self.on_extra_ws_event({"event": "ws_disconnected"})

    def _on_ws_event(self, data: dict):
        ev = data.get("event")
        if ev == "kicked":
            QtWidgets.QMessageBox.critical(
                self.win,
                "Disconnected",
                f"អ្នកត្រូវបានផ្តាច់ចេញពីប្រព័ន្ធ!\nReason: {data.get('reason', 'Banned by Admin')}",
            )
            self.win.close()
            return

        if ev == "new_message":
            msg = data.get("message") or {}
            self._handle_incoming_message(msg)
            self.refresh_contacts()
        elif ev == "messages_seen":
            seen_ids = set(data.get("msg_ids") or [])
            who = str(data.get("seen_by", "")).upper()
            for mid in seen_ids:
                bw = self._bubble_widgets.get(mid)
                if bw is not None:
                    sb = list(bw.msg.get("seen_by") or [])
                    if who and who not in sb:
                        sb.append(who)
                    bw.update_seen_status(sb)
            self.refresh_contacts()
        elif ev == "message_deleted":
            mid = data.get("msg_id")
            self._remove_message_widget(mid)
            self.refresh_contacts()
        elif ev == "chat_cleared":
            if self.active_target:
                if (
                    data.get("target_type") == self.active_target["type"]
                    and (
                        data.get("target_id") == self.active_target["id"]
                        or data.get("by") == self.active_target["id"]
                    )
                ):
                    self.current_messages = []
                    self._clear_chat_widgets()
            self.refresh_contacts()
        elif ev == "chat_deleted":
            if self.active_target and (
                data.get("target_type") == self.active_target["type"]
                and data.get("target_id") == self.active_target["id"]
            ):
                self.active_target = None
                self.current_messages = []
                self._clear_chat_widgets()
                self._update_active_header()
            self.refresh_contacts()
        elif ev == "call_incoming":
            self._handle_incoming_call(data)
        elif ev == "call_accepted":
            if self._active_call_dlg and self._active_call_dlg.room_id == data.get("room_id"):
                self._active_call_dlg.start_connected_call()
        elif ev == "call_rejected":
            if self._active_call_dlg and self._active_call_dlg.room_id == data.get("room_id"):
                dlg = self._active_call_dlg
                self._active_call_dlg = None
                dlg.on_remote_rejected(data.get("reason", "Call declined"))
        elif ev == "call_ended":
            rid = data.get("room_id", "")
            if self._incoming_call_dlg is not None and (not rid or self._incoming_call_room == rid):
                inc = self._incoming_call_dlg
                self._incoming_call_dlg = None
                self._incoming_call_room = ""
                inc._remote_cancelled = True
                try:
                    inc._ringtone.stop()
                except Exception:
                    pass
                inc.close()
            if self._active_call_dlg and (not rid or self._active_call_dlg.room_id == rid):
                dlg = self._active_call_dlg
                self._active_call_dlg = None
                dlg.on_remote_ended()
        elif ev in ("presence", "contacts_updated", "users_updated"):
            self.refresh_contacts()
            self.refresh_friend_requests()
            if self.active_target and self.active_target.get("type") == "user" and ev == "presence":
                if data.get("user_id") == self.active_target.get("id"):
                    self.active_target["online"] = bool(data.get("online"))
                    self._update_active_header()
        elif ev == "friend_request_received":
            self.refresh_friend_requests()
            self._play_msg_sound(is_outgoing=False)
            self._update_fr_confirm_bar()
        elif ev == "error_alert":
            QtWidgets.QMessageBox.warning(
                self.win, "Restricted", str(data.get("detail") or "Action not permitted.")
            )

        if self.on_extra_ws_event:
            self.on_extra_ws_event(data)

    # --------------------------------------------------------------------------
    # CONTACTS & GROUPS
    # --------------------------------------------------------------------------
    def refresh_contacts(self):
        try:
            r = requests.get(f"{self.server_url}/api/contacts/{self.user_id}", timeout=3)
            if r.status_code != 200:
                return
            self.contacts = r.json().get("contacts", [])
        except Exception:
            return

        aliases = load_ui_prefs().get("contact_aliases", {})
        for c in self.contacts:
            if c.get("type") == "user":
                alias = aliases.get(str(c.get("id", "")).upper(), "").strip()
                if alias:
                    c["orig_name"] = c.get("name", c.get("id", ""))
                    c["name"] = alias

        self._render_contact_list()

        if not self.active_target and self.contacts:
            first = self.contacts[0]
            if self.contact_list.count() > 0:
                self.contact_list.setCurrentRow(0)
            self._sync_contact_selection_styles(first["type"], first["id"])
            self.open_chat_with(first)

    def _on_search_text_changed(self, text: str):
        q = (text or "").strip()
        if len(q) < 2:
            self._global_search_results = []
            self._search_timer.stop()
        else:
            self._search_timer.start(260)
        self._render_contact_list()

    def _run_global_search(self):
        q = self.search_input.text().strip() if hasattr(self, "search_input") else ""
        if len(q) < 2:
            self._global_search_results = []
            self._render_contact_list()
            return
        try:
            r = requests.get(
                f"{self.server_url}/api/users/search",
                params={"q": q, "user_id": self.user_id},
                timeout=3,
            )
            if r.status_code == 200:
                self._global_search_results = r.json().get("users", [])
            else:
                self._global_search_results = []
        except Exception:
            self._global_search_results = []
        self._render_contact_list()

    def _render_contact_list(self):
        selected_key = (
            (self.active_target["type"], self.active_target["id"])
            if self.active_target
            else None
        )
        q = self.search_input.text().strip().lower() if hasattr(self, "search_input") else ""
        existing_user_ids = {
            str(c.get("id", "")).upper()
            for c in self.contacts
            if c.get("type") == "user"
        }

        self.contact_list.clear()
        for c in self.contacts:
            if q:
                hay = f"{c.get('name', '')} {c.get('id', '')} {c.get('orig_name', '')}".lower()
                if q not in hay:
                    continue
            ctype = c["type"]
            cid = c["id"]
            is_selected = (selected_key == (ctype, cid))
            av_url = c.get("avatar_url", "")
            av_local = self._download_to_cache(av_url) if av_url else ""

            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.ItemDataRole.UserRole, c)
            item.setSizeHint(QtCore.QSize(210, 62))
            widget = ContactItemWidget(c, avatar_path=av_local, selected=is_selected, my_user_id=self.user_id)
            self.contact_list.addItem(item)
            self.contact_list.setItemWidget(item, widget)

            if is_selected:
                item.setSelected(True)
                self.active_target = c
                self._update_active_header()

        # Global search results (users not already in contact list)
        if q and self._global_search_results:
            extra = [
                u for u in self._global_search_results
                if str(u.get("user_id", "")).upper() not in existing_user_ids
            ]
            if extra:
                hdr_item = QtWidgets.QListWidgetItem("  🌐 GLOBAL SEARCH (Click to Add)")
                hdr_item.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
                hdr_item.setForeground(QtGui.QBrush(QtGui.QColor("#7dd3fc")))
                f = hdr_item.font()
                f.setBold(True)
                f.setPointSize(8)
                hdr_item.setFont(f)
                hdr_item.setSizeHint(QtCore.QSize(200, 24))
                self.contact_list.addItem(hdr_item)

                for u in extra:
                    uid = u["user_id"]
                    uname = u.get("username", uid)
                    phone_txt = f" | {u['phone']}" if u.get("phone") else ""
                    fake_c = {
                        "type": "global_user",
                        "id": uid,
                        "name": uname,
                        "avatar_url": u.get("avatar_url", ""),
                        "online": bool(u.get("online", False)),
                        "last_msg": f"+ Add Friend • ID: {uid}{phone_txt}",
                        "last_time": "Search",
                        "unread_count": 0,
                    }
                    av_local = self._download_to_cache(fake_c["avatar_url"]) if fake_c["avatar_url"] else ""
                    it = QtWidgets.QListWidgetItem()
                    it.setData(QtCore.Qt.ItemDataRole.UserRole, fake_c)
                    it.setSizeHint(QtCore.QSize(210, 62))
                    w = ContactItemWidget(fake_c, avatar_path=av_local, selected=False, my_user_id=self.user_id)
                    self.contact_list.addItem(it)
                    self.contact_list.setItemWidget(it, w)

    def _sync_contact_selection_styles(self, sel_type: str, sel_id: str):
        for i in range(self.contact_list.count()):
            it = self.contact_list.item(i)
            c = it.data(QtCore.Qt.ItemDataRole.UserRole)
            w = self.contact_list.itemWidget(it)
            if w is not None and isinstance(w, ContactItemWidget):
                w.set_selected(bool(c and c.get("type") == sel_type and c.get("id") == sel_id))

    def _on_contact_item_clicked(self, item: QtWidgets.QListWidgetItem):
        c = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not c:
            return
        if c.get("type") == "global_user":
            uid = c["id"]
            uname = c.get("name", uid)
            ans = QtWidgets.QMessageBox.question(
                self.win,
                "Add Friend",
                f"Send a friend request to '{uname}' (ID: {uid})?",
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                self._send_add_friend_request(uid)
            return
        self.open_chat_with(c)

    def _show_contact_context_menu(self, pos):
        item = self.contact_list.itemAt(pos)
        if item is None:
            return
        c = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not c:
            return

        ctype = c["type"]
        cid = c["id"]
        cname = c.get("name", cid)
        is_pinned = bool(c.get("pinned", False))
        is_muted = bool(c.get("muted", False))
        has_unread = int(c.get("unread_count", 0) or 0) > 0 or bool(c.get("manual_unread", False))

        menu = QtWidgets.QMenu(self.win)
        menu.setStyleSheet("""
            QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #008dce; padding: 5px; font: 700 9.5pt "Segoe UI"; }
            QMenu::item { padding: 7px 18px; border-radius: 5px; }
            QMenu::item:selected { background-color: #008dce; color: #ffffff; }
            QMenu::separator { height: 1px; background: #334155; margin: 4px 8px; }
        """)

        act_pin = menu.addAction("📌 Unpin" if is_pinned else "📌 Pin")
        act_mute = menu.addAction("🔊 Unmute notifications" if is_muted else "🔇 Mute notifications")
        act_unread = menu.addAction("✅ Mark as read" if has_unread else "🔵 Mark as unread")
        menu.addSeparator()
        act_clear = menu.addAction("🧹 Clear history")
        act_delete = menu.addAction("🗑️ Delete chat")

        chosen = menu.exec(self.contact_list.viewport().mapToGlobal(pos))
        if chosen is None:
            return

        if chosen == act_pin:
            self._update_chat_pref(ctype, cid, pinned=not is_pinned)
        elif chosen == act_mute:
            self._update_chat_pref(ctype, cid, muted=not is_muted)
        elif chosen == act_unread:
            self._update_chat_pref(ctype, cid, manual_unread=not has_unread)
        elif chosen == act_clear:
            ans = QtWidgets.QMessageBox.question(
                self.win,
                "Clear history",
                f"តើអ្នកពិតជាចង់សម្អាតប្រវត្តិសារទាំងអស់ក្នុងឆាត '{cname}' មែនទេ?",
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                try:
                    requests.post(
                        f"{self.server_url}/api/messages/clear",
                        json={"user_id": self.user_id, "target_type": ctype, "target_id": cid},
                        timeout=5,
                    )
                    if self.active_target and self.active_target["type"] == ctype and self.active_target["id"] == cid:
                        self.current_messages = []
                        self._clear_chat_widgets()
                    self.refresh_contacts()
                except Exception as e:
                    QtWidgets.QMessageBox.warning(self.win, "Error", str(e))
        elif chosen == act_delete:
            ans = QtWidgets.QMessageBox.question(
                self.win,
                "Delete chat",
                f"តើអ្នកពិតជាចង់លុបឆាត '{cname}' ចេញពីបញ្ជីឆាតមែនទេ?",
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                try:
                    requests.post(
                        f"{self.server_url}/api/chat/delete",
                        json={"user_id": self.user_id, "target_type": ctype, "target_id": cid},
                        timeout=5,
                    )
                    if self.active_target and self.active_target["type"] == ctype and self.active_target["id"] == cid:
                        self.active_target = None
                        self.current_messages = []
                        self._clear_chat_widgets()
                        self._update_active_header()
                    self.refresh_contacts()
                except Exception as e:
                    QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    def _update_chat_pref(self, target_type: str, target_id: str, pinned=None, muted=None, manual_unread=None):
        payload = {
            "user_id": self.user_id,
            "target_type": target_type,
            "target_id": target_id,
        }
        if pinned is not None:
            payload["pinned"] = bool(pinned)
        if muted is not None:
            payload["muted"] = bool(muted)
        if manual_unread is not None:
            payload["manual_unread"] = bool(manual_unread)
        try:
            r = requests.post(f"{self.server_url}/api/chat/prefs", json=payload, timeout=4)
            if r.status_code == 200:
                self.refresh_contacts()
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    def _is_chat_muted(self, target_type: str, target_id: str) -> bool:
        for c in self.contacts:
            if c.get("type") == target_type and c.get("id") == target_id:
                return bool(c.get("muted", False))
        return False

    def open_chat_with(self, target: dict):
        self.active_target = target
        self._sync_contact_selection_styles(target["type"], target["id"])
        self._clear_reply()
        self._update_active_header()
        self._update_fr_confirm_bar()
        self.load_messages()

    def open_chat_by_id(self, target_type: str, target_id: str, name: str = ""):
        for i in range(self.contact_list.count()):
            it = self.contact_list.item(i)
            c = it.data(QtCore.Qt.ItemDataRole.UserRole)
            if c and c["type"] == target_type and c["id"] == target_id:
                self.contact_list.setCurrentRow(i)
                self.open_chat_with(c)
                return
        self.open_chat_with({"type": target_type, "id": target_id, "name": name or target_id, "online": False})

    def _update_active_header(self):
        if not self.active_target:
            self.ui.label_name.setText("Select a chat...")
            self.hdr_status_lbl.setText("Select a chat")
            self.hdr_avatar_lbl.setPixmap(
                _make_status_avatar_pixmap("", "?", size=42, show_dot=False, ring_hex="#7dd3fc")
            )
            if hasattr(self, "btn_chat_info"):
                self.btn_chat_info.setVisible(False)
            return
        t = self.active_target
        is_grp = (t["type"] == "group")
        is_online = bool(t.get("online", False))
        av_url = t.get("avatar_url", "")
        av_local = self._download_to_cache(av_url) if av_url else ""

        if hasattr(self, "btn_chat_info"):
            self.btn_chat_info.setVisible(True)
            self.btn_chat_info.setText("👥" if is_grp else "👤")
            self.btn_chat_info.setToolTip("Group Info & Management" if is_grp else "Contact Profile")

        self.hdr_avatar_lbl.setPixmap(
            _make_status_avatar_pixmap(
                av_local,
                t.get("name") or t.get("id", ""),
                size=42,
                is_group=is_grp,
                show_dot=(not is_grp),
                online=is_online,
                ring_hex="#7dd3fc",
                dot_border_hex="#00557f",
            )
        )
        if is_grp:
            self.ui.label_name.setText(t["name"])
            cnt = t.get("member_count", "")
            self.hdr_status_lbl.setText(f"👥 {cnt} members • Click 👥 to manage" if cnt else "👥 Group Chat")
            self.hdr_status_lbl.setStyleSheet(
                "color: #0284c7; font-family: 'Segoe UI Emoji', 'Segoe UI', sans-serif; "
                "font-size: 8.5pt; font-weight: 600; background: transparent;"
            )
        else:
            self.ui.label_name.setText(t["name"])
            if is_online:
                self.hdr_status_lbl.setText("🟢 Online")
                self.hdr_status_lbl.setStyleSheet(
                    "color: #16a34a; font-family: 'Segoe UI Emoji', 'Segoe UI', sans-serif; "
                    "font-size: 8.5pt; font-weight: 700; background: transparent;"
                )
            else:
                self.hdr_status_lbl.setText("⚪ Offline")
                self.hdr_status_lbl.setStyleSheet(
                    "color: #64748b; font-family: 'Segoe UI Emoji', 'Segoe UI', sans-serif; "
                    "font-size: 8.5pt; font-weight: 600; background: transparent;"
                )

    # --------------------------------------------------------------------------
    # MESSAGES LOADING, WIDGET RENDERING & SCROLLING
    # --------------------------------------------------------------------------
    def _play_msg_sound(self, is_outgoing: bool = False):
        """Plays the user's selected <= 0:00:02 Message Sound from Ring/ folder."""
        try:
            snd = get_effective_msg_sound()
            vol = (load_media_volume() / 100.0) * (0.55 if is_outgoing else 0.92)
            if vol <= 0.01:
                return
            if snd and os.path.exists(snd) and self._msg_sound_player.play(snd, volume=vol):
                return
            if not is_outgoing:
                QtWidgets.QApplication.beep()
        except Exception:
            pass

    def _clear_chat_widgets(self):
        self._bubble_widgets.clear()
        self._rendered_groups = []
        while self.chat_vbox.count() > 1:
            it = self.chat_vbox.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    def _remove_message_widget(self, msg_id):
        was_album = isinstance(self._bubble_widgets.get(msg_id), AlbumBubbleWidget)
        self.current_messages = [m for m in self.current_messages if m.get("id") != msg_id]
        if was_album:
            self._render_all_messages()
            return
        if msg_id in self._bubble_widgets:
            w = self._bubble_widgets.pop(msg_id)
            self.chat_vbox.removeWidget(w)
            w.deleteLater()
            if hasattr(self, "_rendered_groups"):
                self._rendered_groups = [g for g in self._rendered_groups if g["widget"] is not w]

    def _scroll_to_bottom(self):
        QtCore.QTimer.singleShot(
            40,
            lambda: self.chat_scroll.verticalScrollBar().setValue(
                self.chat_scroll.verticalScrollBar().maximum()
            ),
        )

    def _render_all_messages(self):
        self._clear_chat_widgets()
        groups = []
        for m in self.current_messages:
            if groups and _can_merge_into_album(groups[-1], m):
                groups[-1].append(m)
            else:
                groups.append([m])
        for grp in groups:
            if len(grp) >= 2:
                self._add_album_widget(grp)
            else:
                self._add_bubble_widget(grp[0])

    def load_messages(self):
        if not self.active_target:
            return
        try:
            r = requests.get(
                f"{self.server_url}/api/messages",
                params={
                    "user_id": self.user_id,
                    "target_type": self.active_target["type"],
                    "target_id": self.active_target["id"],
                },
                timeout=4,
            )
            if r.status_code == 200:
                self.current_messages = r.json().get("messages", [])
                self._render_all_messages()
                self._scroll_to_bottom()
                self._mark_active_chat_seen()
        except Exception:
            pass

    def _mark_active_chat_seen(self):
        if not self.active_target:
            return
        self.ws.send_json(
            {
                "action": "mark_seen",
                "target_type": self.active_target["type"],
                "target_id": self.active_target["id"],
            }
        )

    def _handle_incoming_message(self, msg: dict):
        sender = str(msg.get("sender_id", "")).upper()
        msg_t_type = msg.get("target_type", "user")
        msg_peer_id = msg.get("target_id") if msg_t_type == "group" else sender

        if not self.active_target:
            if sender != self.user_id and not self._is_chat_muted(msg_t_type, msg_peer_id):
                self._play_msg_sound(is_outgoing=False)
            return
        t_type = self.active_target["type"]
        t_id = self.active_target["id"]

        belongs = False
        if t_type == "group" and msg_t_type == "group" and msg.get("target_id") == t_id:
            belongs = True
        elif t_type == "user" and msg_t_type == "user":
            d = msg.get("target_id")
            if (sender == self.user_id and d == t_id) or (sender == t_id and d == self.user_id):
                belongs = True

        if belongs:
            self.current_messages.append(msg)
            # Live-merge into last bubble if this message belongs to the same Photo/Video album!
            if (
                hasattr(self, "_rendered_groups")
                and self._rendered_groups
                and _can_merge_into_album(self._rendered_groups[-1]["msgs"], msg)
            ):
                last_grp = self._rendered_groups.pop()
                old_w = last_grp["widget"]
                for om in last_grp["msgs"]:
                    if om.get("id") in self._bubble_widgets:
                        self._bubble_widgets.pop(om.get("id"), None)
                self.chat_vbox.removeWidget(old_w)
                old_w.deleteLater()
                merged_msgs = last_grp["msgs"] + [msg]
                self._add_album_widget(merged_msgs)
            else:
                self._add_bubble_widget(msg)
            self._scroll_to_bottom()
            if sender != self.user_id:
                self._mark_active_chat_seen()
                if not self._is_chat_muted(t_type, t_id):
                    self._play_msg_sound(is_outgoing=False)
            if hasattr(self.ui, "label_time"):
                self.ui.label_time.setText(msg.get("time_short", ""))
        elif sender != self.user_id and not self._is_chat_muted(msg_t_type, msg_peer_id):
            self._play_msg_sound(is_outgoing=False)

    def _download_to_cache(self, file_url: str) -> str:
        if not file_url:
            return ""
        if file_url in self._downloaded_files and os.path.exists(self._downloaded_files[file_url]):
            return self._downloaded_files[file_url]
        try:
            full_url = file_url if file_url.startswith("http") else f"{self.server_url}{file_url}"
            fname = os.path.basename(urllib.parse.urlparse(full_url).path) or "download.bin"
            local_path = os.path.join(CACHE_DIR, fname)
            if not os.path.exists(local_path):
                r = requests.get(full_url, timeout=15)
                if r.status_code == 200:
                    with open(local_path, "wb") as f:
                        f.write(r.content)
            if os.path.exists(local_path):
                self._downloaded_files[file_url] = local_path
                return local_path
        except Exception:
            pass
        return ""

    def _add_bubble_widget(self, msg: dict):
        is_me = str(msg.get("sender_id", "")).upper() == self.user_id
        file_url = msg.get("file_url", "")
        local_path = self._download_to_cache(file_url) if file_url else ""

        sender_av_url = msg.get("sender_avatar", "")
        if not sender_av_url and is_me and self.avatar_url:
            sender_av_url = self.avatar_url
        sender_av_path = self._download_to_cache(sender_av_url) if sender_av_url else ""

        bubble = ChatBubbleWidget(
            msg=msg,
            is_me=is_me,
            local_media_path=local_path,
            sender_avatar_path=sender_av_path,
            on_open_image=self._open_image_viewer,
            on_play_video=self._open_video_player,
            on_open_file=self._open_local_file,
            on_context_menu=self._show_message_context_menu,
            on_voice_play=self._on_voice_play_started,
        )
        # Insert right before the bottom stretch item
        self.chat_vbox.insertWidget(max(0, self.chat_vbox.count() - 1), bubble)
        mid = msg.get("id")
        if mid is not None:
            self._bubble_widgets[mid] = bubble
        if not hasattr(self, "_rendered_groups"):
            self._rendered_groups = []
        self._rendered_groups.append({"msgs": [msg], "widget": bubble})

    def _add_album_widget(self, msgs: list):
        if not msgs:
            return
        last_m = msgs[-1]
        is_me = str(last_m.get("sender_id", "")).upper() == self.user_id
        sender_av_url = last_m.get("sender_avatar", "")
        if not sender_av_url and is_me and self.avatar_url:
            sender_av_url = self.avatar_url
        sender_av_path = self._download_to_cache(sender_av_url) if sender_av_url else ""

        items = []
        for m in msgs:
            f_url = m.get("file_url", "")
            lp = self._download_to_cache(f_url) if f_url else ""
            items.append((m, lp))

        album = AlbumBubbleWidget(
            items=items,
            is_me=is_me,
            sender_avatar_path=sender_av_path,
            on_open_album_image=self._open_album_image_viewer,
            on_play_video=self._open_video_player,
            on_context_menu=self._show_message_context_menu,
        )
        self.chat_vbox.insertWidget(max(0, self.chat_vbox.count() - 1), album)
        for m in msgs:
            mid = m.get("id")
            if mid is not None:
                self._bubble_widgets[mid] = album
        if not hasattr(self, "_rendered_groups"):
            self._rendered_groups = []
        self._rendered_groups.append({"msgs": list(msgs), "widget": album})

    # --------------------------------------------------------------------------
    # IN-APP VIEWERS & RIGHT-CLICK CHAT MENUS
    # --------------------------------------------------------------------------
    def _on_voice_play_started(self, audio_out):
        self._last_voice_audio_out = audio_out
        if hasattr(self, "media_vol_hud") and self.media_vol_hud is not None:
            self.media_vol_hud.show_for_audio(audio_out, self.chat_panel_widget, load_media_volume())

    def _show_header_chat_menu(self):
        """3-dot (⋮) Menu at top-right of Chat Header — 1-click access to Volume, Theme, Ringtone & Chat Actions."""
        menu = QtWidgets.QMenu(self.win)
        menu.setStyleSheet("""
            QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #008dce; padding: 6px; font: 700 9.5pt "Segoe UI"; }
            QMenu::item { padding: 7px 18px; border-radius: 5px; }
            QMenu::item:selected { background-color: #008dce; color: #ffffff; }
            QMenu::separator { height: 1px; background: #334155; margin: 5px 8px; }
        """)

        # Inline Media Volume Level control right inside the ⋮ Menu (saved automatically!)
        vol_wrap = QtWidgets.QWidget()
        vol_wrap.setStyleSheet("background: transparent;")
        v_lay = QtWidgets.QHBoxLayout(vol_wrap)
        v_lay.setContentsMargins(12, 6, 12, 6)
        v_lay.setSpacing(8)
        cur_vol = load_media_volume()
        lbl_vi = QtWidgets.QLabel("🔇" if cur_vol == 0 else "🔊")
        lbl_vi.setStyleSheet("color: #38bdf8; font-size: 14px; background: transparent;")
        sld = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        sld.setRange(0, 100)
        sld.setValue(cur_vol)
        sld.setFixedWidth(120)
        sld.setStyleSheet(
            "QSlider::groove:horizontal { height: 5px; background: #334155; border-radius: 2px; }"
            "QSlider::sub-page:horizontal { background: #38bdf8; border-radius: 2px; }"
            "QSlider::handle:horizontal { background: #ffffff; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }"
        )
        lbl_vp = QtWidgets.QLabel(f"{cur_vol}%")
        lbl_vp.setFixedWidth(34)
        lbl_vp.setStyleSheet("color: #f8fafc; font-weight: 800; font-size: 8.5pt; background: transparent;")

        def _on_menu_vol(v):
            save_media_volume(v)
            lbl_vi.setText("🔇" if v == 0 else ("🔉" if v < 50 else "🔊"))
            lbl_vp.setText(f"{v}%")
            ao = getattr(self, "_last_voice_audio_out", None)
            if ao is not None:
                try:
                    ao.setVolume(v / 100.0)
                except Exception:
                    pass

        sld.valueChanged.connect(_on_menu_vol)
        v_lay.addWidget(lbl_vi)
        v_lay.addWidget(sld)
        v_lay.addWidget(lbl_vp)
        wa = QtWidgets.QWidgetAction(menu)
        wa.setDefaultWidget(vol_wrap)
        menu.addAction(wa)
        menu.addSeparator()

        act_theme = menu.addAction("🎨 Chat Background / Wallpaper")
        act_ring = menu.addAction("🔔 Custom Ringtone & Profile")
        act_night = menu.addAction("☀️ Switch to Light Mode" if self._night_mode else "🌙 Switch to Night Mode")

        act_info = act_pin = act_mute = act_unread = act_search = act_export = act_clear = act_delete = None
        t = self.active_target
        if t:
            menu.addSeparator()
            is_pinned = bool(t.get("pinned", False))
            is_muted = bool(t.get("muted", False))
            has_unread = int(t.get("unread_count", 0) or 0) > 0 or bool(t.get("manual_unread", False))
            act_info = menu.addAction("👥 Group Info & Management" if t["type"] == "group" else "👤 Contact Profile")
            act_search = menu.addAction("🔍 Search in Chat")
            act_pin = menu.addAction("📌 Unpin Chat" if is_pinned else "📌 Pin Chat")
            act_mute = menu.addAction("🔊 Unmute Notifications" if is_muted else "🔇 Mute Notifications")
            act_unread = menu.addAction("✅ Mark as Read" if has_unread else "🔵 Mark as Unread")
            menu.addSeparator()
            act_export = menu.addAction("💾 Export Chat")
            act_clear = menu.addAction("🧹 Clear Chat History")
            act_delete = menu.addAction("🗑️ Delete Chat")

        pos = self.btn_chat_menu.mapToGlobal(QtCore.QPoint(0, self.btn_chat_menu.height() + 4))
        chosen = menu.exec(pos)
        if chosen is None:
            return
        if chosen in (act_theme, act_ring):
            self.edit_profile_dialog()
        elif chosen == act_night:
            self.toggle_night_mode()
        elif t and chosen == act_info:
            self.open_active_info_dialog()
        elif t and chosen == act_search:
            self.search_in_chat()
        elif t and chosen == act_pin:
            self._update_chat_pref(t["type"], t["id"], pinned=not bool(t.get("pinned", False)))
        elif t and chosen == act_mute:
            self._update_chat_pref(t["type"], t["id"], muted=not bool(t.get("muted", False)))
        elif t and chosen == act_unread:
            has_u = int(t.get("unread_count", 0) or 0) > 0 or bool(t.get("manual_unread", False))
            self._update_chat_pref(t["type"], t["id"], manual_unread=not has_u)
        elif t and chosen == act_export:
            self._export_active_chat()
        elif t and chosen == act_clear:
            self._clear_all_chat_history()
        elif t and chosen == act_delete:
            ans = QtWidgets.QMessageBox.question(
                self.win,
                "Delete Chat",
                f"Delete chat '{t.get('name', t['id'])}' from your chat list?",
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                try:
                    requests.post(
                        f"{self.server_url}/api/chat/delete",
                        json={"user_id": self.user_id, "target_type": t["type"], "target_id": t["id"]},
                        timeout=5,
                    )
                    self.active_target = None
                    self.current_messages = []
                    self._clear_chat_widgets()
                    self._update_active_header()
                    self.refresh_contacts()
                except Exception as e:
                    QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    def _open_image_viewer(self, local_path: str, title: str):
        dlg = ImageViewerDialog(local_path, title=title, parent=self.win)
        dlg.exec()

    def _open_album_image_viewer(self, local_path: str, title: str, album_items: list, start_index: int = 0):
        dlg = ImageViewerDialog(
            local_path,
            title=title,
            parent=self.win,
            album_items=album_items,
            start_index=start_index,
        )
        dlg.exec()

    def _open_video_player(self, local_path: str, title: str):
        dlg = VideoPlayerDialog(local_path, title=title, parent=self.win)
        dlg.exec()

    def _open_local_file(self, local_path: str):
        try:
            os.startfile(local_path)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Open File Error", str(e))

    def _save_media_as(self, local_path: str, orig_name: str):
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.win, "Save File As", orig_name or os.path.basename(local_path), "All Files (*)"
        )
        if dest:
            shutil.copy2(local_path, dest)
            QtWidgets.QMessageBox.information(self.win, "Saved", f"✅ Saved to:\n{dest}")

    def _set_reply(self, msg: dict):
        s_name = msg.get("sender_name") or msg.get("sender_id") or ""
        mt = msg.get("msg_type", "text")
        if mt == "image":
            prev = f"[Image] {msg.get('file_name', '')}"
        elif mt == "video":
            prev = f"[Video] {msg.get('file_name', '')}"
        elif mt == "file":
            prev = f"[File] {msg.get('file_name', '')}"
        else:
            prev = (msg.get("content") or "").replace("\n", " ")[:45]
        self._reply_to = {"sender_name": s_name, "preview": prev}
        self.lbl_reply_preview.setText(f"↩ Replying to {s_name}: {prev}")
        self.reply_banner.setVisible(True)
        self.ui.lineEdit_message.setFocus()

    def _clear_reply(self):
        self._reply_to = None
        self.reply_banner.setVisible(False)
        self.lbl_reply_preview.clear()

    def _show_message_context_menu(self, msg: dict, local_path: str, global_pos: QtCore.QPoint):
        menu = QtWidgets.QMenu(self.win)
        menu.setStyleSheet("""
            QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #008dce; padding: 4px; font: 700 9pt "Segoe UI"; }
            QMenu::item { padding: 6px 16px; border-radius: 4px; }
            QMenu::item:selected { background-color: #008dce; color: #ffffff; }
            QMenu::separator { height: 1px; background: #334155; margin: 4px 8px; }
        """)

        act_reply = menu.addAction("↩️ Reply")
        act_forward = menu.addAction("↪️ Forward")
        act_copy = menu.addAction("📋 Copy Text")
        act_share = menu.addAction("📤 Share")

        mt = msg.get("msg_type", "text")
        fname = msg.get("file_name", "")
        if mt == "file" and fname:
            det = detect_media_type(fname)
            if det in ("image", "video"):
                mt = det

        act_view = act_save = None
        if local_path and os.path.exists(local_path):
            menu.addSeparator()
            if mt == "image":
                act_view = menu.addAction("🖼️ View Full Image")
            elif mt == "video":
                act_view = menu.addAction("▶️ Play Video")
            else:
                act_view = menu.addAction("📂 Open File")
            act_save = menu.addAction("💾 Save As...")

        menu.addSeparator()
        can_delete = (self.user_id == "ADMIN") or (str(msg.get("sender_id", "")).upper() == self.user_id)
        act_delete = menu.addAction("🗑️ Delete Message") if can_delete else None
        act_search = menu.addAction("🔍 Search in Chat")
        act_export = menu.addAction("💾 Export Chat")
        act_clear = menu.addAction("🧹 Clear Chat History")

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen == act_reply:
            self._set_reply(msg)
        elif chosen == act_forward:
            self._forward_message_dialog(msg)
        elif chosen == act_copy:
            txt = msg.get("content") or msg.get("file_name") or ""
            QtWidgets.QApplication.clipboard().setText(txt)
        elif chosen == act_share:
            self._share_message(msg, local_path)
        elif act_view is not None and chosen == act_view:
            if mt == "image":
                self._open_image_viewer(local_path, fname or "Image")
            elif mt == "video":
                self._open_video_player(local_path, fname or "Video")
            else:
                self._open_local_file(local_path)
        elif act_save is not None and chosen == act_save:
            self._save_media_as(local_path, fname)
        elif act_delete is not None and chosen == act_delete:
            self._delete_single_message(msg)
        elif chosen == act_search:
            self.search_in_chat()
        elif chosen == act_export:
            self._export_active_chat()
        elif chosen == act_clear:
            self._clear_all_chat_history()

    def _show_empty_chat_menu(self, pos: QtCore.QPoint):
        if not self.active_target:
            return
        menu = QtWidgets.QMenu(self.win)
        menu.setStyleSheet("""
            QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #008dce; padding: 4px; font: 700 9pt "Segoe UI"; }
            QMenu::item { padding: 6px 16px; border-radius: 4px; }
            QMenu::item:selected { background-color: #008dce; color: #ffffff; }
            QMenu::separator { height: 1px; background: #334155; margin: 4px 8px; }
        """)
        act_refresh = menu.addAction("🔄 Refresh Messages")
        act_search = menu.addAction("🔍 Search in Chat")
        act_theme = menu.addAction("🎨 Chat Background / Wallpaper")
        act_export = menu.addAction("💾 Export Chat")
        menu.addSeparator()
        act_clear = menu.addAction("🧹 Clear Chat History")

        chosen = menu.exec(self.chat_container.mapToGlobal(pos))
        if chosen == act_refresh:
            self.load_messages()
        elif chosen == act_search:
            self.search_in_chat()
        elif chosen == act_theme:
            self.edit_profile_dialog()
        elif chosen == act_export:
            self._export_active_chat()
        elif chosen == act_clear:
            self._clear_all_chat_history()

    def _forward_message_dialog(self, msg: dict):
        if not self.contacts:
            QtWidgets.QMessageBox.information(self.win, "Forward", "No contacts or groups available to forward to.")
            return
        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle("↪️ Forward Message")
        dlg.setMinimumSize(320, 360)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.addWidget(QtWidgets.QLabel("Select chat(s) to forward this message to:"))

        lst = QtWidgets.QListWidget()
        lst.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.MultiSelection)
        for c in self.contacts:
            prefix = "👥" if c["type"] == "group" else ("🟢" if c.get("online") else "⚪")
            it = QtWidgets.QListWidgetItem(f"{prefix} {c['name']} ({c['id']})")
            it.setData(QtCore.Qt.ItemDataRole.UserRole, c)
            lst.addItem(it)
        lay.addWidget(lst, 1)

        btns = QtWidgets.QHBoxLayout()
        btn_ok = QtWidgets.QPushButton("↪️ Forward")
        btn_ok.setStyleSheet("background:#008dce; color:#fff; font-weight:700; padding:7px 14px; border-radius:6px;")
        btn_cancel = QtWidgets.QPushButton("Cancel")
        btn_ok.clicked.connect(dlg.accept)
        btn_cancel.clicked.connect(dlg.reject)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)

        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        selected = lst.selectedItems()
        if not selected:
            return

        mt = msg.get("msg_type", "text")
        content = msg.get("content", "")
        file_url = msg.get("file_url", "")
        file_name = msg.get("file_name", "")
        s_name = msg.get("sender_name") or msg.get("sender_id") or ""
        if mt == "text" and content and not content.startswith("↪ Forwarded"):
            fwd_content = f"↪ Forwarded from {s_name}:\n{content}"
        else:
            fwd_content = content

        sent_cnt = 0
        for it in selected:
            target = it.data(QtCore.Qt.ItemDataRole.UserRole)
            if not target:
                continue
            ok = self.ws.send_json(
                {
                    "action": "send_message",
                    "target_type": target["type"],
                    "target_id": target["id"],
                    "msg_type": mt,
                    "content": fwd_content,
                    "file_url": file_url,
                    "file_name": file_name,
                }
            )
            if ok:
                sent_cnt += 1
        if sent_cnt > 0:
            QtWidgets.QMessageBox.information(
                self.win, "Forwarded", f"✅ Forwarded message to {sent_cnt} chat(s)."
            )

    def _share_message(self, msg: dict, local_path: str):
        s_name = msg.get("sender_name") or msg.get("sender_id") or ""
        t_str = msg.get("created_at") or msg.get("time_short") or ""
        content = msg.get("content") or ""
        fname = msg.get("file_name") or ""

        mime = QtCore.QMimeData()
        if local_path and os.path.exists(local_path):
            mime.setUrls([QtCore.QUrl.fromLocalFile(local_path)])
            share_txt = f"[{t_str}] {s_name}: {fname}" + (f"\n{content}" if content else "")
            mime.setText(share_txt)
            QtWidgets.QApplication.clipboard().setMimeData(mime)

            box = QtWidgets.QMessageBox(self.win)
            box.setWindowTitle("📤 Share File / Media")
            box.setIcon(QtWidgets.QMessageBox.Icon.Information)
            box.setText(
                f"✅ Copied '{fname}' to Clipboard!\n"
                f"You can paste (Ctrl+V) directly into Telegram, Messenger, Email, or any app."
            )
            btn_show = box.addButton("📂 Show in Folder", QtWidgets.QMessageBox.ButtonRole.ActionRole)
            box.addButton(QtWidgets.QMessageBox.StandardButton.Ok)
            box.exec()
            if box.clickedButton() == btn_show:
                try:
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(local_path)])
                except Exception:
                    os.startfile(os.path.dirname(local_path))
        else:
            share_txt = f"[{t_str}] {s_name}:\n{content}" if s_name else content
            mime.setText(share_txt)
            QtWidgets.QApplication.clipboard().setMimeData(mime)
            QtWidgets.QMessageBox.information(
                self.win,
                "📤 Share Message",
                "✅ Message copied to Clipboard!\nYou can paste (Ctrl+V) to share in any app.",
            )

    def _export_active_chat(self):
        if not self.active_target:
            return
        if not self.current_messages:
            QtWidgets.QMessageBox.information(self.win, "Export Chat", "No messages to export in this chat.")
            return

        t = self.active_target
        cname = t.get("name") or t.get("id", "chat")
        cid = t.get("id", "")
        safe_cid = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in f"{cname}_{cid}")[:45]
        date_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_path = os.path.join(os.path.expanduser("~"), "Desktop", f"Export_Chat_{safe_cid}_{date_tag}.html")

        save_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.win,
            f"Export Chat — {cname}",
            default_path,
            "HTML Chat Report (*.html);;Text Log (*.txt);;JSON Data (*.json)",
        )
        if not save_path:
            return

        try:
            ext = os.path.splitext(save_path)[1].lower()
            exported_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if ext == ".json":
                payload = {
                    "chat_name": cname,
                    "chat_id": cid,
                    "chat_type": t.get("type", "user"),
                    "exported_at": exported_at,
                    "total_messages": len(self.current_messages),
                    "messages": self.current_messages,
                }
                with open(save_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
            elif ext == ".txt":
                lines = [
                    f"TOOL CHAT — EXPORTED CONVERSATION",
                    f"Chat       : {cname} ({cid})",
                    f"Exported At: {exported_at}",
                    f"Messages   : {len(self.current_messages)}",
                    "=" * 60,
                    "",
                ]
                for m in self.current_messages:
                    body = m.get("content") or ""
                    if m.get("file_name"):
                        tag = f"[{(m.get('msg_type') or 'file').upper()}: {m.get('file_name')}]"
                        body = f"{tag} {body}".strip()
                    lines.append(
                        f"[{m.get('created_at', m.get('time_short', ''))}] {m.get('sender_name', m.get('sender_id', ''))}: {body}"
                    )
                with open(save_path, "w", encoding="utf-8-sig") as f:
                    f.write("\n".join(lines))
            else:
                rows_html = []
                for m in self.current_messages:
                    is_me = str(m.get("sender_id", "")).upper() == self.user_id
                    cls = "me" if is_me else "other"
                    s_esc = html_lib.escape(f"{m.get('sender_name', m.get('sender_id', ''))} ({m.get('sender_id', '')})")
                    ts_esc = html_lib.escape(m.get("created_at") or m.get("time_short") or "")
                    txt_esc = html_lib.escape(m.get("content", "")).replace("\n", "<br>")
                    media_html = ""
                    if m.get("file_name"):
                        media_html = f'<div class="media">📎 [{html_lib.escape((m.get("msg_type") or "file").upper())}] {html_lib.escape(m.get("file_name", ""))}</div>'
                    rows_html.append(
                        f'<div class="msg {cls}"><div class="meta"><b>{s_esc}</b><span>{ts_esc}</span></div>{media_html}<div class="txt">{txt_esc}</div></div>'
                    )
                doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>Export Chat — {html_lib.escape(cname)}</title>
<style>
body{{font-family:"Segoe UI","Khmer OS Siemreap",sans-serif;background:#f1f5f9;color:#0f172a;margin:0;padding:20px;}}
.hdr{{background:#00557f;color:#fff;padding:16px 20px;border-radius:12px;margin-bottom:16px;}}
.box{{background:#fff;border-radius:12px;padding:14px 18px;box-shadow:0 2px 8px rgba(0,0,0,.06);}}
.msg{{margin:8px 0;padding:10px 12px;border-radius:10px;max-width:80%;}}
.msg.me{{background:#e0f2fe;margin-left:auto;border-left:4px solid #008dce;}}
.msg.other{{background:#f8fafc;border-left:4px solid #94a3b8;}}
.meta{{font-size:11.5px;color:#475569;display:flex;justify-content:space-between;gap:12px;margin-bottom:4px;}}
.media{{font-size:12px;font-weight:700;color:#0369a1;margin-bottom:3px;}}
.txt{{font-size:13.5px;line-height:1.45;word-break:break-word;}}
</style></head><body>
<div class="hdr">
  <h2 style="margin:0 0 4px;">💾 Tool Chat — Exported Chat</h2>
  <div style="font-size:13px;opacity:.92;">💬 <b>{html_lib.escape(cname)}</b> ({html_lib.escape(cid)}) | 📅 {html_lib.escape(exported_at)} | ✉️ <b>{len(self.current_messages)}</b> messages</div>
</div>
<div class="box">{"".join(rows_html)}</div>
</body></html>"""
                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(doc)

            ans = QtWidgets.QMessageBox.question(
                self.win,
                "Export Complete",
                f"✅ Exported {len(self.current_messages)} messages to:\n{save_path}\n\nOpen file now?",
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                os.startfile(save_path)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Export Error", str(e))

    def _delete_single_message(self, msg: dict):
        mid = msg.get("id")
        if mid is None:
            return
        ans = QtWidgets.QMessageBox.question(
            self.win,
            "Delete Message",
            "តើអ្នកពិតជាចង់លុបសារនេះចោលមែនទេ?\n(សារនឹងត្រូវលុបចេញពីទាំងសងខាង!)",
        )
        if ans != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            r = requests.delete(
                f"{self.server_url}/api/messages/{mid}",
                params={"requester_id": self.user_id},
                timeout=4,
            )
            if r.status_code == 200:
                self._remove_message_widget(mid)
                self.refresh_contacts()
            else:
                detail = r.json().get("detail", r.text)
                QtWidgets.QMessageBox.warning(self.win, "Delete Failed", str(detail))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    def _clear_all_chat_history(self):
        if not self.active_target:
            return
        ans = QtWidgets.QMessageBox.question(
            self.win,
            "Clear Chat History",
            f"តើអ្នកពិតជាចង់លុបសារទាំងអស់ក្នុងឆាត '{self.active_target.get('name')}' មែនទេ?",
        )
        if ans != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            r = requests.post(
                f"{self.server_url}/api/messages/clear",
                json={
                    "user_id": self.user_id,
                    "target_type": self.active_target["type"],
                    "target_id": self.active_target["id"],
                },
                timeout=5,
            )
            if r.status_code == 200:
                self.current_messages = []
                self._clear_chat_widgets()
                self.refresh_contacts()
            else:
                QtWidgets.QMessageBox.warning(self.win, "Error", r.text)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    # --------------------------------------------------------------------------
    # SENDING MESSAGES / IMAGES / VIDEOS / FILES / EMOJI / LOCATION
    # --------------------------------------------------------------------------
    def _ensure_target(self) -> bool:
        if not self.active_target:
            QtWidgets.QMessageBox.information(
                self.win, "Select Chat", "សូមជ្រើសរើសអ្នកជជែក ឬ Group ជាមុនសិន!"
            )
            return False
        return True

    def send_text_message(self):
        if not self._ensure_target():
            return
        text = self.ui.lineEdit_message.text().strip()
        has_att = bool(self._pending_attachments)
        if not text and not has_att:
            return

        # 1. Send any queued photos / videos / files first (only when user presses Send!)
        sent_any = False
        if has_att:
            to_send = list(self._pending_attachments)
            self._clear_pending_attachments()
            media_cnt = sum(1 for it in to_send if it.get("msg_type") in ("image", "video"))
            batch_album_id = f"alb_{int(time.time() * 1000)}_{secrets.token_hex(3)}" if media_cnt >= 2 else ""
            for item in to_send:
                alb = batch_album_id if item.get("msg_type") in ("image", "video") else ""
                if self._upload_and_send(item["path"], item["msg_type"], album_id=alb):
                    sent_any = True

        # 2. Send optional text / caption
        if text:
            if self._reply_to:
                text = f"↩ {self._reply_to['sender_name']}: {self._reply_to['preview']}\n{text}"
            ok = self.ws.send_json(
                {
                    "action": "send_message",
                    "target_type": self.active_target["type"],
                    "target_id": self.active_target["id"],
                    "msg_type": "text",
                    "content": text,
                }
            )
            if ok:
                sent_any = True
                self.ui.lineEdit_message.clear()
                self._clear_reply()
            else:
                QtWidgets.QMessageBox.warning(
                    self.win, "Disconnected", "Not connected to server! Reconnecting..."
                )

    def _upload_and_send(self, file_path: str, msg_type: str = None, album_id: str = "") -> bool:
        if not msg_type:
            msg_type = detect_media_type(file_path)
        try:
            with open(file_path, "rb") as f:
                r = requests.post(
                    f"{self.server_url}/api/upload",
                    files={"file": (os.path.basename(file_path), f)},
                    timeout=60,
                )
            if r.status_code != 200:
                QtWidgets.QMessageBox.warning(self.win, "Upload Failed", r.text)
                return False
            info = r.json()
            # Pre-cache locally so sender sees thumbnail instantly without re-downloading
            f_url = info.get("file_url", "")
            if f_url:
                local_copy = os.path.join(CACHE_DIR, os.path.basename(f_url))
                try:
                    shutil.copy2(file_path, local_copy)
                    self._downloaded_files[f_url] = local_copy
                except Exception:
                    pass

            self.ws.send_json(
                {
                    "action": "send_message",
                    "target_type": self.active_target["type"],
                    "target_id": self.active_target["id"],
                    "msg_type": msg_type,
                    "content": info.get("file_name", ""),
                    "file_url": f_url,
                    "file_name": info.get("file_name", ""),
                    "album_id": album_id,
                }
            )
            return True
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Upload Error", str(e))
            return False

    def send_voice_message(self):
        if not self._ensure_target():
            return
        dlg = VoiceRecorderDialog(parent=self.win)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted and dlg.recorded_wav_path:
            file_path = dlg.recorded_wav_path
            dur_lbl = dlg.recorded_duration
            try:
                with open(file_path, "rb") as f:
                    r = requests.post(
                        f"{self.server_url}/api/upload",
                        files={"file": (os.path.basename(file_path), f)},
                        timeout=30,
                    )
                if r.status_code != 200:
                    QtWidgets.QMessageBox.warning(self.win, "Upload Failed", r.text)
                    return
                info = r.json()
                f_url = info.get("file_url", "")
                if f_url:
                    local_copy = os.path.join(CACHE_DIR, os.path.basename(f_url))
                    try:
                        shutil.copy2(file_path, local_copy)
                        self._downloaded_files[f_url] = local_copy
                    except Exception:
                        pass
                self.ws.send_json(
                    {
                        "action": "send_message",
                        "target_type": self.active_target["type"],
                        "target_id": self.active_target["id"],
                        "msg_type": "voice",
                        "content": dur_lbl,
                        "file_url": f_url,
                        "file_name": info.get("file_name", "voice.wav"),
                    }
                )
            except Exception as e:
                QtWidgets.QMessageBox.warning(self.win, "Voice Send Error", str(e))

    def start_call(self, call_type: str = "voice"):
        if not self._ensure_target():
            return
        if self.active_target.get("type") != "user":
            QtWidgets.QMessageBox.information(
                self.win, "Call", "មុខងារ Call គាំទ្រការហៅ 1-on-1 (សូមជ្រើសរើសមនុស្សម្នាក់ជាមុនសិន)!"
            )
            return
        if self._active_call_dlg is not None:
            self._active_call_dlg.raise_()
            return

        peer_id = self.active_target["id"]
        peer_name = self.active_target.get("name", peer_id)
        room_id = f"call_{self.user_id}_{peer_id}_{int(time.time())}"

        dlg = CallDialog(
            server_url=self.server_url,
            user_id=self.user_id,
            peer_id=peer_id,
            peer_name=peer_name,
            room_id=room_id,
            call_type=call_type,
            is_caller=True,
            parent=self.win,
        )
        dlg.call_ended_by_user.connect(self._on_local_call_ended)
        self._active_call_dlg = dlg
        dlg.show()

        self.ws.send_json(
            {
                "action": "call_offer",
                "target_id": peer_id,
                "room_id": room_id,
                "call_type": call_type,
            }
        )

    def _handle_incoming_call(self, data: dict):
        from_id = data.get("from_id", "")
        from_name = data.get("from_name", from_id)
        room_id = data.get("room_id", "")
        call_type = data.get("call_type", "voice")

        if self._active_call_dlg is not None or self._incoming_call_dlg is not None:
            self.ws.send_json(
                {
                    "action": "call_reject",
                    "target_id": from_id,
                    "room_id": room_id,
                    "reason": "User is busy on another call.",
                }
            )
            return

        # Show sleek pure-black Incoming Call screen (NON-BLOCKING so caller hang-up closes it instantly!)
        ring_path = get_effective_call_ringtone()
        if not self.win.isVisible():
            self.win.showNormal()
            self.win.activateWindow()
        inc_dlg = IncomingCallDialog(
            caller_name=from_name,
            caller_id=from_id,
            call_type=call_type,
            ringtone_path=ring_path,
            parent=self.win,
        )
        inc_dlg._remote_cancelled = False
        self._incoming_call_dlg = inc_dlg
        self._incoming_call_room = room_id

        def _on_accepted():
            if self._incoming_call_dlg is inc_dlg:
                self._incoming_call_dlg = None
                self._incoming_call_room = ""
            if getattr(inc_dlg, "_remote_cancelled", False):
                return
            self.ws.send_json(
                {
                    "action": "call_accept",
                    "target_id": from_id,
                    "room_id": room_id,
                    "call_type": call_type,
                }
            )
            dlg = CallDialog(
                server_url=self.server_url,
                user_id=self.user_id,
                peer_id=from_id,
                peer_name=from_name,
                room_id=room_id,
                call_type=call_type,
                is_caller=False,
                parent=self.win,
            )
            dlg.call_ended_by_user.connect(self._on_local_call_ended)
            self._active_call_dlg = dlg
            dlg.show()

        def _on_rejected():
            if self._incoming_call_dlg is inc_dlg:
                self._incoming_call_dlg = None
                self._incoming_call_room = ""
            if getattr(inc_dlg, "_remote_cancelled", False):
                return
            self.ws.send_json(
                {
                    "action": "call_reject",
                    "target_id": from_id,
                    "room_id": room_id,
                    "reason": f"{self.username} declined the call.",
                }
            )

        inc_dlg.accepted.connect(_on_accepted)
        inc_dlg.rejected.connect(_on_rejected)
        inc_dlg.show()
        inc_dlg.raise_()
        inc_dlg.activateWindow()

    def _on_local_call_ended(self, target_id: str, room_id: str):
        self._active_call_dlg = None
        self.ws.send_json(
            {
                "action": "call_end",
                "target_id": target_id,
                "room_id": room_id,
            }
        )
        # Also fire reliable HTTP /api/call/end so mobile callee is guaranteed to cancel immediately
        def _http_end():
            try:
                requests.post(
                    f"{self.server_url}/api/call/end",
                    json={"user_id": self.user_id, "target_id": target_id, "room_id": room_id},
                    timeout=4,
                )
            except Exception:
                pass
        threading.Thread(target=_http_end, daemon=True).start()

    def send_image_or_video(self):
        if not self._ensure_target():
            return
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self.win,
            "Select Image(s) or Video(s) — Press Send to Upload",
            "",
            "Images & Videos (*.png *.jpg *.jpeg *.gif *.webp *.bmp *.mp4 *.mov *.avi *.mkv *.webm);;All Files (*)",
        )
        if paths:
            self._queue_attachments(paths)

    def send_file(self):
        if not self._ensure_target():
            return
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self.win, "Select File(s) — Press Send to Upload", "", "All Files (*)"
        )
        if paths:
            self._queue_attachments(paths)

    def _auto_detect_pc_location(self) -> dict:
        """Auto-detects current PC location via IP geolocation (no manual link needed)."""
        for url, mode in (
            ("http://ip-api.com/json/?fields=status,country,regionName,city,lat,lon,isp", "ip-api"),
            ("https://ipwho.is/", "ipwho"),
        ):
            try:
                r = requests.get(url, timeout=4, headers={"User-Agent": "ToolChat/1.0"})
                if r.status_code != 200:
                    continue
                d = r.json()
                if mode == "ip-api" and d.get("status") == "success" and d.get("lat") is not None:
                    lat, lon = float(d["lat"]), float(d["lon"])
                    return {
                        "ok": True,
                        "lat": lat,
                        "lon": lon,
                        "city": d.get("city", ""),
                        "country": d.get("country", ""),
                        "maps_url": f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}",
                    }
                if mode == "ipwho" and d.get("success") and d.get("latitude") is not None:
                    lat, lon = float(d["latitude"]), float(d["longitude"])
                    return {
                        "ok": True,
                        "lat": lat,
                        "lon": lon,
                        "city": d.get("city", ""),
                        "country": d.get("country", ""),
                        "maps_url": f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}",
                    }
            except Exception:
                continue
        return {"ok": False}

    def send_location(self):
        if not self._ensure_target():
            return

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        loc_info = self._auto_detect_pc_location()
        QtWidgets.QApplication.restoreOverrideCursor()

        if loc_info.get("ok"):
            # Sync detected location to server for Check Location too
            try:
                requests.post(
                    f"{self.server_url}/api/user/location",
                    json={
                        "user_id": self.user_id,
                        "lat": loc_info["lat"],
                        "lon": loc_info["lon"],
                        "source": "pc_auto_ip",
                    },
                    timeout=2,
                )
            except Exception:
                pass

            maps_url = loc_info["maps_url"]
            place = ", ".join(p for p in (loc_info.get("city"), loc_info.get("country")) if p) or "Detected Location"

            dlg = QtWidgets.QDialog(self.win)
            dlg.setWindowTitle("📍 Share Location (Auto-Detected)")
            dlg.setMinimumWidth(400)
            lay = QtWidgets.QVBoxLayout(dlg)
            lay.setSpacing(10)

            lbl_place = QtWidgets.QLabel(f"📍 Detected: <b>{place}</b><br>🧭 {loc_info['lat']:.6f}, {loc_info['lon']:.6f}")
            lbl_place.setStyleSheet("color: #00557f; font-size: 10pt;")
            lay.addWidget(lbl_place)

            in_link = QtWidgets.QLineEdit(maps_url)
            in_link.setPlaceholderText("Google Maps URL or address")
            lay.addWidget(in_link)

            row = QtWidgets.QHBoxLayout()
            btn_map = QtWidgets.QPushButton("🗺️ Open Map")
            btn_map.setStyleSheet("background-color: #f1f5f9; color: #0f172a; border: 1px solid #cbd5e1;")
            btn_map.clicked.connect(lambda: webbrowser.open(in_link.text().strip() or maps_url))
            btn_cancel = QtWidgets.QPushButton("Cancel")
            btn_cancel.setStyleSheet("background-color: #64748b; color: #ffffff;")
            btn_cancel.clicked.connect(dlg.reject)
            btn_send = QtWidgets.QPushButton("📍 Send Location")
            btn_send.setDefault(True)
            btn_send.clicked.connect(dlg.accept)
            row.addWidget(btn_map)
            row.addStretch()
            row.addWidget(btn_cancel)
            row.addWidget(btn_send)
            lay.addLayout(row)

            if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted and in_link.text().strip():
                self.ws.send_json(
                    {
                        "action": "send_message",
                        "target_type": self.active_target["type"],
                        "target_id": self.active_target["id"],
                        "msg_type": "location",
                        "content": in_link.text().strip(),
                    }
                )
            return

        # Offline fallback: allow manual entry if no internet
        loc, ok = QtWidgets.QInputDialog.getText(
            self.win,
            "📍 Share Location",
            "Could not auto-detect location (Offline). Enter address or Google Maps link:",
        )
        if ok and loc.strip():
            self.ws.send_json(
                {
                    "action": "send_message",
                    "target_type": self.active_target["type"],
                    "target_id": self.active_target["id"],
                    "msg_type": "location",
                    "content": loc.strip(),
                }
            )

    def show_emoji_picker(self):
        menu = QtWidgets.QMenu(self.win)
        container = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(container)
        grid.setSpacing(2)
        grid.setContentsMargins(6, 6, 6, 6)

        for idx, em in enumerate(EMOJI_LIST):
            btn = QtWidgets.QPushButton(em)
            btn.setFixedSize(32, 32)
            btn.setStyleSheet(
                "QPushButton { font-size: 16px; border: none; background: transparent; }"
                "QPushButton:hover { background: #cbd5e1; border-radius: 4px; }"
            )
            btn.clicked.connect(
                lambda checked=False, e=em, m=menu: (
                    self.ui.lineEdit_message.insert(e),
                    self.ui.lineEdit_message.setFocus(),
                    m.close(),
                )
            )
            grid.addWidget(btn, idx // 8, idx % 8)

        act = QtWidgets.QWidgetAction(menu)
        act.setDefaultWidget(container)
        menu.addAction(act)
        pos = self.ui.toolButton_emuji.mapToGlobal(QtCore.QPoint(-220, -180))
        menu.exec(pos)

    def search_in_chat(self):
        kw, ok = QtWidgets.QInputDialog.getText(
            self.win, "Search Chat", "បញ្ចូលពាក្យត្រូវស្វែងរកក្នុង Chat នេះ:"
        )
        # Clear previous highlights
        for bw in self._bubble_widgets.values():
            bw.set_highlight(False)
        if not ok or not kw.strip():
            return
        q = kw.strip().lower()
        first_match = None
        matched_cnt = 0
        for m in self.current_messages:
            hay = f"{m.get('content', '')} {m.get('file_name', '')} {m.get('sender_name', '')}".lower()
            if q in hay:
                bw = self._bubble_widgets.get(m.get("id"))
                if bw:
                    bw.set_highlight(True)
                    matched_cnt += 1
                    if first_match is None:
                        first_match = bw
        if first_match is not None:
            self.chat_scroll.ensureWidgetVisible(first_match)
        else:
            QtWidgets.QMessageBox.information(
                self.win, "Search", f"រកមិនឃើញពាក្យ '{kw.strip()}' ទេ!"
            )

    # --------------------------------------------------------------------------
    # TELEGRAM-STYLE LEFT MENU, FRIEND REQUESTS & NOTIFICATIONS
    # --------------------------------------------------------------------------
    def show_left_drawer_menu(self):
        menu = QtWidgets.QMenu(self.win)
        menu.setStyleSheet("""
            QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #008dce; padding: 6px; font: 700 9.5pt "Segoe UI"; }
            QMenu::item { padding: 7px 18px; border-radius: 5px; }
            QMenu::item:selected { background-color: #008dce; color: #ffffff; }
            QMenu::separator { height: 1px; background: #334155; margin: 5px 8px; }
        """)
        req_cnt = len(self._pending_requests)
        act_grp = menu.addAction("👥 New Group")
        act_fri = menu.addAction("👤 Add Friend (ID / Phone)")
        act_notif = menu.addAction(f"🔔 Notifications ({req_cnt})" if req_cnt > 0 else "🔔 Notifications")
        menu.addSeparator()
        act_night = menu.addAction("🌙 Night Mode")
        act_night.setCheckable(True)
        act_night.setChecked(bool(self._night_mode))
        act_prof = menu.addAction("⚙️ Settings & Profile")
        menu.addSeparator()
        act_web = menu.addAction("🌐 Open Web Chat in Browser")

        pos = self.btn_left_menu.mapToGlobal(QtCore.QPoint(0, self.btn_left_menu.height() + 4))
        chosen = menu.exec(pos)
        if chosen is None:
            return
        if chosen == act_grp:
            self.create_group_dialog()
        elif chosen == act_fri:
            self.add_friend_dialog()
        elif chosen == act_notif:
            self.open_notifications_dialog()
        elif chosen == act_night:
            self.toggle_night_mode(act_night.isChecked())
        elif chosen == act_prof:
            self.edit_profile_dialog()
        elif chosen == act_web:
            webbrowser.open(self.server_url)

    def refresh_friend_requests(self):
        try:
            r = requests.get(f"{self.server_url}/api/friends/requests/{self.user_id}", timeout=3)
            if r.status_code == 200:
                self._pending_requests = r.json().get("requests", [])
        except Exception:
            pass
        self._update_notif_button()
        self._update_fr_confirm_bar()

    def _update_notif_button(self):
        if not hasattr(self, "btn_quick_notif"):
            return
        cnt = len(self._pending_requests)
        if cnt > 0:
            self.btn_quick_notif.setText(f"🔔Notif ({cnt})")
            self.btn_quick_notif.setStyleSheet(
                "QPushButton { background-color: #ef4444; color: #ffffff; border: none; border-radius: 7px; "
                "padding: 5px 4px; font-size: 8pt; font-weight: 800; }"
                "QPushButton:hover { background-color: #dc2626; }"
            )
        else:
            self.btn_quick_notif.setText("🔔Notification")
            self.btn_quick_notif.setStyleSheet(
                "QPushButton { background-color: #008dce; color: #ffffff; border: none; border-radius: 7px; "
                "padding: 5px 4px; font-size: 8pt; font-weight: 800; }"
                "QPushButton:hover { background-color: #0284c7; }"
            )

    def _update_fr_confirm_bar(self):
        if not hasattr(self, "fr_confirm_bar"):
            return
        if not self.active_target or self.active_target.get("type") != "user":
            self.fr_confirm_bar.setVisible(False)
            return
        tid = str(self.active_target.get("id", "")).upper()
        match = next((req for req in self._pending_requests if str(req.get("user_id", "")).upper() == tid), None)
        if match:
            uname = match.get("username") or tid
            self.lbl_fr_confirm.setText(f"👋 {uname} ({tid}) sent you a friend request")
            self.fr_confirm_bar.setVisible(True)
        else:
            self.fr_confirm_bar.setVisible(False)

    def _confirm_active_fr_bar(self):
        if not self.active_target or self.active_target.get("type") != "user":
            return
        self._confirm_friend_request(self.active_target["id"])

    def _decline_active_fr_bar(self):
        if not self.active_target or self.active_target.get("type") != "user":
            return
        self._reject_friend_request(self.active_target["id"])

    def _confirm_friend_request(self, friend_id: str) -> bool:
        try:
            r = requests.post(
                f"{self.server_url}/api/friends/confirm",
                json={"user_id": self.user_id, "friend_id": str(friend_id).strip().upper()},
                timeout=4,
            )
            if r.status_code == 200:
                self.refresh_friend_requests()
                self.refresh_contacts()
                self.open_chat_by_id("user", str(friend_id).strip().upper())
                return True
            QtWidgets.QMessageBox.warning(self.win, "Confirm Failed", str(r.json().get("detail", r.text)))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))
        return False

    def _reject_friend_request(self, friend_id: str) -> bool:
        try:
            r = requests.post(
                f"{self.server_url}/api/friends/reject",
                json={"user_id": self.user_id, "friend_id": str(friend_id).strip().upper()},
                timeout=4,
            )
            if r.status_code == 200:
                self.refresh_friend_requests()
                self.refresh_contacts()
                return True
            QtWidgets.QMessageBox.warning(self.win, "Decline Failed", str(r.json().get("detail", r.text)))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))
        return False

    def open_notifications_dialog(self):
        self.refresh_friend_requests()
        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle("🔔 Notifications & Friend Requests")
        dlg.resize(420, 440)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.setSpacing(8)

        hdr = QtWidgets.QLabel(f"<b>Friend Requests ({len(self._pending_requests)})</b>")
        lay.addWidget(hdr)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        inner = QtWidgets.QWidget()
        inner_lay = QtWidgets.QVBoxLayout(inner)
        inner_lay.setContentsMargins(2, 2, 2, 2)
        inner_lay.setSpacing(6)

        def _populate():
            while inner_lay.count():
                it = inner_lay.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            hdr.setText(f"<b>Friend Requests ({len(self._pending_requests)})</b>")
            if not self._pending_requests:
                lbl_empty = QtWidgets.QLabel("No pending friend requests.")
                lbl_empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                lbl_empty.setStyleSheet("color: #64748b; padding: 30px;")
                inner_lay.addWidget(lbl_empty)
                inner_lay.addStretch(1)
                return
            for req in list(self._pending_requests):
                uid = req["user_id"]
                uname = req.get("username", uid)
                av_local = self._download_to_cache(req.get("avatar_url", "")) if req.get("avatar_url") else ""

                card = QtWidgets.QFrame()
                card.setStyleSheet(
                    "QFrame { background-color: rgba(0, 141, 206, 0.10); border: 1px solid rgba(0, 141, 206, 0.28); border-radius: 10px; }"
                )
                row = QtWidgets.QHBoxLayout(card)
                row.setContentsMargins(10, 8, 10, 8)
                row.setSpacing(10)

                av_lbl = QtWidgets.QLabel()
                av_lbl.setFixedSize(40, 40)
                av_lbl.setStyleSheet("background: transparent; border: none;")
                av_lbl.setPixmap(
                    _make_status_avatar_pixmap(av_local, uname, size=40, show_dot=True, online=bool(req.get("online")))
                )
                row.addWidget(av_lbl)

                info_col = QtWidgets.QVBoxLayout()
                info_col.setSpacing(2)
                lbl_n = QtWidgets.QLabel(f"<b>{html_lib.escape(uname)}</b>")
                lbl_n.setStyleSheet("border: none;")
                lbl_i = QtWidgets.QLabel(f"ID: {uid}  •  {req.get('created_at', '')}")
                lbl_i.setStyleSheet("color: #64748b; font-size: 8pt; border: none;")
                info_col.addWidget(lbl_n)
                info_col.addWidget(lbl_i)
                row.addLayout(info_col, 1)

                btn_ok = QtWidgets.QPushButton("Confirm")
                btn_ok.setStyleSheet("background-color: #16a34a; color: #fff; padding: 5px 10px; min-width: 64px;")
                btn_no = QtWidgets.QPushButton("Decline")
                btn_no.setStyleSheet("background-color: #dc2626; color: #fff; padding: 5px 10px; min-width: 64px;")

                def _do_ok(_checked=False, target_uid=uid):
                    if self._confirm_friend_request(target_uid):
                        _populate()

                def _do_no(_checked=False, target_uid=uid):
                    if self._reject_friend_request(target_uid):
                        _populate()

                btn_ok.clicked.connect(_do_ok)
                btn_no.clicked.connect(_do_no)
                row.addWidget(btn_ok)
                row.addWidget(btn_no)
                inner_lay.addWidget(card)
            inner_lay.addStretch(1)

        _populate()
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)

        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        lay.addWidget(btn_close, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    # --------------------------------------------------------------------------
    # ADD FRIEND / CREATE GROUP / GROUP & FRIEND MANAGEMENT / EDIT PROFILE
    # --------------------------------------------------------------------------
    def _send_add_friend_request(self, fid_or_phone: str):
        try:
            r = requests.post(
                f"{self.server_url}/api/friends/add",
                json={"user_id": self.user_id, "friend_id": fid_or_phone.strip()},
                timeout=4,
            )
            if r.status_code == 200:
                info = r.json()
                st = info.get("status", "pending")
                fname = info.get("username") or info.get("friend_id")
                fid = info.get("friend_id", "")
                self.refresh_contacts()
                self.refresh_friend_requests()
                if st == "pending":
                    QtWidgets.QMessageBox.information(
                        self.win,
                        "Request Sent",
                        f"✅ Friend request sent to {fname} ({fid})!\nWaiting for confirmation.",
                    )
                elif st == "accepted":
                    self.open_chat_by_id("user", fid, fname)
                    QtWidgets.QMessageBox.information(
                        self.win, "Friend Confirmed", f"✅ You are now friends with {fname} ({fid})!"
                    )
                else:
                    self.open_chat_by_id("user", fid, fname)
            else:
                detail = r.json().get("detail", r.text)
                QtWidgets.QMessageBox.warning(self.win, "Add Friend Failed", str(detail))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    def add_friend_dialog(self):
        fid, ok = QtWidgets.QInputDialog.getText(
            self.win,
            "Add Friend",
            "Enter Friend User ID or Phone Number (e.g. 421421 or 012345678):",
        )
        if not ok or not fid.strip():
            return
        self._send_add_friend_request(fid.strip())

    def create_group_dialog(self):
        users = []
        try:
            r = requests.get(f"{self.server_url}/api/admin/users", timeout=4)
            if r.status_code == 200:
                users = [
                    u for u in r.json().get("users", [])
                    if u["user_id"] != self.user_id and u["status"] == "active"
                ]
        except Exception:
            pass

        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle("New Group")
        dlg.resize(390, 460)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.setSpacing(8)

        # Group Photo + Group Name row (matches web_chat 2-step style)
        top_row = QtWidgets.QHBoxLayout()
        top_row.setSpacing(10)
        chosen_photo = {"path": ""}

        btn_photo = QtWidgets.QPushButton("📷")
        btn_photo.setFixedSize(56, 56)
        btn_photo.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_photo.setToolTip("Upload Group Photo (Optional)")
        btn_photo.setStyleSheet(
            "QPushButton { background-color: #008dce; color: #ffffff; border-radius: 28px; font-size: 20px; min-width: 0; padding: 0; }"
            "QPushButton:hover { background-color: #0284c7; }"
        )

        def _pick_group_photo():
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                dlg, "Select Group Photo", "", "Images (*.png *.jpg *.jpeg *.webp)"
            )
            if p:
                chosen_photo["path"] = p
                pix = _make_circular_avatar_pixmap(p, "G", size=54)
                btn_photo.setText("")
                btn_photo.setIcon(QtGui.QIcon(pix))
                btn_photo.setIconSize(QtCore.QSize(54, 54))

        btn_photo.clicked.connect(_pick_group_photo)
        top_row.addWidget(btn_photo)

        name_col = QtWidgets.QVBoxLayout()
        name_col.addWidget(QtWidgets.QLabel("<b>Group Name</b>"))
        in_name = QtWidgets.QLineEdit()
        in_name.setPlaceholderText("Enter group name...")
        name_col.addWidget(in_name)
        top_row.addLayout(name_col, 1)
        lay.addLayout(top_row)

        lay.addWidget(QtWidgets.QLabel("<b>Add Members</b>"))
        in_filter = QtWidgets.QLineEdit()
        in_filter.setPlaceholderText("🔍 Search members by Name or ID...")
        lay.addWidget(in_filter)

        lst = QtWidgets.QListWidget()
        for u in users:
            it = QtWidgets.QListWidgetItem(f"{u['username']} ({u['user_id']})")
            it.setData(QtCore.Qt.ItemDataRole.UserRole, u["user_id"])
            it.setFlags(it.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.CheckState.Unchecked)
            lst.addItem(it)
        lay.addWidget(lst, 1)

        def _filter_list(txt):
            q = (txt or "").strip().lower()
            for i in range(lst.count()):
                it = lst.item(i)
                it.setHidden(bool(q and q not in it.text().lower()))

        in_filter.textChanged.connect(_filter_list)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        btns.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("Create Group")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return

        gname = in_name.text().strip()
        if not gname:
            QtWidgets.QMessageBox.warning(self.win, "New Group", "Please enter a group name.")
            return
        members = [self.user_id]
        for i in range(lst.count()):
            it = lst.item(i)
            if it.checkState() == QtCore.Qt.CheckState.Checked:
                members.append(it.data(QtCore.Qt.ItemDataRole.UserRole))

        avatar_url = ""
        if chosen_photo["path"]:
            try:
                with open(chosen_photo["path"], "rb") as f:
                    ur = requests.post(
                        f"{self.server_url}/api/upload",
                        files={"file": (os.path.basename(chosen_photo["path"]), f)},
                        timeout=15,
                    )
                if ur.status_code == 200:
                    avatar_url = ur.json().get("file_url", "")
            except Exception:
                pass

        try:
            r = requests.post(
                f"{self.server_url}/api/groups/create",
                json={
                    "name": gname,
                    "created_by": self.user_id,
                    "members": members,
                    "avatar_url": avatar_url,
                },
                timeout=4,
            )
            if r.status_code == 200:
                info = r.json()
                self.refresh_contacts()
                self.open_chat_by_id("group", info["group_id"], info["name"])
            else:
                QtWidgets.QMessageBox.warning(self.win, "Error", r.text)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    # --------------------------------------------------------------------------
    # GROUP INFO & MANAGEMENT / FRIEND PROFILE DIALOGS (WEB_CHAT PARITY)
    # --------------------------------------------------------------------------
    def open_active_info_dialog(self):
        if not self.active_target:
            return
        if self.active_target.get("type") == "group":
            self._open_group_info_dialog(self.active_target["id"])
        else:
            self._open_friend_profile_dialog(self.active_target)

    def _open_friend_profile_dialog(self, target: dict):
        uid = str(target.get("id", "")).upper()
        uname = target.get("name") or uid
        av_local = self._download_to_cache(target.get("avatar_url", "")) if target.get("avatar_url") else ""

        phone_str = ""
        try:
            r = requests.get(f"{self.server_url}/api/users/search", params={"q": uid, "user_id": self.user_id}, timeout=3)
            if r.status_code == 200:
                for u in r.json().get("users", []):
                    if str(u.get("user_id", "")).upper() == uid:
                        phone_str = u.get("phone", "") or ""
                        break
        except Exception:
            pass

        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle(f"Contact Profile — {uname}")
        dlg.resize(360, 410)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.setSpacing(10)

        av_lbl = QtWidgets.QLabel()
        av_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        av_lbl.setPixmap(
            _make_status_avatar_pixmap(av_local, uname, size=80, show_dot=True, online=bool(target.get("online")))
        )
        lay.addWidget(av_lbl)

        lbl_title = QtWidgets.QLabel(f"<center><b style='font-size:13pt'>{html_lib.escape(uname)}</b></center>")
        lay.addWidget(lbl_title)
        lbl_sub = QtWidgets.QLabel(
            f"<center>ID: <b>{html_lib.escape(uid)}</b>"
            + (f" &nbsp;|&nbsp; 📱 {html_lib.escape(phone_str)}" if phone_str else "")
            + f"<br>{'🟢 Online' if target.get('online') else '⚪ Offline'}</center>"
        )
        lbl_sub.setStyleSheet("color: #64748b;")
        lay.addWidget(lbl_sub)

        # Action row: Call | Video | Mute | Pin
        act_row = QtWidgets.QHBoxLayout()
        btn_call = QtWidgets.QPushButton("📞 Call")
        btn_vid = QtWidgets.QPushButton("📹 Video")
        is_muted = bool(target.get("muted", False))
        btn_mute = QtWidgets.QPushButton("🔊 Unmute" if is_muted else "🔇 Mute")
        is_pinned = bool(target.get("pinned", False))
        btn_pin = QtWidgets.QPushButton("📌 Unpin" if is_pinned else "📌 Pin")
        for b in (btn_call, btn_vid, btn_mute, btn_pin):
            b.setStyleSheet("padding: 6px 8px; min-width: 60px;")
        btn_call.clicked.connect(lambda: (dlg.accept(), self.start_call("voice")))
        btn_vid.clicked.connect(lambda: (dlg.accept(), self.start_call("video")))
        btn_mute.clicked.connect(lambda: (self._update_chat_pref("user", uid, muted=not is_muted), dlg.accept()))
        btn_pin.clicked.connect(lambda: (self._update_chat_pref("user", uid, pinned=not is_pinned), dlg.accept()))
        act_row.addWidget(btn_call)
        act_row.addWidget(btn_vid)
        act_row.addWidget(btn_mute)
        act_row.addWidget(btn_pin)
        lay.addLayout(act_row)

        # Edit Local Contact Alias
        btn_alias = QtWidgets.QPushButton("✏️ Edit Contact Name (Local Alias)")
        def _edit_alias():
            prefs = load_ui_prefs()
            aliases = dict(prefs.get("contact_aliases", {}))
            cur_alias = aliases.get(uid, target.get("name", ""))
            new_a, ok = QtWidgets.QInputDialog.getText(
                dlg, "Edit Contact Name", f"Local display name for {uid} (leave blank to reset):", text=cur_alias
            )
            if ok:
                if new_a.strip():
                    aliases[uid] = new_a.strip()
                else:
                    aliases.pop(uid, None)
                save_ui_prefs(contact_aliases=aliases)
                self.refresh_contacts()
                dlg.accept()
        btn_alias.clicked.connect(_edit_alias)
        lay.addWidget(btn_alias)

        btn_share = QtWidgets.QPushButton("📋 Copy Contact ID")
        btn_share.clicked.connect(lambda: (QtWidgets.QApplication.clipboard().setText(uid), QtWidgets.QMessageBox.information(dlg, "Copied", f"Copied ID: {uid}")))
        lay.addWidget(btn_share)

        btn_clear = QtWidgets.QPushButton("🧹 Clear Chat History")
        btn_clear.setStyleSheet("background-color: #475569; color: #fff;")
        btn_clear.clicked.connect(lambda: (dlg.accept(), self._clear_all_chat_history()))
        lay.addWidget(btn_clear)

        btn_del = QtWidgets.QPushButton("🗑️ Delete Contact Chat")
        btn_del.setStyleSheet("background-color: #dc2626; color: #fff;")
        def _del_chat():
            ans = QtWidgets.QMessageBox.question(dlg, "Delete Chat", f"Delete chat with '{uname}' from your list?")
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                try:
                    requests.post(
                        f"{self.server_url}/api/chat/delete",
                        json={"user_id": self.user_id, "target_type": "user", "target_id": uid},
                        timeout=4,
                    )
                    self.active_target = None
                    self.current_messages = []
                    self._clear_chat_widgets()
                    self._update_active_header()
                    self.refresh_contacts()
                    dlg.accept()
                except Exception as e:
                    QtWidgets.QMessageBox.warning(dlg, "Error", str(e))
        btn_del.clicked.connect(_del_chat)
        lay.addWidget(btn_del)

        lay.addStretch(1)
        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        lay.addWidget(btn_close, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def _open_group_info_dialog(self, group_id: str):
        gid = str(group_id).strip().upper()
        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle("Group Info")
        dlg.resize(430, 560)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.setSpacing(8)

        # Header area (avatar + name + description + member count)
        av_lbl = QtWidgets.QLabel()
        av_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(av_lbl)

        lbl_gname = QtWidgets.QLabel()
        lbl_gname.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lbl_gname)

        lbl_gdesc = QtWidgets.QLabel()
        lbl_gdesc.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_gdesc.setWordWrap(True)
        lbl_gdesc.setStyleSheet("color: #64748b; font-size: 9pt;")
        lay.addWidget(lbl_gdesc)

        # Action buttons row
        act_row = QtWidgets.QHBoxLayout()
        btn_mute = QtWidgets.QPushButton("🔇 Mute")
        btn_manage = QtWidgets.QPushButton("⚙️ Manage")
        btn_add_mem = QtWidgets.QPushButton("➕ Add Member")
        btn_leave = QtWidgets.QPushButton("🚪 Leave")
        btn_leave.setStyleSheet("background-color: #dc2626; color: #fff;")
        act_row.addWidget(btn_mute)
        act_row.addWidget(btn_manage)
        act_row.addWidget(btn_add_mem)
        act_row.addWidget(btn_leave)
        lay.addLayout(act_row)

        lbl_mhdr = QtWidgets.QLabel("<b>MEMBERS</b>")
        lay.addWidget(lbl_mhdr)

        lst_members = QtWidgets.QListWidget()
        lst_members.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        lay.addWidget(lst_members, 1)

        state = {"info": {}, "members": [], "is_admin": False, "is_owner": False}

        def _reload():
            try:
                ri = requests.get(f"{self.server_url}/api/groups/{gid}/info", params={"user_id": self.user_id}, timeout=4)
                rm = requests.get(f"{self.server_url}/api/groups/{gid}/members", timeout=4)
                if ri.status_code != 200 or rm.status_code != 200:
                    return
                ginfo = ri.json().get("group", {})
                mems = rm.json().get("members", [])
            except Exception:
                return

            state["info"] = ginfo
            state["members"] = mems
            is_owner = bool(ginfo.get("my_is_owner")) or (self.user_id == "ADMIN")
            is_admin = bool(ginfo.get("my_is_admin")) or is_owner
            state["is_owner"] = is_owner
            state["is_admin"] = is_admin

            perms = {}
            if ginfo.get("permissions_json"):
                try:
                    perms = json.loads(ginfo["permissions_json"])
                except Exception:
                    perms = {}

            dlg.setWindowTitle(f"Group Info — {ginfo.get('name', gid)}")
            av_local = self._download_to_cache(ginfo.get("avatar_url", "")) if ginfo.get("avatar_url") else ""
            av_lbl.setPixmap(
                _make_status_avatar_pixmap(av_local, ginfo.get("name", gid), size=74, is_group=True, show_dot=False)
            )
            lbl_gname.setText(f"<b style='font-size:13pt'>{html_lib.escape(ginfo.get('name', gid))}</b>")
            desc_parts = [f"{len(mems)} members", ginfo.get("group_type", "Private")]
            if ginfo.get("description"):
                desc_parts.append(ginfo["description"])
            lbl_gdesc.setText(" • ".join(desc_parts))
            lbl_mhdr.setText(f"<b>MEMBERS ({len(mems)})</b>  <span style='color:#64748b;font-size:8pt;'>(Right-click member for options)</span>")

            is_muted = self._is_chat_muted("group", gid)
            btn_mute.setText("🔊 Unmute" if is_muted else "🔇 Mute")
            btn_manage.setVisible(is_admin)
            btn_add_mem.setVisible(is_admin or (perms.get("add_members") is not False))
            btn_leave.setVisible(not bool(ginfo.get("created_by") == self.user_id))

            lst_members.clear()
            for m in mems:
                muid = m["user_id"]
                muname = m.get("username", muid)
                dot = "🟢" if m.get("is_online") else "⚪"
                tags = []
                if m.get("is_owner"):
                    tags.append("[owner]")
                elif m.get("is_admin"):
                    tags.append("[admin]")
                if m.get("is_restricted"):
                    tags.append("[restricted]")
                tag_str = ("  " + " ".join(tags)) if tags else ""
                it = QtWidgets.QListWidgetItem(f"{dot}  {muname} ({muid}){tag_str}")
                it.setData(QtCore.Qt.ItemDataRole.UserRole, m)
                lst_members.addItem(it)

        def _toggle_mute():
            cur = self._is_chat_muted("group", gid)
            self._update_chat_pref("group", gid, muted=not cur)
            _reload()

        def _do_manage():
            deleted = self._open_edit_group_dialog(gid, state["info"], state["members"])
            if deleted:
                dlg.accept()
            else:
                self.refresh_contacts()
                _reload()

        def _do_add_members():
            self._open_add_group_members_dialog(gid, state["members"], is_admin=state["is_admin"])
            self.refresh_contacts()
            _reload()

        def _do_leave():
            ans = QtWidgets.QMessageBox.question(
                dlg, "Leave Group", f"Are you sure you want to leave '{state['info'].get('name', gid)}'?"
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            try:
                r = requests.post(
                    f"{self.server_url}/api/groups/leave",
                    json={"group_id": gid, "user_id": self.user_id},
                    timeout=4,
                )
                if r.status_code == 200:
                    self.active_target = None
                    self.current_messages = []
                    self._clear_chat_widgets()
                    self._update_active_header()
                    self.refresh_contacts()
                    dlg.accept()
                else:
                    QtWidgets.QMessageBox.warning(dlg, "Leave Failed", str(r.json().get("detail", r.text)))
            except Exception as e:
                QtWidgets.QMessageBox.warning(dlg, "Error", str(e))

        def _member_context_menu(pos):
            it = lst_members.itemAt(pos)
            if not it:
                return
            m = it.data(QtCore.Qt.ItemDataRole.UserRole)
            if not m:
                return
            tuid = m["user_id"]
            tname = m.get("username", tuid)
            menu = QtWidgets.QMenu(dlg)
            menu.setStyleSheet("""
                QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #008dce; padding: 5px; font: 700 9pt "Segoe UI"; }
                QMenu::item { padding: 6px 16px; border-radius: 4px; }
                QMenu::item:selected { background-color: #008dce; color: #ffffff; }
            """)
            act_view = menu.addAction(f"👤 Chat / View Profile ({tname})")
            act_adm = act_res = act_rem = None
            if state["is_admin"] and (not m.get("is_owner")) and (tuid != self.user_id):
                menu.addSeparator()
                act_adm = menu.addAction("🛡️ Dismiss Admin" if m.get("is_admin") else "🛡️ Promote to Admin")
                act_res = menu.addAction("✅ Unrestrict User" if m.get("is_restricted") else "🚫 Restrict User")
                act_rem = menu.addAction("🗑️ Remove from Group")

            chosen = menu.exec(lst_members.viewport().mapToGlobal(pos))
            if chosen is None:
                return
            if chosen == act_view:
                dlg.accept()
                if tuid != self.user_id:
                    self.open_chat_by_id("user", tuid, tname)
            elif act_adm is not None and chosen == act_adm:
                try:
                    r = requests.post(
                        f"{self.server_url}/api/groups/set_admin",
                        json={"group_id": gid, "target_user_id": tuid, "is_admin": not bool(m.get("is_admin")), "user_id": self.user_id},
                        timeout=4,
                    )
                    if r.status_code != 200:
                        QtWidgets.QMessageBox.warning(dlg, "Error", str(r.json().get("detail", r.text)))
                    _reload()
                except Exception as e:
                    QtWidgets.QMessageBox.warning(dlg, "Error", str(e))
            elif act_res is not None and chosen == act_res:
                try:
                    r = requests.post(
                        f"{self.server_url}/api/groups/restrict_member",
                        json={"group_id": gid, "target_user_id": tuid, "restricted": not bool(m.get("is_restricted")), "user_id": self.user_id},
                        timeout=4,
                    )
                    if r.status_code != 200:
                        QtWidgets.QMessageBox.warning(dlg, "Error", str(r.json().get("detail", r.text)))
                    _reload()
                except Exception as e:
                    QtWidgets.QMessageBox.warning(dlg, "Error", str(e))
            elif act_rem is not None and chosen == act_rem:
                ans = QtWidgets.QMessageBox.question(dlg, "Remove Member", f"Remove '{tname}' ({tuid}) from this group?")
                if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                    try:
                        r = requests.post(
                            f"{self.server_url}/api/groups/remove_member",
                            json={"group_id": gid, "target_user_id": tuid, "user_id": self.user_id},
                            timeout=4,
                        )
                        if r.status_code != 200:
                            QtWidgets.QMessageBox.warning(dlg, "Error", str(r.json().get("detail", r.text)))
                        self.refresh_contacts()
                        _reload()
                    except Exception as e:
                        QtWidgets.QMessageBox.warning(dlg, "Error", str(e))

        btn_mute.clicked.connect(_toggle_mute)
        btn_manage.clicked.connect(_do_manage)
        btn_add_mem.clicked.connect(_do_add_members)
        btn_leave.clicked.connect(_do_leave)
        lst_members.customContextMenuRequested.connect(_member_context_menu)

        _reload()

        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        lay.addWidget(btn_close, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def _open_add_group_members_dialog(self, group_id: str, current_members: list, is_admin: bool = True):
        gid = str(group_id).strip().upper()
        cur_ids = {str(m.get("user_id", "")).upper() for m in (current_members or [])}
        all_users = []
        try:
            r = requests.get(f"{self.server_url}/api/admin/users", timeout=4)
            if r.status_code == 200:
                all_users = [u for u in r.json().get("users", []) if u.get("status") == "active"]
        except Exception:
            pass

        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle("Manage Group Members" if is_admin else "Add Group Members")
        dlg.resize(380, 440)
        lay = QtWidgets.QVBoxLayout(dlg)

        in_q = QtWidgets.QLineEdit()
        in_q.setPlaceholderText("🔍 Search users by Name or ID...")
        lay.addWidget(in_q)

        lst = QtWidgets.QListWidget()
        for u in all_users:
            uid = str(u["user_id"]).upper()
            in_grp = uid in cur_ids
            it = QtWidgets.QListWidgetItem(f"{u['username']} ({uid})" + ("  ✓ In group" if in_grp else ""))
            it.setData(QtCore.Qt.ItemDataRole.UserRole, uid)
            it.setFlags(it.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.CheckState.Checked if in_grp else QtCore.Qt.CheckState.Unchecked)
            if in_grp and not is_admin:
                # Non-admin members can only add new members, not uncheck existing members
                it.setFlags(it.flags() & ~QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            lst.addItem(it)
        lay.addWidget(lst, 1)

        def _flt(txt):
            q = (txt or "").strip().lower()
            for i in range(lst.count()):
                it = lst.item(i)
                it.setHidden(bool(q and q not in it.text().lower()))
        in_q.textChanged.connect(_flt)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return

        selected = []
        for i in range(lst.count()):
            it = lst.item(i)
            if it.checkState() == QtCore.Qt.CheckState.Checked:
                selected.append(it.data(QtCore.Qt.ItemDataRole.UserRole))

        try:
            r = requests.post(
                f"{self.server_url}/api/groups/add_member",
                json={"group_id": gid, "members": selected, "sync": bool(is_admin), "user_id": self.user_id},
                timeout=4,
            )
            if r.status_code != 200:
                QtWidgets.QMessageBox.warning(self.win, "Error", str(r.json().get("detail", r.text)))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))

    def _open_edit_group_dialog(self, group_id: str, ginfo: dict, members: list) -> bool:
        """Full Telegram-style Manage Group dialog (General, Permissions, Invite Links, Administrators, Delete)."""
        gid = str(group_id).strip().upper()
        deleted_flag = {"deleted": False}

        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle(f"Manage Group — {ginfo.get('name', gid)}")
        dlg.resize(480, 560)
        lay = QtWidgets.QVBoxLayout(dlg)

        tabs = QtWidgets.QTabWidget()
        lay.addWidget(tabs, 1)

        # ---- TAB 1: GENERAL ----
        tab_gen = QtWidgets.QWidget()
        glay = QtWidgets.QVBoxLayout(tab_gen)
        glay.setSpacing(8)

        chosen_photo = {"path": "", "url": ginfo.get("avatar_url", "")}
        p_row = QtWidgets.QHBoxLayout()
        btn_gphoto = QtWidgets.QPushButton("📷 Change Group Photo")
        def _pick_gp():
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                dlg, "Select Group Photo", "", "Images (*.png *.jpg *.jpeg *.webp)"
            )
            if p:
                chosen_photo["path"] = p
                btn_gphoto.setText(f"✅ {os.path.basename(p)}")
        btn_gphoto.clicked.connect(_pick_gp)
        p_row.addWidget(btn_gphoto)
        glay.addLayout(p_row)

        form = QtWidgets.QFormLayout()
        in_gname = QtWidgets.QLineEdit(ginfo.get("name", ""))
        in_gdesc = QtWidgets.QLineEdit(ginfo.get("description", ""))
        in_gdesc.setPlaceholderText("Optional group description...")
        cmb_type = QtWidgets.QComboBox()
        cmb_type.addItems(["Private", "Public"])
        cmb_type.setCurrentText(ginfo.get("group_type", "Private"))

        cmb_hist = QtWidgets.QComboBox()
        cmb_hist.addItems(["Hidden", "Visible"])
        cmb_hist.setCurrentIndex(1 if ginfo.get("history_visible") else 0)

        cmb_react = QtWidgets.QComboBox()
        cmb_react.addItems(["All", "Off"])
        cmb_react.setCurrentText(ginfo.get("reactions", "All"))

        in_welcome = QtWidgets.QLineEdit(ginfo.get("welcome_msg", ""))
        in_welcome.setPlaceholderText("Optional welcome message for new members...")

        form.addRow("Group Name:", in_gname)
        form.addRow("Description:", in_gdesc)
        form.addRow("Group Type:", cmb_type)
        form.addRow("Chat History:", cmb_hist)
        form.addRow("Reactions:", cmb_react)
        form.addRow("Welcome Msg:", in_welcome)
        glay.addLayout(form)
        glay.addStretch(1)

        if bool(ginfo.get("my_is_owner")) or self.user_id == "ADMIN":
            btn_del_grp = QtWidgets.QPushButton("🗑️ Delete Group Permanently")
            btn_del_grp.setStyleSheet("background-color: #dc2626; color: #fff; padding: 8px;")
            def _do_del_grp():
                ans = QtWidgets.QMessageBox.question(
                    dlg,
                    "Delete Group",
                    f"Permanently delete group '{ginfo.get('name', gid)}' and ALL its messages?",
                )
                if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                    return
                try:
                    r = requests.post(
                        f"{self.server_url}/api/groups/delete",
                        json={"group_id": gid, "user_id": self.user_id},
                        timeout=5,
                    )
                    if r.status_code == 200:
                        deleted_flag["deleted"] = True
                        self.active_target = None
                        self.current_messages = []
                        self._clear_chat_widgets()
                        self._update_active_header()
                        self.refresh_contacts()
                        dlg.accept()
                    else:
                        QtWidgets.QMessageBox.warning(dlg, "Delete Failed", str(r.json().get("detail", r.text)))
                except Exception as e:
                    QtWidgets.QMessageBox.warning(dlg, "Error", str(e))
            btn_del_grp.clicked.connect(_do_del_grp)
            glay.addWidget(btn_del_grp)

        tabs.addTab(tab_gen, "General")

        # ---- TAB 2: PERMISSIONS (15 toggles + Slow Mode) ----
        tab_perm = QtWidgets.QWidget()
        play = QtWidgets.QVBoxLayout(tab_perm)
        cur_perms = {}
        if ginfo.get("permissions_json"):
            try:
                cur_perms = json.loads(ginfo["permissions_json"])
            except Exception:
                cur_perms = {}

        perm_specs = [
            ("send_text", "Send text messages"),
            ("send_photos", "Send photos"),
            ("send_videos", "Send videos"),
            ("send_stickers", "Send stickers & GIFs"),
            ("send_music", "Send music"),
            ("send_files", "Send files"),
            ("send_voice", "Send voice messages"),
            ("send_video_msg", "Send video messages"),
            ("embed_links", "Embed links"),
            ("send_polls", "Send polls"),
            ("add_members", "Add members"),
            ("pin_messages", "Pin messages"),
            ("manage_topics", "Manage topics"),
            ("change_info", "Change group info"),
            ("create_polls", "Create polls"),
        ]
        perm_scroll = QtWidgets.QScrollArea()
        perm_scroll.setWidgetResizable(True)
        perm_w = QtWidgets.QWidget()
        perm_vl = QtWidgets.QVBoxLayout(perm_w)
        perm_cbs = {}
        for key, label in perm_specs:
            cb = QtWidgets.QCheckBox(label)
            cb.setChecked(cur_perms.get(key, True) is not False)
            perm_cbs[key] = cb
            perm_vl.addWidget(cb)
        perm_vl.addStretch(1)
        perm_scroll.setWidget(perm_w)
        play.addWidget(perm_scroll, 1)

        sm_row = QtWidgets.QHBoxLayout()
        sm_row.addWidget(QtWidgets.QLabel("<b>Slow Mode:</b>"))
        cmb_slow = QtWidgets.QComboBox()
        slow_opts = [("Off", 0), ("10s", 10), ("30s", 30), ("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600)]
        cur_sm = int(cur_perms.get("slow_mode", 0) or 0)
        for lbl_s, sec_v in slow_opts:
            cmb_slow.addItem(lbl_s, sec_v)
        for idx_s, (_, sec_v) in enumerate(slow_opts):
            if sec_v == cur_sm:
                cmb_slow.setCurrentIndex(idx_s)
                break
        sm_row.addWidget(cmb_slow, 1)
        play.addLayout(sm_row)
        tabs.addTab(tab_perm, "Permissions")

        # ---- TAB 3: INVITE LINKS ----
        tab_inv = QtWidgets.QWidget()
        ilay = QtWidgets.QVBoxLayout(tab_inv)
        lst_inv = QtWidgets.QListWidget()
        ilay.addWidget(QtWidgets.QLabel("Active Invite Links (Double-click to Copy):"))
        ilay.addWidget(lst_inv, 1)

        def _load_invites():
            lst_inv.clear()
            try:
                r = requests.get(f"{self.server_url}/api/groups/{gid}/invites", timeout=4)
                if r.status_code == 200:
                    for lk in r.json().get("links", []):
                        code = lk["code"]
                        full_u = f"{self.server_url}/?join={code}"
                        tag = "⭐ Primary" if lk.get("is_primary") else "🔗 Extra"
                        it = QtWidgets.QListWidgetItem(f"{tag}:  {full_u}")
                        it.setData(QtCore.Qt.ItemDataRole.UserRole, full_u)
                        lst_inv.addItem(it)
            except Exception:
                pass

        def _copy_sel_inv():
            it = lst_inv.currentItem() or (lst_inv.item(0) if lst_inv.count() > 0 else None)
            if it:
                u = it.data(QtCore.Qt.ItemDataRole.UserRole)
                QtWidgets.QApplication.clipboard().setText(u)
                QtWidgets.QMessageBox.information(dlg, "Copied", f"Invite link copied:\n{u}")

        lst_inv.itemDoubleClicked.connect(lambda _it: _copy_sel_inv())

        inv_btns = QtWidgets.QHBoxLayout()
        btn_cp_inv = QtWidgets.QPushButton("📋 Copy Link")
        btn_new_inv = QtWidgets.QPushButton("➕ New Link")
        btn_rev_inv = QtWidgets.QPushButton("🔄 Reset Primary")
        btn_cp_inv.clicked.connect(_copy_sel_inv)
        btn_new_inv.clicked.connect(lambda: (
            requests.post(f"{self.server_url}/api/groups/{gid}/invites", json={"user_id": self.user_id, "revoke_primary": False}, timeout=4),
            _load_invites(),
        ))
        btn_rev_inv.clicked.connect(lambda: (
            requests.post(f"{self.server_url}/api/groups/{gid}/invites", json={"user_id": self.user_id, "revoke_primary": True}, timeout=4),
            _load_invites(),
        ))
        inv_btns.addWidget(btn_cp_inv)
        inv_btns.addWidget(btn_new_inv)
        inv_btns.addWidget(btn_rev_inv)
        ilay.addLayout(inv_btns)
        _load_invites()
        tabs.addTab(tab_inv, "Invite Links")

        # ---- TAB 4: ADMINISTRATORS ----
        tab_adm = QtWidgets.QWidget()
        alay = QtWidgets.QVBoxLayout(tab_adm)
        alay.addWidget(QtWidgets.QLabel("Group Administrators (Select & toggle role):"))
        lst_adm = QtWidgets.QListWidget()
        alay.addWidget(lst_adm, 1)

        def _load_admins():
            lst_adm.clear()
            try:
                r = requests.get(f"{self.server_url}/api/groups/{gid}/members", timeout=4)
                if r.status_code == 200:
                    for m in r.json().get("members", []):
                        role_lbl = "👑 Owner" if m.get("is_owner") else ("🛡️ Admin" if m.get("is_admin") else "👤 Member")
                        it = QtWidgets.QListWidgetItem(f"{role_lbl}  —  {m['username']} ({m['user_id']})")
                        it.setData(QtCore.Qt.ItemDataRole.UserRole, m)
                        lst_adm.addItem(it)
            except Exception:
                pass

        btn_toggle_adm = QtWidgets.QPushButton("🛡️ Promote / Dismiss Selected Admin")
        def _do_toggle_adm():
            it = lst_adm.currentItem()
            if not it:
                return
            m = it.data(QtCore.Qt.ItemDataRole.UserRole)
            if not m or m.get("is_owner"):
                QtWidgets.QMessageBox.information(dlg, "Owner", "Cannot change the Group Owner's role.")
                return
            try:
                r = requests.post(
                    f"{self.server_url}/api/groups/set_admin",
                    json={"group_id": gid, "target_user_id": m["user_id"], "is_admin": not bool(m.get("is_admin")), "user_id": self.user_id},
                    timeout=4,
                )
                if r.status_code != 200:
                    QtWidgets.QMessageBox.warning(dlg, "Error", str(r.json().get("detail", r.text)))
                _load_admins()
            except Exception as e:
                QtWidgets.QMessageBox.warning(dlg, "Error", str(e))
        btn_toggle_adm.clicked.connect(_do_toggle_adm)
        alay.addWidget(btn_toggle_adm)
        _load_admins()
        tabs.addTab(tab_adm, "Admins")

        # Bottom Save / Cancel buttons
        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return deleted_flag["deleted"]
        if deleted_flag["deleted"]:
            return True

        # Upload new group photo if selected
        new_av_url = None
        if chosen_photo["path"]:
            try:
                with open(chosen_photo["path"], "rb") as f:
                    ur = requests.post(
                        f"{self.server_url}/api/upload",
                        files={"file": (os.path.basename(chosen_photo["path"]), f)},
                        timeout=15,
                    )
                if ur.status_code == 200:
                    new_av_url = ur.json().get("file_url", "")
            except Exception:
                pass

        new_perms = {k: cb.isChecked() for k, cb in perm_cbs.items()}
        new_perms["slow_mode"] = int(cmb_slow.currentData() or 0)

        payload = {
            "group_id": gid,
            "user_id": self.user_id,
            "name": in_gname.text().strip() or ginfo.get("name", gid),
            "description": in_gdesc.text().strip(),
            "group_type": cmb_type.currentText(),
            "history_visible": (cmb_hist.currentIndex() == 1),
            "reactions": cmb_react.currentText(),
            "welcome_msg": in_welcome.text().strip(),
            "permissions_json": json.dumps(new_perms),
        }
        if new_av_url is not None:
            payload["avatar_url"] = new_av_url

        try:
            r = requests.post(f"{self.server_url}/api/groups/update", json=payload, timeout=5)
            if r.status_code != 200:
                QtWidgets.QMessageBox.warning(self.win, "Save Failed", str(r.json().get("detail", r.text)))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))
        return False

    def edit_profile_dialog(self):
        prefs = load_ui_prefs()
        dlg = QtWidgets.QDialog(self.win)
        dlg.setWindowTitle("Settings, Profile, Theme, Ringtone & Security")
        dlg.resize(430, 550)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.setSpacing(8)

        lay.addWidget(QtWidgets.QLabel(f"<b>Your ID:</b> {self.user_id}"))

        pf_form = QtWidgets.QFormLayout()
        in_name = QtWidgets.QLineEdit(self.username)
        in_name.setPlaceholderText("Username")
        in_phone = QtWidgets.QLineEdit(getattr(self, "phone", ""))
        in_phone.setPlaceholderText("Phone Number (e.g. 012345678)")
        pf_form.addRow("Name:", in_name)
        pf_form.addRow("Phone:", in_phone)
        lay.addLayout(pf_form)

        btn_avatar = QtWidgets.QPushButton("📷 Choose New Avatar Photo")
        chosen_avatar = {"path": ""}

        def _pick():
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                dlg, "Select Avatar", "", "Images (*.png *.jpg *.jpeg *.webp)"
            )
            if p:
                chosen_avatar["path"] = p
                btn_avatar.setText(f"✅ {os.path.basename(p)}")

        btn_avatar.clicked.connect(_pick)
        lay.addWidget(btn_avatar)

        # Chat Background Color, Wallpaper & Night Mode section
        theme_box = QtWidgets.QGroupBox("🎨 Appearance & Chat Background")
        theme_lay = QtWidgets.QVBoxLayout(theme_box)
        state_theme = {
            "color": prefs.get("chat_bg_color", "#f8fafc"),
            "wallpaper": prefs.get("chat_wallpaper", ""),
            "ringtone": prefs.get("ringtone_path", ""),
            "msg_sound": prefs.get("msg_sound_path", ""),
        }

        cb_night = QtWidgets.QCheckBox("🌙 Enable Night Mode")
        cb_night.setChecked(bool(self._night_mode))
        theme_lay.addWidget(cb_night)

        t_row1 = QtWidgets.QHBoxLayout()
        btn_color = QtWidgets.QPushButton(f"🎨 Pick Color ({state_theme['color']})")
        btn_wall = QtWidgets.QPushButton(
            f"🖼️ Wallpaper: {os.path.basename(state_theme['wallpaper'])[:14]}"
            if state_theme["wallpaper"]
            else "🖼️ Choose Wallpaper"
        )
        btn_reset_bg = QtWidgets.QPushButton("🔄 Reset")
        btn_reset_bg.setStyleSheet("background-color: #64748b; color: #fff;")

        def _pick_color():
            col = QtWidgets.QColorDialog.getColor(QtGui.QColor(state_theme["color"]), dlg, "Choose Chat Background Color")
            if col.isValid():
                state_theme["color"] = col.name()
                state_theme["wallpaper"] = ""
                btn_color.setText(f"🎨 Color ({col.name()})")
                btn_wall.setText("🖼️ Choose Wallpaper")

        def _pick_wall():
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                dlg, "Select Chat Wallpaper", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
            )
            if p:
                state_theme["wallpaper"] = p
                btn_wall.setText(f"✅ {os.path.basename(p)[:14]}")

        def _reset_bg():
            state_theme["color"] = "#f8fafc"
            state_theme["wallpaper"] = ""
            btn_color.setText("🎨 Pick Color (#f8fafc)")
            btn_wall.setText("🖼️ Choose Wallpaper")

        btn_color.clicked.connect(_pick_color)
        btn_wall.clicked.connect(_pick_wall)
        btn_reset_bg.clicked.connect(_reset_bg)
        t_row1.addWidget(btn_color)
        t_row1.addWidget(btn_wall)
        t_row1.addWidget(btn_reset_bg)
        theme_lay.addLayout(t_row1)
        lay.addWidget(theme_box)

        # Ring/ Folder Sounds: Message Sound (<= 0:00:02) & Call/Video Ringtone (>= 0:00:02)
        ring_cat = scan_ring_catalog()
        ring_box = QtWidgets.QGroupBox("🔔 Sounds & Ringtones (Ring Folder)")
        ring_vlay = QtWidgets.QVBoxLayout(ring_box)
        ring_vlay.setSpacing(6)

        lbl_ms = QtWidgets.QLabel("💬 Message Sound (≤ 0:00:02):")
        lbl_ms.setStyleSheet("font-size: 8.5pt; font-weight: bold;")
        ring_vlay.addWidget(lbl_ms)
        ms_row = QtWidgets.QHBoxLayout()
        cmb_msg = QtWidgets.QComboBox()
        cmb_msg.addItem("🔊 Default (message — 0:00:01)", "")
        for it in ring_cat["message_sounds"]:
            cmb_msg.addItem(f"💬 {it['name']} ({it['dur_label']})", it["path"])
        cur_ms = state_theme["msg_sound"]
        if cur_ms:
            idx_m = cmb_msg.findData(cur_ms)
            if idx_m < 0 and os.path.exists(cur_ms):
                cmb_msg.addItem(f"🎵 Custom: {os.path.basename(cur_ms)[:22]}", cur_ms)
                idx_m = cmb_msg.count() - 1
            if idx_m >= 0:
                cmb_msg.setCurrentIndex(idx_m)

        btn_test_ms = QtWidgets.QPushButton("▶")
        btn_test_ms.setFixedWidth(36)
        btn_test_ms.setToolTip("Test Message Sound")
        btn_test_ms.setStyleSheet("background-color: #16a34a; color: #fff; font-weight: bold;")
        btn_up_ms = QtWidgets.QPushButton("📂")
        btn_up_ms.setFixedWidth(36)
        btn_up_ms.setToolTip("Upload Custom Message Sound")
        btn_up_ms.setStyleSheet("background-color: #0284c7; color: #fff;")

        lbl_cr = QtWidgets.QLabel("📞 Call & Video Call Ringtone (≥ 0:00:02):")
        lbl_cr.setStyleSheet("font-size: 8.5pt; font-weight: bold;")
        cr_row = QtWidgets.QHBoxLayout()
        cmb_call = QtWidgets.QComboBox()
        cmb_call.addItem("🔔 Default (iPhone Reflection — 0:00:29)", "")
        for it in ring_cat["call_ringtones"]:
            cmb_call.addItem(f"🔔 {it['name']} ({it['dur_label']})", it["path"])
        cur_cr = state_theme["ringtone"]
        if cur_cr:
            idx_c = cmb_call.findData(cur_cr)
            if idx_c < 0 and os.path.exists(cur_cr):
                cmb_call.addItem(f"🎵 Custom: {os.path.basename(cur_cr)[:22]}", cur_cr)
                idx_c = cmb_call.count() - 1
            if idx_c >= 0:
                cmb_call.setCurrentIndex(idx_c)

        btn_test_ring = QtWidgets.QPushButton("▶")
        btn_test_ring.setFixedWidth(36)
        btn_test_ring.setToolTip("Test Call Ringtone")
        btn_test_ring.setStyleSheet("background-color: #16a34a; color: #fff; font-weight: bold;")
        btn_up_ring = QtWidgets.QPushButton("📂")
        btn_up_ring.setFixedWidth(36)
        btn_up_ring.setToolTip("Upload Custom Call Ringtone")
        btn_up_ring.setStyleSheet("background-color: #0284c7; color: #fff;")

        test_player = {"p": None}
        test_oneshot = OneShotSoundPlayer(parent=dlg)

        def _stop_test_ring():
            test_oneshot.stop()
            if test_player["p"] is not None:
                test_player["p"].stop()
                test_player["p"] = None
                btn_test_ring.setText("▶")

        def _on_msg_cmb_changed():
            state_theme["msg_sound"] = cmb_msg.currentData() or ""

        def _on_call_cmb_changed():
            _stop_test_ring()
            state_theme["ringtone"] = cmb_call.currentData() or ""

        def _test_ms():
            _stop_test_ring()
            p = state_theme["msg_sound"] or ring_cat.get("default_message_sound", "")
            if p and os.path.exists(p):
                test_oneshot.play(p, volume=max(0.25, load_media_volume() / 100.0))

        def _pick_ms():
            _stop_test_ring()
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                dlg, "Upload Message Sound", "", "Audio Files (*.m4r *.m4a *.mp3 *.wav *.ogg);;All Files (*)"
            )
            if p:
                dst = os.path.join(CACHE_DIR, "custom_msg_sound" + os.path.splitext(p)[1].lower())
                try:
                    shutil.copy2(p, dst)
                    state_theme["msg_sound"] = dst
                except Exception:
                    state_theme["msg_sound"] = p
                cmb_msg.addItem(f"🎵 Custom: {os.path.basename(p)[:22]}", state_theme["msg_sound"])
                cmb_msg.setCurrentIndex(cmb_msg.count() - 1)

        def _pick_ring():
            _stop_test_ring()
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                dlg, "Upload Call Ringtone", "", "Audio Files (*.m4r *.m4a *.mp3 *.wav *.ogg);;All Files (*)"
            )
            if p:
                dst = os.path.join(CACHE_DIR, "custom_ringtone" + os.path.splitext(p)[1].lower())
                try:
                    shutil.copy2(p, dst)
                    state_theme["ringtone"] = dst
                except Exception:
                    state_theme["ringtone"] = p
                cmb_call.addItem(f"🎵 Custom: {os.path.basename(p)[:22]}", state_theme["ringtone"])
                cmb_call.setCurrentIndex(cmb_call.count() - 1)

        def _toggle_test_ring():
            if test_player["p"] is not None:
                _stop_test_ring()
            else:
                test_oneshot.stop()
                rp = RingtonePlayer(
                    custom_path=state_theme["ringtone"] or ring_cat.get("default_call_ringtone", ""),
                    parent=dlg,
                )
                rp.start()
                test_player["p"] = rp
                btn_test_ring.setText("⏹")

        cmb_msg.currentIndexChanged.connect(_on_msg_cmb_changed)
        cmb_call.currentIndexChanged.connect(_on_call_cmb_changed)
        btn_test_ms.clicked.connect(_test_ms)
        btn_up_ms.clicked.connect(_pick_ms)
        btn_test_ring.clicked.connect(_toggle_test_ring)
        btn_up_ring.clicked.connect(_pick_ring)

        ms_row.addWidget(cmb_msg, 1)
        ms_row.addWidget(btn_test_ms)
        ms_row.addWidget(btn_up_ms)
        ring_vlay.addLayout(ms_row)

        ring_vlay.addWidget(lbl_cr)
        cr_row.addWidget(cmb_call, 1)
        cr_row.addWidget(btn_test_ring)
        cr_row.addWidget(btn_up_ring)
        ring_vlay.addLayout(cr_row)
        lay.addWidget(ring_box)

        # Password & Recovery PIN section
        sec_box = QtWidgets.QGroupBox("🔑 Change Password / Recovery PIN (Optional)")
        sec_lay = QtWidgets.QFormLayout(sec_box)
        in_old_pw = QtWidgets.QLineEdit()
        in_old_pw.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        in_old_pw.setPlaceholderText("Current password (if changing)")
        in_new_pw = QtWidgets.QLineEdit()
        in_new_pw.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        in_new_pw.setPlaceholderText("New password (min 4 chars)")
        in_rec_pin = QtWidgets.QLineEdit()
        in_rec_pin.setPlaceholderText("Recovery PIN for Forgot Password")
        sec_lay.addRow("Old Password:", in_old_pw)
        sec_lay.addRow("New Password:", in_new_pw)
        sec_lay.addRow("Recovery PIN:", in_rec_pin)
        lay.addWidget(sec_box)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        res = dlg.exec()
        _stop_test_ring()
        if res != QtWidgets.QDialog.DialogCode.Accepted:
            return

        # Persist Chat Theme (Background Color / Wallpaper), Night Mode, Message Sound & Call Ringtone
        save_ui_prefs(
            chat_bg_color=state_theme["color"],
            chat_wallpaper=state_theme["wallpaper"],
            ringtone_path=state_theme["ringtone"],
            msg_sound_path=state_theme["msg_sound"],
            night_mode=cb_night.isChecked(),
        )
        self.toggle_night_mode(cb_night.isChecked())

        new_name = in_name.text().strip() or self.username
        new_phone = in_phone.text().strip()
        new_avatar_url = None
        if chosen_avatar["path"]:
            try:
                with open(chosen_avatar["path"], "rb") as f:
                    ur = requests.post(
                        f"{self.server_url}/api/upload",
                        files={"file": (os.path.basename(chosen_avatar["path"]), f)},
                        timeout=15,
                    )
                if ur.status_code == 200:
                    new_avatar_url = ur.json().get("file_url", "")
            except Exception:
                pass

        try:
            payload = {"user_id": self.user_id, "username": new_name, "phone": new_phone}
            if new_avatar_url is not None:
                payload["avatar_url"] = new_avatar_url
            r = requests.post(f"{self.server_url}/api/profile/update", json=payload, timeout=4)
            if r.status_code == 200:
                self.username = new_name
                self.phone = new_phone
                if new_avatar_url:
                    self.avatar_url = new_avatar_url
                self._update_profile_header()

            if in_new_pw.text().strip() or in_rec_pin.text().strip():
                pr = requests.post(
                    f"{self.server_url}/api/password/change",
                    json={
                        "user_id": self.user_id,
                        "old_password": in_old_pw.text().strip(),
                        "new_password": in_new_pw.text().strip(),
                        "recovery_code": in_rec_pin.text().strip() if in_rec_pin.text().strip() else None,
                    },
                    timeout=4,
                )
                if pr.status_code == 200:
                    QtWidgets.QMessageBox.information(
                        self.win, "Security Updated", "✅ Password / Recovery PIN updated successfully!"
                    )
                else:
                    QtWidgets.QMessageBox.warning(
                        self.win, "Password Error", str(pr.json().get("detail", pr.text))
                    )
        except Exception as e:
            QtWidgets.QMessageBox.warning(self.win, "Error", str(e))
