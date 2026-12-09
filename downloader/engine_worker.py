"""One process per task: blocked network calls never freeze the web server."""
import json
import logging
import os
import shutil
import subprocess
import sys
import time

from . import config, store
from .adapters import classify_error, download_video, inspect_video, EngineError
from .security import install_network_guard
from .progress import reporter


def verify_file(path):
    if not path.is_file() or path.stat().st_size < 256:
        raise EngineError("FILE_INVALID", "File tải về trống hoặc chưa hoàn chỉnh.")
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise EngineError("FFMPEG", "Cần FFprobe (đi kèm FFmpeg) để kiểm tra file đầu ra.")
    try:
        result = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
                                 "-show_entries", "stream=codec_type", "-of", "json", str(path)],
                                capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise EngineError("FFMPEG", "FFprobe kiểm tra file quá thời gian cho phép.") from None
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except (ValueError, UnicodeDecodeError):
        streams = []
    if result.returncode or not any(s.get("codec_type") == "video" for s in streams):
        raise EngineError("FILE_INVALID", "File đầu ra không có luồng hình hợp lệ.")


def main(job_id, mode):
    # Upstream debug logs can include signed URLs. Do not persist them.
    logging.disable(logging.CRITICAL)
    install_network_guard()
    job = store.get(job_id)
    if not job:
        return
    reporter.set(lambda message: store.update(job_id, message=message))
    last_update = 0

    def progress(data):
        nonlocal last_update
        now = time.monotonic()
        status = data.get("status")
        if status == "finished":
            store.update(job_id, state="processing", message="Đang hoàn thiện file MP4", progress=99, speed=0, eta=None)
            return
        if status != "downloading":
            return
        if now - last_update < .5:
            return
        last_update = now
        downloaded = max(0, data.get("downloaded_bytes") or 0)
        total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
        pct = min(98, max(0, downloaded / total * 98)) if total > 0 else 0
        store.update(job_id, state="downloading", message="Đang tải video", downloaded=downloaded,
                     total=total, progress=pct,
                     speed=data.get("speed") or 0, eta=data.get("eta"))

    try:
        if mode == "inspect":
            details = inspect_video(job)
            # Deduplicate different share links after the platform video ID is known.
            if details.get("video_id"):
                with store.connection() as db:
                    duplicates = db.execute(
                        "SELECT state,file_path FROM jobs WHERE platform=? AND video_id=? AND quality=? AND id!=? "
                        "AND state NOT IN ('failed','canceled','waiting_auth') ORDER BY created DESC",
                        (job["platform"], details["video_id"], job["quality"], job_id),
                    ).fetchall()
                for duplicate in duplicates:
                    existing = store.completed_video(duplicate)
                    if existing:
                        store.update(job_id, **details, state="completed", message="Đã có video trên máy",
                                     progress=100, file_path=str(existing), file_size=existing.stat().st_size, error_code="")
                        return
                if any(duplicate["state"] != "completed" for duplicate in duplicates):
                    raise EngineError("DUPLICATE", "Video này đang tải. Chọn tác vụ đã có trong lịch sử tải.")
            current = store.get(job_id)
            if not current or current["state"] == "canceled":
                return
            auto_start = current["auto_start"]
            store.update(job_id, **details, state="queued" if auto_start else "ready",
                         message="Đang chờ tải" if auto_start else "Sẵn sàng — chọn chất lượng và tải", error_code="")
        else:
            config.prepare()
            if shutil.disk_usage(config.DOWNLOADS).free < 200 * 1024 ** 2:
                raise EngineError("DISK_FULL", "Cần tối thiểu 200 MB trống để bắt đầu tải.")
            path = download_video(job, progress)
            store.update(job_id, state="processing", message="Đang kiểm tra file", progress=99, speed=0)
            verify_file(path)
            store.update(job_id, state="completed", message="Video đã sẵn sàng", progress=100,
                         file_path=str(path.resolve()), file_size=path.stat().st_size, speed=0, eta=None, error_code="")
    except Exception as exc:
        current = store.get(job_id)
        if not current or current["state"] == "canceled":
            return
        code, message = classify_error(exc)
        if code in {"NETWORK", "SOURCE_BUSY"} and job["attempt"] < 2:
            delay = 5 if code == "SOURCE_BUSY" else 10 * (job["attempt"] + 1)
            store.update(job_id, state="retry_wait", attempt=job["attempt"] + 1, retry_at=time.time() + delay,
                         message=message + " Sẽ tự thử lại.", error_code=code, speed=0, eta=None)
        else:
            store.update(job_id, state="waiting_auth" if code == "AUTH_REQUIRED" else "failed", error_code=code, message=message, speed=0, eta=None)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
