"""Safe per-job phase messages, including inside asyncio and worker threads."""
from contextvars import ContextVar

reporter = ContextVar("linkflow_phase_reporter", default=None)


def phase(message):
    callback = reporter.get()
    if callback:
        callback(message)
