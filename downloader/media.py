"""Finalize downloads as genuine, browser-friendly MP4 files."""
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path


class MediaError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def name_by_download_date(source, directory, *, completed_at=None):
    """Publish a date-named MP4 without overwriting another download."""
    source, directory = Path(source), Path(directory)
    local_time = completed_at or datetime.now(timezone(timedelta(hours=7)))
    stamp = local_time.astimezone(timezone(timedelta(hours=7))).strftime('%d-%m-%y')
    index = 1
    while True:
        suffix = '' if index == 1 else f'_{index:02d}'
        destination = directory / f'{stamp}{suffix}.mp4'
        # Lexical comparison avoids opening another worker's reserved file on Windows.
        if source.absolute() == destination.absolute():
            return source
        try:
            # Exclusive creation reserves the name across concurrent workers.
            with destination.open('xb'):
                pass
        except FileExistsError:
            index += 1
            continue
        try:
            os.replace(source, destination)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        return destination


def probe(path, *, format_whitelist=None):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise MediaError("FFMPEG", "Cần FFprobe để kiểm tra file MP4.")
    command = [ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe"]
    if format_whitelist:
        command.extend(["-format_whitelist", format_whitelist])
    command.extend(["-show_streams", "-show_format", "-of", "json", str(path)])
    try:
        result = subprocess.run(command,
                                capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise MediaError("FFMPEG", "FFprobe kiểm tra file quá thời gian cho phép.") from None
    try:
        data = json.loads(result.stdout)
    except (ValueError, UnicodeDecodeError):
        data = {}
    if result.returncode or not any(s.get("codec_type") == "video" for s in data.get("streams", [])):
        raise MediaError("FILE_INVALID", "File nguồn chưa có luồng video hợp lệ để chuyển MP4.")
    return data


def ensure_mp4(source):
    source = Path(source)
    data = probe(source)
    video_streams = [s for s in data["streams"] if s.get("codec_type") == "video"]
    non_pic = [s for s in video_streams if not (s.get("disposition") or {}).get("attached_pic")]
    video = non_pic[0] if non_pic else video_streams[0]
    audio = next((s for s in data["streams"] if s.get("codec_type") == "audio"), None)
    copy_video = video.get("codec_name") == "h264" and video.get("pix_fmt") in {"yuv420p", "yuvj420p"}
    copy_audio = audio is None or audio.get("codec_name") == "aac"
    mp4_container = "mp4" in data.get("format", {}).get("format_name", "").split(",")
    if source.suffix.lower() == ".mp4" and mp4_container and copy_video and copy_audio:
        return source
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MediaError("FFMPEG", "Cần FFmpeg để lưu video dưới dạng MP4.")
    destination = source.with_suffix(".mp4")
    temporary = destination.with_suffix(".mp4.part")
    video_map = "0:v:0" if video is video_streams[0] or "index" not in video else f"0:{video['index']}"
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
               "-protocol_whitelist", "file,pipe", "-i", str(source),
               "-map", video_map, "-map", "0:a:0?"]
    command += ["-c:v", "copy"] if copy_video else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    command += ["-c:a", "copy"] if copy_audio else ["-c:a", "aac", "-b:a", "192k"]
    command += ["-movflags", "+faststart", "-f", "mp4", str(temporary)]
    try:
        result = subprocess.run(command, capture_output=True, timeout=1800,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        temporary.unlink(missing_ok=True)
        raise MediaError("FFMPEG", "Chuyển đổi sang MP4 quá thời gian cho phép. File nguồn vẫn được giữ để thử lại.") from None
    if result.returncode:
        temporary.unlink(missing_ok=True)
        raise MediaError("FFMPEG", "Không chuyển được video sang MP4. File nguồn vẫn được giữ để thử lại.")
    try:
        output = probe(temporary)
        if "mp4" not in output.get("format", {}).get("format_name", "").split(","):
            raise MediaError("FILE_INVALID", "File chuyển đổi chưa phải định dạng MP4 hợp lệ.")
        if audio and not any(s.get("codec_type") == "audio" for s in output["streams"]):
            raise MediaError("FILE_INVALID", "File chuyển đổi bị thiếu âm thanh. File nguồn vẫn được giữ.")
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return destination
