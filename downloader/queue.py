import os
import subprocess
import sys
import threading
import time

from . import config, store


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                           timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
    else:
        import signal
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass


class Supervisor:
    def __init__(self, python=sys.executable):
        self.python = python
        self.stop_event = threading.Event()
        self.children = {}
        self.lock = threading.RLock()
        self.thread = threading.Thread(target=self.run, name="linkflow-scheduler", daemon=True)

    def start(self):
        store.recover()
        self.thread.start()

    def run(self):
        while not self.stop_event.wait(.5):
            try:
                with self.lock:
                    for job_id, (process, started) in list(self.children.items()):
                        job = store.get(job_id)
                        if job and job["state"] == "canceled":
                            stop_process(process)
                        else:
                            timeout = 120 if job and job["state"] == "inspecting" else 1800
                            if time.monotonic() - started > timeout:
                                stop_process(process)
                                store.update(job_id, state="failed", error_code="TIMEOUT", message="Nguồn phản hồi quá lâu. Hãy thử lại hoặc cập nhật phiên truy cập.", speed=0)
                        if process.poll() is not None:
                            current = store.get(job_id)
                            if current and current["state"] in {"inspecting", "downloading", "processing"}:
                                store.update(job_id, state="failed", error_code="WORKER_EXIT", message="Worker dừng ngoài dự kiến. Bạn có thể thử lại.", speed=0)
                            del self.children[job_id]
                    try:
                        limit = max(1, int(store.settings().get("concurrency", 2)))
                    except (TypeError, ValueError):
                        limit = 2
                    while len(self.children) < limit and not self.stop_event.is_set():
                        job = store.claim()
                        if not job:
                            break
                        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
                        try:
                            process = subprocess.Popen([self.python, "-X", "utf8", "-m", "downloader.engine_worker", job["id"], job["mode"]],
                                                       cwd=config.ROOT, env=os.environ.copy(), stdin=subprocess.DEVNULL,
                                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
                            self.children[job["id"]] = (process, time.monotonic())
                        except OSError:
                            store.update(job["id"], state="failed", error_code="WORKER_START", message="Không khởi động được worker tải.")
            except Exception:
                # Never let a transient DB/OS error kill the background scheduler thread.
                continue

    def cancel(self, job_id):
        with self.lock:
            child = self.children.get(job_id)
            if child:
                stop_process(child[0])
                del self.children[job_id]
            store.update(job_id, state="canceled", message="Đã hủy tác vụ", speed=0, eta=None)

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=5)
        with self.lock:
            for process, _ in self.children.values():
                stop_process(process)
            self.children.clear()
        # Active records intentionally survive and are recovered at next start.
