# -*- coding: utf-8 -*-
"""
Tool Chat - Build & Deploy Standalone EXEs (Admin & Agent)
==========================================================
Builds:
  1. Tool_Chat_Admin.exe -> deployed to C:\Tool Chat\Admin\
  2. Tool_Chat_Agent.exe -> deployed to C:\Tool Chat\Agent\
"""

import os
import shutil
import sys
import PyInstaller.__main__
from PIL import Image

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(BASE_DIR, "icon")
DEPLOY_ROOT = r"F:\Tool Chat"

# Create .ico files from admin.png & agent.png
def _make_ico(png_name: str, ico_name: str) -> str:
    src = os.path.join(BASE_DIR, png_name)
    dst = os.path.join(BASE_DIR, ico_name)
    if os.path.exists(src):
        img = Image.open(src)
        img.save(dst, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
        return dst
    return ""


def _collect_ui_icon_datas():
    """Collect only small UI icon PNGs from icon/ (skip personal sample photos/videos)."""
    datas = []
    if os.path.isdir(ICON_DIR):
        for fname in os.listdir(ICON_DIR):
            fpath = os.path.join(ICON_DIR, fname)
            if fname.lower().endswith(".png") and os.path.isfile(fpath) and os.path.getsize(fpath) < 100 * 1024:
                datas.append(f"--add-data={fpath};icon")
    for top_file in (
        "app_icon.png",
        "app_icon_192.png",
        "app_icon_180.png",
        "admin.png",
        "agent.png",
        "login_id.png",
        "web_chat.html",
    ):
        p = os.path.join(BASE_DIR, top_file)
        if os.path.exists(p):
            datas.append(f"--add-data={p};.")
    ring_dir = os.path.join(BASE_DIR, "Ring")
    if os.path.isdir(ring_dir):
        for fname in sorted(os.listdir(ring_dir)):
            fpath = os.path.join(ring_dir, fname)
            ext = os.path.splitext(fname)[1].lower()
            if os.path.isfile(fpath) and ext in (".m4r", ".m4a", ".mp3", ".wav", ".ogg", ".aac"):
                datas.append(f"--add-data={fpath};Ring")
    dl_dir = os.path.join(BASE_DIR, "downloads")
    if os.path.isdir(dl_dir):
        for fname in sorted(os.listdir(dl_dir)):
            fpath = os.path.join(dl_dir, fname)
            if os.path.isfile(fpath) and fname.lower().endswith(".apk"):
                datas.append(f"--add-data={fpath};downloads")
    return datas


COMMON_EXCLUDES = [
    "--exclude-module=PySide6",
    "--exclude-module=PySide2",
    "--exclude-module=PyQt5",
    "--exclude-module=tkinter",
    "--exclude-module=matplotlib",
    "--exclude-module=scipy",
]

COMMON_HIDDEN = [
    "--hidden-import=PyQt6",
    "--hidden-import=PyQt6.QtCore",
    "--hidden-import=PyQt6.QtGui",
    "--hidden-import=PyQt6.QtWidgets",
    "--hidden-import=PyQt6.QtMultimedia",
    "--hidden-import=PyQt6.QtMultimediaWidgets",
    "--hidden-import=cv2",
    "--hidden-import=websocket",
    "--hidden-import=requests",
    "--hidden-import=chat_common",
    "--hidden-import=chat_media",
]

ADMIN_EXCLUDES = [
    *COMMON_EXCLUDES,
    "--exclude-module=PyQt6",
    "--exclude-module=cv2",
    "--exclude-module=numpy",
]

ADMIN_HIDDEN = [
    "--hidden-import=chat_server",
    "--hidden-import=supabase_sync",
    "--hidden-import=web_push",
    "--hidden-import=cryptography",
    "--hidden-import=cryptography.hazmat.primitives.ciphers.aead",
    "--hidden-import=cloudflare_tunnel",
    "--hidden-import=requests",
    "--hidden-import=webview",
    "--hidden-import=webview.platforms.winforms",
    "--hidden-import=webview.platforms.edgechromium",
    "--hidden-import=pystray",
    "--hidden-import=pystray._win32",
    "--hidden-import=PIL",
    "--hidden-import=PIL.Image",
    "--collect-all=webview",
    "--collect-all=pythonnet",
    "--collect-all=clr_loader",
    "--hidden-import=fastapi",
    "--hidden-import=uvicorn",
    "--hidden-import=uvicorn.logging",
    "--hidden-import=uvicorn.loops",
    "--hidden-import=uvicorn.loops.auto",
    "--hidden-import=uvicorn.protocols",
    "--hidden-import=uvicorn.protocols.http",
    "--hidden-import=uvicorn.protocols.http.auto",
    "--hidden-import=uvicorn.protocols.websockets",
    "--hidden-import=uvicorn.protocols.websockets.auto",
    "--hidden-import=uvicorn.lifespan",
    "--hidden-import=uvicorn.lifespan.on",
    "--hidden-import=websockets",
    "--hidden-import=starlette",
    "--hidden-import=multipart",
    "--hidden-import=python_multipart",
    "--hidden-import=winreg",
]

AGENT_HIDDEN = [
    "--hidden-import=login_id_ui",
    "--hidden-import=agent_ui",
]


def build_all():
    os.chdir(BASE_DIR)
    dist_dir = os.path.join(BASE_DIR, "dist")
    work_dir = os.path.join(BASE_DIR, "build")
    admin_ico = _make_ico("app_icon.png", "admin.ico") or _make_ico("admin.png", "admin.ico")
    agent_ico = _make_ico("app_icon.png", "agent.ico") or _make_ico("agent.png", "agent.ico")
    icon_datas = _collect_ui_icon_datas()

    admin_datas = list(icon_datas)
    e3d_dir = os.path.join(ICON_DIR, "emoji3d")
    if os.path.isdir(e3d_dir):
        for fname in sorted(os.listdir(e3d_dir)):
            fpath = os.path.join(e3d_dir, fname)
            if fname.lower().endswith(".png") and os.path.isfile(fpath):
                admin_datas.append(f"--add-data={fpath};icon/emoji3d")

    admin_only = "--admin-only" in sys.argv
    if admin_ico and os.path.exists(admin_ico):
        icon_datas.append(f"--add-data={admin_ico};.")
        admin_datas.append(f"--add-data={admin_ico};.")

    # 1. Build Tool_Chat_Admin.exe (Unified WebView2 + Server + Tunnel + Tray)
    print("=" * 65)
    print("[1/2] Building Tool_Chat_Admin.exe (Unified WebView2 UI) ...")
    print("=" * 65)
    admin_args = [
        os.path.join(BASE_DIR, "admin_app.py"),
        "--name=Tool_Chat_Admin",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        f"--distpath={dist_dir}",
        f"--workpath={work_dir}",
        f"--specpath={BASE_DIR}",
        f"--paths={BASE_DIR}",
        *([f"--icon={admin_ico}"] if admin_ico else []),
        *admin_datas,
        *ADMIN_EXCLUDES,
        *ADMIN_HIDDEN,
    ]
    PyInstaller.__main__.run(admin_args)

    # 2. Build Tool_Chat_Agent.exe
    if not admin_only:
        print("\n" + "=" * 65)
        print("[2/2] Building Tool_Chat_Agent.exe ...")
        print("=" * 65)
        agent_args = [
            os.path.join(BASE_DIR, "agent_app.py"),
            "--name=Tool_Chat_Agent",
            "--onefile",
            "--windowed",
            "--noconfirm",
            "--clean",
            f"--distpath={dist_dir}",
            f"--workpath={work_dir}",
            f"--specpath={BASE_DIR}",
            f"--paths={BASE_DIR}",
            *([f"--icon={agent_ico}"] if agent_ico else []),
            *icon_datas,
            *COMMON_EXCLUDES,
            *COMMON_HIDDEN,
            *AGENT_HIDDEN,
        ]
        PyInstaller.__main__.run(agent_args)

    # 3. Deploy cleanly to F:\Tool Chat (single live folder on Drive F:)
    admin_dist = DEPLOY_ROOT
    agent_dist = DEPLOY_ROOT
    os.makedirs(admin_dist, exist_ok=True)

    exe_admin = os.path.join(BASE_DIR, "dist", "Tool_Chat_Admin.exe")
    exe_agent = os.path.join(BASE_DIR, "dist", "Tool_Chat_Agent.exe")

    shutil.copy2(exe_admin, os.path.join(admin_dist, "Tool_Chat_Admin.exe"))
    web_html_src = os.path.join(BASE_DIR, "web_chat.html")
    if os.path.exists(web_html_src) and os.path.abspath(web_html_src) != os.path.abspath(os.path.join(admin_dist, "web_chat.html")):
        shutil.copy2(web_html_src, os.path.join(admin_dist, "web_chat.html"))
    cf_bin = os.path.join(BASE_DIR, "cloudflared.exe")
    cf_dst = os.path.join(admin_dist, "cloudflared.exe")
    if os.path.exists(cf_bin) and not os.path.exists(cf_dst):
        shutil.copy2(cf_bin, cf_dst)
    cf_cfg = os.path.join(BASE_DIR, "cloudflare_config.json")
    cf_cfg_dst = os.path.join(admin_dist, "cloudflare_config.json")
    if os.path.exists(cf_cfg) and not os.path.exists(cf_cfg_dst):
        shutil.copy2(cf_cfg, cf_cfg_dst)
    ring_src = os.path.join(BASE_DIR, "Ring")
    ring_dst = os.path.join(admin_dist, "Ring")
    if os.path.isdir(ring_src) and os.path.abspath(ring_src) != os.path.abspath(ring_dst):
        os.makedirs(ring_dst, exist_ok=True)
        for fn in os.listdir(ring_src):
            sp = os.path.join(ring_src, fn)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(ring_dst, fn))
    dl_dst = os.path.join(admin_dist, "downloads")
    os.makedirs(dl_dst, exist_ok=True)
    dl_src = os.path.join(BASE_DIR, "downloads")
    if os.path.isdir(dl_src) and os.path.abspath(dl_src) != os.path.abspath(dl_dst):
        for fn in os.listdir(dl_src):
            sp = os.path.join(dl_src, fn)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(dl_dst, fn))
    if not admin_only and os.path.exists(exe_agent):
        shutil.copy2(exe_agent, os.path.join(agent_dist, "Tool_Chat_Agent.exe"))
        shutil.copy2(exe_agent, os.path.join(dl_dst, "Tool_Chat_Agent.exe"))
        if os.path.abspath(dl_src) != os.path.abspath(dl_dst):
            os.makedirs(dl_src, exist_ok=True)
            shutil.copy2(exe_agent, os.path.join(dl_src, "Tool_Chat_Agent.exe"))
    if os.path.abspath(BASE_DIR) != os.path.abspath(admin_dist):
        shutil.copy2(exe_admin, os.path.join(BASE_DIR, "Tool_Chat_Admin.exe"))
        if not admin_only and os.path.exists(exe_agent):
            shutil.copy2(exe_agent, os.path.join(BASE_DIR, "Tool_Chat_Agent.exe"))

    # Clean up PyInstaller temp build/dist/spec folders
    for tmp in ("build", "dist", "Tool_Chat_Admin.spec", "Tool_Chat_Agent.spec"):
        tp = os.path.join(BASE_DIR, tmp)
        if os.path.isdir(tp):
            shutil.rmtree(tp, ignore_errors=True)
        elif os.path.isfile(tp):
            try:
                os.remove(tp)
            except Exception:
                pass

    print("\n" + "=" * 65)
    print("[SUCCESS] Deployed Tool Chat EXEs:")
    print(f"  Admin EXE: {os.path.join(admin_dist, 'Tool_Chat_Admin.exe')} ({os.path.getsize(os.path.join(admin_dist, 'Tool_Chat_Admin.exe'))/1048576:.2f} MB)")
    if not admin_only and os.path.exists(os.path.join(agent_dist, "Tool_Chat_Agent.exe")):
        print(f"  Agent EXE: {os.path.join(agent_dist, 'Tool_Chat_Agent.exe')} ({os.path.getsize(os.path.join(agent_dist, 'Tool_Chat_Agent.exe'))/1048576:.2f} MB)")
    print("=" * 65)


if __name__ == "__main__":
    build_all()
