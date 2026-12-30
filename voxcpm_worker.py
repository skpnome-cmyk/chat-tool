"""Local FastAPI worker serving VoxCPM2 Khmer (48 kHz TTS + Voice Cloning).

Runs in the isolated Python 3.11 venv at %USERPROFILE%\\voxcpm2-khmer\\.venv
so PyTorch and model weights stay on C: and never bloat Docker or VPS.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import soundfile as sf
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
import uvicorn

BASE_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = BASE_DIR / "voxcpm2-khmer-tts--main" / "scripts"
if SCRIPTS_DIR.is_dir() and str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

DEFAULT_MODEL = os.environ.get("VOXCPM_DEFAULT_MODEL", "ravuthz/VoxCPM2-khmer").strip() or "ravuthz/VoxCPM2-khmer"
ALLOWED_MODELS = ("ravuthz/VoxCPM2-khmer", "openbmb/VoxCPM2")
WORKER_DEVICE = os.environ.get("VOXCPM_DEVICE", "cpu").strip().lower() or "cpu"
WORKER_OPTIMIZE = os.environ.get("VOXCPM_OPTIMIZE", "0").strip() in ("1", "true", "yes")
WORKER_THREADS = max(1, int(os.environ.get("VOXCPM_THREADS", "14")))

_FALLBACK_PRESETS: Dict[str, Dict[str, Any]] = {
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

try:
    from khmer_tts import (  # type: ignore
        build_prompt_text as _ktts_build_prompt_text,
        load_presets as _ktts_load_presets,
        load_voxcpm_model as _ktts_load_voxcpm_model,
        resolve_style_params as _ktts_resolve_style_params,
        split_khmer_sentences as _ktts_split_khmer_sentences,
        trim_silence as _ktts_trim_silence,
    )
    _HAS_KHMER_TTS_HELPERS = True
except Exception:
    _HAS_KHMER_TTS_HELPERS = False


def _load_presets() -> Dict[str, Dict[str, Any]]:
    if _HAS_KHMER_TTS_HELPERS:
        try:
            loaded = _ktts_load_presets()
            if isinstance(loaded, dict) and loaded:
                return loaded
        except Exception:
            pass
    return dict(_FALLBACK_PRESETS)


PRESETS: Dict[str, Dict[str, Any]] = _load_presets()


def _split_sentences(text: str, max_chars: int = 180) -> List[str]:
    if _HAS_KHMER_TTS_HELPERS:
        return _ktts_split_khmer_sentences(text, max_chars=max_chars)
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


def _trim_silence(audio: np.ndarray, sample_rate: int, threshold: float = 0.008, pad_ms: int = 60) -> np.ndarray:
    if _HAS_KHMER_TTS_HELPERS:
        return _ktts_trim_silence(audio, sample_rate, threshold=threshold, pad_ms=pad_ms)
    if audio.size == 0:
        return audio
    mask = np.abs(audio) > threshold
    if not np.any(mask):
        return audio
    idx = np.where(mask)[0]
    pad = int(sample_rate * (pad_ms / 1000.0))
    return audio[max(0, int(idx[0]) - pad):min(audio.shape[0], int(idx[-1]) + pad + 1)]


def _build_prompt_text(text: str, style: Optional[str]) -> str:
    if _HAS_KHMER_TTS_HELPERS:
        return _ktts_build_prompt_text(text, style)
    if style and not text.lstrip().startswith("("):
        return f"({style.strip()}) {text}"
    return text


def _resolve_style_params(
    preset_name: Optional[str],
    style_override: Optional[str],
    cfg_override: Optional[float],
    steps_override: Optional[int],
) -> Tuple[Optional[str], float, int]:
    if _HAS_KHMER_TTS_HELPERS:
        return _ktts_resolve_style_params(PRESETS, preset_name, style_override, cfg_override, steps_override)
    p = PRESETS.get(preset_name or "", {})
    style = style_override if style_override is not None else p.get("style")
    cfg = float(cfg_override) if cfg_override is not None else float(p.get("cfg_value", 2.0))
    steps = int(steps_override) if steps_override is not None else int(p.get("inference_timesteps", 10))
    return style, cfg, steps


def _format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _build_srt(entries: List[Tuple[float, float, str]]) -> str:
    blocks = []
    for idx, (start, end, text) in enumerate(entries, start=1):
        blocks.append(f"{idx}\n{_format_srt_time(start)} --> {_format_srt_time(end)}\n{text.strip()}\n")
    return "\n".join(blocks)


def _ensure_wav_16k_mono(raw_bytes: bytes, filename: str = "ref.wav") -> Tuple[str, List[str]]:
    """Persist reference audio bytes to a temporary 16 kHz mono PCM WAV path."""
    ext = Path(filename or "ref.wav").suffix.lower() or ".wav"
    if not re.match(r"^\.[a-z0-9]{1,8}$", ext):
        ext = ".wav"
    tmp_files: List[str] = []
    fd_in, in_path = tempfile.mkstemp(prefix="vxc_in_", suffix=ext)
    os.close(fd_in)
    with open(in_path, "wb") as f:
        f.write(raw_bytes)
    tmp_files.append(in_path)

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        fd_out, out_path = tempfile.mkstemp(prefix="vxc_ref_", suffix=".wav")
        os.close(fd_out)
        tmp_files.append(out_path)
        proc = subprocess.run(
            [
                ffmpeg_bin, "-y", "-i", in_path,
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                out_path,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        if proc.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 44:
            return out_path, tmp_files

    if ext == ".wav":
        return in_path, tmp_files
    raise RuntimeError("Could not convert reference audio to 16 kHz WAV. Ensure ffmpeg is installed.")


_MODEL_LOCK = threading.Lock()
_LOADED_MODEL: Any = None
_LOADED_MODEL_ID: str = ""
_LOAD_ERROR: str = ""
_THREADS_CONFIGURED = False


def _configure_torch_threads() -> None:
    global _THREADS_CONFIGURED
    if _THREADS_CONFIGURED:
        return
    try:
        import torch  # type: ignore

        torch.set_num_threads(WORKER_THREADS)
        try:
            torch.set_num_interop_threads(max(1, min(4, WORKER_THREADS // 4)))
        except Exception:
            pass
    except Exception:
        pass
    _THREADS_CONFIGURED = True


def _get_or_load_model(model_id: str) -> Any:
    global _LOADED_MODEL, _LOADED_MODEL_ID, _LOAD_ERROR
    eff_model = (model_id or DEFAULT_MODEL).strip()
    if eff_model not in ALLOWED_MODELS:
        eff_model = DEFAULT_MODEL

    with _MODEL_LOCK:
        if _LOADED_MODEL is not None and _LOADED_MODEL_ID == eff_model:
            return _LOADED_MODEL
        _configure_torch_threads()
        t0 = time.time()
        print(f"[VoxCPM2 Worker] Loading model '{eff_model}' on device='{WORKER_DEVICE}' (threads={WORKER_THREADS})...", flush=True)
        try:
            if _HAS_KHMER_TTS_HELPERS:
                mdl = _ktts_load_voxcpm_model(
                    model_id=eff_model,
                    device=WORKER_DEVICE,
                    optimize=WORKER_OPTIMIZE,
                    fallback_cpu=True,
                )
            else:
                from voxcpm import VoxCPM  # type: ignore

                mdl = VoxCPM.from_pretrained(
                    eff_model,
                    load_denoiser=False,
                    device=WORKER_DEVICE,
                    optimize=WORKER_OPTIMIZE,
                )
            _LOADED_MODEL = mdl
            _LOADED_MODEL_ID = eff_model
            _LOAD_ERROR = ""
            print(f"[VoxCPM2 Worker] Loaded '{eff_model}' in {time.time() - t0:.1f}s", flush=True)
            return mdl
        except Exception as exc:
            _LOAD_ERROR = str(exc)
            raise


app = FastAPI(title="VoxCPM2 Khmer Local TTS Worker", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Sample-Rate", "X-Audio-Duration", "X-Srt-Base64", "X-Model-Id"],
)


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "online": True,
            "default_model": DEFAULT_MODEL,
            "loaded_model": _LOADED_MODEL_ID,
            "models": list(ALLOWED_MODELS),
            "device": WORKER_DEVICE,
            "threads": WORKER_THREADS,
            "presets": PRESETS,
            "load_error": _LOAD_ERROR,
        }
    )


@app.post("/preload")
def preload(model: str = Form(DEFAULT_MODEL)) -> JSONResponse:
    eff_model = (model or DEFAULT_MODEL).strip()
    if eff_model not in ALLOWED_MODELS:
        raise HTTPException(status_code=400, detail=f"Unsupported model: {eff_model}")
    try:
        t0 = time.time()
        _get_or_load_model(eff_model)
        return JSONResponse(
            {
                "ok": True,
                "loaded_model": _LOADED_MODEL_ID,
                "device": WORKER_DEVICE,
                "elapsed_sec": round(time.time() - t0, 2),
            }
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Model preload failed: {exc}")


@app.post("/synthesize")
def synthesize(
    text: str = Form(...),
    model: str = Form(DEFAULT_MODEL),
    preset: str = Form(""),
    style: str = Form(""),
    cfg_value: float = Form(2.0),
    inference_timesteps: int = Form(8),
    max_chars: int = Form(180),
    sentence_pause_ms: int = Form(180),
    prompt_text: str = Form(""),
    reference_wav: Optional[UploadFile] = File(None),
    prompt_wav: Optional[UploadFile] = File(None),
) -> Response:
    txt = (text or "").strip()
    if not txt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    if len(txt) > 5000:
        txt = txt[:5000]

    eff_model = (model or DEFAULT_MODEL).strip()
    if eff_model not in ALLOWED_MODELS:
        eff_model = DEFAULT_MODEL

    eff_preset = (preset or "").strip() or None
    eff_style_in = (style or "").strip() or None
    eff_cfg = max(0.5, min(5.0, float(cfg_value or 2.0)))
    eff_steps = max(2, min(30, int(inference_timesteps or 8)))
    eff_max_chars = max(40, min(400, int(max_chars or 180)))
    eff_pause_ms = max(0, min(2000, int(sentence_pause_ms if sentence_pause_ms is not None else 180)))
    eff_prompt_text = (prompt_text or "").strip()

    resolved_style, resolved_cfg, resolved_steps = _resolve_style_params(
        eff_preset,
        eff_style_in,
        eff_cfg,
        eff_steps,
    )

    tmp_files: List[str] = []
    ref_path: Optional[str] = None
    prm_path: Optional[str] = None
    try:
        if reference_wav is not None:
            raw_ref = reference_wav.file.read()
            if raw_ref:
                if len(raw_ref) > 20 * 1024 * 1024:
                    raise HTTPException(status_code=400, detail="Reference audio too large (max 20 MB)")
                ref_path, t_list = _ensure_wav_16k_mono(raw_ref, reference_wav.filename or "ref.wav")
                tmp_files.extend(t_list)

        if prompt_wav is not None:
            raw_prm = prompt_wav.file.read()
            if raw_prm:
                if len(raw_prm) > 20 * 1024 * 1024:
                    raise HTTPException(status_code=400, detail="Prompt audio too large (max 20 MB)")
                prm_path, t_list = _ensure_wav_16k_mono(raw_prm, prompt_wav.filename or "prompt.wav")
                tmp_files.extend(t_list)
        elif ref_path and eff_prompt_text:
            # Allow passing a single reference_wav + prompt_text for Ultimate Cloning
            prm_path = ref_path

        mdl = _get_or_load_model(eff_model)
        sample_rate = int(getattr(getattr(mdl, "tts_model", None), "sample_rate", 48000) or 48000)
        chunks = _split_sentences(txt, max_chars=eff_max_chars)
        if not chunks:
            raise HTTPException(status_code=400, detail="No synthesizable text found")

        pause_samples = int(sample_rate * (eff_pause_ms / 1000.0))
        silence = np.zeros(pause_samples, dtype=np.float32)
        segments: List[np.ndarray] = []
        srt_entries: List[Tuple[float, float, str]] = []
        cursor = 0.0

        with _MODEL_LOCK:
            for idx, chunk in enumerate(chunks):
                rendered_text = _build_prompt_text(chunk, resolved_style)
                gen_kwargs: Dict[str, Any] = {
                    "text": rendered_text,
                    "cfg_value": resolved_cfg,
                    "inference_timesteps": resolved_steps,
                }
                if ref_path:
                    gen_kwargs["reference_wav_path"] = ref_path
                if prm_path and eff_prompt_text:
                    gen_kwargs["prompt_wav_path"] = prm_path
                    gen_kwargs["prompt_text"] = eff_prompt_text

                wav = np.asarray(mdl.generate(**gen_kwargs), dtype=np.float32).squeeze()
                wav = _trim_silence(wav, sample_rate)
                chunk_dur = float(wav.shape[0]) / float(sample_rate) if wav.size > 0 else 0.0
                srt_entries.append((cursor, cursor + max(0.2, chunk_dur), chunk))
                segments.append(wav)
                cursor += chunk_dur
                if idx < len(chunks) - 1 and pause_samples > 0:
                    segments.append(silence)
                    cursor += float(pause_samples) / float(sample_rate)

        merged = np.concatenate(segments) if segments else np.zeros(int(sample_rate * 0.2), dtype=np.float32)
        merged = np.clip(merged, -1.0, 1.0)
        total_dur = float(merged.shape[0]) / float(sample_rate)

        buf = io.BytesIO()
        sf.write(buf, merged, sample_rate, format="WAV", subtype="PCM_16")
        wav_bytes = buf.getvalue()

        srt_text = _build_srt(srt_entries)
        srt_b64 = base64.b64encode(srt_text.encode("utf-8")).decode("ascii")

        return Response(
            content=wav_bytes,
            media_type="audio/wav",
            headers={
                "X-Sample-Rate": str(sample_rate),
                "X-Audio-Duration": f"{total_dur:.3f}",
                "X-Srt-Base64": srt_b64,
                "X-Model-Id": eff_model,
                "Cache-Control": "no-store",
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"VoxCPM2 synthesis failed: {exc}")
    finally:
        for p in tmp_files:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


if __name__ == "__main__":
    host = os.environ.get("VOXCPM_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("VOXCPM_PORT", "8790"))
    print(f"=== VoxCPM2 Khmer Worker listening on http://127.0.0.1:{port} (device={WORKER_DEVICE}, threads={WORKER_THREADS}) ===", flush=True)
    uvicorn.run(app, host=host, port=port)
