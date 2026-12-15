# -*- coding: utf-8 -*-
"""
Tool Chat - Phase 2 Media Module (Voice Message Recorder, Inline Voice Player, LAN Voice & Video Call)
======================================================================================================
Uses PyQt6 QtMultimedia (QAudioSource, QAudioSink, QMediaPlayer) + OpenCV (webcam) + WebSocket binary relay.
Zero external audio binary dependencies required — bundles cleanly into PyInstaller EXE!
"""

import array
import math
import os
import tempfile
import threading
import time
import urllib.parse
import wave

import websocket
from PyQt6 import QtCore, QtGui, QtWidgets

try:
    import cv2
except Exception:
    cv2 = None

try:
    from PyQt6.QtMultimedia import (
        QAudioFormat,
        QAudioOutput,
        QAudioSink,
        QAudioSource,
        QMediaDevices,
        QMediaPlayer,
    )
    HAS_AUDIO = True
except Exception:
    HAS_AUDIO = False


def _make_pcm_format(sample_rate: int = 16000) -> "QAudioFormat":
    fmt = QAudioFormat()
    fmt.setSampleRate(sample_rate)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return fmt


def _fmt_sec(sec: float) -> str:
    s = max(0, int(sec))
    m, s = divmod(s, 60)
    return f"{m:02d}:{s:02d}"


def _http_to_call_ws_url(http_url: str, room_id: str, user_id: str) -> str:
    base = http_url.rstrip("/")
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://"):]
    else:
        ws_base = "ws://" + base
    return f"{ws_base}/ws_call/{urllib.parse.quote(room_id)}/{urllib.parse.quote(user_id)}"


# ==============================================================================
# 1. VOICE MESSAGE RECORDER DIALOG
# ==============================================================================
class VoiceRecorderDialog(QtWidgets.QDialog):
    """Records microphone PCM audio to a .wav file (or allows picking an audio file if no mic)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("🎤 Record Voice Message")
        self.setFixedSize(350, 175)
        self.setStyleSheet("""
            QDialog { background-color: #0f172a; color: #f8fafc; font-family: 'Segoe UI'; }
            QPushButton { background-color: #334155; color: #ffffff; border: none; border-radius: 6px; padding: 8px 14px; font-weight: bold; }
            QPushButton:hover { background-color: #475569; }
        """)

        self.recorded_wav_path = ""
        self.recorded_duration = "00:00"
        self._audio_src = None
        self._io_dev = None
        self._pcm_chunks = bytearray()
        self._start_ts = 0.0
        self._is_recording = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        self.lbl_state = QtWidgets.QLabel("🎤 ត្រៀមថតសារសំឡេង (Ready to record)")
        self.lbl_state.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_state.setStyleSheet("font-size: 13px; font-weight: bold; color: #38bdf8;")
        lay.addWidget(self.lbl_state)

        self.lbl_timer = QtWidgets.QLabel("00:00")
        self.lbl_timer.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_timer.setStyleSheet("font-size: 28px; font-weight: bold; color: #f87171;")
        lay.addWidget(self.lbl_timer)

        btn_row = QtWidgets.QHBoxLayout()
        self.btn_send = QtWidgets.QPushButton("✅ Stop & Send")
        self.btn_send.setStyleSheet("background-color: #059669; color: #fff; padding: 9px 14px; border-radius: 6px; font-weight: bold;")
        self.btn_send.clicked.connect(self._on_stop_and_send)

        self.btn_pick = QtWidgets.QPushButton("📂 Audio File")
        self.btn_pick.setToolTip("ជ្រើសរើស File សំឡេង (.wav/.mp3) ផ្ញើជំនួសការថត")
        self.btn_pick.clicked.connect(self._on_pick_audio_file)

        self.btn_cancel = QtWidgets.QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self._on_cancel)

        btn_row.addWidget(self.btn_send, 2)
        btn_row.addWidget(self.btn_pick, 1)
        btn_row.addWidget(self.btn_cancel, 1)
        lay.addLayout(btn_row)

        self._tick_timer = QtCore.QTimer(self)
        self._tick_timer.timeout.connect(self._on_tick)

        QtCore.QTimer.singleShot(100, self._start_recording)

    def _start_recording(self):
        if not HAS_AUDIO:
            self.lbl_state.setText("⚠️ QtMultimedia Audio មិនដំណើរការ! សូមប្រើ Audio File។")
            self.btn_send.setEnabled(False)
            return

        in_dev = QMediaDevices.defaultAudioInput()
        if in_dev.isNull():
            self.lbl_state.setText("⚠️ រកមិនឃើញ Microphone! សូមដោត Mic ឬរើស Audio File។")
            self.lbl_timer.setStyleSheet("font-size: 22px; color: #94a3b8;")
            self.btn_send.setEnabled(False)
            return

        try:
            fmt = _make_pcm_format(16000)
            self._audio_src = QAudioSource(in_dev, fmt, self)
            self._io_dev = self._audio_src.start()
            if self._io_dev is not None:
                self._io_dev.readyRead.connect(self._read_audio_chunk)
            self._start_ts = time.time()
            self._is_recording = True
            self.lbl_state.setText("🔴 កំពុងថតសំឡេង... (Recording)")
            self._tick_timer.start(200)
        except Exception as e:
            self.lbl_state.setText(f"⚠️ Mic Error: {e}")
            self.btn_send.setEnabled(False)

    def _read_audio_chunk(self):
        if self._io_dev is not None:
            data = self._io_dev.readAll()
            if data:
                self._pcm_chunks.extend(bytes(data))

    def _on_tick(self):
        if self._is_recording:
            elapsed = time.time() - self._start_ts
            self.lbl_timer.setText(_fmt_sec(elapsed))

    def _stop_hardware(self):
        self._is_recording = False
        self._tick_timer.stop()
        if self._audio_src is not None:
            try:
                self._read_audio_chunk()
                self._audio_src.stop()
            except Exception:
                pass
            self._audio_src = None
            self._io_dev = None

    def _on_stop_and_send(self):
        elapsed = time.time() - self._start_ts if self._start_ts else 0
        self._stop_hardware()
        if len(self._pcm_chunks) < 1600:
            QtWidgets.QMessageBox.warning(self, "Too Short", "សំឡេងខ្លីពេក! សូមថតម្តងទៀត។")
            self.reject()
            return

        out_path = os.path.join(
            tempfile.gettempdir(), f"voice_{int(time.time())}.wav"
        )
        try:
            with wave.open(out_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)  # Int16 = 2 bytes
                wf.setframerate(16000)
                wf.writeframes(bytes(self._pcm_chunks))
            self.recorded_wav_path = out_path
            self.recorded_duration = _fmt_sec(max(1, elapsed))
            self.accept()
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Save Error", str(e))
            self.reject()

    def _on_pick_audio_file(self):
        self._stop_hardware()
        p, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select Audio File", "", "Audio Files (*.wav *.mp3 *.ogg *.m4a);;All Files (*)"
        )
        if p:
            self.recorded_wav_path = p
            self.recorded_duration = os.path.basename(p)
            self.accept()

    def _on_cancel(self):
        self._stop_hardware()
        self.reject()

    def closeEvent(self, event):
        self._stop_hardware()
        super().closeEvent(event)


# ==============================================================================
# 2. INLINE VOICE MESSAGE PLAYER WIDGET + SHARED AUTO-HIDE FLOATING VOLUME HUD
# ==============================================================================
class FloatingVolumeHUD(QtWidgets.QFrame):
    """Single clean floating volume pill that appears briefly when playing Voice/Video & auto-hides."""

    volume_changed = QtCore.pyqtSignal(int)  # 0..100

    def __init__(self, initial_vol: int = 90, parent=None):
        super().__init__(parent)
        self._vol = max(0, min(100, int(initial_vol)))
        self._muted = (self._vol == 0)
        self._last_nonzero = self._vol if self._vol > 0 else 85
        self._target_audio = None

        self.setObjectName("FloatingVolumeHUD")
        self.setFixedHeight(40)
        self.setFixedWidth(230)
        self.setStyleSheet("""
            QFrame#FloatingVolumeHUD {
                background-color: rgba(15, 23, 42, 235);
                border: 1.5px solid #38bdf8;
                border-radius: 20px;
            }
            QLabel { color: #f8fafc; font-weight: 800; font-size: 9pt; background: transparent; }
            QToolButton { border: none; background: transparent; color: #38bdf8; font-size: 16px; }
            QSlider::groove:horizontal { height: 5px; background: #334155; border-radius: 2px; }
            QSlider::sub-page:horizontal { background: #38bdf8; border-radius: 2px; }
            QSlider::handle:horizontal { background: #ffffff; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
        """)

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 4)
        lay.setSpacing(8)

        self.btn_ico = QtWidgets.QToolButton()
        self.btn_ico.setText("🔊")
        self.btn_ico.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_ico.clicked.connect(self._toggle_mute)

        self.slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(self._vol)
        self.slider.valueChanged.connect(self._on_slider)
        self.slider.sliderPressed.connect(self._pause_hide)
        self.slider.sliderReleased.connect(self._restart_hide)

        self.lbl_pct = QtWidgets.QLabel(f"{self._vol}%")
        self.lbl_pct.setFixedWidth(36)
        self.lbl_pct.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)

        lay.addWidget(self.btn_ico)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.lbl_pct)

        self._hide_timer = QtCore.QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)
        self.hide()

    def current_volume(self) -> int:
        return 0 if self._muted else self._vol

    def show_for_audio(self, audio_out, anchor_widget: QtWidgets.QWidget = None, vol: int = None):
        """Applies saved volume to audio_out, positions HUD cleanly, and shows briefly (~3.2s)."""
        self._target_audio = audio_out
        if vol is not None:
            v = max(0, min(100, int(vol)))
            self._vol = v
            self._muted = (v == 0)
            self.slider.blockSignals(True)
            self.slider.setValue(v)
            self.slider.blockSignals(False)
            self._refresh_visuals()
        self._apply_to_target()

        p = anchor_widget or self.parentWidget()
        if p is not None:
            if self.parentWidget() is not p:
                self.setParent(p)
            x = max(10, (p.width() - self.width()) // 2)
            y = max(12, p.height() - self.height() - 16)
            self.move(x, y)
        self.raise_()
        self.show()
        self._restart_hide()

    def _apply_to_target(self):
        if self._target_audio is not None:
            try:
                self._target_audio.setVolume(self.current_volume() / 100.0)
            except Exception:
                pass

    def _refresh_visuals(self):
        v = self.current_volume()
        self.btn_ico.setText("🔇" if v == 0 else ("🔉" if v < 50 else "🔊"))
        self.lbl_pct.setText(f"{v}%")

    def _on_slider(self, val: int):
        self._vol = int(val)
        self._muted = (self._vol == 0)
        if self._vol > 0:
            self._last_nonzero = self._vol
        self._refresh_visuals()
        self._apply_to_target()
        self.volume_changed.emit(self.current_volume())
        self._restart_hide()

    def _toggle_mute(self):
        if self._muted or self._vol == 0:
            self._muted = False
            self.slider.setValue(max(25, self._last_nonzero))
        else:
            self._last_nonzero = self._vol
            self.slider.setValue(0)

    def _pause_hide(self):
        self._hide_timer.stop()

    def _restart_hide(self):
        self._hide_timer.start(3200)

    def enterEvent(self, event):
        self._pause_hide()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._restart_hide()
        super().leaveEvent(event)


class InlineVoicePlayerWidget(QtWidgets.QWidget):
    playback_started = QtCore.pyqtSignal(object)  # emits QAudioOutput when playing

    def __init__(
        self,
        audio_path: str,
        duration_label: str = "",
        is_me: bool = False,
        get_volume_cb=None,
        on_play_started=None,
        parent=None,
    ):
        super().__init__(parent)
        self.audio_path = audio_path
        self.player = None
        self.audio_out = None
        self._loaded = False
        self._get_volume_cb = get_volume_cb
        if on_play_started is not None:
            self.playback_started.connect(on_play_started)

        fg = "#ffffff" if is_me else "#0f172a"
        btn_bg = "rgba(255,255,255,0.22)" if is_me else "#008dce"
        groove_bg = "rgba(255,255,255,0.32)" if is_me else "#cbd5e1"
        fill_bg = "#ffffff" if is_me else "#008dce"

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(8)

        self.btn_play = QtWidgets.QPushButton("▶")
        self.btn_play.setFixedSize(30, 30)
        self.btn_play.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_play.setStyleSheet(
            f"QPushButton {{ background-color: {btn_bg}; color: #ffffff; border-radius: 15px; font-weight: bold; font-size: 12px; border: none; }}"
            f"QPushButton:hover {{ background-color: #0369a1; }}"
        )
        self.btn_play.clicked.connect(self._toggle_play)

        self.slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setFixedWidth(145)
        self.slider.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: 5px; background: {groove_bg}; border-radius: 2px; }}"
            f"QSlider::sub-page:horizontal {{ background: {fill_bg}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ background: {fill_bg}; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}"
        )
        self.slider.sliderMoved.connect(self._seek)

        self.lbl_dur = QtWidgets.QLabel(f"🎤 {duration_label or '00:00'}")
        self.lbl_dur.setStyleSheet(f"color: {fg}; font-size: 8.5pt; font-weight: bold; background: transparent;")

        lay.addWidget(self.btn_play)
        lay.addWidget(self.slider)
        lay.addWidget(self.lbl_dur)

    def _ensure_player(self):
        if self.player is not None or not HAS_AUDIO:
            return
        self.player = QMediaPlayer(self)
        self.audio_out = QAudioOutput(self)
        vol = int(self._get_volume_cb()) if callable(self._get_volume_cb) else 90
        self.audio_out.setVolume(max(0.0, min(1.0, vol / 100.0)))
        self.player.setAudioOutput(self.audio_out)
        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(self._on_dur)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.setSource(QtCore.QUrl.fromLocalFile(self.audio_path))
        self._loaded = True

    def _toggle_play(self):
        if not os.path.exists(self.audio_path):
            return
        if not HAS_AUDIO:
            try:
                os.startfile(self.audio_path)
            except Exception:
                pass
            return
        self._ensure_player()
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            vol = int(self._get_volume_cb()) if callable(self._get_volume_cb) else 90
            if self.audio_out is not None:
                self.audio_out.setVolume(max(0.0, min(1.0, vol / 100.0)))
            self.player.play()
            if self.audio_out is not None:
                self.playback_started.emit(self.audio_out)

    def _seek(self, val: int):
        if self.player:
            self.player.setPosition(val)

    def _on_dur(self, dur_ms: int):
        self.slider.setRange(0, max(1, dur_ms))
        self.lbl_dur.setText(f"🎤 {_fmt_sec(dur_ms / 1000.0)}")

    def _on_pos(self, pos_ms: int):
        if not self.slider.isSliderDown():
            self.slider.setValue(pos_ms)
        dur = self.player.duration() if self.player else 0
        self.lbl_dur.setText(f"🎤 {_fmt_sec(pos_ms / 1000.0)}/{_fmt_sec(dur / 1000.0)}")

    def _on_state(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText("⏸")
        else:
            self.btn_play.setText("▶")


# ==============================================================================
# 3. REAL-TIME BINARY CALL MEDIA WEBSOCKET WORKER
# ==============================================================================
class CallMediaWorker(QtCore.QThread):
    audio_received = QtCore.pyqtSignal(bytes)
    video_received = QtCore.pyqtSignal(bytes)
    connected = QtCore.pyqtSignal()

    def __init__(self, server_url: str, room_id: str, user_id: str, parent=None):
        super().__init__(parent)
        self.ws_url = _http_to_call_ws_url(server_url, room_id, user_id)
        self._running = True
        self._ws = None
        self._lock = threading.Lock()

    def run(self):
        try:
            self._ws = websocket.WebSocketApp(
                self.ws_url,
                on_open=lambda ws: self.connected.emit(),
                on_data=self._on_data,
            )
            self._ws.run_forever(ping_interval=20, ping_timeout=8)
        except Exception:
            pass

    def _on_data(self, ws, data, data_type, cont):
        if not data or not isinstance(data, (bytes, bytearray)):
            return
        prefix = data[0]
        payload = bytes(data[1:])
        if prefix == 1:
            self.audio_received.emit(payload)
        elif prefix == 2:
            self.video_received.emit(payload)

    def send_audio(self, pcm_bytes: bytes):
        self._send_bin(b"\x01" + pcm_bytes)

    def send_video(self, jpg_bytes: bytes):
        self._send_bin(b"\x02" + jpg_bytes)

    def _send_bin(self, data: bytes):
        with self._lock:
            try:
                if self._ws and self._ws.sock and self._ws.sock.connected:
                    self._ws.send(data, opcode=websocket.ABNF.OPCODE_BINARY)
            except Exception:
                pass

    def stop(self):
        self._running = False
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass
        self.wait(1200)


# ==============================================================================
# 3B. CUSTOM RINGTONE PLAYER & SLEEK BLACK INCOMING CALL DIALOG
# ==============================================================================
def _ensure_default_ringtone_wav() -> str:
    """Generates a pleasant built-in phone ringtone .wav in temp dir if user has no custom ringtone."""
    path = os.path.join(tempfile.gettempdir(), "tool_chat_default_ringtone.wav")
    if os.path.exists(path) and os.path.getsize(path) > 4000:
        return path
    try:
        sr = 16000
        dur = 2.4
        samples = array.array("h")
        for i in range(int(sr * dur)):
            t = i / sr
            # Double classic chime burst (0.0-0.4s, 0.55-0.95s, then pause)
            if (0.0 <= t <= 0.38) or (0.52 <= t <= 0.90):
                env = min(1.0, (t % 0.52) * 20.0)
                val = 0.28 * env * (
                    math.sin(2 * math.pi * 660 * t) + 0.65 * math.sin(2 * math.pi * 880 * t)
                )
            else:
                val = 0.0
            samples.append(max(-32767, min(32767, int(val * 32767))))
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(samples.tobytes())
    except Exception:
        pass
    return path


class RingtonePlayer(QtCore.QObject):
    """Plays user's custom uploaded ringtone (mp3/wav/ogg/m4a) or default phone chime in a loop."""

    def __init__(self, custom_path: str = "", parent=None):
        super().__init__(parent)
        self.custom_path = custom_path if (custom_path and os.path.exists(custom_path)) else ""
        self._player = None
        self._audio_out = None
        self._playing = False

    def start(self):
        if not HAS_AUDIO:
            return
        src_path = self.custom_path or _ensure_default_ringtone_wav()
        if not src_path or not os.path.exists(src_path):
            return
        self._playing = True
        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._audio_out.setVolume(0.9)
        self._player.setAudioOutput(self._audio_out)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.setSource(QtCore.QUrl.fromLocalFile(src_path))
        self._player.play()

    def _on_status(self, status):
        if self._playing and status == QMediaPlayer.MediaStatus.EndOfMedia and self._player:
            self._player.setPosition(0)
            self._player.play()

    def stop(self):
        self._playing = False
        if self._player:
            try:
                self._player.stop()
            except Exception:
                pass
            self._player = None
            self._audio_out = None


class OneShotSoundPlayer(QtCore.QObject):
    """Plays a short notification/message sound (e.g. .m4r/.m4a/.mp3/.wav) once without blocking UI."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._player = None
        self._audio_out = None

    def play(self, file_path: str, volume: float = 0.85):
        if not HAS_AUDIO or not file_path or not os.path.exists(file_path):
            return False
        try:
            if self._player is None:
                self._player = QMediaPlayer(self)
                self._audio_out = QAudioOutput(self)
                self._player.setAudioOutput(self._audio_out)
            else:
                self._player.stop()
            self._audio_out.setVolume(max(0.0, min(1.0, float(volume))))
            self._player.setSource(QtCore.QUrl.fromLocalFile(file_path))
            self._player.play()
            return True
        except Exception:
            return False

    def stop(self):
        if self._player:
            try:
                self._player.stop()
            except Exception:
                pass


def _draw_phone_circle_pixmap(
    size: int = 96,
    bg_hex: str = "#000000",
    ring_hex: str = "#e0f2fe",
    icon_hex: str = "#ffffff",
    hangup: bool = False,
) -> QtGui.QPixmap:
    """Draws a crisp circular phone icon matching the sleek black call screen reference."""
    pix = QtGui.QPixmap(size, size)
    pix.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

    pad = 3.0
    if bg_hex != "transparent":
        p.setBrush(QtGui.QBrush(QtGui.QColor(bg_hex)))
    else:
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    if ring_hex:
        p.setPen(QtGui.QPen(QtGui.QColor(ring_hex), 2.8))
    else:
        p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.drawEllipse(QtCore.QRectF(pad, pad, size - pad * 2, size - pad * 2))

    # Draw crisp stylized phone handset glyph
    p.translate(size / 2.0, size / 2.0)
    if hangup:
        p.rotate(135)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QBrush(QtGui.QColor(icon_hex)))
    s = size / 100.0
    path = QtGui.QPainterPath()
    path.moveTo(-22 * s, -16 * s)
    path.quadTo(-26 * s, -22 * s, -18 * s, -26 * s)
    path.lineTo(-10 * s, -28 * s)
    path.quadTo(-6 * s, -28 * s, -4 * s, -22 * s)
    path.lineTo(-2 * s, -13 * s)
    path.quadTo(-1 * s, -8 * s, -6 * s, -6 * s)
    path.lineTo(-10 * s, -4 * s)
    path.quadTo(-6 * s, 5 * s, 4 * s, 10 * s)
    path.lineTo(6 * s, 6 * s)
    path.quadTo(8 * s, 1 * s, 13 * s, 2 * s)
    path.lineTo(22 * s, 4 * s)
    path.quadTo(28 * s, 6 * s, 28 * s, 10 * s)
    path.lineTo(26 * s, 18 * s)
    path.quadTo(22 * s, 26 * s, 14 * s, 24 * s)
    path.quadTo(-14 * s, 18 * s, -22 * s, -16 * s)
    p.drawPath(path)
    p.end()
    return pix


class IncomingCallDialog(QtWidgets.QDialog):
    """Sleek pure-black Incoming Call screen with white-ringed phone icon, Red Decline & Green Accept."""

    def __init__(self, caller_name: str, caller_id: str, call_type: str = "voice", ringtone_path: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Incoming Call")
        self.setFixedSize(400, 340)
        self.setWindowFlags(
            QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.WindowTitleHint
            | QtCore.Qt.WindowType.WindowCloseButtonHint
        )
        self.setStyleSheet("QDialog { background-color: #000000; color: #ffffff; font-family: 'Segoe UI', sans-serif; }")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(32, 28, 32, 26)
        lay.setSpacing(10)

        # Centered large white-ringed phone emblem (exact match to reference image)
        lbl_emblem = QtWidgets.QLabel()
        lbl_emblem.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_emblem.setStyleSheet("background: transparent;")
        lbl_emblem.setPixmap(_draw_phone_circle_pixmap(94, bg_hex="#000000", ring_hex="#e0f2fe", icon_hex="#ffffff"))
        lay.addWidget(lbl_emblem)

        lbl_name = QtWidgets.QLabel(f"{caller_name}")
        lbl_name.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_name.setStyleSheet("color: #ffffff; font-size: 15pt; font-weight: 800; background: transparent;")
        lay.addWidget(lbl_name)

        lbl_sub = QtWidgets.QLabel(
            f"{'📹 Incoming Video Call' if call_type == 'video' else '📞 Incoming Voice Call'}  •  {caller_id}"
        )
        lbl_sub.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_sub.setStyleSheet("color: #94a3b8; font-size: 9.5pt; font-weight: 600; background: transparent;")
        lay.addWidget(lbl_sub)

        lay.addStretch(1)

        # Bottom row: Red Decline (left) & Green Accept (right)
        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setContentsMargins(24, 0, 24, 0)

        # Decline column
        dec_col = QtWidgets.QVBoxLayout()
        dec_col.setSpacing(6)
        dec_col.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        btn_dec = QtWidgets.QPushButton()
        btn_dec.setFixedSize(64, 64)
        btn_dec.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_dec.setIcon(QtGui.QIcon(_draw_phone_circle_pixmap(60, bg_hex="#ef4444", ring_hex="", icon_hex="#ffffff", hangup=True)))
        btn_dec.setIconSize(QtCore.QSize(60, 60))
        btn_dec.setStyleSheet(
            "QPushButton { background-color: #ef4444; border: none; border-radius: 32px; }"
            "QPushButton:hover { background-color: #dc2626; }"
        )
        btn_dec.clicked.connect(self.reject)
        lbl_dec = QtWidgets.QLabel("Decline")
        lbl_dec.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_dec.setStyleSheet("color: #ffffff; font-size: 10pt; font-weight: 700; background: transparent;")
        dec_col.addWidget(btn_dec, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        dec_col.addWidget(lbl_dec)

        # Accept column
        acc_col = QtWidgets.QVBoxLayout()
        acc_col.setSpacing(6)
        acc_col.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        btn_acc = QtWidgets.QPushButton()
        btn_acc.setFixedSize(64, 64)
        btn_acc.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_acc.setIcon(QtGui.QIcon(_draw_phone_circle_pixmap(60, bg_hex="#84cc16", ring_hex="", icon_hex="#ffffff", hangup=False)))
        btn_acc.setIconSize(QtCore.QSize(60, 60))
        btn_acc.setStyleSheet(
            "QPushButton { background-color: #84cc16; border: none; border-radius: 32px; }"
            "QPushButton:hover { background-color: #65a30d; }"
        )
        btn_acc.clicked.connect(self.accept)
        lbl_acc = QtWidgets.QLabel("Accept")
        lbl_acc.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_acc.setStyleSheet("color: #ffffff; font-size: 10pt; font-weight: 700; background: transparent;")
        acc_col.addWidget(btn_acc, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        acc_col.addWidget(lbl_acc)

        btn_row.addLayout(dec_col)
        btn_row.addStretch(1)
        btn_row.addLayout(acc_col)
        lay.addLayout(btn_row)

        self._ringtone = RingtonePlayer(custom_path=ringtone_path, parent=self)
        self._ringtone.start()

    def done(self, r):
        self._ringtone.stop()
        super().done(r)

    def closeEvent(self, event):
        self._ringtone.stop()
        super().closeEvent(event)


# ==============================================================================
# 4. REAL-TIME VOICE & VIDEO CALL DIALOG (SLEEK BLACK STYLE + SPEAKER BUTTON)
# ==============================================================================
class CallDialog(QtWidgets.QDialog):
    call_ended_by_user = QtCore.pyqtSignal(str, str)  # target_id, room_id

    def __init__(
        self,
        server_url: str,
        user_id: str,
        peer_id: str,
        peer_name: str,
        room_id: str,
        call_type: str = "voice",
        is_caller: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.server_url = server_url
        self.user_id = user_id
        self.peer_id = peer_id
        self.peer_name = peer_name
        self.room_id = room_id
        self.call_type = call_type  # "voice" or "video"
        self.is_caller = is_caller

        self._muted = False
        self._speaker_on = True
        self._cam_on = (call_type == "video")
        self._active = False
        self._call_start_ts = 0.0

        self._media_ws = None
        self._audio_src = None
        self._audio_in_io = None
        self._audio_sink = None
        self._audio_out_io = None
        self._cam_cap = None

        self.setWindowTitle(
            f"{'📹 Video Call' if call_type == 'video' else '📞 Voice Call'} — {peer_name} ({peer_id})"
        )
        self.resize(680, 520) if call_type == "video" else self.resize(400, 380)
        self.setWindowFlags(
            self.windowFlags()
            | QtCore.Qt.WindowType.WindowMaximizeButtonHint
            | QtCore.Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setStyleSheet("QDialog { background-color: #000000; color: #ffffff; font-family: 'Segoe UI', sans-serif; }")

        self._build_ui()

        self._clock_timer = QtCore.QTimer(self)
        self._clock_timer.timeout.connect(self._update_call_clock)

        self._cam_timer = QtCore.QTimer(self)
        self._cam_timer.timeout.connect(self._capture_and_send_frame)

        # Open local webcam preview immediately for Video Calls so caller sees own camera while ringing
        if call_type == "video" and self._cam_on:
            QtCore.QTimer.singleShot(80, self._open_webcam)

        # If callee already accepted, start media immediately
        if not is_caller:
            QtCore.QTimer.singleShot(100, self.start_connected_call)

    def _make_round_ctrl(self, icon_txt: str, label_txt: str, bg: str, hover: str, slot):
        col = QtWidgets.QVBoxLayout()
        col.setSpacing(5)
        col.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        btn = QtWidgets.QPushButton(icon_txt)
        btn.setFixedSize(56, 56)
        btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: #ffffff; border: none; border-radius: 28px; font-size: 20px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
        )
        btn.clicked.connect(slot)
        lbl = QtWidgets.QLabel(label_txt)
        lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #e2e8f0; font-size: 8.5pt; font-weight: 700; background: transparent;")
        col.addWidget(btn, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        col.addWidget(lbl)
        return col, btn, lbl

    def _build_ui(self):
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)

        # Remote Video / Centered Emblem Stage
        self.lbl_remote = QtWidgets.QLabel()
        self.lbl_remote.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        if self.call_type == "video":
            self.lbl_remote.setMinimumSize(320, 240)
            self.lbl_remote.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
            )
            self.lbl_remote.setStyleSheet(
                "background-color: #0f172a; border: 1px solid #1e293b; border-radius: 12px; "
                "font-size: 16px; font-weight: bold; color: #38bdf8;"
            )
            self.lbl_remote.setText(
                f"📹 {self.peer_name}\n{'Calling...' if self.is_caller else 'Connecting...'}"
            )
        else:
            self.lbl_remote.setStyleSheet("background-color: #000000; border: none;")
            self.lbl_remote.setPixmap(
                _draw_phone_circle_pixmap(96, bg_hex="#000000", ring_hex="#e0f2fe", icon_hex="#ffffff")
            )
        lay.addWidget(self.lbl_remote, 1)

        # Peer name + timer status + Local PiP row
        mid_row = QtWidgets.QHBoxLayout()
        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(2)
        self.lbl_peer_title = QtWidgets.QLabel(f"{self.peer_name}")
        self.lbl_peer_title.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft if self.call_type == "video" else QtCore.Qt.AlignmentFlag.AlignCenter
        )
        self.lbl_peer_title.setStyleSheet("color: #ffffff; font-size: 14pt; font-weight: 800; background: transparent;")
        self.lbl_status = QtWidgets.QLabel("Calling..." if self.is_caller else "Connecting...")
        self.lbl_status.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft if self.call_type == "video" else QtCore.Qt.AlignmentFlag.AlignCenter
        )
        self.lbl_status.setStyleSheet("color: #94a3b8; font-size: 9.5pt; font-weight: 700; background: transparent;")
        info_col.addWidget(self.lbl_peer_title)
        info_col.addWidget(self.lbl_status)
        mid_row.addLayout(info_col, 1)

        self.lbl_local_pip = QtWidgets.QLabel("Local Cam")
        self.lbl_local_pip.setFixedSize(130, 95)
        self.lbl_local_pip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_local_pip.setStyleSheet(
            "background-color: #0f172a; border: 1px solid #38bdf8; border-radius: 8px; color: #64748b; font-size: 10px;"
        )
        self.lbl_local_pip.setVisible(self.call_type == "video")
        mid_row.addWidget(self.lbl_local_pip)
        lay.addLayout(mid_row)

        # Circular Controls Bar: Speaker | Mute | (Cam) | Red End Call
        ctrl = QtWidgets.QHBoxLayout()
        ctrl.setSpacing(22)

        spk_col, self.btn_speaker, self.lbl_speaker = self._make_round_ctrl(
            "🔊", "Speaker ON", "#0284c7", "#0369a1", self._toggle_speaker
        )
        mute_col, self.btn_mute, self.lbl_mute = self._make_round_ctrl(
            "🎙️", "Mute", "#1e293b", "#334155", self._toggle_mute
        )
        cam_col, self.btn_cam, self.lbl_cam = self._make_round_ctrl(
            "📹", "Cam Off" if self._cam_on else "Cam On", "#1e293b", "#334155", self._toggle_cam
        )

        # Red circular hang-up button matching Decline style
        end_col = QtWidgets.QVBoxLayout()
        end_col.setSpacing(5)
        end_col.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.btn_end = QtWidgets.QPushButton()
        self.btn_end.setFixedSize(56, 56)
        self.btn_end.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_end.setIcon(QtGui.QIcon(_draw_phone_circle_pixmap(52, bg_hex="#ef4444", ring_hex="", icon_hex="#ffffff", hangup=True)))
        self.btn_end.setIconSize(QtCore.QSize(52, 52))
        self.btn_end.setStyleSheet(
            "QPushButton { background-color: #ef4444; border: none; border-radius: 28px; }"
            "QPushButton:hover { background-color: #dc2626; }"
        )
        self.btn_end.clicked.connect(self._on_end_clicked)
        lbl_end = QtWidgets.QLabel("End")
        lbl_end.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_end.setStyleSheet("color: #fca5a5; font-size: 8.5pt; font-weight: 700; background: transparent;")
        end_col.addWidget(self.btn_end, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        end_col.addWidget(lbl_end)

        ctrl.addStretch()
        ctrl.addLayout(spk_col)
        ctrl.addLayout(mute_col)
        if self.call_type == "video":
            ctrl.addLayout(cam_col)
        else:
            self.btn_cam.hide()
            self.lbl_cam.hide()
        ctrl.addLayout(end_col)
        ctrl.addStretch()
        lay.addLayout(ctrl)

    def start_connected_call(self):
        if self._active:
            return
        self._active = True
        self._call_start_ts = time.time()
        self._clock_timer.start(1000)

        # 1. Start Call Binary WebSocket
        self._media_ws = CallMediaWorker(self.server_url, self.room_id, self.user_id, parent=self)
        self._media_ws.audio_received.connect(self._on_remote_audio)
        self._media_ws.video_received.connect(self._on_remote_video)
        self._media_ws.start()

        # 2. Setup Audio Output (Speakers) & Audio Input (Mic)
        hw_notes = []
        if HAS_AUDIO:
            fmt = _make_pcm_format(16000)
            out_dev = QMediaDevices.defaultAudioOutput()
            if not out_dev.isNull():
                try:
                    self._audio_sink = QAudioSink(out_dev, fmt, self)
                    self._audio_out_io = self._audio_sink.start()
                except Exception:
                    pass
            in_dev = QMediaDevices.defaultAudioInput()
            if not in_dev.isNull():
                try:
                    self._audio_src = QAudioSource(in_dev, fmt, self)
                    self._audio_in_io = self._audio_src.start()
                    if self._audio_in_io is not None:
                        self._audio_in_io.readyRead.connect(self._on_local_mic_ready)
                except Exception:
                    hw_notes.append("Mic Error")
            else:
                hw_notes.append("No Mic")

        # 3. Setup Webcam if Video Call (reuse if already opened for preview)
        if self.call_type == "video" and self._cam_on:
            if self._cam_cap is None:
                self._open_webcam()
            if self._cam_cap is None:
                hw_notes.append("No PC Camera")

        note_str = f"  ({', '.join(hw_notes)})" if hw_notes else ""
        self.lbl_status.setText(f"🟢 Connected • 00:00{note_str}")
        if self._audio_sink:
            try:
                self._audio_sink.setVolume(1.0 if self._speaker_on else 0.35)
            except Exception:
                pass

    def _open_webcam(self):
        if cv2 is None:
            self.lbl_local_pip.setText("📷 No Camera")
            return
        if self._cam_cap is not None and self._cam_cap.isOpened():
            if not self._cam_timer.isActive():
                self._cam_timer.start(90)
            return
        backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY] if os.name == "nt" else [cv2.CAP_ANY]
        for idx in (0, 1, 2):
            for be in backends:
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, be)
                    if cap and cap.isOpened():
                        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 320)
                        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 240)
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            self._cam_cap = cap
                            self._cam_timer.start(90)  # ~11 fps smooth
                            return
                except Exception:
                    pass
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
        self.lbl_local_pip.setText("📷 No PC Camera")

    def _close_webcam(self):
        self._cam_timer.stop()
        if self._cam_cap is not None:
            try:
                self._cam_cap.release()
            except Exception:
                pass
            self._cam_cap = None

    def _on_local_mic_ready(self):
        if not self._audio_in_io:
            return
        data = bytes(self._audio_in_io.readAll())
        if data and not self._muted and self._media_ws:
            self._media_ws.send_audio(data)

    def _on_remote_audio(self, pcm: bytes):
        if self._audio_out_io and pcm:
            try:
                # Apply Speaker boost (1.6x) vs normal earpiece/low level (0.5x)
                gain = 1.6 if self._speaker_on else 0.5
                arr = array.array("h")
                arr.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
                for i in range(len(arr)):
                    v = int(arr[i] * gain)
                    arr[i] = 32767 if v > 32767 else (-32768 if v < -32768 else v)
                self._audio_out_io.write(arr.tobytes())
            except Exception:
                try:
                    self._audio_out_io.write(pcm)
                except Exception:
                    pass

    def _capture_and_send_frame(self):
        if not self._cam_cap or not self._cam_on or cv2 is None:
            return
        ok, frame = self._cam_cap.read()
        if not ok or frame is None:
            return
        small = cv2.resize(frame, (320, 240))
        ok_enc, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 65])
        if ok_enc:
            jpg = buf.tobytes()
            if self._media_ws:
                self._media_ws.send_video(jpg)
            # Show local PiP
            pix = QtGui.QPixmap()
            if pix.loadFromData(jpg, "JPG"):
                self.lbl_local_pip.setPixmap(
                    pix.scaled(
                        self.lbl_local_pip.size(),
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                        QtCore.Qt.TransformationMode.FastTransformation,
                    )
                )

    def _on_remote_video(self, jpg: bytes):
        pix = QtGui.QPixmap()
        if pix.loadFromData(jpg, "JPG"):
            self.lbl_remote.setPixmap(
                pix.scaled(
                    self.lbl_remote.size(),
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
            )

    def _toggle_speaker(self):
        self._speaker_on = not self._speaker_on
        self.btn_speaker.setText("🔊" if self._speaker_on else "🔈")
        self.lbl_speaker.setText("Speaker ON" if self._speaker_on else "Speaker OFF")
        bg, hov = ("#0284c7", "#0369a1") if self._speaker_on else ("#1e293b", "#334155")
        self.btn_speaker.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: #ffffff; border: none; border-radius: 28px; font-size: 20px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {hov}; }}"
        )
        if self._audio_sink:
            try:
                self._audio_sink.setVolume(1.0 if self._speaker_on else 0.35)
            except Exception:
                pass

    def _toggle_mute(self):
        self._muted = not self._muted
        self.btn_mute.setText("🔇" if self._muted else "🎙️")
        self.lbl_mute.setText("Unmute" if self._muted else "Mute")
        bg, hov = ("#d97706", "#b45309") if self._muted else ("#1e293b", "#334155")
        self.btn_mute.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: #ffffff; border: none; border-radius: 28px; font-size: 20px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {hov}; }}"
        )

    def _toggle_cam(self):
        self._cam_on = not self._cam_on
        if self._cam_on:
            self.lbl_cam.setText("Cam Off")
            self._open_webcam()
        else:
            self.lbl_cam.setText("Cam On")
            self._close_webcam()
            self.lbl_local_pip.setText("Cam Off")

    def _update_call_clock(self):
        if self._active:
            t_str = _fmt_sec(time.time() - self._call_start_ts)
            self.lbl_status.setText(f"🟢 Connected • {t_str}")

    def on_remote_rejected(self, reason: str):
        self._cleanup_media()
        QtWidgets.QMessageBox.information(self, "Call Not Answered", reason or "Call declined.")
        self.reject()

    def on_remote_ended(self):
        self._cleanup_media()
        self.accept()

    def _on_end_clicked(self):
        self._cleanup_media()
        self.call_ended_by_user.emit(self.peer_id, self.room_id)
        self.accept()

    def _cleanup_media(self):
        self._active = False
        self._clock_timer.stop()
        self._close_webcam()
        if self._audio_src:
            try:
                self._audio_src.stop()
            except Exception:
                pass
            self._audio_src = None
            self._audio_in_io = None
        if self._audio_sink:
            try:
                self._audio_sink.stop()
            except Exception:
                pass
            self._audio_sink = None
            self._audio_out_io = None
        if self._media_ws:
            self._media_ws.stop()
            self._media_ws = None

    def closeEvent(self, event):
        was_active = self._active or self.is_caller
        self._cleanup_media()
        if was_active:
            self.call_ended_by_user.emit(self.peer_id, self.room_id)
        super().closeEvent(event)
