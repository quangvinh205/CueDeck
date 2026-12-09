"""Connect the existing download queue to the Vietsub workspace."""
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from downloader import config, sessions, store
from downloader.queue import Supervisor
from downloader.security import extract_urls, normalize_url


@contextmanager
def run_downloader():
    config.prepare()
    python = Path(os.environ.get("VINI_DOWNLOAD_PYTHON", sys.executable)).resolve()
    if not python.is_file():
        raise RuntimeError("Không tìm thấy Python cho bộ tải video. Xem README.md.")
    with (config.DATA / ".instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("CueDeck đã mở. Hãy dùng cửa sổ đang chạy.") from None
        store.init()
        supervisor = Supervisor(python=str(python))
        supervisor.start()
        try:
            yield supervisor
        finally:
            supervisor.close()


def submit_download(text, quality):
    if not text or len(text) > 30000:
        raise ValueError("Hãy dán một link video hợp lệ.")
    urls = extract_urls(text)
    if len(urls) != 1:
        raise ValueError("Hãy dán một link video hoặc nội dung chia sẻ có chứa một link.")
    url, platform = normalize_url(urls[0])
    if quality not in {"best", "1080", "720", "480"}:
        raise ValueError("Chất lượng tải không hợp lệ.")
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        raise ValueError("Cần FFmpeg và FFprobe trong PATH để lưu video MP4.")
    jobs = store.jobs()
    for job in jobs:
        if job["url"] == url and job["quality"] == quality and store.completed_video(job):
            return job["id"]
    if sum(job["state"] in config.ACTIVE for job in jobs) >= 100:
        raise ValueError("Hàng đợi đã đầy. Hãy đợi các tác vụ đang tải.")
    job, _ = store.create(url, platform, quality, auto_start=True)
    if job["state"] == "ready":
        store.update(job["id"], state="queued", auto_start=1, message="Đang chờ tải")
    elif job["state"] in {"pending", "inspecting"} and not job.get("auto_start"):
        store.update(job["id"], auto_start=1)
    return job["id"]


def retry_download(job_id):
    job = store.get(job_id)
    missing = job and job['state'] == 'completed' and not store.completed_video(job)
    if not job or (job["state"] not in {"failed", "canceled", "waiting_auth"} and not missing):
        raise ValueError("Chỉ thử lại tác vụ đã lỗi, đã hủy hoặc cần phiên truy cập.")
    store.update(job_id, state="pending", message="Đang phân tích lại", progress=0, downloaded=0,
                 total=0, speed=0, eta=None, file_path="", file_size=0, attempt=0,
                 error_code="", retry_at=0, auto_start=1)


def save_download_session(platform, cookie):
    if platform not in config.PLATFORMS:
        raise ValueError("Hãy chọn nền tảng trước khi lưu phiên truy cập.")
    cookie = cookie or ""
    sessions.save(platform, cookie)
    return "Đã lưu phiên truy cập." if cookie.strip() else "Đã xóa phiên truy cập."
