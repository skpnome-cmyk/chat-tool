# -*- coding: utf-8 -*-
"""
Tool Chat - LAN FastAPI + WebSocket + SQLite Chat Server (Phase 1)
==================================================================
Supports:
- Admin Generate Agent ID, List Users (Online/Offline/Banned), Ban/Unban, Delete ID
- Agent Login by ID
- Real-time 1-on-1 & Group Messaging via WebSocket
- Add Friend by ID & Create Group Chat
- Image & File Uploads/Downloads over LAN
- Persistent SQLite storage (chat_data.db)
"""

import asyncio
import base64
import datetime
import hashlib
import hmac
import io
import ipaddress
import json
import os
import random
import re
import secrets
import shutil
import socket
import sqlite3
import string
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
import zipfile
from typing import Dict, List, Optional, Set

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
import uvicorn
import web_push

BASE_DIR = os.path.dirname(
    os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)
)
_BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
DATA_DIR = os.environ.get("TOOL_CHAT_DATA_DIR", "").strip() or BASE_DIR
DB_PATH = os.path.join(DATA_DIR, "chat_data.db")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

DEFAULT_PORT = 8765


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _time_short(ts_str: str) -> str:
    try:
        dt = datetime.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%I:%M %p")
    except Exception:
        return ts_str[-8:] if ts_str else ""


# ==============================================================================
# PASSWORD HASHING & TOKEN SECURITY (PBKDF2-HMAC-SHA256)
# ==============================================================================
def _hash_secret(plain: str) -> str:
    p = (plain or "").strip()
    if not p:
        return ""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", p.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"pbkdf2${salt}${dk}"


def _verify_secret(plain: str, stored_hash: str) -> bool:
    if not stored_hash or not plain:
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 3 or parts[0] != "pbkdf2":
            return False
        _, salt, expected_hex = parts
        dk = hashlib.pbkdf2_hmac("sha256", plain.strip().encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
        return hmac.compare_digest(dk, expected_hex)
    except Exception:
        return False


def _gen_random_password(length: int = 6) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


# ==============================================================================
# SQLITE DATABASE LAYER
# ==============================================================================
_db_lock = threading.Lock()


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'agent',
                status TEXT NOT NULL DEFAULT 'active',
                avatar_url TEXT DEFAULT '',
                password_hash TEXT DEFAULT '',
                recovery_hash TEXT DEFAULT '',
                reset_requested INTEGER DEFAULT 0,
                reset_note TEXT DEFAULT '',
                session_token TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                email TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS friends (
                user_id TEXT NOT NULL,
                friend_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, friend_id)
            );

            CREATE TABLE IF NOT EXISTS friend_requests (
                from_user_id TEXT NOT NULL,
                to_user_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                PRIMARY KEY (from_user_id, to_user_id)
            );

            CREATE TABLE IF NOT EXISTS groups (
                group_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS group_members (
                group_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                PRIMARY KEY (group_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS group_invite_links (
                code TEXT PRIMARY KEY,
                group_id TEXT NOT NULL,
                is_primary INTEGER DEFAULT 0,
                created_by TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT NOT NULL,
                msg_type TEXT NOT NULL DEFAULT 'text',
                content TEXT DEFAULT '',
                file_url TEXT DEFAULT '',
                file_name TEXT DEFAULT '',
                seen_by TEXT DEFAULT '[]',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_prefs (
                user_id TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT NOT NULL,
                pinned INTEGER DEFAULT 0,
                pinned_at TEXT DEFAULT '',
                muted INTEGER DEFAULT 0,
                manual_unread INTEGER DEFAULT 0,
                hidden INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, target_type, target_id)
            );

            CREATE TABLE IF NOT EXISTS push_subscriptions (
                endpoint TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                user_agent TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                k TEXT PRIMARY KEY,
                v TEXT DEFAULT ''
            );
            """
        )
        # Auto-migrate existing DBs to include seen_by, album_id & auth columns
        msg_cols = [r["name"] for r in cur.execute("PRAGMA table_info(messages)").fetchall()]
        if "seen_by" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN seen_by TEXT DEFAULT '[]'")
        if "album_id" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN album_id TEXT DEFAULT ''")

        user_cols = [r["name"] for r in cur.execute("PRAGMA table_info(users)").fetchall()]
        for col_name, col_def in (
            ("password_hash", "TEXT DEFAULT ''"),
            ("recovery_hash", "TEXT DEFAULT ''"),
            ("reset_requested", "INTEGER DEFAULT 0"),
            ("reset_note", "TEXT DEFAULT ''"),
            ("session_token", "TEXT DEFAULT ''"),
            ("phone", "TEXT DEFAULT ''"),
            ("email", "TEXT DEFAULT ''"),
            ("last_ip", "TEXT DEFAULT ''"),
            ("last_lat", "REAL DEFAULT NULL"),
            ("last_lon", "REAL DEFAULT NULL"),
            ("last_city", "TEXT DEFAULT ''"),
            ("last_country", "TEXT DEFAULT ''"),
            ("last_isp", "TEXT DEFAULT ''"),
            ("last_loc_source", "TEXT DEFAULT ''"),
            ("last_loc_at", "TEXT DEFAULT ''"),
        ):
            if col_name not in user_cols:
                cur.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")

        grp_cols = [r["name"] for r in cur.execute("PRAGMA table_info(groups)").fetchall()]
        for col_name, col_def in (
            ("avatar_url", "TEXT DEFAULT ''"),
            ("description", "TEXT DEFAULT ''"),
            ("group_type", "TEXT DEFAULT 'Private'"),
            ("history_visible", "INTEGER DEFAULT 0"),
            ("reactions", "TEXT DEFAULT 'All'"),
            ("welcome_msg", "TEXT DEFAULT ''"),
            ("permissions_json", "TEXT DEFAULT ''"),
        ):
            if col_name not in grp_cols:
                cur.execute(f"ALTER TABLE groups ADD COLUMN {col_name} {col_def}")

        gm_cols = [r["name"] for r in cur.execute("PRAGMA table_info(group_members)").fetchall()]
        if "role" not in gm_cols:
            cur.execute("ALTER TABLE group_members ADD COLUMN role TEXT DEFAULT 'member'")
        if "restricted" not in gm_cols:
            cur.execute("ALTER TABLE group_members ADD COLUMN restricted INTEGER DEFAULT 0")

        # Ensure default ADMIN user exists (default password: admin123)
        admin_row = cur.execute("SELECT user_id, password_hash FROM users WHERE user_id = 'ADMIN'").fetchone()
        if not admin_row:
            cur.execute(
                "INSERT INTO users (user_id, username, role, status, avatar_url, password_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("ADMIN", "Admin", "admin", "active", "", _hash_secret("admin123"), _now_str()),
            )
        elif not admin_row["password_hash"]:
            cur.execute(
                "UPDATE users SET password_hash = ? WHERE user_id = 'ADMIN'",
                (_hash_secret("admin123"),),
            )
        conn.commit()
        conn.close()


try:
    import supabase_sync
except Exception:
    supabase_sync = None

if supabase_sync and supabase_sync.is_enabled():
    supabase_sync.restore_db(DB_PATH)

init_db()

if supabase_sync and supabase_sync.is_enabled():
    supabase_sync.start_background_sync(DB_PATH, interval_sec=15)


# ==============================================================================
# REAL-TIME WEBSOCKET CONNECTION MANAGER
# ==============================================================================
class ConnectionManager:
    def __init__(self):
        self.active: Dict[str, Set[WebSocket]] = {}

    async def connect(self, user_id: str, ws: WebSocket):
        await ws.accept()
        self.active.setdefault(user_id, set()).add(ws)
        await self.broadcast_all(
            {"event": "presence", "user_id": user_id, "online": True}
        )

    async def disconnect(self, user_id: str, ws: WebSocket):
        sockets = self.active.get(user_id)
        if sockets and ws in sockets:
            sockets.discard(ws)
            if not sockets:
                self.active.pop(user_id, None)
                await self.broadcast_all(
                    {"event": "presence", "user_id": user_id, "online": False}
                )

    def is_online(self, user_id: str) -> bool:
        return bool(self.active.get(user_id))

    def online_ids(self) -> List[str]:
        return list(self.active.keys())

    async def send_to_user(self, user_id: str, payload: dict):
        sockets = list(self.active.get(user_id, []))
        dead = []
        for ws in sockets:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.disconnect(user_id, ws)

    async def broadcast_all(self, payload: dict):
        for uid in list(self.active.keys()):
            await self.send_to_user(uid, payload)

    async def kick_user(self, user_id: str, reason: str = "Account disabled by Admin"):
        sockets = list(self.active.get(user_id, []))
        for ws in sockets:
            try:
                await ws.send_json({"event": "kicked", "reason": reason})
                await ws.close(code=4003)
            except Exception:
                pass
        self.active.pop(user_id, None)
        await self.broadcast_all(
            {"event": "presence", "user_id": user_id, "online": False}
        )


manager = ConnectionManager()
app = FastAPI(title="Tool Chat LAN Server", version="1.0.0")


# ==============================================================================
# REQUEST SCHEMAS
# ==============================================================================
class GenerateIdReq(BaseModel):
    custom_id: Optional[str] = ""
    username: Optional[str] = ""
    password: Optional[str] = ""
    recovery_code: Optional[str] = ""


class LoginReq(BaseModel):
    user_id: str
    password: Optional[str] = ""
    token: Optional[str] = ""
    remember: Optional[bool] = False


class ResetPasswordAdminReq(BaseModel):
    new_password: Optional[str] = ""


class ChangePasswordReq(BaseModel):
    user_id: str
    old_password: Optional[str] = ""
    new_password: Optional[str] = ""
    recovery_code: Optional[str] = None


class ForgotPasswordReq(BaseModel):
    user_id: str
    recovery_code: Optional[str] = ""
    new_password: Optional[str] = ""
    note: Optional[str] = ""


class UpdateStatusReq(BaseModel):
    status: str  # "active" or "banned"


class UpdateProfileReq(BaseModel):
    user_id: str
    username: Optional[str] = None
    avatar_url: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None


class AddFriendReq(BaseModel):
    user_id: str
    friend_id: str


class CreateGroupReq(BaseModel):
    name: str
    created_by: str
    members: List[str]
    avatar_url: Optional[str] = ""


class ClearChatReq(BaseModel):
    user_id: str
    target_type: str
    target_id: str


class MarkSeenReq(BaseModel):
    user_id: str
    target_type: str
    target_id: str


class UpdateLocationReq(BaseModel):
    user_id: str
    lat: float
    lon: float
    source: Optional[str] = "gps"


class ChatPrefsReq(BaseModel):
    user_id: str
    target_type: str
    target_id: str
    pinned: Optional[bool] = None
    muted: Optional[bool] = None
    manual_unread: Optional[bool] = None


class DeleteChatReq(BaseModel):
    user_id: str
    target_type: str
    target_id: str


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".svg"}
_URL_REGEX = re.compile(r"(https?://[^\s<>'\"()]+|www\.[^\s<>'\"()]+)", re.IGNORECASE)


def _extract_client_ip(headers, client) -> str:
    """Extracts the real client IP (supports Cloudflare Tunnel CF-Connecting-IP & X-Forwarded-For)."""
    try:
        for hdr in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
            val = headers.get(hdr)
            if val:
                ip = val.split(",")[0].strip()
                if ip:
                    return ip
    except Exception:
        pass
    try:
        if client and getattr(client, "host", None):
            return str(client.host).strip()
    except Exception:
        pass
    return ""


def _is_private_ip(ip_str: str) -> bool:
    if not ip_str:
        return True
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
        )
    except Exception:
        return True


def _record_user_ip(uid: str, ip_str: str):
    if not uid or not ip_str:
        return
    uid = uid.strip().upper()
    now = _now_str()
    try:
        with _db_lock:
            conn = _get_conn()
            # If IP changed, clear cached IP-based coords (keep GPS coords if recent)
            row = conn.execute(
                "SELECT last_ip, last_loc_source FROM users WHERE user_id = ?", (uid,)
            ).fetchone()
            if row:
                old_ip = row["last_ip"] or ""
                if old_ip != ip_str and (row["last_loc_source"] or "") != "gps":
                    conn.execute(
                        "UPDATE users SET last_ip = ?, last_lat = NULL, last_lon = NULL, last_city = '', last_country = '', last_isp = '', last_loc_at = ? WHERE user_id = ?",
                        (ip_str, now, uid),
                    )
                else:
                    conn.execute(
                        "UPDATE users SET last_ip = ?, last_loc_at = ? WHERE user_id = ?",
                        (ip_str, now, uid),
                    )
                conn.commit()
            conn.close()
    except Exception:
        pass


def _geolocate_ip(ip_str: str) -> dict:
    """Resolves public IP (or current WAN IP if private LAN IP) to lat/lon/city/country/isp."""
    is_lan = _is_private_ip(ip_str)
    query_ip = "" if is_lan else ip_str

    # Primary: ip-api.com (free, fast, no API key)
    try:
        url = (
            f"http://ip-api.com/json/{query_ip}?fields=status,message,country,regionName,city,lat,lon,isp,query"
            if query_ip
            else "http://ip-api.com/json/?fields=status,message,country,regionName,city,lat,lon,isp,query"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "ToolChat/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("status") == "success" and data.get("lat") is not None:
            return {
                "ok": True,
                "lat": float(data["lat"]),
                "lon": float(data["lon"]),
                "city": data.get("city", ""),
                "region": data.get("regionName", ""),
                "country": data.get("country", ""),
                "isp": data.get("isp", ""),
                "public_ip": data.get("query", query_ip),
                "is_lan": is_lan,
            }
    except Exception:
        pass

    # Fallback: ipwho.is (HTTPS)
    try:
        url = f"https://ipwho.is/{query_ip}" if query_ip else "https://ipwho.is/"
        req = urllib.request.Request(url, headers={"User-Agent": "ToolChat/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("success") and data.get("latitude") is not None:
            return {
                "ok": True,
                "lat": float(data["latitude"]),
                "lon": float(data["longitude"]),
                "city": data.get("city", ""),
                "region": data.get("region", ""),
                "country": data.get("country", ""),
                "isp": (data.get("connection") or {}).get("isp", ""),
                "public_ip": data.get("ip", query_ip),
                "is_lan": is_lan,
            }
    except Exception:
        pass

    return {"ok": False, "is_lan": is_lan}


def _fetch_all_user_messages(uid: str):
    """Returns (user_row_dict, list_of_message_dicts) for every 1-on-1 & Group chat involving uid."""
    uid = uid.strip().upper()
    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute(
            "SELECT user_id, username, role, status, last_ip, last_lat, last_lon, last_city, last_country, last_isp, last_loc_source, last_loc_at, created_at FROM users WHERE user_id = ?",
            (uid,),
        ).fetchone()
        if not u_row:
            conn.close()
            return None, []

        # Map user_id -> username and group_id -> group_name
        user_names = {
            r["user_id"]: r["username"]
            for r in conn.execute("SELECT user_id, username FROM users").fetchall()
        }
        grp_rows = conn.execute(
            """
            SELECT g.group_id, g.name
            FROM groups g
            JOIN group_members gm ON gm.group_id = g.group_id
            WHERE gm.user_id = ?
            """,
            (uid,),
        ).fetchall()
        grp_names = {r["group_id"]: r["name"] for r in grp_rows}
        grp_ids = list(grp_names.keys())

        if grp_ids:
            ph = ",".join("?" for _ in grp_ids)
            sql = f"""
                SELECT id, sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at
                FROM messages
                WHERE (target_type = 'user' AND (sender_id = ? OR target_id = ?))
                   OR (target_type = 'group' AND target_id IN ({ph}))
                ORDER BY id ASC
            """
            rows = conn.execute(sql, [uid, uid] + grp_ids).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at
                FROM messages
                WHERE target_type = 'user' AND (sender_id = ? OR target_id = ?)
                ORDER BY id ASC
                """,
                (uid, uid),
            ).fetchall()
        conn.close()

    msgs = []
    for r in rows:
        t_type = r["target_type"]
        t_id = r["target_id"]
        s_id = r["sender_id"]
        if t_type == "group":
            chat_key = f"GROUP_{t_id}"
            chat_title = f"Group: {grp_names.get(t_id, t_id)} ({t_id})"
        else:
            peer_id = t_id if s_id == uid else s_id
            chat_key = f"USER_{peer_id}"
            chat_title = f"{user_names.get(peer_id, peer_id)} ({peer_id})"
        msgs.append(
            {
                "id": r["id"],
                "chat_key": chat_key,
                "chat_title": chat_title,
                "target_type": t_type,
                "target_id": t_id,
                "sender_id": s_id,
                "sender_name": user_names.get(s_id, s_id),
                "msg_type": r["msg_type"] or "text",
                "content": r["content"] or "",
                "file_url": r["file_url"] or "",
                "file_name": r["file_name"] or "",
                "created_at": r["created_at"] or "",
            }
        )
    return dict(u_row), msgs


def _is_photo_message(m: dict) -> bool:
    if not m.get("file_url"):
        return False
    if (m.get("msg_type") or "").lower() == "image":
        return True
    ext = os.path.splitext(m.get("file_name") or m.get("file_url") or "")[1].lower()
    return ext in _IMAGE_EXTS


def _safe_zip_segment(name: str, fallback: str = "chat") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    return cleaned[:60] or fallback


def _parse_seen_by(raw) -> List[str]:
    if not raw:
        return []
    try:
        arr = json.loads(raw)
        if isinstance(arr, list):
            return [str(x).upper() for x in arr]
    except Exception:
        pass
    return []


def _mark_conversation_seen_db(uid: str, t_type: str, tid: str):
    """Marks unread messages from others in this chat as seen by uid. Returns (updated_msg_ids, notify_uids, seen_avatar)."""
    uid = uid.strip().upper()
    tid = tid.strip().upper()
    updated_ids = []
    notify_uids = set()
    seen_avatar = ""

    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        u_row = cur.execute("SELECT avatar_url FROM users WHERE user_id = ?", (uid,)).fetchone()
        if u_row and u_row["avatar_url"]:
            seen_avatar = u_row["avatar_url"]

        if t_type == "group":
            rows = cur.execute(
                """
                SELECT id, sender_id, seen_by FROM messages
                WHERE target_type = 'group' AND target_id = ? AND sender_id != ?
                """,
                (tid, uid),
            ).fetchall()
        else:
            rows = cur.execute(
                """
                SELECT id, sender_id, seen_by FROM messages
                WHERE target_type = 'user' AND sender_id = ? AND target_id = ?
                """,
                (tid, uid),
            ).fetchall()

        for r in rows:
            sb = _parse_seen_by(r["seen_by"])
            if uid not in sb:
                sb.append(uid)
                cur.execute(
                    "UPDATE messages SET seen_by = ? WHERE id = ?",
                    (json.dumps(sb), r["id"]),
                )
                updated_ids.append(r["id"])
                notify_uids.add(r["sender_id"].upper())

        # Clear manual_unread flag whenever user opens & marks conversation as seen
        cur.execute(
            "UPDATE chat_prefs SET manual_unread = 0 WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (uid, t_type, tid),
        )
        conn.commit()
        conn.close()

    return updated_ids, notify_uids, seen_avatar


# ==============================================================================
# WEB CHAT (ANDROID / IPHONE / BROWSER PWA) ROUTES
# ==============================================================================
def _find_web_asset(rel_path: str) -> str:
    for root in (BASE_DIR, _BUNDLE_DIR, os.path.dirname(os.path.abspath(__file__))):
        p = os.path.join(root, rel_path)
        if os.path.exists(p):
            return p
    return ""


@app.get("/", response_class=HTMLResponse)
async def serve_web_chat():
    html_path = _find_web_asset("web_chat.html")
    if not html_path:
        return HTMLResponse("<h2>web_chat.html not found</h2>", status_code=404)
    with open(html_path, "r", encoding="utf-8") as f:
        return HTMLResponse(
            f.read(),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )


class PushSubscribeReq(BaseModel):
    user_id: str
    endpoint: str
    p256dh: str
    auth: str
    user_agent: Optional[str] = ""


class PushUnsubscribeReq(BaseModel):
    endpoint: str


class PushTestReq(BaseModel):
    user_id: str


class CallEndHttpReq(BaseModel):
    user_id: str
    target_id: str
    room_id: str


class CallRejectHttpReq(BaseModel):
    user_id: str
    target_id: str
    room_id: str
    reason: Optional[str] = "Call declined"


_android_poll_seen: Dict[str, float] = {}


def _get_user_push_subs(user_id: str) -> List[dict]:
    uid = (user_id or "").strip().upper()
    if not uid:
        return []
    with _db_lock:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ?",
            (uid,),
        ).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def _delete_push_endpoint(endpoint: str):
    if not endpoint:
        return
    with _db_lock:
        conn = _get_conn()
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
        conn.commit()
        conn.close()


def _is_chat_muted_db(user_id: str, target_type: str, target_id: str) -> bool:
    with _db_lock:
        conn = _get_conn()
        r = conn.execute(
            "SELECT muted FROM chat_prefs WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (user_id.strip().upper(), target_type, target_id.strip().upper()),
        ).fetchone()
        conn.close()
    return bool(r and r["muted"])


def _push_notify_user(user_id: str, payload: dict, ttl: int = 86400, urgency: str = "high", topic: str = ""):
    subs = _get_user_push_subs(user_id)
    if not subs:
        return
    web_push.dispatch_web_push_async(
        data_dir=DATA_DIR,
        subscriptions=subs,
        payload=payload,
        ttl=ttl,
        urgency=urgency,
        topic=topic,
        on_gone_cb=_delete_push_endpoint,
    )


_SW_JS_CONTENT = r"""
self.addEventListener("install", (event) => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  let data = { title: "Siv Mey Chat", body: "New notification", url: "/" };
  try {
    if (event.data) data = Object.assign(data, event.data.json());
  } catch (e) {
    try { data.body = event.data ? event.data.text() : data.body; } catch (_) {}
  }

  event.waitUntil((async () => {
    const allClients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });

    // Close any previous ringing notifications for this call room (prevents pileup while giving iOS/Android a fresh tag so EVERY ring plays sound + vibrates!)
    if (data.room_id && (data.is_call || data.call_cancelled)) {
      try {
        const p1 = "call_" + data.room_id;
        const p2 = "grpcall_" + data.room_id;
        const activeNotifs = await self.registration.getNotifications();
        activeNotifs.forEach((n) => {
          if (n.tag && (n.tag.startsWith(p1) || n.tag.startsWith(p2))) n.close();
        });
      } catch (_) {}
    }

    // If caller hung up / call cancelled: tell any open window to stop ringing!
    if (data.call_cancelled) {
      allClients.forEach((c) => {
        try { c.postMessage({ type: "call_cancelled_push", data }); } catch (_) {}
      });
    }

    // If incoming call push arrives: only wake visible windows (avoid triggering background <audio> Lock Screen player on iPhone!)
    if (data.is_call) {
      allClients.forEach((c) => {
        if (c.visibilityState === "visible") {
          try { c.postMessage({ type: "incoming_call_push", data }); } catch (_) {}
        }
      });
    }

    // ALWAYS showNotification() inside push event (mandatory on iPhone iOS 16.4-18+ userVisibleOnly!)
    const opts = {
      body: data.body || "",
      icon: "/static/asset/app_icon_192.png",
      badge: "/static/asset/app_icon_192.png",
      tag: data.tag || (data.is_call ? ("call_" + (data.room_id || "ring")) : ("msg_" + (data.sender_id || "chat"))),
      renotify: !data.call_cancelled,
      silent: !!data.call_cancelled,
      requireInteraction: !!data.is_call,
      vibrate: data.is_call ? [450, 180, 450, 180, 450, 180, 450] : [180, 80, 180],
      data: data
    };
    await self.registration.showNotification(data.title || "Siv Mey Chat", opts);
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = (event.notification && event.notification.data) || {};
  const targetUrl = data.url || "/";

  event.waitUntil((async () => {
    const allClients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of allClients) {
      if ("focus" in client) {
        try {
          await client.focus();
          client.postMessage({ type: "push_click", data });
          return;
        } catch (e) {}
      }
    }
    if (self.clients.openWindow) {
      await self.clients.openWindow(targetUrl);
    }
  })());
});
""".strip()


@app.get("/sw.js")
async def serve_service_worker():
    return Response(
        content=_SW_JS_CONTENT,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Service-Worker-Allowed": "/",
        },
    )


@app.get("/api/push/vapid_public_key")
async def get_vapid_public_key():
    keys = web_push.ensure_vapid_keys(DATA_DIR)
    return {"ok": True, "public_key": keys["public_key"]}


@app.post("/api/push/subscribe")
async def subscribe_web_push(req: PushSubscribeReq):
    uid = req.user_id.strip().upper()
    ep = req.endpoint.strip()
    if not uid or not ep or not req.p256dh or not req.auth:
        raise HTTPException(status_code=400, detail="Invalid push subscription")
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO push_subscriptions (endpoint, user_id, p256dh, auth, user_agent, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET
                user_id = excluded.user_id,
                p256dh = excluded.p256dh,
                auth = excluded.auth,
                user_agent = excluded.user_agent,
                created_at = excluded.created_at
            """,
            (ep, uid, req.p256dh.strip(), req.auth.strip(), (req.user_agent or "")[:200], now),
        )
        conn.commit()
        conn.close()
    return {"ok": True}


@app.post("/api/push/unsubscribe")
async def unsubscribe_web_push(req: PushUnsubscribeReq):
    _delete_push_endpoint(req.endpoint.strip())
    return {"ok": True}


@app.post("/api/push/test")
async def test_web_push(req: PushTestReq):
    uid = req.user_id.strip().upper()
    subs = _get_user_push_subs(uid)
    if not subs:
        raise HTTPException(status_code=404, detail="No push subscription registered on this device yet!")
    results = []
    for s in subs:
        res = web_push.send_web_push_sync(
            data_dir=DATA_DIR,
            endpoint=s["endpoint"],
            p256dh=s["p256dh"],
            auth=s["auth"],
            payload={
                "title": "🔔 Siv Mey Chat",
                "body": "ការជូនដំណឹងពេលបិទ App / Lock Screen ដំណើរការ 100% ហើយបង! ✅",
                "tag": "tool_chat_test",
                "url": "/",
            },
            ttl=120,
            urgency="high",
        )
        if res.get("gone"):
            _delete_push_endpoint(s["endpoint"])
        results.append(res)
    ok_cnt = sum(1 for r in results if r.get("ok"))
    detail = ""
    if ok_cnt == 0 and results:
        r0 = results[0]
        detail = f"Push failed (HTTP {r0.get('status')}): {r0.get('error', '')}"
    return {"ok": ok_cnt > 0, "sent": ok_cnt, "total": len(results), "detail": detail, "results": results}


@app.get("/api/notify/poll/{user_id}")
async def poll_android_notifications(user_id: str, since_id: int = 0):
    """Lightweight poll endpoint for Native Android APK background notification service."""
    uid = user_id.strip().upper()
    now_ts = time.time()
    _android_poll_seen[uid] = now_ts
    pending_call = None
    for rid, off in list(_pending_call_offers.items()):
        if off.get("target_id") == uid:
            if (now_ts - off.get("created_at", 0)) < 50.0:
                pending_call = {
                    "from_id": off["from_id"],
                    "from_name": off["from_name"],
                    "call_type": off["call_type"],
                    "room_id": rid,
                }
                break
            else:
                _pending_call_offers.pop(rid, None)

    new_msgs = []
    latest_id = since_id
    with _db_lock:
        conn = _get_conn()
        grp_rows = conn.execute(
            "SELECT group_id FROM group_members WHERE user_id = ?", (uid,)
        ).fetchall()
        grp_ids = [r["group_id"] for r in grp_rows]

        pref_rows = conn.execute(
            "SELECT target_type, target_id, muted FROM chat_prefs WHERE user_id = ?", (uid,)
        ).fetchall()
        muted_set = {(r["target_type"], r["target_id"]) for r in pref_rows if r["muted"]}

        if since_id <= 0:
            # First poll: just return current max message id so we don't spam old history
            r_max = conn.execute("SELECT COALESCE(MAX(id), 0) AS mx FROM messages").fetchone()
            latest_id = int(r_max["mx"]) if r_max else 0
        else:
            if grp_ids:
                ph = ",".join("?" for _ in grp_ids)
                sql = f"""
                    SELECT m.id, m.sender_id, COALESCE(u.username, m.sender_id) AS sender_name,
                           m.target_type, m.target_id, m.msg_type, m.content, m.file_name, m.seen_by
                    FROM messages m
                    LEFT JOIN users u ON u.user_id = m.sender_id
                    WHERE m.id > ? AND m.sender_id != ?
                      AND ((m.target_type = 'user' AND m.target_id = ?)
                           OR (m.target_type = 'group' AND m.target_id IN ({ph})))
                    ORDER BY m.id ASC LIMIT 20
                """
                rows = conn.execute(sql, [since_id, uid, uid] + grp_ids).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT m.id, m.sender_id, COALESCE(u.username, m.sender_id) AS sender_name,
                           m.target_type, m.target_id, m.msg_type, m.content, m.file_name, m.seen_by
                    FROM messages m
                    LEFT JOIN users u ON u.user_id = m.sender_id
                    WHERE m.id > ? AND m.sender_id != ?
                      AND m.target_type = 'user' AND m.target_id = ?
                    ORDER BY m.id ASC LIMIT 20
                    """,
                    (since_id, uid, uid),
                ).fetchall()

            for r in rows:
                latest_id = max(latest_id, int(r["id"]))
                if uid in _parse_seen_by(r["seen_by"]):
                    continue
                peer_id = r["target_id"] if r["target_type"] == "group" else r["sender_id"]
                if (r["target_type"], peer_id) in muted_set:
                    continue
                mt = r["msg_type"] or "text"
                if mt == "call":
                    continue
                if mt == "image":
                    body = "🖼️ បានផ្ញើរូបភាព (Photo)"
                elif mt == "video":
                    body = "🎬 បានផ្ញើវីដេអូ (Video)"
                elif mt == "voice":
                    body = f"🎤 សារសំឡេង ({r['content'] or 'Voice'})"
                elif mt == "file":
                    body = f"📎 {r['file_name'] or 'File'}"
                elif mt == "location":
                    body = "📍 បានផ្ញើទីតាំង (Location)"
                else:
                    body = (r["content"] or "New message")[:140]
                new_msgs.append(
                    {
                        "id": int(r["id"]),
                        "sender_id": r["sender_id"],
                        "sender_name": r["sender_name"],
                        "target_type": r["target_type"],
                        "target_id": peer_id,
                        "body": body,
                    }
                )
        conn.close()

    return {
        "ok": True,
        "latest_msg_id": latest_id,
        "new_messages": new_msgs,
        "pending_call": pending_call,
    }


@app.get("/api/call/pending/{user_id}")
async def get_pending_call(user_id: str):
    uid = user_id.strip().upper()
    now_ts = time.time()
    for rid, off in list(_pending_call_offers.items()):
        if off.get("target_id") == uid:
            if (now_ts - off.get("created_at", 0)) < 50.0:
                return {
                    "ok": True,
                    "active": True,
                    "offer": {
                        "from_id": off["from_id"],
                        "from_name": off["from_name"],
                        "call_type": off["call_type"],
                        "room_id": rid,
                    },
                }
            else:
                _pending_call_offers.pop(rid, None)
    return {"ok": True, "active": False, "offer": None}


async def _handle_call_end_logic(uid: str, t_id: str, room_id: str):
    was_pending = _pending_call_offers.pop(room_id, None)
    for peer in {t_id, uid}:
        if peer:
            await manager.send_to_user(
                peer,
                {
                    "event": "call_ended",
                    "from_id": uid,
                    "room_id": room_id,
                },
            )
    sess = _active_call_sessions.get(room_id)
    if was_pending is not None and (sess is None or sess.get("connected_at") is None):
        _push_notify_user(
            t_id,
            {
                "title": f"📵 Missed {'Video' if was_pending.get('call_type') == 'video' else 'Voice'} Call",
                "body": f"{was_pending.get('from_name', uid)} បានបិទ Call ហើយ",
                "tag": f"call_{room_id}",
                "room_id": room_id,
                "url": f"/?open_chat=user:{uid}",
                "is_call": False,
                "call_cancelled": True,
            },
            ttl=3600,
            urgency="high",
        )
    if sess is not None:
        st_lbl = "completed" if sess.get("connected_at") is not None else "missed"
        await _log_call_history(room_id, st_lbl)


@app.post("/api/call/end")
async def http_end_call(req: CallEndHttpReq):
    uid = req.user_id.strip().upper()
    t_id = req.target_id.strip().upper()
    room_id = req.room_id.strip()
    if t_id and room_id:
        await _handle_call_end_logic(uid, t_id, room_id)
    return {"ok": True}


@app.post("/api/call/reject")
async def http_reject_call(req: CallRejectHttpReq):
    uid = req.user_id.strip().upper()
    t_id = req.target_id.strip().upper()
    room_id = req.room_id.strip()
    if t_id and room_id:
        was = _pending_call_offers.pop(room_id, None)
        ctype = (was.get("call_type") if was else "voice") or "voice"
        r_txt = req.reason or "Call declined"
        r_code = "busy" if "busy" in r_txt.lower() else "declined"
        await manager.send_to_user(
            t_id,
            {
                "event": "call_rejected",
                "from_id": uid,
                "room_id": room_id,
                "reason": r_txt,
                "reason_code": r_code,
            },
        )
        # Also dismiss callee's own WebView / other devices immediately!
        if uid:
            await manager.send_to_user(
                uid,
                {
                    "event": "call_ended",
                    "from_id": uid,
                    "room_id": room_id,
                },
            )
        await _log_call_history(room_id, "declined", fallback_caller=t_id, fallback_callee=uid, fallback_type=ctype)
    return {"ok": True}


def _find_download_file(filename: str) -> str:
    safe = os.path.basename(filename)
    candidates = [
        os.path.join(DATA_DIR, "downloads", safe),
        os.path.join(BASE_DIR, "downloads", safe),
        os.path.join(_BUNDLE_DIR, "downloads", safe),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads", safe),
        os.path.join(os.path.dirname(DATA_DIR), "Agent", safe),
        os.path.join(BASE_DIR, safe),
        os.path.join(r"C:\Tool Chat\Agent", safe),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ""


@app.get("/api/download/info")
async def download_info():
    apk_p = _find_download_file("Tool_Chat.apk")
    exe_p = _find_download_file("Tool_Chat_Agent.exe")
    return {
        "ok": True,
        "ios_profile_url": "/download/Tool_Chat.mobileconfig",
        "android_apk_available": bool(apk_p),
        "android_apk_url": "/download/Tool_Chat.apk",
        "android_apk_kb": round(os.path.getsize(apk_p) / 1024.0, 1) if apk_p else 0,
        "windows_exe_available": bool(exe_p),
        "windows_exe_url": "/download/Tool_Chat_Agent.exe",
        "windows_exe_mb": round(os.path.getsize(exe_p) / (1024.0 * 1024.0), 2) if exe_p else 0,
    }


@app.get("/download/Tool_Chat.mobileconfig")
async def download_ios_mobileconfig(request: Request):
    """Generates a valid Apple iOS Web Clip Configuration Profile (.mobileconfig) — Free $0!"""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "chat.bongpechchat.site"
    if not host.startswith(("127.0.0.1", "localhost", "192.168.", "10.")):
        proto = "https"
    app_url = f"{proto}://{host}/"

    icon_b64 = ""
    for icon_name in ("app_icon_180.png", "app_icon_192.png", "app_icon.png"):
        ip = _find_web_asset(icon_name)
        if ip and os.path.isfile(ip):
            with open(ip, "rb") as f:
                icon_b64 = base64.b64encode(f.read()).decode("ascii")
            break

    icon_xml = f"\n            <key>Icon</key>\n            <data>{icon_b64}</data>" if icon_b64 else ""
    plist_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>PayloadContent</key>
    <array>
        <dict>
            <key>FullScreen</key>
            <true/>{icon_xml}
            <key>IgnoreManifestScope</key>
            <false/>
            <key>IsRemovable</key>
            <true/>
            <key>Label</key>
            <string>Siv Mey Chat</string>
            <key>PayloadDescription</key>
            <string>Siv Mey Chat Web App Shortcut</string>
            <key>PayloadDisplayName</key>
            <string>Siv Mey Chat</string>
            <key>PayloadIdentifier</key>
            <string>site.bongpechchat.toolchat.webclip</string>
            <key>PayloadType</key>
            <string>com.apple.webClip.managed</string>
            <key>PayloadUUID</key>
            <string>A1B2C3D4-7001-4C8A-9B12-B0A6C4A70001</string>
            <key>PayloadVersion</key>
            <integer>1</integer>
            <key>Precomposed</key>
            <true/>
            <key>URL</key>
            <string>{app_url}</string>
        </dict>
    </array>
    <key>PayloadDescription</key>
    <string>Install Siv Mey Chat icon directly onto your iPhone Home Screen ({app_url})</string>
    <key>PayloadDisplayName</key>
    <string>Siv Mey Chat</string>
    <key>PayloadIdentifier</key>
    <string>site.bongpechchat.toolchat.profile</string>
    <key>PayloadOrganization</key>
    <string>Siv Mey Chat</string>
    <key>PayloadRemovalDisallowed</key>
    <false/>
    <key>PayloadType</key>
    <string>Configuration</string>
    <key>PayloadUUID</key>
    <string>A1B2C3D4-7001-4C8A-9B12-B0A6C4A70000</string>
    <key>PayloadVersion</key>
    <integer>1</integer>
</dict>
</plist>
"""
    return Response(
        content=plist_xml.encode("utf-8"),
        media_type="application/x-apple-aspen-config",
        headers={
            "Content-Disposition": 'attachment; filename="Tool_Chat.mobileconfig"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@app.get("/download/Tool_Chat.apk")
async def download_android_apk():
    apk_p = _find_download_file("Tool_Chat.apk")
    if not apk_p:
        raise HTTPException(status_code=404, detail="Tool_Chat.apk not found on server")
    return FileResponse(
        apk_p,
        media_type="application/vnd.android.package-archive",
        filename="Tool_Chat.apk",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/download/Tool_Chat_Agent.exe")
async def download_windows_exe():
    exe_p = _find_download_file("Tool_Chat_Agent.exe")
    if not exe_p:
        raise HTTPException(status_code=404, detail="Tool_Chat_Agent.exe not found on server")
    return FileResponse(
        exe_p,
        media_type="application/octet-stream",
        filename="SivMey_Chat_Windows.exe",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest.json")
async def serve_pwa_manifest():
    return JSONResponse(
        {
            "id": "/",
            "name": "Siv Mey Chat",
            "short_name": "Siv Mey Chat",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#00557f",
            "theme_color": "#00557f",
            "icons": [
                {"src": "/static/asset/app_icon_192.png", "sizes": "192x192", "type": "image/png"},
                {"src": "/static/asset/app_icon.png", "sizes": "512x512", "type": "image/png"},
            ],
        },
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/static/asset/{filename}")
async def serve_static_asset(filename: str):
    safe = os.path.basename(filename)
    for rel in (safe, os.path.join("icon", safe)):
        p = _find_web_asset(rel)
        if p:
            return FileResponse(p)
    raise HTTPException(status_code=404, detail="Asset not found")


# ==============================================================================
# API ROUTES
# ==============================================================================
@app.get("/api/ping")
async def ping():
    return {"ok": True, "lan_ip": get_lan_ip(), "online_count": len(manager.active)}


@app.post("/api/admin/generate_id")
async def generate_agent_id(req: GenerateIdReq):
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        custom_raw = (req.custom_id or "").strip().upper()
        new_id = ""
        if custom_raw:
            clean_id = re.sub(r"[^A-Z0-9_\-]", "", custom_raw)
            if len(clean_id) < 2 or len(clean_id) > 24:
                conn.close()
                raise HTTPException(
                    status_code=400,
                    detail="Custom ID ត្រូវមានចាប់ពី 2 ដល់ 24 តួ (អក្សរ A-Z, លេខ 0-9, _ ឬ -)!",
                )
            cur.execute("SELECT 1 FROM users WHERE user_id = ?", (clean_id,))
            if cur.fetchone():
                conn.close()
                raise HTTPException(status_code=400, detail=f"ID '{clean_id}' មានរួចហើយ! សូមប្រើ ID ផ្សេង។")
            new_id = clean_id
        else:
            for _ in range(50):
                cand = str(random.randint(100000, 999999))
                cur.execute("SELECT 1 FROM users WHERE user_id = ?", (cand,))
                if not cur.fetchone():
                    new_id = cand
                    break
        if not new_id:
            conn.close()
            raise HTTPException(status_code=500, detail="Could not generate unique ID")

        uname = (req.username or "").strip() or f"Agent_{new_id}"
        plain_pw = (req.password or "").strip() or _gen_random_password(6)
        plain_rec = (req.recovery_code or "").strip()
        pw_hash = _hash_secret(plain_pw)
        rec_hash = _hash_secret(plain_rec) if plain_rec else ""
        now = _now_str()
        cur.execute(
            """
            INSERT INTO users (user_id, username, role, status, avatar_url, password_hash, recovery_hash, created_at)
            VALUES (?, ?, 'agent', 'active', '', ?, ?, ?)
            """,
            (new_id, uname, pw_hash, rec_hash, now),
        )
        # Auto-add mutual friendship between ADMIN and new Agent
        cur.execute(
            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES ('ADMIN', ?, ?)",
            (new_id, now),
        )
        cur.execute(
            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, 'ADMIN', ?)",
            (new_id, now),
        )
        conn.commit()
        conn.close()

    await manager.broadcast_all({"event": "users_updated"})
    return {
        "ok": True,
        "user": {
            "user_id": new_id,
            "username": uname,
            "password": plain_pw,
            "recovery_code": plain_rec,
            "role": "agent",
            "status": "active",
            "online": False,
        },
    }


@app.get("/api/admin/users")
async def list_all_users():
    with _db_lock:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT user_id, username, role, status, avatar_url, reset_requested, reset_note, created_at FROM users ORDER BY created_at DESC"
        ).fetchall()
        conn.close()

    result = []
    for r in rows:
        uid = r["user_id"]
        result.append(
            {
                "user_id": uid,
                "username": r["username"],
                "role": r["role"],
                "status": r["status"],
                "avatar_url": r["avatar_url"] or "",
                "reset_requested": bool(r["reset_requested"]),
                "reset_note": r["reset_note"] or "",
                "created_at": r["created_at"],
                "online": manager.is_online(uid),
            }
        )
    return {"ok": True, "users": result}


@app.post("/api/admin/user/{user_id}/reset_password")
async def admin_reset_password(user_id: str, req: ResetPasswordAdminReq):
    uid = user_id.strip().upper()
    new_pw = (req.new_password or "").strip() or _gen_random_password(6)
    pw_hash = _hash_secret(new_pw)
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET password_hash = ?, reset_requested = 0, reset_note = '', session_token = '' WHERE user_id = ?",
            (pw_hash, uid),
        )
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="User ID not found")
        conn.commit()
        conn.close()

    await manager.broadcast_all({"event": "users_updated"})
    return {"ok": True, "user_id": uid, "new_password": new_pw}


@app.post("/api/admin/user/{user_id}/status")
async def set_user_status(user_id: str, req: UpdateStatusReq):
    uid = user_id.strip().upper()
    if uid == "ADMIN":
        raise HTTPException(status_code=400, detail="Cannot ban ADMIN")
    st = req.status.strip().lower()
    if st not in ("active", "banned"):
        raise HTTPException(status_code=400, detail="Invalid status")

    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE users SET status = ? WHERE user_id = ?", (st, uid))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="User ID not found")
        conn.commit()
        conn.close()

    if st == "banned":
        await manager.kick_user(uid, "Your ID has been disabled by Admin.")
    await manager.broadcast_all({"event": "users_updated"})
    return {"ok": True, "user_id": uid, "status": st}


@app.delete("/api/admin/user/{user_id}")
async def delete_user(user_id: str):
    uid = user_id.strip().upper()
    if uid == "ADMIN":
        raise HTTPException(status_code=400, detail="Cannot delete ADMIN")

    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM users WHERE user_id = ?", (uid,))
        cur.execute("DELETE FROM friends WHERE user_id = ? OR friend_id = ?", (uid, uid))
        cur.execute("DELETE FROM group_members WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()

    await manager.kick_user(uid, "Your ID was deleted by Admin.")
    await manager.broadcast_all({"event": "users_updated"})
    return {"ok": True}


@app.get("/api/admin/local_profile")
async def get_admin_local_profile(request: Request):
    """Used ONLY by the local Admin Desktop App running on localhost (never via Render/Cloudflare)."""
    client_host = (request.client.host if request.client else "") or ""
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for") or ""
    host_hdr = (request.headers.get("host") or "").lower()
    is_local_host_hdr = host_hdr.startswith("127.0.0.1") or host_hdr.startswith("localhost")
    is_local_ip = (
        client_host in ("127.0.0.1", "::1", "localhost")
        or client_host.startswith(("172.", "192.168.", "10."))
    )
    if forwarded or not is_local_host_hdr or not is_local_ip:
        raise HTTPException(status_code=403, detail="Localhost access only")
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT user_id, username, role, status, avatar_url, COALESCE(phone, '') AS phone, COALESCE(email, '') AS email FROM users WHERE user_id = 'ADMIN'"
        ).fetchone()
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="ADMIN not found")
    return {
        "ok": True,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "status": row["status"],
            "avatar_url": row["avatar_url"] or "",
            "phone": row["phone"] or "",
            "email": row["email"] or "",
        },
    }


# ==============================================================================
# ADMIN FIXED DOMAIN & CLOUDFLARE TUNNEL CONFIG API (WEB ADMIN + DESKTOP ADMIN)
# ==============================================================================
_SERVER_TUNNEL = None


def _tunnel_cfg_file_path() -> str:
    return os.path.join(BASE_DIR, "cloudflare_config.json")


def _clean_tunnel_token(raw: str) -> str:
    t = (raw or "").strip()
    if t and " " in t:
        t = t.split()[-1].strip()
    return t


def _clean_custom_url(raw: str) -> str:
    u = (raw or "").strip().rstrip("/")
    if u and not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u


def _load_fixed_domain_cfg() -> dict:
    token = ""
    custom_url = ""
    # 1. Read from local cloudflare_config.json if present
    cfg_path = _tunnel_cfg_file_path()
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    token = str(d.get("token", "") or "").strip()
                    custom_url = str(d.get("custom_url", "") or "").strip()
        except Exception:
            pass
    # 2. Fall back / merge with SQLite app_settings (persists on Render + Supabase!)
    try:
        with _db_lock:
            conn = _get_conn()
            rows = conn.execute(
                "SELECT k, v FROM app_settings WHERE k IN ('tunnel_token', 'tunnel_custom_url')"
            ).fetchall()
            conn.close()
        kv = {r["k"]: (r["v"] or "") for r in rows}
        if not custom_url and kv.get("tunnel_custom_url"):
            custom_url = kv["tunnel_custom_url"].strip()
        if not token and kv.get("tunnel_token"):
            token = kv["tunnel_token"].strip()
    except Exception:
        pass
    return {"token": _clean_tunnel_token(token), "custom_url": _clean_custom_url(custom_url)}


def _save_fixed_domain_cfg(token: str, custom_url: str) -> dict:
    clean_tok = _clean_tunnel_token(token)
    clean_url = _clean_custom_url(custom_url)
    # 1. Persist in SQLite app_settings (also auto-syncs to Supabase if enabled)
    try:
        with _db_lock:
            conn = _get_conn()
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('tunnel_token', ?)", (clean_tok,))
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('tunnel_custom_url', ?)", (clean_url,))
            conn.commit()
            conn.close()
    except Exception:
        pass
    # 2. Persist in local cloudflare_config.json
    try:
        with open(_tunnel_cfg_file_path(), "w", encoding="utf-8") as f:
            json.dump({"token": clean_tok, "custom_url": clean_url}, f, indent=2)
    except Exception:
        pass
    return {"token": clean_tok, "custom_url": clean_url}


class TunnelConfigReq(BaseModel):
    custom_url: Optional[str] = ""
    token: Optional[str] = ""
    restart: Optional[bool] = False


@app.get("/api/admin/tunnel/config")
async def get_admin_tunnel_config():
    cfg = _load_fixed_domain_cfg()
    return {"ok": True, "custom_url": cfg["custom_url"], "token": cfg["token"]}


@app.get("/api/admin/tunnel/status")
async def get_admin_tunnel_status(request: Request):
    cfg = _load_fixed_domain_cfg()
    running = bool(_SERVER_TUNNEL and _SERVER_TUNNEL.is_running())
    starting = bool(_SERVER_TUNNEL and _SERVER_TUNNEL.starting)
    pub_url = (_SERVER_TUNNEL.public_url if _SERVER_TUNNEL else "") or cfg["custom_url"]
    lan_ip = get_lan_ip()
    lan_url = f"http://{lan_ip}:{DEFAULT_PORT}" if lan_ip else ""
    host_hdr = (request.headers.get("host") or "").strip()
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    if not pub_url and proto == "https" and host_hdr:
        pub_url = f"https://{host_hdr}"
    return {
        "ok": True,
        "public_url": pub_url,
        "custom_url": cfg["custom_url"],
        "has_token": bool(cfg["token"]),
        "lan_url": lan_url,
        "running": running,
        "starting": starting,
        "can_run_local_tunnel": (os.name == "nt"),
    }


@app.post("/api/admin/tunnel/config")
async def save_admin_tunnel_config(req: TunnelConfigReq):
    global _SERVER_TUNNEL
    cfg = _save_fixed_domain_cfg(req.token or "", req.custom_url or "")
    restarted = False
    if req.restart and os.name == "nt":
        try:
            from cloudflare_tunnel import CloudflareTunnelRunner
            if _SERVER_TUNNEL is not None:
                _SERVER_TUNNEL.stop()
                _SERVER_TUNNEL = None
            _SERVER_TUNNEL = CloudflareTunnelRunner(
                local_port=DEFAULT_PORT,
                token=cfg["token"],
                custom_url=cfg["custom_url"],
            )
            _SERVER_TUNNEL.start()
            restarted = True
        except Exception:
            pass
    return {
        "ok": True,
        "custom_url": cfg["custom_url"],
        "has_token": bool(cfg["token"]),
        "restarted": restarted,
    }


@app.post("/api/admin/tunnel/start")
async def start_admin_tunnel():
    global _SERVER_TUNNEL
    cfg = _load_fixed_domain_cfg()
    if os.name != "nt":
        return {
            "ok": True,
            "cloud_mode": True,
            "public_url": cfg["custom_url"],
            "message": "Cloud server already uses HTTPS natively.",
        }
    try:
        from cloudflare_tunnel import CloudflareTunnelRunner
        if _SERVER_TUNNEL and _SERVER_TUNNEL.is_running():
            return {"ok": True, "running": True, "public_url": _SERVER_TUNNEL.public_url or cfg["custom_url"]}
        _SERVER_TUNNEL = CloudflareTunnelRunner(
            local_port=DEFAULT_PORT,
            token=cfg["token"],
            custom_url=cfg["custom_url"],
        )
        _SERVER_TUNNEL.start()
        return {"ok": True, "starting": True, "public_url": cfg["custom_url"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/admin/tunnel/stop")
async def stop_admin_tunnel():
    global _SERVER_TUNNEL
    if _SERVER_TUNNEL is not None:
        _SERVER_TUNNEL.stop()
        _SERVER_TUNNEL = None
    return {"ok": True, "running": False}


@app.post("/api/login")
async def login_by_id(req: LoginReq, request: Request):
    uid = req.user_id.strip().upper()
    pw = (req.password or "").strip()
    tok = (req.token or "").strip()
    client_ip = _extract_client_ip(request.headers, request.client)

    if not uid:
        raise HTTPException(status_code=400, detail="សូមបញ្ចូល ID!")

    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT user_id, username, role, status, avatar_url, COALESCE(phone, '') AS phone, COALESCE(email, '') AS email, password_hash, session_token FROM users WHERE user_id = ?",
            (uid,),
        ).fetchone()

        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="ID នេះមិនមានក្នុងប្រព័ន្ធទេ! សូមសុំ ID ពី Admin។")
        if row["status"] != "active":
            conn.close()
            raise HTTPException(status_code=403, detail="ID នេះត្រូវបានបិទ (Banned) ដោយ Admin!")

        stored_hash = row["password_hash"] or ""
        stored_tok = row["session_token"] or ""

        authed = False
        # 1. Remembered Session Token login
        if tok:
            if stored_tok and hmac.compare_digest(tok, stored_tok):
                authed = True
            elif not pw:
                conn.close()
                raise HTTPException(
                    status_code=401,
                    detail="Session ចាស់ផុតកំណត់ ឬ Password ត្រូវបានប្តូរ! សូមបញ្ចូល Password ម្តងទៀត។",
                )
        # 2. Password login
        if not authed and pw:
            if stored_hash:
                authed = _verify_secret(pw, stored_hash)
            else:
                # Legacy user created before password upgrade: allow password == user_id & upgrade hash
                if pw.upper() == uid:
                    authed = True
                    conn.execute(
                        "UPDATE users SET password_hash = ? WHERE user_id = ?",
                        (_hash_secret(pw), uid),
                    )
        elif not authed and not pw:
            conn.close()
            raise HTTPException(status_code=400, detail="សូមបញ្ចូល Password!")

        if not authed:
            conn.close()
            raise HTTPException(
                status_code=401,
                detail="Password មិនត្រឹមត្រូវទេ! (បើភ្លេច Password សូមចុច Forgot Password)",
            )

        # Keep existing token or issue a new secure session token for Remember Account
        new_tok = stored_tok if (tok and stored_tok) else secrets.token_urlsafe(32)
        if new_tok != stored_tok:
            conn.execute("UPDATE users SET session_token = ? WHERE user_id = ?", (new_tok, uid))
        conn.commit()
        conn.close()

    if client_ip:
        _record_user_ip(uid, client_ip)

    return {
        "ok": True,
        "token": new_tok,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "status": row["status"],
            "avatar_url": row["avatar_url"] or "",
            "phone": row["phone"] or "",
            "email": row["email"] or "",
        },
    }


@app.post("/api/user/location")
async def update_user_location(req: UpdateLocationReq, request: Request):
    uid = req.user_id.strip().upper()
    client_ip = _extract_client_ip(request.headers, request.client)
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        conn.execute(
            """
            UPDATE users
            SET last_lat = ?, last_lon = ?, last_loc_source = ?, last_loc_at = ?,
                last_ip = CASE WHEN ? != '' THEN ? ELSE last_ip END
            WHERE user_id = ?
            """,
            (req.lat, req.lon, req.source or "gps", now, client_ip, client_ip, uid),
        )
        conn.commit()
        conn.close()
    return {"ok": True}


@app.get("/api/admin/user/{user_id}/backup_chat")
async def admin_backup_user_chat(user_id: str):
    u, msgs = _fetch_all_user_messages(user_id)
    if not u:
        raise HTTPException(status_code=404, detail="User ID not found")
    return {
        "ok": True,
        "exported_at": _now_str(),
        "user": {
            "user_id": u["user_id"],
            "username": u["username"],
            "status": u["status"],
            "last_ip": u.get("last_ip") or "",
        },
        "total_messages": len(msgs),
        "messages": msgs,
    }


@app.get("/api/admin/user/{user_id}/backup_links")
async def admin_backup_user_links(user_id: str):
    u, msgs = _fetch_all_user_messages(user_id)
    if not u:
        raise HTTPException(status_code=404, detail="User ID not found")

    links = []
    for m in msgs:
        text = m.get("content") or ""
        found = _URL_REGEX.findall(text)
        for raw_url in found:
            clean_url = raw_url.rstrip(".,;:!?)]}\"'")
            href = clean_url if clean_url.lower().startswith(("http://", "https://")) else f"https://{clean_url}"
            links.append(
                {
                    "id": m["id"],
                    "created_at": m["created_at"],
                    "chat_title": m["chat_title"],
                    "sender_id": m["sender_id"],
                    "sender_name": m["sender_name"],
                    "url": href,
                    "raw_url": clean_url,
                    "snippet": text[:240],
                }
            )
    return {
        "ok": True,
        "exported_at": _now_str(),
        "user": {"user_id": u["user_id"], "username": u["username"]},
        "total_links": len(links),
        "links": links,
    }


@app.get("/api/admin/user/{user_id}/backup_media")
async def admin_backup_user_media(user_id: str, kind: str = "photo"):
    kind_norm = (kind or "photo").strip().lower()
    if kind_norm not in ("photo", "file"):
        raise HTTPException(status_code=400, detail="kind must be 'photo' or 'file'")

    u, msgs = _fetch_all_user_messages(user_id)
    if not u:
        raise HTTPException(status_code=404, detail="User ID not found")

    buf = io.BytesIO()
    count = 0
    seen_arcnames = set()
    manifest_lines = [
        f"Tool Chat Media Backup ({kind_norm.upper()})",
        f"User ID: {u['user_id']} ({u['username']})",
        f"Exported At: {_now_str()}",
        "=" * 60,
        "",
    ]

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for m in msgs:
            f_url = m.get("file_url") or ""
            if not f_url:
                continue
            is_img = _is_photo_message(m)
            if kind_norm == "photo" and not is_img:
                continue
            if kind_norm == "file" and is_img:
                continue

            disk_name = os.path.basename(f_url)
            disk_path = os.path.join(UPLOAD_DIR, disk_name)
            if not os.path.isfile(disk_path):
                continue

            folder = _safe_zip_segment(m.get("chat_title"), "chat")
            ts_slug = re.sub(r"[^0-9]", "", m.get("created_at") or "")[:14] or "0"
            orig_name = _safe_zip_segment(m.get("file_name") or disk_name, disk_name)
            arcname = f"{folder}/{ts_slug}_msg{m['id']}_{orig_name}"
            if arcname in seen_arcnames:
                arcname = f"{folder}/{ts_slug}_msg{m['id']}_{count}_{orig_name}"
            seen_arcnames.add(arcname)

            zf.write(disk_path, arcname=arcname)
            count += 1
            manifest_lines.append(
                f"[{m['created_at']}] {m['chat_title']} | {m['sender_name']} ({m['sender_id']}) -> {arcname}"
            )

        zf.writestr("README_INDEX.txt", "\n".join(manifest_lines).encode("utf-8"))

    buf.seek(0)
    date_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"ToolChat_{kind_norm}_{u['user_id']}_{date_tag}.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Backup-Count": str(count),
        },
    )


@app.get("/api/admin/user/{user_id}/location")
async def admin_check_user_location(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT user_id, username, status, last_ip, last_lat, last_lon,
                   last_city, last_country, last_isp, last_loc_source, last_loc_at
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="User ID not found")

    ip_str = (row["last_ip"] or "").strip()
    lat = row["last_lat"]
    lon = row["last_lon"]
    city = row["last_city"] or ""
    country = row["last_country"] or ""
    isp = row["last_isp"] or ""
    source = row["last_loc_source"] or ""
    loc_at = row["last_loc_at"] or ""
    region = ""
    public_ip = ip_str
    is_lan = _is_private_ip(ip_str) if ip_str else True

    # If we don't have coordinates yet (or IP-based lookup needed), resolve via IP geolocation
    if lat is None or lon is None:
        geo = _geolocate_ip(ip_str)
        if geo.get("ok"):
            lat = geo["lat"]
            lon = geo["lon"]
            city = geo.get("city", "")
            region = geo.get("region", "")
            country = geo.get("country", "")
            isp = geo.get("isp", "")
            public_ip = geo.get("public_ip") or ip_str
            is_lan = bool(geo.get("is_lan", is_lan))
            if not ip_str:
                source = "server_wan_ip (Agent មិនទាន់ Login ថ្មីៗ)"
            elif is_lan:
                source = f"lan_wifi (Local IP: {ip_str})"
            else:
                source = "public_ip (4G/5G / Internet)"
            now = _now_str()
            if not loc_at:
                loc_at = now
            with _db_lock:
                conn = _get_conn()
                conn.execute(
                    """
                    UPDATE users
                    SET last_lat = ?, last_lon = ?, last_city = ?, last_country = ?,
                        last_isp = ?, last_loc_source = ?
                    WHERE user_id = ?
                    """,
                    (lat, lon, city, country, isp, source, uid),
                )
                conn.commit()
                conn.close()

    maps_url = ""
    if lat is not None and lon is not None:
        maps_url = f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}"
    elif city or country:
        q = urllib.request.quote(f"{city} {country}".strip())
        maps_url = f"https://www.google.com/maps/search/?api=1&query={q}"

    return {
        "ok": True,
        "user_id": row["user_id"],
        "username": row["username"],
        "online": manager.is_online(uid),
        "ip": ip_str,
        "public_ip": public_ip,
        "is_lan": is_lan,
        "lat": lat,
        "lon": lon,
        "city": city,
        "region": region,
        "country": country,
        "isp": isp,
        "source": source or ("gps" if lat is not None else "unknown"),
        "last_seen": loc_at,
        "google_maps_url": maps_url,
    }


@app.post("/api/password/change")
async def change_password(req: ChangePasswordReq):
    uid = req.user_id.strip().upper()
    old_pw = (req.old_password or "").strip()
    new_pw = (req.new_password or "").strip()
    rec_code = req.recovery_code

    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT password_hash FROM users WHERE user_id = ?", (uid,)
        ).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")

        if new_pw:
            if len(new_pw) < 4:
                conn.close()
                raise HTTPException(status_code=400, detail="Password ថ្មីត្រូវមានយ៉ាងតិច 4 តួអក្សរ!")
            stored_hash = row["password_hash"] or ""
            if stored_hash and uid != "ADMIN" and not _verify_secret(old_pw, stored_hash):
                conn.close()
                raise HTTPException(status_code=401, detail="Password ចាស់មិនត្រឹមត្រូវទេ!")
            if stored_hash and uid == "ADMIN" and old_pw and not _verify_secret(old_pw, stored_hash):
                conn.close()
                raise HTTPException(status_code=401, detail="Password ចាស់មិនត្រឹមត្រូវទេ!")
            conn.execute(
                "UPDATE users SET password_hash = ?, reset_requested = 0, reset_note = '' WHERE user_id = ?",
                (_hash_secret(new_pw), uid),
            )

        if rec_code is not None and rec_code.strip():
            conn.execute(
                "UPDATE users SET recovery_hash = ? WHERE user_id = ?",
                (_hash_secret(rec_code.strip()), uid),
            )

        conn.commit()
        conn.close()

    return {"ok": True, "message": "បានប្តូរ Password / Recovery PIN ជោគជ័យ!"}


@app.post("/api/forgot_password")
async def forgot_password(req: ForgotPasswordReq):
    uid = req.user_id.strip().upper()
    rec_code = (req.recovery_code or "").strip()
    new_pw = (req.new_password or "").strip()
    note = (req.note or "").strip()

    if not uid:
        raise HTTPException(status_code=400, detail="សូមបញ្ចូល ID របស់អ្នក!")

    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT user_id, username, status, recovery_hash FROM users WHERE user_id = ?",
            (uid,),
        ).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail=f"រកមិនឃើញ ID '{uid}' ក្នុងប្រព័ន្ធទេ!")
        if row["status"] != "active":
            conn.close()
            raise HTTPException(status_code=403, detail="គណនីនេះត្រូវបានបិទ (Banned) ដោយ Admin!")

        # Mode A: Instant self-reset using Recovery PIN
        if rec_code:
            if not row["recovery_hash"]:
                conn.close()
                raise HTTPException(
                    status_code=400,
                    detail="គណនីនេះមិនទាន់បានដាក់ Recovery PIN ទេ! សូមផ្ញើសំណើ Reset ទៅ Admin។",
                )
            if not _verify_secret(rec_code, row["recovery_hash"]):
                conn.close()
                raise HTTPException(status_code=401, detail="Recovery PIN មិនត្រឹមត្រូវទេ!")
            if len(new_pw) < 4:
                conn.close()
                raise HTTPException(status_code=400, detail="សូមបញ្ចូល Password ថ្មី (យ៉ាងតិច 4 តួអក្សរ)!")
            conn.execute(
                "UPDATE users SET password_hash = ?, reset_requested = 0, reset_note = '', session_token = '' WHERE user_id = ?",
                (_hash_secret(new_pw), uid),
            )
            conn.commit()
            conn.close()
            return {"ok": True, "mode": "self_reset", "message": "✅ ប្តូរ Password ថ្មីជោគជ័យ! អ្នកអាច Login ឥឡូវនេះបាន។"}

        # Mode B: Send Forgot Password Reset Request to Admin in real-time
        if uid == "ADMIN":
            conn.close()
            raise HTTPException(
                status_code=400,
                detail="Admin អាចប្តូរ Password ផ្ទាល់នៅលើកម្មវិធី Admin PC (ចុចលើរូប Profile → Change Password)!",
            )
        conn.execute(
            "UPDATE users SET reset_requested = 1, reset_note = ? WHERE user_id = ?",
            (note or "Requested password reset", uid),
        )
        conn.commit()
        uname = row["username"]
        conn.close()

    await manager.send_to_user(
        "ADMIN",
        {
            "event": "password_reset_request",
            "user_id": uid,
            "username": uname,
            "note": note,
        },
    )
    await manager.broadcast_all({"event": "users_updated"})
    return {
        "ok": True,
        "mode": "admin_request",
        "message": "✅ បានផ្ញើសំណើ Reset Password ទៅ Admin រួចរាល់! សូមរង់ចាំ Admin ផ្ញើ Password ថ្មីជូន។",
    }


@app.post("/api/profile/update")
async def update_profile(req: UpdateProfileReq):
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        if req.username is not None and req.username.strip():
            cur.execute(
                "UPDATE users SET username = ? WHERE user_id = ?",
                (req.username.strip(), uid),
            )
        if req.avatar_url is not None:
            cur.execute(
                "UPDATE users SET avatar_url = ? WHERE user_id = ?",
                (req.avatar_url.strip(), uid),
            )
        if req.phone is not None:
            cur.execute(
                "UPDATE users SET phone = ? WHERE user_id = ?",
                (req.phone.strip(), uid),
            )
        if req.email is not None:
            cur.execute(
                "UPDATE users SET email = ? WHERE user_id = ?",
                (req.email.strip(), uid),
            )
        conn.commit()
        conn.close()

    await manager.broadcast_all({"event": "users_updated"})
    return {"ok": True}


@app.get("/api/users/search")
async def search_users_api(q: str = "", user_id: str = ""):
    q_clean = q.strip()
    uid = user_id.strip().upper()
    if not q_clean:
        return {"users": []}
    like = f"%{q_clean}%"
    with _db_lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT user_id, username, avatar_url, COALESCE(phone, '') AS phone, COALESCE(email, '') AS email
            FROM users
            WHERE user_id != ?
              AND (UPPER(user_id) LIKE UPPER(?) OR LOWER(username) LIKE LOWER(?) OR REPLACE(COALESCE(phone,''), ' ', '') LIKE ? OR LOWER(COALESCE(email,'')) LIKE LOWER(?))
            LIMIT 15
            """,
            (uid, like, like, f"%{q_clean.replace(' ', '')}%", like),
        ).fetchall()
        conn.close()
    return {
        "users": [
            {
                "user_id": r["user_id"],
                "username": r["username"],
                "avatar_url": r["avatar_url"] or "",
                "phone": r["phone"] or "",
                "email": r["email"] or "",
                "online": bool(getattr(manager, "is_online", lambda _: False)(r["user_id"])),
            }
            for r in rows
        ]
    }


@app.post("/api/friends/add")
async def add_friend(req: AddFriendReq):
    u1 = req.user_id.strip().upper()
    u2 = req.friend_id.strip().upper()
    if not u2 or u1 == u2:
        raise HTTPException(status_code=400, detail="Invalid Friend ID")

    status_result = "pending"
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, username FROM users WHERE user_id = ?", (u2,)).fetchone()
        sender_row = conn.execute("SELECT username FROM users WHERE user_id = ?", (u1,)).fetchone()
        sender_name = sender_row["username"] if sender_row else u1
        if not row:
            # Also try matching by phone number
            clean_phone = req.friend_id.strip().replace(" ", "").replace("-", "")
            if clean_phone:
                row = conn.execute(
                    "SELECT user_id, username FROM users WHERE REPLACE(REPLACE(COALESCE(phone,''), ' ', ''), '-', '') = ?",
                    (clean_phone,),
                ).fetchone()
                if row:
                    u2 = row["user_id"]
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail=f"រកមិនឃើញ ID ឬលេខទូរស័ព្ទ '{req.friend_id.strip()}' ទេ!")

        # Check if already friends
        already = conn.execute(
            "SELECT 1 FROM friends WHERE user_id = ? AND friend_id = ?",
            (u1, u2),
        ).fetchone()
        if already:
            conn.execute(
                "UPDATE chat_prefs SET hidden = 0 WHERE (user_id = ? AND target_type = 'user' AND target_id = ?) OR (user_id = ? AND target_type = 'user' AND target_id = ?)",
                (u1, u2, u2, u1),
            )
            conn.commit()
            conn.close()
            await manager.send_to_user(u1, {"event": "contacts_updated"})
            await manager.send_to_user(u2, {"event": "contacts_updated"})
            return {"ok": True, "status": "already_friends", "friend_id": u2, "username": row["username"]}

        now = _now_str()
        # If u2 already sent a pending request to u1, auto-confirm mutual friendship
        reverse_req = conn.execute(
            "SELECT 1 FROM friend_requests WHERE from_user_id = ? AND to_user_id = ? AND status = 'pending'",
            (u2, u1),
        ).fetchone()
        if reverse_req:
            conn.execute(
                "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
                (u1, u2, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
                (u2, u1, now),
            )
            conn.execute(
                "DELETE FROM friend_requests WHERE (from_user_id = ? AND to_user_id = ?) OR (from_user_id = ? AND to_user_id = ?)",
                (u1, u2, u2, u1),
            )
            status_result = "accepted"
        else:
            conn.execute(
                "INSERT OR REPLACE INTO friend_requests (from_user_id, to_user_id, status, created_at) VALUES (?, ?, 'pending', ?)",
                (u1, u2, now),
            )
            status_result = "pending"
        conn.commit()
        conn.close()

    if status_result == "accepted":
        await manager.send_to_user(u1, {"event": "contacts_updated"})
        await manager.send_to_user(u2, {"event": "contacts_updated"})
    else:
        await manager.send_to_user(u2, {"event": "friend_request_received", "from_user_id": u1, "from_username": sender_name})
        await manager.send_to_user(u2, {"event": "contacts_updated"})
    return {"ok": True, "status": status_result, "friend_id": u2, "username": row["username"]}


@app.get("/api/friends/requests/{user_id}")
async def get_friend_requests(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        rows = conn.execute(
            """
            SELECT fr.from_user_id AS user_id, fr.created_at, u.username, u.avatar_url
            FROM friend_requests fr
            JOIN users u ON u.user_id = fr.from_user_id
            WHERE fr.to_user_id = ? AND fr.status = 'pending'
            ORDER BY fr.created_at DESC
            """,
            (uid,),
        ).fetchall()
        conn.close()
    reqs = [
        {
            "user_id": r["user_id"],
            "created_at": r["created_at"],
            "username": r["username"],
            "avatar_url": r["avatar_url"] or "",
            "online": bool(getattr(manager, "is_online", lambda _: False)(r["user_id"])),
        }
        for r in rows
    ]
    return {"requests": reqs}


@app.post("/api/friends/confirm")
async def confirm_friend_request(req: AddFriendReq):
    u1 = req.user_id.strip().upper()
    u2 = req.friend_id.strip().upper()
    if not u2 or u1 == u2:
        raise HTTPException(status_code=400, detail="Invalid Friend ID")

    with _db_lock:
        conn = _get_conn()
        pending = conn.execute(
            "SELECT 1 FROM friend_requests WHERE from_user_id = ? AND to_user_id = ? AND status = 'pending'",
            (u2, u1),
        ).fetchone()
        if not pending:
            conn.close()
            raise HTTPException(status_code=404, detail="រកមិនឃើញសំណើ Add Friend នេះទេ!")
        now = _now_str()
        conn.execute(
            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
            (u1, u2, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
            (u2, u1, now),
        )
        conn.execute(
            "UPDATE chat_prefs SET hidden = 0 WHERE (user_id = ? AND target_type = 'user' AND target_id = ?) OR (user_id = ? AND target_type = 'user' AND target_id = ?)",
            (u1, u2, u2, u1),
        )
        conn.execute(
            "DELETE FROM friend_requests WHERE (from_user_id = ? AND to_user_id = ?) OR (from_user_id = ? AND to_user_id = ?)",
            (u1, u2, u2, u1),
        )
        u1_row = conn.execute("SELECT username, avatar_url FROM users WHERE user_id = ?", (u1,)).fetchone()
        u1_name = u1_row["username"] if u1_row else u1
        u1_av = (u1_row["avatar_url"] or "") if u1_row else ""
        welcome_txt = "✅ Friend request confirmed! You can now chat together."
        cur = conn.execute(
            "INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at) VALUES (?, 'user', ?, 'text', ?, '', '', ?)",
            (u1, u2, welcome_txt, now),
        )
        msg_id = cur.lastrowid
        conn.commit()
        conn.close()

    msg_payload = {
        "event": "new_message",
        "message": {
            "id": msg_id,
            "sender_id": u1,
            "sender_name": u1_name,
            "sender_avatar": u1_av,
            "target_type": "user",
            "target_id": u2,
            "msg_type": "text",
            "content": welcome_txt,
            "file_url": "",
            "file_name": "",
            "created_at": now,
            "time_short": _time_short(now),
            "seen_by": [u1],
            "is_seen": False,
        },
    }
    await manager.send_to_user(u1, msg_payload)
    await manager.send_to_user(u2, msg_payload)
    await manager.send_to_user(u1, {"event": "contacts_updated"})
    await manager.send_to_user(u2, {"event": "contacts_updated"})
    return {"ok": True, "friend_id": u2}


@app.post("/api/friends/reject")
async def reject_friend_request(req: AddFriendReq):
    u1 = req.user_id.strip().upper()
    u2 = req.friend_id.strip().upper()
    if not u2 or u1 == u2:
        raise HTTPException(status_code=400, detail="Invalid Friend ID")

    with _db_lock:
        conn = _get_conn()
        conn.execute(
            "DELETE FROM friend_requests WHERE from_user_id = ? AND to_user_id = ?",
            (u2, u1),
        )
        conn.commit()
        conn.close()

    await manager.send_to_user(u1, {"event": "friend_request_received"})
    return {"ok": True, "friend_id": u2}


class AddGroupMembersReq(BaseModel):
    group_id: str
    members: List[str]
    sync: bool = False
    user_id: str = ""


class UpdateGroupReq(BaseModel):
    group_id: str
    user_id: str
    name: Optional[str] = None
    description: Optional[str] = None
    avatar_url: Optional[str] = None
    group_type: Optional[str] = None
    history_visible: Optional[bool] = None
    reactions: Optional[str] = None
    welcome_msg: Optional[str] = None
    permissions_json: Optional[str] = None


class DeleteGroupReq(BaseModel):
    group_id: str
    user_id: str


class CreateInviteReq(BaseModel):
    user_id: str = ""
    revoke_primary: bool = False


class JoinInviteReq(BaseModel):
    code: str
    user_id: str


@app.get("/api/groups/{group_id}/invites")
async def get_group_invites(group_id: str):
    gid = group_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT group_id FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        rows = conn.execute(
            "SELECT code, is_primary, created_at FROM group_invite_links WHERE group_id = ? ORDER BY is_primary DESC, created_at DESC",
            (gid,),
        ).fetchall()
        if not rows:
            code = secrets.token_urlsafe(10)
            now = _now_str()
            conn.execute(
                "INSERT INTO group_invite_links (code, group_id, is_primary, created_by, created_at) VALUES (?, ?, 1, 'ADMIN', ?)",
                (code, gid, now),
            )
            conn.commit()
            rows = conn.execute(
                "SELECT code, is_primary, created_at FROM group_invite_links WHERE group_id = ? ORDER BY is_primary DESC, created_at DESC",
                (gid,),
            ).fetchall()
        conn.close()
    return {"ok": True, "links": [{"code": r["code"], "is_primary": bool(r["is_primary"]), "created_at": r["created_at"]} for r in rows]}


@app.post("/api/groups/{group_id}/invites")
async def create_group_invite(group_id: str, req: CreateInviteReq):
    gid = group_id.strip().upper()
    code = secrets.token_urlsafe(10)
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT group_id FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if req.revoke_primary:
            conn.execute("DELETE FROM group_invite_links WHERE group_id = ? AND is_primary = 1", (gid,))
            conn.execute(
                "INSERT INTO group_invite_links (code, group_id, is_primary, created_by, created_at) VALUES (?, ?, 1, ?, ?)",
                (code, gid, req.user_id.strip().upper(), now),
            )
        else:
            conn.execute(
                "INSERT INTO group_invite_links (code, group_id, is_primary, created_by, created_at) VALUES (?, ?, 0, ?, ?)",
                (code, gid, req.user_id.strip().upper(), now),
            )
        conn.commit()
        rows = conn.execute(
            "SELECT code, is_primary, created_at FROM group_invite_links WHERE group_id = ? ORDER BY is_primary DESC, created_at DESC",
            (gid,),
        ).fetchall()
        conn.close()
    return {"ok": True, "code": code, "links": [{"code": r["code"], "is_primary": bool(r["is_primary"]), "created_at": r["created_at"]} for r in rows]}


@app.post("/api/groups/join_link")
async def join_group_by_link(req: JoinInviteReq):
    code = req.code.strip()
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT group_id FROM group_invite_links WHERE code = ?", (code,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Invite link is invalid or expired.")
        gid = row["group_id"]
        grp = conn.execute("SELECT name FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found.")
        conn.execute("INSERT OR IGNORE INTO group_members (group_id, user_id) VALUES (?, ?)", (gid, uid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True, "group_id": gid, "name": grp["name"]}


def _get_group_role_and_perms(conn, gid: str, uid: str):
    uid_u = (uid or "").strip().upper()
    grp = conn.execute(
        "SELECT created_by, COALESCE(permissions_json,'') AS permissions_json FROM groups WHERE group_id = ?",
        (gid,),
    ).fetchone()
    if not grp:
        return None
    owner_id = (grp["created_by"] or "").strip().upper()
    gm = conn.execute(
        "SELECT COALESCE(role,'member') AS role, COALESCE(restricted,0) AS restricted FROM group_members WHERE group_id = ? AND user_id = ?",
        (gid, uid_u),
    ).fetchone()
    is_owner = (uid_u == "ADMIN") or (uid_u != "" and uid_u == owner_id)
    is_admin = is_owner or (bool(gm) and gm["role"] == "admin")
    is_restricted = (not is_admin) and bool(gm) and bool(gm["restricted"])
    perms = {}
    if grp["permissions_json"]:
        try:
            perms = json.loads(grp["permissions_json"])
        except Exception:
            perms = {}
    return {
        "owner_id": owner_id,
        "is_owner": is_owner,
        "is_admin": is_admin,
        "is_restricted": is_restricted,
        "perms": perms,
    }


@app.get("/api/groups/{group_id}/info")
async def get_group_info(group_id: str, user_id: str = ""):
    gid = group_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute(
            "SELECT group_id, name, created_by, created_at, COALESCE(avatar_url,'') AS avatar_url, COALESCE(description,'') AS description, COALESCE(group_type,'Private') AS group_type, COALESCE(history_visible,0) AS history_visible, COALESCE(reactions,'All') AS reactions, COALESCE(welcome_msg,'') AS welcome_msg, COALESCE(permissions_json,'') AS permissions_json FROM groups WHERE group_id = ?",
            (gid,),
        ).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        cnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)).fetchone()["c"]
        admin_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM group_members WHERE group_id = ? AND (role = 'admin' OR user_id = ?)",
            (gid, grp["created_by"]),
        ).fetchone()["c"]
        invite_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM group_invite_links WHERE group_id = ?", (gid,)
        ).fetchone()["c"]
        role_info = _get_group_role_and_perms(conn, gid, user_id) if user_id else {"is_owner": False, "is_admin": False, "is_restricted": False}
        conn.close()
    return {
        "ok": True,
        "group": {
            "group_id": grp["group_id"],
            "name": grp["name"],
            "created_by": grp["created_by"],
            "avatar_url": grp["avatar_url"],
            "description": grp["description"],
            "group_type": grp["group_type"],
            "history_visible": bool(grp["history_visible"]),
            "reactions": grp["reactions"],
            "welcome_msg": grp["welcome_msg"],
            "permissions_json": grp["permissions_json"],
            "member_count": cnt,
            "admin_count": max(1, admin_cnt),
            "invite_count": max(1, invite_cnt),
            "my_is_owner": bool(role_info["is_owner"]),
            "my_is_admin": bool(role_info["is_admin"]),
            "my_is_restricted": bool(role_info["is_restricted"]),
        },
    }


@app.post("/api/groups/update")
async def update_group_info(req: UpdateGroupReq):
    gid = req.group_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        role_info = _get_group_role_and_perms(conn, gid, req.user_id)
        if not role_info:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if not role_info["is_admin"]:
            conn.close()
            raise HTTPException(status_code=403, detail="Only Group Admins or Owner can manage group settings.")
        if req.name is not None and req.name.strip():
            conn.execute("UPDATE groups SET name = ? WHERE group_id = ?", (req.name.strip(), gid))
        if req.description is not None:
            conn.execute("UPDATE groups SET description = ? WHERE group_id = ?", (req.description.strip(), gid))
        if req.avatar_url is not None:
            conn.execute("UPDATE groups SET avatar_url = ? WHERE group_id = ?", (req.avatar_url.strip(), gid))
        if req.group_type is not None:
            conn.execute("UPDATE groups SET group_type = ? WHERE group_id = ?", (req.group_type.strip(), gid))
        if req.history_visible is not None:
            conn.execute("UPDATE groups SET history_visible = ? WHERE group_id = ?", (1 if req.history_visible else 0, gid))
        if req.reactions is not None:
            conn.execute("UPDATE groups SET reactions = ? WHERE group_id = ?", (req.reactions.strip(), gid))
        if req.welcome_msg is not None:
            conn.execute("UPDATE groups SET welcome_msg = ? WHERE group_id = ?", (req.welcome_msg.strip(), gid))
        if req.permissions_json is not None:
            conn.execute("UPDATE groups SET permissions_json = ? WHERE group_id = ?", (req.permissions_json, gid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True}


@app.post("/api/groups/delete")
async def delete_group_endpoint(req: DeleteGroupReq):
    gid = req.group_id.strip().upper()
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if uid != "ADMIN" and grp["created_by"] != uid:
            conn.close()
            raise HTTPException(status_code=403, detail="Only the group owner or Admin can delete this group.")
        conn.execute("DELETE FROM group_members WHERE group_id = ?", (gid,))
        conn.execute("DELETE FROM messages WHERE target_type = 'group' AND target_id = ?", (gid,))
        conn.execute("DELETE FROM groups WHERE group_id = ?", (gid,))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True}


class SetGroupAdminReq(BaseModel):
    group_id: str
    target_user_id: str
    is_admin: bool
    user_id: str = ""


@app.post("/api/groups/set_admin")
async def set_group_admin(req: SetGroupAdminReq):
    gid = req.group_id.strip().upper()
    tuid = req.target_user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        if req.user_id:
            role_info = _get_group_role_and_perms(conn, gid, req.user_id)
            if not role_info or not role_info["is_admin"]:
                conn.close()
                raise HTTPException(status_code=403, detail="Only Group Admins or Owner can manage administrators.")
        conn.execute(
            "UPDATE group_members SET role = ? WHERE group_id = ? AND user_id = ?",
            ("admin" if req.is_admin else "member", gid, tuid),
        )
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True}


class GroupMemberActionReq(BaseModel):
    group_id: str
    target_user_id: str
    restricted: Optional[bool] = None
    user_id: str = ""


@app.post("/api/groups/leave")
async def leave_group_endpoint(req: DeleteGroupReq):
    gid = req.group_id.strip().upper()
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if grp["created_by"] == uid:
            conn.close()
            raise HTTPException(status_code=400, detail="Group Owner cannot leave; please delete the group instead.")
        conn.execute("DELETE FROM group_members WHERE group_id = ? AND user_id = ?", (gid, uid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True}


@app.post("/api/groups/remove_member")
async def remove_group_member(req: GroupMemberActionReq):
    gid = req.group_id.strip().upper()
    tuid = req.target_user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        if req.user_id:
            role_info = _get_group_role_and_perms(conn, gid, req.user_id)
            if not role_info or not role_info["is_admin"]:
                conn.close()
                raise HTTPException(status_code=403, detail="Only Group Admins or Owner can remove members.")
        grp = conn.execute("SELECT created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if grp["created_by"] == tuid:
            conn.close()
            raise HTTPException(status_code=400, detail="Cannot remove the group owner.")
        conn.execute("DELETE FROM group_members WHERE group_id = ? AND user_id = ?", (gid, tuid))
        cnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)).fetchone()["c"]
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True, "member_count": cnt}


@app.post("/api/groups/restrict_member")
async def restrict_group_member(req: GroupMemberActionReq):
    gid = req.group_id.strip().upper()
    tuid = req.target_user_id.strip().upper()
    val = 1 if req.restricted else 0
    with _db_lock:
        conn = _get_conn()
        if req.user_id:
            role_info = _get_group_role_and_perms(conn, gid, req.user_id)
            if not role_info or not role_info["is_admin"]:
                conn.close()
                raise HTTPException(status_code=403, detail="Only Group Admins or Owner can restrict members.")
        conn.execute(
            "UPDATE group_members SET restricted = ? WHERE group_id = ? AND user_id = ?",
            (val, gid, tuid),
        )
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True, "restricted": bool(val)}


@app.get("/api/groups/{group_id}/members")
async def get_group_members(group_id: str):
    gid = group_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
        owner_id = grp["created_by"] if grp else ""
        rows = conn.execute(
            """
            SELECT u.user_id, u.username, u.avatar_url, COALESCE(gm.role, 'member') AS gm_role, COALESCE(gm.restricted, 0) AS gm_restricted
            FROM group_members gm
            JOIN users u ON u.user_id = gm.user_id
            WHERE gm.group_id = ?
            """,
            (gid,),
        ).fetchall()
        conn.close()
    members = [
        {
            "user_id": r["user_id"],
            "username": r["username"],
            "avatar_url": r["avatar_url"],
            "is_online": bool(getattr(manager, "is_online", lambda _: False)(r["user_id"])),
            "is_owner": (r["user_id"] == owner_id),
            "is_admin": (r["gm_role"] == "admin" or r["user_id"] == owner_id),
            "is_restricted": bool(r["gm_restricted"]),
        }
        for r in rows
    ]
    return {"members": members}


@app.post("/api/groups/add_member")
async def add_group_members(req: AddGroupMembersReq):
    gid = req.group_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT group_id, created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        role_info = _get_group_role_and_perms(conn, gid, req.user_id) if req.user_id else {"is_admin": True, "perms": {}}
        is_admin = bool(role_info and role_info["is_admin"])
        if not is_admin:
            perms = role_info["perms"] if role_info else {}
            if perms.get("add_members") is False:
                conn.close()
                raise HTTPException(status_code=403, detail="Group permissions do not allow adding members.")
        clean_members = {m.strip().upper() for m in req.members if m and m.strip()}
        if grp["created_by"]:
            clean_members.add(grp["created_by"].strip().upper())
        if req.sync and is_admin:
            conn.execute("DELETE FROM group_members WHERE group_id = ?", (gid,))
        for uid in clean_members:
            conn.execute("INSERT OR IGNORE INTO group_members (group_id, user_id) VALUES (?, ?)", (gid, uid))
        cnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)).fetchone()["c"]
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return {"ok": True, "member_count": cnt}


@app.post("/api/groups/create")
async def create_group(req: CreateGroupReq):
    name = req.name.strip()
    creator = req.created_by.strip().upper()
    if not name:
        raise HTTPException(status_code=400, detail="សូមបញ្ចូលឈ្មោះ Group!")

    members_clean = set(m.strip().upper() for m in req.members if m.strip())
    members_clean.add(creator)

    gid = f"GRP-{random.randint(10000, 99999)}"
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO groups (group_id, name, created_by, avatar_url, created_at) VALUES (?, ?, ?, ?, ?)",
            (gid, name, creator, (req.avatar_url or "").strip(), now),
        )
        for m in members_clean:
            cur.execute("SELECT 1 FROM users WHERE user_id = ?", (m,))
            if cur.fetchone():
                cur.execute(
                    "INSERT OR IGNORE INTO group_members (group_id, user_id) VALUES (?, ?)",
                    (gid, m),
                )
        conn.commit()
        conn.close()

    for m in members_clean:
        await manager.send_to_user(m, {"event": "contacts_updated"})
    return {"ok": True, "group_id": gid, "name": name, "members": list(members_clean)}


@app.get("/api/contacts/{user_id}")
async def get_contacts(user_id: str):
    uid = user_id.strip().upper()
    contacts = []

    with _db_lock:
        conn = _get_conn()
        pref_rows = conn.execute(
            "SELECT target_type, target_id, pinned, pinned_at, muted, manual_unread, hidden FROM chat_prefs WHERE user_id = ?",
            (uid,),
        ).fetchall()
        prefs_map = {
            (r["target_type"], r["target_id"]): dict(r)
            for r in pref_rows
        }

        # 1. Friends (if ADMIN, include all agents too)
        if uid == "ADMIN":
            friend_rows = conn.execute(
                "SELECT user_id, username, role, status, avatar_url FROM users WHERE user_id != 'ADMIN' ORDER BY created_at DESC"
            ).fetchall()
        else:
            friend_rows = conn.execute(
                """
                SELECT u.user_id, u.username, u.role, u.status, u.avatar_url
                FROM friends f
                JOIN users u ON u.user_id = f.friend_id
                WHERE f.user_id = ?
                ORDER BY u.role DESC, u.username ASC
                """,
                (uid,),
            ).fetchall()

        for fr in friend_rows:
            fid = fr["user_id"]
            pr = prefs_map.get(("user", fid), {})
            if pr.get("hidden"):
                continue
            last_msg = conn.execute(
                """
                SELECT sender_id, content, msg_type, file_name, seen_by, created_at
                FROM messages
                WHERE target_type = 'user'
                  AND ((sender_id = ? AND target_id = ?) OR (sender_id = ? AND target_id = ?))
                ORDER BY id DESC LIMIT 1
                """,
                (uid, fid, fid, uid),
            ).fetchone()
            preview = ""
            t_short = ""
            sort_ts = ""
            last_sender_id = ""
            last_seen = False
            if last_msg:
                sort_ts = last_msg["created_at"]
                t_short = _time_short(sort_ts)
                last_sender_id = str(last_msg["sender_id"] or "").upper()
                readers = [u for u in _parse_seen_by(last_msg["seen_by"]) if u != last_sender_id]
                last_seen = len(readers) > 0
                mt = last_msg["msg_type"]
                if mt == "image":
                    preview = "[Image]"
                elif mt == "video":
                    preview = f"[Video] {last_msg['file_name']}"
                elif mt == "voice":
                    preview = f"🎤 Voice ({last_msg['content'] or 'audio'})"
                elif mt == "file":
                    preview = f"[File] {last_msg['file_name']}"
                elif mt == "location":
                    preview = "[Location]"
                elif mt == "call":
                    preview = last_msg["content"] or "📞 Call"
                else:
                    preview = last_msg["content"] or ""
            # Count unread messages from this friend to uid
            unread_rows = conn.execute(
                "SELECT seen_by FROM messages WHERE target_type = 'user' AND sender_id = ? AND target_id = ?",
                (fid, uid),
            ).fetchall()
            unread_cnt = sum(1 for ur in unread_rows if uid not in _parse_seen_by(ur["seen_by"]))
            manual_unread = bool(pr.get("manual_unread"))
            if manual_unread and unread_cnt == 0:
                unread_cnt = 1

            contacts.append(
                {
                    "type": "user",
                    "id": fid,
                    "name": fr["username"],
                    "role": fr["role"],
                    "status": fr["status"],
                    "avatar_url": fr["avatar_url"] or "",
                    "online": manager.is_online(fid),
                    "last_msg": preview,
                    "last_time": t_short,
                    "last_sender_id": last_sender_id,
                    "last_seen": last_seen,
                    "sort_ts": sort_ts,
                    "unread_count": unread_cnt,
                    "pinned": bool(pr.get("pinned")),
                    "pinned_at": pr.get("pinned_at") or "",
                    "muted": bool(pr.get("muted")),
                    "manual_unread": manual_unread,
                }
            )

        # 2. Groups the user is in
        group_rows = conn.execute(
            """
            SELECT g.group_id, g.name, g.created_at, COALESCE(g.avatar_url, '') AS avatar_url
            FROM groups g
            JOIN group_members gm ON gm.group_id = g.group_id
            WHERE gm.user_id = ?
            ORDER BY g.created_at DESC
            """,
            (uid,),
        ).fetchall()

        for gr in group_rows:
            gid = gr["group_id"]
            pr = prefs_map.get(("group", gid), {})
            if pr.get("hidden"):
                continue
            cnt = conn.execute(
                "SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)
            ).fetchone()["c"]
            last_msg = conn.execute(
                """
                SELECT sender_id, content, msg_type, file_name, seen_by, created_at
                FROM messages
                WHERE target_type = 'group' AND target_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (gid,),
            ).fetchone()
            preview = f"{cnt} members"
            t_short = ""
            sort_ts = gr["created_at"]
            last_sender_id = ""
            last_seen = False
            if last_msg:
                sort_ts = last_msg["created_at"]
                t_short = _time_short(sort_ts)
                last_sender_id = str(last_msg["sender_id"] or "").upper()
                readers = [u for u in _parse_seen_by(last_msg["seen_by"]) if u != last_sender_id]
                last_seen = len(readers) > 0
                mt = last_msg["msg_type"]
                if mt == "image":
                    preview = f"{last_msg['sender_id']}: [Image]"
                elif mt == "video":
                    preview = f"{last_msg['sender_id']}: [Video] {last_msg['file_name']}"
                elif mt == "voice":
                    preview = f"{last_msg['sender_id']}: 🎤 Voice"
                elif mt == "file":
                    preview = f"{last_msg['sender_id']}: [File] {last_msg['file_name']}"
                else:
                    preview = f"{last_msg['sender_id']}: {last_msg['content']}"
            unread_rows = conn.execute(
                "SELECT seen_by FROM messages WHERE target_type = 'group' AND target_id = ? AND sender_id != ?",
                (gid, uid),
            ).fetchall()
            unread_cnt = sum(1 for ur in unread_rows if uid not in _parse_seen_by(ur["seen_by"]))
            manual_unread = bool(pr.get("manual_unread"))
            if manual_unread and unread_cnt == 0:
                unread_cnt = 1

            contacts.append(
                {
                    "type": "group",
                    "id": gid,
                    "name": gr["name"],
                    "avatar_url": gr["avatar_url"] or "",
                    "member_count": cnt,
                    "online": True,
                    "last_msg": preview,
                    "last_time": t_short,
                    "last_sender_id": last_sender_id,
                    "last_seen": last_seen,
                    "sort_ts": sort_ts,
                    "unread_count": unread_cnt,
                    "pinned": bool(pr.get("pinned")),
                    "pinned_at": pr.get("pinned_at") or "",
                    "muted": bool(pr.get("muted")),
                    "manual_unread": manual_unread,
                }
            )

        # 3. Incoming pending friend requests (so receiver can open inbox and tap Confirm)
        existing_user_ids = {c["id"] for c in contacts if c["type"] == "user"}
        pending_rows = conn.execute(
            """
            SELECT fr.from_user_id AS user_id, fr.created_at, u.username, u.role, u.status, u.avatar_url
            FROM friend_requests fr
            JOIN users u ON u.user_id = fr.from_user_id
            WHERE fr.to_user_id = ? AND fr.status = 'pending'
            ORDER BY fr.created_at DESC
            """,
            (uid,),
        ).fetchall()
        for pr_row in pending_rows:
            puid = pr_row["user_id"]
            if puid in existing_user_ids:
                continue
            contacts.append(
                {
                    "type": "user",
                    "id": puid,
                    "name": pr_row["username"],
                    "role": pr_row["role"],
                    "status": pr_row["status"],
                    "avatar_url": pr_row["avatar_url"] or "",
                    "online": manager.is_online(puid),
                    "last_msg": "👋 Friend Request — tap to Confirm",
                    "last_time": _time_short(pr_row["created_at"]),
                    "last_sender_id": puid,
                    "last_seen": False,
                    "sort_ts": pr_row["created_at"],
                    "unread_count": 1,
                    "pinned": False,
                    "pinned_at": "",
                    "muted": False,
                    "manual_unread": False,
                    "pending_request": True,
                }
            )
        conn.close()

    contacts.sort(
        key=lambda x: (
            1 if x.get("pinned") else 0,
            x.get("pinned_at") if x.get("pinned") else "",
            x.get("sort_ts") or "",
        ),
        reverse=True,
    )
    return {"ok": True, "contacts": contacts}


@app.post("/api/chat/prefs")
async def update_chat_prefs(req: ChatPrefsReq):
    uid = req.user_id.strip().upper()
    t_type = req.target_type.strip().lower()
    tid = req.target_id.strip().upper()
    if t_type not in ("user", "group") or not tid:
        raise HTTPException(status_code=400, detail="Invalid chat target")

    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT pinned, pinned_at, muted, manual_unread, hidden FROM chat_prefs WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (uid, t_type, tid),
        ).fetchone()
        pinned = int(row["pinned"]) if row else 0
        pinned_at = (row["pinned_at"] or "") if row else ""
        muted = int(row["muted"]) if row else 0
        manual_unread = int(row["manual_unread"]) if row else 0
        hidden = int(row["hidden"]) if row else 0

        if req.pinned is not None:
            pinned = 1 if req.pinned else 0
            pinned_at = now if pinned else ""
        if req.muted is not None:
            muted = 1 if req.muted else 0
        if req.manual_unread is not None:
            manual_unread = 1 if req.manual_unread else 0

        conn.execute(
            """
            INSERT INTO chat_prefs (user_id, target_type, target_id, pinned, pinned_at, muted, manual_unread, hidden)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET
                pinned = excluded.pinned,
                pinned_at = excluded.pinned_at,
                muted = excluded.muted,
                manual_unread = excluded.manual_unread,
                hidden = excluded.hidden
            """,
            (uid, t_type, tid, pinned, pinned_at, muted, manual_unread, hidden),
        )
        conn.commit()
        conn.close()

    # If explicitly marking as read, also mark underlying messages as seen
    if req.manual_unread is False:
        _mark_conversation_seen_db(uid, t_type, tid)

    await manager.send_to_user(uid, {"event": "contacts_updated"})
    return {
        "ok": True,
        "pinned": bool(pinned),
        "muted": bool(muted),
        "manual_unread": bool(manual_unread),
    }


@app.post("/api/chat/delete")
async def delete_chat(req: DeleteChatReq):
    uid = req.user_id.strip().upper()
    t_type = req.target_type.strip().lower()
    tid = req.target_id.strip().upper()
    if t_type not in ("user", "group") or not tid:
        raise HTTPException(status_code=400, detail="Invalid chat target")

    notify_cleared = set()
    with _db_lock:
        conn = _get_conn()
        if t_type == "group":
            conn.execute(
                "DELETE FROM group_members WHERE group_id = ? AND user_id = ?",
                (tid, uid),
            )
            conn.execute(
                "DELETE FROM chat_prefs WHERE user_id = ? AND target_type = 'group' AND target_id = ?",
                (uid, tid),
            )
            rem = conn.execute(
                "SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?",
                (tid,),
            ).fetchone()["c"]
            if rem == 0:
                conn.execute("DELETE FROM messages WHERE target_type = 'group' AND target_id = ?", (tid,))
                conn.execute("DELETE FROM groups WHERE group_id = ?", (tid,))
        else:
            # Clear 1-on-1 messages and hide/remove from uid's chat list
            conn.execute(
                """
                DELETE FROM messages
                WHERE target_type = 'user'
                  AND ((sender_id = ? AND target_id = ?) OR (sender_id = ? AND target_id = ?))
                """,
                (uid, tid, tid, uid),
            )
            conn.execute(
                "DELETE FROM friends WHERE user_id = ? AND friend_id = ?",
                (uid, tid),
            )
            conn.execute(
                """
                INSERT INTO chat_prefs (user_id, target_type, target_id, pinned, pinned_at, muted, manual_unread, hidden)
                VALUES (?, 'user', ?, 0, '', 0, 0, 1)
                ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET
                    pinned = 0, pinned_at = '', manual_unread = 0, hidden = 1
                """,
                (uid, tid),
            )
            notify_cleared = {tid}
        conn.commit()
        conn.close()

    await manager.send_to_user(uid, {"event": "chat_deleted", "target_type": t_type, "target_id": tid})
    await manager.send_to_user(uid, {"event": "contacts_updated"})
    for peer in notify_cleared:
        await manager.send_to_user(peer, {"event": "chat_cleared", "target_type": t_type, "target_id": uid, "by": uid})
        await manager.send_to_user(peer, {"event": "contacts_updated"})
    return {"ok": True}


@app.get("/api/messages")
async def get_messages(user_id: str, target_type: str, target_id: str, limit: int = 200):
    uid = user_id.strip().upper()
    tid = target_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        if target_type == "group":
            rows = conn.execute(
                """
                SELECT m.*, COALESCE(u.username, m.sender_id) AS sender_name,
                       COALESCE(u.avatar_url, '') AS sender_avatar
                FROM messages m
                LEFT JOIN users u ON u.user_id = m.sender_id
                WHERE m.target_type = 'group' AND m.target_id = ?
                ORDER BY m.id ASC LIMIT ?
                """,
                (tid, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT m.*, COALESCE(u.username, m.sender_id) AS sender_name,
                       COALESCE(u.avatar_url, '') AS sender_avatar
                FROM messages m
                LEFT JOIN users u ON u.user_id = m.sender_id
                WHERE m.target_type = 'user'
                  AND ((m.sender_id = ? AND m.target_id = ?) OR (m.sender_id = ? AND m.target_id = ?))
                ORDER BY m.id ASC LIMIT ?
                """,
                (uid, tid, tid, uid, limit),
            ).fetchall()
        conn.close()

    msgs = [
        {
            "id": r["id"],
            "sender_id": r["sender_id"],
            "sender_name": r["sender_name"],
            "sender_avatar": r["sender_avatar"] or "",
            "target_type": r["target_type"],
            "target_id": r["target_id"],
            "msg_type": r["msg_type"],
            "content": r["content"],
            "file_url": r["file_url"],
            "file_name": r["file_name"],
            "album_id": r["album_id"] if "album_id" in r.keys() else "",
            "seen_by": _parse_seen_by(r["seen_by"]),
            "created_at": r["created_at"],
            "time_short": _time_short(r["created_at"]),
        }
        for r in rows
    ]
    return {"ok": True, "messages": msgs}


@app.post("/api/messages/seen")
async def mark_messages_seen_api(req: MarkSeenReq):
    updated_ids, notify_uids, seen_avatar = _mark_conversation_seen_db(
        req.user_id, req.target_type, req.target_id
    )
    if updated_ids:
        ev = {
            "event": "messages_seen",
            "target_type": req.target_type,
            "target_id": req.target_id.strip().upper(),
            "seen_by": req.user_id.strip().upper(),
            "seen_avatar": seen_avatar,
            "msg_ids": updated_ids,
        }
        for n_uid in notify_uids | {req.user_id.strip().upper()}:
            await manager.send_to_user(n_uid, ev)
    return {"ok": True, "updated_count": len(updated_ids), "msg_ids": updated_ids}


@app.delete("/api/messages/{msg_id}")
async def delete_message(msg_id: int, requester_id: str = "ADMIN"):
    req_uid = requester_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Message not found")
        if req_uid != "ADMIN" and row["sender_id"].upper() != req_uid:
            conn.close()
            raise HTTPException(
                status_code=403,
                detail="អ្នកអាចលុបបានតែសារដែលអ្នកផ្ញើផ្ទាល់ប៉ុណ្ណោះ (Admin អាចលុបបានគ្រប់សារ)!",
            )
        t_type = row["target_type"]
        t_id = row["target_id"]
        sender_id = row["sender_id"]
        conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        if t_type == "group":
            m_rows = conn.execute(
                "SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)
            ).fetchall()
            recipients = {r["user_id"] for r in m_rows} | {sender_id, req_uid}
        else:
            recipients = {sender_id, t_id, req_uid}
        conn.commit()
        conn.close()

    ev = {
        "event": "message_deleted",
        "msg_id": msg_id,
        "target_type": t_type,
        "target_id": t_id,
    }
    for r_uid in recipients:
        await manager.send_to_user(r_uid, ev)
    return {"ok": True, "msg_id": msg_id}


@app.post("/api/messages/clear")
async def clear_chat_messages(req: ClearChatReq):
    uid = req.user_id.strip().upper()
    t_type = req.target_type.strip().lower()
    tid = req.target_id.strip().upper()

    with _db_lock:
        conn = _get_conn()
        if t_type == "group":
            m_rows = conn.execute(
                "SELECT user_id FROM group_members WHERE group_id = ?", (tid,)
            ).fetchall()
            recipients = {r["user_id"] for r in m_rows} | {uid}
            conn.execute(
                "DELETE FROM messages WHERE target_type = 'group' AND target_id = ?",
                (tid,),
            )
        else:
            recipients = {uid, tid}
            conn.execute(
                """
                DELETE FROM messages
                WHERE target_type = 'user'
                  AND ((sender_id = ? AND target_id = ?) OR (sender_id = ? AND target_id = ?))
                """,
                (uid, tid, tid, uid),
            )
        conn.commit()
        conn.close()

    ev = {"event": "chat_cleared", "target_type": t_type, "target_id": tid, "by": uid}
    for r_uid in recipients:
        await manager.send_to_user(r_uid, ev)
    return {"ok": True}


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    orig_name = os.path.basename(file.filename or "file.bin")
    safe_name = f"{uuid.uuid4().hex[:10]}_{orig_name}"
    dest = os.path.join(UPLOAD_DIR, safe_name)
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    if supabase_sync and supabase_sync.is_enabled():
        supabase_sync.upload_media(safe_name, dest)
    return {"ok": True, "file_url": f"/uploads/{safe_name}", "file_name": orig_name}


_RING_EXTS = {".m4r", ".m4a", ".mp3", ".wav", ".ogg", ".aac"}
_AUDIO_MIME_MAP = {
    ".m4r": "audio/mp4",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
}


def _get_ring_dirs() -> List[str]:
    dirs = []
    for d in (os.path.join(BASE_DIR, "Ring"), os.path.join(_BUNDLE_DIR, "Ring")):
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


def _probe_audio_duration(path: str) -> Optional[float]:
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


def _fmt_ring_dur(sec: Optional[float]) -> str:
    if sec is None:
        return ""
    s_int = max(0, int(sec))
    m, s = divmod(s_int, 60)
    return f"0:{m:02d}:{s:02d}"


def _scan_ring_catalog() -> dict:
    seen = {}
    for rdir in _get_ring_dirs():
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
        dur = _probe_audio_duration(fp)
        dur_val = round(dur, 2) if dur is not None else 0.0
        item = {
            "file": fn,
            "name": os.path.splitext(fn)[0].strip(),
            "duration": dur_val,
            "dur_label": _fmt_ring_dur(dur),
            "url": f"/api/rings/{urllib.parse.quote(fn)}",
        }
        # User rule: 0:00:02 និងចុះក្រោម (< 3.0s) -> Message Sound; 0:00:02 ឡើងទៅ (>= 2.0s) -> Call & Video Ringtone
        if dur is not None and dur < 3.0:
            msg_sounds.append(item)
        if dur is None or dur >= 2.0:
            call_rings.append(item)

    def _pick_default(items, preferred_names):
        for pref in preferred_names:
            for it in items:
                if it["file"].lower() == pref.lower():
                    return it["url"]
        return items[0]["url"] if items else ""

    return {
        "ok": True,
        "message_sounds": msg_sounds,
        "call_ringtones": call_rings,
        "default_message_sound": _pick_default(msg_sounds, ["message.m4r", "Whistle.m4r", "ICQ sms sound.m4r"]),
        "default_call_ringtone": _pick_default(call_rings, ["iphone-x-reflection-ringtone.m4r", "Apple Iphone.m4r", "iphone.m4r"]),
    }


@app.get("/api/rings")
async def list_rings():
    return _scan_ring_catalog()


@app.get("/api/rings/{filename}")
async def serve_ring_audio(filename: str):
    safe = os.path.basename(filename)
    for rdir in _get_ring_dirs():
        p = os.path.join(rdir, safe)
        if os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            mt = _AUDIO_MIME_MAP.get(ext, "application/octet-stream")
            return FileResponse(p, media_type=mt, headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Ringtone not found")


@app.get("/uploads/{filename}")
async def serve_upload(filename: str):
    safe = os.path.basename(filename)
    path = os.path.join(UPLOAD_DIR, safe)
    if not os.path.exists(path) and supabase_sync and supabase_sync.is_enabled():
        supabase_sync.ensure_media_local(safe, path)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(path)[1].lower()
    mt = _AUDIO_MIME_MAP.get(ext)
    return FileResponse(path, media_type=mt) if mt else FileResponse(path)


# ==============================================================================
# WEBSOCKET REAL-TIME CHAT ENDPOINT & CALL HISTORY LOGGER
# ==============================================================================
_active_call_sessions: Dict[str, dict] = {}


def _fmt_call_dur(seconds: float) -> str:
    sec = max(1, int(round(seconds)))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


async def _log_call_history(
    room_id: str,
    status: str,
    fallback_caller: str = "",
    fallback_callee: str = "",
    fallback_type: str = "voice",
):
    """Persists a Voice/Video Call History record in messages (msg_type='call') and pushes live to both peers."""
    sess = _active_call_sessions.get(room_id)
    if sess is not None:
        if sess.get("logged"):
            return
        sess["logged"] = True
        caller_id = sess["caller_id"]
        callee_id = sess["callee_id"]
        ctype = sess.get("call_type", "voice")
        conn_at = sess.get("connected_at")
    else:
        if not fallback_caller or not fallback_callee:
            return
        caller_id = fallback_caller.strip().upper()
        callee_id = fallback_callee.strip().upper()
        ctype = fallback_type or "voice"
        conn_at = None

    kind_txt = "Video Call" if ctype == "video" else "Voice Call"
    kind_ic = "📹" if ctype == "video" else "📞"

    if status == "completed" and conn_at is not None:
        dur_str = _fmt_call_dur(time.time() - conn_at)
        label = f"{kind_ic} {kind_txt} • {dur_str}"
    elif status == "declined":
        label = f"❌ Declined {kind_txt}"
    else:
        label = f"📵 Missed {kind_txt}"

    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at)
            VALUES (?, 'user', ?, 'call', ?, '', '', ?)
            """,
            (caller_id, callee_id, label, now),
        )
        msg_id = cur.lastrowid
        s_row = cur.execute(
            "SELECT username, avatar_url FROM users WHERE user_id = ?", (caller_id,)
        ).fetchone()
        sender_name = s_row["username"] if s_row else caller_id
        sender_avatar = (s_row["avatar_url"] or "") if s_row else ""
        cur.execute(
            "UPDATE chat_prefs SET hidden = 0 WHERE target_type = 'user' AND ((user_id = ? AND target_id = ?) OR (user_id = ? AND target_id = ?))",
            (caller_id, callee_id, callee_id, caller_id),
        )
        conn.commit()
        conn.close()

    msg_payload = {
        "id": msg_id,
        "sender_id": caller_id,
        "sender_name": sender_name,
        "sender_avatar": sender_avatar,
        "target_type": "user",
        "target_id": callee_id,
        "msg_type": "call",
        "content": label,
        "file_url": "",
        "file_name": "",
        "seen_by": [],
        "created_at": now,
        "time_short": _time_short(now),
    }
    for peer in {caller_id, callee_id}:
        await manager.send_to_user(peer, {"event": "new_message", "message": msg_payload})

    # Clean up finished session
    _active_call_sessions.pop(room_id, None)
    _pending_call_offers.pop(room_id, None)


_pending_call_offers: Dict[str, dict] = {}


async def _expire_pending_call(room_id: str, caller_id: str, callee_id: str, timeout_sec: float = 50.0):
    await asyncio.sleep(timeout_sec)
    offer = _pending_call_offers.pop(room_id, None)
    if offer is None:
        return
    sess = _active_call_sessions.get(room_id)
    if sess is not None and sess.get("connected_at") is not None:
        return
    await manager.send_to_user(
        caller_id,
        {
            "event": "call_rejected",
            "from_id": callee_id,
            "room_id": room_id,
            "reason": "No Answer",
            "reason_code": "no_answer",
        },
    )
    await manager.send_to_user(
        callee_id,
        {"event": "call_ended", "from_id": caller_id, "room_id": room_id},
    )
    _push_notify_user(
        callee_id,
        {
            "title": f"📵 Missed {'Video' if offer.get('call_type') == 'video' else 'Voice'} Call",
            "body": f"{offer.get('from_name', caller_id)} បានហៅមកអ្នក",
            "tag": f"call_{room_id}",
            "url": f"/?open_chat=user:{caller_id}",
            "is_call": False,
        },
        ttl=3600,
        urgency="normal",
    )
    await _log_call_history(room_id, "missed")


async def _repeat_call_push_ring(room_id: str, callee_id: str, base_payload: dict):
    """Re-pings Web Push (iPhone/Android Lock Screen) every 3s with a UNIQUE tag so iOS/Android vibrates + rings repeatedly!"""
    for step in range(1, 12):
        await asyncio.sleep(3.0)
        if room_id not in _pending_call_offers:
            return
        sess = _active_call_sessions.get(room_id)
        if sess is not None and sess.get("connected_at") is not None:
            return
        ring_payload = dict(base_payload)
        ring_payload["tag"] = f"call_{room_id}_{step}"
        _push_notify_user(callee_id, ring_payload, ttl=30, urgency="high")


async def _repeat_group_call_push_ring(gid: str, room_id: str, target_uid: str, base_payload: dict):
    """Re-pings Web Push for Group Calls on iPhone/Android Lock Screen so phone vibrates + shows call alert."""
    for step in range(1, 8):
        await asyncio.sleep(3.0)
        gc = _active_group_calls.get(gid)
        if not gc or gc.get("room_id") != room_id:
            return
        if target_uid in gc.get("participants", {}):
            return
        ring_payload = dict(base_payload)
        ring_payload["tag"] = f"grpcall_{room_id}_{step}"
        _push_notify_user(target_uid, ring_payload, ttl=30, urgency="high")


@app.websocket("/ws/{user_id}")
async def websocket_endpoint(ws: WebSocket, user_id: str):
    uid = user_id.strip().upper()
    # Verify user exists & active
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT user_id, username, status FROM users WHERE user_id = ?", (uid,)
        ).fetchone()
        conn.close()

    if not row or row["status"] != "active":
        await ws.close(code=4003)
        return

    ws_ip = _extract_client_ip(ws.headers, ws.client)
    if ws_ip:
        _record_user_ip(uid, ws_ip)

    await manager.connect(uid, ws)
    # If this user just woke up from a Lock-Screen Call Push Notification, deliver the live pending call immediately!
    now_ts = time.time()
    for p_rid, p_off in list(_pending_call_offers.items()):
        if p_off.get("target_id") == uid and (now_ts - p_off.get("created_at", 0)) < 50.0:
            try:
                await ws.send_json(
                    {
                        "event": "call_incoming",
                        "from_id": p_off["from_id"],
                        "from_name": p_off["from_name"],
                        "call_type": p_off["call_type"],
                        "room_id": p_rid,
                    }
                )
            except Exception:
                pass
            break
    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue

            action = data.get("action")
            if action == "ping":
                await ws.send_json({"event": "pong"})
                continue

            # --- Call Signaling (Voice & Video Calls) ---
            if action in ("call_offer", "call_accept", "call_reject", "call_end"):
                t_id = str(data.get("target_id", "")).strip().upper()
                room_id = str(data.get("room_id", ""))
                call_type = str(data.get("call_type", "voice"))
                if not t_id:
                    continue

                if action == "call_offer":
                    _active_call_sessions[room_id] = {
                        "caller_id": uid,
                        "callee_id": t_id,
                        "call_type": call_type,
                        "offered_at": time.time(),
                        "connected_at": None,
                        "logged": False,
                    }
                    t_online = manager.is_online(t_id)
                    t_subs = _get_user_push_subs(t_id)
                    t_android_bg = (time.time() - _android_poll_seen.get(t_id, 0.0)) < 35.0
                    if not t_online and not t_subs and not t_android_bg:
                        await manager.send_to_user(
                            uid,
                            {
                                "event": "call_rejected",
                                "from_id": t_id,
                                "room_id": room_id,
                                "reason": "User is offline (No Answer)",
                                "reason_code": "no_answer",
                            },
                        )
                        await _log_call_history(room_id, "missed")
                        continue
                    with _db_lock:
                        conn = _get_conn()
                        s_row = conn.execute(
                            "SELECT username FROM users WHERE user_id = ?", (uid,)
                        ).fetchone()
                        conn.close()
                    from_name = s_row["username"] if s_row else uid
                    _pending_call_offers[room_id] = {
                        "from_id": uid,
                        "from_name": from_name,
                        "target_id": t_id,
                        "call_type": call_type,
                        "room_id": room_id,
                        "created_at": time.time(),
                    }
                    asyncio.create_task(_expire_pending_call(room_id, uid, t_id, 50.0))
                    if t_online:
                        await manager.send_to_user(
                            t_id,
                            {
                                "event": "call_incoming",
                                "from_id": uid,
                                "from_name": from_name,
                                "call_type": call_type,
                                "room_id": room_id,
                            },
                        )
                    if t_subs:
                        c_lbl = "📹 Incoming Video Call" if call_type == "video" else "📞 Incoming Voice Call"
                        call_push_payload = {
                            "title": f"{c_lbl} — {from_name}",
                            "body": "👆 ចុចទីនេះដើម្បីទទួល Call (Tap to Answer)",
                            "tag": f"call_{room_id}_0",
                            "room_id": room_id,
                            "sender_id": uid,
                            "from_id": uid,
                            "from_name": from_name,
                            "call_type": call_type,
                            "is_call": True,
                            "url": f"/?answer_room={urllib.parse.quote(room_id)}",
                        }
                        _push_notify_user(
                            t_id,
                            call_push_payload,
                            ttl=50,
                            urgency="high",
                        )
                        asyncio.create_task(_repeat_call_push_ring(room_id, t_id, call_push_payload))
                elif action == "call_accept":
                    offer = _pending_call_offers.pop(room_id, None)
                    sess = _active_call_sessions.get(room_id)
                    if offer is None and (sess is None or sess.get("connected_at") is None):
                        # Caller ALREADY hung up or call expired! Block ghost accept immediately!
                        await manager.send_to_user(
                            uid,
                            {
                                "event": "call_ended",
                                "from_id": t_id,
                                "room_id": room_id,
                                "reason": "អ្នកហៅបានបិទ Call ហើយ!",
                            },
                        )
                        continue
                    if sess is not None and sess.get("connected_at") is None:
                        sess["connected_at"] = time.time()
                    await manager.send_to_user(
                        t_id,
                        {
                            "event": "call_accepted",
                            "from_id": uid,
                            "call_type": call_type,
                            "room_id": room_id,
                        },
                    )
                elif action == "call_reject":
                    _pending_call_offers.pop(room_id, None)
                    r_txt = str(data.get("reason", "Call declined"))
                    r_code = "busy" if "busy" in r_txt.lower() else "declined"
                    await manager.send_to_user(
                        t_id,
                        {
                            "event": "call_rejected",
                            "from_id": uid,
                            "room_id": room_id,
                            "reason": r_txt,
                            "reason_code": r_code,
                        },
                    )
                    await _log_call_history(room_id, "declined", fallback_caller=t_id, fallback_callee=uid, fallback_type=call_type)
                elif action == "call_end":
                    await _handle_call_end_logic(uid, t_id, room_id)
                continue

            if action in ("group_call_start", "group_call_join", "group_call_leave", "group_call_cam"):
                gid = str(data.get("group_id", "")).strip().upper()
                c_type = str(data.get("call_type", "video"))
                if not gid:
                    continue
                if action == "group_call_start":
                    await _start_or_join_group_call(uid, gid, c_type, ring_others=True)
                elif action == "group_call_join":
                    await _start_or_join_group_call(uid, gid, c_type, ring_others=False, cam_on=bool(data.get("cam_on", c_type == "video")))
                elif action == "group_call_leave":
                    await _leave_group_call(uid, gid)
                elif action == "group_call_cam":
                    gc = _active_group_calls.get(gid)
                    if gc and uid in gc["participants"]:
                        gc["participants"][uid]["cam_on"] = bool(data.get("cam_on", False))
                        await _broadcast_group_call_state(gid)
                continue

            if action == "mark_seen":
                t_type = str(data.get("target_type", "user"))
                t_id = str(data.get("target_id", "")).strip().upper()
                if t_id:
                    updated_ids, notify_uids, seen_avatar = _mark_conversation_seen_db(uid, t_type, t_id)
                    if updated_ids:
                        ev = {
                            "event": "messages_seen",
                            "target_type": t_type,
                            "target_id": t_id,
                            "seen_by": uid,
                            "seen_avatar": seen_avatar,
                            "msg_ids": updated_ids,
                        }
                        for n_uid in notify_uids | {uid}:
                            await manager.send_to_user(n_uid, ev)
                    else:
                        await manager.send_to_user(uid, {"event": "contacts_updated"})
                continue

            if action == "send_message":
                t_type = data.get("target_type", "user")
                t_id = str(data.get("target_id", "")).strip().upper()
                msg_type = data.get("msg_type", "text")
                content = str(data.get("content", ""))
                file_url = str(data.get("file_url", ""))
                file_name = str(data.get("file_name", ""))
                album_id = str(data.get("album_id", "") or "").strip()[:64]
                if not t_id:
                    continue

                now = _now_str()
                blocked_reason = ""
                with _db_lock:
                    conn = _get_conn()
                    if t_type == "group":
                        rinfo = _get_group_role_and_perms(conn, t_id, uid)
                        if rinfo and not rinfo["is_admin"]:
                            if rinfo["is_restricted"]:
                                blocked_reason = "You are restricted from sending messages in this group."
                            else:
                                perms = rinfo["perms"] or {}
                                if msg_type == "text" and perms.get("send_messages") is False:
                                    blocked_reason = "Group admins disabled sending text messages."
                                elif msg_type == "image" and perms.get("photos") is False:
                                    blocked_reason = "Group admins disabled sending photos."
                                elif msg_type == "video" and perms.get("videos") is False:
                                    blocked_reason = "Group admins disabled sending videos."
                                elif msg_type in ("voice", "audio") and perms.get("voices") is False:
                                    blocked_reason = "Group admins disabled sending voice messages."
                                elif msg_type == "file" and perms.get("files") is False:
                                    blocked_reason = "Group admins disabled sending files."
                    if blocked_reason:
                        conn.close()
                        await manager.send_to_user(uid, {"event": "error_alert", "detail": blocked_reason})
                        continue
                    cur = conn.cursor()
                    cur.execute(
                        """
                        INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, album_id, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (uid, t_type, t_id, msg_type, content, file_url, file_name, album_id, now),
                    )
                    msg_id = cur.lastrowid
                    s_row = cur.execute(
                        "SELECT username, avatar_url FROM users WHERE user_id = ?", (uid,)
                    ).fetchone()
                    sender_name = s_row["username"] if s_row else uid
                    sender_avatar = (s_row["avatar_url"] or "") if s_row else ""

                    # Auto-ensure friendship & unhide chat on direct message
                    if t_type == "user":
                        cur.execute(
                            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
                            (uid, t_id, now),
                        )
                        cur.execute(
                            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
                            (t_id, uid, now),
                        )
                        cur.execute(
                            "UPDATE chat_prefs SET hidden = 0 WHERE target_type = 'user' AND ((user_id = ? AND target_id = ?) OR (user_id = ? AND target_id = ?))",
                            (uid, t_id, t_id, uid),
                        )
                        recipients = {uid, t_id}
                    else:
                        m_rows = cur.execute(
                            "SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)
                        ).fetchall()
                        recipients = {r["user_id"] for r in m_rows}
                        recipients.add(uid)
                    conn.commit()
                    conn.close()

                msg_payload = {
                    "event": "new_message",
                    "message": {
                        "id": msg_id,
                        "sender_id": uid,
                        "sender_name": sender_name,
                        "sender_avatar": sender_avatar,
                        "target_type": t_type,
                        "target_id": t_id,
                        "msg_type": msg_type,
                        "content": content,
                        "file_url": file_url,
                        "file_name": file_name,
                        "album_id": album_id,
                        "seen_by": [],
                        "created_at": now,
                        "time_short": _time_short(now),
                    },
                }
                for r_uid in recipients:
                    await manager.send_to_user(r_uid, msg_payload)
                    if r_uid != uid:
                        peer_pref_id = t_id if t_type == "group" else uid
                        if not _is_chat_muted_db(r_uid, t_type, peer_pref_id):
                            if msg_type == "image":
                                p_body = "🖼️ បានផ្ញើរូបភាព (Photo)"
                            elif msg_type == "video":
                                p_body = "🎬 បានផ្ញើវីដេអូ (Video)"
                            elif msg_type == "voice":
                                p_body = f"🎤 សារសំឡេង ({content or 'Voice'})"
                            elif msg_type == "file":
                                p_body = f"📎 {file_name or 'File'}"
                            elif msg_type == "location":
                                p_body = "📍 បានផ្ញើទីតាំង (Location)"
                            else:
                                p_body = (content or "New message")[:140]
                            _push_notify_user(
                                r_uid,
                                {
                                    "title": f"💬 {sender_name}",
                                    "body": p_body,
                                    "tag": f"chat_{t_type}_{peer_pref_id}",
                                    "sender_id": uid,
                                    "target_type": t_type,
                                    "target_id": peer_pref_id,
                                    "is_call": False,
                                    "url": f"/?open_chat={t_type}:{urllib.parse.quote(peer_pref_id)}",
                                },
                                ttl=86400,
                                urgency="high",
                            )
    except WebSocketDisconnect:
        await manager.disconnect(uid, ws)
    except Exception:
        await manager.disconnect(uid, ws)


# ==============================================================================
# REAL-TIME BINARY MEDIA RELAY + GROUP VOICE & VIDEO CALLS
# ==============================================================================
_call_rooms: Dict[str, Set[WebSocket]] = {}
_active_group_calls: Dict[str, dict] = {}


def _get_group_meta_and_members(gid: str):
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT name, COALESCE(avatar_url,'') AS avatar_url FROM groups WHERE group_id = ?", (gid,)).fetchone()
        mrows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (gid,)).fetchall()
        conn.close()
    if not grp:
        return None, []
    return {"name": grp["name"], "avatar_url": grp["avatar_url"]}, [r["user_id"] for r in mrows]


def _get_user_brief(uid: str) -> dict:
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, username, COALESCE(avatar_url,'') AS avatar_url FROM users WHERE user_id = ?", (uid,)).fetchone()
        conn.close()
    if not row:
        return {"user_id": uid, "username": uid, "avatar_url": ""}
    return {"user_id": row["user_id"], "username": row["username"] or uid, "avatar_url": row["avatar_url"] or ""}


def _serialize_group_call(gc: dict) -> dict:
    return {
        "group_id": gc["group_id"],
        "group_name": gc["group_name"],
        "room_id": gc["room_id"],
        "call_type": gc["call_type"],
        "started_by": gc["started_by"],
        "started_by_name": gc["started_by_name"],
        "started_at": gc["started_at"],
        "participants": list(gc["participants"].values()),
        "count": len(gc["participants"]),
    }


async def _broadcast_group_call_state(gid: str):
    _, member_ids = _get_group_meta_and_members(gid)
    gc = _active_group_calls.get(gid)
    payload = {
        "event": "group_call_update" if gc else "group_call_ended",
        "group_id": gid,
        "call": _serialize_group_call(gc) if gc else None,
    }
    for muid in member_ids:
        await manager.send_to_user(muid, payload)


async def _log_group_call_history(gc: dict):
    dur = max(1.0, time.time() - float(gc.get("started_at", time.time())))
    ctype = gc.get("call_type", "voice")
    icon = "📹" if ctype == "video" else "📞"
    lbl = "Group Video Call" if ctype == "video" else "Group Voice Call"
    content = f"{icon} {lbl} ({_fmt_call_dur(dur)})"
    now = _now_str()
    sender_id = gc.get("started_by", "ADMIN")
    gid = gc["group_id"]
    with _db_lock:
        conn = _get_conn()
        s_row = conn.execute("SELECT username, avatar_url FROM users WHERE user_id = ?", (sender_id,)).fetchone()
        s_name = s_row["username"] if s_row else sender_id
        s_av = s_row["avatar_url"] if s_row else ""
        cur = conn.execute(
            """
            INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at, seen_by)
            VALUES (?, 'group', ?, 'call', ?, '', '', ?, ?)
            """,
            (sender_id, gid, content, now, json.dumps([sender_id])),
        )
        msg_id = cur.lastrowid
        conn.commit()
        conn.close()
    msg_obj = {
        "id": msg_id,
        "sender_id": sender_id,
        "sender_name": s_name,
        "sender_avatar": s_av,
        "target_type": "group",
        "target_id": gid,
        "msg_type": "call",
        "content": content,
        "file_url": "",
        "file_name": "",
        "album_id": "",
        "created_at": now,
        "time_short": _short_time(now),
        "seen_by": [sender_id],
    }
    _, member_ids = _get_group_meta_and_members(gid)
    for muid in member_ids:
        await manager.send_to_user(muid, {"event": "new_message", "message": msg_obj})


async def _start_or_join_group_call(uid: str, gid: str, call_type: str = "video", ring_others: bool = False, cam_on: bool = None):
    gmeta, member_ids = _get_group_meta_and_members(gid)
    if not gmeta:
        return
    if uid not in member_ids and uid != "ADMIN":
        return
    ub = _get_user_brief(uid)
    is_new = gid not in _active_group_calls
    if is_new:
        room_id = f"grpcall_{gid}_{int(time.time())}"
        _active_group_calls[gid] = {
            "group_id": gid,
            "group_name": gmeta["name"],
            "room_id": room_id,
            "call_type": "video" if call_type == "video" else "voice",
            "started_by": uid,
            "started_by_name": ub["username"],
            "started_at": time.time(),
            "participants": {},
        }
    gc = _active_group_calls[gid]
    eff_cam = (gc["call_type"] == "video") if cam_on is None else bool(cam_on)
    gc["participants"][uid] = {
        "user_id": uid,
        "username": ub["username"],
        "avatar_url": ub["avatar_url"],
        "cam_on": eff_cam,
    }
    call_data = _serialize_group_call(gc)
    await manager.send_to_user(uid, {"event": "group_call_joined", "group_id": gid, "call": call_data})
    await _broadcast_group_call_state(gid)

    if is_new and ring_others:
        for muid in member_ids:
            if muid == uid:
                continue
            if manager.is_online(muid):
                await manager.send_to_user(
                    muid,
                    {
                        "event": "group_call_incoming",
                        "group_id": gid,
                        "group_name": gmeta["name"],
                        "room_id": gc["room_id"],
                        "call_type": gc["call_type"],
                        "from_id": uid,
                        "from_name": ub["username"],
                        "call": call_data,
                    },
                )
            # Also push to iPhone/Android Lock Screen if subscribed (even when app is backgrounded!)
            if _get_user_push_subs(muid):
                c_lbl = "📹 Incoming Group Video Call" if gc["call_type"] == "video" else "📞 Incoming Group Voice Call"
                gc_push = {
                    "title": f"{c_lbl} — {gmeta['name']}",
                    "body": f"{ub['username']} is calling. Tap to Join!",
                    "tag": f"grpcall_{gc['room_id']}_0",
                    "room_id": gc["room_id"],
                    "group_id": gid,
                    "call_type": gc["call_type"],
                    "url": f"/?join_group_call={urllib.parse.quote(gid)}",
                    "is_call": True,
                }
                _push_notify_user(muid, gc_push, ttl=45, urgency="high")
                asyncio.create_task(_repeat_group_call_push_ring(gid, gc["room_id"], muid, gc_push))


async def _leave_group_call(uid: str, gid: str):
    gc = _active_group_calls.get(gid)
    if not gc:
        return
    if uid in gc["participants"]:
        gc["participants"].pop(uid, None)
    if not gc["participants"]:
        ended = _active_group_calls.pop(gid, None)
        await _broadcast_group_call_state(gid)
        if ended:
            await _log_group_call_history(ended)
    else:
        await _broadcast_group_call_state(gid)


@app.get("/api/groups/{group_id}/call")
async def get_group_active_call(group_id: str):
    gid = group_id.strip().upper()
    gc = _active_group_calls.get(gid)
    return {
        "ok": True,
        "active": bool(gc),
        "call": _serialize_group_call(gc) if gc else None,
    }


@app.websocket("/ws_call/{room_id}/{user_id}")
async def call_media_websocket(ws: WebSocket, room_id: str, user_id: str):
    await ws.accept()
    uid = user_id.strip().upper()
    is_group_room = room_id.startswith("grpcall_")
    uid_bytes = uid.encode("utf-8")[:64]
    room = _call_rooms.setdefault(room_id, set())
    room.add(ws)
    try:
        while True:
            data = await ws.receive_bytes()
            if not data:
                continue
            if is_group_room and data[0] in (1, 2):
                # Tag group call binary frame with sender user_id:
                # 0x11 = Group Audio, 0x12 = Group Video, [1B uid_len][uid][payload]
                out = bytes([data[0] + 0x10, len(uid_bytes)]) + uid_bytes + data[1:]
            else:
                out = data
            for p_ws in list(room):
                if p_ws is not ws:
                    try:
                        await p_ws.send_bytes(out)
                    except Exception:
                        pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        r = _call_rooms.get(room_id)
        if r and ws in r:
            r.discard(ws)
            if not r:
                _call_rooms.pop(room_id, None)
        if is_group_room:
            parts = room_id.split("_")
            if len(parts) >= 3:
                gid_clean = "_".join(parts[1:-1]).upper()
                if gid_clean in _active_group_calls and uid in _active_group_calls[gid_clean]["participants"]:
                    await _leave_group_call(uid, gid_clean)


# ==============================================================================
# EMBEDDED BACKGROUND SERVER LAUNCHER (USED BY ADMIN APP)
# ==============================================================================
def start_server_in_background(host: str = "0.0.0.0", port: int = DEFAULT_PORT) -> bool:
    """Starts Uvicorn server in a daemon thread if not already listening on port."""
    # Check if already running locally
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
        s.close()
        return False  # Already running
    except Exception:
        pass

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    return True


if __name__ == "__main__":
    print(f"Starting Tool Chat LAN Server on http://{get_lan_ip()}:{DEFAULT_PORT} ...")
    uvicorn.run(app, host="0.0.0.0", port=DEFAULT_PORT)
