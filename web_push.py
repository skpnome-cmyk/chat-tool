# -*- coding: utf-8 -*-
"""
Tool Chat - Standards-Compliant Web Push Sender (RFC 8291 aes128gcm + RFC 8292 VAPID)
=====================================================================================
Uses only `cryptography` and `requests` (zero extra third-party dependencies).
Compatible with:
- iPhone / iPad Safari (iOS 16.4+ Home Screen PWA -> web.push.apple.com)
- Android Chrome / Edge / Brave (fcm.googleapis.com)
- Desktop Chrome / Edge / Firefox
"""

import base64
import hashlib
import hmac
import json
import os
import struct
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import requests
from requests.adapters import HTTPAdapter
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_PUSH_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="webpush")
_VAPID_LOCK = threading.Lock()
_VAPID_CACHE = None
_JWT_CACHE = {}  # aud -> (exp_ts, auth_header_str)
_SESSION_LOCAL = threading.local()


def _get_http_session() -> requests.Session:
    """Thread-local HTTP keep-alive session to reuse warm TLS connections to APNs/FCM (~3-5x faster!)."""
    sess = getattr(_SESSION_LOCAL, "sess", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _SESSION_LOCAL.sess = sess
    return sess


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(s: str) -> bytes:
    s = (s or "").strip()
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    # Single-block HKDF-Expand (length <= 32 bytes for RFC 8291)
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def ensure_vapid_keys(data_dir: str) -> dict:
    """Loads or generates persistent VAPID P-256 keypair in `<data_dir>/vapid_keys.json`."""
    global _VAPID_CACHE
    with _VAPID_LOCK:
        if _VAPID_CACHE is not None:
            return _VAPID_CACHE

        key_path = os.path.join(data_dir, "vapid_keys.json")
        priv_key = None
        if os.path.isfile(key_path):
            try:
                with open(key_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                priv_pem = saved.get("private_pem", "")
                if priv_pem:
                    priv_key = serialization.load_pem_private_key(
                        priv_pem.encode("utf-8"), password=None
                    )
            except Exception:
                priv_key = None

        if priv_key is None:
            priv_key = ec.generate_private_key(ec.SECP256R1())
            priv_pem = priv_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            ).decode("utf-8")
            pub_raw = priv_key.public_key().public_bytes(
                encoding=serialization.Encoding.X962,
                format=serialization.PublicFormat.UncompressedPoint,
            )
            pub_b64 = _b64u_encode(pub_raw)
            try:
                os.makedirs(data_dir, exist_ok=True)
                with open(key_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {"private_pem": priv_pem, "public_key": pub_b64},
                        f,
                        indent=2,
                    )
            except Exception:
                pass
        else:
            pub_raw = priv_key.public_key().public_bytes(
                encoding=serialization.Encoding.X962,
                format=serialization.PublicFormat.UncompressedPoint,
            )
            pub_b64 = _b64u_encode(pub_raw)

        _VAPID_CACHE = {
            "private_key": priv_key,
            "public_key": pub_b64,
        }
        return _VAPID_CACHE


def _build_vapid_header(endpoint: str, priv_key, pub_b64: str, subject: str = "mailto:admin@bongpechchat.site") -> str:
    parsed = urllib.parse.urlparse(endpoint)
    aud = f"{parsed.scheme}://{parsed.netloc}"
    now = time.time()
    cached = _JWT_CACHE.get(aud)
    if cached and cached[0] > now + 600:
        return cached[1]
    hdr = _b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    exp_ts = int(now) + 43200
    claims = _b64u_encode(
        json.dumps(
            {"aud": aud, "exp": exp_ts, "sub": subject},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{hdr}.{claims}".encode("ascii")
    der_sig = priv_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    jwt_token = f"{hdr}.{claims}.{_b64u_encode(raw_sig)}"
    auth_val = f"vapid t={jwt_token}, k={pub_b64}"
    _JWT_CACHE[aud] = (exp_ts, auth_val)
    return auth_val


def encrypt_aes128gcm(plaintext: bytes, ua_p256dh_b64: str, auth_secret_b64: str) -> bytes:
    """Encrypts Web Push payload according to RFC 8291 (aes128gcm content coding)."""
    ua_pub_bytes = _b64u_decode(ua_p256dh_b64)
    auth_secret = _b64u_decode(auth_secret_b64)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)

    as_priv = ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )

    ecdh_secret = as_priv.exchange(ec.ECDH(), ua_pub)
    salt = os.urandom(16)

    # RFC 8291 Section 3.3 Key Derivation
    prk_key = _hkdf_extract(auth_secret, ecdh_secret)
    key_info = b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes
    ikm = _hkdf_expand(prk_key, key_info, 32)

    prk = _hkdf_extract(salt, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)

    # Delimiter 0x02 marks final record (RFC 8188)
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    # RFC 8188 Header: salt (16) || rs (4, uint32 big-endian) || idlen (1) || keyid (65)
    header = salt + struct.pack(">I", 4096) + bytes([len(as_pub_bytes)]) + as_pub_bytes
    return header + ciphertext


def send_web_push_sync(
    data_dir: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    payload: dict,
    ttl: int = 86400,
    urgency: str = "high",
    topic: str = "",
) -> dict:
    """Sends a single encrypted Web Push notification. Returns {'ok': bool, 'status': int, 'gone': bool}."""
    try:
        keys = ensure_vapid_keys(data_dir)
        plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        body = encrypt_aes128gcm(plaintext, p256dh, auth)
        auth_hdr = _build_vapid_header(endpoint, keys["private_key"], keys["public_key"])
        headers = {
            "Authorization": auth_hdr,
            "Content-Type": "application/octet-stream",
            "Content-Encoding": "aes128gcm",
            "TTL": str(max(15, int(ttl))),
            "Urgency": urgency,
        }
        if topic:
            # Apple APNs (web.push.apple.com) strictly rejects underscores in Topic (400 BadWebPushTopic)!
            clean_topic = "".join(ch for ch in topic if ch.isalnum())[:32]
            if clean_topic:
                headers["Topic"] = clean_topic

        resp = _get_http_session().post(endpoint, data=body, headers=headers, timeout=8)
        ok = 200 <= resp.status_code < 300
        body_txt = resp.text[:200]
        if not ok:
            print(f"[WebPush] HTTP {resp.status_code} ({endpoint[:45]}...): {body_txt}")
        gone = (
            resp.status_code in (403, 404, 410)
            or (resp.status_code == 400 and ("VapidPkHashMismatch" in body_txt or "BadJwtToken" in body_txt))
        )
        return {"ok": ok, "status": resp.status_code, "gone": gone, "detail": body_txt}
    except Exception as e:
        return {"ok": False, "status": 0, "gone": False, "detail": str(e)}


def dispatch_web_push_async(
    data_dir: str,
    subscriptions: list,
    payload: dict,
    ttl: int = 86400,
    urgency: str = "high",
    topic: str = "",
    on_gone_cb=None,
):
    """Fire-and-forget background dispatch to a list of subscription dicts."""
    if not subscriptions:
        return

    def _job(sub):
        res = send_web_push_sync(
            data_dir=data_dir,
            endpoint=sub["endpoint"],
            p256dh=sub["p256dh"],
            auth=sub["auth"],
            payload=payload,
            ttl=ttl,
            urgency=urgency,
            topic=topic,
        )
        if res.get("gone") and callable(on_gone_cb):
            try:
                on_gone_cb(sub["endpoint"])
            except Exception:
                pass

    for s in subscriptions:
        _PUSH_EXECUTOR.submit(_job, dict(s))
