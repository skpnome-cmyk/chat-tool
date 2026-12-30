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
import email.utils
import hashlib
import hmac
import html as _html
import http.client
import io
import ipaddress
import json
import os
import random
import re
import secrets
import shutil
import smtplib
import socket
import sqlite3
import ssl
import string
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
import xml.etree.ElementTree as ET
import zipfile
from email.message import EmailMessage
from typing import Dict, List, Optional, Set

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask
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


_APP_TZ = datetime.timezone(datetime.timedelta(hours=int(os.environ.get("TOOL_CHAT_TZ_OFFSET", "7"))))


def _now_dt() -> datetime.datetime:
    return datetime.datetime.now(_APP_TZ)


def _now_str() -> str:
    return _now_dt().strftime("%Y-%m-%d %H:%M:%S")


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

            CREATE TABLE IF NOT EXISTS group_join_requests (
                group_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                invited_by TEXT DEFAULT '',
                via_code TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                reviewed_by TEXT DEFAULT '',
                reviewed_at TEXT DEFAULT '',
                PRIMARY KEY (group_id, user_id)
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

            CREATE TABLE IF NOT EXISTS user_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                session_token TEXT DEFAULT '',
                ip TEXT DEFAULT '',
                city TEXT DEFAULT '',
                country TEXT DEFAULT '',
                isp TEXT DEFAULT '',
                user_agent TEXT DEFAULT '',
                device_label TEXT DEFAULT '',
                platform TEXT DEFAULT '',
                source TEXT DEFAULT 'login',
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL,
                last_seen TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_user_sessions_uid ON user_sessions(user_id, last_seen);

            CREATE TABLE IF NOT EXISTS blocked_users (
                user_id TEXT NOT NULL,
                blocked_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, blocked_id)
            );

            CREATE TABLE IF NOT EXISTS user_stickers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT DEFAULT 'Custom Sticker',
                sound_url TEXT DEFAULT '',
                sound_name TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(user_id, url)
            );

            CREATE TABLE IF NOT EXISTS otp_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL,
                purpose TEXT NOT NULL,
                target TEXT NOT NULL,
                display_target TEXT DEFAULT '',
                code_hash TEXT NOT NULL,
                attempts INTEGER DEFAULT 0,
                used INTEGER DEFAULT 0,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_otp_lookup ON otp_codes(channel, purpose, target, created_at);

            CREATE TABLE IF NOT EXISTS stories (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                story_type TEXT DEFAULT 'image',
                media_url TEXT DEFAULT '',
                text_content TEXT DEFAULT '',
                bg_style TEXT DEFAULT '',
                text_color TEXT DEFAULT '#ffffff',
                font_style TEXT DEFAULT 'bold',
                privacy TEXT DEFAULT 'friends',
                overlays_json TEXT DEFAULT '[]',
                music_url TEXT DEFAULT '',
                music_title TEXT DEFAULT '',
                music_artist TEXT DEFAULT '',
                music_start REAL DEFAULT 0,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_stories_expires ON stories(expires_at, created_at);

            CREATE TABLE IF NOT EXISTS story_views (
                story_id TEXT NOT NULL,
                viewer_id TEXT NOT NULL,
                reaction TEXT DEFAULT '',
                viewed_at TEXT NOT NULL,
                PRIMARY KEY (story_id, viewer_id)
            );
            CREATE INDEX IF NOT EXISTS idx_story_views_sid ON story_views(story_id);

            CREATE TABLE IF NOT EXISTS user_notes (
                user_id TEXT PRIMARY KEY,
                text_content TEXT DEFAULT '',
                music_url TEXT DEFAULT '',
                music_title TEXT DEFAULT '',
                music_artist TEXT DEFAULT '',
                privacy TEXT DEFAULT 'friends',
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_user_notes_exp ON user_notes(expires_at);

            CREATE TABLE IF NOT EXISTS bots (
                bot_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL,
                username TEXT DEFAULT '',
                bio TEXT DEFAULT '',
                avatar_url TEXT DEFAULT '',
                token TEXT UNIQUE NOT NULL,
                webhook_url TEXT DEFAULT '',
                webhook_secret TEXT DEFAULT '',
                commands_json TEXT DEFAULT '[]',
                auto_replies_json TEXT DEFAULT '[]',
                group_all_messages INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bot_updates (
                update_id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                consumed INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_bot_updates_bid ON bot_updates(bot_id, update_id);

            CREATE TABLE IF NOT EXISTS feed_posts (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                caption TEXT DEFAULT '',
                media_json TEXT DEFAULT '[]',
                privacy TEXT DEFAULT 'public',
                created_at TEXT NOT NULL,
                updated_at TEXT DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_feed_posts_created ON feed_posts(created_at DESC);

            CREATE TABLE IF NOT EXISTS feed_reactions (
                post_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                reaction TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (post_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_feed_reactions_pid ON feed_reactions(post_id);

            CREATE TABLE IF NOT EXISTS feed_comments (
                id TEXT PRIMARY KEY,
                post_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_feed_comments_pid ON feed_comments(post_id, created_at);

            CREATE TABLE IF NOT EXISTS user_notifications (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                notif_type TEXT NOT NULL,
                post_id TEXT DEFAULT '',
                reaction TEXT DEFAULT '',
                message TEXT DEFAULT '',
                is_read INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_user_notifs_uid ON user_notifications(user_id, created_at DESC);
            """
        )
        # Auto-migrate existing DBs to include seen_by, album_id, auth & story media columns
        story_cols = [r["name"] for r in cur.execute("PRAGMA table_info(stories)").fetchall()]
        for col_name, col_def in (
            ("overlays_json", "TEXT DEFAULT '[]'"),
            ("music_url", "TEXT DEFAULT ''"),
            ("music_title", "TEXT DEFAULT ''"),
            ("music_artist", "TEXT DEFAULT ''"),
            ("music_start", "REAL DEFAULT 0"),
        ):
            if col_name not in story_cols:
                cur.execute(f"ALTER TABLE stories ADD COLUMN {col_name} {col_def}")
        msg_cols = [r["name"] for r in cur.execute("PRAGMA table_info(messages)").fetchall()]
        bot_cols = [r["name"] for r in cur.execute("PRAGMA table_info(bots)").fetchall()]
        if "group_all_messages" not in bot_cols:
            cur.execute("ALTER TABLE bots ADD COLUMN group_all_messages INTEGER DEFAULT 1")
        if "seen_by" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN seen_by TEXT DEFAULT '[]'")
        if "album_id" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN album_id TEXT DEFAULT ''")
        if "transcript" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN transcript TEXT DEFAULT ''")
        if "edited" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN edited INTEGER DEFAULT 0")
        if "is_pinned" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN is_pinned INTEGER DEFAULT 0")
        if "reactions" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN reactions TEXT DEFAULT '{}'")
        if "live_until" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN live_until TEXT DEFAULT ''")
        if "reply_markup" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN reply_markup TEXT DEFAULT ''")
        if "hidden_for" not in msg_cols:
            cur.execute("ALTER TABLE messages ADD COLUMN hidden_for TEXT DEFAULT '[]'")

        user_cols = [r["name"] for r in cur.execute("PRAGMA table_info(users)").fetchall()]
        for col_name, col_def in (
            ("password_hash", "TEXT DEFAULT ''"),
            ("recovery_hash", "TEXT DEFAULT ''"),
            ("reset_requested", "INTEGER DEFAULT 0"),
            ("reset_note", "TEXT DEFAULT ''"),
            ("session_token", "TEXT DEFAULT ''"),
            ("phone", "TEXT DEFAULT ''"),
            ("email", "TEXT DEFAULT ''"),
            ("phone_verified", "INTEGER DEFAULT 0"),
            ("email_verified", "INTEGER DEFAULT 0"),
            ("last_ip", "TEXT DEFAULT ''"),
            ("last_lat", "REAL DEFAULT NULL"),
            ("last_lon", "REAL DEFAULT NULL"),
            ("last_city", "TEXT DEFAULT ''"),
            ("last_country", "TEXT DEFAULT ''"),
            ("last_isp", "TEXT DEFAULT ''"),
            ("last_loc_source", "TEXT DEFAULT ''"),
            ("last_loc_at", "TEXT DEFAULT ''"),
            ("call_cleared_at", "TEXT DEFAULT ''"),
            ("two_step_enabled", "INTEGER DEFAULT 0"),
            ("two_step_hash", "TEXT DEFAULT ''"),
            ("two_step_hint", "TEXT DEFAULT ''"),
            ("two_step_email", "TEXT DEFAULT ''"),
            ("auto_delete_hours", "INTEGER DEFAULT 0"),
            ("passcode_enabled", "INTEGER DEFAULT 0"),
            ("passcode_hash", "TEXT DEFAULT ''"),
            ("passkeys_json", "TEXT DEFAULT '[]'"),
            ("privacy_email", "TEXT DEFAULT 'friends'"),
            ("privacy_phone", "TEXT DEFAULT 'friends'"),
            ("privacy_last_seen", "TEXT DEFAULT 'everybody'"),
            ("cover_url", "TEXT DEFAULT ''"),
            ("bio", "TEXT DEFAULT ''"),
            ("chat_bg_default", "TEXT DEFAULT ''"),
        ):
            if col_name not in user_cols:
                cur.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")

        grp_cols = [r["name"] for r in cur.execute("PRAGMA table_info(groups)").fetchall()]
        had_welcome_enabled = "welcome_enabled" in grp_cols
        for col_name, col_def in (
            ("avatar_url", "TEXT DEFAULT ''"),
            ("cover_url", "TEXT DEFAULT ''"),
            ("description", "TEXT DEFAULT ''"),
            ("group_type", "TEXT DEFAULT 'Private'"),
            ("history_visible", "INTEGER DEFAULT 0"),
            ("reactions", "TEXT DEFAULT 'All'"),
            ("welcome_msg", "TEXT DEFAULT ''"),
            ("welcome_enabled", "INTEGER DEFAULT 0"),
            ("approve_new_members", "INTEGER DEFAULT 0"),
            ("permissions_json", "TEXT DEFAULT ''"),
        ):
            if col_name not in grp_cols:
                cur.execute(f"ALTER TABLE groups ADD COLUMN {col_name} {col_def}")
        if not had_welcome_enabled:
            cur.execute("UPDATE groups SET welcome_enabled = 1 WHERE COALESCE(TRIM(welcome_msg),'') != ''")

        gm_cols = [r["name"] for r in cur.execute("PRAGMA table_info(group_members)").fetchall()]
        if "role" not in gm_cols:
            cur.execute("ALTER TABLE group_members ADD COLUMN role TEXT DEFAULT 'member'")
        if "restricted" not in gm_cols:
            cur.execute("ALTER TABLE group_members ADD COLUMN restricted INTEGER DEFAULT 0")

        us_cols = [r["name"] for r in cur.execute("PRAGMA table_info(user_stickers)").fetchall()]
        if "sound_url" not in us_cols:
            cur.execute("ALTER TABLE user_stickers ADD COLUMN sound_url TEXT DEFAULT ''")
        if "sound_name" not in us_cols:
            cur.execute("ALTER TABLE user_stickers ADD COLUMN sound_name TEXT DEFAULT ''")

        cp_cols = [r["name"] for r in cur.execute("PRAGMA table_info(chat_prefs)").fetchall()]
        for col_name, col_def in (
            ("archived", "INTEGER DEFAULT 0"),
            ("muted_until", "TEXT DEFAULT ''"),
            ("sound_disabled", "INTEGER DEFAULT 0"),
            ("tone", "TEXT DEFAULT ''"),
            ("sharing_disabled", "INTEGER DEFAULT 0"),
            ("bg_json", "TEXT DEFAULT ''"),
        ):
            if col_name not in cp_cols:
                cur.execute(f"ALTER TABLE chat_prefs ADD COLUMN {col_name} {col_def}")

        # Startup hygiene: remove 0-member groups and any orphaned group records
        cur.execute("DELETE FROM groups WHERE group_id NOT IN (SELECT DISTINCT group_id FROM group_members)")
        cur.execute("DELETE FROM group_invite_links WHERE group_id NOT IN (SELECT group_id FROM groups)")
        cur.execute("DELETE FROM group_join_requests WHERE group_id NOT IN (SELECT group_id FROM groups)")
        cur.execute("DELETE FROM messages WHERE target_type = 'group' AND target_id NOT IN (SELECT group_id FROM groups)")
        cur.execute("DELETE FROM chat_prefs WHERE target_type = 'group' AND target_id NOT IN (SELECT group_id FROM groups)")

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

_nc_backup_lock = threading.Lock()
_nc_bg_started = False
_nc_last_run_ts = 0.0


def _load_nc_backup_config() -> dict:
    with _db_lock:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT k, v FROM app_settings WHERE k LIKE 'nc_%'"
        ).fetchall()
        conn.close()
    db_map = {r["k"]: r["v"] for r in rows}
    try:
        interval = max(5, int(db_map.get("nc_interval_min") or "60"))
    except Exception:
        interval = 60
    return {
        "enabled": db_map.get("nc_enabled") == "1",
        "url": (db_map.get("nc_url") or "").strip(),
        "user": (db_map.get("nc_user") or "").strip(),
        "password": (db_map.get("nc_pass") or "").strip(),
        "folder": (db_map.get("nc_folder") or "SivMeyChat_Backup").strip().strip("/") or "SivMeyChat_Backup",
        "interval_min": interval,
        "last_at": db_map.get("nc_last_at") or "",
        "last_status": db_map.get("nc_last_status") or "",
        "last_stats": db_map.get("nc_last_stats") or "",
    }


def _nc_dav_root(nc_url: str, nc_user: str) -> str:
    base = (nc_url or "").strip().rstrip("/")
    if not base:
        return ""
    if "/remote.php/dav/" in base:
        return base
    return f"{base}/remote.php/dav/files/{urllib.parse.quote(nc_user or '', safe='')}"


def _nc_webdav_req(method: str, url: str, user: str, pw: str, data: Optional[bytes] = None, headers: Optional[dict] = None, timeout: int = 25):
    hdrs = dict(headers or {})
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    hdrs["Authorization"] = f"Basic {token}"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as he:
        return he.code, he.read()


def _nc_ensure_dir(dav_root: str, rel_path: str, user: str, pw: str) -> tuple:
    cur = dav_root.rstrip("/")
    for part in [p for p in rel_path.strip("/").split("/") if p]:
        cur = f"{cur}/{urllib.parse.quote(part, safe='')}"
        st, body = _nc_webdav_req("MKCOL", cur, user, pw, timeout=15)
        if st not in (200, 201, 204, 301, 405, 409):
            return False, f"MKCOL {cur} -> HTTP {st}: {body[:120].decode('utf-8', 'replace')}"
    return True, cur


def _nc_list_remote_files(dir_url: str, user: str, pw: str) -> dict:
    prop_xml = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/><d:resourcetype/></d:prop></d:propfind>'
    )
    st, body = _nc_webdav_req(
        "PROPFIND",
        dir_url.rstrip("/") + "/",
        user,
        pw,
        data=prop_xml,
        headers={"Depth": "1", "Content-Type": "application/xml"},
        timeout=25,
    )
    out = {}
    if st not in (200, 207) or not body:
        return out
    try:
        root = ET.fromstring(body)
        for resp in root.iter():
            if not resp.tag.endswith("response"):
                continue
            href = ""
            size = -1
            is_dir = False
            for el in resp.iter():
                if el.tag.endswith("href") and el.text:
                    href = el.text.strip()
                elif el.tag.endswith("collection"):
                    is_dir = True
                elif el.tag.endswith("getcontentlength") and el.text:
                    try:
                        size = int(el.text.strip())
                    except Exception:
                        pass
            if is_dir or not href or href.endswith("/"):
                continue
            fname = urllib.parse.unquote(href.rstrip("/").split("/")[-1])
            if fname:
                out[fname] = size
    except Exception:
        pass
    return out


def _nc_test_connection_sync(nc_url: str, nc_user: str, nc_pass: str, nc_folder: str) -> dict:
    if not nc_url or not nc_user or not nc_pass:
        return {"ok": False, "error": "សូមបញ្ចូល Nextcloud URL, Username និង App Password!"}
    dav_root = _nc_dav_root(nc_url, nc_user)
    st, body = _nc_webdav_req("PROPFIND", dav_root.rstrip("/") + "/", nc_user, nc_pass, headers={"Depth": "0"}, timeout=15)
    if st not in (200, 207):
        msg = body[:180].decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        return {"ok": False, "error": f"WebDAV HTTP {st}: {msg or 'Unauthorized / Invalid URL'}"}
    ok_dir, info = _nc_ensure_dir(dav_root, nc_folder or "SivMeyChat_Backup", nc_user, nc_pass)
    if not ok_dir:
        return {"ok": False, "error": info}
    return {"ok": True, "message": f"✅ Connected to Nextcloud! Folder ready: /{nc_folder}"}


def _nc_put_file_streaming(put_url: str, user: str, pw: str, fpath: str, fsize: int, timeout: int = 300) -> int:
    """Streams a local file to Nextcloud WebDAV PUT in 512 KB chunks without loading large videos into RAM."""
    parsed = urllib.parse.urlparse(put_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    conn = (
        http.client.HTTPSConnection(host, port, timeout=timeout)
        if parsed.scheme == "https"
        else http.client.HTTPConnection(host, port, timeout=timeout)
    )
    try:
        conn.putrequest("PUT", path)
        conn.putheader("Authorization", f"Basic {token}")
        conn.putheader("Content-Length", str(fsize))
        conn.putheader("Content-Type", "application/octet-stream")
        conn.endheaders()
        with open(fpath, "rb") as uf:
            while True:
                chunk = uf.read(524288)
                if not chunk:
                    break
                conn.send(chunk)
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _run_nextcloud_backup_sync() -> dict:
    with _nc_backup_lock:
        t0 = time.time()
        cfg = _load_nc_backup_config()
        if not cfg["url"] or not cfg["user"] or not cfg["password"]:
            return {"ok": False, "error": "Nextcloud credentials not configured."}
        dav_root = _nc_dav_root(cfg["url"], cfg["user"])
        ok_db_dir, db_dir_url = _nc_ensure_dir(dav_root, f"{cfg['folder']}/db", cfg["user"], cfg["password"])
        if not ok_db_dir:
            raise RuntimeError(db_dir_url)
        ok_up_dir, up_dir_url = _nc_ensure_dir(dav_root, f"{cfg['folder']}/uploads", cfg["user"], cfg["password"])
        if not ok_up_dir:
            raise RuntimeError(up_dir_url)

        tmp_fd, tmp_path = tempfile.mkstemp(prefix="nc_snap_", suffix=".db")
        os.close(tmp_fd)
        try:
            src_conn = sqlite3.connect(DB_PATH, timeout=30)
            dst_conn = sqlite3.connect(tmp_path)
            with dst_conn:
                src_conn.backup(dst_conn)
            dst_conn.close()
            src_conn.close()
            with open(tmp_path, "rb") as f:
                db_bytes = f.read()
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

        today_tag = _now_dt().strftime("%Y-%m-%d")
        for db_name in ("chat_data_latest.db", f"chat_data_{today_tag}.db"):
            put_url = f"{db_dir_url}/{urllib.parse.quote(db_name, safe='')}"
            st, body = _nc_webdav_req(
                "PUT",
                put_url,
                cfg["user"],
                cfg["password"],
                data=db_bytes,
                headers={"Content-Type": "application/x-sqlite3"},
                timeout=60,
            )
            if st not in (200, 201, 204):
                raise RuntimeError(f"Upload {db_name} failed: HTTP {st}")

        remote_files = _nc_list_remote_files(up_dir_url, cfg["user"], cfg["password"])
        uploaded_cnt = 0
        skipped_cnt = 0
        if os.path.isdir(UPLOAD_DIR):
            for fname in sorted(os.listdir(UPLOAD_DIR)):
                fpath = os.path.join(UPLOAD_DIR, fname)
                if not os.path.isfile(fpath):
                    continue
                fsize = os.path.getsize(fpath)
                if fname in remote_files and remote_files[fname] == fsize:
                    skipped_cnt += 1
                    continue
                put_url = f"{up_dir_url}/{urllib.parse.quote(fname, safe='')}"
                st = _nc_put_file_streaming(put_url, cfg["user"], cfg["password"], fpath, fsize, timeout=300)
                if st in (200, 201, 204):
                    uploaded_cnt += 1

        elapsed = round(time.time() - t0, 2)
        now_s = _now_str()
        stats_s = f"DB: {round(len(db_bytes)/1024, 1)} KB | Uploads +{uploaded_cnt} new ({skipped_cnt} unchanged) | {elapsed}s"
        with _db_lock:
            conn = _get_conn()
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_at', ?)", (now_s,))
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_status', ?)", ("✅ Success",))
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_stats', ?)", (stats_s,))
            conn.commit()
            conn.close()
        return {
            "ok": True,
            "db_bytes": len(db_bytes),
            "uploads_uploaded": uploaded_cnt,
            "uploads_skipped": skipped_cnt,
            "elapsed_sec": elapsed,
            "last_at": now_s,
            "stats": stats_s,
        }


def _nc_backup_worker() -> None:
    global _nc_last_run_ts
    while True:
        time.sleep(30)
        try:
            cfg = _load_nc_backup_config()
            if not cfg["enabled"] or not cfg["url"] or not cfg["user"] or not cfg["password"]:
                continue
            if time.time() - _nc_last_run_ts < cfg["interval_min"] * 60:
                continue
            _nc_last_run_ts = time.time()
            _run_nextcloud_backup_sync()
        except Exception as exc:
            with _db_lock:
                conn = _get_conn()
                conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_at', ?)", (_now_str(),))
                conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_status', ?)", (f"❌ {str(exc)[:140]}",))
                conn.commit()
                conn.close()


def _start_nc_background_backup() -> None:
    global _nc_bg_started
    if _nc_bg_started:
        return
    _nc_bg_started = True
    threading.Thread(target=_nc_backup_worker, daemon=True, name="nc-backup-sync").start()


_start_nc_background_backup()


# ==============================================================================
# REAL-TIME WEBSOCKET CONNECTION MANAGER
# ==============================================================================
class ConnectionManager:
    def __init__(self):
        self.active: Dict[str, Set[WebSocket]] = {}
        self.ws_meta: Dict[WebSocket, dict] = {}

    async def connect(self, user_id: str, ws: WebSocket, meta: Optional[dict] = None):
        await ws.accept()
        self.active.setdefault(user_id, set()).add(ws)
        if meta:
            self.ws_meta[ws] = meta
        await self.broadcast_all(
            {"event": "presence", "user_id": user_id, "online": True}
        )

    async def disconnect(self, user_id: str, ws: WebSocket):
        self.ws_meta.pop(ws, None)
        sockets = self.active.get(user_id)
        if sockets and ws in sockets:
            sockets.discard(ws)
            if not sockets:
                self.active.pop(user_id, None)
                await self.broadcast_all(
                    {"event": "presence", "user_id": user_id, "online": False}
                )

    def get_user_ws_meta(self, user_id: str) -> List[dict]:
        sockets = list(self.active.get(user_id, []))
        out = []
        for ws in sockets:
            m = self.ws_meta.get(ws)
            if m:
                out.append(dict(m))
            else:
                out.append({"device_label": "Active Connection", "platform": "Web", "ip": "", "connected_at": ""})
        return out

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
            self.ws_meta.pop(ws, None)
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
    two_step_password: Optional[str] = ""
    two_step_otp: Optional[str] = ""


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
    cover_url: Optional[str] = None
    bio: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None


class QrLoginApproveReq(BaseModel):
    token: str
    user_id: str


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
    archived: Optional[bool] = None
    muted_until: Optional[str] = None
    sound_disabled: Optional[bool] = None
    tone: Optional[str] = None
    sharing_disabled: Optional[bool] = None


class DeleteChatReq(BaseModel):
    user_id: str
    target_type: str
    target_id: str


class ToggleBlockReq(BaseModel):
    user_id: str
    target_id: str
    blocked: Optional[bool] = None


def _is_blocked_pair(conn, u1: str, u2: str) -> tuple:
    """Returns (u1_blocked_u2, u2_blocked_u1)."""
    a = conn.execute(
        "SELECT 1 FROM blocked_users WHERE user_id = ? AND blocked_id = ?",
        (u1, u2),
    ).fetchone()
    b = conn.execute(
        "SELECT 1 FROM blocked_users WHERE user_id = ? AND blocked_id = ?",
        (u2, u1),
    ).fetchone()
    return (bool(a), bool(b))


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


def _parse_user_agent(ua: str) -> tuple:
    """Returns (device_label, platform) from a User-Agent string."""
    s = (ua or "").strip()
    sl = s.lower()
    if not s:
        return ("Unknown Device", "Unknown")

    if "iphone" in sl:
        platform = "iOS"
        dev = "iPhone"
    elif "ipad" in sl:
        platform = "iPadOS"
        dev = "iPad"
    elif "android" in sl:
        platform = "Android"
        m = re.search(r"Android\s+([0-9.]+);\s*([^;)]+)", s, re.I)
        model = m.group(2).strip() if m else "Android"
        if model.lower() in ("k", "mobile", "wv"):
            model = "Android"
        dev = f"{model}" if "android" in model.lower() else f"Android ({model[:28]})"
    elif "windows" in sl:
        platform = "Windows"
        dev = "Windows PC"
    elif "macintosh" in sl or "mac os x" in sl:
        platform = "macOS"
        dev = "Mac"
    elif "linux" in sl:
        platform = "Linux"
        dev = "Linux"
    elif "python" in sl or "toolchat" in sl or "okhttp" in sl or "dalvik" in sl:
        platform = "Desktop / App"
        dev = "Tool Chat App"
    else:
        platform = "Other"
        dev = s[:36]

    if "wv)" in sl or "; wv" in sl:
        browser = "App WebView"
    elif "edg/" in sl or "edga/" in sl or "edgios/" in sl:
        browser = "Edge"
    elif "opr/" in sl or "opera" in sl:
        browser = "Opera"
    elif "crios/" in sl or ("chrome/" in sl and "edg/" not in sl):
        browser = "Chrome"
    elif "fxios/" in sl or "firefox/" in sl:
        browser = "Firefox"
    elif "safari/" in sl and "chrome/" not in sl:
        browser = "Safari"
    elif "python" in sl or "toolchat" in sl:
        browser = "Native Client"
    else:
        browser = "Browser"

    return (f"{dev} • {browser}", platform)


def _record_user_session(
    uid: str,
    ip_str: str,
    user_agent: str = "",
    session_token: str = "",
    source: str = "login",
):
    if not uid:
        return
    uid = uid.strip().upper()
    ip_val = (ip_str or "").strip()
    ua_val = (user_agent or "").strip()[:360]
    device_label, platform = _parse_user_agent(ua_val)
    now = _now_str()
    tok_hint = (session_token or "").strip()
    try:
        with _db_lock:
            conn = _get_conn()
            u = conn.execute(
                "SELECT last_ip, last_city, last_country, last_isp FROM users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            city = (u["last_city"] or "") if (u and (u["last_ip"] or "") == ip_val) else ""
            country = (u["last_country"] or "") if (u and (u["last_ip"] or "") == ip_val) else ""
            isp = (u["last_isp"] or "") if (u and (u["last_ip"] or "") == ip_val) else ""

            existing = conn.execute(
                """
                SELECT id FROM user_sessions
                WHERE user_id = ? AND ip = ? AND device_label = ? AND status = 'active'
                ORDER BY id DESC LIMIT 1
                """,
                (uid, ip_val, device_label),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE user_sessions
                    SET last_seen = ?, user_agent = CASE WHEN ? != '' THEN ? ELSE user_agent END,
                        session_token = CASE WHEN ? != '' THEN ? ELSE session_token END,
                        city = CASE WHEN ? != '' THEN ? ELSE city END,
                        country = CASE WHEN ? != '' THEN ? ELSE country END,
                        isp = CASE WHEN ? != '' THEN ? ELSE isp END,
                        source = ?
                    WHERE id = ?
                    """,
                    (now, ua_val, ua_val, tok_hint, tok_hint, city, city, country, country, isp, isp, source, existing["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_sessions
                    (user_id, session_token, ip, city, country, isp, user_agent, device_label, platform, source, status, created_at, last_seen)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (uid, tok_hint, ip_val, city, country, isp, ua_val, device_label, platform, source, now, now),
                )
                # Trim old session rows beyond 100 per user
                conn.execute(
                    """
                    DELETE FROM user_sessions
                    WHERE user_id = ? AND id NOT IN (
                        SELECT id FROM user_sessions WHERE user_id = ? ORDER BY id DESC LIMIT 100
                    )
                    """,
                    (uid, uid),
                )
            conn.commit()
            conn.close()
    except Exception:
        pass


def _get_user_sessions_report(uid: str):
    uid = uid.strip().upper()
    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute(
            """
            SELECT user_id, username, role, status, avatar_url,
                   COALESCE(phone, '') AS phone, COALESCE(email, '') AS email,
                   last_ip, last_city, last_country, last_isp, last_loc_source, last_loc_at, created_at
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not u_row:
            conn.close()
            return None
        sess_rows = conn.execute(
            """
            SELECT id, session_token, ip, city, country, isp, user_agent, device_label, platform, source, status, created_at, last_seen
            FROM user_sessions WHERE user_id = ?
            ORDER BY last_seen DESC, id DESC LIMIT 100
            """,
            (uid,),
        ).fetchall()
        push_rows = conn.execute(
            """
            SELECT endpoint, user_agent, created_at
            FROM push_subscriptions WHERE user_id = ?
            ORDER BY created_at DESC
            """,
            (uid,),
        ).fetchall()
        conn.close()

    user_info = dict(u_row)
    sessions = []
    for r in sess_rows:
        d = dict(r)
        st_tok = d.get("session_token") or ""
        d["session_token"] = (st_tok[:8] + "...") if len(st_tok) > 8 else st_tok
        sessions.append(d)
    # Fallback legacy record if user logged in before user_sessions table existed
    if not sessions and (user_info.get("last_ip") or user_info.get("last_loc_at")):
        sessions.append(
            {
                "id": 0,
                "session_token": "",
                "ip": user_info.get("last_ip") or "",
                "city": user_info.get("last_city") or "",
                "country": user_info.get("last_country") or "",
                "isp": user_info.get("last_isp") or "",
                "user_agent": "",
                "device_label": "Last Known Device",
                "platform": "Unknown",
                "source": user_info.get("last_loc_source") or "legacy",
                "status": "active" if manager.is_online(uid) else "historical",
                "created_at": user_info.get("created_at") or "",
                "last_seen": user_info.get("last_loc_at") or user_info.get("created_at") or "",
            }
        )

    push_devices = []
    for pr in push_rows:
        dev_label, plat = _parse_user_agent(pr["user_agent"] or "")
        ep = pr["endpoint"] or ""
        try:
            ep_host = urllib.parse.urlparse(ep).netloc
        except Exception:
            ep_host = ""
        push_devices.append(
            {
                "device_label": dev_label,
                "platform": plat,
                "user_agent": pr["user_agent"] or "",
                "push_service": ep_host,
                "created_at": pr["created_at"] or "",
            }
        )

    live_conns = manager.get_user_ws_meta(uid)
    return {
        "ok": True,
        "exported_at": _now_str(),
        "user": user_info,
        "online": manager.is_online(uid),
        "live_connections": live_conns,
        "sessions": sessions,
        "push_devices": push_devices,
        "total_sessions": len(sessions),
        "total_live": len(live_conns),
        "total_push_devices": len(push_devices),
    }


def _render_sessions_html(report: dict) -> str:
    u = report["user"]
    e = _html.escape
    live_rows = ""
    for i, c in enumerate(report.get("live_connections") or [], 1):
        live_rows += (
            f"<tr><td>{i}</td><td><span class='badge on'>LIVE</span></td>"
            f"<td>{e(c.get('device_label') or '-')}</td><td>{e(c.get('platform') or '-')}</td>"
            f"<td>{e(c.get('ip') or '-')}</td><td>{e(c.get('connected_at') or '-')}</td></tr>"
        )
    if not live_rows:
        live_rows = "<tr><td colspan='6' style='text-align:center;color:#64748b;'>No live WebSocket connections right now.</td></tr>"

    sess_rows = ""
    for i, s in enumerate(report.get("sessions") or [], 1):
        loc = ", ".join([x for x in (s.get("city"), s.get("country")) if x]) or "-"
        st = (s.get("status") or "active").lower()
        cls = "on" if st == "active" else "off"
        sess_rows += (
            f"<tr><td>{i}</td><td><span class='badge {cls}'>{e(st.upper())}</span></td>"
            f"<td><b>{e(s.get('device_label') or '-')}</b><div class='sub'>{e((s.get('user_agent') or '')[:120])}</div></td>"
            f"<td>{e(s.get('ip') or '-')}</td><td>{e(loc)}</td><td>{e(s.get('isp') or '-')}</td>"
            f"<td>{e(s.get('created_at') or '-')}</td><td>{e(s.get('last_seen') or '-')}</td></tr>"
        )
    if not sess_rows:
        sess_rows = "<tr><td colspan='8' style='text-align:center;color:#64748b;'>No recorded sessions yet.</td></tr>"

    push_rows = ""
    for i, p in enumerate(report.get("push_devices") or [], 1):
        push_rows += (
            f"<tr><td>{i}</td><td>{e(p.get('device_label') or '-')}</td>"
            f"<td>{e(p.get('platform') or '-')}</td><td>{e(p.get('push_service') or '-')}</td>"
            f"<td>{e(p.get('created_at') or '-')}</td></tr>"
        )
    if not push_rows:
        push_rows = "<tr><td colspan='5' style='text-align:center;color:#64748b;'>No Push notification devices registered.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sessions Backup — {e(u['user_id'])}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Khmer OS Siemreap",sans-serif;background:#f1f5f9;color:#0f172a;margin:0;padding:24px;}}
.wrap{{max-width:1100px;margin:0 auto;}}
.hdr{{background:linear-gradient(135deg,#00557f,#008dce);color:#fff;padding:22px 26px;border-radius:14px;margin-bottom:20px;box-shadow:0 8px 24px rgba(0,85,127,0.18);}}
.hdr h1{{margin:0 0 8px;font-size:21px;}}
.hdr .meta{{font-size:13px;opacity:.92;line-height:1.6;}}
.card{{background:#fff;border-radius:12px;padding:18px 20px;margin-bottom:18px;box-shadow:0 2px 10px rgba(15,23,42,.06);overflow-x:auto;}}
.card h2{{margin:0 0 12px;font-size:15.5px;color:#00557f;}}
table{{width:100%;border-collapse:collapse;font-size:13px;}}
th,td{{padding:9px 10px;border-bottom:1px solid #e2e8f0;text-align:left;vertical-align:top;}}
th{{background:#f0f9ff;color:#0369a1;font-weight:700;white-space:nowrap;}}
.sub{{font-size:11px;color:#64748b;margin-top:2px;word-break:break-all;}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;}}
.badge.on{{background:#dcfce7;color:#15803d;}}
.badge.off{{background:#fee2e2;color:#b91c1c;}}
</style></head><body><div class="wrap">
<div class="hdr">
  <h1>🖥️ Tool Chat — All Sessions Backup</h1>
  <div class="meta">
    <b>Agent:</b> {e(u.get('username') or u['user_id'])} (<code>{e(u['user_id'])}</code>) &nbsp;|&nbsp;
    <b>Status:</b> {e((u.get('status') or 'active').upper())} ({'ONLINE' if report.get('online') else 'OFFLINE'}) &nbsp;|&nbsp;
    <b>Mobile:</b> {e(u.get('phone') or '-')} &nbsp;|&nbsp; <b>Email:</b> {e(u.get('email') or '-')}<br>
    <b>Exported At:</b> {e(report.get('exported_at') or '')} &nbsp;|&nbsp;
    <b>Live Connections:</b> {report.get('total_live',0)} &nbsp;|&nbsp;
    <b>Session History:</b> {report.get('total_sessions',0)} &nbsp;|&nbsp;
    <b>Push Devices:</b> {report.get('total_push_devices',0)}
  </div>
</div>
<div class="card"><h2>🟢 Live Active Connections ({report.get('total_live',0)})</h2>
<table><thead><tr><th>#</th><th>State</th><th>Device / Browser</th><th>Platform</th><th>IP Address</th><th>Connected At</th></tr></thead><tbody>{live_rows}</tbody></table></div>
<div class="card"><h2>📜 Session History ({report.get('total_sessions',0)})</h2>
<table><thead><tr><th>#</th><th>Status</th><th>Device / Browser</th><th>IP Address</th><th>Location</th><th>ISP</th><th>First Seen</th><th>Last Seen</th></tr></thead><tbody>{sess_rows}</tbody></table></div>
<div class="card"><h2>🔔 Registered Push Notification Devices ({report.get('total_push_devices',0)})</h2>
<table><thead><tr><th>#</th><th>Device / Browser</th><th>Platform</th><th>Push Service</th><th>Registered At</th></tr></thead><tbody>{push_rows}</tbody></table></div>
</div></body></html>"""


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


class GroupCallEndHttpReq(BaseModel):
    user_id: str
    room_id: Optional[str] = ""
    end_all: Optional[bool] = False


class VoiceTranscribeReq(BaseModel):
    lang: Optional[str] = "km-KH"
    force: Optional[bool] = False


class MessageEditReq(BaseModel):
    requester_id: str
    content: str


class MessagePinReq(BaseModel):
    requester_id: str
    pinned: Optional[bool] = None


class BatchDeleteReq(BaseModel):
    requester_id: str
    msg_ids: List[int]
    delete_for_all: bool = True


class ClearCallsReq(BaseModel):
    user_id: str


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
            "SELECT muted, COALESCE(muted_until,'') AS muted_until, COALESCE(sound_disabled,0) AS sound_disabled FROM chat_prefs WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (user_id.strip().upper(), target_type, target_id.strip().upper()),
        ).fetchone()
        conn.close()
    if not r:
        return False
    if r["muted"] or r["sound_disabled"]:
        return True
    mu = (r["muted_until"] or "").strip()
    if mu and mu > _now_str():
        return True
    return False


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
    setup_p = _find_download_file("Siv_Mey_Chat_Setup.exe")
    exe_p = _find_download_file("Tool_Chat_Agent.exe")
    win_p = setup_p or exe_p
    win_url = "/download/Siv_Mey_Chat_Setup.exe" if setup_p else "/download/Tool_Chat_Agent.exe"
    return {
        "ok": True,
        "ios_profile_url": "/download/Tool_Chat.mobileconfig",
        "android_apk_available": bool(apk_p),
        "android_apk_url": "/download/Tool_Chat.apk",
        "android_apk_kb": round(os.path.getsize(apk_p) / 1024.0, 1) if apk_p else 0,
        "windows_setup_available": bool(setup_p),
        "windows_setup_url": "/download/Siv_Mey_Chat_Setup.exe",
        "windows_setup_mb": round(os.path.getsize(setup_p) / (1024.0 * 1024.0), 2) if setup_p else 0,
        "windows_exe_available": bool(win_p),
        "windows_exe_url": win_url,
        "windows_exe_mb": round(os.path.getsize(win_p) / (1024.0 * 1024.0), 2) if win_p else 0,
        "windows_agent_available": bool(exe_p),
        "windows_agent_mb": round(os.path.getsize(exe_p) / (1024.0 * 1024.0), 2) if exe_p else 0,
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


@app.get("/download/Siv_Mey_Chat_Setup.exe")
async def download_windows_setup_exe():
    setup_p = _find_download_file("Siv_Mey_Chat_Setup.exe") or _find_download_file("Tool_Chat_Agent.exe")
    if not setup_p:
        raise HTTPException(status_code=404, detail="Siv_Mey_Chat_Setup.exe not found on server")
    return FileResponse(
        setup_p,
        media_type="application/octet-stream",
        filename=os.path.basename(setup_p),
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/download/Tool_Chat_Agent.exe")
async def download_windows_exe():
    exe_p = _find_download_file("Tool_Chat_Agent.exe") or _find_download_file("Siv_Mey_Chat_Setup.exe")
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
    low = safe.lower()
    for rel in (safe, os.path.join("icon", safe)):
        p = _find_web_asset(rel)
        if p:
            if low.endswith(".css"):
                return FileResponse(p, media_type="text/css; charset=utf-8")
            if low.endswith(".js"):
                return FileResponse(p, media_type="application/javascript; charset=utf-8")
            return FileResponse(p)
    raise HTTPException(status_code=404, detail="Asset not found")


def _emoji_media_type(fn: str) -> str:
    low = fn.lower()
    if low.endswith(".webp"):
        return "image/webp"
    if low.endswith(".gif"):
        return "image/gif"
    if low.endswith(".json"):
        return "application/json"
    return "image/png"


@app.get("/static/emoji3d/{filename}")
async def serve_emoji_3d_asset(filename: str):
    safe = os.path.basename(filename)
    p = _find_web_asset(os.path.join("icon", "emoji3d", safe))
    if p:
        return FileResponse(p, media_type=_emoji_media_type(safe), headers={"Cache-Control": "public, max-age=604800"})
    raise HTTPException(status_code=404, detail="Emoji asset not found")


@app.get("/static/emoji3d_anim/{filename}")
async def serve_emoji_3d_anim_asset(filename: str):
    safe = os.path.basename(filename)
    p = _find_web_asset(os.path.join("icon", "emoji3d_anim", safe))
    if p:
        return FileResponse(p, media_type=_emoji_media_type(safe), headers={"Cache-Control": "public, max-age=604800"})
    if safe.lower().endswith(".png"):
        webp_name = safe[:-4] + ".webp"
        p_webp = _find_web_asset(os.path.join("icon", "emoji3d_anim", webp_name))
        if p_webp:
            return FileResponse(p_webp, media_type="image/webp", headers={"Cache-Control": "public, max-age=604800"})
    raise HTTPException(status_code=404, detail="Animated emoji asset not found")


@app.get("/static/stickers/{pack_id}/{filename}")
async def serve_sticker_asset(pack_id: str, filename: str):
    safe_pack = re.sub(r"[^a-zA-Z0-9_-]", "", pack_id or "")
    safe_file = os.path.basename(filename or "")
    if not safe_pack or not safe_file:
        raise HTTPException(status_code=404, detail="Sticker not found")
    p = _find_web_asset(os.path.join("icon", "stickers", safe_pack, safe_file))
    if p:
        return FileResponse(p, media_type=_emoji_media_type(safe_file), headers={"Cache-Control": "public, max-age=604800"})
    raise HTTPException(status_code=404, detail="Sticker not found")


class CustomStickerReq(BaseModel):
    user_id: str
    url: str
    title: str = "Custom Sticker"
    sound_url: str = ""
    sound_name: str = ""


def _fetch_user_custom_stickers(conn, uid: str) -> list:
    rows = conn.execute(
        "SELECT id, url, COALESCE(title,'Custom Sticker') AS title, COALESCE(sound_url,'') AS sound_url, COALESCE(sound_name,'') AS sound_name, created_at FROM user_stickers WHERE user_id = ? ORDER BY id DESC LIMIT 60",
        (uid,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "url": r["url"],
            "title": r["title"],
            "sound_url": r["sound_url"],
            "sound_name": r["sound_name"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


@app.get("/api/stickers/custom/{user_id}")
async def get_user_custom_stickers(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        items = _fetch_user_custom_stickers(conn, uid)
        conn.close()
    return {"ok": True, "stickers": items}


@app.post("/api/stickers/custom")
async def save_user_custom_sticker(req: CustomStickerReq):
    uid = req.user_id.strip().upper()
    url = (req.url or "").strip()
    title = (req.title or "Custom Sticker").strip()[:80]
    sound_url = (req.sound_url or "").strip()
    sound_name = (req.sound_name or "").strip()[:60]
    if not uid or not url:
        raise HTTPException(status_code=400, detail="Missing user_id or url")
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        conn.execute(
            """
            INSERT INTO user_stickers (user_id, url, title, sound_url, sound_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, url) DO UPDATE SET
                title = excluded.title,
                sound_url = excluded.sound_url,
                sound_name = excluded.sound_name,
                created_at = excluded.created_at
            """,
            (uid, url, title, sound_url, sound_name, now),
        )
        conn.commit()
        items = _fetch_user_custom_stickers(conn, uid)
        conn.close()
    return {"ok": True, "stickers": items}


@app.delete("/api/stickers/custom")
async def delete_user_custom_sticker(req: CustomStickerReq):
    uid = req.user_id.strip().upper()
    url = (req.url or "").strip()
    if not uid or not url:
        raise HTTPException(status_code=400, detail="Missing user_id or url")
    with _db_lock:
        conn = _get_conn()
        conn.execute("DELETE FROM user_stickers WHERE user_id = ? AND url = ?", (uid, url))
        conn.commit()
        items = _fetch_user_custom_stickers(conn, uid)
        conn.close()
    return {"ok": True, "stickers": items}


_GIF_SEARCH_CACHE: dict = {}
_GIF_CACHE_TTL_SEC = 600


def _search_tenor_gifs_sync(query: str) -> list:
    q = (query or "").strip().lower()
    now_ts = time.time()
    cached = _GIF_SEARCH_CACHE.get(q)
    if cached and (now_ts - cached[0]) < _GIF_CACHE_TTL_SEC:
        return cached[1]
    if q:
        slug = re.sub(r"[^a-z0-9]+", "-", q).strip("-")
        if not slug:
            slug = urllib.parse.quote(q)
        url = f"https://tenor.com/search/{slug}-gifs"
    else:
        url = "https://tenor.com/"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        html_txt = resp.read().decode("utf-8", "ignore")
    raw_urls = list(dict.fromkeys(re.findall(r"https://media\.tenor\.com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\.gif", html_txt)))
    items = []
    for u in raw_urls[:40]:
        slug_name = os.path.splitext(os.path.basename(u))[0].replace("-", " ").replace("_", " ").strip().title()
        items.append({"url": u, "title": slug_name[:40] or "GIF"})
    if len(_GIF_SEARCH_CACHE) > 200:
        _GIF_SEARCH_CACHE.clear()
    _GIF_SEARCH_CACHE[q] = (now_ts, items)
    return items


@app.get("/api/gifs/search")
async def search_gifs_endpoint(q: str = ""):
    try:
        items = await asyncio.to_thread(_search_tenor_gifs_sync, q)
        return {"ok": True, "query": q.strip(), "items": items}
    except Exception as e:
        return {"ok": False, "query": q.strip(), "items": [], "error": str(e)}


class GifFetchReq(BaseModel):
    url: str


def _fetch_tenor_gif_sync(raw_url: str) -> dict:
    u = (raw_url or "").strip()
    if not u.startswith("https://media.tenor.com/") or not u.lower().endswith(".gif"):
        raise HTTPException(status_code=400, detail="Unsupported GIF URL")
    h = hashlib.sha1(u.encode("utf-8")).hexdigest()[:10]
    base = re.sub(r"[^a-zA-Z0-9._-]", "_", os.path.basename(urllib.parse.urlsplit(u).path))[:60]
    if not base.lower().endswith(".gif"):
        base += ".gif"
    fname = f"gif_{h}_{base}"
    fpath = os.path.join(UPLOAD_DIR, fname)
    if os.path.exists(fpath) and os.path.getsize(fpath) > 64:
        return {"ok": True, "file_url": f"/uploads/{fname}", "file_name": fname, "file_size": os.path.getsize(fpath)}
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = resp.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="GIF too large")
    if not data.startswith(b"GIF8"):
        raise HTTPException(status_code=400, detail="Invalid GIF file")
    with open(fpath, "wb") as f:
        f.write(data)
    return {"ok": True, "file_url": f"/uploads/{fname}", "file_name": fname, "file_size": len(data)}


@app.post("/api/gifs/fetch")
async def fetch_gif_endpoint(req: GifFetchReq):
    return await asyncio.to_thread(_fetch_tenor_gif_sync, req.url)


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
        cur.execute("DELETE FROM group_join_requests WHERE user_id = ?", (uid,))
        _cleanup_empty_groups(conn)
        conn.commit()
        conn.close()

    await manager.kick_user(uid, "Your ID was deleted by Admin.")
    await manager.broadcast_all({"event": "users_updated"})
    return {"ok": True}


# ==============================================================================
# PRIVACY & SECURITY SETTINGS ENDPOINTS
# ==============================================================================
def _norm_privacy_scope(val: Optional[str], default: str = "friends") -> str:
    v = (val or "").strip().lower()
    if v in ("everybody", "all", "public"):
        return "everybody"
    if v in ("friend", "friends", "contacts"):
        return "friends"
    if v in ("nobody", "none", "only_me"):
        return "nobody"
    return default


def _can_view_privacy(scope: str, is_friend: bool, requester_uid: str = "", target_uid: str = "") -> bool:
    if requester_uid and target_uid and requester_uid == target_uid:
        return True
    s = _norm_privacy_scope(scope, "everybody")
    if s == "everybody":
        return True
    if s == "friends":
        return bool(is_friend)
    return False


class PrivacySecurityUpdateReq(BaseModel):
    user_id: str
    two_step_enabled: Optional[bool] = None
    two_step_password: Optional[str] = None
    two_step_hint: Optional[str] = None
    two_step_email: Optional[str] = None
    auto_delete_hours: Optional[int] = None
    passcode_enabled: Optional[bool] = None
    passcode: Optional[str] = None
    privacy_email: Optional[str] = None
    privacy_phone: Optional[str] = None
    privacy_last_seen: Optional[str] = None


class PasskeyAddReq(BaseModel):
    user_id: str
    label: Optional[str] = "Device Passkey"


class SessionRevokeReq(BaseModel):
    user_id: str
    session_id: Optional[int] = None
    revoke_all_others: Optional[bool] = False
    current_token: Optional[str] = ""


class UnblockReq(BaseModel):
    user_id: str
    target_id: str


@app.get("/api/privacy_security/{user_id}")
async def get_privacy_security_api(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT user_id,
                   COALESCE(phone,'') AS phone, COALESCE(email,'') AS email,
                   COALESCE(phone_verified,0) AS phone_verified,
                   COALESCE(email_verified,0) AS email_verified,
                   COALESCE(two_step_enabled,0) AS two_step_enabled,
                   COALESCE(two_step_hint,'') AS two_step_hint,
                   COALESCE(two_step_email,'') AS two_step_email,
                   COALESCE(auto_delete_hours,0) AS auto_delete_hours,
                   COALESCE(passcode_enabled,0) AS passcode_enabled,
                   COALESCE(passkeys_json,'[]') AS passkeys_json,
                   COALESCE(privacy_email,'friends') AS privacy_email,
                   COALESCE(privacy_phone,'friends') AS privacy_phone,
                   COALESCE(privacy_last_seen,'everybody') AS privacy_last_seen
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")

        blk_rows = conn.execute(
            """
            SELECT b.blocked_id, b.created_at, COALESCE(u.username, b.blocked_id) AS username, COALESCE(u.avatar_url,'') AS avatar_url
            FROM blocked_users b
            LEFT JOIN users u ON u.user_id = b.blocked_id
            WHERE b.user_id = ?
            ORDER BY b.created_at DESC
            """,
            (uid,),
        ).fetchall()
        conn.close()

    try:
        passkeys = json.loads(row["passkeys_json"] or "[]")
        if not isinstance(passkeys, list):
            passkeys = []
    except Exception:
        passkeys = []

    sess_report = _get_user_sessions_report(uid) or {}
    sessions = [s for s in (sess_report.get("sessions") or []) if (s.get("status") or "active") == "active"]
    live_conns = sess_report.get("live_connections") or []
    active_sess_count = max(len(sessions), len(live_conns))

    return {
        "ok": True,
        "two_step_enabled": bool(row["two_step_enabled"]),
        "two_step_hint": row["two_step_hint"] or "",
        "two_step_email": row["two_step_email"] or "",
        "auto_delete_hours": int(row["auto_delete_hours"] or 0),
        "passcode_enabled": bool(row["passcode_enabled"]),
        "passkeys": passkeys,
        "passkeys_count": len(passkeys),
        "blocked_users": [
            {
                "user_id": r["blocked_id"],
                "username": r["username"],
                "avatar_url": r["avatar_url"],
                "blocked_at": r["created_at"],
            }
            for r in blk_rows
        ],
        "blocked_count": len(blk_rows),
        "active_sessions": sessions,
        "live_connections": live_conns,
        "active_sessions_count": active_sess_count,
        "privacy_email": _norm_privacy_scope(row["privacy_email"], "friends"),
        "privacy_phone": _norm_privacy_scope(row["privacy_phone"], "friends"),
        "privacy_last_seen": _norm_privacy_scope(row["privacy_last_seen"], "everybody"),
        "phone": row["phone"] or "",
        "email": row["email"] or "",
        "phone_verified": bool(row["phone_verified"]),
        "email_verified": bool(row["email_verified"]),
    }


@app.post("/api/privacy_security/update")
async def update_privacy_security_api(req: PrivacySecurityUpdateReq):
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        cur = conn.cursor()
        if req.two_step_enabled is not None:
            if req.two_step_enabled:
                pw = (req.two_step_password or "").strip()
                if pw:
                    cur.execute(
                        "UPDATE users SET two_step_enabled = 1, two_step_hash = ?, two_step_hint = ? WHERE user_id = ?",
                        (_hash_secret(pw), (req.two_step_hint or "").strip()[:80], uid),
                    )
                else:
                    cur.execute("UPDATE users SET two_step_enabled = 1 WHERE user_id = ?", (uid,))
                if req.two_step_email is not None:
                    cur.execute(
                        "UPDATE users SET two_step_email = ? WHERE user_id = ?",
                        ((req.two_step_email or "").strip()[:120], uid),
                    )
            else:
                cur.execute("UPDATE users SET two_step_enabled = 0, two_step_hash = '', two_step_hint = '', two_step_email = '' WHERE user_id = ?", (uid,))
        elif req.two_step_email is not None:
            cur.execute(
                "UPDATE users SET two_step_email = ? WHERE user_id = ?",
                ((req.two_step_email or "").strip()[:120], uid),
            )
        if req.auto_delete_hours is not None:
            hrs = max(0, int(req.auto_delete_hours))
            cur.execute("UPDATE users SET auto_delete_hours = ? WHERE user_id = ?", (hrs, uid))
        if req.passcode_enabled is not None:
            if req.passcode_enabled:
                pc = (req.passcode or "").strip()
                if pc:
                    cur.execute(
                        "UPDATE users SET passcode_enabled = 1, passcode_hash = ? WHERE user_id = ?",
                        (_hash_secret(pc), uid),
                    )
                else:
                    cur.execute("UPDATE users SET passcode_enabled = 1 WHERE user_id = ?", (uid,))
            else:
                cur.execute("UPDATE users SET passcode_enabled = 0, passcode_hash = '' WHERE user_id = ?", (uid,))
        if req.privacy_email is not None:
            cur.execute("UPDATE users SET privacy_email = ? WHERE user_id = ?", (_norm_privacy_scope(req.privacy_email, "friends"), uid))
        if req.privacy_phone is not None:
            cur.execute("UPDATE users SET privacy_phone = ? WHERE user_id = ?", (_norm_privacy_scope(req.privacy_phone, "friends"), uid))
        if req.privacy_last_seen is not None:
            cur.execute("UPDATE users SET privacy_last_seen = ? WHERE user_id = ?", (_norm_privacy_scope(req.privacy_last_seen, "everybody"), uid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return await get_privacy_security_api(uid)


@app.post("/api/privacy_security/passkeys/add")
async def add_passkey_api(req: PasskeyAddReq):
    uid = req.user_id.strip().upper()
    lbl = (req.label or "Device Passkey").strip()[:60]
    now = _now_str()
    pk_id = f"PK-{uuid.uuid4().hex[:10].upper()}"
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT COALESCE(passkeys_json,'[]') AS pk FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        try:
            pks = json.loads(row["pk"] or "[]")
            if not isinstance(pks, list):
                pks = []
        except Exception:
            pks = []
        pks.append({"id": pk_id, "label": lbl, "created_at": now})
        conn.execute("UPDATE users SET passkeys_json = ? WHERE user_id = ?", (json.dumps(pks, ensure_ascii=False), uid))
        conn.commit()
        conn.close()
    return {"ok": True, "passkeys": pks, "passkeys_count": len(pks)}


@app.delete("/api/privacy_security/passkeys/{user_id}/{pk_id}")
async def delete_passkey_api(user_id: str, pk_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT COALESCE(passkeys_json,'[]') AS pk FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        try:
            pks = [p for p in json.loads(row["pk"] or "[]") if p.get("id") != pk_id]
        except Exception:
            pks = []
        conn.execute("UPDATE users SET passkeys_json = ? WHERE user_id = ?", (json.dumps(pks, ensure_ascii=False), uid))
        conn.commit()
        conn.close()
    return {"ok": True, "passkeys": pks, "passkeys_count": len(pks)}


@app.post("/api/privacy_security/sessions/revoke")
async def revoke_user_session_self(req: SessionRevokeReq):
    uid = req.user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        if req.session_id:
            conn.execute(
                "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE id = ? AND user_id = ?",
                (now, int(req.session_id), uid),
            )
        elif req.revoke_all_others:
            cur_tok = (req.current_token or "").strip()
            if cur_tok:
                conn.execute(
                    "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE user_id = ? AND session_token != ? AND status = 'active'",
                    (now, uid, cur_tok),
                )
            else:
                conn.execute(
                    "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE user_id = ? AND status = 'active'",
                    (now, uid),
                )
        conn.commit()
        conn.close()
    return await get_privacy_security_api(uid)


@app.post("/api/privacy_security/unblock")
async def unblock_user_self(req: UnblockReq):
    uid = req.user_id.strip().upper()
    tid = req.target_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        conn.execute("DELETE FROM blocked_users WHERE user_id = ? AND blocked_id = ?", (uid, tid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return await get_privacy_security_api(uid)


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
            """
            SELECT user_id, username, role, status, avatar_url,
                   COALESCE(phone, '') AS phone, COALESCE(email, '') AS email,
                   COALESCE(phone_verified, 0) AS phone_verified,
                   COALESCE(email_verified, 0) AS email_verified
            FROM users WHERE user_id = 'ADMIN'
            """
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
            "cover_url": row["cover_url"] or "",
            "bio": row["bio"] or "",
            "phone": row["phone"] or "",
            "email": row["email"] or "",
            "phone_verified": bool(row["phone_verified"]),
            "email_verified": bool(row["email_verified"]),
        },
    }


_qr_login_tokens: dict = {}


def _cleanup_qr_login_tokens() -> None:
    now = time.time()
    stale = [k for k, v in list(_qr_login_tokens.items()) if now - float(v.get("created_ts", 0)) > 600]
    for k in stale:
        _qr_login_tokens.pop(k, None)


@app.post("/api/qr_login/create")
async def create_qr_login_token():
    _cleanup_qr_login_tokens()
    tok = secrets.token_urlsafe(18)
    now = time.time()
    _qr_login_tokens[tok] = {
        "status": "pending",
        "user_id": "",
        "created_ts": now,
        "expires_ts": now + 180,
    }
    return {"ok": True, "token": tok, "expires_in": 180}


@app.post("/api/qr_login/approve")
async def approve_qr_login_token(req: QrLoginApproveReq):
    _cleanup_qr_login_tokens()
    tok = (req.token or "").strip()
    uid = (req.user_id or "").strip().upper()
    entry = _qr_login_tokens.get(tok)
    if not entry or time.time() > float(entry.get("expires_ts", 0)):
        raise HTTPException(status_code=404, detail="QR code expired or invalid.")
    if entry.get("status") != "pending":
        raise HTTPException(status_code=400, detail="QR code already used.")
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, status FROM users WHERE user_id = ?", (uid,)).fetchone()
        conn.close()
    if not row or row["status"] != "active":
        raise HTTPException(status_code=403, detail="Account inactive or not found.")
    entry["status"] = "approved"
    entry["user_id"] = uid
    return {"ok": True, "message": "✅ QR Login approved!"}


@app.get("/api/qr_login/status/{token}")
async def get_qr_login_status(token: str, request: Request):
    _cleanup_qr_login_tokens()
    tok = (token or "").strip()
    entry = _qr_login_tokens.get(tok)
    if not entry or time.time() > float(entry.get("expires_ts", 0)):
        _qr_login_tokens.pop(tok, None)
        return {"ok": False, "status": "expired"}
    if entry.get("status") != "approved" or not entry.get("user_id"):
        return {"ok": True, "status": "pending"}

    uid = entry["user_id"]
    _qr_login_tokens.pop(tok, None)
    client_ip = _extract_client_ip(request.headers, request.client)
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT user_id, username, role, status, avatar_url, COALESCE(phone, '') AS phone,
                   COALESCE(email, '') AS email, session_token,
                   COALESCE(cover_url, '') AS cover_url, COALESCE(bio, '') AS bio,
                   COALESCE(phone_verified, 0) AS phone_verified,
                   COALESCE(email_verified, 0) AS email_verified
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not row or row["status"] != "active":
            conn.close()
            return {"ok": False, "status": "expired"}
        new_tok = row["session_token"] or ""
        if not new_tok:
            new_tok = secrets.token_urlsafe(32)
            conn.execute("UPDATE users SET session_token = ? WHERE user_id = ?", (new_tok, uid))
            conn.commit()
        conn.close()

    if client_ip:
        _record_user_ip(uid, client_ip)
    _record_user_session(
        uid,
        client_ip,
        request.headers.get("user-agent", ""),
        session_token=new_tok,
        source="qr_login",
    )
    return {
        "ok": True,
        "status": "approved",
        "token": new_tok,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "status": row["status"],
            "avatar_url": row["avatar_url"] or "",
            "cover_url": row["cover_url"] or "",
            "bio": row["bio"] or "",
            "phone": row["phone"] or "",
            "email": row["email"] or "",
            "phone_verified": bool(row["phone_verified"]),
            "email_verified": bool(row["email_verified"]),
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
            """
            SELECT user_id, username, role, status, avatar_url, COALESCE(phone, '') AS phone,
                   COALESCE(email, '') AS email, password_hash, session_token,
                   COALESCE(cover_url, '') AS cover_url, COALESCE(bio, '') AS bio,
                   COALESCE(phone_verified, 0) AS phone_verified,
                   COALESCE(email_verified, 0) AS email_verified,
                   COALESCE(two_step_enabled, 0) AS two_step_enabled,
                   COALESCE(two_step_hash, '') AS two_step_hash,
                   COALESCE(two_step_hint, '') AS two_step_hint
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()

        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="ID នេះមិនមានក្នុងប្រព័ន្ធទេ! សូមសុំ ID ពី Admin។")
        if row["status"] != "active":
            conn.close()
            raise HTTPException(status_code=403, detail="ID នេះត្រូវបានបិទ (Banned) ដោយ Admin!")
        if (row["role"] or "").lower() == "bot":
            conn.close()
            raise HTTPException(status_code=403, detail="Bot accounts use Bot API Token, not password login.")

        stored_hash = row["password_hash"] or ""
        stored_tok = row["session_token"] or ""

        authed = False
        # 1. Remembered Session Token login (supports BOTH primary users.session_token AND multi-device user_sessions tokens!)
        if tok:
            if stored_tok and hmac.compare_digest(tok, stored_tok):
                authed = True
            else:
                sess_match = conn.execute(
                    "SELECT id FROM user_sessions WHERE user_id = ? AND session_token = ? AND status = 'active' LIMIT 1",
                    (uid, tok),
                ).fetchone()
                if sess_match:
                    authed = True
            if not authed and not pw:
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

        # Two-Step Verification check for interactive password logins
        if not tok and int(row["two_step_enabled"] or 0) == 1 and row["two_step_hash"]:
            tfa_pw = (req.two_step_password or "").strip()
            tfa_otp = re.sub(r"\s+", "", (req.two_step_otp or "").strip())
            if tfa_otp:
                _consume_otp_or_raise(conn, uid, "email", ("two_step_login", "two_step_reset"), tfa_otp)
            elif not tfa_pw:
                conn.close()
                hint_txt = (row["two_step_hint"] or "").strip()
                raise HTTPException(
                    status_code=401,
                    detail=f"2FA_REQUIRED:{hint_txt}",
                )
            elif not _verify_secret(tfa_pw, row["two_step_hash"]):
                conn.close()
                raise HTTPException(
                    status_code=401,
                    detail="Two-Step Verification password incorrect!",
                )

        # Keep primary token stable across multi-device logins (ONLY issue new primary if empty)
        # so logging in on Device B never logs out Device A!
        if tok and authed:
            new_tok = tok
        elif stored_tok:
            new_tok = stored_tok
        else:
            new_tok = secrets.token_urlsafe(32)
            conn.execute("UPDATE users SET session_token = ? WHERE user_id = ?", (new_tok, uid))
        conn.commit()
        conn.close()

    if client_ip:
        _record_user_ip(uid, client_ip)
    _record_user_session(
        uid,
        client_ip,
        request.headers.get("user-agent", ""),
        session_token=new_tok,
        source="token_login" if tok else "password_login",
    )

    return {
        "ok": True,
        "token": new_tok,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "status": row["status"],
            "avatar_url": row["avatar_url"] or "",
            "cover_url": row["cover_url"] or "",
            "bio": row["bio"] or "",
            "phone": row["phone"] or "",
            "email": row["email"] or "",
            "phone_verified": bool(row["phone_verified"]),
            "email_verified": bool(row["email_verified"]),
        },
    }


_qr_login_tokens: dict = {}


def _cleanup_qr_login_tokens() -> None:
    now = time.time()
    stale = [k for k, v in list(_qr_login_tokens.items()) if now - float(v.get("created_ts", 0)) > 600]
    for k in stale:
        _qr_login_tokens.pop(k, None)


@app.post("/api/qr_login/create")
async def create_qr_login_token():
    _cleanup_qr_login_tokens()
    tok = secrets.token_urlsafe(18)
    now = time.time()
    _qr_login_tokens[tok] = {
        "status": "pending",
        "user_id": "",
        "created_ts": now,
        "expires_ts": now + 180,
    }
    return {"ok": True, "token": tok, "expires_in": 180}


@app.post("/api/qr_login/approve")
async def approve_qr_login_token(req: QrLoginApproveReq):
    _cleanup_qr_login_tokens()
    tok = (req.token or "").strip()
    uid = (req.user_id or "").strip().upper()
    entry = _qr_login_tokens.get(tok)
    if not entry or time.time() > float(entry.get("expires_ts", 0)):
        raise HTTPException(status_code=404, detail="QR code expired or invalid.")
    if entry.get("status") != "pending":
        raise HTTPException(status_code=400, detail="QR code already used.")
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, status FROM users WHERE user_id = ?", (uid,)).fetchone()
        conn.close()
    if not row or row["status"] != "active":
        raise HTTPException(status_code=403, detail="Account inactive or not found.")
    entry["status"] = "approved"
    entry["user_id"] = uid
    return {"ok": True, "message": "✅ QR Login approved!"}


@app.get("/api/qr_login/status/{token}")
async def get_qr_login_status(token: str, request: Request):
    _cleanup_qr_login_tokens()
    tok = (token or "").strip()
    entry = _qr_login_tokens.get(tok)
    if not entry or time.time() > float(entry.get("expires_ts", 0)):
        _qr_login_tokens.pop(tok, None)
        return {"ok": False, "status": "expired"}
    if entry.get("status") != "approved" or not entry.get("user_id"):
        return {"ok": True, "status": "pending"}

    uid = entry["user_id"]
    _qr_login_tokens.pop(tok, None)
    client_ip = _extract_client_ip(request.headers, request.client)
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT user_id, username, role, status, avatar_url, COALESCE(phone, '') AS phone,
                   COALESCE(email, '') AS email, session_token,
                   COALESCE(cover_url, '') AS cover_url, COALESCE(bio, '') AS bio,
                   COALESCE(phone_verified, 0) AS phone_verified,
                   COALESCE(email_verified, 0) AS email_verified
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not row or row["status"] != "active":
            conn.close()
            return {"ok": False, "status": "expired"}
        new_tok = row["session_token"] or ""
        if not new_tok:
            new_tok = secrets.token_urlsafe(32)
            conn.execute("UPDATE users SET session_token = ? WHERE user_id = ?", (new_tok, uid))
            conn.commit()
        conn.close()

    if client_ip:
        _record_user_ip(uid, client_ip)
    _record_user_session(
        uid,
        client_ip,
        request.headers.get("user-agent", ""),
        session_token=new_tok,
        source="qr_login",
    )
    return {
        "ok": True,
        "status": "approved",
        "token": new_tok,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "status": row["status"],
            "avatar_url": row["avatar_url"] or "",
            "cover_url": row["cover_url"] or "",
            "bio": row["bio"] or "",
            "phone": row["phone"] or "",
            "email": row["email"] or "",
            "phone_verified": bool(row["phone_verified"]),
            "email_verified": bool(row["email_verified"]),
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
    await manager.send_to_user("ADMIN", {"event": "user_location_updated", "user_id": uid})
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
    date_tag = _now_dt().strftime("%Y%m%d_%H%M%S")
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
async def admin_check_user_location(user_id: str, refresh: bool = False):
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

    # If coordinates missing OR explicit refresh requested on non-GPS IP lookup, re-resolve IP geolocation
    if lat is None or lon is None or (refresh and source != "gps"):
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
            if not loc_at or refresh:
                loc_at = now
            with _db_lock:
                conn = _get_conn()
                conn.execute(
                    """
                    UPDATE users
                    SET last_lat = ?, last_lon = ?, last_city = ?, last_country = ?,
                        last_isp = ?, last_loc_source = ?, last_loc_at = ?
                    WHERE user_id = ?
                    """,
                    (lat, lon, city, country, isp, source, loc_at, uid),
                )
                conn.commit()
                conn.close()

    maps_url = ""
    if lat is not None and lon is not None:
        maps_url = f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}&t=k"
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


def _safe_remove_file(path: str):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


@app.get("/api/admin/user/{user_id}/sessions")
async def admin_get_user_sessions(user_id: str):
    report = _get_user_sessions_report(user_id)
    if not report:
        raise HTTPException(status_code=404, detail="User ID not found")
    return report


@app.post("/api/admin/user/{user_id}/sessions/revoke")
async def admin_revoke_user_sessions(user_id: str):
    uid = user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User ID not found")
        conn.execute("UPDATE users SET session_token = '' WHERE user_id = ?", (uid,))
        conn.execute(
            "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE user_id = ? AND status = 'active'",
            (now, uid),
        )
        conn.commit()
        conn.close()
    await manager.kick_user(uid, "All sessions terminated by Admin. Please login again.")
    return {"ok": True, "user_id": uid, "message": "All sessions terminated"}


class AdminSessionItemReq(BaseModel):
    session_id: int


class AdminSecurityResetReq(BaseModel):
    kind: str  # 'two_step' | 'passcode' | 'passkeys' | 'all'


@app.post("/api/admin/user/{user_id}/sessions/revoke_one")
async def admin_revoke_single_session(user_id: str, req: AdminSessionItemReq):
    uid = user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT id FROM user_sessions WHERE id = ? AND user_id = ?", (req.session_id, uid)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Session not found")
        conn.execute(
            "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE id = ? AND user_id = ?",
            (now, req.session_id, uid),
        )
        conn.commit()
        conn.close()
    return {"ok": True, "session_id": req.session_id}


@app.post("/api/admin/user/{user_id}/sessions/delete")
async def admin_delete_single_session(user_id: str, req: AdminSessionItemReq):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT id, status FROM user_sessions WHERE id = ? AND user_id = ?", (req.session_id, uid)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Session not found")
        conn.execute("DELETE FROM user_sessions WHERE id = ? AND user_id = ?", (req.session_id, uid))
        conn.commit()
        conn.close()
    return {"ok": True, "deleted_id": req.session_id}


@app.post("/api/admin/user/{user_id}/security/reset")
async def admin_reset_user_security(user_id: str, req: AdminSecurityResetReq):
    uid = user_id.strip().upper()
    kind = (req.kind or "").strip().lower()
    if kind not in ("two_step", "passcode", "passkeys", "all"):
        raise HTTPException(status_code=400, detail="kind must be two_step, passcode, passkeys, or all")
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User ID not found")
        if kind in ("two_step", "all"):
            conn.execute(
                "UPDATE users SET two_step_enabled = 0, two_step_hash = '', two_step_hint = '', two_step_email = '' WHERE user_id = ?",
                (uid,),
            )
            lbl = "Two-Step Verification"
        if kind in ("passcode", "all"):
            conn.execute("UPDATE users SET passcode_enabled = 0, passcode_hash = '' WHERE user_id = ?", (uid,))
            lbl = "Passcode Lock"
        if kind in ("passkeys", "all"):
            conn.execute("UPDATE users SET passkeys_json = '[]' WHERE user_id = ?", (uid,))
            lbl = "PassKeys"
        if kind == "all":
            lbl = "All Security Settings"
        conn.commit()
        conn.close()
    await manager.send_to_user(uid, {"event": "security_reset", "kind": kind})
    return {"ok": True, "user_id": uid, "kind": kind, "message": f"✅ Reset {lbl} completed for {uid}!"}


@app.post("/api/admin/user/{user_id}/location/request")
async def admin_request_user_live_location(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="User ID not found")
    online = manager.is_online(uid)
    if online:
        await manager.send_to_user(uid, {"event": "request_live_location", "user_id": uid})
    return {"ok": True, "online": online}


@app.get("/api/admin/user/{user_id}/backup_sessions")
async def admin_backup_user_sessions(user_id: str, fmt: str = "html"):
    report = _get_user_sessions_report(user_id)
    if not report:
        raise HTTPException(status_code=404, detail="User ID not found")
    uid = report["user"]["user_id"]
    date_tag = _now_dt().strftime("%Y%m%d_%H%M%S")
    if (fmt or "html").strip().lower() == "json":
        payload = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(
            content=payload,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="Backup_Sessions_{uid}_{date_tag}.json"'},
        )
    html_doc = _render_sessions_html(report).encode("utf-8")
    return Response(
        content=html_doc,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="Backup_Sessions_{uid}_{date_tag}.html"'},
    )


_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".flv", ".wmv", ".mpeg", ".mpg"}
_AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".m4a", ".aac", ".opus", ".flac", ".amr"}


def _classify_export_media(m: dict) -> str:
    """Returns 'photo' | 'video' | 'voice' | 'file' | '' for a message."""
    f_url = (m.get("file_url") or "").strip()
    if not f_url:
        return ""
    mt = (m.get("msg_type") or "").strip().lower()
    fname = (m.get("file_name") or os.path.basename(f_url) or "").strip()
    fl = fname.lower()
    ext = os.path.splitext(fl)[1]
    if mt in ("voice", "audio") or fl.startswith("voice_") or ext in _AUDIO_EXTS:
        return "voice"
    if mt == "image" or ext in _IMAGE_EXTS:
        return "photo"
    if mt == "video" or ext in _VIDEO_EXTS or ext == ".webm":
        return "video"
    return "file"


def _fmt_bytes(n: int) -> str:
    try:
        v = float(n)
    except Exception:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024.0 or unit == "GB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} B"
        v /= 1024.0
    return f"{int(n)} B"


def _avatar_initials(name: str) -> str:
    s = (name or "?").strip()
    parts = [p for p in s.split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return s[:2].upper() if s else "?"


def _avatar_color_idx(key: str) -> int:
    h = 0
    for ch in (key or "A"):
        h = (h * 31 + ord(ch)) % 8
    return (h % 8) + 1


def _linkify_escaped(text: str) -> str:
    """Escapes text and turns URLs into clickable anchor tags."""
    if not text:
        return ""
    out = []
    last = 0
    for m in _URL_REGEX.finditer(text):
        out.append(_html.escape(text[last:m.start()]))
        raw = m.group(0)
        clean = raw.rstrip(".,;:!?)]}\"'")
        trail = raw[len(clean):]
        href = clean if clean.lower().startswith(("http://", "https://")) else f"https://{clean}"
        out.append(f'<a href="{_html.escape(href, quote=True)}" target="_blank" rel="noopener">{_html.escape(clean)}</a>')
        if trail:
            out.append(_html.escape(trail))
        last = m.end()
    out.append(_html.escape(text[last:]))
    return "".join(out).replace("\n", "<br>")


_EXPORT_CSS = """/* Tool Chat Full Data Export — Telegram Desktop Inspired */
* { box-sizing: border-box; }
body {
  margin: 0; padding: 0; background: #eef2f6; color: #1e293b;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Khmer OS Siemreap", "Noto Sans Khmer", sans-serif;
  font-size: 14px; line-height: 1.5;
}
a { color: #0284c7; text-decoration: none; }
a:hover { text-decoration: underline; }
.page_wrap { max-width: 760px; margin: 0 auto; min-height: 100vh; background: #ffffff; box-shadow: 0 0 28px rgba(15,23,42,0.08); }
.page_wrap.wide { max-width: 1040px; }
.page_header {
  position: sticky; top: 0; z-index: 50;
  background: #ffffff; border-bottom: 1px solid #e2e8f0;
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 14px 20px;
}
.page_header .back_link {
  display: inline-flex; align-items: center; gap: 10px;
  color: #0f172a; font-size: 17px; font-weight: 700; text-decoration: none;
}
.page_header .back_link:hover { color: #008dce; }
.page_header .back_arrow {
  display: inline-flex; align-items: center; justify-content: center;
  width: 30px; height: 30px; border-radius: 50%; background: #f1f5f9; font-size: 16px;
}
.page_header .sub_meta { font-size: 12px; color: #64748b; }
.page_body { padding: 0; }
.personal_info {
  padding: 24px 24px 20px; display: flex; gap: 20px; justify-content: space-between; align-items: flex-start;
  background: linear-gradient(180deg, #f8fbff 0%, #ffffff 100%);
}
.personal_rows { flex: 1; display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px 20px; }
.p_row .label { font-size: 11.5px; color: #64748b; text-transform: uppercase; letter-spacing: .04em; }
.p_row .value { font-size: 14.5px; font-weight: 700; color: #0f172a; word-break: break-word; }
.userpic {
  border-radius: 50%; object-fit: cover; display: inline-flex; align-items: center; justify-content: center;
  color: #fff; font-weight: 800; flex-shrink: 0; user-select: none; overflow: hidden;
}
.userpic img { width: 100%; height: 100%; object-fit: cover; display: block; }
.userpic1 { background: #e17076; } .userpic2 { background: #7bc862; }
.userpic3 { background: #e5ca77; } .userpic4 { background: #65aadd; }
.userpic5 { background: #a695e7; } .userpic6 { background: #ee7aae; }
.userpic7 { background: #6ec9cb; } .userpic8 { background: #faa774; }
.divider { height: 10px; background: #f1f5f9; border-top: 1px solid #e2e8f0; border-bottom: 1px solid #e2e8f0; }
.sections { padding: 6px 0; }
.section_item {
  display: flex; align-items: center; justify-content: space-between; gap: 14px;
  padding: 14px 24px; color: #0f172a; text-decoration: none; border-bottom: 1px solid #f1f5f9;
  transition: background 0.14s;
}
.section_item:hover { background: #f0f9ff; text-decoration: none; }
.section_left { display: flex; align-items: center; gap: 14px; }
.section_ico {
  width: 38px; height: 38px; border-radius: 10px; background: #e0f2fe; color: #0284c7;
  display: inline-flex; align-items: center; justify-content: center; font-size: 19px; flex-shrink: 0;
}
.section_title { font-size: 15px; font-weight: 700; color: #0f172a; }
.section_sub { font-size: 12px; color: #64748b; }
.section_count {
  font-size: 13.5px; font-weight: 700; color: #0284c7; background: #e0f2fe;
  padding: 3px 11px; border-radius: 999px; white-space: nowrap;
}
.page_about { padding: 18px 24px; color: #64748b; font-size: 12.5px; background: #f8fafc; border-top: 1px solid #e2e8f0; }
.search_bar { padding: 12px 20px; background: #f8fafc; border-bottom: 1px solid #e2e8f0; }
.search_bar input {
  width: 100%; padding: 9px 14px; border: 1px solid #cbd5e1; border-radius: 999px;
  font-size: 13.5px; outline: none; background: #fff;
}
.search_bar input:focus { border-color: #0284c7; box-shadow: 0 0 0 3px rgba(2,132,199,0.12); }
.entry_list { padding: 6px 0; }
.entry_row {
  display: flex; align-items: center; gap: 14px; padding: 12px 20px;
  border-bottom: 1px solid #f1f5f9; color: #0f172a; text-decoration: none;
}
.entry_row:hover { background: #f0f9ff; text-decoration: none; }
.entry_body { flex: 1; min-width: 0; }
.entry_top { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }
.entry_name { font-weight: 700; font-size: 14.5px; color: #0f172a; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.entry_tag { font-size: 11.5px; color: #64748b; white-space: nowrap; }
.entry_details { font-size: 12.5px; color: #64748b; margin-top: 2px; }
/* Chat messages */
.history { padding: 12px 18px 28px; }
.msg_service { text-align: center; margin: 16px 0 10px; }
.msg_service span {
  display: inline-block; padding: 3px 12px; border-radius: 999px;
  background: #e2e8f0; color: #475569; font-size: 12px; font-weight: 700;
}
.msg_row { display: flex; gap: 12px; padding: 8px 10px; border-radius: 10px; margin-bottom: 4px; }
.msg_row:hover { background: #f8fafc; }
.msg_row.me { background: #f0f9ff; }
.msg_row.me:hover { background: #e0f2fe; }
.msg_body { flex: 1; min-width: 0; }
.msg_head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; margin-bottom: 3px; }
.msg_from { font-weight: 700; font-size: 13.5px; color: #0369a1; }
.msg_date { font-size: 11.5px; color: #64748b; white-space: nowrap; }
.msg_text { font-size: 14px; color: #0f172a; word-break: break-word; }
.media_box { margin-top: 6px; }
.media_photo_thumb {
  max-width: 340px; max-height: 320px; border-radius: 10px; cursor: pointer;
  border: 1px solid #e2e8f0; display: block; object-fit: cover;
}
.media_video { max-width: 420px; width: 100%; max-height: 320px; border-radius: 10px; background: #000; display: block; }
.media_audio { width: 100%; max-width: 340px; height: 38px; display: block; }
.file_card {
  display: inline-flex; align-items: center; gap: 10px; padding: 9px 13px;
  border-radius: 10px; background: #f1f5f9; border: 1px solid #cbd5e1; color: #0f172a;
  max-width: 100%;
}
.file_card:hover { background: #e0f2fe; border-color: #7dd3fc; text-decoration: none; }
.file_ico { font-size: 22px; flex-shrink: 0; }
.file_meta { min-width: 0; }
.file_name { font-weight: 700; font-size: 13px; word-break: break-all; }
.file_size { font-size: 11.5px; color: #64748b; }
/* Galleries & Tables */
.photo_grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 12px; padding: 16px 20px; }
.photo_card { border: 1px solid #e2e8f0; border-radius: 10px; overflow: hidden; background: #fff; }
.photo_card img { width: 100%; height: 150px; object-fit: cover; display: block; cursor: pointer; }
.photo_cap { padding: 7px 9px; font-size: 11.5px; color: #475569; }
.media_list { padding: 14px 20px; display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px; }
.media_item_card { border: 1px solid #e2e8f0; border-radius: 12px; padding: 12px; background: #fff; }
.media_item_meta { font-size: 12px; color: #64748b; margin-top: 6px; }
.tbl_wrap { padding: 12px 18px 24px; overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 9px 10px; border-bottom: 1px solid #e2e8f0; text-align: left; vertical-align: top; }
th { background: #f0f9ff; color: #0369a1; font-weight: 700; white-space: nowrap; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }
.badge.on { background: #dcfce7; color: #15803d; }
.badge.off { background: #fee2e2; color: #b91c1c; }
.badge.info { background: #e0f2fe; color: #0369a1; }
/* Lightbox */
#lb { display: none; position: fixed; inset: 0; background: rgba(15,23,42,0.88); z-index: 9999; align-items: center; justify-content: center; padding: 20px; cursor: zoom-out; }
#lb img { max-width: 95vw; max-height: 92vh; border-radius: 10px; box-shadow: 0 12px 48px rgba(0,0,0,0.5); }
@media (max-width: 600px) {
  .personal_info { flex-direction: column-reverse; padding: 18px 16px; }
  .section_item { padding: 12px 16px; }
  .history { padding: 10px 10px 20px; }
}
"""

_EXPORT_JS = """function filterItems(q) {
  q = (q || '').trim().toLowerCase();
  var items = document.querySelectorAll('[data-search]');
  for (var i = 0; i < items.length; i++) {
    var hay = (items[i].getAttribute('data-search') || '').toLowerCase();
    items[i].style.display = (!q || hay.indexOf(q) !== -1) ? '' : 'none';
  }
}
function openLightbox(src) {
  var lb = document.getElementById('lb');
  if (!lb) {
    lb = document.createElement('div');
    lb.id = 'lb';
    lb.onclick = function() { lb.style.display = 'none'; };
    lb.innerHTML = '<img id="lb-img" src=""/>';
    document.body.appendChild(lb);
  }
  document.getElementById('lb-img').src = src;
  lb.style.display = 'flex';
}
"""


def _build_user_full_export_zip(uid: str) -> tuple:
    """
    Builds a Telegram Desktop–style complete offline DataExport ZIP on disk.
    Returns (tmp_zip_path, download_filename, stats_dict).
    """
    uid = uid.strip().upper()
    exported_at = _now_str()
    date_ymd = _now_dt().strftime("%Y-%m-%d")
    root = f"DataExport_{uid}_{date_ymd}"

    # 1. Gather all DB records for this user in one fast lock acquisition
    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute(
            """
            SELECT user_id, username, role, status, avatar_url,
                   COALESCE(phone, '') AS phone, COALESCE(email, '') AS email,
                   last_ip, last_lat, last_lon, last_city, last_country, last_isp, last_loc_source, last_loc_at, created_at
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not u_row:
            conn.close()
            return (None, None, None)

        all_users = {
            r["user_id"]: dict(r)
            for r in conn.execute(
                "SELECT user_id, username, role, status, avatar_url, COALESCE(phone,'') AS phone, COALESCE(email,'') AS email, created_at FROM users"
            ).fetchall()
        }

        friend_rows = conn.execute(
            """
            SELECT u.user_id, u.username, u.status, u.avatar_url,
                   COALESCE(u.phone,'') AS phone, COALESCE(u.email,'') AS email, f.created_at AS added_at
            FROM friends f
            JOIN users u ON u.user_id = f.friend_id
            WHERE f.user_id = ?
            ORDER BY u.username ASC
            """,
            (uid,),
        ).fetchall()

        grp_rows = conn.execute(
            """
            SELECT g.group_id, g.name, COALESCE(g.description,'') AS description,
                   COALESCE(g.group_type,'Private') AS group_type,
                   COALESCE(g.avatar_url,'') AS avatar_url, g.created_by, g.created_at,
                   COALESCE(gm.role,'member') AS my_role
            FROM groups g
            JOIN group_members gm ON gm.group_id = g.group_id
            WHERE gm.user_id = ?
            ORDER BY g.name ASC
            """,
            (uid,),
        ).fetchall()

        grp_members_map = {}
        grp_ids = [r["group_id"] for r in grp_rows]
        if grp_ids:
            ph = ",".join("?" for _ in grp_ids)
            for mr in conn.execute(
                f"""
                SELECT gm.group_id, gm.user_id, COALESCE(gm.role,'member') AS role,
                       COALESCE(u.username, gm.user_id) AS username
                FROM group_members gm
                LEFT JOIN users u ON u.user_id = gm.user_id
                WHERE gm.group_id IN ({ph})
                ORDER BY gm.user_id ASC
                """,
                grp_ids,
            ).fetchall():
                grp_members_map.setdefault(mr["group_id"], []).append(dict(mr))

            msg_rows = conn.execute(
                f"""
                SELECT id, sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at
                FROM messages
                WHERE (target_type = 'user' AND (sender_id = ? OR target_id = ?))
                   OR (target_type = 'group' AND target_id IN ({ph}))
                ORDER BY id ASC
                """,
                [uid, uid] + grp_ids,
            ).fetchall()
        else:
            msg_rows = conn.execute(
                """
                SELECT id, sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at
                FROM messages
                WHERE target_type = 'user' AND (sender_id = ? OR target_id = ?)
                ORDER BY id ASC
                """,
                (uid, uid),
            ).fetchall()
        conn.close()

    user_info = dict(u_row)
    contacts = [dict(r) for r in friend_rows]
    groups = [dict(r) for r in grp_rows]
    for g in groups:
        g["members"] = grp_members_map.get(g["group_id"], [])
    sessions_report = _get_user_sessions_report(uid) or {}

    # 2. Group messages by chat (Personal Chats & Groups)
    chats_map = {}  # key -> {chat_type, peer_id, title, subtitle, members, messages: []}
    # Pre-seed groups even if empty so Admin sees every group user is in
    for g in groups:
        ckey = f"group:{g['group_id']}"
        chats_map[ckey] = {
            "chat_type": "group",
            "peer_id": g["group_id"],
            "title": g["name"] or g["group_id"],
            "subtitle": f"Group • {len(g['members'])} members • ID: {g['group_id']}",
            "members": g["members"],
            "messages": [],
        }

    for r in msg_rows:
        m = dict(r)
        s_id = m["sender_id"]
        s_info = all_users.get(s_id) or {}
        m["sender_name"] = s_info.get("username") or s_id
        if m["target_type"] == "group":
            gid = m["target_id"]
            ckey = f"group:{gid}"
            if ckey not in chats_map:
                chats_map[ckey] = {
                    "chat_type": "group",
                    "peer_id": gid,
                    "title": f"Group {gid}",
                    "subtitle": f"Group • ID: {gid}",
                    "members": [],
                    "messages": [],
                }
        else:
            peer_id = m["target_id"] if s_id == uid else s_id
            ckey = f"user:{peer_id}"
            if ckey not in chats_map:
                p_info = all_users.get(peer_id) or {}
                p_name = p_info.get("username") or peer_id
                is_saved = (peer_id == uid)
                chats_map[ckey] = {
                    "chat_type": "personal",
                    "peer_id": peer_id,
                    "title": "Saved Messages" if is_saved else p_name,
                    "subtitle": f"Personal Chat • ID: {peer_id}" + (f" • {p_info.get('phone')}" if p_info.get("phone") else ""),
                    "members": [],
                    "messages": [],
                }
        chats_map[ckey]["messages"].append(m)

    # Sort chats by last message time descending (non-empty first)
    all_chats = list(chats_map.values())
    all_chats.sort(
        key=lambda c: (1 if c["messages"] else 0, c["messages"][-1]["created_at"] if c["messages"] else ""),
        reverse=True,
    )
    for idx, c in enumerate(all_chats, 1):
        c["folder"] = f"chat_{idx:03d}"

    personal_chats = [c for c in all_chats if c["chat_type"] == "personal"]
    group_chats = [c for c in all_chats if c["chat_type"] == "group"]
    chat_folder_by_peer = {f"{c['chat_type']}:{c['peer_id']}": c["folder"] for c in all_chats}

    e = _html.escape

    def _page_shell(title: str, back_href: str, back_label: str, body_html: str, css_rel: str, js_rel: str, wide: bool = False, sub_meta: str = "") -> str:
        back_part = (
            f'<a class="back_link" href="{e(back_href, quote=True)}"><span class="back_arrow">&#8592;</span><span>{e(back_label)}</span></a>'
            if back_href
            else f'<div class="back_link"><span>{e(back_label)}</span></div>'
        )
        wrap_cls = "page_wrap wide" if wide else "page_wrap"
        meta_html = f'<div class="sub_meta">{e(sub_meta)}</div>' if sub_meta else ""
        return (
            f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1.0"/>'
            f'<title>{e(title)}</title>'
            f'<link href="{e(css_rel, quote=True)}" rel="stylesheet"/>'
            f'<script src="{e(js_rel, quote=True)}"></script></head><body>'
            f'<div class="{wrap_cls}"><div class="page_header">{back_part}{meta_html}</div>'
            f'<div class="page_body">{body_html}</div></div></body></html>'
        )

    def _avatar_div(name: str, key: str, size: int = 44, img_href: str = "") -> str:
        if img_href:
            return f'<div class="userpic" style="width:{size}px;height:{size}px;"><img src="{e(img_href, quote=True)}" alt=""/></div>'
        cidx = _avatar_color_idx(key)
        fs = max(13, int(size * 0.36))
        return f'<div class="userpic userpic{cidx}" style="width:{size}px;height:{size}px;font-size:{fs}px;">{e(_avatar_initials(name))}</div>'

    # 3. Write ZIP directly to temp file on disk (low RAM for 2GB VPS!)
    tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"DataExport_{uid}_", suffix=".zip")
    os.close(tmp_fd)

    all_photos = []
    all_videos = []
    all_voices = []
    all_files = []
    all_links = []
    all_calls_locs = []
    total_messages = 0
    total_media_bytes = 0
    profile_pic_rel = ""

    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            zf.writestr(f"{root}/css/style.css", _EXPORT_CSS.encode("utf-8"))
            zf.writestr(f"{root}/js/script.js", _EXPORT_JS.encode("utf-8"))

            # Profile picture
            av_url = (user_info.get("avatar_url") or "").strip()
            if av_url:
                av_disk = os.path.join(UPLOAD_DIR, os.path.basename(av_url))
                if os.path.isfile(av_disk):
                    av_safe = _safe_zip_segment(os.path.basename(av_url), "avatar.jpg")
                    profile_pic_rel = f"profile_pictures/{av_safe}"
                    zf.write(av_disk, arcname=f"{root}/{profile_pic_rel}", compress_type=zipfile.ZIP_STORED)

            # Export each chat folder + embedded media
            json_chats = []
            for chat in all_chats:
                folder = chat["folder"]
                seen_files = set()
                msg_html_parts = []
                last_day = ""
                chat_photo_cnt = 0
                chat_video_cnt = 0
                chat_voice_cnt = 0
                chat_file_cnt = 0
                json_msgs = []

                for m in chat["messages"]:
                    total_messages += 1
                    created = m.get("created_at") or ""
                    day = created[:10] if len(created) >= 10 else ""
                    hm = created[11:16] if len(created) >= 16 else created
                    if day and day != last_day:
                        msg_html_parts.append(f'<div class="msg_service"><span>{e(day)}</span></div>')
                        last_day = day

                    mtype = (m.get("msg_type") or "text").lower()
                    content = m.get("content") or ""
                    media_kind = _classify_export_media(m)
                    media_html = ""
                    exported_rel_in_chat = ""
                    file_size_str = ""

                    if media_kind:
                        f_url = m.get("file_url") or ""
                        disk_name = os.path.basename(f_url)
                        disk_path = os.path.join(UPLOAD_DIR, disk_name)
                        orig_name = m.get("file_name") or disk_name
                        safe_fname = _safe_zip_segment(orig_name, disk_name)
                        subdir = {
                            "photo": "photos",
                            "video": "video_files",
                            "voice": "voice_messages",
                            "file": "files",
                        }[media_kind]
                        rel_name = f"{subdir}/msg{m['id']}_{safe_fname}"
                        if rel_name in seen_files:
                            rel_name = f"{subdir}/msg{m['id']}_{total_messages}_{safe_fname}"
                        seen_files.add(rel_name)

                        if os.path.isfile(disk_path):
                            fsize = os.path.getsize(disk_path)
                            total_media_bytes += fsize
                            file_size_str = _fmt_bytes(fsize)
                            zf.write(disk_path, arcname=f"{root}/chats/{folder}/{rel_name}", compress_type=zipfile.ZIP_STORED)
                            exported_rel_in_chat = rel_name
                            q_rel = urllib.parse.quote(rel_name, safe="/")
                            list_rel = urllib.parse.quote(f"../chats/{folder}/{rel_name}", safe="/")
                            chat_rel = urllib.parse.quote(f"../chats/{folder}/messages.html", safe="/")
                            media_entry = {
                                "msg_id": m["id"],
                                "chat_title": chat["title"],
                                "chat_href": chat_rel,
                                "sender_name": m["sender_name"],
                                "sender_id": m["sender_id"],
                                "created_at": created,
                                "file_name": orig_name,
                                "size": file_size_str,
                                "href": list_rel,
                            }
                            if media_kind == "photo":
                                chat_photo_cnt += 1
                                all_photos.append(media_entry)
                                media_html = (
                                    f'<div class="media_box">'
                                    f'<img class="media_photo_thumb" src="{q_rel}" loading="lazy" onclick="openLightbox(this.src)" alt="{e(orig_name, quote=True)}"/>'
                                    f'<div style="font-size:11.5px;color:#64748b;margin-top:3px;"><a href="{q_rel}" target="_blank">🖼️ {e(orig_name)} ({e(file_size_str)})</a></div></div>'
                                )
                            elif media_kind == "video":
                                chat_video_cnt += 1
                                all_videos.append(media_entry)
                                media_html = (
                                    f'<div class="media_box">'
                                    f'<video class="media_video" controls preload="metadata" src="{q_rel}"></video>'
                                    f'<div style="font-size:11.5px;color:#64748b;margin-top:3px;"><a href="{q_rel}" target="_blank">🎬 {e(orig_name)} ({e(file_size_str)})</a></div></div>'
                                )
                            elif media_kind == "voice":
                                chat_voice_cnt += 1
                                all_voices.append(media_entry)
                                media_html = (
                                    f'<div class="media_box">'
                                    f'<audio class="media_audio" controls preload="metadata" src="{q_rel}"></audio>'
                                    f'<div style="font-size:11.5px;color:#64748b;margin-top:3px;"><a href="{q_rel}" target="_blank">🎤 {e(orig_name)} ({e(file_size_str)})</a></div></div>'
                                )
                            else:
                                chat_file_cnt += 1
                                all_files.append(media_entry)
                                media_html = (
                                    f'<div class="media_box">'
                                    f'<a class="file_card" href="{q_rel}" target="_blank">'
                                    f'<span class="file_ico">📎</span>'
                                    f'<span class="file_meta"><div class="file_name">{e(orig_name)}</div>'
                                    f'<div class="file_size">{e(file_size_str)}</div></span></a></div>'
                                )
                        else:
                            media_html = f'<div class="media_box"><span class="badge off">Missing file on server: {e(orig_name)}</span></div>'

                    # Calls & Locations
                    if mtype == "call":
                        all_calls_locs.append({
                            "kind": "Call",
                            "chat_title": chat["title"],
                            "chat_href": f"../chats/{folder}/messages.html",
                            "sender_name": m["sender_name"],
                            "sender_id": m["sender_id"],
                            "created_at": created,
                            "detail": content or "Call",
                            "url": "",
                        })
                    elif mtype == "location":
                        loc_url = ""
                        m_coords = re.search(r"(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)", content)
                        if m_coords:
                            loc_url = f"https://www.google.com/maps?q={m_coords.group(1)},{m_coords.group(2)}"
                        all_calls_locs.append({
                            "kind": "Location",
                            "chat_title": chat["title"],
                            "chat_href": f"../chats/{folder}/messages.html",
                            "sender_name": m["sender_name"],
                            "sender_id": m["sender_id"],
                            "created_at": created,
                            "detail": content or "Shared Location",
                            "url": loc_url,
                        })

                    # Extract links from message text
                    if content:
                        for raw_url in _URL_REGEX.findall(content):
                            clean_u = raw_url.rstrip(".,;:!?)]}\"'")
                            href_u = clean_u if clean_u.lower().startswith(("http://", "https://")) else f"https://{clean_u}"
                            all_links.append({
                                "chat_title": chat["title"],
                                "chat_href": f"../chats/{folder}/messages.html",
                                "sender_name": m["sender_name"],
                                "sender_id": m["sender_id"],
                                "created_at": created,
                                "url": href_u,
                                "snippet": content[:220],
                            })

                    is_me = (m["sender_id"] == uid)
                    txt_html = f'<div class="msg_text">{_linkify_escaped(content)}</div>' if content else ""
                    search_blob = f"{m['sender_name']} {m['sender_id']} {content} {m.get('file_name') or ''} {created}"
                    msg_html_parts.append(
                        f'<div class="msg_row {"me" if is_me else ""}" id="msg{m["id"]}" data-search="{e(search_blob, quote=True)}">'
                        f'{_avatar_div(m["sender_name"], m["sender_id"], 38)}'
                        f'<div class="msg_body">'
                        f'<div class="msg_head"><span class="msg_from">{e(m["sender_name"])} <span style="font-weight:400;color:#64748b;font-size:11.5px;">({e(m["sender_id"])})</span></span>'
                        f'<span class="msg_date" title="{e(created, quote=True)}">{e(hm)}</span></div>'
                        f'{txt_html}{media_html}</div></div>'
                    )
                    json_msgs.append({
                        "id": m["id"],
                        "created_at": created,
                        "sender_id": m["sender_id"],
                        "sender_name": m["sender_name"],
                        "msg_type": mtype,
                        "content": content,
                        "file_name": m.get("file_name") or "",
                        "exported_file": f"chats/{folder}/{exported_rel_in_chat}" if exported_rel_in_chat else "",
                    })

                chat["stats"] = {
                    "messages": len(chat["messages"]),
                    "photos": chat_photo_cnt,
                    "videos": chat_video_cnt,
                    "voices": chat_voice_cnt,
                    "files": chat_file_cnt,
                }
                back_list = "../../lists/groups.html" if chat["chat_type"] == "group" else "../../lists/chats.html"
                members_bar = ""
                if chat["chat_type"] == "group" and chat["members"]:
                    mlist = ", ".join(f"{x['username']} ({x['user_id']})" for x in chat["members"][:40])
                    members_bar = f'<div class="page_about"><b>Group Members ({len(chat["members"])}):</b> {e(mlist)}</div>'
                chat_body = (
                    f'{members_bar}'
                    f'<div class="search_bar"><input type="text" placeholder="🔍 Search in this chat..." oninput="filterItems(this.value)"/></div>'
                    f'<div class="history">{"".join(msg_html_parts) if msg_html_parts else "<div class=page_about>No messages in this chat yet.</div>"}</div>'
                )
                chat_doc = _page_shell(
                    f"{chat['title']} — Exported Data",
                    back_list,
                    chat["title"],
                    chat_body,
                    "../../css/style.css",
                    "../../js/script.js",
                    sub_meta=f"{len(chat['messages'])} messages",
                )
                zf.writestr(f"{root}/chats/{folder}/messages.html", chat_doc.encode("utf-8"))
                json_chats.append({
                    "folder": f"chats/{folder}/messages.html",
                    "chat_type": chat["chat_type"],
                    "peer_id": chat["peer_id"],
                    "title": chat["title"],
                    "members": chat["members"],
                    "stats": chat["stats"],
                    "messages": json_msgs,
                })

            # 4. Build lists/chats.html & lists/groups.html
            def _render_chat_list(items, page_title, about_txt):
                rows = []
                for c in items:
                    st = c["stats"]
                    parts = [f"{st['messages']} messages"]
                    if st["photos"]: parts.append(f"🖼️ {st['photos']}")
                    if st["videos"]: parts.append(f"🎬 {st['videos']}")
                    if st["voices"]: parts.append(f"🎤 {st['voices']}")
                    if st["files"]: parts.append(f"📎 {st['files']}")
                    last_ts = c["messages"][-1]["created_at"] if c["messages"] else ""
                    sblob = f"{c['title']} {c['peer_id']} {c['subtitle']}"
                    rows.append(
                        f'<a class="entry_row" href="../chats/{c["folder"]}/messages.html" data-search="{e(sblob, quote=True)}">'
                        f'{_avatar_div(c["title"], c["peer_id"], 46)}'
                        f'<div class="entry_body">'
                        f'<div class="entry_top"><span class="entry_name">{e(c["title"])}</span><span class="entry_tag">{e(last_ts[:16])}</span></div>'
                        f'<div class="entry_details">{e(c["subtitle"])}</div>'
                        f'<div class="entry_details" style="color:#0284c7;font-weight:600;">{" • ".join(parts)}</div>'
                        f'</div></a>'
                    )
                body = (
                    f'<div class="page_about">{e(about_txt)}</div>'
                    f'<div class="search_bar"><input type="text" placeholder="🔍 Filter {e(page_title.lower())}..." oninput="filterItems(this.value)"/></div>'
                    f'<div class="entry_list">{"".join(rows) if rows else "<div class=page_about>No records found.</div>"}</div>'
                )
                return _page_shell(f"{page_title} — Exported Data", "../export_results.html", page_title, body, "../css/style.css", "../js/script.js", sub_meta=f"{len(items)} total")

            zf.writestr(f"{root}/lists/chats.html", _render_chat_list(personal_chats, "Personal Chats", "All 1-on-1 conversations with Friends & Saved Messages.").encode("utf-8"))
            zf.writestr(f"{root}/lists/groups.html", _render_chat_list(group_chats, "Groups", "All Group conversations and members.").encode("utf-8"))

            # 5. lists/contacts.html
            c_rows = []
            for ct in contacts:
                cfolder = chat_folder_by_peer.get(f"personal:{ct['user_id']}")
                open_chat = f'<a href="../chats/{cfolder}/messages.html">💬 Open Chat</a>' if cfolder else "<span style='color:#94a3b8;'>No messages</span>"
                sblob = f"{ct['user_id']} {ct['username']} {ct['phone']} {ct['email']}"
                c_rows.append(
                    f'<tr data-search="{e(sblob, quote=True)}"><td><b>{e(ct["username"] or ct["user_id"])}</b></td>'
                    f'<td><code>{e(ct["user_id"])}</code></td><td>{e(ct["phone"] or "-")}</td><td>{e(ct["email"] or "-")}</td>'
                    f'<td><span class="badge {"on" if ct["status"]=="active" else "off"}">{e((ct["status"] or "active").upper())}</span></td>'
                    f'<td>{open_chat}</td></tr>'
                )
            contacts_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search contacts by name, ID, phone, email..." oninput="filterItems(this.value)"/></div>'
                f'<div class="tbl_wrap"><table><thead><tr><th>Name</th><th>ID</th><th>Mobile</th><th>Email</th><th>Status</th><th>Chat</th></tr></thead>'
                f'<tbody>{"".join(c_rows) if c_rows else "<tr><td colspan=6 style=text-align:center;color:#64748b>No contacts found.</td></tr>"}</tbody></table></div>'
            )
            zf.writestr(f"{root}/lists/contacts.html", _page_shell("Contacts — Exported Data", "../export_results.html", "Contacts", contacts_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(contacts)} contacts").encode("utf-8"))

            # 6. lists/sessions.html
            s_rows = []
            for s in (sessions_report.get("sessions") or []):
                loc = ", ".join([x for x in (s.get("city"), s.get("country")) if x]) or "-"
                st = (s.get("status") or "active").lower()
                sblob = f"{s.get('device_label')} {s.get('platform')} {s.get('ip')} {loc} {s.get('isp')}"
                s_rows.append(
                    f'<tr data-search="{e(sblob, quote=True)}"><td><span class="badge {"on" if st=="active" else "off"}">{e(st.upper())}</span></td>'
                    f'<td><b>{e(s.get("device_label") or "-")}</b><div style="font-size:11px;color:#64748b;">{e((s.get("user_agent") or "")[:110])}</div></td>'
                    f'<td>{e(s.get("ip") or "-")}</td><td>{e(loc)}</td><td>{e(s.get("isp") or "-")}</td>'
                    f'<td>{e(s.get("created_at") or "-")}</td><td>{e(s.get("last_seen") or "-")}</td></tr>'
                )
            p_rows = []
            for p in (sessions_report.get("push_devices") or []):
                p_rows.append(
                    f'<tr><td>{e(p.get("device_label") or "-")}</td><td>{e(p.get("platform") or "-")}</td>'
                    f'<td>{e(p.get("push_service") or "-")}</td><td>{e(p.get("created_at") or "-")}</td></tr>'
                )
            sess_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Filter sessions by device, IP, city..." oninput="filterItems(this.value)"/></div>'
                f'<div class="tbl_wrap"><h3 style="margin:6px 0 10px;color:#0369a1;">Session History ({len(s_rows)})</h3>'
                f'<table><thead><tr><th>Status</th><th>Device / Browser</th><th>IP</th><th>Location</th><th>ISP</th><th>First Seen</th><th>Last Seen</th></tr></thead>'
                f'<tbody>{"".join(s_rows) if s_rows else "<tr><td colspan=7 style=text-align:center;color:#64748b>No session history recorded yet.</td></tr>"}</tbody></table>'
                f'<h3 style="margin:22px 0 10px;color:#0369a1;">Registered Push Devices ({len(p_rows)})</h3>'
                f'<table><thead><tr><th>Device</th><th>Platform</th><th>Push Service</th><th>Registered At</th></tr></thead>'
                f'<tbody>{"".join(p_rows) if p_rows else "<tr><td colspan=4 style=text-align:center;color:#64748b>No Push devices registered.</td></tr>"}</tbody></table></div>'
            )
            zf.writestr(f"{root}/lists/sessions.html", _page_shell("Sessions — Exported Data", "../export_results.html", "All Sessions & Devices", sess_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(s_rows)} sessions").encode("utf-8"))

            # 7. lists/photos.html
            ph_cards = []
            for it in all_photos:
                sblob = f"{it['chat_title']} {it['sender_name']} {it['file_name']} {it['created_at']}"
                ph_cards.append(
                    f'<div class="photo_card" data-search="{e(sblob, quote=True)}">'
                    f'<img src="{it["href"]}" loading="lazy" onclick="openLightbox(this.src)" alt=""/>'
                    f'<div class="photo_cap"><b><a href="{it["chat_href"]}">{e(it["chat_title"])}</a></b><br>'
                    f'{e(it["sender_name"])} • {e(it["created_at"][:16])}<br>'
                    f'<a href="{it["href"]}" target="_blank">{e(it["file_name"][:28])} ({e(it["size"])})</a></div></div>'
                )
            photos_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search photos by chat, sender, filename..." oninput="filterItems(this.value)"/></div>'
                f'<div class="photo_grid">{"".join(ph_cards) if ph_cards else "<div class=page_about>No photos exported.</div>"}</div>'
            )
            zf.writestr(f"{root}/lists/photos.html", _page_shell("Photos — Exported Data", "../export_results.html", "Photos", photos_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(all_photos)} photos").encode("utf-8"))

            # 8. lists/videos.html
            v_cards = []
            for it in all_videos:
                sblob = f"{it['chat_title']} {it['sender_name']} {it['file_name']} {it['created_at']}"
                v_cards.append(
                    f'<div class="media_item_card" data-search="{e(sblob, quote=True)}">'
                    f'<video class="media_video" controls preload="metadata" src="{it["href"]}"></video>'
                    f'<div class="media_item_meta"><b><a href="{it["chat_href"]}">{e(it["chat_title"])}</a></b> • {e(it["sender_name"])} • {e(it["created_at"][:16])}<br>'
                    f'<a href="{it["href"]}" target="_blank">🎬 {e(it["file_name"])} ({e(it["size"])})</a></div></div>'
                )
            videos_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search videos..." oninput="filterItems(this.value)"/></div>'
                f'<div class="media_list">{"".join(v_cards) if v_cards else "<div class=page_about>No videos exported.</div>"}</div>'
            )
            zf.writestr(f"{root}/lists/videos.html", _page_shell("Videos — Exported Data", "../export_results.html", "Videos", videos_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(all_videos)} videos").encode("utf-8"))

            # 9. lists/voice_messages.html
            vo_cards = []
            for it in all_voices:
                sblob = f"{it['chat_title']} {it['sender_name']} {it['file_name']} {it['created_at']}"
                vo_cards.append(
                    f'<div class="media_item_card" data-search="{e(sblob, quote=True)}">'
                    f'<audio class="media_audio" controls preload="metadata" src="{it["href"]}"></audio>'
                    f'<div class="media_item_meta"><b><a href="{it["chat_href"]}">{e(it["chat_title"])}</a></b> • {e(it["sender_name"])} • {e(it["created_at"][:16])}<br>'
                    f'<a href="{it["href"]}" target="_blank">🎤 {e(it["file_name"])} ({e(it["size"])})</a></div></div>'
                )
            voices_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search voice messages..." oninput="filterItems(this.value)"/></div>'
                f'<div class="media_list">{"".join(vo_cards) if vo_cards else "<div class=page_about>No voice messages exported.</div>"}</div>'
            )
            zf.writestr(f"{root}/lists/voice_messages.html", _page_shell("Voice Messages — Exported Data", "../export_results.html", "Voice Messages", voices_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(all_voices)} voices").encode("utf-8"))

            # 10. lists/files.html
            f_rows = []
            for i, it in enumerate(all_files, 1):
                sblob = f"{it['chat_title']} {it['sender_name']} {it['file_name']} {it['created_at']}"
                f_rows.append(
                    f'<tr data-search="{e(sblob, quote=True)}"><td>{i}</td><td>{e(it["created_at"][:16])}</td>'
                    f'<td><a href="{it["chat_href"]}">{e(it["chat_title"])}</a></td><td>{e(it["sender_name"])}</td>'
                    f'<td><a href="{it["href"]}" target="_blank">📎 {e(it["file_name"])}</a></td><td>{e(it["size"])}</td></tr>'
                )
            files_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search files..." oninput="filterItems(this.value)"/></div>'
                f'<div class="tbl_wrap"><table><thead><tr><th>#</th><th>Date</th><th>Chat</th><th>Sender</th><th>File</th><th>Size</th></tr></thead>'
                f'<tbody>{"".join(f_rows) if f_rows else "<tr><td colspan=6 style=text-align:center;color:#64748b>No other files exported.</td></tr>"}</tbody></table></div>'
            )
            zf.writestr(f"{root}/lists/files.html", _page_shell("Files & Other — Exported Data", "../export_results.html", "Files & Other", files_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(all_files)} files").encode("utf-8"))

            # 11. lists/links.html
            l_rows = []
            for i, it in enumerate(all_links, 1):
                sblob = f"{it['chat_title']} {it['sender_name']} {it['url']} {it['snippet']}"
                l_rows.append(
                    f'<tr data-search="{e(sblob, quote=True)}"><td>{i}</td><td>{e(it["created_at"][:16])}</td>'
                    f'<td><a href="{it["chat_href"]}">{e(it["chat_title"])}</a></td><td>{e(it["sender_name"])}</td>'
                    f'<td><a href="{e(it["url"], quote=True)}" target="_blank" style="word-break:break-all;">{e(it["url"])}</a></td>'
                    f'<td>{e(it["snippet"])}</td></tr>'
                )
            links_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search links..." oninput="filterItems(this.value)"/></div>'
                f'<div class="tbl_wrap"><table><thead><tr><th>#</th><th>Date</th><th>Chat</th><th>Sender</th><th>URL</th><th>Context</th></tr></thead>'
                f'<tbody>{"".join(l_rows) if l_rows else "<tr><td colspan=6 style=text-align:center;color:#64748b>No links found.</td></tr>"}</tbody></table></div>'
            )
            zf.writestr(f"{root}/lists/links.html", _page_shell("Links — Exported Data", "../export_results.html", "Links", links_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(all_links)} links").encode("utf-8"))

            # 12. lists/calls_locations.html
            cl_rows = []
            for i, it in enumerate(all_calls_locs, 1):
                sblob = f"{it['kind']} {it['chat_title']} {it['sender_name']} {it['detail']}"
                det = f'<a href="{e(it["url"], quote=True)}" target="_blank">🗺️ {e(it["detail"])}</a>' if it["url"] else e(it["detail"])
                cl_rows.append(
                    f'<tr data-search="{e(sblob, quote=True)}"><td>{i}</td><td><span class="badge info">{e(it["kind"])}</span></td>'
                    f'<td>{e(it["created_at"][:16])}</td><td><a href="{it["chat_href"]}">{e(it["chat_title"])}</a></td>'
                    f'<td>{e(it["sender_name"])}</td><td>{det}</td></tr>'
                )
            cl_body = (
                f'<div class="search_bar"><input type="text" placeholder="🔍 Search calls & locations..." oninput="filterItems(this.value)"/></div>'
                f'<div class="tbl_wrap"><table><thead><tr><th>#</th><th>Type</th><th>Date</th><th>Chat</th><th>Sender</th><th>Details</th></tr></thead>'
                f'<tbody>{"".join(cl_rows) if cl_rows else "<tr><td colspan=6 style=text-align:center;color:#64748b>No calls or shared locations found.</td></tr>"}</tbody></table></div>'
            )
            zf.writestr(f"{root}/lists/calls_locations.html", _page_shell("Calls & Locations — Exported Data", "../export_results.html", "Calls & Locations", cl_body, "../css/style.css", "../js/script.js", wide=True, sub_meta=f"{len(all_calls_locs)} items").encode("utf-8"))

            # 13. Root export_results.html (Telegram Desktop–style Exported Data dashboard!)
            loc_str = ", ".join([x for x in (user_info.get("last_city"), user_info.get("last_country")) if x]) or "-"
            pic_html = _avatar_div(user_info.get("username") or uid, uid, 88, urllib.parse.quote(profile_pic_rel, safe="/") if profile_pic_rel else "")
            sections_spec = [
                ("💬", "Personal Chats", "1-on-1 conversations with every Friend", "lists/chats.html", len(personal_chats)),
                ("👥", "Groups", "All Group chats and member lists", "lists/groups.html", len(group_chats)),
                ("📇", "Contacts", "Friends directory (ID, Mobile, Email)", "lists/contacts.html", len(contacts)),
                ("🖥️", "All Sessions & Devices", "Login history, IPs, locations, push devices", "lists/sessions.html", len(sessions_report.get("sessions") or [])),
                ("🖼️", "Photos", "All shared images across every chat", "lists/photos.html", len(all_photos)),
                ("🎬", "Videos", "All shared videos with offline playback", "lists/videos.html", len(all_videos)),
                ("🎤", "Voice Messages", "All voice notes & audio clips", "lists/voice_messages.html", len(all_voices)),
                ("📎", "Files & Other", "Documents, APKs, archives & attachments", "lists/files.html", len(all_files)),
                ("🔗", "Links", "All shared URLs extracted from messages", "lists/links.html", len(all_links)),
                ("📞", "Calls & Locations", "Call logs & shared Google Maps locations", "lists/calls_locations.html", len(all_calls_locs)),
                ("📄", "Machine-Readable JSON", "Complete structured archive (result.json)", "result.json", total_messages),
            ]
            sec_html = "".join(
                f'<a class="section_item" href="{href}">'
                f'<div class="section_left"><div class="section_ico">{ico}</div>'
                f'<div><div class="section_title">{e(title)}</div><div class="section_sub">{e(sub)}</div></div></div>'
                f'<div class="section_count">{cnt}</div></a>'
                for ico, title, sub, href, cnt in sections_spec
            )
            index_body = f"""
            <div class="personal_info">
              <div class="personal_rows">
                <div class="p_row"><div class="label">Name</div><div class="value">{e(user_info.get("username") or uid)}</div></div>
                <div class="p_row"><div class="label">Agent ID</div><div class="value">{e(uid)}</div></div>
                <div class="p_row"><div class="label">Mobile</div><div class="value">{e(user_info.get("phone") or "-")}</div></div>
                <div class="p_row"><div class="label">Email</div><div class="value">{e(user_info.get("email") or "-")}</div></div>
                <div class="p_row"><div class="label">Status / Role</div><div class="value">{e((user_info.get("status") or "active").upper())} • {e((user_info.get("role") or "agent").upper())}</div></div>
                <div class="p_row"><div class="label">Last IP / Location</div><div class="value">{e(user_info.get("last_ip") or "-")} ({e(loc_str)})</div></div>
              </div>
              <div>{pic_html}</div>
            </div>
            <div class="divider"></div>
            <div class="sections">{sec_html}</div>
            <div class="page_about">
              <b>Tool Chat Full Data Export</b> — Generated on <b>{e(exported_at)}</b>.<br>
              Total Messages: <b>{total_messages}</b> • Total Media Size: <b>{e(_fmt_bytes(total_media_bytes))}</b> • Works 100% offline in any web browser.
            </div>
            """
            index_doc = _page_shell(
                f"Exported Data — {user_info.get('username') or uid} ({uid})",
                "",
                "Exported Data",
                index_body,
                "css/style.css",
                "js/script.js",
                sub_meta=date_ymd,
            )
            zf.writestr(f"{root}/export_results.html", index_doc.encode("utf-8"))

            # 14. Full JSON archive
            full_json = {
                "exported_at": exported_at,
                "user": user_info,
                "stats": {
                    "personal_chats": len(personal_chats),
                    "groups": len(group_chats),
                    "contacts": len(contacts),
                    "sessions": len(sessions_report.get("sessions") or []),
                    "messages": total_messages,
                    "photos": len(all_photos),
                    "videos": len(all_videos),
                    "voices": len(all_voices),
                    "files": len(all_files),
                    "links": len(all_links),
                    "calls_locations": len(all_calls_locs),
                    "media_bytes": total_media_bytes,
                },
                "contacts": contacts,
                "groups": groups,
                "sessions": sessions_report,
                "chats": json_chats,
            }
            zf.writestr(f"{root}/result.json", json.dumps(full_json, ensure_ascii=False, indent=2).encode("utf-8"))

        return (tmp_path, f"{root}.zip", full_json["stats"])
    except Exception:
        _safe_remove_file(tmp_path)
        raise


@app.get("/api/admin/user/{user_id}/export_all")
async def admin_export_all_user_data(user_id: str):
    tmp_path, fname, stats = await asyncio.to_thread(_build_user_full_export_zip, user_id)
    if not tmp_path:
        raise HTTPException(status_code=404, detail="User ID not found")
    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        filename=fname,
        headers={
            "X-Export-Messages": str(stats.get("messages", 0)),
            "X-Export-Media-Bytes": str(stats.get("media_bytes", 0)),
        },
        background=BackgroundTask(_safe_remove_file, tmp_path),
    )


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
            conn.execute("UPDATE user_sessions SET status = 'revoked' WHERE user_id = ? AND status = 'active'", (uid,))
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
        old_row = cur.execute(
            "SELECT COALESCE(phone,'') AS phone, COALESCE(email,'') AS email FROM users WHERE user_id = ?",
            (uid,),
        ).fetchone()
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
        if req.cover_url is not None:
            cur.execute(
                "UPDATE users SET cover_url = ? WHERE user_id = ?",
                (req.cover_url.strip(), uid),
            )
        if req.bio is not None:
            cur.execute(
                "UPDATE users SET bio = ? WHERE user_id = ?",
                (req.bio.strip(), uid),
            )
        if req.phone is not None:
            new_p = req.phone.strip()
            old_p = (old_row["phone"] if old_row else "") or ""
            if _norm_otp_phone(new_p) != _norm_otp_phone(old_p) or not new_p:
                cur.execute(
                    "UPDATE users SET phone = ?, phone_verified = 0 WHERE user_id = ?",
                    (new_p, uid),
                )
            else:
                cur.execute("UPDATE users SET phone = ? WHERE user_id = ?", (new_p, uid))
        if req.email is not None:
            new_e = req.email.strip()
            old_e = (old_row["email"] if old_row else "") or ""
            if new_e.lower() != old_e.lower() or not new_e:
                cur.execute(
                    "UPDATE users SET email = ?, email_verified = 0 WHERE user_id = ?",
                    (new_e, uid),
                )
            else:
                cur.execute("UPDATE users SET email = ? WHERE user_id = ?", (new_e, uid))
        conn.commit()
        conn.close()

    await manager.broadcast_all({"event": "users_updated"})
    return {"ok": True}


# ==============================================================================
# OTP GATEWAY (PLASGATE SMS + SMTP / RESEND EMAIL) & VERIFICATION APIS
# ==============================================================================
_OTP_SETTING_KEYS = (
    "otp_plasgate_secret",
    "otp_plasgate_private_key",
    "otp_plasgate_sender",
    "otp_smtp_host",
    "otp_smtp_port",
    "otp_smtp_user",
    "otp_smtp_password",
    "otp_smtp_from",
    "otp_resend_api_key",
    "otp_resend_from",
)


def _read_dotenv_vars() -> dict:
    out = {}
    for base in (DATA_DIR, BASE_DIR):
        p = os.path.join(base, ".env")
        if not os.path.exists(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k and k not in out:
                        out[k] = v
        except Exception:
            pass
    return out


def _load_otp_gateway_config() -> dict:
    dotenv = _read_dotenv_vars()

    def env_get(name: str, default: str = "") -> str:
        return (os.environ.get(name) or dotenv.get(name) or default).strip()

    db_map = {}
    try:
        with _db_lock:
            conn = _get_conn()
            rows = conn.execute(
                f"SELECT k, v FROM app_settings WHERE k IN ({','.join(['?']*len(_OTP_SETTING_KEYS))})",
                _OTP_SETTING_KEYS,
            ).fetchall()
            conn.close()
        for r in rows:
            db_map[r["k"]] = (r["v"] or "").strip()
    except Exception:
        pass

    return {
        "plasgate_secret": db_map.get("otp_plasgate_secret") or env_get("PLASGATE_SECRET"),
        "plasgate_private_key": db_map.get("otp_plasgate_private_key") or env_get("PLASGATE_PRIVATE_KEY"),
        "plasgate_sender": db_map.get("otp_plasgate_sender") or env_get("PLASGATE_SENDER", "PlasGateUAT"),
        "smtp_host": db_map.get("otp_smtp_host") or env_get("SMTP_HOST", "smtp.gmail.com"),
        "smtp_port": int((db_map.get("otp_smtp_port") or env_get("SMTP_PORT", "587") or "587")),
        "smtp_user": db_map.get("otp_smtp_user") or env_get("SMTP_USER"),
        "smtp_password": db_map.get("otp_smtp_password") or env_get("SMTP_PASSWORD"),
        "smtp_from": db_map.get("otp_smtp_from") or env_get("SMTP_FROM") or db_map.get("otp_smtp_user") or env_get("SMTP_USER"),
        "resend_api_key": db_map.get("otp_resend_api_key") or env_get("RESEND_API_KEY"),
        "resend_from": db_map.get("otp_resend_from") or env_get("RESEND_FROM", "Siv Mey Chat <noreply@bongpechchat.site>"),
    }


def _norm_otp_phone(raw: str) -> str:
    s = re.sub(r"[^0-9+]", "", (raw or "").strip())
    if s.startswith("+"):
        s = s[1:]
    if not s:
        return ""
    if s.startswith("0") and 8 <= len(s) <= 10:
        s = "855" + s[1:]
    return s


def _mask_otp_target(channel: str, target: str) -> str:
    t = (target or "").strip()
    if channel == "phone":
        return ("***" + t[-3:]) if len(t) >= 4 else "***"
    if "@" in t:
        local, dom = t.split("@", 1)
        vis = local[:2] if len(local) >= 2 else local[:1]
        return f"{vis}***@{dom}"
    return "***"


def _send_sms_plasgate_sync(cfg: dict, phone_digits: str, code: str, purpose: str) -> dict:
    secret = (cfg.get("plasgate_secret") or "").strip()
    priv = (cfg.get("plasgate_private_key") or "").strip()
    sender = (cfg.get("plasgate_sender") or "PlasGateUAT").strip() or "PlasGateUAT"
    if not secret or not priv:
        raise HTTPException(
            status_code=400,
            detail="ប្រព័ន្ធផ្ញើ SMS (PlasGate) មិនទាន់បានកំណត់ Secret / Private Key ទេ! សូម Admin ចូលកំណត់ក្នុង OTP Gateway។",
        )
    action_txt = "Password Reset" if purpose == "forgot_password" else "Verification"
    url = f"https://cloudapi.plasgate.com/rest/send?private_key={urllib.parse.quote(priv, safe='')}"
    payload = json.dumps({
        "sender": sender,
        "to": phone_digits,
        "content": f"Siv Mey Chat {action_txt} OTP: #ma#{code}#ma# (Valid 5 mins). Do not share.",
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "X-Secret": secret,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "SivMeyChat/2.7",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw_body = resp.read().decode("utf-8", errors="ignore")
            try:
                parsed = json.loads(raw_body) if raw_body else {}
            except Exception:
                parsed = {"raw": raw_body}
            if isinstance(parsed, dict) and parsed.get("error"):
                raise HTTPException(status_code=502, detail=f"PlasGate SMS error: {parsed.get('message') or parsed.get('error')}")
            return {"ok": True, "provider": "plasgate", "response": parsed}
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="ignore")[:240]
        except Exception:
            pass
        raise HTTPException(status_code=502, detail=f"PlasGate HTTP {e.code}: {err_body or e.reason}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PlasGate connection failed: {e}")


def _send_email_otp_sync(cfg: dict, email_addr: str, code: str, purpose: str) -> dict:
    purpose_lbl = (
        "password reset" if purpose == "forgot_password"
        else ("turning on Two-Step Verification" if purpose == "two_step_enable"
        else ("turning off Two-Step Verification" if purpose == "two_step_disable"
        else ("Two-Step Verification login/reset" if purpose in ("two_step_login", "two_step_reset")
        else "email verification")))
    )
    subj = f"{code} is your Siv Mey Chat verification code"
    body_txt = (
        f"Siv Mey Chat Security Verification\n\n"
        f"Your verification code for {purpose_lbl} is: {code}\n\n"
        f"This code is valid for 5 minutes. Do not share this code with anyone.\n"
        f"If you did not request this code, you can safely ignore this message.\n"
    )
    body_html = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background-color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:460px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:10px;">
    <tr>
      <td style="padding:24px;">
        <div style="font-size:18px;font-weight:700;color:#0f172a;margin-bottom:12px;">Siv Mey Chat</div>
        <p style="margin:0 0 16px;font-size:14px;line-height:1.5;color:#334155;">Use the verification code below for {purpose_lbl}:</p>
        <div style="font-size:28px;font-weight:700;letter-spacing:6px;text-align:center;padding:14px;background:#f1f5f9;border:1px solid #cbd5e1;border-radius:8px;color:#0369a1;font-family:monospace;">{code}</div>
        <p style="margin:16px 0 0;font-size:12.5px;line-height:1.5;color:#64748b;">This code expires in 5 minutes. For your security, never share this code with anyone.</p>
      </td>
    </tr>
  </table>
</body>
</html>"""

    resend_key = (cfg.get("resend_api_key") or "").strip()
    if resend_key:
        payload = json.dumps({
            "from": cfg.get("resend_from") or "Siv Mey Chat <noreply@bongpechchat.site>",
            "to": [email_addr],
            "subject": subj,
            "text": body_txt,
            "html": body_html,
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return {"ok": True, "provider": "resend", "status": resp.status}
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="ignore")[:240]
            except Exception:
                pass
            raise HTTPException(status_code=502, detail=f"Resend Email HTTP {e.code}: {err_body or e.reason}")
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Resend connection failed: {e}")

    smtp_user = (cfg.get("smtp_user") or "").strip()
    smtp_pw = (cfg.get("smtp_password") or "").strip()
    smtp_host = (cfg.get("smtp_host") or "smtp.gmail.com").strip()
    smtp_port = int(cfg.get("smtp_port") or 587)
    raw_from = (cfg.get("smtp_from") or smtp_user).strip()
    if "<" not in raw_from and "@" in raw_from:
        raw_from = f"Siv Mey Chat <{raw_from}>"
    if not smtp_user or not smtp_pw:
        raise HTTPException(
            status_code=400,
            detail="ប្រព័ន្ធផ្ញើ Email មិនទាន់បានកំណត់ SMTP (Gmail App Password) ឬ Resend API Key ទេ! សូម Admin ចូលកំណត់ក្នុង OTP Gateway។",
        )
    msg = EmailMessage()
    msg["Subject"] = subj
    msg["From"] = raw_from
    msg["Reply-To"] = smtp_user
    msg["To"] = email_addr
    msg["Date"] = email.utils.formatdate(localtime=True)
    dom = smtp_user.split("@", 1)[1] if "@" in smtp_user else "bongpechchat.site"
    msg["Message-ID"] = email.utils.make_msgid(domain=dom)
    msg["X-Auto-Response-Suppress"] = "OOF, AutoReply"
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    try:
        ctx = ssl.create_default_context()
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15, context=ctx) as s:
                s.login(smtp_user, smtp_pw)
                s.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as s:
                s.ehlo()
                s.starttls(context=ctx)
                s.login(smtp_user, smtp_pw)
                s.send_message(msg)
        return {"ok": True, "provider": "smtp"}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SMTP Email error: {e}")


class OtpGatewayConfigReq(BaseModel):
    admin_id: Optional[str] = "ADMIN"
    plasgate_secret: Optional[str] = None
    plasgate_private_key: Optional[str] = None
    plasgate_sender: Optional[str] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None
    resend_api_key: Optional[str] = None
    resend_from: Optional[str] = None


class OtpSendReq(BaseModel):
    user_id: Optional[str] = ""
    channel: str
    purpose: str
    target: Optional[str] = ""


class OtpVerifyReq(BaseModel):
    user_id: Optional[str] = ""
    channel: str
    purpose: str
    target: Optional[str] = ""
    code: str
    new_password: Optional[str] = ""


@app.get("/api/admin/otp/config")
async def get_admin_otp_config(admin_id: str = "ADMIN"):
    if (admin_id or "").strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin only")
    cfg = _load_otp_gateway_config()
    return {
        "ok": True,
        "plasgate_secret_set": bool(cfg["plasgate_secret"]),
        "plasgate_private_key_set": bool(cfg["plasgate_private_key"]),
        "plasgate_sender": cfg["plasgate_sender"],
        "smtp_host": cfg["smtp_host"],
        "smtp_port": cfg["smtp_port"],
        "smtp_user": cfg["smtp_user"],
        "smtp_password_set": bool(cfg["smtp_password"]),
        "smtp_from": cfg["smtp_from"],
        "resend_api_key_set": bool(cfg["resend_api_key"]),
        "resend_from": cfg["resend_from"],
    }


@app.post("/api/admin/otp/config")
async def save_admin_otp_config(req: OtpGatewayConfigReq):
    if (req.admin_id or "").strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin only")
    updates = {}
    if req.plasgate_secret is not None and req.plasgate_secret.strip():
        updates["otp_plasgate_secret"] = req.plasgate_secret.strip()
    if req.plasgate_private_key is not None and req.plasgate_private_key.strip():
        updates["otp_plasgate_private_key"] = req.plasgate_private_key.strip()
    if req.plasgate_sender is not None:
        updates["otp_plasgate_sender"] = req.plasgate_sender.strip() or "PlasGateUAT"
    if req.smtp_host is not None:
        updates["otp_smtp_host"] = req.smtp_host.strip() or "smtp.gmail.com"
    if req.smtp_port is not None:
        updates["otp_smtp_port"] = str(int(req.smtp_port or 587))
    if req.smtp_user is not None:
        updates["otp_smtp_user"] = req.smtp_user.strip()
    if req.smtp_password is not None and req.smtp_password.strip():
        updates["otp_smtp_password"] = req.smtp_password.strip()
    if req.smtp_from is not None:
        updates["otp_smtp_from"] = req.smtp_from.strip()
    if req.resend_api_key is not None and req.resend_api_key.strip():
        updates["otp_resend_api_key"] = req.resend_api_key.strip()
    if req.resend_from is not None:
        updates["otp_resend_from"] = req.resend_from.strip()

    with _db_lock:
        conn = _get_conn()
        for k, v in updates.items():
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES (?, ?)", (k, v))
        conn.commit()
        conn.close()
    return await get_admin_otp_config("ADMIN")


class NextcloudConfigReq(BaseModel):
    admin_id: Optional[str] = "ADMIN"
    enabled: Optional[bool] = None
    url: Optional[str] = None
    user: Optional[str] = None
    password: Optional[str] = None
    folder: Optional[str] = None
    interval_min: Optional[int] = None


@app.get("/api/admin/nextcloud/config")
async def get_admin_nextcloud_config(admin_id: str = "ADMIN"):
    if (admin_id or "").strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin only")
    cfg = _load_nc_backup_config()
    return {
        "ok": True,
        "enabled": cfg["enabled"],
        "url": cfg["url"],
        "user": cfg["user"],
        "password_set": bool(cfg["password"]),
        "folder": cfg["folder"],
        "interval_min": cfg["interval_min"],
        "last_at": cfg["last_at"],
        "last_status": cfg["last_status"],
        "last_stats": cfg["last_stats"],
    }


@app.post("/api/admin/nextcloud/config")
async def save_admin_nextcloud_config(req: NextcloudConfigReq):
    if (req.admin_id or "").strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin only")
    updates = {}
    if req.enabled is not None:
        updates["nc_enabled"] = "1" if req.enabled else "0"
    if req.url is not None:
        updates["nc_url"] = req.url.strip().rstrip("/")
    if req.user is not None:
        updates["nc_user"] = req.user.strip()
    if req.password is not None and req.password.strip():
        updates["nc_pass"] = req.password.strip()
    if req.folder is not None:
        updates["nc_folder"] = req.folder.strip().strip("/") or "SivMeyChat_Backup"
    if req.interval_min is not None:
        updates["nc_interval_min"] = str(max(5, int(req.interval_min or 60)))
    with _db_lock:
        conn = _get_conn()
        for k, v in updates.items():
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES (?, ?)", (k, v))
        conn.commit()
        conn.close()
    return await get_admin_nextcloud_config("ADMIN")


@app.post("/api/admin/nextcloud/test")
async def test_admin_nextcloud(req: NextcloudConfigReq):
    if (req.admin_id or "").strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin only")
    cfg = _load_nc_backup_config()
    nc_url = (req.url if req.url is not None else cfg["url"]).strip().rstrip("/")
    nc_user = (req.user if req.user is not None else cfg["user"]).strip()
    nc_pass = (req.password.strip() if (req.password and req.password.strip()) else cfg["password"]).strip()
    nc_folder = (req.folder if req.folder is not None else cfg["folder"]).strip().strip("/") or "SivMeyChat_Backup"
    res = await asyncio.to_thread(_nc_test_connection_sync, nc_url, nc_user, nc_pass, nc_folder)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "Connection failed")
    return res


@app.post("/api/admin/nextcloud/backup_now")
async def run_admin_nextcloud_backup_now(req: NextcloudConfigReq):
    global _nc_last_run_ts
    if (req.admin_id or "").strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin only")
    try:
        res = await asyncio.to_thread(_run_nextcloud_backup_sync)
        if res.get("ok"):
            _nc_last_run_ts = time.time()
            return res
        raise HTTPException(status_code=400, detail=res.get("error") or "Backup failed")
    except HTTPException:
        raise
    except Exception as exc:
        with _db_lock:
            conn = _get_conn()
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_at', ?)", (_now_str(),))
            conn.execute("INSERT OR REPLACE INTO app_settings (k, v) VALUES ('nc_last_status', ?)", (f"❌ {str(exc)[:140]}",))
            conn.commit()
            conn.close()
        raise HTTPException(status_code=502, detail=f"Nextcloud backup failed: {exc}")


@app.post("/api/otp/send")
async def send_otp_api(req: OtpSendReq):
    channel = (req.channel or "").strip().lower()
    purpose = (req.purpose or "").strip().lower()
    uid = (req.user_id or "").strip().upper()
    raw_target = (req.target or "").strip()

    if channel not in ("phone", "email"):
        raise HTTPException(status_code=400, detail="Channel must be phone or email")
    if purpose not in (
        "verify_phone",
        "verify_email",
        "forgot_password",
        "two_step_enable",
        "two_step_disable",
        "two_step_login",
        "two_step_reset",
    ):
        raise HTTPException(status_code=400, detail="Invalid OTP purpose")
    if not uid:
        raise HTTPException(status_code=400, detail="សូមបញ្ចូល Account ID!")

    with _db_lock:
        conn = _get_conn()
        urow = conn.execute(
            """
            SELECT user_id, username, status,
                   COALESCE(phone,'') AS phone,
                   COALESCE(email,'') AS email,
                   COALESCE(two_step_email,'') AS two_step_email,
                   COALESCE(two_step_hash,'') AS two_step_hash
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not urow:
            conn.close()
            raise HTTPException(status_code=404, detail=f"រកមិនឃើញ ID '{uid}' ក្នុងប្រព័ន្ធទេ!")
        if urow["status"] != "active":
            conn.close()
            raise HTTPException(status_code=403, detail="គណនីនេះត្រូវបានបិទ (Banned)!")

        if purpose == "forgot_password":
            chosen = urow["phone"] if channel == "phone" else (urow["email"] or urow["two_step_email"])
            if not (chosen or "").strip():
                conn.close()
                lbl = "លេខទូរស័ព្ទ" if channel == "phone" else "Email"
                raise HTTPException(
                    status_code=400,
                    detail=f"គណនីនេះមិនទាន់បានភ្ជាប់ {lbl} ទេ! សូមប្រើ Recovery PIN ឬស្នើសុំ Admin។",
                )
            display_target = chosen.strip()
        elif purpose in ("two_step_disable", "two_step_login", "two_step_reset"):
            chosen = (urow["two_step_email"] or urow["email"] or "").strip()
            if not chosen:
                conn.close()
                raise HTTPException(
                    status_code=400,
                    detail="គណនីនេះមិនមាន Recovery Email សម្រាប់ Two-Step Verification ទេ! សូមទាក់ទង Admin។",
                )
            display_target = chosen
        else:
            chosen = raw_target or (urow["phone"] if channel == "phone" else (urow["email"] or urow["two_step_email"]))
            display_target = (chosen or "").strip()

        if channel == "phone":
            norm_target = _norm_otp_phone(display_target)
            if len(norm_target) < 8 or len(norm_target) > 15:
                conn.close()
                raise HTTPException(status_code=400, detail="សូមបញ្ចូលលេខទូរស័ព្ទឱ្យបានត្រឹមត្រូវ (ឧ. 099322967 ឬ +85599322967)!")
        else:
            norm_target = display_target.lower()
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", norm_target):
                conn.close()
                raise HTTPException(status_code=400, detail="សូមបញ្ចូល Email ឱ្យបានត្រឹមត្រូវ (ឧ. name@gmail.com)!")

        now_dt = datetime.datetime.utcnow()
        now_str = now_dt.isoformat() + "Z"
        cooldown_cutoff = (now_dt - datetime.timedelta(seconds=60)).isoformat() + "Z"
        day_cutoff = (now_dt - datetime.timedelta(hours=24)).isoformat() + "Z"

        recent = conn.execute(
            """
            SELECT created_at FROM otp_codes
            WHERE channel = ? AND target = ? AND created_at > ?
            ORDER BY id DESC LIMIT 1
            """,
            (channel, norm_target, cooldown_cutoff),
        ).fetchone()
        if recent:
            conn.close()
            raise HTTPException(status_code=429, detail="សូមរង់ចាំ ៦០ វិនាទី មុនពេលសុំលេខកូដ OTP ថ្មី!")

        day_cnt = conn.execute(
            "SELECT COUNT(*) FROM otp_codes WHERE channel = ? AND target = ? AND created_at > ?",
            (channel, norm_target, day_cutoff),
        ).fetchone()[0]
        if day_cnt >= 10:
            conn.close()
            raise HTTPException(status_code=429, detail="បានស្នើ OTP លើសកំណត់ក្នុង ២៤ ម៉ោង! សូមសាកល្បងពេលក្រោយ។")

        code = f"{secrets.randbelow(1000000):06d}"
        exp_str = (now_dt + datetime.timedelta(minutes=5)).isoformat() + "Z"
        cur = conn.cursor()
        cur.execute(
            "UPDATE otp_codes SET used = 1 WHERE user_id = ? AND channel = ? AND purpose = ? AND used = 0",
            (uid, channel, purpose),
        )
        cur.execute(
            """
            INSERT INTO otp_codes (user_id, channel, purpose, target, display_target, code_hash, attempts, used, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (uid, channel, purpose, norm_target, display_target, _hash_secret(code), exp_str, now_str),
        )
        otp_row_id = cur.lastrowid
        conn.commit()
        conn.close()

    cfg = _load_otp_gateway_config()
    try:
        if channel == "phone":
            await asyncio.to_thread(_send_sms_plasgate_sync, cfg, norm_target, code, purpose)
        else:
            await asyncio.to_thread(_send_email_otp_sync, cfg, norm_target, code, purpose)
    except Exception:
        with _db_lock:
            conn = _get_conn()
            conn.execute("DELETE FROM otp_codes WHERE id = ?", (otp_row_id,))
            conn.commit()
            conn.close()
        raise

    masked = _mask_otp_target(channel, norm_target)
    return {
        "ok": True,
        "masked_target": masked,
        "expires_in": 300,
        "message": f"✅ បានផ្ញើលេខកូដ OTP 6 ខ្ទង់ទៅ {masked} រួចរាល់! (មានសុពលភាព ៥ នាទី)",
    }


def _consume_otp_or_raise(conn, uid: str, channel: str, purposes, code: str, expected_target: str = "") -> str:
    clean_code = re.sub(r"\s+", "", (code or "").strip())
    if len(clean_code) != 6 or not clean_code.isdigit():
        raise HTTPException(status_code=400, detail="សូមបញ្ចូលលេខកូដ OTP 6 ខ្ទង់ឱ្យបានត្រឹមត្រូវ!")
    p_list = (purposes,) if isinstance(purposes, str) else tuple(purposes)
    placeholders = ",".join(["?"] * len(p_list))
    now_str = datetime.datetime.utcnow().isoformat() + "Z"
    row = conn.execute(
        f"""
        SELECT * FROM otp_codes
        WHERE user_id = ? AND channel = ? AND purpose IN ({placeholders}) AND used = 0
        ORDER BY id DESC LIMIT 1
        """,
        (uid, channel, *p_list),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="មិនមានលេខកូដ OTP សកម្មទេ! សូមចុច Send / Add Email ម្តងទៀត។")
    if expected_target and (row["target"] or "").lower() != expected_target.strip().lower():
        raise HTTPException(status_code=400, detail="Email មិនត្រូវគ្នានឹងលេខកូដ OTP ដែលបានផ្ញើទេ!")
    if (row["expires_at"] or "") < now_str:
        conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
        conn.commit()
        raise HTTPException(status_code=400, detail="លេខកូដ OTP ផុតកំណត់ហើយ (លើស ៥ នាទី)! សូមស្នើលេខកូដថ្មី។")
    if int(row["attempts"] or 0) >= 5:
        conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
        conn.commit()
        raise HTTPException(status_code=400, detail="បញ្ចូល OTP ខុសលើស ៥ ដង! សូមស្នើលេខកូដថ្មី។")
    if not _verify_secret(clean_code, row["code_hash"]):
        new_att = int(row["attempts"] or 0) + 1
        conn.execute(
            "UPDATE otp_codes SET attempts = ?, used = CASE WHEN ? >= 5 THEN 1 ELSE 0 END WHERE id = ?",
            (new_att, new_att, row["id"]),
        )
        conn.commit()
        raise HTTPException(status_code=401, detail=f"លេខកូដ OTP មិនត្រឹមត្រូវទេ! (នៅសល់ {max(0, 5 - new_att)} ដង)")
    conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
    return (row["display_target"] or row["target"] or "").strip()


class TwoStepEnableReq(BaseModel):
    user_id: str
    two_step_password: str
    two_step_hint: Optional[str] = ""
    email: str
    otp_code: str


class TwoStepDisableReq(BaseModel):
    user_id: str
    two_step_password: str
    otp_code: str


class TwoStepResetReq(BaseModel):
    user_id: str
    password: str
    otp_code: str
    new_two_step_password: str
    new_two_step_hint: Optional[str] = ""


@app.post("/api/two_step/enable")
async def enable_two_step_with_otp(req: TwoStepEnableReq):
    uid = req.user_id.strip().upper()
    pw = (req.two_step_password or "").strip()
    hint = (req.two_step_hint or "").strip()[:80]
    email_addr = (req.email or "").strip()
    if len(pw) < 3:
        raise HTTPException(status_code=400, detail="Two-Step Password ត្រូវមានយ៉ាងតិច 3 តួអក្សរ!")
    if not email_addr or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email_addr.lower()):
        raise HTTPException(status_code=400, detail="សូមបញ្ចូល Email ឱ្យបានត្រឹមត្រូវ!")

    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, COALESCE(email,'') AS email FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        _consume_otp_or_raise(conn, uid, "email", "two_step_enable", req.otp_code, expected_target=email_addr.lower())
        conn.execute(
            """
            UPDATE users
            SET two_step_enabled = 1, two_step_hash = ?, two_step_hint = ?, two_step_email = ?,
                email = CASE WHEN COALESCE(email,'') = '' THEN ? ELSE email END,
                email_verified = CASE WHEN LOWER(COALESCE(email,'')) = LOWER(?) OR COALESCE(email,'') = '' THEN 1 ELSE email_verified END
            WHERE user_id = ?
            """,
            (_hash_secret(pw), hint, email_addr, email_addr, email_addr, uid),
        )
        conn.commit()
        conn.close()

    return await get_privacy_security_api(uid)


@app.post("/api/two_step/disable")
async def disable_two_step_with_otp(req: TwoStepDisableReq):
    uid = req.user_id.strip().upper()
    pw = (req.two_step_password or "").strip()
    if not pw:
        raise HTTPException(status_code=400, detail="សូមបញ្ចូល Password Two-Step បច្ចុប្បន្ន!")

    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, COALESCE(two_step_hash,'') AS two_step_hash FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        if row["two_step_hash"] and not _verify_secret(pw, row["two_step_hash"]):
            conn.close()
            raise HTTPException(status_code=401, detail="Password Two-Step Verification មិនត្រឹមត្រូវទេ!")
        _consume_otp_or_raise(conn, uid, "email", "two_step_disable", req.otp_code)
        conn.execute(
            "UPDATE users SET two_step_enabled = 0, two_step_hash = '', two_step_hint = '', two_step_email = '' WHERE user_id = ?",
            (uid,),
        )
        conn.commit()
        conn.close()

    return await get_privacy_security_api(uid)


@app.post("/api/two_step/reset")
async def reset_two_step_with_otp(req: TwoStepResetReq):
    uid = req.user_id.strip().upper()
    login_pw = (req.password or "").strip()
    new_2fa = (req.new_two_step_password or "").strip()
    new_hint = (req.new_two_step_hint or "").strip()[:80]
    if len(new_2fa) < 3:
        raise HTTPException(status_code=400, detail="New Two-Step Password ត្រូវមានយ៉ាងតិច 3 តួអក្សរ!")

    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, COALESCE(password_hash,'') AS password_hash FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        stored_pw_hash = row["password_hash"] or ""
        pw_ok = _verify_secret(login_pw, stored_pw_hash) if stored_pw_hash else (login_pw.upper() == uid)
        if not pw_ok:
            conn.close()
            raise HTTPException(status_code=401, detail="Account Password មិនត្រឹមត្រូវទេ!")
        _consume_otp_or_raise(conn, uid, "email", ("two_step_reset", "two_step_login"), req.otp_code)
        conn.execute(
            "UPDATE users SET two_step_enabled = 1, two_step_hash = ?, two_step_hint = ? WHERE user_id = ?",
            (_hash_secret(new_2fa), new_hint, uid),
        )
        conn.commit()
        conn.close()

    return {"ok": True, "message": "✅ បានកំណត់ Two-Step Password ថ្មីជោគជ័យ!"}


@app.post("/api/otp/verify")
async def verify_otp_api(req: OtpVerifyReq):
    channel = (req.channel or "").strip().lower()
    purpose = (req.purpose or "").strip().lower()
    uid = (req.user_id or "").strip().upper()
    code = re.sub(r"\s+", "", (req.code or "").strip())
    new_pw = (req.new_password or "").strip()

    if not uid or len(code) != 6 or not code.isdigit():
        raise HTTPException(status_code=400, detail="សូមបញ្ចូលលេខកូដ OTP 6 ខ្ទង់ឱ្យបានត្រឹមត្រូវ!")
    if purpose == "forgot_password" and len(new_pw) < 4:
        raise HTTPException(status_code=400, detail="សូមបញ្ចូល Password ថ្មី (យ៉ាងតិច 4 តួអក្សរ)!")

    now_str = datetime.datetime.utcnow().isoformat() + "Z"
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT * FROM otp_codes
            WHERE user_id = ? AND channel = ? AND purpose = ? AND used = 0
            ORDER BY id DESC LIMIT 1
            """,
            (uid, channel, purpose),
        ).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=400, detail="មិនមានលេខកូដ OTP សកម្មទេ! សូមចុច Send Code ម្តងទៀត។")
        if (row["expires_at"] or "") < now_str:
            conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
            conn.commit()
            conn.close()
            raise HTTPException(status_code=400, detail="លេខកូដ OTP ផុតកំណត់ហើយ (លើស ៥ នាទី)! សូមស្នើលេខកូដថ្មី។")
        if int(row["attempts"] or 0) >= 5:
            conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
            conn.commit()
            conn.close()
            raise HTTPException(status_code=400, detail="បញ្ចូល OTP ខុសលើស ៥ ដង! សូមស្នើលេខកូដថ្មី។")

        if not _verify_secret(code, row["code_hash"]):
            new_att = int(row["attempts"] or 0) + 1
            conn.execute(
                "UPDATE otp_codes SET attempts = ?, used = CASE WHEN ? >= 5 THEN 1 ELSE 0 END WHERE id = ?",
                (new_att, new_att, row["id"]),
            )
            conn.commit()
            conn.close()
            raise HTTPException(status_code=401, detail=f"លេខកូដ OTP មិនត្រឹមត្រូវទេ! (នៅសល់ {max(0, 5 - new_att)} ដង)")

        conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
        saved_disp = (row["display_target"] or row["target"] or "").strip()

        if purpose == "verify_phone":
            conn.execute(
                "UPDATE users SET phone = ?, phone_verified = 1 WHERE user_id = ?",
                (saved_disp, uid),
            )
            msg = f"✅ បានផ្ទៀងផ្ទាត់លេខទូរស័ព្ទ {saved_disp} ជោគជ័យ!"
        elif purpose == "verify_email":
            conn.execute(
                "UPDATE users SET email = ?, email_verified = 1 WHERE user_id = ?",
                (saved_disp, uid),
            )
            msg = f"✅ បានផ្ទៀងផ្ទាត់ Email {saved_disp} ជោគជ័យ!"
        elif purpose == "forgot_password":
            conn.execute(
                "UPDATE users SET password_hash = ?, reset_requested = 0, reset_note = '', session_token = '' WHERE user_id = ?",
                (_hash_secret(new_pw), uid),
            )
            conn.execute("UPDATE user_sessions SET status = 'revoked' WHERE user_id = ? AND status = 'active'", (uid,))
            msg = "✅ បានផ្ទៀងផ្ទាត់ OTP និងប្តូរ Password ថ្មីជោគជ័យ! អ្នកអាច Login ឥឡូវនេះបាន។"
        else:
            msg = "✅ Verified!"

        conn.commit()
        conn.close()

    await manager.broadcast_all({"event": "users_updated"})
    return {
        "ok": True,
        "channel": channel,
        "purpose": purpose,
        "verified_value": saved_disp,
        "message": msg,
    }


# ==============================================================================
# PRIVACY & SECURITY SETTINGS ENDPOINTS
# ==============================================================================
def _norm_privacy_scope(val: Optional[str], default: str = "friends") -> str:
    v = (val or "").strip().lower()
    if v in ("everybody", "all", "public"):
        return "everybody"
    if v in ("friend", "friends", "contacts"):
        return "friends"
    if v in ("nobody", "none", "only_me"):
        return "nobody"
    return default


def _can_view_privacy(scope: str, is_friend: bool, requester_uid: str = "", target_uid: str = "") -> bool:
    if requester_uid and target_uid and requester_uid == target_uid:
        return True
    s = _norm_privacy_scope(scope, "everybody")
    if s == "everybody":
        return True
    if s == "friends":
        return bool(is_friend)
    return False


class PrivacySecurityUpdateReq(BaseModel):
    user_id: str
    two_step_enabled: Optional[bool] = None
    two_step_password: Optional[str] = None
    two_step_hint: Optional[str] = None
    two_step_email: Optional[str] = None
    auto_delete_hours: Optional[int] = None
    passcode_enabled: Optional[bool] = None
    passcode: Optional[str] = None
    privacy_email: Optional[str] = None
    privacy_phone: Optional[str] = None
    privacy_last_seen: Optional[str] = None


class PasskeyAddReq(BaseModel):
    user_id: str
    label: Optional[str] = "Device Passkey"


class SessionRevokeReq(BaseModel):
    user_id: str
    session_id: Optional[int] = None
    revoke_all_others: Optional[bool] = False
    current_token: Optional[str] = ""


class UnblockReq(BaseModel):
    user_id: str
    target_id: str


@app.get("/api/privacy_security/{user_id}")
async def get_privacy_security_api(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            """
            SELECT user_id,
                   COALESCE(phone,'') AS phone, COALESCE(email,'') AS email,
                   COALESCE(phone_verified,0) AS phone_verified,
                   COALESCE(email_verified,0) AS email_verified,
                   COALESCE(two_step_enabled,0) AS two_step_enabled,
                   COALESCE(two_step_hint,'') AS two_step_hint,
                   COALESCE(two_step_email,'') AS two_step_email,
                   COALESCE(auto_delete_hours,0) AS auto_delete_hours,
                   COALESCE(passcode_enabled,0) AS passcode_enabled,
                   COALESCE(passkeys_json,'[]') AS passkeys_json,
                   COALESCE(privacy_email,'friends') AS privacy_email,
                   COALESCE(privacy_phone,'friends') AS privacy_phone,
                   COALESCE(privacy_last_seen,'everybody') AS privacy_last_seen
            FROM users WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")

        blk_rows = conn.execute(
            """
            SELECT b.blocked_id, b.created_at, COALESCE(u.username, b.blocked_id) AS username, COALESCE(u.avatar_url,'') AS avatar_url
            FROM blocked_users b
            LEFT JOIN users u ON u.user_id = b.blocked_id
            WHERE b.user_id = ?
            ORDER BY b.created_at DESC
            """,
            (uid,),
        ).fetchall()
        conn.close()

    try:
        passkeys = json.loads(row["passkeys_json"] or "[]")
        if not isinstance(passkeys, list):
            passkeys = []
    except Exception:
        passkeys = []

    sess_report = _get_user_sessions_report(uid) or {}
    sessions = [s for s in (sess_report.get("sessions") or []) if (s.get("status") or "active") == "active"]
    live_conns = sess_report.get("live_connections") or []
    active_sess_count = max(len(sessions), len(live_conns))

    return {
        "ok": True,
        "two_step_enabled": bool(row["two_step_enabled"]),
        "two_step_hint": row["two_step_hint"] or "",
        "two_step_email": row["two_step_email"] or "",
        "auto_delete_hours": int(row["auto_delete_hours"] or 0),
        "passcode_enabled": bool(row["passcode_enabled"]),
        "passkeys": passkeys,
        "passkeys_count": len(passkeys),
        "blocked_users": [
            {
                "user_id": r["blocked_id"],
                "username": r["username"],
                "avatar_url": r["avatar_url"],
                "blocked_at": r["created_at"],
            }
            for r in blk_rows
        ],
        "blocked_count": len(blk_rows),
        "active_sessions": sessions,
        "live_connections": live_conns,
        "active_sessions_count": active_sess_count,
        "privacy_email": _norm_privacy_scope(row["privacy_email"], "friends"),
        "privacy_phone": _norm_privacy_scope(row["privacy_phone"], "friends"),
        "privacy_last_seen": _norm_privacy_scope(row["privacy_last_seen"], "everybody"),
        "phone": row["phone"] or "",
        "email": row["email"] or "",
        "phone_verified": bool(row["phone_verified"]),
        "email_verified": bool(row["email_verified"]),
    }


@app.post("/api/privacy_security/update")
async def update_privacy_security_api(req: PrivacySecurityUpdateReq):
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        cur = conn.cursor()
        if req.two_step_enabled is not None:
            if req.two_step_enabled:
                pw = (req.two_step_password or "").strip()
                if pw:
                    cur.execute(
                        "UPDATE users SET two_step_enabled = 1, two_step_hash = ?, two_step_hint = ? WHERE user_id = ?",
                        (_hash_secret(pw), (req.two_step_hint or "").strip()[:80], uid),
                    )
                else:
                    cur.execute("UPDATE users SET two_step_enabled = 1 WHERE user_id = ?", (uid,))
                if req.two_step_email is not None:
                    cur.execute(
                        "UPDATE users SET two_step_email = ? WHERE user_id = ?",
                        ((req.two_step_email or "").strip()[:120], uid),
                    )
            else:
                cur.execute("UPDATE users SET two_step_enabled = 0, two_step_hash = '', two_step_hint = '', two_step_email = '' WHERE user_id = ?", (uid,))
        elif req.two_step_email is not None:
            cur.execute(
                "UPDATE users SET two_step_email = ? WHERE user_id = ?",
                ((req.two_step_email or "").strip()[:120], uid),
            )
        if req.auto_delete_hours is not None:
            hrs = max(0, int(req.auto_delete_hours))
            cur.execute("UPDATE users SET auto_delete_hours = ? WHERE user_id = ?", (hrs, uid))
        if req.passcode_enabled is not None:
            if req.passcode_enabled:
                pc = (req.passcode or "").strip()
                if pc:
                    cur.execute(
                        "UPDATE users SET passcode_enabled = 1, passcode_hash = ? WHERE user_id = ?",
                        (_hash_secret(pc), uid),
                    )
                else:
                    cur.execute("UPDATE users SET passcode_enabled = 1 WHERE user_id = ?", (uid,))
            else:
                cur.execute("UPDATE users SET passcode_enabled = 0, passcode_hash = '' WHERE user_id = ?", (uid,))
        if req.privacy_email is not None:
            cur.execute("UPDATE users SET privacy_email = ? WHERE user_id = ?", (_norm_privacy_scope(req.privacy_email, "friends"), uid))
        if req.privacy_phone is not None:
            cur.execute("UPDATE users SET privacy_phone = ? WHERE user_id = ?", (_norm_privacy_scope(req.privacy_phone, "friends"), uid))
        if req.privacy_last_seen is not None:
            cur.execute("UPDATE users SET privacy_last_seen = ? WHERE user_id = ?", (_norm_privacy_scope(req.privacy_last_seen, "everybody"), uid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return await get_privacy_security_api(uid)


@app.post("/api/privacy_security/passkeys/add")
async def add_passkey_api(req: PasskeyAddReq):
    uid = req.user_id.strip().upper()
    lbl = (req.label or "Device Passkey").strip()[:60]
    now = _now_str()
    pk_id = f"PK-{uuid.uuid4().hex[:10].upper()}"
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT COALESCE(passkeys_json,'[]') AS pk FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        try:
            pks = json.loads(row["pk"] or "[]")
            if not isinstance(pks, list):
                pks = []
        except Exception:
            pks = []
        pks.append({"id": pk_id, "label": lbl, "created_at": now})
        conn.execute("UPDATE users SET passkeys_json = ? WHERE user_id = ?", (json.dumps(pks, ensure_ascii=False), uid))
        conn.commit()
        conn.close()
    return {"ok": True, "passkeys": pks, "passkeys_count": len(pks)}


@app.delete("/api/privacy_security/passkeys/{user_id}/{pk_id}")
async def delete_passkey_api(user_id: str, pk_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT COALESCE(passkeys_json,'[]') AS pk FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")
        try:
            pks = [p for p in json.loads(row["pk"] or "[]") if p.get("id") != pk_id]
        except Exception:
            pks = []
        conn.execute("UPDATE users SET passkeys_json = ? WHERE user_id = ?", (json.dumps(pks, ensure_ascii=False), uid))
        conn.commit()
        conn.close()
    return {"ok": True, "passkeys": pks, "passkeys_count": len(pks)}


@app.post("/api/privacy_security/sessions/revoke")
async def revoke_user_session_self(req: SessionRevokeReq):
    uid = req.user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        if req.session_id:
            conn.execute(
                "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE id = ? AND user_id = ?",
                (now, int(req.session_id), uid),
            )
        elif req.revoke_all_others:
            cur_tok = (req.current_token or "").strip()
            if cur_tok:
                conn.execute(
                    "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE user_id = ? AND session_token != ? AND status = 'active'",
                    (now, uid, cur_tok),
                )
            else:
                conn.execute(
                    "UPDATE user_sessions SET status = 'revoked', last_seen = ? WHERE user_id = ? AND status = 'active'",
                    (now, uid),
                )
        conn.commit()
        conn.close()
    return await get_privacy_security_api(uid)


@app.post("/api/privacy_security/unblock")
async def unblock_user_self(req: UnblockReq):
    uid = req.user_id.strip().upper()
    tid = req.target_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        conn.execute("DELETE FROM blocked_users WHERE user_id = ? AND blocked_id = ?", (uid, tid))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    return await get_privacy_security_api(uid)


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
            SELECT user_id, username, avatar_url, COALESCE(cover_url, '') AS cover_url, COALESCE(bio, '') AS bio,
                   COALESCE(phone, '') AS phone, COALESCE(email, '') AS email,
                   COALESCE(privacy_phone, 'friends') AS privacy_phone,
                   COALESCE(privacy_email, 'friends') AS privacy_email,
                   COALESCE(privacy_last_seen, 'everybody') AS privacy_last_seen
            FROM users
            WHERE user_id != ?
              AND (UPPER(user_id) LIKE UPPER(?) OR LOWER(username) LIKE LOWER(?) OR REPLACE(COALESCE(phone,''), ' ', '') LIKE ? OR LOWER(COALESCE(email,'')) LIKE LOWER(?))
            LIMIT 15
            """,
            (uid, like, like, f"%{q_clean.replace(' ', '')}%", like),
        ).fetchall()
        f_rows = conn.execute("SELECT friend_id FROM friends WHERE user_id = ?", (uid,)).fetchall()
        f_set = {fr["friend_id"] for fr in f_rows}

        q_up = q_clean.upper()
        grp_like = f"%{q_clean}%"
        grp_rows = conn.execute(
            """
            SELECT g.group_id, g.name, COALESCE(g.avatar_url,'') AS avatar_url,
                   COALESCE(g.cover_url,'') AS cover_url, COALESCE(g.description,'') AS description,
                   COALESCE(g.group_type,'Private') AS group_type,
                   COALESCE(g.history_visible,0) AS history_visible,
                   COALESCE(g.approve_new_members,0) AS approve_new_members
            FROM groups g
            WHERE EXISTS (SELECT 1 FROM group_members gm2 WHERE gm2.group_id = g.group_id)
              AND (UPPER(g.group_id) LIKE UPPER(?) OR (LOWER(COALESCE(g.group_type,'Private')) = 'public' AND LOWER(g.name) LIKE LOWER(?)))
            ORDER BY CASE WHEN UPPER(g.group_id) = ? THEN 0 ELSE 1 END, g.created_at DESC
            LIMIT 15
            """,
            (grp_like, grp_like, q_up),
        ).fetchall()
        groups_out = []
        for gr in grp_rows:
            gid_r = gr["group_id"]
            mcnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid_r,)).fetchone()["c"]
            is_mem = bool(conn.execute("SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?", (gid_r, uid)).fetchone())
            is_pend = False if is_mem else bool(
                conn.execute("SELECT 1 FROM group_join_requests WHERE group_id = ? AND user_id = ? AND status = 'pending'", (gid_r, uid)).fetchone()
            )
            groups_out.append(
                {
                    "group_id": gid_r,
                    "name": gr["name"],
                    "avatar_url": gr["avatar_url"],
                    "cover_url": gr["cover_url"],
                    "description": gr["description"],
                    "group_type": gr["group_type"],
                    "history_visible": bool(gr["history_visible"]),
                    "approve_new_members": bool(gr["approve_new_members"]),
                    "member_count": mcnt,
                    "is_member": is_mem,
                    "pending_request": is_pend,
                }
            )
        conn.close()
    return {
        "users": [
            {
                "user_id": r["user_id"],
                "username": r["username"],
                "avatar_url": r["avatar_url"] or "",
                "cover_url": r["cover_url"] or "",
                "bio": r["bio"] or "",
                "phone": (r["phone"] or "") if _can_view_privacy(r["privacy_phone"], r["user_id"] in f_set, uid, r["user_id"]) else "",
                "email": (r["email"] or "") if _can_view_privacy(r["privacy_email"], r["user_id"] in f_set, uid, r["user_id"]) else "",
                "online": bool(getattr(manager, "is_online", lambda _: False)(r["user_id"])) if _can_view_privacy(r["privacy_last_seen"], r["user_id"] in f_set, uid, r["user_id"]) else False,
            }
            for r in rows
        ],
        "groups": groups_out,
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

        # Check block status before adding friend
        _, peer_blocked_me = _is_blocked_pair(conn, u1, u2)
        if peer_blocked_me:
            conn.close()
            raise HTTPException(status_code=403, detail="Cannot send friend request: this user has blocked you.")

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
    with _db_lock:
        conn = _get_conn()
        grp_rows = conn.execute(
            """
            SELECT r.group_id, COALESCE(g.name, r.group_id) AS group_name,
                   COALESCE(g.avatar_url, '') AS group_avatar,
                   r.user_id, COALESCE(u.username, r.user_id) AS username,
                   COALESCE(u.avatar_url, '') AS avatar_url,
                   r.invited_by, r.created_at
            FROM group_join_requests r
            JOIN groups g ON g.group_id = r.group_id
            LEFT JOIN users u ON u.user_id = r.user_id
            LEFT JOIN group_members gm ON gm.group_id = g.group_id AND gm.user_id = ?
            WHERE r.status = 'pending'
              AND (? = 'ADMIN' OR UPPER(g.created_by) = ? OR COALESCE(gm.role, '') = 'admin')
            ORDER BY r.created_at DESC
            """,
            (uid, uid, uid),
        ).fetchall()
        conn.close()
    grp_reqs = [
        {
            "group_id": gr["group_id"],
            "group_name": gr["group_name"] or gr["group_id"],
            "group_avatar": gr["group_avatar"] or "",
            "user_id": gr["user_id"],
            "username": gr["username"] or gr["user_id"],
            "avatar_url": gr["avatar_url"] or "",
            "invited_by": gr["invited_by"] or "",
            "created_at": gr["created_at"],
        }
        for gr in grp_rows
    ]
    return {"requests": reqs, "group_requests": grp_reqs}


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
        _create_user_notif(conn, u2, u1, "friend_accepted", message="accepted your friend request")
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
    await manager.send_to_user(u2, {"event": "notification_new", "notif_type": "friend_accepted", "actor_id": u1})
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
    cover_url: Optional[str] = None
    group_type: Optional[str] = None
    history_visible: Optional[bool] = None
    reactions: Optional[str] = None
    welcome_msg: Optional[str] = None
    welcome_enabled: Optional[bool] = None
    approve_new_members: Optional[bool] = None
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


def _get_group_admin_uids(conn, gid: str) -> set[str]:
    """Return all user IDs with admin/owner authority for a group."""
    grp = conn.execute("SELECT created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
    admins = {"ADMIN"}
    if grp and grp["created_by"]:
        admins.add(str(grp["created_by"]).strip().upper())
    rows = conn.execute(
        "SELECT user_id FROM group_members WHERE group_id = ? AND role = 'admin'",
        (gid,),
    ).fetchall()
    for r in rows:
        if r["user_id"]:
            admins.add(str(r["user_id"]).strip().upper())
    return admins


async def _notify_group_admins_join_request(gid: str, requester_id: str = ""):
    """Notify group owner/admins via WebSocket + Push when pending join requests change."""
    admin_uids = set()
    pending_cnt = 0
    g_name = gid
    req_name = requester_id
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute("SELECT name, created_by FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if grp:
            g_name = grp["name"] or gid
        admin_uids = _get_group_admin_uids(conn, gid)
        pending_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM group_join_requests WHERE group_id = ? AND status = 'pending'",
            (gid,),
        ).fetchone()["c"]
        if requester_id:
            ur = conn.execute("SELECT username FROM users WHERE user_id = ?", (requester_id.strip().upper(),)).fetchone()
            if ur and ur["username"]:
                req_name = ur["username"]
        conn.close()
    payload = {
        "event": "group_join_request_updated",
        "group_id": gid,
        "group_name": g_name,
        "pending_count": pending_cnt,
        "requester_id": requester_id,
        "requester_name": req_name,
    }
    for auid in admin_uids:
        await manager.send_to_user(auid, payload)
        if requester_id and auid != requester_id.strip().upper():
            _push_notify_user(
                auid,
                {
                    "title": f"🕒 Join Request — {g_name}",
                    "body": f"{req_name} ស្នើសុំចូលក្រុម {g_name} (Pending Approval)",
                    "tag": f"join_req_{gid}",
                    "target_type": "group",
                    "target_id": gid,
                    "is_call": False,
                },
            )


class RequestJoinGroupReq(BaseModel):
    user_id: str
    group_id: str = ""
    code: str = ""


def _purge_group_records(conn, gid: str):
    """Completely remove a group and all related members, invite links, join requests, prefs, and messages."""
    conn.execute("DELETE FROM group_members WHERE group_id = ?", (gid,))
    conn.execute("DELETE FROM group_join_requests WHERE group_id = ?", (gid,))
    conn.execute("DELETE FROM group_invite_links WHERE group_id = ?", (gid,))
    conn.execute("DELETE FROM chat_prefs WHERE target_type = 'group' AND target_id = ?", (gid,))
    conn.execute("DELETE FROM messages WHERE target_type = 'group' AND target_id = ?", (gid,))
    conn.execute("DELETE FROM groups WHERE group_id = ?", (gid,))


def _cleanup_empty_groups(conn):
    """Delete any groups that have 0 remaining members along with their invite links, requests, and messages."""
    empty_rows = conn.execute(
        "SELECT group_id FROM groups WHERE group_id NOT IN (SELECT DISTINCT group_id FROM group_members)"
    ).fetchall()
    for er in empty_rows:
        _purge_group_records(conn, er["group_id"])


def _resolve_group_id_from_input(conn, group_id: str = "", code: str = "") -> str:
    """Resolve an active (>=1 member) group_id from group_id or invite code (with GRP- fallback)."""
    c = (code or "").strip()
    cand_gid = ""
    if c:
        row = conn.execute("SELECT group_id FROM group_invite_links WHERE code = ?", (c,)).fetchone()
        if row:
            cand_gid = row["group_id"]
        elif c.upper().startswith("GRP-"):
            cand_gid = c.upper()
    elif (group_id or "").strip():
        cand_gid = (group_id or "").strip().upper()
    if not cand_gid:
        return ""
    g = conn.execute(
        "SELECT g.group_id FROM groups g WHERE g.group_id = ? AND EXISTS (SELECT 1 FROM group_members gm WHERE gm.group_id = g.group_id)",
        (cand_gid,),
    ).fetchone()
    return g["group_id"] if g else ""


async def _perform_group_join(gid: str, uid: str, via_code: str = "") -> dict:
    """Shared join helper enforcing approve_new_members and sending welcome message on direct join."""
    newly_joined = False
    pending_approval = False
    already_member = False
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute(
            "SELECT name, created_by, COALESCE(approve_new_members,0) AS approve_new_members FROM groups WHERE group_id = ?",
            (gid,),
        ).fetchone()
        if not grp:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found.")
        already = conn.execute(
            "SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        owner_id = (grp["created_by"] or "").strip().upper()
        needs_approval = bool(grp["approve_new_members"]) and uid not in ("ADMIN", owner_id)
        if already:
            already_member = True
        elif needs_approval:
            pending_approval = True
            now = _now_str()
            conn.execute(
                """
                INSERT INTO group_join_requests (group_id, user_id, invited_by, via_code, status, created_at, reviewed_by, reviewed_at)
                VALUES (?, ?, '', ?, 'pending', ?, '', '')
                ON CONFLICT(group_id, user_id) DO UPDATE SET
                    via_code = excluded.via_code,
                    status = 'pending',
                    created_at = excluded.created_at,
                    reviewed_by = '',
                    reviewed_at = ''
                """,
                (gid, uid, via_code, now),
            )
            conn.commit()
        else:
            newly_joined = True
            conn.execute("INSERT OR IGNORE INTO group_members (group_id, user_id) VALUES (?, ?)", (gid, uid))
            conn.execute("DELETE FROM group_join_requests WHERE group_id = ? AND user_id = ?", (gid, uid))
            conn.commit()
        conn.close()
    if pending_approval:
        await _notify_group_admins_join_request(gid, uid)
        return {
            "ok": True,
            "pending": True,
            "already_member": False,
            "group_id": gid,
            "name": grp["name"],
            "detail": "Join request sent. Waiting for admin approval.",
        }
    if not already_member:
        await manager.broadcast_all({"event": "contacts_updated"})
    if newly_joined:
        await _send_group_welcome_messages(gid, [uid])
    return {"ok": True, "pending": False, "already_member": already_member, "group_id": gid, "name": grp["name"]}


@app.get("/api/groups/preview")
async def preview_group_api(group_id: str = "", code: str = "", user_id: str = ""):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        gid = _resolve_group_id_from_input(conn, group_id, code)
        if not gid:
            conn.close()
            raise HTTPException(status_code=404, detail="Group or invite link not found.")
        grp = conn.execute(
            """
            SELECT group_id, name, created_by, COALESCE(avatar_url,'') AS avatar_url,
                   COALESCE(cover_url,'') AS cover_url, COALESCE(description,'') AS description,
                   COALESCE(group_type,'Private') AS group_type,
                   COALESCE(history_visible,0) AS history_visible,
                   COALESCE(approve_new_members,0) AS approve_new_members
            FROM groups WHERE group_id = ?
            """,
            (gid,),
        ).fetchone()
        cnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)).fetchone()["c"]
        is_mem = bool(uid and conn.execute("SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?", (gid, uid)).fetchone())
        is_pend = False if is_mem else bool(
            uid and conn.execute("SELECT 1 FROM group_join_requests WHERE group_id = ? AND user_id = ? AND status = 'pending'", (gid, uid)).fetchone()
        )
        conn.close()
    can_view_history = bool(is_mem or grp["history_visible"] or str(grp["group_type"]).lower() == "public" or bool(code.strip()))
    return {
        "ok": True,
        "group": {
            "group_id": grp["group_id"],
            "name": grp["name"],
            "avatar_url": grp["avatar_url"],
            "cover_url": grp["cover_url"],
            "description": grp["description"],
            "group_type": grp["group_type"],
            "history_visible": bool(grp["history_visible"]),
            "approve_new_members": bool(grp["approve_new_members"]),
            "member_count": cnt,
            "is_member": is_mem,
            "pending_request": is_pend,
            "can_view_history": can_view_history,
            "via_code": (code or "").strip(),
        },
    }


@app.post("/api/groups/request_join")
async def request_join_group(req: RequestJoinGroupReq):
    uid = req.user_id.strip().upper()
    if not uid:
        raise HTTPException(status_code=400, detail="Missing user_id")
    with _db_lock:
        conn = _get_conn()
        gid = _resolve_group_id_from_input(conn, req.group_id, req.code)
        conn.close()
    if not gid:
        raise HTTPException(status_code=404, detail="Group or invite link is invalid or expired.")
    return await _perform_group_join(gid, uid, via_code=(req.code or "").strip())


@app.post("/api/groups/join_link")
async def join_group_by_link(req: JoinInviteReq):
    code = req.code.strip()
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        gid = _resolve_group_id_from_input(conn, "", code)
        conn.close()
    if not gid:
        raise HTTPException(status_code=404, detail="Invite link is invalid or expired.")
    return await _perform_group_join(gid, uid, via_code=code)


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
            "SELECT group_id, name, created_by, created_at, COALESCE(avatar_url,'') AS avatar_url, COALESCE(cover_url,'') AS cover_url, COALESCE(description,'') AS description, COALESCE(group_type,'Private') AS group_type, COALESCE(history_visible,0) AS history_visible, COALESCE(reactions,'All') AS reactions, COALESCE(welcome_msg,'') AS welcome_msg, COALESCE(welcome_enabled,0) AS welcome_enabled, COALESCE(approve_new_members,0) AS approve_new_members, COALESCE(permissions_json,'') AS permissions_json FROM groups WHERE group_id = ?",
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
        inv_row = conn.execute(
            "SELECT code FROM group_invite_links WHERE group_id = ? ORDER BY is_primary DESC, created_at DESC LIMIT 1",
            (gid,),
        ).fetchone()
        if not inv_row:
            primary_code = secrets.token_urlsafe(10)
            conn.execute(
                "INSERT INTO group_invite_links (code, group_id, is_primary, created_by, created_at) VALUES (?, ?, 1, ?, ?)",
                (primary_code, gid, grp["created_by"] or "ADMIN", _now_str()),
            )
            conn.commit()
        else:
            primary_code = inv_row["code"]
        pending_join_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM group_join_requests WHERE group_id = ? AND status = 'pending'",
            (gid,),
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
            "cover_url": grp["cover_url"],
            "description": grp["description"],
            "invite_code": primary_code,
            "group_type": grp["group_type"],
            "history_visible": bool(grp["history_visible"]),
            "reactions": grp["reactions"],
            "welcome_msg": grp["welcome_msg"],
            "welcome_enabled": bool(grp["welcome_enabled"]),
            "approve_new_members": bool(grp["approve_new_members"]),
            "pending_join_count": pending_join_cnt if role_info["is_admin"] else 0,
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
        if req.cover_url is not None:
            conn.execute("UPDATE groups SET cover_url = ? WHERE group_id = ?", (req.cover_url.strip(), gid))
        if req.group_type is not None:
            conn.execute("UPDATE groups SET group_type = ? WHERE group_id = ?", (req.group_type.strip(), gid))
        if req.history_visible is not None:
            conn.execute("UPDATE groups SET history_visible = ? WHERE group_id = ?", (1 if req.history_visible else 0, gid))
        if req.reactions is not None:
            conn.execute("UPDATE groups SET reactions = ? WHERE group_id = ?", (req.reactions.strip(), gid))
        if req.welcome_msg is not None:
            conn.execute("UPDATE groups SET welcome_msg = ? WHERE group_id = ?", (req.welcome_msg.strip(), gid))
        if req.welcome_enabled is not None:
            conn.execute("UPDATE groups SET welcome_enabled = ? WHERE group_id = ?", (1 if req.welcome_enabled else 0, gid))
        elif req.welcome_msg is not None:
            conn.execute("UPDATE groups SET welcome_enabled = ? WHERE group_id = ?", (1 if req.welcome_msg.strip() else 0, gid))
        if req.approve_new_members is not None:
            conn.execute("UPDATE groups SET approve_new_members = ? WHERE group_id = ?", (1 if req.approve_new_members else 0, gid))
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
        _purge_group_records(conn, gid)
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "chat_deleted", "target_type": "group", "target_id": gid})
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
        _cleanup_empty_groups(conn)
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
            SELECT gm.user_id, COALESCE(u.username, gm.user_id) AS username, COALESCE(u.avatar_url, '') AS avatar_url, COALESCE(gm.role, 'member') AS gm_role, COALESCE(gm.restricted, 0) AS gm_restricted
            FROM group_members gm
            LEFT JOIN users u ON u.user_id = gm.user_id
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


def _format_group_welcome_text(template: str, member_name: str, member_id: str, group_name: str, member_count: int) -> str:
    """Substitute supported placeholders ({name}, {username}, {user_id}, {group}, {count}) in welcome templates."""
    repls = {
        "{name}": member_name or member_id,
        "{user}": member_name or member_id,
        "{username}": f"@{member_name or member_id}",
        "{user_id}": member_id,
        "{id}": member_id,
        "{group}": group_name or "Group",
        "{group_name}": group_name or "Group",
        "{count}": str(max(1, int(member_count or 1))),
        "{members}": str(max(1, int(member_count or 1))),
    }
    out = template or ""
    for k, v in repls.items():
        out = re.sub(re.escape(k), lambda _, val=v: val, out, flags=re.IGNORECASE)
    return out


async def _send_group_welcome_messages(gid: str, new_member_ids: list[str], force_test: bool = False, override_text: str = "") -> list[dict]:
    """Send configured welcome message into group chat using the Group profile (name & avatar)."""
    if not new_member_ids:
        return []
    sent_payloads = []
    recipient_ids = set()
    sender_id = gid
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute(
            "SELECT group_id, name, created_by, COALESCE(avatar_url,'') AS avatar_url, COALESCE(welcome_msg,'') AS welcome_msg, COALESCE(welcome_enabled,0) AS welcome_enabled FROM groups WHERE group_id = ?",
            (gid,),
        ).fetchone()
        if not grp:
            conn.close()
            return []
        raw_tpl = (override_text if force_test and override_text.strip() else grp["welcome_msg"] or "").strip()
        enabled = bool(grp["welcome_enabled"])
        if not force_test and (not enabled or not raw_tpl):
            conn.close()
            return []
        if not raw_tpl:
            conn.close()
            return []

        m_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (gid,)).fetchall()
        recipient_ids = {str(r["user_id"]).strip().upper() for r in m_rows if r["user_id"]}
        member_cnt = len(recipient_ids)

        sender_id = gid
        sender_name = grp["name"] or gid
        sender_avatar = grp["avatar_url"] or ""

        bot_ids = {str(br["bot_id"]).strip().upper() for br in conn.execute("SELECT bot_id FROM bots").fetchall()}
        cur = conn.cursor()
        for raw_uid in new_member_ids:
            nuid = (raw_uid or "").strip().upper()
            if not nuid:
                continue
            if not force_test and nuid in bot_ids:
                continue
            u_row = conn.execute("SELECT username FROM users WHERE user_id = ?", (nuid,)).fetchone()
            m_name = (u_row["username"] or nuid) if u_row else nuid
            content = _format_group_welcome_text(raw_tpl, m_name, nuid, grp["name"] or gid, member_cnt)
            now = _now_str()
            seen_init = json.dumps([])
            cur.execute(
                """
                INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at, seen_by)
                VALUES (?, 'group', ?, 'text', ?, '', '', ?, ?)
                """,
                (sender_id, gid, content, now, seen_init),
            )
            msg_id = cur.lastrowid
            sent_payloads.append({
                "id": msg_id,
                "sender_id": sender_id,
                "sender_name": sender_name,
                "sender_avatar": sender_avatar,
                "target_type": "group",
                "target_id": gid,
                "msg_type": "text",
                "content": content,
                "file_url": "",
                "file_name": "",
                "album_id": "",
                "reactions": [],
                "seen_by": [],
                "created_at": now,
                "time_short": _time_short(now),
            })
        conn.commit()
        conn.close()

    for msg_obj in sent_payloads:
        for r_uid in recipient_ids:
            await manager.send_to_user(r_uid, {"event": "new_message", "message": msg_obj})
        for r_uid in recipient_ids:
            if not _is_chat_muted_db(r_uid, "group", gid):
                _push_notify_user(
                    r_uid,
                    {
                        "title": f"👋 {msg_obj['sender_name']}",
                        "body": (msg_obj["content"] or "Welcome!")[:140],
                        "tag": f"chat_group_{gid}",
                        "sender_id": sender_id,
                        "target_type": "group",
                        "target_id": gid,
                        "is_call": False,
                    },
                )
    return sent_payloads


class TestGroupWelcomeReq(BaseModel):
    group_id: str
    user_id: str
    welcome_msg: Optional[str] = None


@app.post("/api/groups/test_welcome")
async def test_group_welcome(req: TestGroupWelcomeReq):
    gid = req.group_id.strip().upper()
    uid = req.user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        role_info = _get_group_role_and_perms(conn, gid, uid)
        conn.close()
    if not role_info:
        raise HTTPException(status_code=404, detail="Group not found")
    if not role_info["is_admin"]:
        raise HTTPException(status_code=403, detail="Only Group Admins or Owner can test welcome messages.")
    sent = await _send_group_welcome_messages(gid, [uid], force_test=True, override_text=(req.welcome_msg or "").strip())
    if not sent:
        raise HTTPException(status_code=400, detail="Please enter a welcome message first.")
    return {"ok": True, "sent": len(sent), "message": sent[0]}


class HandleJoinRequestReq(BaseModel):
    group_id: str
    user_id: str
    target_user_id: str = ""
    action: str  # "approve", "decline", "approve_all", "decline_all"


@app.get("/api/groups/{group_id}/join_requests")
async def get_group_join_requests(group_id: str, user_id: str = ""):
    gid = group_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        role_info = _get_group_role_and_perms(conn, gid, user_id)
        if not role_info:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if not role_info["is_admin"]:
            conn.close()
            raise HTTPException(status_code=403, detail="Only Group Admins or Owner can view join requests.")
        rows = conn.execute(
            """
            SELECT r.user_id, r.invited_by, r.via_code, r.created_at,
                   COALESCE(u.username, r.user_id) AS username,
                   COALESCE(u.avatar_url, '') AS avatar_url,
                   COALESCE(u.bio, '') AS bio
            FROM group_join_requests r
            LEFT JOIN users u ON u.user_id = r.user_id
            WHERE r.group_id = ? AND r.status = 'pending'
            ORDER BY r.created_at DESC
            """,
            (gid,),
        ).fetchall()
        conn.close()
    return {
        "ok": True,
        "requests": [
            {
                "user_id": r["user_id"],
                "username": r["username"] or r["user_id"],
                "avatar_url": r["avatar_url"] or "",
                "bio": r["bio"] or "",
                "invited_by": r["invited_by"] or "",
                "via_code": r["via_code"] or "",
                "created_at": r["created_at"],
            }
            for r in rows
        ],
    }


@app.post("/api/groups/join_requests/handle")
async def handle_group_join_request(req: HandleJoinRequestReq):
    gid = req.group_id.strip().upper()
    actor = req.user_id.strip().upper()
    tuid = req.target_user_id.strip().upper()
    act = (req.action or "").strip().lower()
    if act not in ("approve", "decline", "approve_all", "decline_all"):
        raise HTTPException(status_code=400, detail="Invalid action")
    newly_added = []
    approved_uids = []
    declined_uids = []
    group_name = gid
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        role_info = _get_group_role_and_perms(conn, gid, actor)
        if not role_info:
            conn.close()
            raise HTTPException(status_code=404, detail="Group not found")
        if not role_info["is_admin"]:
            conn.close()
            raise HTTPException(status_code=403, detail="Only Group Admins or Owner can approve/decline join requests.")
        grp = conn.execute("SELECT name FROM groups WHERE group_id = ?", (gid,)).fetchone()
        if grp:
            group_name = grp["name"] or gid

        if act in ("approve_all", "decline_all"):
            pending_rows = conn.execute(
                "SELECT user_id FROM group_join_requests WHERE group_id = ? AND status = 'pending'",
                (gid,),
            ).fetchall()
            targets = [str(r["user_id"]).strip().upper() for r in pending_rows if r["user_id"]]
        else:
            if not tuid:
                conn.close()
                raise HTTPException(status_code=400, detail="Missing target_user_id")
            targets = [tuid]

        is_approve = act in ("approve", "approve_all")
        for uid_t in targets:
            if is_approve:
                already = conn.execute(
                    "SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?",
                    (gid, uid_t),
                ).fetchone()
                conn.execute("INSERT OR IGNORE INTO group_members (group_id, user_id) VALUES (?, ?)", (gid, uid_t))
                conn.execute(
                    "UPDATE group_join_requests SET status = 'approved', reviewed_by = ?, reviewed_at = ? WHERE group_id = ? AND user_id = ?",
                    (actor, now, gid, uid_t),
                )
                approved_uids.append(uid_t)
                if not already:
                    newly_added.append(uid_t)
            else:
                conn.execute(
                    "UPDATE group_join_requests SET status = 'declined', reviewed_by = ?, reviewed_at = ? WHERE group_id = ? AND user_id = ?",
                    (actor, now, gid, uid_t),
                )
                declined_uids.append(uid_t)
        cnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)).fetchone()["c"]
        pending_left = conn.execute(
            "SELECT COUNT(*) AS c FROM group_join_requests WHERE group_id = ? AND status = 'pending'",
            (gid,),
        ).fetchone()["c"]
        conn.commit()
        conn.close()

    if approved_uids:
        await manager.broadcast_all({"event": "contacts_updated"})
        for au in approved_uids:
            await manager.send_to_user(au, {"event": "group_join_approved", "group_id": gid, "group_name": group_name})
            _push_notify_user(
                au,
                {
                    "title": f"✅ {group_name}",
                    "body": f"Admin បានអនុម័តឱ្យអ្នកចូលក្រុម {group_name} រួចហើយ!",
                    "tag": f"join_ok_{gid}",
                    "target_type": "group",
                    "target_id": gid,
                    "is_call": False,
                },
            )
    for du in declined_uids:
        await manager.send_to_user(du, {"event": "group_join_declined", "group_id": gid, "group_name": group_name})

    await _notify_group_admins_join_request(gid)
    if newly_added:
        await _send_group_welcome_messages(gid, newly_added)
    return {
        "ok": True,
        "approved": approved_uids,
        "declined": declined_uids,
        "member_count": cnt,
        "pending_count": pending_left,
    }


@app.post("/api/groups/add_member")
async def add_group_members(req: AddGroupMembersReq):
    gid = req.group_id.strip().upper()
    actor = (req.user_id or "").strip().upper()
    newly_added = []
    pending_requests = []
    with _db_lock:
        conn = _get_conn()
        grp = conn.execute(
            "SELECT group_id, name, created_by, COALESCE(approve_new_members,0) AS approve_new_members FROM groups WHERE group_id = ?",
            (gid,),
        ).fetchone()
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
        prev_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (gid,)).fetchall()
        prev_members = {str(r["user_id"]).strip().upper() for r in prev_rows if r["user_id"]}
        clean_members = {m.strip().upper() for m in req.members if m and m.strip()}
        if grp["created_by"]:
            clean_members.add(grp["created_by"].strip().upper())
        if req.sync and is_admin:
            conn.execute("DELETE FROM group_members WHERE group_id = ?", (gid,))
        require_approval = bool(grp["approve_new_members"]) and (not is_admin)
        now = _now_str()
        for uid in clean_members:
            if require_approval and uid not in prev_members and uid != actor:
                conn.execute(
                    """
                    INSERT INTO group_join_requests (group_id, user_id, invited_by, via_code, status, created_at, reviewed_by, reviewed_at)
                    VALUES (?, ?, ?, '', 'pending', ?, '', '')
                    ON CONFLICT(group_id, user_id) DO UPDATE SET
                        invited_by = excluded.invited_by,
                        status = 'pending',
                        created_at = excluded.created_at,
                        reviewed_by = '',
                        reviewed_at = ''
                    """,
                    (gid, uid, actor, now),
                )
                pending_requests.append(uid)
            else:
                conn.execute("INSERT OR IGNORE INTO group_members (group_id, user_id) VALUES (?, ?)", (gid, uid))
                conn.execute("DELETE FROM group_join_requests WHERE group_id = ? AND user_id = ?", (gid, uid))
                if uid not in prev_members and uid != actor:
                    newly_added.append(uid)
        cnt = conn.execute("SELECT COUNT(*) AS c FROM group_members WHERE group_id = ?", (gid,)).fetchone()["c"]
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "contacts_updated"})
    for pr_uid in pending_requests:
        await _notify_group_admins_join_request(gid, pr_uid)
    if newly_added:
        await _send_group_welcome_messages(gid, newly_added)
    return {"ok": True, "member_count": cnt, "newly_added": newly_added, "pending_requests": pending_requests}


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


def _build_contact_last_preview(conn, last_msg, target_type: str, uid: str, peer_id: str, default_text: str = ""):
    if not last_msg:
        return {
            "last_msg": default_text,
            "last_msg_type": "text",
            "last_sender_id": "",
            "last_sender_name": "",
            "last_time": "",
            "last_seen": False,
            "last_media_thumbs": [],
            "last_media_count": 0,
        }
    sort_ts = last_msg["created_at"]
    t_short = _time_short(sort_ts)
    last_sender_id = str(last_msg["sender_id"] or "").upper()
    if target_type == "group" and last_sender_id == str(peer_id or "").strip().upper():
        g_row = conn.execute("SELECT name FROM groups WHERE group_id = ?", (last_sender_id,)).fetchone()
        last_sender_name = (g_row["name"] or last_sender_id) if g_row else last_sender_id
    else:
        s_row = conn.execute("SELECT username FROM users WHERE user_id = ?", (last_sender_id,)).fetchone()
        last_sender_name = (s_row["username"] or last_sender_id) if s_row else last_sender_id
    readers = [u for u in _parse_seen_by(last_msg["seen_by"]) if u != last_sender_id]
    last_seen = len(readers) > 0
    mt = (last_msg["msg_type"] or "text").lower()
    alb_id = (last_msg["album_id"] if "album_id" in last_msg.keys() else "") or ""
    thumbs = []
    media_cnt = 0

    if mt in ("image", "video"):
        if alb_id:
            if target_type == "group":
                alb_rows = conn.execute(
                    "SELECT msg_type, file_url FROM messages WHERE target_type='group' AND target_id=? AND album_id=? ORDER BY id ASC",
                    (peer_id, alb_id),
                ).fetchall()
            else:
                alb_rows = conn.execute(
                    "SELECT msg_type, file_url FROM messages WHERE target_type='user' AND album_id=? AND ((sender_id=? AND target_id=?) OR (sender_id=? AND target_id=?)) ORDER BY id ASC",
                    (alb_id, uid, peer_id, peer_id, uid),
                ).fetchall()
            media_cnt = len(alb_rows)
            for ar in alb_rows[:2]:
                if ar["file_url"]:
                    thumbs.append({"kind": ar["msg_type"], "url": ar["file_url"]})
        if not thumbs and last_msg["file_url"]:
            thumbs.append({"kind": mt, "url": last_msg["file_url"]})
            media_cnt = 1

        if media_cnt >= 2:
            all_img = all(t["kind"] == "image" for t in thumbs)
            all_vid = all(t["kind"] == "video" for t in thumbs)
            lbl = f"{media_cnt} Photos" if all_img else (f"{media_cnt} Videos" if all_vid else f"{media_cnt} Media")
        else:
            furl_low = str(last_msg["file_url"] or "").lower()
            fname_low = str(last_msg["file_name"] or "").lower()
            is_stk = mt == "image" and (furl_low.startswith("/static/stickers/") or "sticker_" in fname_low or str(last_msg["content"] or "").strip() == "🎭 Sticker")
            lbl = "Sticker" if is_stk else ("Photo" if mt == "image" else "Video")
    elif mt == "voice":
        lbl = "Voice Message"
    elif mt == "file":
        lbl = last_msg["file_name"] or "File"
    elif mt == "location":
        lbl = "Location"
    elif mt == "call":
        lbl = last_msg["content"] or "Call"
    else:
        lbl = last_msg["content"] or ""

    preview = f"{last_sender_name}: {lbl}" if (target_type == "group" and last_sender_name and mt == "text") else lbl
    return {
        "last_msg": preview,
        "last_msg_type": mt,
        "last_sender_id": last_sender_id,
        "last_sender_name": last_sender_name,
        "last_time": t_short,
        "last_seen": last_seen,
        "sort_ts": sort_ts,
        "last_media_thumbs": thumbs,
        "last_media_count": media_cnt,
    }


@app.get("/api/contacts/{user_id}")
async def get_contacts(user_id: str):
    uid = user_id.strip().upper()
    contacts = []

    with _db_lock:
        conn = _get_conn()
        pref_rows = conn.execute(
            "SELECT target_type, target_id, pinned, pinned_at, muted, manual_unread, hidden, COALESCE(archived,0) AS archived, COALESCE(muted_until,'') AS muted_until, COALESCE(sound_disabled,0) AS sound_disabled, COALESCE(tone,'') AS tone, COALESCE(sharing_disabled,0) AS sharing_disabled FROM chat_prefs WHERE user_id = ?",
            (uid,),
        ).fetchall()
        prefs_map = {
            (r["target_type"], r["target_id"]): dict(r)
            for r in pref_rows
        }
        now_cmp = _now_str()
        my_blocked_set = {
            r["blocked_id"]
            for r in conn.execute("SELECT blocked_id FROM blocked_users WHERE user_id = ?", (uid,)).fetchall()
        }
        blocked_me_set = {
            r["user_id"]
            for r in conn.execute("SELECT user_id FROM blocked_users WHERE blocked_id = ?", (uid,)).fetchall()
        }

        # 1. Friends (if ADMIN, include all agents too)
        if uid == "ADMIN":
            friend_rows = conn.execute(
                """
                SELECT user_id, username, role, status, avatar_url,
                       COALESCE(cover_url,'') AS cover_url, COALESCE(bio,'') AS bio,
                       COALESCE(phone,'') AS phone, COALESCE(email,'') AS email,
                       COALESCE(privacy_phone,'friends') AS privacy_phone,
                       COALESCE(privacy_email,'friends') AS privacy_email,
                       COALESCE(privacy_last_seen,'everybody') AS privacy_last_seen
                FROM users WHERE user_id != 'ADMIN' ORDER BY created_at DESC
                """
            ).fetchall()
        else:
            friend_rows = conn.execute(
                """
                SELECT u.user_id, u.username, u.role, u.status, u.avatar_url,
                       COALESCE(u.cover_url,'') AS cover_url, COALESCE(u.bio,'') AS bio,
                       COALESCE(u.phone,'') AS phone, COALESCE(u.email,'') AS email,
                       COALESCE(u.privacy_phone,'friends') AS privacy_phone,
                       COALESCE(u.privacy_email,'friends') AS privacy_email,
                       COALESCE(u.privacy_last_seen,'everybody') AS privacy_last_seen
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
            hide_pat = f'%"{uid}"%'
            last_msg = conn.execute(
                """
                SELECT id, sender_id, content, msg_type, file_url, file_name, COALESCE(album_id,'') AS album_id, seen_by, created_at
                FROM messages
                WHERE target_type = 'user'
                  AND ((sender_id = ? AND target_id = ?) OR (sender_id = ? AND target_id = ?))
                  AND COALESCE(hidden_for, '[]') NOT LIKE ?
                ORDER BY id DESC LIMIT 1
                """,
                (uid, fid, fid, uid, hide_pat),
            ).fetchone()
            pinfo = _build_contact_last_preview(conn, last_msg, "user", uid, fid, "")
            preview = pinfo["last_msg"]
            t_short = pinfo["last_time"]
            sort_ts = pinfo.get("sort_ts", "")
            last_sender_id = pinfo["last_sender_id"]
            last_seen = pinfo["last_seen"]
            # Count unread messages from this friend to uid
            unread_rows = conn.execute(
                "SELECT seen_by FROM messages WHERE target_type = 'user' AND sender_id = ? AND target_id = ? AND COALESCE(hidden_for, '[]') NOT LIKE ?",
                (fid, uid, hide_pat),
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
                    "cover_url": fr["cover_url"] or "",
                    "bio": fr["bio"] or "",
                    "phone": (fr["phone"] or "") if _can_view_privacy(fr["privacy_phone"], True, uid, fid) else "",
                    "email": (fr["email"] or "") if _can_view_privacy(fr["privacy_email"], True, uid, fid) else "",
                    "online": True if fr["role"] == "bot" else (manager.is_online(fid) if _can_view_privacy(fr["privacy_last_seen"], True, uid, fid) else False),
                    "last_msg": preview,
                    "last_msg_type": pinfo["last_msg_type"],
                    "last_sender_name": pinfo["last_sender_name"],
                    "last_media_thumbs": pinfo["last_media_thumbs"],
                    "last_media_count": pinfo["last_media_count"],
                    "last_time": t_short,
                    "last_sender_id": last_sender_id,
                    "last_seen": last_seen,
                    "sort_ts": sort_ts,
                    "unread_count": unread_cnt,
                    "pinned": bool(pr.get("pinned")),
                    "pinned_at": pr.get("pinned_at") or "",
                    "muted": bool(pr.get("muted")) or (bool(pr.get("muted_until")) and str(pr.get("muted_until")) > now_cmp),
                    "muted_until": pr.get("muted_until") or "",
                    "sound_disabled": bool(pr.get("sound_disabled")),
                    "tone": pr.get("tone") or "",
                    "archived": bool(pr.get("archived")),
                    "sharing_disabled": bool(pr.get("sharing_disabled")),
                    "manual_unread": manual_unread,
                    "blocked": fid in my_blocked_set,
                    "blocked_by_peer": fid in blocked_me_set,
                }
            )

        # 2. Groups the user is in
        group_rows = conn.execute(
            """
            SELECT g.group_id, g.name, g.created_by, g.created_at,
                   COALESCE(g.avatar_url, '') AS avatar_url,
                   COALESCE(g.cover_url, '') AS cover_url,
                   COALESCE(g.description, '') AS description,
                   COALESCE(g.approve_new_members, 0) AS approve_new_members,
                   COALESCE(gm.role, 'member') AS my_gm_role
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
            member_rows = conn.execute(
                "SELECT user_id FROM group_members WHERE group_id = ?", (gid,)
            ).fetchall()
            member_ids = [mr["user_id"] for mr in member_rows]
            cnt = len(member_ids)
            online_total = sum(1 for mid in member_ids if manager.is_online(mid))
            online_others = sum(1 for mid in member_ids if mid != uid and manager.is_online(mid))
            hide_pat = f'%"{uid}"%'
            last_msg = conn.execute(
                """
                SELECT id, sender_id, content, msg_type, file_url, file_name, COALESCE(album_id,'') AS album_id, seen_by, created_at
                FROM messages
                WHERE target_type = 'group' AND target_id = ? AND COALESCE(hidden_for, '[]') NOT LIKE ?
                ORDER BY id DESC LIMIT 1
                """,
                (gid, hide_pat),
            ).fetchone()
            pinfo = _build_contact_last_preview(conn, last_msg, "group", uid, gid, f"{cnt} members")
            preview = pinfo["last_msg"]
            t_short = pinfo["last_time"]
            sort_ts = pinfo.get("sort_ts") or gr["created_at"]
            last_sender_id = pinfo["last_sender_id"]
            last_seen = pinfo["last_seen"]
            unread_rows = conn.execute(
                "SELECT seen_by FROM messages WHERE target_type = 'group' AND target_id = ? AND sender_id != ? AND COALESCE(hidden_for, '[]') NOT LIKE ?",
                (gid, uid, hide_pat),
            ).fetchall()
            unread_cnt = sum(1 for ur in unread_rows if uid not in _parse_seen_by(ur["seen_by"]))
            manual_unread = bool(pr.get("manual_unread"))
            if manual_unread and unread_cnt == 0:
                unread_cnt = 1
            is_grp_admin = (uid == "ADMIN") or (uid == str(gr["created_by"] or "").upper()) or (str(gr["my_gm_role"] or "").lower() == "admin")
            pending_join_cnt = 0
            if is_grp_admin:
                pending_join_cnt = conn.execute(
                    "SELECT COUNT(*) AS c FROM group_join_requests WHERE group_id = ? AND status = 'pending'",
                    (gid,),
                ).fetchone()["c"]

            contacts.append(
                {
                    "type": "group",
                    "id": gid,
                    "name": gr["name"],
                    "avatar_url": gr["avatar_url"] or "",
                    "cover_url": gr["cover_url"] or "",
                    "description": gr["description"] or "",
                    "approve_new_members": bool(gr["approve_new_members"]),
                    "my_is_admin": is_grp_admin,
                    "pending_join_count": pending_join_cnt,
                    "member_count": cnt,
                    "online": online_others > 0,
                    "online_count": online_total,
                    "last_msg": preview,
                    "last_msg_type": pinfo["last_msg_type"],
                    "last_sender_name": pinfo["last_sender_name"],
                    "last_media_thumbs": pinfo["last_media_thumbs"],
                    "last_media_count": pinfo["last_media_count"],
                    "last_time": t_short,
                    "last_sender_id": last_sender_id,
                    "last_seen": last_seen,
                    "sort_ts": sort_ts,
                    "unread_count": unread_cnt,
                    "pinned": bool(pr.get("pinned")),
                    "pinned_at": pr.get("pinned_at") or "",
                    "muted": bool(pr.get("muted")) or (bool(pr.get("muted_until")) and str(pr.get("muted_until")) > now_cmp),
                    "muted_until": pr.get("muted_until") or "",
                    "sound_disabled": bool(pr.get("sound_disabled")),
                    "tone": pr.get("tone") or "",
                    "archived": bool(pr.get("archived")),
                    "sharing_disabled": bool(pr.get("sharing_disabled")),
                    "manual_unread": manual_unread,
                    "blocked": False,
                    "blocked_by_peer": False,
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


@app.get("/api/blocks/{user_id}")
async def list_blocked_users(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT blocked_id, created_at FROM blocked_users WHERE user_id = ? ORDER BY created_at DESC",
            (uid,),
        ).fetchall()
        conn.close()
    return {"ok": True, "blocked_ids": [r["blocked_id"] for r in rows]}


@app.post("/api/blocks/toggle")
async def toggle_block_user(req: ToggleBlockReq):
    uid = req.user_id.strip().upper()
    tid = req.target_id.strip().upper()
    if not uid or not tid or uid == tid:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        exists = conn.execute(
            "SELECT 1 FROM blocked_users WHERE user_id = ? AND blocked_id = ?",
            (uid, tid),
        ).fetchone()
        new_blocked = (not bool(exists)) if req.blocked is None else bool(req.blocked)
        if new_blocked:
            conn.execute(
                "INSERT OR REPLACE INTO blocked_users (user_id, blocked_id, created_at) VALUES (?, ?, ?)",
                (uid, tid, now),
            )
        else:
            conn.execute(
                "DELETE FROM blocked_users WHERE user_id = ? AND blocked_id = ?",
                (uid, tid),
            )
        conn.commit()
        conn.close()
    await manager.send_to_user(uid, {"event": "contacts_updated"})
    await manager.send_to_user(tid, {"event": "contacts_updated"})
    return {"ok": True, "user_id": uid, "target_id": tid, "blocked": new_blocked}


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
            "SELECT pinned, pinned_at, muted, manual_unread, hidden, COALESCE(archived,0) AS archived, COALESCE(muted_until,'') AS muted_until, COALESCE(sound_disabled,0) AS sound_disabled, COALESCE(tone,'') AS tone, COALESCE(sharing_disabled,0) AS sharing_disabled FROM chat_prefs WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (uid, t_type, tid),
        ).fetchone()
        pinned = int(row["pinned"]) if row else 0
        pinned_at = (row["pinned_at"] or "") if row else ""
        muted = int(row["muted"]) if row else 0
        manual_unread = int(row["manual_unread"]) if row else 0
        hidden = int(row["hidden"]) if row else 0
        archived = int(row["archived"]) if row else 0
        muted_until = (row["muted_until"] or "") if row else ""
        sound_disabled = int(row["sound_disabled"]) if row else 0
        tone = (row["tone"] or "") if row else ""
        sharing_disabled = int(row["sharing_disabled"]) if row else 0

        if req.pinned is not None:
            pinned = 1 if req.pinned else 0
            pinned_at = now if pinned else ""
        if req.muted is not None:
            muted = 1 if req.muted else 0
            if not req.muted:
                muted_until = ""
        if req.manual_unread is not None:
            manual_unread = 1 if req.manual_unread else 0
        if req.archived is not None:
            archived = 1 if req.archived else 0
        if req.muted_until is not None:
            muted_until = req.muted_until.strip()
        if req.sound_disabled is not None:
            sound_disabled = 1 if req.sound_disabled else 0
        if req.tone is not None:
            tone = req.tone.strip()
        if req.sharing_disabled is not None:
            sharing_disabled = 1 if req.sharing_disabled else 0

        conn.execute(
            """
            INSERT INTO chat_prefs (user_id, target_type, target_id, pinned, pinned_at, muted, manual_unread, hidden, archived, muted_until, sound_disabled, tone, sharing_disabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET
                pinned = excluded.pinned,
                pinned_at = excluded.pinned_at,
                muted = excluded.muted,
                manual_unread = excluded.manual_unread,
                hidden = excluded.hidden,
                archived = excluded.archived,
                muted_until = excluded.muted_until,
                sound_disabled = excluded.sound_disabled,
                tone = excluded.tone,
                sharing_disabled = excluded.sharing_disabled
            """,
            (uid, t_type, tid, pinned, pinned_at, muted, manual_unread, hidden, archived, muted_until, sound_disabled, tone, sharing_disabled),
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
        "muted": bool(muted) or (bool(muted_until) and muted_until > now),
        "muted_until": muted_until,
        "sound_disabled": bool(sound_disabled),
        "tone": tone,
        "archived": bool(archived),
        "sharing_disabled": bool(sharing_disabled),
        "manual_unread": bool(manual_unread),
    }


class ChatBgSaveReq(BaseModel):
    user_id: str
    target_type: str = "default"
    target_id: str = ""
    bg: Optional[dict] = None
    share_both: bool = False


def _parse_bg_dict(raw: str):
    if not raw:
        return None
    try:
        d = json.loads(raw)
        if isinstance(d, dict) and d:
            return d
    except Exception:
        pass
    return None


@app.get("/api/chat/backgrounds/{user_id}")
async def get_user_chat_backgrounds(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute("SELECT COALESCE(chat_bg_default, '') AS bg FROM users WHERE user_id = ?", (uid,)).fetchone()
        cp_rows = conn.execute(
            "SELECT target_type, target_id, COALESCE(bg_json, '') AS bg_json FROM chat_prefs WHERE user_id = ? AND COALESCE(bg_json, '') != ''",
            (uid,),
        ).fetchall()
        conn.close()
    chats_map = {}
    for r in cp_rows:
        parsed = _parse_bg_dict(r["bg_json"])
        if parsed:
            chats_map[f"{r['target_type']}:{r['target_id']}"] = parsed
    return {
        "ok": True,
        "default": _parse_bg_dict(u_row["bg"] if u_row else ""),
        "chats": chats_map,
    }


@app.post("/api/chat/backgrounds")
async def save_user_chat_background(req: ChatBgSaveReq):
    uid = req.user_id.strip().upper()
    t_type = (req.target_type or "default").strip().lower()
    t_id = (req.target_id or "").strip().upper()
    bg_obj = req.bg if isinstance(req.bg, dict) and req.bg else None
    bg_str = json.dumps(bg_obj, ensure_ascii=False) if bg_obj else ""
    extra_notify = []
    with _db_lock:
        conn = _get_conn()
        if t_type == "default" or not t_id:
            t_type = "default"
            t_id = ""
            conn.execute("UPDATE users SET chat_bg_default = ? WHERE user_id = ?", (bg_str, uid))
        else:
            upsert_sql = """
                INSERT INTO chat_prefs (user_id, target_type, target_id, bg_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET bg_json = excluded.bg_json
            """
            conn.execute(upsert_sql, (uid, t_type, t_id, bg_str))
            if req.share_both:
                if t_type == "user" and t_id != uid:
                    conn.execute(upsert_sql, (t_id, "user", uid, bg_str))
                    extra_notify.append((t_id, "user", uid))
                elif t_type == "group":
                    g_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)).fetchall()
                    for gr in g_rows:
                        m_uid = str(gr["user_id"] or "").strip().upper()
                        if m_uid and m_uid != uid:
                            conn.execute(upsert_sql, (m_uid, "group", t_id, bg_str))
                            extra_notify.append((m_uid, "group", t_id))
        conn.commit()
        conn.close()
    await manager.send_to_user(uid, {
        "event": "chat_bg_updated",
        "target_type": t_type,
        "target_id": t_id,
        "bg": bg_obj,
    })
    for n_uid, n_type, n_id in extra_notify:
        await manager.send_to_user(n_uid, {
            "event": "chat_bg_updated",
            "target_type": n_type,
            "target_id": n_id,
            "bg": bg_obj,
        })
    return {"ok": True, "target_type": t_type, "target_id": t_id, "bg": bg_obj, "shared_count": len(extra_notify)}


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
                _purge_group_records(conn, tid)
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


def _file_size_for_url(file_url: str) -> int:
    if not file_url:
        return 0
    try:
        p = os.path.join(UPLOAD_DIR, os.path.basename(file_url))
        if os.path.isfile(p):
            return os.path.getsize(p)
    except Exception:
        pass
    return 0


_LINK_PREVIEW_CACHE: Dict[str, dict] = {}
_YT_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?[^#\s]*v=|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})",
    re.IGNORECASE,
)


def _fetch_link_preview_sync(raw_url: str) -> dict:
    url = (raw_url or "").strip()
    if not url:
        return {"ok": False}
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    if url in _LINK_PREVIEW_CACHE:
        return _LINK_PREVIEW_CACHE[url]

    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost",):
        return {"ok": False}
    try:
        ipaddress.ip_address(host)
        if _is_private_ip(host):
            return {"ok": False}
    except ValueError:
        pass

    res = {
        "ok": False,
        "url": url,
        "site_name": host.replace("www.", "").replace("m.", ""),
        "title": "",
        "description": "",
        "thumbnail": "",
        "is_youtube": False,
        "youtube_id": "",
    }

    yt_m = _YT_ID_RE.search(url)
    if yt_m:
        vid = yt_m.group(1)
        res["is_youtube"] = True
        res["youtube_id"] = vid
        res["site_name"] = "YouTube"
        res["thumbnail"] = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        res["ok"] = True
        try:
            oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(f'https://www.youtube.com/watch?v={vid}', safe='')}&format=json"
            req = urllib.request.Request(oembed_url, headers={"User-Agent": "Mozilla/5.0 ToolChat/1.0"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                od = json.loads(resp.read().decode("utf-8", errors="ignore"))
                res["title"] = (od.get("title") or "").strip()
                author = (od.get("author_name") or "").strip()
                if author:
                    res["description"] = author
                if od.get("thumbnail_url"):
                    res["thumbnail"] = od["thumbnail_url"]
        except Exception:
            pass
    else:
        try:
            ip_check = socket.gethostbyname(host)
            if _is_private_ip(ip_check):
                return {"ok": False}
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ToolChat/1.0"},
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype:
                    chunk = resp.read(65536).decode("utf-8", errors="ignore")
                    def _og(prop):
                        m1 = re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']+)["\']', chunk, re.I)
                        if not m1:
                            m1 = re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{prop}["\']', chunk, re.I)
                        return _html.unescape(m1.group(1).strip()) if m1 else ""
                    title = _og("og:title") or _og("twitter:title")
                    if not title:
                        mt = re.search(r"<title[^>]*>(.*?)</title>", chunk, re.I | re.S)
                        title = _html.unescape(re.sub(r"\s+", " ", mt.group(1)).strip()) if mt else ""
                    desc = _og("og:description") or _og("description") or _og("twitter:description")
                    img = _og("og:image") or _og("twitter:image")
                    site = _og("og:site_name") or res["site_name"]
                    if img and img.startswith("/"):
                        img = f"{parsed.scheme}://{parsed.netloc}{img}"
                    if title or desc or img:
                        res["ok"] = True
                        res["site_name"] = site[:60]
                        res["title"] = title[:160]
                        res["description"] = desc[:220]
                        res["thumbnail"] = img if img.startswith(("http://", "https://")) else ""
        except Exception:
            pass

    if len(_LINK_PREVIEW_CACHE) > 250:
        _LINK_PREVIEW_CACHE.clear()
    _LINK_PREVIEW_CACHE[url] = res
    return res


@app.get("/api/link_preview")
async def get_link_preview(url: str):
    return await asyncio.to_thread(_fetch_link_preview_sync, url)


@app.get("/api/messages")
async def get_messages(user_id: str, target_type: str, target_id: str, limit: int = 200):
    uid = user_id.strip().upper()
    tid = target_id.strip().upper()
    hide_pat = f'%"{uid}"%'
    with _db_lock:
        conn = _get_conn()
        if target_type == "group":
            rows = conn.execute(
                """
                SELECT m.*,
                       CASE WHEN m.sender_id = g.group_id THEN COALESCE(g.name, m.sender_id) ELSE COALESCE(u.username, m.sender_id) END AS sender_name,
                       CASE WHEN m.sender_id = g.group_id THEN COALESCE(g.avatar_url, '') ELSE COALESCE(u.avatar_url, '') END AS sender_avatar
                FROM messages m
                LEFT JOIN users u ON u.user_id = m.sender_id
                LEFT JOIN groups g ON g.group_id = m.target_id
                WHERE m.target_type = 'group' AND m.target_id = ?
                  AND COALESCE(m.hidden_for, '[]') NOT LIKE ?
                ORDER BY m.id ASC LIMIT ?
                """,
                (tid, hide_pat, limit),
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
                  AND COALESCE(m.hidden_for, '[]') NOT LIKE ?
                ORDER BY m.id ASC LIMIT ?
                """,
                (uid, tid, tid, uid, hide_pat, limit),
            ).fetchall()
        conn.close()

    msgs = []
    # Resolve reactor user profiles cleanly in batch for all messages
    all_reactor_ids = set()
    parsed_reacts = {}
    for r in rows:
        raw_rx = r["reactions"] if "reactions" in r.keys() else "{}"
        try:
            rx_map = json.loads(raw_rx or "{}")
            if not isinstance(rx_map, dict):
                rx_map = {}
        except Exception:
            rx_map = {}
        parsed_reacts[r["id"]] = rx_map
        for uids in rx_map.values():
            if isinstance(uids, list):
                for x in uids:
                    all_reactor_ids.add(str(x).strip().upper())

    user_meta = {}
    if all_reactor_ids:
        with _db_lock:
            conn = _get_conn()
            ph = ",".join("?" for _ in all_reactor_ids)
            u_rows = conn.execute(
                f"SELECT user_id, username, COALESCE(avatar_url, '') AS avatar_url FROM users WHERE user_id IN ({ph})",
                tuple(all_reactor_ids),
            ).fetchall()
            for ur in u_rows:
                user_meta[ur["user_id"]] = {"user_id": ur["user_id"], "username": ur["username"] or ur["user_id"], "avatar_url": ur["avatar_url"] or ""}
            conn.close()

    for r in rows:
        rx_list = []
        for em, uids in (parsed_reacts.get(r["id"]) or {}).items():
            if not isinstance(uids, list) or not uids:
                continue
            users_arr = [
                user_meta.get(str(u).strip().upper(), {"user_id": str(u).strip().upper(), "username": str(u).strip().upper(), "avatar_url": ""})
                for u in uids
            ]
            rx_list.append({"emoji": em, "users": users_arr})
        msgs.append(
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
                "file_size": _file_size_for_url(r["file_url"]),
                "album_id": r["album_id"] if "album_id" in r.keys() else "",
                "transcript": r["transcript"] if "transcript" in r.keys() else "",
                "edited": bool(r["edited"]) if "edited" in r.keys() else False,
                "is_pinned": bool(r["is_pinned"]) if "is_pinned" in r.keys() else False,
                "reactions": rx_list,
                "live_until": r["live_until"] if "live_until" in r.keys() else "",
                "reply_markup": _parse_reply_markup_safe(r["reply_markup"] if "reply_markup" in r.keys() else ""),
                "seen_by": _parse_seen_by(r["seen_by"]),
                "created_at": r["created_at"],
                "time_short": _time_short(r["created_at"]),
            }
        )
    return {"ok": True, "messages": msgs}


def _transcribe_wav_sync(wav_source, lang: str = "km-KH", fallback_en: bool = False) -> dict:
    try:
        import speech_recognition as sr
    except Exception as e:
        return {"ok": False, "text": "", "error": f"STT unavailable: {e}"}

    allowed_langs = ("km-KH", "en-US", "zh-CN", "th-TH", "vi-VN")
    eff_lang = (lang or "km-KH").strip()
    if eff_lang not in allowed_langs:
        eff_lang = "km-KH"

    r = sr.Recognizer()
    try:
        src_obj = io.BytesIO(wav_source) if isinstance(wav_source, (bytes, bytearray)) else wav_source
        with sr.AudioFile(src_obj) as source:
            audio = r.record(source)
    except Exception as e:
        return {"ok": False, "text": "", "error": f"Audio format error: {e}"}

    try:
        txt = (r.recognize_google(audio, language=eff_lang) or "").strip()
        return {"ok": True, "text": txt, "error": "" if txt else "no_speech"}
    except sr.UnknownValueError:
        if fallback_en and eff_lang != "en-US":
            try:
                txt_en = (r.recognize_google(audio, language="en-US") or "").strip()
                if txt_en:
                    return {"ok": True, "text": txt_en, "error": ""}
            except Exception:
                pass
        return {"ok": True, "text": "", "error": "no_speech"}
    except Exception as e:
        return {"ok": False, "text": "", "error": str(e)}


@app.post("/api/stt")
async def transcribe_uploaded_chunk(file: UploadFile = File(...), lang: str = Form("km-KH")):
    raw = await file.read()
    if not raw or len(raw) > 12 * 1024 * 1024:
        return {"ok": False, "text": "", "error": "invalid_audio_size"}
    return await asyncio.to_thread(_transcribe_wav_sync, raw, lang, False)


async def _bg_transcribe_voice_message(msg_id: int, file_url: str, recipients: set):
    p = os.path.join(UPLOAD_DIR, os.path.basename(file_url)) if file_url else ""
    if not p or not os.path.isfile(p):
        return
    res = await asyncio.to_thread(_transcribe_wav_sync, p, "km-KH", True)
    txt = (res.get("text") or "").strip()
    if not txt:
        return
    with _db_lock:
        conn = _get_conn()
        conn.execute("UPDATE messages SET transcript = ? WHERE id = ? AND COALESCE(transcript,'') = ''", (txt, msg_id))
        conn.commit()
        conn.close()
    for r_uid in recipients:
        await manager.send_to_user(r_uid, {"event": "voice_transcript", "msg_id": msg_id, "transcript": txt})


@app.post("/api/messages/{msg_id}/transcribe")
async def transcribe_voice_message(msg_id: int, req: VoiceTranscribeReq = None):
    eff_lang = (req.lang if req else "km-KH") or "km-KH"
    force = bool(req.force) if req else False
    with _db_lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT id, msg_type, file_url, COALESCE(transcript,'') AS transcript FROM messages WHERE id = ?",
            (msg_id,),
        ).fetchone()
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Message not found")
    if not force and row["transcript"].strip():
        return {"ok": True, "transcript": row["transcript"].strip(), "cached": True}
    f_url = row["file_url"] or ""
    p = os.path.join(UPLOAD_DIR, os.path.basename(f_url)) if f_url else ""
    if not p or not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Audio file not found")
    res = await asyncio.to_thread(_transcribe_wav_sync, p, eff_lang, True)
    txt = (res.get("text") or "").strip()
    if txt:
        with _db_lock:
            conn = _get_conn()
            conn.execute("UPDATE messages SET transcript = ? WHERE id = ?", (txt, msg_id))
            conn.commit()
            conn.close()
        return {"ok": True, "transcript": txt, "cached": False}
    return {"ok": bool(res.get("ok")), "transcript": "", "error": res.get("error", "no_speech")}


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


def _parse_hidden_for(raw: str) -> list:
    if not raw:
        return []
    try:
        arr = json.loads(raw)
        if isinstance(arr, list):
            return [str(x).strip().upper() for x in arr if str(x).strip()]
    except Exception:
        pass
    return []


def _can_delete_msg_for_all(conn, row, req_uid: str) -> bool:
    if req_uid == "ADMIN" or (row["sender_id"] or "").upper() == req_uid:
        return True
    if row["target_type"] == "user":
        return req_uid in ((row["sender_id"] or "").upper(), (row["target_id"] or "").upper())
    if row["target_type"] == "group":
        role_info = _get_group_role_and_perms(conn, row["target_id"], req_uid)
        return bool(role_info and role_info.get("is_admin"))
    return False


def _can_hide_msg_for_self(conn, row, req_uid: str) -> bool:
    if _can_delete_msg_for_all(conn, row, req_uid):
        return True
    if row["target_type"] == "group":
        gm = conn.execute(
            "SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?",
            (row["target_id"], req_uid),
        ).fetchone()
        return bool(gm)
    return False


@app.delete("/api/messages/{msg_id}")
async def delete_message(msg_id: int, requester_id: str = "ADMIN", delete_for_all: bool = True):
    req_uid = requester_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Message not found")
        t_type = row["target_type"]
        t_id = row["target_id"]
        sender_id = row["sender_id"]
        if delete_for_all:
            if not _can_delete_msg_for_all(conn, row, req_uid):
                conn.close()
                raise HTTPException(
                    status_code=403,
                    detail="អ្នកអាចលុបបានតែសាររបស់អ្នក ឬក្នុងឆាត ១ទល់នឹង១ ប៉ុណ្ណោះ!",
                )
            conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
            if t_type == "group":
                m_rows = conn.execute(
                    "SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)
                ).fetchall()
                recipients = {r["user_id"] for r in m_rows} | {sender_id, req_uid}
            else:
                recipients = {sender_id, t_id, req_uid}
        else:
            if not _can_hide_msg_for_self(conn, row, req_uid):
                conn.close()
                raise HTTPException(status_code=403, detail="Not permitted to hide this message")
            hlist = _parse_hidden_for(row["hidden_for"] if "hidden_for" in row.keys() else "[]")
            if req_uid not in hlist:
                hlist.append(req_uid)
            conn.execute("UPDATE messages SET hidden_for = ? WHERE id = ?", (json.dumps(hlist), msg_id))
            recipients = {req_uid}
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
    return {"ok": True, "msg_id": msg_id, "delete_for_all": delete_for_all}


@app.post("/api/messages/{msg_id}/edit")
async def edit_message_api(msg_id: int, req: MessageEditReq):
    req_uid = req.requester_id.strip().upper()
    new_content = (req.content or "").strip()
    if not new_content:
        raise HTTPException(status_code=400, detail="Message text cannot be empty")
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Message not found")
        if req_uid != "ADMIN" and row["sender_id"].upper() != req_uid:
            conn.close()
            raise HTTPException(status_code=403, detail="You can only edit your own messages")
        t_type = row["target_type"]
        t_id = row["target_id"]
        sender_id = row["sender_id"]
        conn.execute("UPDATE messages SET content = ?, edited = 1 WHERE id = ?", (new_content, msg_id))
        if t_type == "group":
            m_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)).fetchall()
            recipients = {r["user_id"] for r in m_rows} | {sender_id, req_uid}
        else:
            recipients = {sender_id, t_id, req_uid}
        conn.commit()
        conn.close()

    ev = {
        "event": "message_edited",
        "msg_id": msg_id,
        "content": new_content,
        "edited": True,
        "target_type": t_type,
        "target_id": t_id,
    }
    for r_uid in recipients:
        await manager.send_to_user(r_uid, ev)
    return {"ok": True, "msg_id": msg_id, "content": new_content}


class MessageReactReq(BaseModel):
    user_id: str
    emoji: str


@app.post("/api/messages/{msg_id}/react")
async def react_message_api(msg_id: int, req: MessageReactReq):
    uid = req.user_id.strip().upper()
    emoji = (req.emoji or "").strip()[:16]
    if not uid or not emoji:
        raise HTTPException(status_code=400, detail="Missing user_id or emoji")

    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Message not found")
        t_type = row["target_type"]
        t_id = row["target_id"]
        sender_id = row["sender_id"]
        raw_rx = row["reactions"] if "reactions" in row.keys() else "{}"
        try:
            rx_map = json.loads(raw_rx or "{}")
            if not isinstance(rx_map, dict):
                rx_map = {}
        except Exception:
            rx_map = {}

        cur_list = [str(u).strip().upper() for u in (rx_map.get(emoji) or []) if str(u).strip()]
        if uid in cur_list:
            cur_list = [u for u in cur_list if u != uid]
        else:
            cur_list.append(uid)
        if cur_list:
            rx_map[emoji] = cur_list
        else:
            rx_map.pop(emoji, None)

        conn.execute("UPDATE messages SET reactions = ? WHERE id = ?", (json.dumps(rx_map, ensure_ascii=False), msg_id))
        if t_type == "group":
            m_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)).fetchall()
            recipients = {r["user_id"] for r in m_rows} | {sender_id, uid}
        else:
            recipients = {sender_id, t_id, uid}

        all_u = set()
        for uids in rx_map.values():
            for x in uids:
                all_u.add(x)
        user_meta = {}
        if all_u:
            ph = ",".join("?" for _ in all_u)
            for ur in conn.execute(
                f"SELECT user_id, username, COALESCE(avatar_url, '') AS avatar_url FROM users WHERE user_id IN ({ph})",
                tuple(all_u),
            ).fetchall():
                user_meta[ur["user_id"]] = {"user_id": ur["user_id"], "username": ur["username"] or ur["user_id"], "avatar_url": ur["avatar_url"] or ""}
        conn.commit()
        conn.close()

    rx_list = [
        {
            "emoji": em,
            "users": [user_meta.get(u, {"user_id": u, "username": u, "avatar_url": ""}) for u in uids],
        }
        for em, uids in rx_map.items()
        if uids
    ]
    ev = {
        "event": "message_reacted",
        "msg_id": msg_id,
        "reactions": rx_list,
        "target_type": t_type,
        "target_id": t_id,
    }
    for r_uid in recipients:
        await manager.send_to_user(r_uid, ev)
    return {"ok": True, "msg_id": msg_id, "reactions": rx_list}


class LiveLocationReq(BaseModel):
    user_id: str
    lat: float
    lon: float
    accuracy: Optional[float] = None
    stop: Optional[bool] = False


@app.post("/api/messages/{msg_id}/live_location")
async def update_live_location_api(msg_id: int, req: LiveLocationReq):
    uid = req.user_id.strip().upper()
    now = _now_str()
    new_url = f"https://www.google.com/maps?q={req.lat:.6f},{req.lon:.6f}&t=k"
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Message not found")
        if row["sender_id"] != uid:
            conn.close()
            raise HTTPException(status_code=403, detail="Only sender can update live location")
        t_type = row["target_type"]
        t_id = row["target_id"]
        cur_lu = row["live_until"] if "live_until" in row.keys() else ""
        new_lu = "" if req.stop else (cur_lu or (_now_dt() + datetime.timedelta(minutes=60)).strftime("%Y-%m-%d %H:%M:%S"))
        conn.execute(
            "UPDATE messages SET content = ?, live_until = ? WHERE id = ?",
            (new_url, new_lu, msg_id),
        )
        conn.execute(
            "UPDATE users SET last_lat = ?, last_lon = ?, last_loc_source = ?, last_loc_at = ? WHERE user_id = ?",
            (req.lat, req.lon, "live_gps", now, uid),
        )
        if t_type == "group":
            m_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)).fetchall()
            recipients = {r["user_id"] for r in m_rows} | {uid}
        else:
            recipients = {t_id, uid}
        conn.commit()
        conn.close()

    ev = {
        "event": "live_location_updated",
        "msg_id": msg_id,
        "content": new_url,
        "lat": req.lat,
        "lon": req.lon,
        "accuracy": req.accuracy,
        "live_until": new_lu,
        "target_type": t_type,
        "target_id": t_id,
    }
    for r_uid in recipients:
        await manager.send_to_user(r_uid, ev)
    return {"ok": True, "msg_id": msg_id, "content": new_url, "live_until": new_lu}


@app.post("/api/messages/{msg_id}/pin")
async def pin_message_api(msg_id: int, req: MessagePinReq):
    req_uid = req.requester_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Message not found")
        t_type = row["target_type"]
        t_id = row["target_id"]
        sender_id = row["sender_id"]
        cur_pinned = bool(row["is_pinned"]) if "is_pinned" in row.keys() else False
        new_pinned = (not cur_pinned) if req.pinned is None else bool(req.pinned)
        if t_type == "group":
            conn.execute("UPDATE messages SET is_pinned = 0 WHERE target_type = 'group' AND target_id = ?", (t_id,))
            m_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)).fetchall()
            recipients = {r["user_id"] for r in m_rows} | {sender_id, req_uid}
        else:
            conn.execute(
                "UPDATE messages SET is_pinned = 0 WHERE target_type = 'user' AND ((sender_id = ? AND target_id = ?) OR (sender_id = ? AND target_id = ?))",
                (sender_id, t_id, t_id, sender_id),
            )
            recipients = {sender_id, t_id, req_uid}
        conn.execute("UPDATE messages SET is_pinned = ? WHERE id = ?", (1 if new_pinned else 0, msg_id))
        conn.commit()
        conn.close()

    ev = {
        "event": "message_pinned",
        "msg_id": msg_id,
        "is_pinned": new_pinned,
        "target_type": t_type,
        "target_id": t_id,
    }
    for r_uid in recipients:
        await manager.send_to_user(r_uid, ev)
    return {"ok": True, "msg_id": msg_id, "is_pinned": new_pinned}


@app.post("/api/messages/batch_delete")
async def batch_delete_messages_api(req: BatchDeleteReq):
    req_uid = req.requester_id.strip().upper()
    ids = [int(x) for x in (req.msg_ids or []) if int(x) > 0]
    if not ids:
        return {"ok": True, "deleted_ids": []}
    deleted_events = []
    with _db_lock:
        conn = _get_conn()
        for mid in ids:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
            if not row:
                continue
            t_type = row["target_type"]
            t_id = row["target_id"]
            sender_id = row["sender_id"]
            if req.delete_for_all and _can_delete_msg_for_all(conn, row, req_uid):
                conn.execute("DELETE FROM messages WHERE id = ?", (mid,))
                if t_type == "group":
                    m_rows = conn.execute("SELECT user_id FROM group_members WHERE group_id = ?", (t_id,)).fetchall()
                    recipients = {r["user_id"] for r in m_rows} | {sender_id, req_uid}
                else:
                    recipients = {sender_id, t_id, req_uid}
                deleted_events.append((mid, t_type, t_id, recipients))
            elif _can_hide_msg_for_self(conn, row, req_uid):
                hlist = _parse_hidden_for(row["hidden_for"] if "hidden_for" in row.keys() else "[]")
                if req_uid not in hlist:
                    hlist.append(req_uid)
                conn.execute("UPDATE messages SET hidden_for = ? WHERE id = ?", (json.dumps(hlist), mid))
                deleted_events.append((mid, t_type, t_id, {req_uid}))
        conn.commit()
        conn.close()

    for mid, t_type, t_id, recipients in deleted_events:
        ev = {"event": "message_deleted", "msg_id": mid, "target_type": t_type, "target_id": t_id}
        for r_uid in recipients:
            await manager.send_to_user(r_uid, ev)
    return {"ok": True, "deleted_ids": [x[0] for x in deleted_events]}


@app.get("/api/calls/{user_id}")
async def get_call_history(user_id: str, limit: int = 120):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute("SELECT COALESCE(call_cleared_at, '') AS cleared_at FROM users WHERE user_id = ?", (uid,)).fetchone()
        cleared_at = (u_row["cleared_at"] or "") if u_row else ""
        rows = conn.execute(
            """
            SELECT m.*
            FROM messages m
            WHERE m.msg_type = 'call'
              AND (? = '' OR m.created_at > ?)
              AND (
                (m.target_type = 'user' AND (m.sender_id = ? OR m.target_id = ?))
                OR (m.target_type = 'group' AND m.target_id IN (
                    SELECT group_id FROM group_members WHERE user_id = ?
                ))
              )
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (cleared_at, cleared_at, uid, uid, uid, limit),
        ).fetchall()

        user_cache = {}
        group_cache = {}
        calls = []
        for r in rows:
            t_type = (r["target_type"] or "user").lower()
            s_id = str(r["sender_id"] or "").upper()
            t_id = str(r["target_id"] or "").upper()
            content = r["content"] or ""
            is_group = (t_type == "group")
            if is_group:
                if t_id not in group_cache:
                    gr = conn.execute("SELECT name, COALESCE(avatar_url,'') AS avatar_url FROM groups WHERE group_id = ?", (t_id,)).fetchone()
                    group_cache[t_id] = (gr["name"] if gr else t_id, gr["avatar_url"] if gr else "")
                peer_id = t_id
                peer_name, peer_avatar = group_cache[t_id]
            else:
                peer_id = t_id if s_id == uid else s_id
                if peer_id not in user_cache:
                    ur = conn.execute("SELECT username, COALESCE(avatar_url,'') AS avatar_url FROM users WHERE user_id = ?", (peer_id,)).fetchone()
                    user_cache[peer_id] = (ur["username"] if ur else peer_id, ur["avatar_url"] if ur else "")
                peer_name, peer_avatar = user_cache[peer_id]

            low = content.lower()
            is_video = "video" in low
            is_missed = any(k in low for k in ("missed", "declined", "no answer", "busy"))
            direction = "outgoing" if s_id == uid else "incoming"
            calls.append(
                {
                    "id": r["id"],
                    "peer_type": "group" if is_group else "user",
                    "peer_id": peer_id,
                    "peer_name": peer_name,
                    "peer_avatar": peer_avatar,
                    "is_group": is_group,
                    "call_type": "video" if is_video else "voice",
                    "direction": direction,
                    "is_missed": is_missed,
                    "content": content,
                    "created_at": r["created_at"],
                    "time_short": _time_short(r["created_at"]),
                }
            )
        conn.close()
    return {"ok": True, "calls": calls}


@app.post("/api/calls/clear")
async def clear_call_history(req: ClearCallsReq):
    uid = req.user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        conn.execute("UPDATE users SET call_cleared_at = ? WHERE user_id = ?", (now, uid))
        conn.commit()
        conn.close()
    return {"ok": True, "cleared_at": now}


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


# ==============================================================================
# FACEBOOK-STYLE 24H STORIES ENDPOINTS
# ==============================================================================
class StoryCreateReq(BaseModel):
    user_id: str
    story_type: Optional[str] = "image"  # image | video | text
    media_url: Optional[str] = ""
    text_content: Optional[str] = ""
    bg_style: Optional[str] = ""
    text_color: Optional[str] = "#ffffff"
    font_style: Optional[str] = "bold"
    privacy: Optional[str] = "friends"   # friends | public | only_me
    overlays: Optional[List[dict]] = None
    music_url: Optional[str] = ""
    music_title: Optional[str] = ""
    music_artist: Optional[str] = ""
    music_start: Optional[float] = 0.0


class StoryViewReq(BaseModel):
    viewer_id: str


class StoryReactReq(BaseModel):
    viewer_id: str
    reaction: Optional[str] = ""


class StoryReplyReq(BaseModel):
    sender_id: str
    reply_text: str


def _story_time_ago(ts_str: str) -> str:
    try:
        dt = datetime.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_APP_TZ)
        sec = max(0, int((_now_dt() - dt).total_seconds()))
        if sec < 60:
            return "Just now"
        if sec < 3600:
            return f"{sec // 60}m"
        if sec < 86400:
            return f"{sec // 3600}h"
        return f"{sec // 86400}d"
    except Exception:
        return _time_short(ts_str)


@app.get("/api/stories")
async def list_stories(user_id: str):
    uid = user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        # Collect friend IDs for visibility checks
        f_rows = conn.execute(
            """
            SELECT friend_id AS fid FROM friends WHERE user_id = ?
            UNION
            SELECT user_id AS fid FROM friends WHERE friend_id = ?
            """,
            (uid, uid),
        ).fetchall()
        friend_ids = {r["fid"] for r in f_rows}

        # Keep up to the latest 19 visible story posts per author (even after 24h)
        max_story_posts = 19
        s_rows = conn.execute(
            """
            SELECT s.*, u.username, u.avatar_url
            FROM stories s
            LEFT JOIN users u ON u.user_id = s.user_id
            ORDER BY s.created_at DESC, s.id DESC
            """
        ).fetchall()

        kept_by_author: dict = {}
        for r in s_rows:
            author = r["user_id"]
            author_list = kept_by_author.get(author)
            if author_list is not None and len(author_list) >= max_story_posts:
                continue
            privacy = (r["privacy"] or "friends").lower()
            is_mine = (author == uid)
            if not is_mine:
                i_blk, p_blk = _is_blocked_pair(conn, uid, author)
                if i_blk or p_blk:
                    continue
                if privacy == "only_me":
                    continue
                if privacy == "friends" and (author not in friend_ids and uid != "ADMIN"):
                    continue
            kept_by_author.setdefault(author, []).append(r)

        # Reverse each author's slice so stories play chronologically (oldest -> newest)
        ordered_rows = []
        for author, rows_desc in kept_by_author.items():
            ordered_rows.extend(reversed(rows_desc))

        # Fetch all views for displayed stories in one query
        active_ids = [r["id"] for r in ordered_rows]
        views_by_story: dict = {}
        if active_ids:
            placeholders = ",".join("?" for _ in active_ids)
            v_rows = conn.execute(
                f"""
                SELECT sv.story_id, sv.viewer_id, sv.reaction, sv.viewed_at,
                       u.username, u.avatar_url
                FROM story_views sv
                LEFT JOIN users u ON u.user_id = sv.viewer_id
                WHERE sv.story_id IN ({placeholders})
                ORDER BY sv.viewed_at DESC
                """,
                tuple(active_ids),
            ).fetchall()
            for vr in v_rows:
                views_by_story.setdefault(vr["story_id"], []).append(vr)

        grouped: dict = {}
        for r in ordered_rows:
            author = r["user_id"]
            privacy = (r["privacy"] or "friends").lower()
            is_mine = (author == uid)

            v_list = views_by_story.get(r["id"], [])
            viewed_by_me = any(vr["viewer_id"] == uid for vr in v_list)
            my_react = ""
            for vr in v_list:
                if vr["viewer_id"] == uid:
                    my_react = vr["reaction"] or ""
                    break

            viewers_payload = []
            if is_mine or uid == "ADMIN":
                for vr in v_list:
                    if vr["viewer_id"] == author:
                        continue
                    viewers_payload.append(
                        {
                            "viewer_id": vr["viewer_id"],
                            "username": vr["username"] or vr["viewer_id"],
                            "avatar_url": vr["avatar_url"] or "",
                            "reaction": vr["reaction"] or "",
                            "viewed_at": vr["viewed_at"],
                            "time_ago": _story_time_ago(vr["viewed_at"]),
                        }
                    )

            try:
                parsed_overlays = json.loads(r["overlays_json"] or "[]")
                if not isinstance(parsed_overlays, list):
                    parsed_overlays = []
            except Exception:
                parsed_overlays = []

            item = {
                "id": r["id"],
                "user_id": author,
                "username": r["username"] or author,
                "avatar_url": r["avatar_url"] or "",
                "story_type": r["story_type"] or "image",
                "media_url": r["media_url"] or "",
                "text_content": r["text_content"] or "",
                "bg_style": r["bg_style"] or "linear-gradient(135deg,#1877f2,#6366f1)",
                "text_color": r["text_color"] or "#ffffff",
                "font_style": r["font_style"] or "bold",
                "privacy": privacy,
                "overlays": parsed_overlays,
                "music_url": r["music_url"] or "",
                "music_title": r["music_title"] or "",
                "music_artist": r["music_artist"] or "",
                "music_start": float(r["music_start"] or 0.0),
                "created_at": r["created_at"],
                "expires_at": r["expires_at"],
                "time_ago": _story_time_ago(r["created_at"]),
                "viewed": viewed_by_me,
                "my_reaction": my_react,
                "view_count": sum(1 for vr in v_list if vr["viewer_id"] != author),
                "viewers": viewers_payload,
            }

            if author not in grouped:
                grouped[author] = {
                    "user_id": author,
                    "username": r["username"] or author,
                    "avatar_url": r["avatar_url"] or "",
                    "is_mine": is_mine,
                    "has_unviewed": False,
                    "latest_at": r["created_at"],
                    "stories": [],
                }
            g = grouped[author]
            g["stories"].append(item)
            if not viewed_by_me and not is_mine:
                g["has_unviewed"] = True
            if r["created_at"] > g["latest_at"]:
                g["latest_at"] = r["created_at"]

        conn.close()

    groups = list(grouped.values())
    groups.sort(
        key=lambda g: (
            0 if g["is_mine"] else 1,
            0 if g["has_unviewed"] else 1,
            "" if not g["latest_at"] else g["latest_at"],
        )
    )
    # Within non-mine groups, put unviewed first, then newest first
    own_groups = [g for g in groups if g["is_mine"]]
    other_groups = [g for g in groups if not g["is_mine"]]
    other_groups.sort(key=lambda g: (0 if g["has_unviewed"] else 1, g["latest_at"]), reverse=False)
    # Sort newest first within same unviewed status
    unviewed_others = sorted([g for g in other_groups if g["has_unviewed"]], key=lambda g: g["latest_at"], reverse=True)
    viewed_others = sorted([g for g in other_groups if not g["has_unviewed"]], key=lambda g: g["latest_at"], reverse=True)
    return {"ok": True, "groups": own_groups + unviewed_others + viewed_others}


@app.get("/api/stories/user/{target_id}")
async def list_user_post_stories(target_id: str, viewer_id: str = ""):
    tid = target_id.strip().upper()
    vid = (viewer_id or "").strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        urow = conn.execute(
            "SELECT user_id, username, COALESCE(avatar_url,'') AS avatar_url FROM users WHERE user_id = ?",
            (tid,),
        ).fetchone()
        if not urow:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found")

        is_mine = bool(vid and vid == tid)
        is_friend = False
        if vid and not is_mine:
            i_blk, p_blk = _is_blocked_pair(conn, vid, tid)
            if i_blk or p_blk:
                conn.close()
                return {
                    "ok": True,
                    "user_id": tid,
                    "username": urow["username"],
                    "avatar_url": urow["avatar_url"] or "",
                    "count": 0,
                    "stories": [],
                }
            fr = conn.execute(
                "SELECT 1 FROM friends WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?) LIMIT 1",
                (vid, tid, tid, vid),
            ).fetchone()
            is_friend = bool(fr)

        rows = conn.execute(
            "SELECT * FROM stories WHERE user_id = ? ORDER BY created_at DESC",
            (tid,),
        ).fetchall()

        stories_out = []
        for r in rows:
            privacy = (r["privacy"] or "friends").lower()
            if not is_mine and vid != "ADMIN":
                if privacy == "only_me":
                    continue
                if privacy == "friends" and not is_friend:
                    continue
            try:
                parsed_overlays = json.loads(r["overlays_json"] or "[]")
                if not isinstance(parsed_overlays, list):
                    parsed_overlays = []
            except Exception:
                parsed_overlays = []
            stories_out.append(
                {
                    "id": r["id"],
                    "user_id": tid,
                    "username": urow["username"] or tid,
                    "avatar_url": urow["avatar_url"] or "",
                    "story_type": r["story_type"] or "image",
                    "media_url": r["media_url"] or "",
                    "text_content": r["text_content"] or "",
                    "bg_style": r["bg_style"] or "linear-gradient(135deg,#1877f2,#6366f1)",
                    "text_color": r["text_color"] or "#ffffff",
                    "font_style": r["font_style"] or "bold",
                    "privacy": privacy,
                    "overlays": parsed_overlays,
                    "music_url": r["music_url"] or "",
                    "music_title": r["music_title"] or "",
                    "music_artist": r["music_artist"] or "",
                    "music_start": float(r["music_start"] or 0.0),
                    "created_at": r["created_at"],
                    "expires_at": r["expires_at"],
                    "is_active": bool((r["expires_at"] or "") > now),
                    "time_ago": _story_time_ago(r["created_at"]),
                    "viewed": True,
                    "my_reaction": "",
                    "view_count": 0,
                    "viewers": [],
                }
            )
        conn.close()

    return {
        "ok": True,
        "user_id": tid,
        "username": urow["username"] or tid,
        "avatar_url": urow["avatar_url"] or "",
        "count": len(stories_out),
        "stories": stories_out,
    }


@app.post("/api/stories")
async def create_story(req: StoryCreateReq):
    uid = req.user_id.strip().upper()
    stype = (req.story_type or "image").strip().lower()
    if stype not in ("image", "video", "text"):
        stype = "image"
    media_url = (req.media_url or "").strip()
    text_content = (req.text_content or "").strip()[:1000]
    bg_style = (req.bg_style or "linear-gradient(135deg,#1877f2,#6366f1)").strip()[:160]
    text_color = (req.text_color or "#ffffff").strip()[:32]
    font_style = (req.font_style or "bold").strip()[:24]
    privacy = (req.privacy or "friends").strip().lower()
    if privacy not in ("friends", "public", "only_me"):
        privacy = "friends"
    overlays_list = req.overlays if isinstance(req.overlays, list) else []
    overlays_json = json.dumps(overlays_list[:40], ensure_ascii=False)
    music_url = (req.music_url or "").strip()[:300]
    music_title = (req.music_title or "").strip()[:120]
    music_artist = (req.music_artist or "").strip()[:120]
    try:
        music_start = max(0.0, float(req.music_start or 0.0))
    except Exception:
        music_start = 0.0

    if stype == "text" and not text_content:
        raise HTTPException(status_code=400, detail="Please enter text for your story.")
    if stype in ("image", "video") and not media_url:
        raise HTTPException(status_code=400, detail="Please choose a photo or video.")

    now_dt = _now_dt()
    created_at = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    expires_at = (now_dt + datetime.timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    sid = f"STR-{uuid.uuid4().hex[:12].upper()}"

    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not u_row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found.")
        conn.execute(
            """
            INSERT INTO stories (id, user_id, story_type, media_url, text_content, bg_style, text_color, font_style, privacy, overlays_json, music_url, music_title, music_artist, music_start, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, uid, stype, media_url, text_content, bg_style, text_color, font_style, privacy, overlays_json, music_url, music_title, music_artist, music_start, created_at, expires_at),
        )
        f_rows = conn.execute(
            "SELECT friend_id AS fid FROM friends WHERE user_id = ? UNION SELECT user_id AS fid FROM friends WHERE friend_id = ?",
            (uid, uid),
        ).fetchall()
        friend_ids = {r["fid"] for r in f_rows}
        conn.commit()
        conn.close()

    ev = {"event": "stories_updated", "user_id": uid, "story_id": sid}
    if privacy == "public":
        await manager.broadcast_all(ev)
    elif privacy == "only_me":
        await manager.send_to_user(uid, ev)
    else:
        for fid in friend_ids | {uid, "ADMIN"}:
            await manager.send_to_user(fid, ev)
    return {"ok": True, "story_id": sid, "created_at": created_at, "expires_at": expires_at}


@app.post("/api/stories/{story_id}/view")
async def mark_story_viewed(story_id: str, req: StoryViewReq):
    vid = req.viewer_id.strip().upper()
    now = _now_str()
    author = ""
    with _db_lock:
        conn = _get_conn()
        s_row = conn.execute("SELECT user_id FROM stories WHERE id = ?", (story_id,)).fetchone()
        if not s_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Story not found.")
        author = s_row["user_id"]
        conn.execute(
            """
            INSERT INTO story_views (story_id, viewer_id, reaction, viewed_at)
            VALUES (?, ?, '', ?)
            ON CONFLICT(story_id, viewer_id) DO UPDATE SET viewed_at = excluded.viewed_at
            """,
            (story_id, vid, now),
        )
        conn.commit()
        conn.close()
    if author and author != vid:
        await manager.send_to_user(author, {"event": "stories_updated", "story_id": story_id})
    return {"ok": True}


@app.post("/api/stories/{story_id}/react")
async def react_to_story(story_id: str, req: StoryReactReq):
    vid = req.viewer_id.strip().upper()
    reaction = (req.reaction or "").strip()[:16]
    now = _now_str()
    author = ""
    with _db_lock:
        conn = _get_conn()
        s_row = conn.execute("SELECT user_id FROM stories WHERE id = ?", (story_id,)).fetchone()
        if not s_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Story not found.")
        author = s_row["user_id"]
        conn.execute(
            """
            INSERT INTO story_views (story_id, viewer_id, reaction, viewed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(story_id, viewer_id) DO UPDATE SET reaction = excluded.reaction, viewed_at = excluded.viewed_at
            """,
            (story_id, vid, reaction, now),
        )
        conn.commit()
        conn.close()
    if author and author != vid:
        await manager.send_to_user(author, {"event": "stories_updated", "story_id": story_id})
    return {"ok": True, "reaction": reaction}


@app.post("/api/stories/{story_id}/reply")
async def reply_to_story(story_id: str, req: StoryReplyReq):
    uid = req.sender_id.strip().upper()
    txt = (req.reply_text or "").strip()[:2000]
    if not txt:
        raise HTTPException(status_code=400, detail="Reply text cannot be empty.")
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        s_row = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
        if not s_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Story not found.")
        author = s_row["user_id"]
        i_blk, p_blk = _is_blocked_pair(conn, uid, author)
        if i_blk or p_blk:
            conn.close()
            raise HTTPException(status_code=403, detail="Cannot reply: chat is blocked.")

        stype = (s_row["story_type"] or "image").lower()
        preview = (s_row["text_content"] or "").strip().replace("\n", " ")[:60]
        if not preview:
            preview = "🎬 Video Story" if stype == "video" else "🖼️ Photo Story"
        full_content = f"📖 Replied to Story ({preview}):\n{txt}"

        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at)
            VALUES (?, 'user', ?, 'text', ?, '', '', ?)
            """,
            (uid, author, full_content, now),
        )
        msg_id = cur.lastrowid
        cur.execute(
            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
            (uid, author, now),
        )
        cur.execute(
            "INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)",
            (author, uid, now),
        )
        cur.execute(
            "UPDATE chat_prefs SET hidden = 0 WHERE target_type = 'user' AND ((user_id = ? AND target_id = ?) OR (user_id = ? AND target_id = ?))",
            (uid, author, author, uid),
        )
        s_user = cur.execute(
            "SELECT username, avatar_url FROM users WHERE user_id = ?", (uid,)
        ).fetchone()
        sender_name = s_user["username"] if s_user else uid
        sender_avatar = (s_user["avatar_url"] or "") if s_user else ""
        conn.commit()
        conn.close()

    msg_payload = {
        "event": "new_message",
        "message": {
            "id": msg_id,
            "sender_id": uid,
            "sender_name": sender_name,
            "sender_avatar": sender_avatar,
            "target_type": "user",
            "target_id": author,
            "msg_type": "text",
            "content": full_content,
            "file_url": "",
            "file_name": "",
            "album_id": "",
            "transcript": "",
            "seen_by": [],
            "created_at": now,
            "time_short": _time_short(now),
        },
    }
    for r_uid in {uid, author}:
        await manager.send_to_user(r_uid, msg_payload)
    if author != uid and not _is_chat_muted_db(author, "user", uid):
        asyncio.create_task(_push_to_user_offline(author, sender_name, full_content[:120], uid, "user", uid))
    return {"ok": True, "message_id": msg_id}


@app.delete("/api/stories/{story_id}")
async def delete_story(story_id: str, user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        s_row = conn.execute("SELECT user_id FROM stories WHERE id = ?", (story_id,)).fetchone()
        if not s_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Story not found.")
        if s_row["user_id"] != uid and uid != "ADMIN":
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to delete this story.")
        conn.execute("DELETE FROM story_views WHERE story_id = ?", (story_id,))
        conn.execute("DELETE FROM stories WHERE id = ?", (story_id,))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "stories_updated", "story_id": story_id})
    return {"ok": True}


# ==============================================================================
# FACEBOOK-STYLE POST FEED ENDPOINTS (Public & Friends Privacy)
# ==============================================================================
_FEED_VALID_REACTIONS = {"like", "love", "haha", "wow", "sad", "angry"}


class FeedPostCreateReq(BaseModel):
    user_id: str
    caption: str = ""
    media: list = []
    privacy: str = "public"


class FeedPostUpdateReq(BaseModel):
    user_id: str
    caption: Optional[str] = None
    privacy: Optional[str] = None


class FeedReactReq(BaseModel):
    user_id: str
    reaction: str = ""


class FeedCommentReq(BaseModel):
    user_id: str
    content: str


def _get_friend_ids(conn, uid: str) -> set:
    f_rows = conn.execute(
        """
        SELECT friend_id AS fid FROM friends WHERE user_id = ?
        UNION
        SELECT user_id AS fid FROM friends WHERE friend_id = ?
        """,
        (uid, uid),
    ).fetchall()
    return {r["fid"] for r in f_rows}


def _norm_feed_privacy(val: Optional[str]) -> str:
    v = (val or "public").strip().lower()
    return "friends" if v in ("friend", "friends", "contacts") else "public"


def _build_feed_reaction_summary(rows, viewer_uid: str) -> dict:
    counts: Dict[str, int] = {}
    my_reaction = ""
    for r in rows:
        rx = (r["reaction"] or "").strip().lower()
        if rx not in _FEED_VALID_REACTIONS:
            continue
        counts[rx] = counts.get(rx, 0) + 1
        if r["user_id"] == viewer_uid:
            my_reaction = rx
    top_reactions = [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "my_reaction": my_reaction,
        "top_reactions": top_reactions,
    }


async def _broadcast_feed_event(friend_ids: set, uid: str, privacy: str, action: str, post_id: str):
    ev = {"event": "feed_updated", "action": action, "post_id": post_id, "user_id": uid}
    if privacy == "public":
        await manager.broadcast_all(ev)
    else:
        for fid in friend_ids | {uid, "ADMIN"}:
            await manager.send_to_user(fid, ev)


def _can_view_feed_post(conn, viewer_uid: str, author_id: str, privacy: str, friend_ids: set) -> bool:
    if viewer_uid == author_id or viewer_uid == "ADMIN":
        return True
    i_blk, p_blk = _is_blocked_pair(conn, viewer_uid, author_id)
    if i_blk or p_blk:
        return False
    if privacy == "friends" and author_id not in friend_ids:
        return False
    return True


@app.get("/api/feed")
async def list_feed_posts(user_id: str, scope: str = "all", limit: int = 15, offset: int = 0):
    uid = (user_id or "").strip().upper()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required.")
    sc = (scope or "all").strip().lower()
    lim = max(1, min(50, int(limit or 15)))
    off = max(0, int(offset or 0))
    with _db_lock:
        conn = _get_conn()
        friend_ids = _get_friend_ids(conn, uid)
        rows = conn.execute(
            """
            SELECT p.*, u.username, u.avatar_url
            FROM feed_posts p
            LEFT JOIN users u ON u.user_id = p.user_id
            ORDER BY p.created_at DESC, p.id DESC
            """
        ).fetchall()

        visible = []
        for r in rows:
            author = r["user_id"]
            privacy = _norm_feed_privacy(r["privacy"])
            if not _can_view_feed_post(conn, uid, author, privacy, friend_ids):
                continue
            if sc == "friends" and not (author == uid or author in friend_ids):
                continue
            if sc == "mine" and author != uid:
                continue
            visible.append(r)

        has_more = len(visible) > off + lim
        page_rows = visible[off : off + lim]
        pids = [r["id"] for r in page_rows]

        rx_by_post: Dict[str, list] = {}
        cmt_counts: Dict[str, int] = {}
        if pids:
            ph = ",".join("?" for _ in pids)
            for rr in conn.execute(
                f"SELECT post_id, user_id, reaction FROM feed_reactions WHERE post_id IN ({ph})",
                pids,
            ).fetchall():
                rx_by_post.setdefault(rr["post_id"], []).append(rr)
            for cr in conn.execute(
                f"SELECT post_id, COUNT(*) AS cnt FROM feed_comments WHERE post_id IN ({ph}) GROUP BY post_id",
                pids,
            ).fetchall():
                cmt_counts[cr["post_id"]] = int(cr["cnt"] or 0)
        conn.close()

    posts = []
    for r in page_rows:
        try:
            media = json.loads(r["media_json"] or "[]")
            if not isinstance(media, list):
                media = []
        except Exception:
            media = []
        author = r["user_id"]
        is_owner_or_admin = (author == uid or uid == "ADMIN")
        posts.append(
            {
                "id": r["id"],
                "user_id": author,
                "username": r["username"] or author,
                "avatar_url": r["avatar_url"] or "",
                "caption": r["caption"] or "",
                "media": media,
                "privacy": _norm_feed_privacy(r["privacy"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"] or "",
                "can_edit": is_owner_or_admin,
                "can_delete": is_owner_or_admin,
                "reactions": _build_feed_reaction_summary(rx_by_post.get(r["id"], []), uid),
                "comment_count": cmt_counts.get(r["id"], 0),
            }
        )
    return {"ok": True, "posts": posts, "has_more": has_more}


@app.post("/api/feed")
async def create_feed_post(req: FeedPostCreateReq):
    uid = (req.user_id or "").strip().upper()
    caption = (req.caption or "").strip()
    privacy = _norm_feed_privacy(req.privacy)
    clean_media = []
    for item in (req.media or [])[:12]:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        kind = str(item.get("kind") or "image").strip().lower()
        if kind not in ("image", "video"):
            kind = "video" if re.search(r"\.(mp4|mov|webm|m4v)(\?|$)", url.lower()) else "image"
        clean_media.append(
            {
                "url": url,
                "kind": kind,
                "name": str(item.get("name") or "")[:120],
            }
        )
    if not caption and not clean_media:
        raise HTTPException(status_code=400, detail="Post must include text or media.")

    pid = f"post_{uuid.uuid4().hex[:12]}"
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        if not conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone():
            conn.close()
            raise HTTPException(status_code=404, detail="User not found.")
        conn.execute(
            """
            INSERT INTO feed_posts (id, user_id, caption, media_json, privacy, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, '')
            """,
            (pid, uid, caption, json.dumps(clean_media, ensure_ascii=False), privacy, now),
        )
        friend_ids = _get_friend_ids(conn, uid)
        notified_fids = []
        for fid in friend_ids:
            if _create_user_notif(conn, fid, uid, "new_post", post_id=pid, message=caption[:90]):
                notified_fids.append(fid)
        conn.commit()
        conn.close()

    await _broadcast_feed_event(friend_ids, uid, privacy, "create", pid)
    for fid in notified_fids:
        await manager.send_to_user(fid, {"event": "notification_new", "notif_type": "new_post", "post_id": pid, "actor_id": uid})
    return {"ok": True, "post_id": pid, "created_at": now}


@app.put("/api/feed/{post_id}")
async def update_feed_post(post_id: str, req: FeedPostUpdateReq):
    uid = (req.user_id or "").strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM feed_posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Post not found.")
        if row["user_id"] != uid and uid != "ADMIN":
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to edit this post.")
        new_caption = row["caption"] if req.caption is None else req.caption.strip()
        new_privacy = _norm_feed_privacy(row["privacy"] if req.privacy is None else req.privacy)
        old_privacy = _norm_feed_privacy(row["privacy"])
        conn.execute(
            "UPDATE feed_posts SET caption = ?, privacy = ?, updated_at = ? WHERE id = ?",
            (new_caption, new_privacy, now, post_id),
        )
        friend_ids = _get_friend_ids(conn, row["user_id"])
        conn.commit()
        conn.close()

    bc_priv = "public" if (old_privacy == "public" or new_privacy == "public") else "friends"
    await _broadcast_feed_event(friend_ids, row["user_id"], bc_priv, "update", post_id)
    return {"ok": True, "post_id": post_id, "caption": new_caption, "privacy": new_privacy, "updated_at": now}


@app.delete("/api/feed/{post_id}")
async def delete_feed_post(post_id: str, user_id: str):
    uid = (user_id or "").strip().upper()
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT user_id, privacy FROM feed_posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            conn.close()
            raise HTTPException(status_code=404, detail="Post not found.")
        if row["user_id"] != uid and uid != "ADMIN":
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to delete this post.")
        friend_ids = _get_friend_ids(conn, row["user_id"])
        privacy = _norm_feed_privacy(row["privacy"])
        conn.execute("DELETE FROM feed_reactions WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM feed_comments WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM feed_posts WHERE id = ?", (post_id,))
        conn.commit()
        conn.close()

    await _broadcast_feed_event(friend_ids, row["user_id"], privacy, "delete", post_id)
    return {"ok": True}


@app.post("/api/feed/{post_id}/react")
async def react_feed_post(post_id: str, req: FeedReactReq):
    uid = (req.user_id or "").strip().upper()
    rx = (req.reaction or "").strip().lower()
    if rx and rx not in _FEED_VALID_REACTIONS:
        raise HTTPException(status_code=400, detail="Invalid reaction.")
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        p_row = conn.execute("SELECT user_id, privacy, caption FROM feed_posts WHERE id = ?", (post_id,)).fetchone()
        if not p_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Post not found.")
        friend_ids = _get_friend_ids(conn, p_row["user_id"])
        privacy = _norm_feed_privacy(p_row["privacy"])
        if not _can_view_feed_post(conn, uid, p_row["user_id"], privacy, friend_ids):
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to view this post.")

        cur_row = conn.execute(
            "SELECT reaction FROM feed_reactions WHERE post_id = ? AND user_id = ?",
            (post_id, uid),
        ).fetchone()
        should_notify = False
        if not rx or (cur_row and (cur_row["reaction"] or "").lower() == rx):
            conn.execute("DELETE FROM feed_reactions WHERE post_id = ? AND user_id = ?", (post_id, uid))
        else:
            conn.execute(
                "INSERT OR REPLACE INTO feed_reactions (post_id, user_id, reaction, created_at) VALUES (?, ?, ?, ?)",
                (post_id, uid, rx, now),
            )
            if p_row["user_id"] != uid:
                should_notify = bool(
                    _create_user_notif(
                        conn,
                        p_row["user_id"],
                        uid,
                        "post_react",
                        post_id=post_id,
                        reaction=rx,
                        message=(p_row["caption"] or "")[:80],
                        dedup=True,
                    )
                )
        r_rows = conn.execute(
            "SELECT post_id, user_id, reaction FROM feed_reactions WHERE post_id = ?",
            (post_id,),
        ).fetchall()
        summary = _build_feed_reaction_summary(r_rows, uid)
        conn.commit()
        conn.close()

    await _broadcast_feed_event(friend_ids, p_row["user_id"], privacy, "react", post_id)
    if should_notify:
        await manager.send_to_user(p_row["user_id"], {"event": "notification_new", "notif_type": "post_react", "post_id": post_id, "actor_id": uid})
    return {"ok": True, "post_id": post_id, "reactions": summary}


@app.get("/api/feed/{post_id}/comments")
async def list_feed_comments(post_id: str, user_id: str):
    uid = (user_id or "").strip().upper()
    with _db_lock:
        conn = _get_conn()
        p_row = conn.execute("SELECT user_id, privacy FROM feed_posts WHERE id = ?", (post_id,)).fetchone()
        if not p_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Post not found.")
        friend_ids = _get_friend_ids(conn, p_row["user_id"])
        privacy = _norm_feed_privacy(p_row["privacy"])
        if not _can_view_feed_post(conn, uid, p_row["user_id"], privacy, friend_ids):
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to view comments.")
        c_rows = conn.execute(
            """
            SELECT c.*, u.username, u.avatar_url
            FROM feed_comments c
            LEFT JOIN users u ON u.user_id = c.user_id
            WHERE c.post_id = ?
            ORDER BY c.created_at ASC, c.id ASC
            """,
            (post_id,),
        ).fetchall()
        conn.close()

    post_owner = p_row["user_id"]
    comments = [
        {
            "id": r["id"],
            "post_id": r["post_id"],
            "user_id": r["user_id"],
            "username": r["username"] or r["user_id"],
            "avatar_url": r["avatar_url"] or "",
            "content": r["content"],
            "created_at": r["created_at"],
            "can_delete": (r["user_id"] == uid or post_owner == uid or uid == "ADMIN"),
        }
        for r in c_rows
    ]
    return {"ok": True, "comments": comments}


@app.post("/api/feed/{post_id}/comments")
async def add_feed_comment(post_id: str, req: FeedCommentReq):
    uid = (req.user_id or "").strip().upper()
    content = (req.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="Comment cannot be empty.")
    cid = f"cmt_{uuid.uuid4().hex[:12]}"
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        p_row = conn.execute("SELECT user_id, privacy FROM feed_posts WHERE id = ?", (post_id,)).fetchone()
        if not p_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Post not found.")
        u_row = conn.execute("SELECT username, avatar_url FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not u_row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found.")
        friend_ids = _get_friend_ids(conn, p_row["user_id"])
        privacy = _norm_feed_privacy(p_row["privacy"])
        if not _can_view_feed_post(conn, uid, p_row["user_id"], privacy, friend_ids):
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to comment on this post.")
        conn.execute(
            "INSERT INTO feed_comments (id, post_id, user_id, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (cid, post_id, uid, content[:2000], now),
        )
        should_notify = False
        if p_row["user_id"] != uid:
            should_notify = bool(
                _create_user_notif(conn, p_row["user_id"], uid, "post_comment", post_id=post_id, message=content[:100])
            )
        cnt = conn.execute("SELECT COUNT(*) AS cnt FROM feed_comments WHERE post_id = ?", (post_id,)).fetchone()["cnt"]
        conn.commit()
        conn.close()

    await _broadcast_feed_event(friend_ids, p_row["user_id"], privacy, "comment", post_id)
    if should_notify:
        await manager.send_to_user(p_row["user_id"], {"event": "notification_new", "notif_type": "post_comment", "post_id": post_id, "actor_id": uid})
    return {
        "ok": True,
        "comment": {
            "id": cid,
            "post_id": post_id,
            "user_id": uid,
            "username": u_row["username"] or uid,
            "avatar_url": u_row["avatar_url"] or "",
            "content": content[:2000],
            "created_at": now,
            "can_delete": True,
        },
        "comment_count": int(cnt or 0),
    }


@app.delete("/api/feed/comments/{comment_id}")
async def delete_feed_comment(comment_id: str, user_id: str):
    uid = (user_id or "").strip().upper()
    with _db_lock:
        conn = _get_conn()
        c_row = conn.execute("SELECT post_id, user_id FROM feed_comments WHERE id = ?", (comment_id,)).fetchone()
        if not c_row:
            conn.close()
            raise HTTPException(status_code=404, detail="Comment not found.")
        p_row = conn.execute("SELECT user_id, privacy FROM feed_posts WHERE id = ?", (c_row["post_id"],)).fetchone()
        post_owner = p_row["user_id"] if p_row else ""
        if c_row["user_id"] != uid and post_owner != uid and uid != "ADMIN":
            conn.close()
            raise HTTPException(status_code=403, detail="Not authorized to delete this comment.")
        friend_ids = _get_friend_ids(conn, post_owner) if post_owner else set()
        privacy = _norm_feed_privacy(p_row["privacy"]) if p_row else "public"
        conn.execute("DELETE FROM feed_comments WHERE id = ?", (comment_id,))
        conn.commit()
        conn.close()

    await _broadcast_feed_event(friend_ids, post_owner or uid, privacy, "comment_delete", c_row["post_id"])
    return {"ok": True}


# ==============================================================================
# FACEBOOK-STYLE USER NOTIFICATIONS CENTER
# ==============================================================================
def _create_user_notif(
    conn,
    recipient_id: str,
    actor_id: str,
    notif_type: str,
    post_id: str = "",
    reaction: str = "",
    message: str = "",
    dedup: bool = False,
) -> str:
    rid = (recipient_id or "").strip().upper()
    aid = (actor_id or "").strip().upper()
    if not rid or not aid or rid == aid:
        return ""
    i_blk, p_blk = _is_blocked_pair(conn, rid, aid)
    if i_blk or p_blk:
        return ""
    if dedup:
        conn.execute(
            "DELETE FROM user_notifications WHERE user_id = ? AND actor_id = ? AND notif_type = ? AND post_id = ?",
            (rid, aid, notif_type, post_id or ""),
        )
    nid = f"ntf_{uuid.uuid4().hex[:12]}"
    now = _now_str()
    conn.execute(
        """
        INSERT INTO user_notifications (id, user_id, actor_id, notif_type, post_id, reaction, message, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (nid, rid, aid, notif_type, post_id or "", reaction or "", (message or "")[:200], now),
    )
    return nid


class NotifReadReq(BaseModel):
    user_id: str
    notif_id: str = ""
    mark_all: bool = False


@app.get("/api/notifications")
async def list_user_notifications(user_id: str, filter: str = "all", limit: int = 40):
    uid = (user_id or "").strip().upper()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required.")
    flt = (filter or "all").strip().lower()
    lim = max(1, min(100, int(limit or 40)))
    with _db_lock:
        conn = _get_conn()
        unread_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM user_notifications WHERE user_id = ? AND is_read = 0",
            (uid,),
        ).fetchone()["cnt"]
        if flt == "unread":
            rows = conn.execute(
                """
                SELECT n.*, u.username AS actor_name, u.avatar_url AS actor_avatar
                FROM user_notifications n
                LEFT JOIN users u ON u.user_id = n.actor_id
                WHERE n.user_id = ? AND n.is_read = 0
                ORDER BY n.created_at DESC, n.id DESC
                LIMIT ?
                """,
                (uid, lim),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT n.*, u.username AS actor_name, u.avatar_url AS actor_avatar
                FROM user_notifications n
                LEFT JOIN users u ON u.user_id = n.actor_id
                WHERE n.user_id = ?
                ORDER BY n.created_at DESC, n.id DESC
                LIMIT ?
                """,
                (uid, lim),
            ).fetchall()
        conn.close()

    items = [
        {
            "id": r["id"],
            "user_id": r["user_id"],
            "actor_id": r["actor_id"],
            "actor_name": r["actor_name"] or r["actor_id"],
            "actor_avatar": r["actor_avatar"] or "",
            "notif_type": r["notif_type"],
            "post_id": r["post_id"] or "",
            "reaction": r["reaction"] or "",
            "message": r["message"] or "",
            "is_read": bool(r["is_read"]),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return {"ok": True, "notifications": items, "unread_count": int(unread_count or 0)}


@app.post("/api/notifications/read")
async def mark_user_notifications_read(req: NotifReadReq):
    uid = (req.user_id or "").strip().upper()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required.")
    with _db_lock:
        conn = _get_conn()
        if req.mark_all:
            conn.execute("UPDATE user_notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0", (uid,))
        elif req.notif_id:
            conn.execute("UPDATE user_notifications SET is_read = 1 WHERE id = ? AND user_id = ?", (req.notif_id, uid))
        unread_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM user_notifications WHERE user_id = ? AND is_read = 0",
            (uid,),
        ).fetchone()["cnt"]
        conn.commit()
        conn.close()
    return {"ok": True, "unread_count": int(unread_count or 0)}


@app.delete("/api/notifications/{notif_id}")
async def delete_user_notification(notif_id: str, user_id: str):
    uid = (user_id or "").strip().upper()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required.")
    with _db_lock:
        conn = _get_conn()
        cur = conn.execute("DELETE FROM user_notifications WHERE id = ? AND user_id = ?", (notif_id, uid))
        if cur.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Notification not found.")
        unread_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM user_notifications WHERE user_id = ? AND is_read = 0",
            (uid,),
        ).fetchone()["cnt"]
        conn.commit()
        conn.close()
    return {"ok": True, "unread_count": int(unread_count or 0)}


# ==============================================================================
# STORY MUSIC CATALOG & UPLOAD ENDPOINTS
# ==============================================================================
_MUSIC_EXTS = {".mp3", ".m4a", ".m4r", ".wav", ".ogg", ".aac", ".flac"}


def _get_story_music_dirs() -> List[str]:
    dirs = []
    sm_up = os.path.join(UPLOAD_DIR, "story_music")
    os.makedirs(sm_up, exist_ok=True)
    for d in (
        sm_up,
        os.path.join(DATA_DIR, "Story Song"),
        os.path.join(BASE_DIR, "Story Song"),
        os.path.join(_BUNDLE_DIR, "Story Song"),
        os.path.join(DATA_DIR, "Music"),
        os.path.join(BASE_DIR, "Music"),
        os.path.join(_BUNDLE_DIR, "Music"),
    ):
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


@app.get("/api/story_music")
async def list_story_music():
    tracks = []
    seen = set()
    # 1. Custom uploaded / Music folder tracks first
    for mdir in _get_story_music_dirs():
        try:
            for fn in sorted(os.listdir(mdir)):
                ext = os.path.splitext(fn)[1].lower()
                if ext not in _MUSIC_EXTS or fn in seen:
                    continue
                p = os.path.join(mdir, fn)
                if not os.path.isfile(p):
                    continue
                seen.add(fn)
                stem = os.path.splitext(fn)[0]
                if "_" in stem and len(stem.split("_", 1)[0]) == 10:
                    stem = stem.split("_", 1)[1]
                parts = stem.split(" - ", 1)
                title = parts[1].strip() if len(parts) == 2 else stem.strip()
                artist = parts[0].strip() if len(parts) == 2 else "Story Music"
                dur = _probe_audio_duration(p)
                tracks.append(
                    {
                        "id": fn,
                        "filename": fn,
                        "title": title,
                        "artist": artist,
                        "duration_sec": round(dur, 1) if dur else 30.0,
                        "duration_label": _fmt_ring_dur(dur) if dur else "0:30",
                        "url": f"/api/story_music/{urllib.parse.quote(fn)}",
                        "source": "music",
                    }
                )
        except Exception:
            pass

    # 2. Include longer Ring tracks (>= 2s) as built-in catalog tracks too
    for rdir in _get_ring_dirs():
        try:
            for fn in sorted(os.listdir(rdir)):
                ext = os.path.splitext(fn)[1].lower()
                if ext not in _RING_EXTS or fn in seen:
                    continue
                p = os.path.join(rdir, fn)
                if not os.path.isfile(p):
                    continue
                dur = _probe_audio_duration(p)
                if dur is not None and dur < 2.0:
                    continue
                seen.add(fn)
                stem = os.path.splitext(fn)[0]
                parts = stem.split("-", 1)
                artist = parts[0].strip() if len(parts) == 2 else "Built-in Audio"
                title = parts[1].strip() if len(parts) == 2 else stem.strip()
                tracks.append(
                    {
                        "id": fn,
                        "filename": fn,
                        "title": title,
                        "artist": artist,
                        "duration_sec": round(dur, 1) if dur else 20.0,
                        "duration_label": _fmt_ring_dur(dur) if dur else "0:20",
                        "url": f"/api/rings/{urllib.parse.quote(fn)}",
                        "source": "builtin",
                    }
                )
        except Exception:
            pass
    return {"ok": True, "tracks": tracks}


@app.post("/api/story_music/upload")
async def upload_story_music(file: UploadFile = File(...)):
    orig_name = os.path.basename(file.filename or "song.mp3")
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in _MUSIC_EXTS:
        raise HTTPException(status_code=400, detail="Unsupported audio format (use .mp3, .m4a, .wav, .ogg, .aac)")
    safe_name = f"{uuid.uuid4().hex[:10]}_{orig_name}"
    sm_dir = os.path.join(UPLOAD_DIR, "story_music")
    os.makedirs(sm_dir, exist_ok=True)
    dest = os.path.join(sm_dir, safe_name)
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    dur = _probe_audio_duration(dest)
    stem = os.path.splitext(orig_name)[0]
    parts = stem.split(" - ", 1)
    title = parts[1].strip() if len(parts) == 2 else stem.strip()
    artist = parts[0].strip() if len(parts) == 2 else "Uploaded Song"
    return {
        "ok": True,
        "track": {
            "id": safe_name,
            "filename": safe_name,
            "title": title,
            "artist": artist,
            "duration_sec": round(dur, 1) if dur else 30.0,
            "duration_label": _fmt_ring_dur(dur) if dur else "0:30",
            "url": f"/api/story_music/{urllib.parse.quote(safe_name)}",
            "source": "music",
        },
    }


@app.get("/api/story_music/{filename}")
async def serve_story_music(filename: str):
    safe = os.path.basename(filename)
    for mdir in _get_story_music_dirs():
        p = os.path.join(mdir, safe)
        if os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            mt = _AUDIO_MIME_MAP.get(ext, "audio/mpeg")
            return FileResponse(p, media_type=mt, headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Song not found")


# ==============================================================================
# MESSENGER / FACEBOOK-STYLE 24H NOTES ("ADD THINK") ENDPOINTS
# ==============================================================================
class NoteUpsertReq(BaseModel):
    user_id: str
    text_content: Optional[str] = ""
    music_url: Optional[str] = ""
    music_title: Optional[str] = ""
    music_artist: Optional[str] = ""
    privacy: Optional[str] = "friends"


class NoteReplyReq(BaseModel):
    sender_id: str
    target_user_id: str
    reply_text: str


@app.get("/api/notes")
async def list_notes(user_id: str):
    uid = user_id.strip().upper()
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        f_rows = conn.execute(
            "SELECT friend_id AS fid FROM friends WHERE user_id = ? UNION SELECT user_id AS fid FROM friends WHERE friend_id = ?",
            (uid, uid),
        ).fetchall()
        friend_ids = {r["fid"] for r in f_rows}

        rows = conn.execute(
            """
            SELECT n.*, u.username, u.avatar_url
            FROM user_notes n
            LEFT JOIN users u ON u.user_id = n.user_id
            WHERE n.expires_at > ?
            ORDER BY n.created_at DESC
            """,
            (now,),
        ).fetchall()

        notes = []
        my_note = None
        for r in rows:
            author = r["user_id"]
            privacy = (r["privacy"] or "friends").lower()
            is_mine = (author == uid)
            if not is_mine:
                i_blk, p_blk = _is_blocked_pair(conn, uid, author)
                if i_blk or p_blk:
                    continue
                if privacy == "friends" and (author not in friend_ids and uid != "ADMIN"):
                    continue
            item = {
                "user_id": author,
                "username": r["username"] or author,
                "avatar_url": r["avatar_url"] or "",
                "text_content": r["text_content"] or "",
                "music_url": r["music_url"] or "",
                "music_title": r["music_title"] or "",
                "music_artist": r["music_artist"] or "",
                "privacy": privacy,
                "created_at": r["created_at"],
                "expires_at": r["expires_at"],
                "time_ago": _story_time_ago(r["created_at"]),
                "is_mine": is_mine,
            }
            if is_mine:
                my_note = item
            else:
                notes.append(item)
        conn.close()
    return {"ok": True, "my_note": my_note, "notes": notes}


@app.post("/api/notes")
async def upsert_note(req: NoteUpsertReq):
    uid = req.user_id.strip().upper()
    txt = (req.text_content or "").strip()[:120]
    m_url = (req.music_url or "").strip()[:300]
    m_title = (req.music_title or "").strip()[:120]
    m_artist = (req.music_artist or "").strip()[:120]
    privacy = (req.privacy or "friends").strip().lower()
    if privacy not in ("friends", "public"):
        privacy = "friends"
    if not txt and not m_url:
        raise HTTPException(status_code=400, detail="Please type a thought or attach a song.")

    now_dt = _now_dt()
    created_at = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    expires_at = (now_dt + datetime.timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    with _db_lock:
        conn = _get_conn()
        u_row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not u_row:
            conn.close()
            raise HTTPException(status_code=404, detail="User not found.")
        conn.execute(
            """
            INSERT INTO user_notes (user_id, text_content, music_url, music_title, music_artist, privacy, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                text_content = excluded.text_content,
                music_url = excluded.music_url,
                music_title = excluded.music_title,
                music_artist = excluded.music_artist,
                privacy = excluded.privacy,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at
            """,
            (uid, txt, m_url, m_title, m_artist, privacy, created_at, expires_at),
        )
        f_rows = conn.execute(
            "SELECT friend_id AS fid FROM friends WHERE user_id = ? UNION SELECT user_id AS fid FROM friends WHERE friend_id = ?",
            (uid, uid),
        ).fetchall()
        friend_ids = {r["fid"] for r in f_rows}
        conn.commit()
        conn.close()

    ev = {"event": "notes_updated", "user_id": uid}
    if privacy == "public":
        await manager.broadcast_all(ev)
    else:
        for fid in friend_ids | {uid, "ADMIN"}:
            await manager.send_to_user(fid, ev)
    return {"ok": True, "created_at": created_at, "expires_at": expires_at}


@app.delete("/api/notes/{user_id}")
async def delete_note(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        conn.execute("DELETE FROM user_notes WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
    await manager.broadcast_all({"event": "notes_updated", "user_id": uid})
    return {"ok": True}


@app.post("/api/notes/reply")
async def reply_to_note(req: NoteReplyReq):
    uid = req.sender_id.strip().upper()
    author = req.target_user_id.strip().upper()
    txt = (req.reply_text or "").strip()[:2000]
    if not txt:
        raise HTTPException(status_code=400, detail="Reply text cannot be empty.")
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        i_blk, p_blk = _is_blocked_pair(conn, uid, author)
        if i_blk or p_blk:
            conn.close()
            raise HTTPException(status_code=403, detail="Cannot reply: chat is blocked.")
        n_row = conn.execute("SELECT text_content, music_title FROM user_notes WHERE user_id = ?", (author,)).fetchone()
        preview = ""
        if n_row:
            preview = (n_row["text_content"] or "").strip() or (f"🎵 {n_row['music_title']}" if n_row["music_title"] else "Thought")
        preview = (preview or "Thought")[:60]
        full_content = f"💭 Replied to Note ({preview}):\n{txt}"
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, created_at)
            VALUES (?, 'user', ?, 'text', ?, '', '', ?)
            """,
            (uid, author, full_content, now),
        )
        msg_id = cur.lastrowid
        cur.execute("INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)", (uid, author, now))
        cur.execute("INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)", (author, uid, now))
        cur.execute(
            "UPDATE chat_prefs SET hidden = 0 WHERE target_type = 'user' AND ((user_id = ? AND target_id = ?) OR (user_id = ? AND target_id = ?))",
            (uid, author, author, uid),
        )
        s_user = cur.execute("SELECT username, avatar_url FROM users WHERE user_id = ?", (uid,)).fetchone()
        sender_name = s_user["username"] if s_user else uid
        sender_avatar = (s_user["avatar_url"] or "") if s_user else ""
        conn.commit()
        conn.close()

    msg_payload = {
        "event": "new_message",
        "message": {
            "id": msg_id,
            "sender_id": uid,
            "sender_name": sender_name,
            "sender_avatar": sender_avatar,
            "target_type": "user",
            "target_id": author,
            "msg_type": "text",
            "content": full_content,
            "file_url": "",
            "file_name": "",
            "album_id": "",
            "transcript": "",
            "seen_by": [],
            "created_at": now,
            "time_short": _time_short(now),
        },
    }
    for r_uid in {uid, author}:
        await manager.send_to_user(r_uid, msg_payload)
    if author != uid and not _is_chat_muted_db(author, "user", uid):
        asyncio.create_task(_push_to_user_offline(author, sender_name, full_content[:120], uid, "user", uid))
    return {"ok": True, "message_id": msg_id}


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    orig_name = os.path.basename(file.filename or "file.bin")
    safe_name = f"{uuid.uuid4().hex[:10]}_{orig_name}"
    dest = os.path.join(UPLOAD_DIR, safe_name)
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)

    # Normalize uploaded mobile/legacy video (.mov/.3gp/.mkv/.avi/.mp4) to fast-start H.264 MP4 when ffmpeg is present
    ext = os.path.splitext(safe_name)[1].lower()
    if ext in (".mov", ".3gp", ".avi", ".mkv", ".m4v", ".mp4"):
        ff = shutil.which("ffmpeg")
        if ff and os.path.getsize(dest) <= 50 * 1024 * 1024:
            def _norm_vid():
                import subprocess
                mp4_name = os.path.splitext(safe_name)[0] + ".mp4"
                mp4_tmp = os.path.join(UPLOAD_DIR, mp4_name + ".tmp.mp4")
                if ext == ".mp4":
                    cmd = [ff, "-y", "-i", dest, "-c", "copy", "-movflags", "+faststart", mp4_tmp]
                else:
                    cmd = [
                        ff, "-y", "-i", dest,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", mp4_tmp
                    ]
                r = subprocess.run(cmd, capture_output=True, timeout=45)
                if r.returncode == 0 and os.path.exists(mp4_tmp) and os.path.getsize(mp4_tmp) > 100:
                    os.replace(mp4_tmp, os.path.join(UPLOAD_DIR, mp4_name))
                    if ext != ".mp4" and os.path.exists(dest):
                        os.remove(dest)
                    return mp4_name
                if os.path.exists(mp4_tmp):
                    os.remove(mp4_tmp)
                return safe_name
            try:
                safe_name = await asyncio.to_thread(_norm_vid)
                dest = os.path.join(UPLOAD_DIR, safe_name)
                if not orig_name.lower().endswith(".mp4") and safe_name.lower().endswith(".mp4"):
                    orig_name = os.path.splitext(orig_name)[0] + ".mp4"
            except Exception:
                pass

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


def _get_wallpaper_dirs():
    candidates = []
    for folder_name in ("Backgound Chat", "Background Chat"):
        for base in (DATA_DIR, BASE_DIR, _BUNDLE_DIR):
            d = os.path.join(base, folder_name)
            if d not in candidates and os.path.isdir(d):
                candidates.append(d)
    return candidates


@app.get("/api/wallpapers")
async def list_chat_wallpapers():
    seen = {}
    media_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".mov", ".m4v"}
    vid_exts = {".mp4", ".webm", ".mov", ".m4v"}
    for wdir in _get_wallpaper_dirs():
        try:
            for fn in os.listdir(wdir):
                p = os.path.join(wdir, fn)
                if not os.path.isfile(p):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if ext in media_exts and fn not in seen:
                    seen[fn] = (p, ext)
        except Exception:
            pass
    items = []
    for fn, (fp, ext) in sorted(seen.items(), key=lambda kv: kv[0].lower()):
        kind = "video" if ext in vid_exts else ("gif" if ext == ".gif" else "image")
        items.append({
            "file": fn,
            "name": os.path.splitext(fn)[0].strip(),
            "kind": kind,
            "url": f"/api/wallpapers/{urllib.parse.quote(fn)}",
        })
    return {"ok": True, "wallpapers": items}


@app.get("/api/wallpapers/{filename}")
async def serve_chat_wallpaper(filename: str, thumb: int = 0, orig: int = 0):
    safe = os.path.basename(filename)
    ext_lower = os.path.splitext(safe)[1].lower()
    is_anim = ext_lower in {".gif", ".mp4", ".webm", ".mov", ".m4v"}
    base_jpg = os.path.splitext(safe)[0] + ".jpg"
    for wdir in _get_wallpaper_dirs():
        if thumb and not is_anim:
            tp = os.path.join(wdir, "thumbs", base_jpg)
            if os.path.isfile(tp):
                return FileResponse(tp, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
        if not orig and not is_anim:
            hp = os.path.join(wdir, "hd", base_jpg)
            if os.path.isfile(hp):
                return FileResponse(hp, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
        p = os.path.join(wdir, safe)
        if os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            mt = _MEDIA_MIME_MAP.get(ext, "image/jpeg")
            return FileResponse(p, media_type=mt, headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Wallpaper not found")


class TranslateTextReq(BaseModel):
    text: str
    target_lang: str = "km"


def _sync_free_translate(text: str, target_lang: str) -> str:
    url = (
        "https://translate.googleapis.com/translate_a/single"
        f"?client=gtx&sl=auto&tl={urllib.parse.quote(target_lang)}&dt=t&q={urllib.parse.quote(text[:4500])}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if isinstance(data, list) and data and isinstance(data[0], list):
        return "".join(str(seg[0] or "") for seg in data[0] if isinstance(seg, list) and seg).strip()
    return ""


@app.post("/api/translate")
async def api_translate_text(req: TranslateTextReq):
    txt = (req.text or "").strip()
    tl = (req.target_lang or "km").strip()
    if not txt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    try:
        translated = await asyncio.to_thread(_sync_free_translate, txt, tl)
        if not translated:
            raise RuntimeError("Empty translation")
        return {"ok": True, "translated": translated, "target_lang": tl}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Translate failed: {e}")


class FreeImageGenReq(BaseModel):
    prompt: str
    width: int = 768
    height: int = 768
    seed: int = 0


def _sync_free_ai_image(prompt: str, width: int, height: int, seed: int):
    import random, re
    clean = re.sub(r"[*#>`]+", " ", str(prompt or "")).strip()
    clean = re.sub(r"\s+", " ", clean)[:650]
    if not clean:
        raise RuntimeError("Empty prompt")
    w = max(384, min(1024, int(width or 768)))
    h = max(384, min(1024, int(height or 768)))
    sd = int(seed) if seed else random.randint(1, 9999999)
    url = f"https://image.pollinations.ai/prompt/{urllib.parse.quote(clean)}?width={w}&height={h}&nologo=true&seed={sd}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        ct = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
        data = resp.read()
    if not ct.startswith("image/") or len(data) < 1000:
        raise RuntimeError("Image provider returned invalid data")
    b64 = base64.b64encode(data).decode("ascii")
    return {"ok": True, "mime": ct, "data_url": f"data:{ct};base64,{b64}", "prompt": clean}


@app.post("/api/ai_free_image")
async def api_ai_free_image(req: FreeImageGenReq):
    try:
        return await asyncio.to_thread(_sync_free_ai_image, req.prompt, req.width, req.height, req.seed)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Free Image AI failed: {e}")


class HFImageGenReq(BaseModel):
    prompt: str
    api_key: str
    model: str = "black-forest-labs/FLUX.1-schnell"


def _sync_hf_ai_image(prompt: str, api_key: str, model: str):
    import re
    clean = re.sub(r"[*#>`]+", " ", str(prompt or "")).strip()
    clean = re.sub(r"\s+", " ", clean)[:800]
    mdl = (model or "black-forest-labs/FLUX.1-schnell").strip()
    if not clean or not api_key:
        raise RuntimeError("Missing prompt or Hugging Face token")
    endpoints = [
        f"https://router.huggingface.co/hf-inference/models/{urllib.parse.quote(mdl, safe='/')}",
        f"https://api-inference.huggingface.co/models/{urllib.parse.quote(mdl, safe='/')}"
    ]
    payload = json.dumps({"inputs": clean}).encode("utf-8")
    last_err = "Hugging Face request failed"
    for url in endpoints:
        try:
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {api_key.strip()}",
                    "Content-Type": "application/json",
                    "User-Agent": "Mozilla/5.0"
                }
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                ct = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
                data = resp.read()
            if ct.startswith("image/") and len(data) > 1000:
                b64 = base64.b64encode(data).decode("ascii")
                return {"ok": True, "mime": ct, "data_url": f"data:{ct};base64,{b64}", "prompt": clean}
            last_err = f"Non-image response ({ct})"
        except urllib.error.HTTPError as he:
            body = ""
            try:
                body = he.read().decode("utf-8", errors="ignore")[:220]
            except Exception:
                pass
            last_err = f"HTTP {he.code}: {body or he.reason}"
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(last_err)


@app.post("/api/hf_image")
async def api_hf_image(req: HFImageGenReq):
    try:
        return await asyncio.to_thread(_sync_hf_ai_image, req.prompt, req.api_key, req.model)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Hugging Face Image failed: {e}")


def _get_video_effect_dirs():
    candidates = []
    for folder_name in ("Video Effects", "video_effects"):
        for base in (DATA_DIR, BASE_DIR, _BUNDLE_DIR):
            d = os.path.join(base, folder_name)
            if d not in candidates and os.path.isdir(d):
                candidates.append(d)
    return candidates


@app.get("/api/video_effects")
async def list_video_effects():
    seen = {}
    vid_exts = {".mp4", ".webm", ".mov", ".m4v", ".gif"}
    for vdir in _get_video_effect_dirs():
        try:
            for fn in os.listdir(vdir):
                p = os.path.join(vdir, fn)
                if os.path.isfile(p) and os.path.splitext(fn)[1].lower() in vid_exts and fn not in seen:
                    seen[fn] = p
        except Exception:
            pass
    items = []
    for fn in sorted(seen.keys(), key=str.lower):
        stem = os.path.splitext(fn)[0].replace("_", " ").replace("-", " ").strip()
        items.append({
            "id": fn,
            "file": fn,
            "name": stem or fn,
            "url": f"/api/video_effects/{urllib.parse.quote(fn)}",
        })
    return {"ok": True, "effects": items}


@app.get("/api/video_effects/{filename}")
async def serve_video_effect(filename: str):
    safe = os.path.basename(filename)
    for vdir in _get_video_effect_dirs():
        p = os.path.join(vdir, safe)
        if os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            mt = _MEDIA_MIME_MAP.get(ext, "video/mp4")
            return FileResponse(p, media_type=mt, headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Video effect not found")


def _get_gimp_asset_dirs(subdir: str) -> list:
    candidates = []
    for base in (DATA_DIR, BASE_DIR, _BUNDLE_DIR):
        d = os.path.join(base, "icon", subdir)
        if d not in candidates and os.path.isdir(d):
            candidates.append(d)
    return candidates


def _read_gimp_json(subdir: str, filename: str):
    for d in _get_gimp_asset_dirs(subdir):
        p = os.path.join(d, filename)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
    return []


@app.get("/api/gimp_patterns")
async def list_gimp_patterns():
    patterns = _read_gimp_json("gimp_patterns", "manifest.json")
    gradients = _read_gimp_json("gimp_patterns", "gradients.json")
    palettes = _read_gimp_json("gimp_patterns", "palettes.json")
    return {"ok": True, "patterns": patterns, "gradients": gradients, "palettes": palettes}


@app.get("/api/gimp_patterns/{filename}")
async def serve_gimp_pattern(filename: str):
    safe = os.path.basename(filename)
    if not safe.lower().endswith(".png"):
        raise HTTPException(status_code=404, detail="Pattern not found")
    for d in _get_gimp_asset_dirs("gimp_patterns"):
        p = os.path.join(d, safe)
        if os.path.isfile(p):
            return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Pattern not found")


@app.get("/api/gimp_brushes")
async def list_gimp_brushes():
    brushes = _read_gimp_json("gimp_brushes", "manifest.json")
    return {"ok": True, "brushes": brushes}


@app.get("/api/gimp_brushes/{filename}")
async def serve_gimp_brush(filename: str):
    safe = os.path.basename(filename)
    if not safe.lower().endswith(".png"):
        raise HTTPException(status_code=404, detail="Brush not found")
    for d in _get_gimp_asset_dirs("gimp_brushes"):
        p = os.path.join(d, safe)
        if os.path.isfile(p):
            return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Brush not found")


_MEDIA_MIME_MAP = {
    **_AUDIO_MIME_MAP,
    ".gif": "image/gif",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".heic": "image/heic",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".3gp": "video/3gpp",
    ".mkv": "video/x-matroska",
}


@app.get("/uploads/{filename}")
async def serve_upload(filename: str):
    safe = os.path.basename(filename)
    path = os.path.join(UPLOAD_DIR, safe)
    if not os.path.exists(path) and supabase_sync and supabase_sync.is_enabled():
        supabase_sync.ensure_media_local(safe, path)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(path)[1].lower()
    mt = _MEDIA_MIME_MAP.get(ext)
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
    ws_ua = ws.headers.get("user-agent", "")
    ws_dev, ws_plat = _parse_user_agent(ws_ua)
    if ws_ip:
        _record_user_ip(uid, ws_ip)
    _record_user_session(uid, ws_ip, ws_ua, source="websocket")

    await manager.connect(
        uid,
        ws,
        meta={
            "ip": ws_ip,
            "user_agent": ws_ua[:240],
            "device_label": ws_dev,
            "platform": ws_plat,
            "connected_at": _now_str(),
        },
    )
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
                    with _db_lock:
                        conn = _get_conn()
                        i_blk, peer_blk = _is_blocked_pair(conn, uid, t_id)
                        conn.close()
                    if i_blk or peer_blk:
                        await manager.send_to_user(
                            uid,
                            {
                                "event": "call_rejected",
                                "from_id": t_id,
                                "room_id": room_id,
                                "reason": "Cannot call: you blocked this user." if i_blk else "Cannot call: this user has blocked you.",
                                "reason_code": "busy",
                            },
                        )
                        continue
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

            if action in ("group_call_start", "group_call_join", "group_call_leave", "group_call_end", "group_call_cam"):
                gid = str(data.get("group_id", "")).strip().upper()
                c_type = str(data.get("call_type", "video"))
                rid_arg = str(data.get("room_id", "")).strip()
                if not gid:
                    continue
                if action == "group_call_start":
                    await _start_or_join_group_call(uid, gid, c_type, ring_others=True)
                elif action == "group_call_join":
                    await _start_or_join_group_call(
                        uid,
                        gid,
                        c_type,
                        ring_others=False,
                        cam_on=bool(data.get("cam_on", c_type == "video")),
                        create_if_missing=False,
                        expected_room_id=rid_arg,
                    )
                elif action in ("group_call_leave", "group_call_end"):
                    await _leave_group_call(
                        uid,
                        gid,
                        end_all=(action == "group_call_end" and bool(data.get("end_all", False))),
                        room_id=rid_arg,
                    )
                elif action == "group_call_cam":
                    gc = _active_group_calls.get(gid)
                    if gc and uid in gc["participants"]:
                        gc["participants"][uid]["cam_on"] = bool(data.get("cam_on", False))
                        await _broadcast_group_call_state(gid)
                continue

            if action == "chat_activity":
                t_type = str(data.get("target_type", "user")).strip().lower()
                t_id = str(data.get("target_id", "")).strip().upper()
                act = str(data.get("activity", "idle")).strip().lower()
                if act not in ("typing", "recording_voice", "idle") or not t_id:
                    continue
                with _db_lock:
                    conn = _get_conn()
                    s_row = conn.execute("SELECT username FROM users WHERE user_id = ?", (uid,)).fetchone()
                    s_name = (s_row["username"] or uid) if s_row else uid
                    recipients = []
                    if t_type == "group":
                        mrows = conn.execute(
                            "SELECT user_id FROM group_members WHERE group_id = ? AND user_id != ?",
                            (t_id, uid),
                        ).fetchall()
                        recipients = [mr["user_id"] for mr in mrows]
                    elif t_type == "user" and t_id != uid:
                        i_blk, peer_blk = _is_blocked_pair(conn, uid, t_id)
                        if not i_blk and not peer_blk:
                            recipients = [t_id]
                    conn.close()
                payload_act = {
                    "event": "chat_activity",
                    "target_type": t_type,
                    "target_id": t_id if t_type == "group" else uid,
                    "from_id": uid,
                    "from_name": s_name,
                    "activity": act,
                }
                for r_uid in recipients:
                    await manager.send_to_user(r_uid, payload_act)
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
                transcript = str(data.get("transcript", "") or "").strip()[:2000]
                try:
                    live_minutes = max(0, min(480, int(data.get("live_minutes") or 0)))
                except Exception:
                    live_minutes = 0
                if not t_id:
                    continue

                now_dt = _now_dt()
                now = now_dt.strftime("%Y-%m-%d %H:%M:%S")
                live_until = (now_dt + datetime.timedelta(minutes=live_minutes)).strftime("%Y-%m-%d %H:%M:%S") if (msg_type == "location" and live_minutes > 0) else ""
                blocked_reason = ""
                with _db_lock:
                    conn = _get_conn()
                    if t_type == "user" and t_id != uid:
                        i_blk, peer_blk = _is_blocked_pair(conn, uid, t_id)
                        if i_blk:
                            blocked_reason = "You blocked this user. Unblock to send messages."
                        elif peer_blk:
                            blocked_reason = "Cannot send message: this user has blocked you."
                    elif t_type == "group":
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
                        INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, album_id, transcript, live_until, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (uid, t_type, t_id, msg_type, content, file_url, file_name, album_id, transcript, live_until, now),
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
                        "transcript": transcript,
                        "live_until": live_until,
                        "reactions": [],
                        "seen_by": [],
                        "created_at": now,
                        "time_short": _time_short(now),
                    },
                }
                for r_uid in recipients:
                    await manager.send_to_user(r_uid, msg_payload)
                asyncio.create_task(_maybe_handle_bot_incoming(uid, sender_name, t_type, t_id, msg_id, msg_type, content))
                if msg_type == "voice" and file_url and not transcript:
                    asyncio.create_task(_bg_transcribe_voice_message(msg_id, file_url, set(recipients)))
                for r_uid in recipients:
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


async def _broadcast_group_call_state(gid: str, extra_uids=None, ended_room_id: str = "", ended_by: str = "", ended_by_name: str = ""):
    _, member_ids = _get_group_meta_and_members(gid)
    gc = _active_group_calls.get(gid)
    recipients = set(member_ids) | {"ADMIN"}
    if gc:
        recipients.update(gc.get("participants", {}).keys())
        if gc.get("started_by"):
            recipients.add(gc["started_by"])
    if extra_uids:
        recipients.update(u for u in extra_uids if u)
    payload = {
        "event": "group_call_update" if gc else "group_call_ended",
        "group_id": gid,
        "room_id": gc.get("room_id", "") if gc else ended_room_id,
        "ended_by": "" if gc else ended_by,
        "ended_by_name": "" if gc else ended_by_name,
        "call": _serialize_group_call(gc) if gc else None,
    }
    for muid in recipients:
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
        "time_short": _time_short(now),
        "seen_by": [sender_id],
    }
    _, member_ids = _get_group_meta_and_members(gid)
    for muid in member_ids:
        await manager.send_to_user(muid, {"event": "new_message", "message": msg_obj})


async def _start_or_join_group_call(
    uid: str,
    gid: str,
    call_type: str = "video",
    ring_others: bool = False,
    cam_on: bool = None,
    create_if_missing: bool = True,
    expected_room_id: str = "",
):
    gmeta, member_ids = _get_group_meta_and_members(gid)
    if not gmeta:
        return
    if uid not in member_ids and uid != "ADMIN":
        return
    existing_gc = _active_group_calls.get(gid)
    if not create_if_missing:
        if not existing_gc or (expected_room_id and existing_gc.get("room_id") != expected_room_id):
            await manager.send_to_user(
                uid,
                {
                    "event": "group_call_ended",
                    "group_id": gid,
                    "room_id": expected_room_id,
                    "call": None,
                },
            )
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


def _is_group_call_admin(gid: str, uid: str, gc: Optional[dict] = None) -> bool:
    uid_u = (uid or "").strip().upper()
    if not uid_u:
        return False
    if uid_u == "ADMIN":
        return True
    with _db_lock:
        conn = _get_conn()
        rinfo = _get_group_role_and_perms(conn, gid, uid_u)
        conn.close()
    return bool(rinfo and rinfo.get("is_admin"))


async def _end_group_call_for_all(gid: str, ended_by: str = "", room_id: str = "") -> bool:
    gc = _active_group_calls.get(gid)
    if not gc:
        return False
    if room_id and gc.get("room_id") != room_id:
        return False
    ended = _active_group_calls.pop(gid, None)
    if not ended:
        return False

    ended_room = ended.get("room_id", "")
    extra_uids = set(ended.get("participants", {}).keys()) | {ended.get("started_by", ""), "ADMIN"}
    ended_by_u = (ended_by or "").strip().upper()
    ended_by_name = _get_user_brief(ended_by_u)["username"] if ended_by_u else ""

    await _broadcast_group_call_state(
        gid,
        extra_uids=extra_uids,
        ended_room_id=ended_room,
        ended_by=ended_by_u,
        ended_by_name=ended_by_name,
    )

    # Cancel any pending mobile push ring notifications for members who had not joined yet
    _, member_ids = _get_group_meta_and_members(gid)
    joined_ids = set(ended.get("participants", {}).keys())
    for muid in member_ids:
        if muid not in joined_ids and muid != ended_by_u and _get_user_push_subs(muid):
            _push_notify_user(
                muid,
                {
                    "title": f"📵 {ended.get('group_name', gid)}",
                    "body": "Group call ended",
                    "tag": f"grpcall_{ended_room}_end",
                    "room_id": ended_room,
                    "group_id": gid,
                    "call_cancelled": True,
                },
                ttl=60,
                urgency="high",
            )

    # Force-close any lingering binary call media sockets in this room
    room_sockets = _call_rooms.pop(ended_room, None)
    if room_sockets:
        for p_ws in list(room_sockets):
            try:
                await p_ws.close()
            except Exception:
                pass

    await _log_group_call_history(ended)
    return True


async def _leave_group_call(uid: str, gid: str, end_all: bool = False, room_id: str = ""):
    gc = _active_group_calls.get(gid)
    if not gc:
        return
    if room_id and gc.get("room_id") != room_id:
        return
    uid_u = (uid or "").strip().upper()
    if end_all or _is_group_call_admin(gid, uid_u, gc):
        await _end_group_call_for_all(gid, ended_by=uid_u, room_id=room_id)
        return
    if uid_u in gc["participants"]:
        gc["participants"].pop(uid_u, None)
    if not gc["participants"]:
        await _end_group_call_for_all(gid, ended_by=uid_u, room_id=room_id)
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


@app.post("/api/groups/{group_id}/call/end")
async def http_end_group_call(group_id: str, req: GroupCallEndHttpReq):
    gid = group_id.strip().upper()
    uid = req.user_id.strip().upper()
    await _leave_group_call(uid, gid, end_all=bool(req.end_all), room_id=(req.room_id or "").strip())
    return {
        "ok": True,
        "active": gid in _active_group_calls,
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
                    await _leave_group_call(uid, gid_clean, room_id=room_id)


# ==============================================================================
# TELEGRAM-COMPATIBLE BOT API PLATFORM (TOKENS, WEBHOOKS, COMMANDS, BUTTONS)
# ==============================================================================
def _parse_reply_markup_safe(raw):
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _parse_bot_json_list(raw) -> list:
    if isinstance(raw, list):
        return raw
    try:
        obj = json.loads(raw or "[]")
        return obj if isinstance(obj, list) else []
    except Exception:
        return []


def _get_bot_by_token(token: str):
    tok = (token or "").strip()
    if not tok:
        return None
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM bots WHERE token = ?", (tok,)).fetchone()
        conn.close()
        return dict(row) if row else None


def _get_bot_by_id(bot_id: str):
    bid = (bot_id or "").strip().upper()
    if not bid:
        return None
    with _db_lock:
        conn = _get_conn()
        row = conn.execute("SELECT * FROM bots WHERE bot_id = ?", (bid,)).fetchone()
        conn.close()
        return dict(row) if row else None


async def _bot_send_message_db(
    bot_id: str,
    chat_id: str,
    text: str = "",
    msg_type: str = "text",
    file_url: str = "",
    file_name: str = "",
    reply_markup: Optional[dict] = None,
) -> dict:
    bid = bot_id.strip().upper()
    cid = str(chat_id or "").strip().upper()
    if not cid:
        raise HTTPException(status_code=400, detail="chat_id is required")
    t_type = "group" if cid.startswith("GRP-") else "user"
    rm_json = json.dumps(reply_markup, ensure_ascii=False) if isinstance(reply_markup, dict) else ""
    now_dt = _now_dt()
    now = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        b_user = cur.execute("SELECT username, avatar_url FROM users WHERE user_id = ?", (bid,)).fetchone()
        sender_name = b_user["username"] if b_user else bid
        sender_avatar = (b_user["avatar_url"] or "") if b_user else ""
        cur.execute(
            """
            INSERT INTO messages (sender_id, target_type, target_id, msg_type, content, file_url, file_name, reply_markup, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (bid, t_type, cid, msg_type, text, file_url, file_name, rm_json, now),
        )
        msg_id = cur.lastrowid
        if t_type == "user":
            cur.execute("INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)", (bid, cid, now))
            cur.execute("INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)", (cid, bid, now))
            cur.execute(
                "UPDATE chat_prefs SET hidden = 0 WHERE target_type = 'user' AND ((user_id = ? AND target_id = ?) OR (user_id = ? AND target_id = ?))",
                (bid, cid, cid, bid),
            )
            recipients = {bid, cid}
        else:
            m_rows = cur.execute("SELECT user_id FROM group_members WHERE group_id = ?", (cid,)).fetchall()
            recipients = {r["user_id"] for r in m_rows}
            recipients.add(bid)
        conn.commit()
        conn.close()

    msg_obj = {
        "id": msg_id,
        "message_id": msg_id,
        "sender_id": bid,
        "sender_name": sender_name,
        "sender_avatar": sender_avatar,
        "target_type": t_type,
        "target_id": cid,
        "msg_type": msg_type,
        "content": text,
        "file_url": file_url,
        "file_name": file_name,
        "album_id": "",
        "transcript": "",
        "live_until": "",
        "reply_markup": reply_markup if isinstance(reply_markup, dict) else None,
        "reactions": [],
        "seen_by": [],
        "created_at": now,
        "time_short": _time_short(now),
    }
    payload = {"event": "new_message", "message": msg_obj}
    for r_uid in recipients:
        await manager.send_to_user(r_uid, payload)
    for r_uid in recipients:
        if r_uid != bid:
            peer_pref_id = cid if t_type == "group" else bid
            if not _is_chat_muted_db(r_uid, t_type, peer_pref_id):
                p_body = (text or file_name or "New message")[:140]
                _push_notify_user(
                    r_uid,
                    {
                        "title": f"🤖 {sender_name}",
                        "body": p_body,
                        "tag": f"chat_{t_type}_{peer_pref_id}",
                        "sender_id": bid,
                        "target_type": t_type,
                        "target_id": peer_pref_id,
                        "is_call": False,
                        "url": f"/?open_chat={t_type}:{urllib.parse.quote(peer_pref_id)}",
                    },
                    ttl=86400,
                    urgency="high",
                )
    return msg_obj


def _post_bot_webhook_sync(webhook_url: str, secret: str, update_payload: dict) -> dict:
    body = json.dumps(update_payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "SivMeyChat-BotAPI/1.0"}
    if secret:
        headers["X-Telegram-Bot-Api-Secret-Token"] = secret
    req = urllib.request.Request(webhook_url, data=body, headers=headers, method="POST")
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read().decode("utf-8", "ignore")
        elapsed = round((time.time() - t0) * 1000, 1)
        return {"status": resp.status, "ms": elapsed, "body": raw}


async def _dispatch_bot_update(bot_row: dict, update_body: dict, chat_id_for_reply: str, trigger_text: str = ""):
    bid = bot_row["bot_id"]
    now = _now_str()
    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO bot_updates (bot_id, payload_json, consumed, created_at) VALUES (?, ?, 0, ?)",
            (bid, json.dumps(update_body, ensure_ascii=False), now),
        )
        upd_id = cur.lastrowid
        conn.commit()
        conn.close()

    full_update = {"update_id": upd_id, **update_body}
    with _db_lock:
        conn = _get_conn()
        conn.execute("UPDATE bot_updates SET payload_json = ? WHERE update_id = ?", (json.dumps(full_update, ensure_ascii=False), upd_id))
        conn.commit()
        conn.close()

    replied_via_webhook = False
    wh_url = (bot_row.get("webhook_url") or "").strip()
    if wh_url.startswith(("http://", "https://")):
        try:
            wh_res = await asyncio.to_thread(_post_bot_webhook_sync, wh_url, bot_row.get("webhook_secret") or "", full_update)
            try:
                resp_json = json.loads(wh_res.get("body") or "{}")
            except Exception:
                resp_json = {}
            if isinstance(resp_json, dict) and (resp_json.get("text") or resp_json.get("reply_markup")):
                target_c = str(resp_json.get("chat_id") or chat_id_for_reply)
                await _bot_send_message_db(
                    bid,
                    target_c,
                    str(resp_json.get("text") or ""),
                    str(resp_json.get("msg_type") or "text"),
                    str(resp_json.get("file_url") or ""),
                    str(resp_json.get("file_name") or ""),
                    resp_json.get("reply_markup") if isinstance(resp_json.get("reply_markup"), dict) else None,
                )
                replied_via_webhook = True
        except Exception:
            pass

    if not replied_via_webhook and trigger_text is not None:
        rules = _parse_bot_json_list(bot_row.get("auto_replies_json"))
        t_low = trigger_text.strip().lower()
        matched_rule = None
        contains_rule = None
        fallback_rule = None
        for r in rules:
            if not isinstance(r, dict):
                continue
            trig = str(r.get("trigger") or "").strip().lower()
            if not trig:
                continue
            if trig == "*":
                fallback_rule = r
            elif t_low == trig or (trig.startswith("/") and t_low.startswith(trig + " ")):
                matched_rule = r
                break
            elif not trig.startswith("/") and contains_rule is None and trig in t_low:
                contains_rule = r
        chosen = matched_rule or contains_rule or fallback_rule
        if chosen and (chosen.get("reply") or chosen.get("reply_markup")):
            rm = chosen.get("reply_markup") if isinstance(chosen.get("reply_markup"), dict) else None
            await _bot_send_message_db(bid, chat_id_for_reply, str(chosen.get("reply") or ""), "text", "", "", rm)


async def _maybe_handle_bot_incoming(uid: str, sender_name: str, t_type: str, t_id: str, msg_id: int, msg_type: str, content: str):
    target_bots = []
    with _db_lock:
        conn = _get_conn()
        sender_u = conn.execute("SELECT role FROM users WHERE user_id = ?", (uid,)).fetchone()
        if sender_u and (sender_u["role"] or "").lower() == "bot":
            conn.close()
            return
        if t_type == "user":
            b = conn.execute("SELECT * FROM bots WHERE bot_id = ?", (t_id,)).fetchone()
            if b:
                target_bots.append(dict(b))
        elif t_type == "group":
            txt_s = (content or "").strip()
            has_prefix = txt_s.startswith("/") or "@" in txt_s
            rows = conn.execute(
                """
                SELECT b.* FROM bots b
                JOIN group_members gm ON gm.user_id = b.bot_id
                WHERE gm.group_id = ?
                """,
                (t_id,),
            ).fetchall()
            for r in rows:
                rd = dict(r)
                grp_all = rd.get("group_all_messages")
                if (grp_all is None or bool(grp_all)) or has_prefix:
                    target_bots.append(rd)
        conn.close()

    if not target_bots:
        return

    chat_obj = {"id": uid if t_type == "user" else t_id, "type": "private" if t_type == "user" else "group"}
    msg_upd = {
        "message": {
            "message_id": msg_id,
            "from": {"id": uid, "is_bot": False, "first_name": sender_name},
            "chat": chat_obj,
            "date": int(time.time()),
            "msg_type": msg_type,
            "text": content or "",
        }
    }
    chat_reply_target = uid if t_type == "user" else t_id
    for b in target_bots:
        await _dispatch_bot_update(b, msg_upd, chat_reply_target, content or "")


# --- Telegram-Compatible Bot API Endpoints (/bot/{token}/...) ---
@app.get("/bot/{token}/getMe")
async def bot_api_get_me(token: str):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    return {
        "ok": True,
        "result": {
            "id": b["bot_id"],
            "is_bot": True,
            "first_name": b["name"],
            "username": b["username"] or b["bot_id"],
            "bio": b["bio"] or "",
            "commands": _parse_bot_json_list(b.get("commands_json")),
        },
    }


@app.post("/bot/{token}/sendMessage")
async def bot_api_send_message(token: str, request: Request):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    body = await request.json()
    chat_id = str(body.get("chat_id") or "")
    text = str(body.get("text") or body.get("content") or "")
    msg_type = str(body.get("msg_type") or "text").lower()
    file_url = str(body.get("file_url") or "")
    file_name = str(body.get("file_name") or "")
    rm = body.get("reply_markup") if isinstance(body.get("reply_markup"), dict) else None
    if not text and not file_url:
        raise HTTPException(status_code=400, detail="Bad Request: message text is empty")
    res = await _bot_send_message_db(b["bot_id"], chat_id, text, msg_type, file_url, file_name, rm)
    return {"ok": True, "result": res}


@app.post("/bot/{token}/sendPhoto")
async def bot_api_send_photo(token: str, request: Request):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    body = await request.json()
    chat_id = str(body.get("chat_id") or "")
    photo = str(body.get("photo") or body.get("file_url") or "").strip()
    caption = str(body.get("caption") or "")
    rm = body.get("reply_markup") if isinstance(body.get("reply_markup"), dict) else None
    if not photo:
        raise HTTPException(status_code=400, detail="photo URL is required")
    res = await _bot_send_message_db(b["bot_id"], chat_id, caption, "image", photo, os.path.basename(photo.split("?")[0]) or "bot_photo.png", rm)
    return {"ok": True, "result": res}


@app.post("/bot/{token}/sendDocument")
async def bot_api_send_document(token: str, request: Request):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    body = await request.json()
    chat_id = str(body.get("chat_id") or "")
    doc = str(body.get("document") or body.get("file_url") or "").strip()
    caption = str(body.get("caption") or "")
    fname = str(body.get("file_name") or os.path.basename(doc.split("?")[0]) or "document.bin")
    rm = body.get("reply_markup") if isinstance(body.get("reply_markup"), dict) else None
    if not doc:
        raise HTTPException(status_code=400, detail="document URL is required")
    res = await _bot_send_message_db(b["bot_id"], chat_id, caption, "file", doc, fname, rm)
    return {"ok": True, "result": res}


@app.get("/bot/{token}/getUpdates")
async def bot_api_get_updates(token: str, offset: int = 0, limit: int = 50):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    lim = max(1, min(100, int(limit or 50)))
    with _db_lock:
        conn = _get_conn()
        if offset > 0:
            conn.execute("UPDATE bot_updates SET consumed = 1 WHERE bot_id = ? AND update_id < ?", (b["bot_id"], offset))
            conn.commit()
        rows = conn.execute(
            "SELECT update_id, payload_json FROM bot_updates WHERE bot_id = ? AND update_id >= ? AND consumed = 0 ORDER BY update_id ASC LIMIT ?",
            (b["bot_id"], offset, lim),
        ).fetchall()
        conn.close()
    updates = []
    for r in rows:
        try:
            updates.append(json.loads(r["payload_json"]))
        except Exception:
            pass
    return {"ok": True, "result": updates}


@app.post("/bot/{token}/setWebhook")
async def bot_api_set_webhook(token: str, request: Request):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    body = await request.json()
    url = str(body.get("url") or "").strip()
    sec = str(body.get("secret_token") or "").strip()
    if url and not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Webhook URL must start with http:// or https://")
    with _db_lock:
        conn = _get_conn()
        conn.execute("UPDATE bots SET webhook_url = ?, webhook_secret = ? WHERE bot_id = ?", (url, sec, b["bot_id"]))
        conn.commit()
        conn.close()
    return {"ok": True, "result": True, "description": "Webhook was set" if url else "Webhook was deleted"}


@app.post("/bot/{token}/deleteWebhook")
async def bot_api_delete_webhook(token: str):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    with _db_lock:
        conn = _get_conn()
        conn.execute("UPDATE bots SET webhook_url = '', webhook_secret = '' WHERE bot_id = ?", (b["bot_id"],))
        conn.commit()
        conn.close()
    return {"ok": True, "result": True, "description": "Webhook was deleted"}


@app.get("/bot/{token}/getWebhookInfo")
async def bot_api_get_webhook_info(token: str):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    with _db_lock:
        conn = _get_conn()
        pend = conn.execute("SELECT COUNT(*) FROM bot_updates WHERE bot_id = ? AND consumed = 0", (b["bot_id"],)).fetchone()[0]
        conn.close()
    return {
        "ok": True,
        "result": {
            "url": b["webhook_url"] or "",
            "has_custom_certificate": False,
            "pending_update_count": pend,
        },
    }


@app.post("/bot/{token}/setMyCommands")
async def bot_api_set_commands(token: str, request: Request):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    body = await request.json()
    cmds = body.get("commands") if isinstance(body.get("commands"), list) else []
    clean_cmds = [
        {"command": str(c.get("command") or "").lstrip("/").strip()[:32], "description": str(c.get("description") or "").strip()[:120]}
        for c in cmds if isinstance(c, dict) and c.get("command")
    ]
    with _db_lock:
        conn = _get_conn()
        conn.execute("UPDATE bots SET commands_json = ? WHERE bot_id = ?", (json.dumps(clean_cmds, ensure_ascii=False), b["bot_id"]))
        conn.commit()
        conn.close()
    return {"ok": True, "result": True}


@app.post("/bot/{token}/answerCallbackQuery")
async def bot_api_answer_callback(token: str, request: Request):
    b = _get_bot_by_token(token)
    if not b:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid bot token")
    body = await request.json()
    target_uid = str(body.get("user_id") or "").strip().upper()
    text = str(body.get("text") or "").strip()
    show_alert = bool(body.get("show_alert", False))
    if target_uid and text:
        await manager.send_to_user(target_uid, {"event": "bot_callback_toast", "bot_id": b["bot_id"], "text": text, "show_alert": show_alert})
    return {"ok": True, "result": True}


# --- Built-in BotFather / Bot Manager Web UI APIs (/api/bots/...) ---
class BotCreateReq(BaseModel):
    owner_id: str
    name: str
    username: str = ""
    bio: str = ""
    webhook_url: str = ""
    webhook_secret: str = ""
    commands: list = []
    auto_replies: list = []
    group_all_messages: bool = True


class BotUpdateReq(BaseModel):
    owner_id: str
    name: str = ""
    username: str = ""
    bio: str = ""
    webhook_url: str = ""
    webhook_secret: str = ""
    commands: Optional[list] = None
    auto_replies: Optional[list] = None
    group_all_messages: Optional[bool] = None
    rotate_token: bool = False


class BotCallbackReq(BaseModel):
    user_id: str
    bot_id: str
    message_id: int
    target_type: str = "user"
    target_id: str = ""
    callback_data: str = ""


def _bot_row_to_dict(r: dict) -> dict:
    return {
        "bot_id": r["bot_id"],
        "owner_id": r["owner_id"],
        "name": r["name"],
        "username": r["username"] or r["bot_id"],
        "bio": r["bio"] or "",
        "avatar_url": r["avatar_url"] or "",
        "token": r["token"],
        "webhook_url": r["webhook_url"] or "",
        "webhook_secret": r["webhook_secret"] or "",
        "commands": _parse_bot_json_list(r.get("commands_json")),
        "auto_replies": _parse_bot_json_list(r.get("auto_replies_json")),
        "group_all_messages": True if r.get("group_all_messages") is None else bool(r.get("group_all_messages")),
        "created_at": r["created_at"],
    }


@app.get("/api/bots/mine")
async def list_my_bots(user_id: str):
    uid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        if uid == "ADMIN":
            rows = conn.execute("SELECT * FROM bots ORDER BY created_at DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM bots WHERE owner_id = ? ORDER BY created_at DESC", (uid,)).fetchall()
        conn.close()
    return {"ok": True, "bots": [_bot_row_to_dict(dict(r)) for r in rows]}


@app.get("/api/bots/info/{bot_id}")
async def get_public_bot_info(bot_id: str):
    b = _get_bot_by_id(bot_id)
    if not b:
        raise HTTPException(status_code=404, detail="Bot not found")
    return {
        "ok": True,
        "bot_id": b["bot_id"],
        "name": b["name"],
        "username": b["username"] or b["bot_id"],
        "bio": b["bio"] or "",
        "avatar_url": b["avatar_url"] or "",
        "commands": _parse_bot_json_list(b.get("commands_json")),
    }


@app.post("/api/bots/create")
async def create_bot_endpoint(req: BotCreateReq):
    oid = req.owner_id.strip().upper()
    name = (req.name or "").strip()[:48]
    if not oid or not name:
        raise HTTPException(status_code=400, detail="Owner ID and Bot Name are required")
    wh_url = (req.webhook_url or "").strip()
    if wh_url and not wh_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Webhook URL must start with http:// or https://")

    now = _now_str()
    cmds_json = json.dumps(req.commands if isinstance(req.commands, list) else [], ensure_ascii=False)
    ar_json = json.dumps(req.auto_replies if isinstance(req.auto_replies, list) else [], ensure_ascii=False)
    uname = re.sub(r"[^a-zA-Z0-9_]", "", (req.username or "").strip())[:32]
    bio = (req.bio or "").strip()[:160]

    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        u_ok = cur.execute("SELECT 1 FROM users WHERE user_id = ?", (oid,)).fetchone()
        if not u_ok:
            conn.close()
            raise HTTPException(status_code=404, detail="Owner account not found")
        bot_id = ""
        for _ in range(40):
            cand = f"BOT{random.randint(10000, 99999)}"
            if not cur.execute("SELECT 1 FROM users WHERE user_id = ?", (cand,)).fetchone():
                bot_id = cand
                break
        if not bot_id:
            conn.close()
            raise HTTPException(status_code=500, detail="Could not allocate Bot ID")
        token = f"{bot_id}:{secrets.token_urlsafe(24)}"
        cur.execute(
            "INSERT INTO users (user_id, username, role, status, avatar_url, bio, created_at) VALUES (?, ?, 'bot', 'active', '', ?, ?)",
            (bot_id, name, bio, now),
        )
        cur.execute(
            """
            INSERT INTO bots (bot_id, owner_id, name, username, bio, avatar_url, token, webhook_url, webhook_secret, commands_json, auto_replies_json, group_all_messages, created_at)
            VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)
            """,
            (bot_id, oid, name, uname or bot_id.lower(), bio, token, wh_url, (req.webhook_secret or "").strip(), cmds_json, ar_json, 1 if req.group_all_messages else 0, now),
        )
        cur.execute("INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)", (oid, bot_id, now))
        cur.execute("INSERT OR IGNORE INTO friends (user_id, friend_id, created_at) VALUES (?, ?, ?)", (bot_id, oid, now))
        b_row = dict(cur.execute("SELECT * FROM bots WHERE bot_id = ?", (bot_id,)).fetchone())
        conn.commit()
        conn.close()

    return {"ok": True, "bot": _bot_row_to_dict(b_row)}


@app.post("/api/bots/{bot_id}/update")
async def update_bot_endpoint(bot_id: str, req: BotUpdateReq):
    bid = bot_id.strip().upper()
    oid = req.owner_id.strip().upper()
    wh_url = (req.webhook_url or "").strip()
    if wh_url and not wh_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Webhook URL must start with http:// or https://")

    with _db_lock:
        conn = _get_conn()
        cur = conn.cursor()
        b = cur.execute("SELECT * FROM bots WHERE bot_id = ?", (bid,)).fetchone()
        if not b:
            conn.close()
            raise HTTPException(status_code=404, detail="Bot not found")
        if b["owner_id"] != oid and oid != "ADMIN":
            conn.close()
            raise HTTPException(status_code=403, detail="Not bot owner")
        new_name = (req.name or "").strip()[:48] or b["name"]
        new_uname = re.sub(r"[^a-zA-Z0-9_]", "", (req.username or "").strip())[:32] or b["username"]
        new_bio = (req.bio if req.bio is not None else b["bio"]).strip()[:160]
        new_tok = f"{bid}:{secrets.token_urlsafe(24)}" if req.rotate_token else b["token"]
        cmds_json = json.dumps(req.commands, ensure_ascii=False) if req.commands is not None else b["commands_json"]
        ar_json = json.dumps(req.auto_replies, ensure_ascii=False) if req.auto_replies is not None else b["auto_replies_json"]
        prev_grp_all = 1 if ("group_all_messages" not in b.keys() or b["group_all_messages"] is None) else int(b["group_all_messages"])
        new_grp_all = prev_grp_all if req.group_all_messages is None else (1 if req.group_all_messages else 0)
        cur.execute(
            """
            UPDATE bots SET name=?, username=?, bio=?, token=?, webhook_url=?, webhook_secret=?, commands_json=?, auto_replies_json=?, group_all_messages=?
            WHERE bot_id = ?
            """,
            (new_name, new_uname, new_bio, new_tok, wh_url, (req.webhook_secret or "").strip(), cmds_json, ar_json, new_grp_all, bid),
        )
        cur.execute("UPDATE users SET username = ?, bio = ? WHERE user_id = ?", (new_name, new_bio, bid))
        updated = dict(cur.execute("SELECT * FROM bots WHERE bot_id = ?", (bid,)).fetchone())
        conn.commit()
        conn.close()
    return {"ok": True, "bot": _bot_row_to_dict(updated)}


@app.delete("/api/bots/{bot_id}")
async def delete_bot_endpoint(bot_id: str, user_id: str):
    bid = bot_id.strip().upper()
    oid = user_id.strip().upper()
    with _db_lock:
        conn = _get_conn()
        b = conn.execute("SELECT owner_id FROM bots WHERE bot_id = ?", (bid,)).fetchone()
        if not b:
            conn.close()
            raise HTTPException(status_code=404, detail="Bot not found")
        if b["owner_id"] != oid and oid != "ADMIN":
            conn.close()
            raise HTTPException(status_code=403, detail="Not bot owner")
        conn.execute("DELETE FROM bots WHERE bot_id = ?", (bid,))
        conn.execute("DELETE FROM bot_updates WHERE bot_id = ?", (bid,))
        conn.execute("DELETE FROM friends WHERE user_id = ? OR friend_id = ?", (bid, bid))
        conn.execute("DELETE FROM group_members WHERE user_id = ?", (bid,))
        conn.execute("DELETE FROM users WHERE user_id = ?", (bid,))
        conn.commit()
        conn.close()
    return {"ok": True}


@app.post("/api/bots/{bot_id}/test_webhook")
async def test_bot_webhook_endpoint(bot_id: str, user_id: str):
    b = _get_bot_by_id(bot_id)
    if not b:
        raise HTTPException(status_code=404, detail="Bot not found")
    if b["owner_id"] != user_id.strip().upper() and user_id.strip().upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Not bot owner")
    wh = (b.get("webhook_url") or "").strip()
    if not wh:
        raise HTTPException(status_code=400, detail="Webhook URL is empty")
    test_upd = {
        "update_id": 0,
        "message": {
            "message_id": 0,
            "from": {"id": user_id.strip().upper(), "is_bot": False, "first_name": "Test User"},
            "chat": {"id": user_id.strip().upper(), "type": "private"},
            "date": int(time.time()),
            "text": "/start",
        },
    }
    try:
        res = await asyncio.to_thread(_post_bot_webhook_sync, wh, b.get("webhook_secret") or "", test_upd)
        return {"ok": True, "status": res["status"], "ms": res["ms"], "preview": (res["body"] or "")[:200]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/bots/callback")
async def bot_inline_callback_endpoint(req: BotCallbackReq):
    uid = req.user_id.strip().upper()
    b = _get_bot_by_id(req.bot_id)
    if not b:
        raise HTTPException(status_code=404, detail="Bot not found")
    with _db_lock:
        conn = _get_conn()
        u = conn.execute("SELECT username FROM users WHERE user_id = ?", (uid,)).fetchone()
        conn.close()
    uname = u["username"] if u else uid
    chat_target = uid if req.target_type == "user" else req.target_id.strip().upper()
    cb_id = f"CBQ-{uuid.uuid4().hex[:10].upper()}"
    upd = {
        "callback_query": {
            "id": cb_id,
            "from": {"id": uid, "is_bot": False, "first_name": uname},
            "message": {"message_id": req.message_id, "chat": {"id": chat_target, "type": "private" if req.target_type == "user" else "group"}},
            "data": req.callback_data,
        }
    }
    asyncio.create_task(_dispatch_bot_update(b, upd, chat_target, req.callback_data))
    return {"ok": True, "callback_query_id": cb_id}


# ==============================================================================
# FREE NEURAL TEXT-TO-SPEECH (EDGE-TTS: KHMER PISETH/SREYMOM + 300+ VOICES)
# ==============================================================================
_TTS_VOICES_CACHE: Optional[List[dict]] = None
_TTS_FALLBACK_VOICES = [
    {"shortName": "km-KH-SreymomNeural", "name": "Sreymom Neural (Khmer ♀)", "lang": "km-KH", "gender": "female"},
    {"shortName": "km-KH-PisethNeural", "name": "Piseth Neural (Khmer ♂)", "lang": "km-KH", "gender": "male"},
    {"shortName": "en-US-JennyNeural", "name": "Jenny Neural (US ♀)", "lang": "en-US", "gender": "female"},
    {"shortName": "en-US-GuyNeural", "name": "Guy Neural (US ♂)", "lang": "en-US", "gender": "male"},
    {"shortName": "th-TH-PremwadeeNeural", "name": "Premwadee Neural (Thai ♀)", "lang": "th-TH", "gender": "female"},
    {"shortName": "th-TH-NiwatNeural", "name": "Niwat Neural (Thai ♂)", "lang": "th-TH", "gender": "male"},
    {"shortName": "vi-VN-HoaiMyNeural", "name": "HoaiMy Neural (VI ♀)", "lang": "vi-VN", "gender": "female"},
    {"shortName": "zh-CN-XiaoxiaoNeural", "name": "Xiaoxiao Neural (CN ♀)", "lang": "zh-CN", "gender": "female"},
    {"shortName": "ja-JP-NanamiNeural", "name": "Nanami Neural (JP ♀)", "lang": "ja-JP", "gender": "female"},
    {"shortName": "ko-KR-SunHiNeural", "name": "SunHi Neural (KR ♀)", "lang": "ko-KR", "gender": "female"},
]


class TTSRequest(BaseModel):
    text: str
    voice: str = "km-KH-SreymomNeural"
    rate: float = 1.0
    pitch: float = 1.0
    effect: str = "normal"
    normalize_khmer: bool = True


class KhmerNormReq(BaseModel):
    text: str
    force: bool = True


class TTSSrtReq(BaseModel):
    text: str
    voice: str = "km-KH-SreymomNeural"
    rate: float = 1.0
    pitch: float = 1.0
    normalize_khmer: bool = True


# ==============================================================================
# SMART KHMER NUMBER NORMALIZER, SRT BUILDER, CLONE PROFILES & VOXCPM2 PROXY
# ==============================================================================
_KHMER_DIGIT_TRANS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
_KM_UNITS = ("", "មួយ", "ពីរ", "បី", "បួន", "ប្រាំ", "ប្រាំមួយ", "ប្រាំពីរ", "ប្រាំបី", "ប្រាំបួន")
_KM_TENS = ("", "ដប់", "ម្ភៃ", "សាមសិប", "សែសិប", "ហាសិប", "ហុកសិប", "ចិតសិប", "ប៉ែតសិប", "កៅសិប")

_DEFAULT_VOXCPM_MODELS = ["ravuthz/VoxCPM2-khmer", "openbmb/VoxCPM2"]
_DEFAULT_VOXCPM_PRESETS = {
    "news_anchor": {
        "style": "Clear, confident, articulate broadcast narrator, medium-steady pace, neutral studio tone",
        "cfg_value": 2.0,
        "inference_timesteps": 10,
    },
    "storyteller": {
        "style": "Warm, expressive, gentle storytelling voice, natural pauses, engaging tone",
        "cfg_value": 2.2,
        "inference_timesteps": 12,
    },
    "short_reel": {
        "style": "Energetic, youthful, crisp social media presenter, slightly faster upbeat pace",
        "cfg_value": 2.0,
        "inference_timesteps": 10,
    },
    "teacher": {
        "style": "Calm, patient, encouraging educator voice, clear pronunciation, measured pace",
        "cfg_value": 2.0,
        "inference_timesteps": 10,
    },
}

VOICE_CLONES_DIR = os.path.join(UPLOAD_DIR, "voice_clones")
_VOICE_CLONES_META = os.path.join(VOICE_CLONES_DIR, "profiles.json")
_VOICE_CLONES_LOCK = threading.Lock()


def _khmer_int_to_words(n: int) -> str:
    if n < 0:
        return "ដក" + _khmer_int_to_words(-n)
    if n == 0:
        return "សូន្យ"
    if n < 10:
        return _KM_UNITS[n]
    if n < 100:
        t, u = divmod(n, 10)
        return _KM_TENS[t] + (_KM_UNITS[u] if u else "")
    if n < 1000:
        h, r = divmod(n, 100)
        return _KM_UNITS[h] + "រយ" + (_khmer_int_to_words(r) if r else "")
    if n < 10000:
        th, r = divmod(n, 1000)
        return _KM_UNITS[th] + "ពាន់" + (_khmer_int_to_words(r) if r else "")
    if n < 100000:
        m, r = divmod(n, 10000)
        return _KM_UNITS[m] + "ម៉ឺន" + (_khmer_int_to_words(r) if r else "")
    if n < 1000000:
        s, r = divmod(n, 100000)
        return _KM_UNITS[s] + "សែន" + (_khmer_int_to_words(r) if r else "")
    if n < 1000000000:
        mil, r = divmod(n, 1000000)
        return _khmer_int_to_words(mil) + "លាន" + (_khmer_int_to_words(r) if r else "")
    if n < 1000000000000:
        bil, r = divmod(n, 1000000000)
        return _khmer_int_to_words(bil) + "ពាន់លាន" + (_khmer_int_to_words(r) if r else "")
    return "".join("សូន្យ" if ch == "0" else _KM_UNITS[int(ch)] for ch in str(n))


def _khmer_num_str_to_words(num_str: str) -> str:
    clean = num_str.replace(",", "").strip()
    if not clean:
        return num_str
    if "." in clean:
        parts = clean.split(".", 1)
        int_part = parts[0] or "0"
        frac_part = parts[1]
        if not int_part.isdigit() or not frac_part.isdigit():
            return num_str
        frac_words = "".join("សូន្យ" if c == "0" else _KM_UNITS[int(c)] for c in frac_part)
        return _khmer_int_to_words(int(int_part)) + "ក្បៀស" + frac_words
    if not clean.isdigit():
        return num_str
    if len(clean) > 1 and clean.startswith("0"):
        return "".join("សូន្យ" if c == "0" else _KM_UNITS[int(c)] for c in clean)
    return _khmer_int_to_words(int(clean))


def _normalize_khmer_tts_text(text: str, force: bool = False) -> str:
    s = str(text or "")
    if not s.strip():
        return s
    has_khmer = bool(re.search(r"[\u1780-\u17FF]", s))
    if not has_khmer and not force:
        return s

    out = s.translate(_KHMER_DIGIT_TRANS)
    num_pat = r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?"
    out = re.sub(rf"\$\s*({num_pat})", lambda m: _khmer_num_str_to_words(m.group(1)) + "ដុល្លារ", out)
    out = re.sub(rf"({num_pat})\s*\$", lambda m: _khmer_num_str_to_words(m.group(1)) + "ដុល្លារ", out)
    out = re.sub(rf"({num_pat})\s*៛", lambda m: _khmer_num_str_to_words(m.group(1)) + "រៀល", out)
    out = re.sub(rf"({num_pat})\s*%", lambda m: _khmer_num_str_to_words(m.group(1)) + "ភាគរយ", out)
    out = re.sub(rf"(?<![\w.])({num_pat})(?![\w.])", lambda m: _khmer_num_str_to_words(m.group(1)), out)
    return out


def _split_khmer_tts_sentences(text: str, max_chars: int = 160) -> List[str]:
    cleaned = re.sub(r"\r\n?", "\n", text or "").strip()
    if not cleaned:
        return []
    raw_parts = re.split(r"(?:\.{3,}|(?<=[។៕?!;\n]))\s*", cleaned)
    chunks: List[str] = []
    buf = ""
    for part in raw_parts:
        part = part.strip()
        if not part:
            continue
        if len(part) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            words = re.split(r"([\s\u200b]+)", part)
            sub = ""
            for tok in words:
                if len(sub) + len(tok) <= max_chars:
                    sub += tok
                else:
                    if sub.strip():
                        chunks.append(sub.strip())
                    sub = tok.strip()
                    while len(sub) > max_chars:
                        chunks.append(sub[:max_chars])
                        sub = sub[max_chars:]
            if sub.strip():
                chunks.append(sub.strip())
            continue
        cand = f"{buf} {part}".strip() if buf else part
        if len(cand) <= max_chars:
            buf = cand
        else:
            if buf:
                chunks.append(buf)
            buf = part
    if buf:
        chunks.append(buf)
    return chunks


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _build_srt_content(entries: List[tuple]) -> str:
    blocks = []
    for idx, (start, end, txt) in enumerate(entries, start=1):
        blocks.append(f"{idx}\n{_format_srt_timestamp(start)} --> {_format_srt_timestamp(end)}\n{str(txt).strip()}\n")
    return "\n".join(blocks)


def _measure_mp3_duration_sec(mp3_bytes: bytes, fallback_text: str = "") -> float:
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin and mp3_bytes:
        import subprocess
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="srt_p_", suffix=".mp3")
            os.close(fd)
            with open(tmp_path, "wb") as f:
                f.write(mp3_bytes)
            proc = subprocess.run(
                [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", tmp_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=8,
            )
            val = (proc.stdout or "").strip()
            if proc.returncode == 0 and val:
                dur = float(val)
                if dur > 0.05:
                    return dur
        except Exception:
            pass
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
    if mp3_bytes:
        # Edge-TTS outputs 24kHz 48kbps mono MP3 (~6000 bytes/sec)
        est = len(mp3_bytes) / 6000.0
        if est > 0.2:
            return est
    return max(1.2, len(fallback_text or "") * 0.09)


def _get_voxcpm_api_url() -> str:
    return (os.environ.get("VOXCPM_API_URL", "").strip() or "http://127.0.0.1:8790").rstrip("/")


def _load_clone_profiles_unlocked() -> List[dict]:
    os.makedirs(VOICE_CLONES_DIR, exist_ok=True)
    if not os.path.isfile(_VOICE_CLONES_META):
        return []
    try:
        with open(_VOICE_CLONES_META, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _save_clone_profiles_unlocked(profiles: List[dict]) -> None:
    os.makedirs(VOICE_CLONES_DIR, exist_ok=True)
    tmp_path = _VOICE_CLONES_META + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(profiles, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, _VOICE_CLONES_META)


def _build_multipart_body(fields: List[tuple], files: List[tuple]) -> tuple:
    boundary = f"----SivMeyVoxCPM{uuid.uuid4().hex}"
    parts: List[bytes] = []
    for name, value in fields:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    for field_name, filename, content_type, data in files:
        safe_fn = re.sub(r'[^a-zA-Z0-9._-]', "_", filename or "ref.wav")
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'
            f"Content-Type: {content_type or 'application/octet-stream'}\r\n\r\n".encode("utf-8")
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _http_get_voxcpm_status(worker_url: str) -> dict:
    req = urllib.request.Request(f"{worker_url}/health", method="GET")
    with urllib.request.urlopen(req, timeout=2.5) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def _http_post_voxcpm_synth(worker_url: str, body: bytes, content_type: str) -> tuple:
    req = urllib.request.Request(
        f"{worker_url}/synthesize",
        data=body,
        headers={"Content-Type": content_type},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        wav_bytes = resp.read()
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        return wav_bytes, hdrs


@app.post("/api/tts/normalize-khmer")
async def api_normalize_khmer_tts(req: KhmerNormReq):
    orig = str(req.text or "")
    norm = _normalize_khmer_tts_text(orig, force=bool(req.force))
    return {"ok": True, "original": orig, "normalized": norm}


@app.get("/api/tts/voxcpm/status")
async def api_voxcpm_status():
    worker_url = _get_voxcpm_api_url()
    try:
        data = await asyncio.to_thread(_http_get_voxcpm_status, worker_url)
        return {
            "ok": True,
            "online": True,
            "worker_url": worker_url,
            "default_model": data.get("default_model", _DEFAULT_VOXCPM_MODELS[0]),
            "loaded_model": data.get("loaded_model", ""),
            "models": data.get("models") or _DEFAULT_VOXCPM_MODELS,
            "device": data.get("device", "cpu"),
            "threads": data.get("threads", 0),
            "presets": data.get("presets") or _DEFAULT_VOXCPM_PRESETS,
        }
    except Exception as exc:
        return {
            "ok": True,
            "online": False,
            "worker_url": worker_url,
            "default_model": _DEFAULT_VOXCPM_MODELS[0],
            "loaded_model": "",
            "models": _DEFAULT_VOXCPM_MODELS,
            "presets": _DEFAULT_VOXCPM_PRESETS,
            "error": str(exc),
        }


@app.get("/api/tts/clone-profiles")
async def api_list_clone_profiles():
    with _VOICE_CLONES_LOCK:
        profiles = _load_clone_profiles_unlocked()
    return {"ok": True, "profiles": profiles}


@app.post("/api/tts/clone-profiles")
async def api_create_clone_profile(
    name: str = Form(...),
    prompt_text: str = Form(""),
    file: UploadFile = File(...),
):
    clean_name = (name or "").strip()[:80]
    if not clean_name:
        raise HTTPException(status_code=400, detail="Profile name is required")
    raw = await file.read()
    if not raw or len(raw) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Reference audio must be between 1 byte and 15 MB")

    os.makedirs(VOICE_CLONES_DIR, exist_ok=True)
    profile_id = f"vc_{uuid.uuid4().hex[:12]}"
    orig_ext = os.path.splitext(file.filename or "ref.wav")[1].lower()
    if not re.match(r"^\.[a-z0-9]{1,8}$", orig_ext):
        orig_ext = ".wav"

    final_fname = f"{profile_id}.wav"
    final_path = os.path.join(VOICE_CLONES_DIR, final_fname)
    ffmpeg_bin = shutil.which("ffmpeg")
    converted = False
    if ffmpeg_bin:
        import subprocess
        tmp_in = os.path.join(VOICE_CLONES_DIR, f"{profile_id}_tmp{orig_ext}")
        try:
            with open(tmp_in, "wb") as f:
                f.write(raw)
            proc = subprocess.run(
                [ffmpeg_bin, "-y", "-i", tmp_in, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", final_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            converted = proc.returncode == 0 and os.path.isfile(final_path) and os.path.getsize(final_path) > 44
        except Exception:
            converted = False
        finally:
            if os.path.exists(tmp_in):
                try:
                    os.remove(tmp_in)
                except Exception:
                    pass

    if not converted:
        final_fname = f"{profile_id}{orig_ext}"
        final_path = os.path.join(VOICE_CLONES_DIR, final_fname)
        with open(final_path, "wb") as f:
            f.write(raw)

    item = {
        "id": profile_id,
        "name": clean_name,
        "prompt_text": (prompt_text or "").strip()[:500],
        "filename": final_fname,
        "audio_url": f"/api/tts/clone-profiles/{profile_id}/audio",
        "size_bytes": os.path.getsize(final_path),
        "created_at": _now_str(),
    }
    with _VOICE_CLONES_LOCK:
        profiles = _load_clone_profiles_unlocked()
        profiles.insert(0, item)
        _save_clone_profiles_unlocked(profiles)
    return {"ok": True, "profile": item}


@app.get("/api/tts/clone-profiles/{profile_id}/audio")
async def api_get_clone_profile_audio(profile_id: str):
    if not re.match(r"^vc_[a-f0-9]{12}$", profile_id or ""):
        raise HTTPException(status_code=400, detail="Invalid profile ID")
    with _VOICE_CLONES_LOCK:
        profiles = _load_clone_profiles_unlocked()
    found = next((p for p in profiles if p.get("id") == profile_id), None)
    if not found:
        raise HTTPException(status_code=404, detail="Clone profile not found")
    fpath = os.path.join(VOICE_CLONES_DIR, os.path.basename(str(found.get("filename") or "")))
    if not os.path.isfile(fpath):
        raise HTTPException(status_code=404, detail="Clone audio file missing")
    ext = os.path.splitext(fpath)[1].lower()
    mtype = "audio/wav" if ext == ".wav" else ("audio/mpeg" if ext == ".mp3" else ("audio/webm" if ext == ".webm" else "application/octet-stream"))
    return FileResponse(fpath, media_type=mtype, headers={"Cache-Control": "no-cache"})


@app.delete("/api/tts/clone-profiles/{profile_id}")
async def api_delete_clone_profile(profile_id: str):
    if not re.match(r"^vc_[a-f0-9]{12}$", profile_id or ""):
        raise HTTPException(status_code=400, detail="Invalid profile ID")
    with _VOICE_CLONES_LOCK:
        profiles = _load_clone_profiles_unlocked()
        kept = []
        removed = None
        for p in profiles:
            if p.get("id") == profile_id:
                removed = p
            else:
                kept.append(p)
        if not removed:
            raise HTTPException(status_code=404, detail="Clone profile not found")
        _save_clone_profiles_unlocked(kept)
    fpath = os.path.join(VOICE_CLONES_DIR, os.path.basename(str(removed.get("filename") or "")))
    if os.path.isfile(fpath):
        try:
            os.remove(fpath)
        except Exception:
            pass
    return {"ok": True, "deleted_id": profile_id}


@app.post("/api/tts/voxcpm")
async def api_generate_voxcpm_tts(
    text: str = Form(...),
    model: str = Form("ravuthz/VoxCPM2-khmer"),
    preset: str = Form(""),
    style: str = Form(""),
    cfg_value: float = Form(2.0),
    inference_timesteps: int = Form(8),
    normalize_khmer: bool = Form(True),
    profile_id: str = Form(""),
    prompt_text: str = Form(""),
    reference_file: Optional[UploadFile] = File(None),
):
    txt = (text or "").strip()
    if not txt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    if len(txt) > 5000:
        txt = txt[:5000]
    if normalize_khmer and re.search(r"[\u1780-\u17FF]", txt):
        txt = _normalize_khmer_tts_text(txt, force=False)

    eff_prompt_text = (prompt_text or "").strip()
    files_payload: List[tuple] = []

    if reference_file is not None:
        raw_ref = await reference_file.read()
        if raw_ref:
            if len(raw_ref) > 15 * 1024 * 1024:
                raise HTTPException(status_code=400, detail="Reference audio too large (max 15 MB)")
            files_payload.append((
                "reference_wav",
                reference_file.filename or "reference.wav",
                reference_file.content_type or "audio/wav",
                raw_ref,
            ))
    elif profile_id and re.match(r"^vc_[a-f0-9]{12}$", profile_id.strip()):
        pid = profile_id.strip()
        with _VOICE_CLONES_LOCK:
            profiles = _load_clone_profiles_unlocked()
        found = next((p for p in profiles if p.get("id") == pid), None)
        if not found:
            raise HTTPException(status_code=404, detail="Selected clone profile not found")
        fpath = os.path.join(VOICE_CLONES_DIR, os.path.basename(str(found.get("filename") or "")))
        if not os.path.isfile(fpath):
            raise HTTPException(status_code=404, detail="Clone profile audio missing")
        with open(fpath, "rb") as f:
            raw_ref = f.read()
        files_payload.append(("reference_wav", os.path.basename(fpath), "audio/wav", raw_ref))
        if not eff_prompt_text:
            eff_prompt_text = str(found.get("prompt_text") or "").strip()

    fields_payload = [
        ("text", txt),
        ("model", (model or _DEFAULT_VOXCPM_MODELS[0]).strip()),
        ("preset", (preset or "").strip()),
        ("style", (style or "").strip()),
        ("cfg_value", str(max(0.5, min(5.0, float(cfg_value or 2.0))))),
        ("inference_timesteps", str(max(2, min(30, int(inference_timesteps or 8))))),
        ("prompt_text", eff_prompt_text),
    ]
    body, ctype = _build_multipart_body(fields_payload, files_payload)
    worker_url = _get_voxcpm_api_url()
    try:
        wav_bytes, hdrs = await asyncio.to_thread(_http_post_voxcpm_synth, worker_url, body, ctype)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            detail = str(e)
        raise HTTPException(status_code=502, detail=f"VoxCPM2 worker error: {detail}")
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"VoxCPM2 Worker មិនទាន់បើកទេ ({worker_url})។ សូមចុចបើក START_VOXCPM_WORKER.bat ជាមុនសិន។ ({exc})",
        )

    out_headers = {"Cache-Control": "no-store"}
    for h_in, h_out in (
        ("x-srt-base64", "X-Srt-Base64"),
        ("x-audio-duration", "X-Audio-Duration"),
        ("x-sample-rate", "X-Sample-Rate"),
        ("x-model-id", "X-Model-Id"),
    ):
        if h_in in hdrs:
            out_headers[h_out] = hdrs[h_in]
    return Response(content=wav_bytes, media_type="audio/wav", headers=out_headers)


@app.post("/api/tts/srt")
async def api_generate_tts_srt(req: TTSSrtReq):
    raw_txt = (req.text or "").strip()
    if not raw_txt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    if len(raw_txt) > 5000:
        raw_txt = raw_txt[:5000]

    display_chunks = _split_khmer_tts_sentences(raw_txt, max_chars=160)
    if not display_chunks:
        raise HTTPException(status_code=400, detail="No text chunks found")

    try:
        import edge_tts  # type: ignore
    except Exception:
        edge_tts = None

    has_khmer = bool(re.search(r"[\u1780-\u17FF]", raw_txt))
    voice = (req.voice or "km-KH-SreymomNeural").strip()
    if not re.match(r"^[a-zA-Z0-9_-]{3,80}$", voice):
        voice = "km-KH-SreymomNeural"
    if has_khmer and not voice.startswith("km-KH-"):
        male_hints = ("male", "guy", "andrew", "ryan", "piseth", "niwat")
        voice = "km-KH-PisethNeural" if any(m in voice.lower() for m in male_hints) else "km-KH-SreymomNeural"

    rate_val = max(0.5, min(2.0, float(req.rate or 1.0)))
    rate_str = f"{int(round((rate_val - 1.0) * 100)):+d}%"
    pitch_val = max(0.5, min(2.0, float(req.pitch or 1.0)))
    pitch_hz = max(-50, min(50, int(round((pitch_val - 1.0) * 40))))
    pitch_str = f"{pitch_hz:+d}Hz"

    entries: List[tuple] = []
    cursor = 0.0
    gap = 0.18
    for idx, disp in enumerate(display_chunks):
        spoken = _normalize_khmer_tts_text(disp, force=False) if (req.normalize_khmer and has_khmer) else disp
        dur = 0.0
        if edge_tts is not None:
            try:
                b = io.BytesIO()
                max_end_sec = 0.0
                comm = edge_tts.Communicate(spoken, voice, rate=rate_str, pitch=pitch_str)
                async for ev in comm.stream():
                    etype = ev.get("type")
                    if etype == "audio" and ev.get("data"):
                        b.write(ev["data"])
                    elif etype in ("WordBoundary", "SentenceBoundary"):
                        off = float(ev.get("offset") or 0.0) / 10_000_000.0
                        d_s = float(ev.get("duration") or 0.0) / 10_000_000.0
                        if off + d_s > max_end_sec:
                            max_end_sec = off + d_s
                dur = max_end_sec if max_end_sec > 0.2 else _measure_mp3_duration_sec(b.getvalue(), spoken)
            except Exception:
                dur = max(1.2, len(spoken) * 0.09)
        else:
            dur = max(1.2, len(spoken) * 0.09)

        dur = max(0.5, dur)
        entries.append((cursor, cursor + dur, disp))
        cursor += dur + (gap if idx < len(display_chunks) - 1 else 0.0)

    return {"ok": True, "srt": _build_srt_content(entries), "chunks": len(display_chunks)}


@app.get("/api/voices")
async def api_list_tts_voices():
    global _TTS_VOICES_CACHE
    try:
        import edge_tts  # type: ignore
        has_edge = True
    except Exception:
        has_edge = False

    if _TTS_VOICES_CACHE is not None and len(_TTS_VOICES_CACHE) > 0:
        return {"ok": True, "edge_tts": has_edge, "voices": _TTS_VOICES_CACHE}

    if has_edge:
        try:
            raw = await edge_tts.list_voices()
            parsed = []
            for v in raw:
                sn = str(v.get("ShortName") or "")
                loc = str(v.get("Locale") or "")
                g_raw = str(v.get("Gender") or "").lower()
                gender = "female" if "female" in g_raw else ("male" if "male" in g_raw else "unknown")
                friendly = str(v.get("FriendlyName") or sn).replace("Microsoft ", "").replace(" Online (Natural)", "").strip()
                parsed.append({
                    "shortName": sn,
                    "name": friendly or sn,
                    "lang": loc,
                    "gender": gender,
                })
            # Put Khmer voices first, then English/Thai/etc.
            parsed.sort(key=lambda x: (0 if x["lang"].lower().startswith("km") else 1, x["lang"], x["name"]))
            _TTS_VOICES_CACHE = parsed
            return {"ok": True, "edge_tts": True, "voices": _TTS_VOICES_CACHE}
        except Exception as e:
            print("list_voices fallback:", e)

    return {"ok": True, "edge_tts": has_edge, "voices": _TTS_FALLBACK_VOICES}


@app.post("/api/tts")
async def api_generate_tts(req: TTSRequest):
    txt = (req.text or "").strip()
    if not txt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    if len(txt) > 5000:
        txt = txt[:5000]

    has_khmer = bool(re.search(r"[\u1780-\u17FF]", txt))
    if req.normalize_khmer and has_khmer:
        txt = _normalize_khmer_tts_text(txt, force=False)

    try:
        import edge_tts  # type: ignore
    except Exception:
        raise HTTPException(status_code=503, detail="edge-tts is not installed on server. Run: pip install edge-tts")

    voice = (req.voice or "km-KH-SreymomNeural").strip()
    if not re.match(r"^[a-zA-Z0-9_-]{3,80}$", voice):
        voice = "km-KH-SreymomNeural"
    if has_khmer and not voice.startswith("km-KH-"):
        male_hints = ("male", "guy", "andrew", "ryan", "christopher", "eric", "davis", "tony", "brandon", "jacob", "davis", "piseth", "yunxi", "yunjian", "injoon", "niwat")
        voice = "km-KH-PisethNeural" if any(m in voice.lower() for m in male_hints) else "km-KH-SreymomNeural"

    rate_val = max(0.5, min(2.0, float(req.rate or 1.0)))
    rate_pct = int(round((rate_val - 1.0) * 100))
    rate_str = f"{rate_pct:+d}%"

    pitch_val = max(0.5, min(2.0, float(req.pitch or 1.0)))
    pitch_hz = int(round((pitch_val - 1.0) * 40))
    pitch_hz = max(-50, min(50, pitch_hz))
    pitch_str = f"{pitch_hz:+d}Hz"

    async def _synth_once(v_name: str) -> bytes:
        b = io.BytesIO()
        comm = edge_tts.Communicate(txt, v_name, rate=rate_str, pitch=pitch_str)
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                b.write(chunk["data"])
        return b.getvalue()

    audio_bytes = b""
    try:
        audio_bytes = await _synth_once(voice)
    except Exception as e:
        fb_voice = "km-KH-SreymomNeural" if has_khmer else "en-US-AriaNeural"
        if fb_voice != voice:
            try:
                audio_bytes = await _synth_once(fb_voice)
            except Exception as e2:
                raise HTTPException(status_code=502, detail=f"Neural TTS failed: {e2}")
        else:
            raise HTTPException(status_code=502, detail=f"Neural TTS failed: {e}")

    if not audio_bytes:
        fb_voice = "km-KH-SreymomNeural" if has_khmer else "en-US-AriaNeural"
        if fb_voice != voice:
            try:
                audio_bytes = await _synth_once(fb_voice)
            except Exception:
                audio_bytes = b""
    if not audio_bytes:
        raise HTTPException(status_code=502, detail="Empty audio returned from Edge TTS")
    return Response(content=audio_bytes, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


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
