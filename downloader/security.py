"""Input boundary and network protection for worker processes."""
import ipaddress
import re
import socket
import threading
from urllib.parse import urlsplit, urlunsplit

from .config import PLATFORMS


def normalize_url(url):
    try:
        u = urlsplit(url.strip())
        host = (u.hostname or "").lower().rstrip(".")
        if u.scheme not in {"https", "http"} or u.username or u.password:
            raise ValueError("Chỉ nhận link HTTP(S), không kèm tài khoản trong URL.")
        if u.port not in {None, 80, 443}:
            raise ValueError("Cổng của link không được hỗ trợ.")
        platform = next((k for k, (_, domains) in PLATFORMS.items()
                         if any(host == d or host.endswith("." + d) for d in domains)), None)
        if not platform:
            raise ValueError("Chưa hỗ trợ nền tảng này. Hãy dán link Douyin, TikTok, YouTube, Facebook, Instagram hoặc Bilibili.")
        return urlunsplit((u.scheme, host, u.path or "/", u.query, "")), platform
    except (TypeError, AttributeError):
        raise ValueError("Link không hợp lệ.") from None


def extract_urls(text):
    urls = re.findall(r"https?://[^\s<>\"\u3000]+", text)
    return list(dict.fromkeys(u.rstrip(".,;!?，。；！）)]}、\"'") for u in urls))


def is_public_ip(value):
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_global and not ip.is_multicast
    except ValueError:
        return False


_network_guard_installed = False


def install_network_guard():
    """Guard all Python networking, including redirect/manifest target DNS.

    Worker uses native yt-dlp networking; external network downloaders and proxies
    are disabled. This is local-app defense, not a multi-tenant sandbox.
    """
    global _network_guard_installed
    if _network_guard_installed:
        return
    _network_guard_installed = True
    original_resolve = socket.getaddrinfo
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_socketpair = socket.socketpair
    internal = threading.local()

    def resolve(host, *args, **kwargs):
        answers = original_resolve(host, *args, **kwargs)
        if getattr(internal, "socketpair", False):
            return answers
        if any(not is_public_ip(a[4][0]) for a in answers):
            raise OSError("Đã chặn đích mạng nội bộ hoặc địa chỉ không công khai.")
        return answers

    def validated_address(sock, address):
        if getattr(internal, "socketpair", False) or not isinstance(address, tuple) or len(address) < 2 or not isinstance(address[0], str):
            return address
        host = address[0]
        try:
            ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            # Pass the validated IP to the socket so it cannot resolve the name again.
            answers = resolve(host, address[1], sock.family, sock.type, sock.proto)
            if not answers:
                raise OSError("Không tìm thấy địa chỉ mạng cho nguồn video.")
            return answers[0][4]
        if not is_public_ip(host):
            raise OSError("Đã chặn đích mạng nội bộ.")
        return address

    def connect(sock, address):
        return original_connect(sock, validated_address(sock, address))

    def connect_ex(sock, address):
        return original_connect_ex(sock, validated_address(sock, address))

    def socketpair(*args, **kwargs):
        # Windows asyncio builds an internal loopback pair. Only this standard
        # library operation may create its own private socket pair; arbitrary
        # engine connections, including redirects, are still checked.
        internal.socketpair = True
        try:
            return original_socketpair(*args, **kwargs)
        finally:
            internal.socketpair = False

    socket.getaddrinfo = resolve
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.socketpair = socketpair
