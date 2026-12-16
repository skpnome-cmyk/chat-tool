# -*- coding: utf-8 -*-
"""
Supabase Storage Auto-Sync for Tool Chat
========================================
When SUPABASE_URL and SUPABASE_KEY (service_role / secret key) are set in
environment variables, this module automatically:
  1. Restores chat_data.db from a PRIVATE Supabase Storage bucket on startup.
  2. Snapshots & syncs chat_data.db to Supabase Storage every 15 seconds (when modified)
     and on shutdown, using sqlite3.Connection.backup() for crash-safe consistency.
  3. Syncs uploaded media files (/uploads/*) to & from Supabase Storage on demand.

If SUPABASE_URL or SUPABASE_KEY is not set, all functions are safe no-ops.
"""

import atexit
import mimetypes
import os
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()
SUPABASE_BUCKET = os.environ.get("SUPABASE_BUCKET", "tool-chat-data").strip()

_ENABLED = bool(SUPABASE_URL and SUPABASE_KEY)
_sync_lock = threading.Lock()
_last_synced_mtime = 0.0
_bg_started = False


def is_enabled() -> bool:
    return _ENABLED


def _storage_url(object_path: str) -> str:
    encoded = urllib.parse.quote(object_path.lstrip("/"), safe="/")
    return f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}/{encoded}"


def _headers(content_type: str = "", upsert: bool = False) -> dict:
    h = {
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "apikey": SUPABASE_KEY,
    }
    if content_type:
        h["Content-Type"] = content_type
    if upsert:
        h["x-upsert"] = "true"
    return h


def upload_bytes(object_path: str, data: bytes, content_type: str = "application/octet-stream") -> bool:
    if not _ENABLED:
        return False
    url = _storage_url(object_path)
    req = urllib.request.Request(
        url,
        data=data,
        headers=_headers(content_type=content_type, upsert=True),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[SupabaseSync] Upload failed ({object_path}): {exc}")
        return False


def download_to_file(object_path: str, dest_path: str) -> bool:
    if not _ENABLED:
        return False
    url = _storage_url(object_path)
    req = urllib.request.Request(url, headers=_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            if 200 <= resp.status < 300:
                os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
                tmp_path = dest_path + ".supa_tmp"
                with open(tmp_path, "wb") as f:
                    f.write(resp.read())
                os.replace(tmp_path, dest_path)
                return True
    except urllib.error.HTTPError as he:
        if he.code != 404:
            print(f"[SupabaseSync] Download HTTP {he.code} ({object_path})")
    except Exception as exc:
        print(f"[SupabaseSync] Download failed ({object_path}): {exc}")
    return False


def restore_db(db_path: str) -> bool:
    """Download chat_data.db from Supabase Storage on startup if remote backup exists."""
    global _last_synced_mtime
    if not _ENABLED:
        return False
    print(f"[SupabaseSync] Restoring DB from bucket '{SUPABASE_BUCKET}' ...")
    ok = download_to_file("db/chat_data.db", db_path)
    if ok and os.path.exists(db_path):
        _last_synced_mtime = os.path.getmtime(db_path)
        print(f"[SupabaseSync] Restored {db_path} ({os.path.getsize(db_path)} bytes)")
    else:
        print("[SupabaseSync] No remote DB found yet; starting fresh & will sync on first write.")
    return ok


def backup_db(db_path: str, force: bool = False) -> bool:
    """Safely snapshot SQLite DB and upload to Supabase Storage."""
    global _last_synced_mtime
    if not _ENABLED or not os.path.exists(db_path):
        return False
    with _sync_lock:
        try:
            mtime = os.path.getmtime(db_path)
        except OSError:
            return False
        if not force and mtime <= _last_synced_mtime:
            return False
        tmp_fd, tmp_path = tempfile.mkstemp(prefix="chat_sync_", suffix=".db")
        os.close(tmp_fd)
        try:
            src = sqlite3.connect(db_path, timeout=15)
            dst = sqlite3.connect(tmp_path)
            with dst:
                src.backup(dst)
            dst.close()
            src.close()
            with open(tmp_path, "rb") as f:
                raw = f.read()
            if upload_bytes("db/chat_data.db", raw, "application/octet-stream"):
                _last_synced_mtime = mtime
                return True
        except Exception as exc:
            print(f"[SupabaseSync] DB backup error: {exc}")
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
    return False


def start_background_sync(db_path: str, interval_sec: int = 15):
    """Start daemon thread to sync DB changes periodically + flush on exit."""
    global _bg_started
    if not _ENABLED or _bg_started:
        return
    _bg_started = True

    def _loop():
        while True:
            time.sleep(interval_sec)
            try:
                backup_db(db_path, force=False)
            except Exception:
                pass

    t = threading.Thread(target=_loop, daemon=True, name="SupabaseDBSync")
    t.start()
    atexit.register(lambda: backup_db(db_path, force=True))
    print(f"[SupabaseSync] Background DB sync enabled (every {interval_sec}s -> bucket '{SUPABASE_BUCKET}')")


def upload_media(filename: str, local_path: str):
    """Upload a media file in a background thread so /api/upload stays fast."""
    if not _ENABLED or not os.path.exists(local_path):
        return
    safe = os.path.basename(filename)
    mime = mimetypes.guess_type(local_path)[0] or "application/octet-stream"

    def _worker():
        try:
            with open(local_path, "rb") as f:
                upload_bytes(f"uploads/{safe}", f.read(), mime)
        except Exception as exc:
            print(f"[SupabaseSync] Media upload error ({safe}): {exc}")

    threading.Thread(target=_worker, daemon=True).start()


def ensure_media_local(filename: str, local_path: str) -> bool:
    """If a media file is missing locally (e.g. after Render redeploy), fetch from Supabase."""
    if os.path.exists(local_path):
        return True
    if not _ENABLED:
        return False
    safe = os.path.basename(filename)
    return download_to_file(f"uploads/{safe}", local_path)
