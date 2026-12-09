"""Per-user Windows DPAPI settings, excluded from source control."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import uuid

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = PROJECT_ROOT / "data" / "local-settings.bin"
FIELDS = {"ai_base_url", "ai_api_key", "ai_model", "gemini_api_key", "google_tts_api_key"}


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _protect(data, decrypt=False):
    if os.name != "nt":
        raise RuntimeError("Lưu key mã hóa hiện chỉ hỗ trợ Windows.")
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    function.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise RuntimeError("Windows không thể mở/lưu cấu hình mã hóa cho tài khoản hiện tại.")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def load_settings(path=SETTINGS_PATH):
    path = Path(path)
    if not path.exists():
        return {}
    raw = path.read_bytes()
    if not raw.startswith(b"SVSET1"):
        raise ValueError("File cấu hình lưu bị hỏng hoặc không đúng định dạng.")
    data = json.loads(_protect(raw[6:], decrypt=True))
    if not isinstance(data, dict):
        raise ValueError("Cấu hình không hợp lệ.")
    return {key: value for key, value in data.items() if key in FIELDS and isinstance(value, str)}


def save_settings(settings, path=SETTINGS_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {key: str(value or "").strip() for key, value in settings.items() if key in FIELDS}
    encrypted = b"SVSET1" + _protect(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(encrypted)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save_api_settings(ai_base_url, ai_api_key, ai_model, gemini_api_key, google_tts_api_key):
    save_settings(dict(zip(("ai_base_url", "ai_api_key", "ai_model", "gemini_api_key", "google_tts_api_key"),
                           (ai_base_url, ai_api_key, ai_model, gemini_api_key, google_tts_api_key))))
    return "✅ Đã lưu cấu hình trên máy. Lần sau mở ứng dụng sẽ tự điền lại."


def load_api_settings_ui():
    try:
        saved = load_settings()
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"[LocalSettings] Warning: could not load saved API settings: {exc}", flush=True)
        saved = {}
    return (saved.get("ai_base_url", "https://generativelanguage.googleapis.com/v1beta/openai/"),
            saved.get("ai_api_key", ""), saved.get("ai_model", "gemini-3.5-flash-lite"),
            saved.get("gemini_api_key", os.getenv("GEMINI_API_KEY", "")), saved.get("google_tts_api_key", ""))
