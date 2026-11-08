import http.cookiejar
import os
import time
from cryptography.fernet import Fernet

from . import config, store


def cipher():
    key_path = config.DATA / ".session.key"
    if not key_path.exists():
        try:
            fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        except FileExistsError:
            pass
    return Fernet(key_path.read_bytes())


def save(platform, text):
    text = text.strip()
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
    return cipher().decrypt(row[0]).decode() if row else ""


def cookie_jar(platform):
    text = load(platform)
    jar = http.cookiejar.CookieJar()
    if not text:
        return jar
    if "\t" in text:
        for line in text.splitlines():
            if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
                continue
            domain, sub, path, secure, expiry, name, value = line.removeprefix("#HttpOnly_").split("\t", 6)
            expires = int(expiry) if expiry.isdigit() and int(expiry) > 0 else None
            jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, domain, sub == "TRUE", domain.startswith("."), path, True, secure == "TRUE", expires, expires is None, None, None, {}, False))
    else:
        domain = "." + config.PLATFORMS[platform][1][0]
        for part in text.removeprefix("Cookie:").strip().split(";"):
            if "=" not in part:
                continue
            name, value = part.strip().split("=", 1)
            if name:
                jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, domain, True, True, "/", True, True, None, True, None, None, {}, False))
    return jar
