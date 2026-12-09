"""Isolated public-page resolver and encrypted guest session cache.

No personal browser profile, third-party downloader endpoint, stealth patches,
login automation or CAPTCHA solving is used.
"""
import asyncio
import json
import os
import re
import socket
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config, sessions, store
from .security import is_public_ip
from .progress import phase

TTL = 20 * 60
DOMAINS = ("douyin.com", "iesdouyin.com", "douyinstatic.com", "douyincdn.com",
           "byteimg.com", "bytecdn.cn", "ibytedtos.com", "bytedance.com",
           "bytedance.net", "pstatp.com", "snssdk.com", "amemv.com",
           "bytednsdoc.com", "zijieapi.com", "toutiao.com", "bytetcdn.com",
           "bytetos.com", "zjcdn.com")


class DouyinError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def init():
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS guest_sessions (
            platform TEXT PRIMARY KEY, secret BLOB NOT NULL,
            created REAL NOT NULL, expires REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending', last_error TEXT NOT NULL DEFAULT ''
        )""")


def cached():
    init()
    with store.connection() as db:
        row = db.execute("SELECT * FROM guest_sessions WHERE platform='douyin'").fetchone()
    if not row or row["expires"] <= time.time() or row["state"] == "invalid":
        return None
    try:
        return json.loads(sessions.cipher().decrypt(row["secret"]).decode())
    except Exception:
        invalidate("SESSION_INVALID")
        return None


def save(cookies, user_agent):
    init()
    now = time.time()
    # Only live Douyin/iesdouyin cookies are needed by the resolver, not ad or expired cookies.
    cookies = [c for c in cookies
               if (c.get("expires", -1) <= 0 or c["expires"] > now)
               and any(c.get("domain", "").lstrip(".").lower() == d
                       or c.get("domain", "").lstrip(".").lower().endswith("." + d)
                       for d in ("douyin.com", "iesdouyin.com"))]
    secret = sessions.cipher().encrypt(json.dumps({"cookies": cookies, "user_agent": user_agent}).encode())
    expiries = [c["expires"] for c in cookies if c.get("expires", -1) > now]
    expires = min(now + TTL, min(expiries)) if expiries else now + TTL
    with store.connection() as db:
        db.execute("INSERT OR REPLACE INTO guest_sessions VALUES ('douyin',?,?,?,'pending','')", (secret, now, expires))


def mark_usable():
    init()
    with store.connection() as db:
        db.execute("UPDATE guest_sessions SET state='usable',last_error='' WHERE platform='douyin'")


def invalidate(code="UPSTREAM_CHANGED"):
    init()
    with store.connection() as db:
        db.execute("UPDATE guest_sessions SET state='invalid',expires=0,last_error=? WHERE platform='douyin'", (code,))


def status():
    init()
    with store.connection() as db:
        row = db.execute("SELECT created,expires,state,last_error FROM guest_sessions WHERE platform='douyin'").fetchone()
    if not row:
        return {"state": "none", "message": "App sẽ tự thử phiên khách khi bạn dán link Douyin."}
    state = row["state"] if row["state"] == "invalid" or row["expires"] > time.time() else "expired"
    messages = {"pending": "Đã tạo phiên khách; đang kiểm tra khả năng truy cập.",
                "usable": "Đã dùng được phiên khách Douyin.", "expired": "Phiên khách cần làm mới ở lần tải tiếp theo.",
                "invalid": "Phiên khách không dùng được; sẽ thử lại có giới hạn."}
    return {"state": state, "message": messages.get(state, "Chưa xác nhận phiên khách."),
            "created": row["created"], "expires": row["expires"]}


def cookie_header(guest):
    now = time.time()
    return "; ".join(f"{c['name']}={c['value']}" for c in guest.get("cookies", [])
                     if c.get("name") and (c.get("expires", -1) <= 0 or c["expires"] > now)
                     and c.get("domain", "").lstrip(".").lower() in {"douyin.com", "www.douyin.com"})


def video_id(url):
    match = re.search(r"/(?:video|note)/(\d+)|(?:modal_id|aweme_id)=(\d+)", url)
    return next((g for g in match.groups() if g), None) if match else None


def find_detail(payload, wanted_id):
    """Find only the requested post, never a recommendation from the same response."""
    stack = [(payload, 0)]
    seen = 0
    while stack and seen < 10000:
        node, depth = stack.pop()
        seen += 1
        if depth > 18:
            continue
        if isinstance(node, dict):
            ident = str(node.get("aweme_id") or node.get("awemeId") or node.get("item_id") or "")
            if ident == wanted_id and isinstance(node.get("video"), dict):
                return node
            stack.extend((v, depth + 1) for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend((v, depth + 1) for v in node[:300] if isinstance(v, (dict, list)))
    return None


def embedded_detail(html, wanted_id):
    for marker in (r"(?:window\.)?_ROUTER_DATA\s*=\s*", r"(?:window\.)?__INITIAL_STATE__\s*=\s*"):
        for match in re.finditer(marker, html):
            try:
                data, _ = json.JSONDecoder().raw_decode(html[match.end():].lstrip())
            except ValueError:
                continue
            detail = find_detail(data, wanted_id)
            if detail:
                return detail
    for text in re.findall(r'<script[^>]+id=[\"\'](?:RENDER_DATA|__NEXT_DATA__)[\"\'][^>]*>(.*?)</script>', html, re.S):
        try:
            detail = find_detail(json.loads(unquote(text)), wanted_id)
            if detail:
                return detail
        except ValueError:
            continue
    return None


def browser_channel():
    for channel, paths in [
        ("msedge", [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]),
        ("chrome", [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]),
    ]:
        if any(Path(p).is_file() for p in paths):
            return channel
    return None


@contextmanager
def browser_lock():
    config.prepare()
    f = (config.DATA / ".douyin-browser.lock").open("a+b")
    # Acquire before any I/O: another Windows process may hold byte zero.
    f.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise DouyinError("SOURCE_BUSY", "Một tác vụ khác đang tạo phiên Douyin. Hãy chờ vài giây rồi thử lại.") from None
    try:
        yield
    finally:
        f.close()


async def inspect_public_page(url, refresh=False):
    """Launch an ephemeral browser; capture only public metadata and guest cookies."""
    from playwright.async_api import async_playwright, TimeoutError as BrowserTimeout
    with browser_lock():
        phase("Đang khởi tạo trình duyệt lấy phiên khách Douyin")
        seed = None if refresh else cached()
        async with async_playwright() as p:
            kwargs = {"headless": True, "chromium_sandbox": True, "timeout": 12000}
            channel = browser_channel()
            if channel:
                kwargs["channel"] = channel
            try:
                browser = await p.chromium.launch(**kwargs)
            except Exception:
                raise DouyinError("BROWSER_UNAVAILABLE", "Chưa khởi chạy được trình duyệt nền. Cần Edge/Chrome hoặc chạy python -m playwright install chromium trong môi trường app.") from None
            try:
                context = await browser.new_context(service_workers="block", accept_downloads=False, locale="zh-CN")
                if seed:
                    await context.add_cookies(seed["cookies"])
                checked = {}

                async def route_request(route):
                    u = urlsplit(route.request.url)
                    host = (u.hostname or "").lower()
                    if u.scheme not in {"http", "https"} or u.port not in {None, 80, 443} or not any(host == d or host.endswith("." + d) for d in DOMAINS):
                        await route.abort(); return
                    if route.request.resource_type in {"image", "media", "font"}:
                        await route.abort(); return
                    if host not in checked:
                        try:
                            addresses = await asyncio.get_running_loop().getaddrinfo(host, u.port or 443, type=socket.SOCK_STREAM)
                            checked[host] = bool(addresses) and all(is_public_ip(a[4][0]) for a in addresses)
                        except OSError:
                            checked[host] = False
                    if not checked[host]:
                        await route.abort(); return
                    await route.continue_()

                await context.route("**/*", route_request)
                page = await context.new_page()
                wanted = video_id(url)
                details = []
                tasks = set()

                async def inspect_response(response):
                    if not wanted or response.status != 200:
                        return
                    host = (urlsplit(response.url).hostname or "").lower()
                    if not any(host == d or host.endswith("." + d) for d in ("douyin.com", "iesdouyin.com")):
                        return
                    if "json" not in response.headers.get("content-type", ""):
                        return
                    try:
                        body = await response.body()
                        if len(body) <= 4 * 1024 ** 2:
                            detail = find_detail(json.loads(body), wanted)
                            if detail:
                                details.append(detail)
                    except Exception:
                        pass

                def on_response(response):
                    task = asyncio.create_task(inspect_response(response))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)

                page.on("response", on_response)
                try:
                    phase("Đang mở trang Douyin để lấy phiên khách")
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=18000)
                    except BrowserTimeout:
                        # A slow page can already have valid guest cookies. Read
                        # them and check the upstream API instead of discarding
                        # the session because ancillary scripts never settled.
                        phase("Trang Douyin tải chậm; đang kiểm tra phiên khách đã nhận")
                    final = page.url
                    if final.startswith("about:"):
                        raise DouyinError("NETWORK", "Chưa mở được trang Douyin. Hãy kiểm tra kết nối mạng rồi thử lại.")
                    from .security import normalize_url
                    try:
                        final, platform = normalize_url(final)
                    except ValueError:
                        raise DouyinError("BLOCKED_URL", "Link chuyển hướng ra ngoài Douyin.") from None
                    if platform != "douyin":
                        raise DouyinError("BLOCKED_URL", "Link chuyển hướng ra ngoài Douyin.")
                    wanted = wanted or video_id(final)
                    if not wanted:
                        raise DouyinError("UNSUPPORTED", "Không nhận diện được mã video từ link Douyin.")
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and not details:
                        try:
                            html = await asyncio.wait_for(page.content(), timeout=3)
                            detail = embedded_detail(html, wanted)
                            if detail:
                                details.append(detail); break
                            for selector in ("#captcha_container", ".captcha_verify_container", 'iframe[src*="captcha"]'):
                                if await page.locator(selector).first.is_visible():
                                    raise DouyinError("SOURCE_CHALLENGE", "Douyin đang yêu cầu xác minh trình duyệt. App đã dừng tự thử; bạn có thể cấp phiên truy cập trong Cài đặt.")
                        except DouyinError:
                            raise
                        except Exception:
                            pass
                        await page.wait_for_timeout(700)
                    phase("Đang lưu và kiểm tra phiên khách Douyin")
                    user_agent = await asyncio.wait_for(page.evaluate("navigator.userAgent"), timeout=3)
                    cookies = await asyncio.wait_for(context.cookies(), timeout=3)
                    save(cookies, user_agent)
                    return {"detail": details[0] if details else None, "guest": cached(), "url": final}
                except BrowserTimeout:
                    raise DouyinError("NETWORK", "Trang Douyin phản hồi chậm. Hãy thử lại sau.") from None
                finally:
                    for task in tasks:
                        task.cancel()
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)
                    try:
                        await asyncio.wait_for(context.close(), timeout=3)
                    except (Exception, asyncio.CancelledError):
                        pass
            finally:
                try:
                    await asyncio.wait_for(browser.close(), timeout=3)
                except (Exception, asyncio.CancelledError):
                    pass
