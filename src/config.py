# Sub_video Configuration

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"

TEMP_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# Hardware and Model Settings
# GTX 1650 has 4GB VRAM.
# For 4GB VRAM:
# - model: 'small' or 'base' is super fast and low VRAM
# - compute_type: 'int8_float16' or 'float16' on CUDA, 'int8' on CPU
DEFAULT_WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
DEFAULT_DEVICE = os.getenv("DEVICE", "cuda") # or 'cpu'
DEFAULT_COMPUTE_TYPE = os.getenv("COMPUTE_TYPE", "float16")

# Gemini API for Translation
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
