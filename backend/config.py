import os
import secrets
from dotenv import load_dotenv

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_CACHE_DIR = os.path.join(_BACKEND_DIR, ".cache")
_HF_CACHE_DIR = os.path.join(_CACHE_DIR, "huggingface")
_TORCH_CACHE_DIR = os.path.join(_CACHE_DIR, "torch")

# Keep all model downloads and caches inside D:\Projects\Meeting-Bot\backend\.cache (never C:\Users\<user>\.cache)
os.environ.setdefault("HF_HOME", _HF_CACHE_DIR)
os.environ.setdefault("HF_HUB_CACHE", os.path.join(_HF_CACHE_DIR, "hub"))
os.environ.setdefault("TORCH_HOME", _TORCH_CACHE_DIR)
os.environ.setdefault("XDG_CACHE_HOME", _CACHE_DIR)
os.makedirs(os.environ["HF_HUB_CACHE"], exist_ok=True)
os.makedirs(os.environ["TORCH_HOME"], exist_ok=True)

# Load environment variables from backend/.env first, then fallback to cwd/root .env
load_dotenv(os.path.join(_BACKEND_DIR, ".env"))
load_dotenv()

class Config:
    """Configuration class for VibeNote application."""
    DEBUG = os.environ.get("DEBUG", "False").lower() in ("true", "1", "yes")
    _raw_secret = os.environ.get("SECRET_KEY", "").strip()
    if not _raw_secret or _raw_secret.startswith("replace_with_"):
        if DEBUG or os.environ.get("TESTING", "").lower() in ("true", "1", "yes"):
            _raw_secret = secrets.token_hex(32)
        else:
            raise RuntimeError("SECRET_KEY environment variable must be set when DEBUG=False.")
    SECRET_KEY = _raw_secret

    # Allowed CORS & Socket.IO origins (comma-separated)
    _raw_origins = os.environ.get("CORS_ORIGINS", "http://localhost:5000,http://127.0.0.1:5000")
    CORS_ORIGINS = [o.strip() for o in _raw_origins.split(",") if o.strip()]

    # API Keys
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
    GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
    
    # Hugging Face Token (for pyannote.audio)
    HF_TOKEN = os.environ.get("HF_TOKEN", "")
    
    # App Settings
    PORT = int(os.environ.get("PORT", 5000))
    
    # File Upload Settings
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", "uploads")
    MAX_CONTENT_LENGTH = int(os.environ.get("MAX_CONTENT_LENGTH", 50 * 1024 * 1024)) # 50 MB default
    ALLOWED_AUDIO_EXTENSIONS = frozenset({"wav", "mp3", "webm", "ogg", "m4a", "flac", "mp4", "aac"})

    # CPU-only Speech Transcription Settings (faster-whisper)
    WHISPER_LIVE_MODEL = os.environ.get("WHISPER_LIVE_MODEL", "tiny")
    WHISPER_UPLOAD_MODEL = os.environ.get("WHISPER_UPLOAD_MODEL", "base")
    WHISPER_CPU_THREADS = int(os.environ.get("WHISPER_CPU_THREADS", "4"))
    QUEUE_BEHIND_THRESHOLD = int(os.environ.get("QUEUE_BEHIND_THRESHOLD", "2"))

    # CPU-only Speech & Text Emotion Settings (ONNX INT8)
    ENABLE_LIVE_AUDIO_EMOTION = os.environ.get("ENABLE_LIVE_AUDIO_EMOTION", "True").lower() in ("true", "1", "yes")
