"""Local speech recognition, independent of the browser's speech service."""
import io
import os
import re
import threading
from pathlib import Path

from fastapi import HTTPException
from call_speech import simplified_chinese


MODEL_DIR = Path(__file__).parent / "models" / "whisper"
_model = None
_load_lock = threading.Lock()
_transcribe_lock = threading.Lock()


def speech_model():
    global _model
    with _load_lock:
        if _model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError:
                raise HTTPException(503, "Voice recognition needs the updated requirements. Install them and restart PaperTalkthrough.")
            try:
                name = os.getenv("STT_MODEL") or "base"
                if name in ("tiny.en", "base.en", "small.en", "medium.en"):
                    name = name.removesuffix(".en")
                options = dict(device="cpu", compute_type="int8", cpu_threads=4, download_root=str(MODEL_DIR))
                model = WhisperModel(name, **options)
                if not model.model.is_multilingual:
                    model = WhisperModel("base", **options)
            except Exception:
                raise HTTPException(503, "Voice recognition could not start. Check your connection for the first model download, then try Call again.")
            _model = model
    return _model


def transcribe_audio(data, language=None):
    if not data:
        raise HTTPException(400, "No recording was received. Try speaking again.")
    if len(data) > 6 * 1024 * 1024:
        raise HTTPException(413, "This recording is too long. Ask your question in shorter parts.")
    # New calls omit the language on every recording. Older clients can still send a hint.
    hint = (language or "auto").strip().lower().replace("_", "-").split("-")[0]
    hint = {"auto": None, "jv": "jw", "nb": "no", "fil": "tl", "cmn": "zh"}.get(hint, hint)
    if hint and not re.fullmatch(r"[a-z]{2,3}", hint):
        raise HTTPException(400, "Invalid speech language.")
    model = speech_model()
    if hint and hint not in model.supported_languages:
        raise HTTPException(400, "This speech language is unavailable. Use automatic detection.")
    with _transcribe_lock:
        try:
            segments, info = model.transcribe(io.BytesIO(data), language=hint, task="transcribe", beam_size=1,
                                             vad_filter=True, condition_on_previous_text=False)
            if info.duration > 45:
                raise HTTPException(413, "This recording is too long. Ask your question in shorter parts.")
            text = " ".join(segment.text.strip() for segment in segments).strip()
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "The recording could not be read. Try speaking again.")
    detected = info.language if text else None
    return {"text": simplified_chinese(text, detected), "language": detected}
