import http.cookiejar
import os
import re
import time
import uuid
from cryptography.fernet import Fernet, InvalidToken

from . import config, store


def cipher():
    config.prepare()
    key_path = config.DATA / ".session.key"
    if not key_path.exists():
        key = Fernet.generate_key()
        tmp_path = config.DATA / f".session.key.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        try:
            fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key)
            try:
                os.link(tmp_path, key_path)
            except FileExistsError:
                pass
            except OSError:
                # Fallback for filesystems without hardlink support.
                try:
                    fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(key)
                except FileExistsError:
                    pass
        finally:
            tmp_path.unlink(missing_ok=True)
    return Fernet(key_path.read_bytes())


def save(platform, text):
    if platform not in config.PLATFORMS:
        raise ValueError("Nền tảng không hợp lệ.")
    text = (text or "").strip()
    if not text:
        remove(platform)
        return
    if len(text) > 262144:
        raise ValueError("Cookie quá lớn.")
    # Validate Netscape rows, or a Cookie header containing at least one pair.
    if "\t" in text:
        rows = [l for l in text.splitlines() if l.strip() and (not l.startswith("#") or l.startswith("#HttpOnly_"))]
        if not rows or any(len(l.split("\t")) != 7 for l in rows):
            raise ValueError("Định dạng cookie Netscape không hợp lệ.")
        for line in rows:
            domain = line.split("\t")[0].removeprefix("#HttpOnly_").lstrip(".").lower()
            if not any(domain == d or domain.endswith("." + d) for d in config.PLATFORMS[platform][1]):
                raise ValueError("Cookie chứa domain khác nền tảng đang chọn.")
    elif "=" not in text or "\n" in text or "\r" in text:
        raise ValueError("Hãy dán Cookie header hoặc nội dung file cookies.txt Netscape.")
    with store.connection() as db:
        db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?)", (platform, cipher().encrypt(text.encode()), time.time()))


def remove(platform):
    with store.connection() as db:
        db.execute("DELETE FROM sessions WHERE platform=?", (platform,))


def status():
    with store.connection() as db:
        return {r["platform"]: {"saved": True, "updated": r["updated"]} for r in db.execute("SELECT platform,updated FROM sessions")}


def load(platform):
    with store.connection() as db:
        row = db.execute("SELECT secret FROM sessions WHERE platform=?", (platform,)).fetchone()
    if not row:
        return ""
    try:
        return cipher().decrypt(row[0]).decode()
    except InvalidToken:
        return ""


def cookie_jar(platform):
    text = load(platform)
    jar = http.cookiejar.CookieJar()
    if not text:
        return jar
    if "\t" in text:
        for line in text.splitlines():
            if not line.strip() or (line.startswith("#") and not line.startswith("#HttpOnly_")):
                continue
            parts = line.removeprefix("#HttpOnly_").split("\t", 6)
            if len(parts) != 7:
                continue
            domain, sub, path, secure, expiry, name, value = parts
            expires = int(expiry) if expiry.isdigit() and int(expiry) > 0 else None
            jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, domain, sub.upper() == "TRUE", domain.startswith("."), path, True, secure.upper() == "TRUE", expires, expires is None, None, None, {}, False))
    else:
        domain = "." + config.PLATFORMS[platform][1][0]
        header = re.sub(r"^cookie:\s*", "", text, flags=re.IGNORECASE).strip()
        for part in header.split(";"):
            if "=" not in part:
                continue
            name, value = part.strip().split("=", 1)
            if name:
                jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, domain, True, True, "/", True, True, None, True, None, None, {}, False))
    return jar
