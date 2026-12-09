"""Request and file boundaries for the single-user localhost server."""
from pathlib import Path

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse


VIDEO_SUFFIXES = frozenset({".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".flv", ".m4v"})
SERVED_SUFFIXES = VIDEO_SUFFIXES | {".srt", ".ass", ".wav", ".mp3", ".m4a", ".ogg", ".png", ".jpg", ".jpeg", ".webp"}
MAX_SRT_CHARS = 2_000_000


def is_network_path(value):
    return str(value).replace("\\", "/").startswith("//")


class LocalRequestGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        scope_type = scope["type"]
        if scope_type == "websocket":
            headers = Headers(scope=scope)
            http_scheme = "https" if scope.get("scheme") == "wss" else "http"
            expected_origin = f'{http_scheme}://{headers.get("host", "")}'
            origin = headers.get("origin")
            if (origin is not None and origin != expected_origin) or headers.get("sec-fetch-site") == "cross-site":
                await send({"type": "websocket.close", "code": 1008})
                return
            return await self.app(scope, receive, send)
        if scope_type != "http":
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        expected_origin = f'{scope["scheme"]}://{headers.get("host", "")}'
        origin = headers.get("origin")
        path = scope["path"]
        cross_site = headers.get("sec-fetch-site") == "cross-site"
        if (origin is not None and origin != expected_origin) or (
            cross_site and (scope["method"] not in {"GET", "HEAD"} or path.startswith("/gradio_api/"))
        ):
            return await PlainTextResponse("Nguồn yêu cầu không được phép.", status_code=403)(scope, receive, send)

        if path.startswith(("/gradio_api/proxy=", "/proxy=")):
            return await PlainTextResponse("Tuyến proxy không được phép.", status_code=403)(scope, receive, send)

        for prefix in ("/gradio_api/file=", "/file="):
            if path.startswith(prefix):
                target = path[len(prefix):]
                filename = Path(target)
                if is_network_path(target) or target.lower().startswith(("http:", "https:")) or (
                    filename.suffix.lower() not in SERVED_SUFFIXES and not filename.name.lower().endswith(".validation.json")
                ):
                    return await PlainTextResponse("Loại tệp không được phép.", status_code=403)(scope, receive, send)
                break

        async def send_headers(message):
            if message["type"] == "http.response.start":
                response = MutableHeaders(scope=message)
                response["X-Content-Type-Options"] = "nosniff"
                response["X-Frame-Options"] = "DENY"
                response["Referrer-Policy"] = "no-referrer"
                response["Cross-Origin-Resource-Policy"] = "same-origin"
            await send(message)

        return await self.app(scope, receive, send_headers)
