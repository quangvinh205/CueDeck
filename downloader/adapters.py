"""Original adapters around upstream engines; no upstream implementation copied."""
import asyncio
import importlib.util
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path

from . import config, sessions
from .security import normalize_url
from .media import MediaError, ensure_mp4, name_by_download_date
from . import douyin_guest
from .progress import phase

SAFE_PROTOCOLS = {"http", "https", "http_dash_segments", "m3u8_native"}


class EngineError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def classify_error(exc):
    if isinstance(exc, (EngineError, MediaError, douyin_guest.DouyinError)):
        return exc.code, exc.message
    text = str(exc).lower()
    if "đã chặn" in text:
        return "BLOCKED_URL", "Đã chặn kết nối tới địa chỉ mạng nội bộ."
    name = type(exc).__name__
    if isinstance(exc, TimeoutError) or name == "APITimeoutError":
        return "NETWORK", "Nguồn phản hồi quá chậm. Hãy kiểm tra mạng rồi thử lại."
    if name == "APIConnectionError":
        return "NETWORK", "Không kết nối được nguồn video. Kiểm tra mạng rồi thử lại."
    if name == "APIUnauthorizedError":
        return "UPSTREAM_REJECTED", "Douyin từ chối yêu cầu từ phiên hiện tại."
    if name in {"APIResponseError", "APIRetryExhaustedError"}:
        return "ENGINE_CHANGED", "Douyin chưa trả dữ liệu video hợp lệ. Cấu trúc nguồn hoặc phiên truy cập có thể đã thay đổi."
    if name == "APIRateLimitError":
        return "RATE_LIMITED", "Nền tảng đang giới hạn yêu cầu. Hãy chờ rồi thử lại."
    if any(s in text for s in ["cookie", "sign in", "login", "log in", "authentication", "验证码"]):
        return "AUTH_REQUIRED", "Nguồn yêu cầu phiên truy cập mới. Hãy thêm/cập nhật cookie trong Cài đặt rồi thử lại."
    if any(s in text for s in ["429", "rate limit", "too many"]):
        return "RATE_LIMITED", "Nền tảng đang giới hạn yêu cầu. Hãy chờ rồi thử lại."
    if any(s in text for s in ["private", "removed", "unavailable", "not available", "404", "deleted"]):
        return "UNAVAILABLE", "Video không còn tồn tại, riêng tư hoặc chưa truy cập được từ máy này."
    if any(s in text for s in ["no space", "disk full", "errno 28"]):
        return "DISK_FULL", "Ổ đĩa không còn đủ dung lượng."
    if any(s in text for s in ["timed out", "timeout", "resolve", "connection", "network", "getaddrinfo"]):
        return "NETWORK", "Không kết nối được nguồn video. Kiểm tra mạng rồi thử lại."
    if "ffmpeg" in text:
        return "FFMPEG", "Chưa tìm thấy FFmpeg hoặc ghép file không thành công. Kiểm tra Cài đặt."
    if "unsupported url" in text:
        return "UNSUPPORTED", "Loại link này chưa được engine hỗ trợ. Hãy dùng link video đơn."
    return "ENGINE_CHANGED", "Engine chưa xử lý được video này. Nguồn có thể đã thay đổi; hãy thử cookie mới hoặc engine khác."


class QuietLogger:
    def debug(self, *args): pass
    def warning(self, *args): pass
    def error(self, *args): pass


def choose_format(quality, ffmpeg=True):
    height = "" if quality == "best" else f"[height<={int(quality)}]"
    protocol = "[protocol^=http]"
    if ffmpeg:
        return f"bestvideo{height}{protocol}+bestaudio{protocol}/best{height}{protocol}/best{height}[protocol=m3u8_native]"
    return f"best{height}{protocol}/best{height}[protocol=m3u8_native]"


def ydl_options(platform, quality="best", progress=None, job_id=None):
    opts = {
        "quiet": True, "no_warnings": True, "logger": QuietLogger(),
        "noplaylist": True, "skip_download": False, "cachedir": False,
        "socket_timeout": 25, "retries": 2, "fragment_retries": 2,
        "extractor_retries": 1, "proxy": "", "windowsfilenames": True,
        "hls_prefer_native": True, "concurrent_fragment_downloads": 1,
        "format": choose_format(quality, bool(shutil.which("ffmpeg"))),
        "merge_output_format": "mp4", "overwrites": False,
        "max_filesize": 4 * 1024 ** 3,
        # Do not load arbitrary config/plugins supplied outside this app.
        "allowed_extractors": ["default", "-generic"],
        "js_runtimes": {"node": {}} if shutil.which("node") else {},
    }
    if progress:
        opts["progress_hooks"] = [progress]
    if job_id:
        dest = config.DOWNLOADS / job_id
        dest.mkdir(parents=True, exist_ok=True)
        opts["outtmpl"] = str(dest / "%(title).100B [%(id)s].%(ext)s")
    return opts


def create_ydl(platform, **kwargs):
    from yt_dlp import YoutubeDL
    ydl = YoutubeDL(ydl_options(platform, **kwargs))
    # curl performs DNS outside Python's socket guard. Keep native networking.
    curl_handler = ydl._request_director.handlers.pop("CurlCFFI", None)
    if curl_handler:
        curl_handler.close()
    for cookie in sessions.cookie_jar(platform):
        ydl.cookiejar.set_cookie(cookie)
    return ydl


def from_info(info, engine_name="yt-dlp", engine_version=None):
    if not info or info.get("_type") in {"playlist", "multi_video"} or info.get("entries") is not None:
        raise EngineError("UNSUPPORTED", "Bản đầu nhận link video đơn. Hãy dán từng link video thay vì cả kênh/playlist.")
    if info.get("is_live"):
        raise EngineError("UNSUPPORTED", "Livestream chưa có trong bản đầu.")
    formats = []
    for f in info.get("formats", []):
        if f.get("vcodec") == "none" or f.get("protocol", "https") not in SAFE_PROTOCOLS:
            continue
        h = f.get("height")
        if h and h not in formats:
            formats.append(h)
    return {
        "title": str(info.get("title") or info.get("id") or "Video")[:500],
        "author": str(info.get("uploader") or info.get("creator") or "")[:200],
        "video_id": str(info.get("id") or ""), "duration": info.get("duration"),
        "metadata": {"formats": sorted(formats, reverse=True), "engine_name": engine_name,
                     "engine_version": engine_version or "", "resolution": info.get("resolution") or ""},
    }


def inspect_ytdlp(job):
    from yt_dlp.version import __version__
    with create_ydl(job["platform"], quality=job["quality"]) as ydl:
        info = ydl.extract_info(job["url"], download=False)
    return from_info(info, engine_version=__version__)


def resolve_douyin(url):
    # Python's HTTP stack is protected by the worker network guard, including redirects.
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            final_url = response.url
    except urllib.error.HTTPError as exc:
        if exc.url and douyin_guest.video_id(exc.url):
            final_url = exc.url
        else:
            raise
    try:
        final, platform = normalize_url(final_url)
    except ValueError:
        raise EngineError("BLOCKED_URL", "Link Douyin chuyển hướng sang nền tảng khác.") from None
    if platform != "douyin":
        raise EngineError("BLOCKED_URL", "Link Douyin chuyển hướng sang nền tảng khác.")
    return final


async def fetch_douyin_detail(video_id, cookie, user_agent):
    from f2.apps.douyin.crawler import DouyinCrawler
    from f2.apps.douyin.model import PostDetail

    class LocalDouyinCrawler(DouyinCrawler):
        def _trust_env(self):
            return False
    kwargs = {"cookie": cookie, "timeout": 8, "max_retries": 1,
              "max_tasks": 1, "max_connections": 2, "proxies": {"http://": None, "https://": None},
              "headers": {"User-Agent": user_agent, "Referer": "https://www.douyin.com/"}}
    version = re.search(r"(?:Chrome|Edg)/(\d+[.\d]*)", user_agent)
    fields = {"aweme_id": video_id, "msToken": ""}
    if version:
        fields.update(browser_version=version[1], engine_version=version[1])
    for pair in cookie.split(";"):
        if pair.strip().startswith("msToken="):
            fields["msToken"] = pair.strip().split("=", 1)[1]
    async with LocalDouyinCrawler(kwargs) as crawler:
        payload = await asyncio.wait_for(crawler.fetch_post_detail(PostDetail(**fields)), timeout=15)
    detail = (payload or {}).get("aweme_detail")
    if not detail:
        raise EngineError("UPSTREAM_REJECTED", "Douyin chưa trả thông tin video cho phiên hiện tại.")
    return detail


def detail_to_info(detail, video_id, user_agent="Mozilla/5.0"):
    ident = str(detail.get("aweme_id") or detail.get("awemeId") or video_id)
    if ident != video_id:
        raise EngineError("FILE_INVALID", "Nguồn trả về video khác với link yêu cầu.")
    video = detail.get("video") or {}
    formats = []
    candidates = list(video.get("bit_rate") or [])
    candidates.append({"play_addr": video.get("play_addr") or {}})
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            continue
        addr = candidate.get("play_addr") or {}
        urls = addr.get("url_list") or []
        url = next((u for u in urls if isinstance(u, str) and (u.startswith("https://") or u.startswith("http://"))), None)
        if not url:
            continue
        formats.append({"url": url, "format_id": str(index), "ext": "mp4", "protocol": "https" if url.startswith("https:") else "http",
                        "height": addr.get("height") or video.get("height"), "width": addr.get("width") or video.get("width"),
                        "filesize": addr.get("data_size") or None,
                        "tbr": (candidate.get("bit_rate") or 0) / 1000,
                        "vcodec": "h264", "acodec": "aac"})
    if not formats:
        raise EngineError("UNSUPPORTED", "Nội dung này không có luồng video tải được. Bản đầu chưa hỗ trợ bài chỉ có ảnh.")
    return {"id": video_id, "title": detail.get("desc") or video_id,
            "uploader": (detail.get("author") or {}).get("nickname"),
            "duration": (detail.get("duration") or video.get("duration") or 0) / 1000,
            "formats": formats, "http_headers": {"Referer": "https://www.douyin.com/", "User-Agent": user_agent}}


async def _douyin_info(url):
    from .douyin_guest import DouyinError
    video_id = douyin_guest.video_id(url)
    if not video_id:
        phase("Đang mở link chia sẻ Douyin")
        url = await asyncio.to_thread(resolve_douyin, url)
        video_id = douyin_guest.video_id(url)
    if not video_id:
        raise EngineError("UNSUPPORTED", "Chưa nhận diện được mã video Douyin từ link này.")
    canonical = f"https://www.douyin.com/video/{video_id}"
    request = urllib.request.Request(canonical)
    sessions.cookie_jar("douyin").add_cookie_header(request)
    manual = request.get_header("Cookie", "")
    guest = douyin_guest.cached()
    if manual:
        try:
            phase("Đang kiểm tra video bằng phiên truy cập đã lưu")
            ua = (guest or {}).get("user_agent") or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
            detail = await fetch_douyin_detail(video_id, manual, ua)
            return detail_to_info(detail, video_id, ua)
        except Exception as exc:
            if classify_error(exc)[0] not in {"AUTH_REQUIRED", "UPSTREAM_REJECTED", "ENGINE_CHANGED"}:
                raise
    if guest:
        try:
            phase("Đang kiểm tra video bằng phiên khách đã lưu")
            detail = await fetch_douyin_detail(video_id, douyin_guest.cookie_header(guest), guest["user_agent"])
            douyin_guest.mark_usable()
            return detail_to_info(detail, video_id, guest["user_agent"])
        except Exception as exc:
            if classify_error(exc)[0] not in {"AUTH_REQUIRED", "UPSTREAM_REJECTED", "ENGINE_CHANGED", "NETWORK"}:
                raise
            douyin_guest.invalidate()
    # One isolated browser refresh per task; no infinite retry or profile reuse.
    result = await douyin_guest.inspect_public_page(canonical, refresh=bool(guest))
    guest = result.get("guest")
    if result.get("detail"):
        douyin_guest.mark_usable()
        return detail_to_info(result["detail"], video_id, (guest or {}).get("user_agent", "Mozilla/5.0"))
    if not guest:
        raise DouyinError("UPSTREAM_REJECTED", "Chưa tạo được phiên khách hợp lệ từ Douyin. Hãy thử lại sau.")
    try:
        phase("Đã tạo phiên khách; đang lấy thông tin video Douyin")
        detail = await fetch_douyin_detail(video_id, douyin_guest.cookie_header(guest), guest["user_agent"])
        douyin_guest.mark_usable()
        return detail_to_info(detail, video_id, guest["user_agent"])
    except Exception as exc:
        code, message = classify_error(exc)
        douyin_guest.invalidate(code)
        if code in {"AUTH_REQUIRED", "UPSTREAM_REJECTED", "ENGINE_CHANGED"}:
            raise DouyinError("UPSTREAM_REJECTED", "App đã tự tạo phiên khách nhưng Douyin chưa trả dữ liệu video. Có thể thử lại sau hoặc dùng phiên truy cập của bạn trong Cài đặt.") from None
        raise


async def douyin_info(url):
    try:
        return await asyncio.wait_for(_douyin_info(url), timeout=75)
    except TimeoutError:
        raise EngineError("NETWORK", "Chưa nhận được phản hồi Douyin trong thời gian cho phép. App sẽ thử lại có giới hạn.") from None


def f2_available():
    return importlib.util.find_spec("f2") is not None


def inspect_video(job):
    if job["platform"] == "douyin" and job["engine"] != "yt-dlp" and f2_available():
        import f2
        info = asyncio.run(douyin_info(job["url"]))
        return from_info(info, "f2", f2.__version__)
    if job["engine"] == "f2" and (job["platform"] != "douyin" or not f2_available()):
        raise EngineError("MISSING_ENGINE", "F2 chưa được cài hoặc link không phải Douyin. Hãy chọn engine tự động.")
    return inspect_ytdlp(job)


def download_video(job, progress):
    directory = config.DOWNLOADS / job["id"]
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)
    with create_ydl(job["platform"], quality=job["quality"], progress=progress, job_id=job["id"]) as ydl:
        if job["metadata"].get("engine_name") == "f2":
            source = f"https://www.douyin.com/video/{job['video_id']}" if job.get("video_id") else job["url"]
            info = asyncio.run(douyin_info(source))
            ydl.process_ie_result(info, download=True)
        else:
            ydl.extract_info(job["url"], download=True)
    candidates = [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv"}
                  and not re.search(r"\.f[^.]+\.[^.]+$", p.name)]
    if not candidates:
        raise EngineError("FILE_INVALID", "Chưa tạo được file video hoàn chỉnh.")
    video = ensure_mp4(max(candidates, key=lambda p: p.stat().st_mtime))
    published = name_by_download_date(video, config.DOWNLOADS)
    shutil.rmtree(directory, ignore_errors=True)
    return published
