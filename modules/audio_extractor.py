from modules.video_burner import run_ffmpeg_with_logs
import sys
import subprocess
import json
import shutil
from pathlib import Path
from typing import Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

def check_has_audio(input_path: str | Path) -> Tuple[bool, str]:
    """
    Checks if the media file has an audio stream using ffprobe.
    Returns (has_audio, audio_codec_name).
    """
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(input_path)
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace"
        )
        codec = res.stdout.strip()
        if codec:
            return True, codec
        return False, "Không có luồng âm thanh"
    except Exception as e:
        print(f"[AudioExtractor] Warning: ffprobe check failed: {e}")
        return True, "unknown"

def get_media_duration(input_path: str | Path) -> float:
    """Get media duration in seconds using ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(input_path)
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True
        )
        return float(result.stdout.strip())
    except Exception as e:
        print(f"[AudioExtractor] Warning: Could not get duration via ffprobe: {e}")
        return 0.0

def extract_audio(input_media: str | Path, output_wav: Optional[str | Path] = None) -> Path:
    """
    Extracts audio from video file and converts to 16kHz Mono WAV,
    the optimal format for Whisper / Faster-Whisper.
    """
    input_path = Path(input_media).resolve()
    if not input_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file đầu vào: {input_path}")

    # Check if the file actually has audio
    has_audio, codec = check_has_audio(input_path)
    if not has_audio:
        raise ValueError(f"Video '{input_path.name}' không có luồng âm thanh (No Audio Stream). Vui lòng chọn video có tiếng nói để tạo phụ đề!")

    if output_wav is None:
        output_path = input_path.parent / f"{input_path.stem}_audio16k.wav"
    else:
        output_path = Path(output_wav).resolve()

    output_path.parent.mkdir(parents=True, exist_ok=True)

    # -vn: disable video
    # -map 0:a:0: map first audio stream explicitly
    # -acodec pcm_s16le: 16-bit uncompressed WAV
    # -ar 16000: 16kHz sample rate
    # -ac 1: mono channel
    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_path),
        "-map", "0:a:0",
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        str(output_path)
    ]

    print(f"[AudioExtractor] Trích xuất âm thanh ({codec}): {input_path.name} -> {output_path.name}...")
    res = run_ffmpeg_with_logs(cmd)

    if res.returncode != 0:
        err_msg = (res.stderr or "").strip()
        if not err_msg:
            err_msg = (res.stdout or "").strip() or "Lỗi không xác định từ FFmpeg."
        # Keep the most relevant lines
        lines = [line.strip() for line in err_msg.splitlines() if line.strip() and not line.startswith("ffmpeg version") and not line.startswith("  built with") and not line.startswith("  configuration:")]
        meaningful_err = "\n".join(lines[-4:]) if lines else err_msg
        raise RuntimeError(f"FFmpeg tách âm thanh thất bại:\n{meaningful_err}")

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"File âm thanh tạo ra bị rỗng: {output_path}")

    print(f"[AudioExtractor] Đã trích xuất âm thanh thành công: {output_path} ({output_path.stat().st_size} bytes)")
    return output_path
