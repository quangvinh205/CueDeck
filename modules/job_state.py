"""Atomic, credential-free checkpoints and cooperative cancellation."""
import json
import os
import threading
import uuid
from contextvars import ContextVar
from pathlib import Path

cancel_event = ContextVar("cancel_event", default=None)


def check_cancelled():
    event = cancel_event.get()
    if event is not None and event.is_set():
        raise InterruptedError("Đã hủy tác vụ. Các câu đã tạo được giữ để tiếp tục.")


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
