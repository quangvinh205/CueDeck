"""Session-scoped progress that stays visible outside Gradio loading overlays."""
from contextvars import ContextVar
from threading import Lock
from time import monotonic

_session = ContextVar('task_progress_session', default=None)
_tasks = {}
_lock = Lock()


def begin_task(session, label):
    now = monotonic()
    with _lock:
        for key in list(_tasks):
            if now - _tasks[key]['updated'] > 3600:
                del _tasks[key]
        _tasks[session] = dict(state='running', message=label, fraction=None, started=now, updated=now)
    return _session.set(session)


def task_progress(message, fraction=None, *, state='running', session=None):
    key = session or _session.get()
    if not key:
        return
    with _lock:
        if key in _tasks:
            _tasks[key].update(message=str(message), fraction=fraction, state=state, updated=monotonic())


def end_task(token, *, error=None, canceled=False):
    key = _session.get()
    with _lock:
        row = _tasks.get(key)
        if row:
            if canceled:
                row.update(state='canceled', message='Đã dừng tác vụ. Kịch bản và các câu đã tạo được giữ lại.')
            elif error:
                row.update(state='error', message=str(error))
            elif row['state'] != 'attention':
                row.update(state='done', message='Tác vụ đã hoàn tất. Xem kết quả bên dưới.', fraction=1)
            row['updated'] = monotonic()
    _session.reset(token)


def task_snapshot(session):
    with _lock:
        row = dict(_tasks[session]) if session in _tasks else None
    if row:
        row['elapsed'] = int((monotonic() if row['state'] in {'running', 'canceling'} else row['updated']) - row['started'])
    return row
