import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("VINI_DATA", str(ROOT / "data"))).resolve()
DOWNLOADS = Path(os.environ.get("VINI_DOWNLOADS", str(ROOT / "Downloads"))).resolve()
DB = DATA / "app.db"
PLATFORMS = {
    "douyin": ("Douyin", ("douyin.com", "iesdouyin.com")),
    "tiktok": ("TikTok", ("tiktok.com",)),
    "youtube": ("YouTube", ("youtube.com", "youtu.be")),
    "facebook": ("Facebook", ("facebook.com", "fb.watch", "fb.com")),
    "instagram": ("Instagram", ("instagram.com",)),
    "bilibili": ("Bilibili", ("bilibili.com", "b23.tv")),
}
ACTIVE = {"pending", "inspecting", "queued", "downloading", "processing", "retry_wait"}
TERMINAL = {"completed", "failed", "canceled", "waiting_auth"}


def prepare():
    DATA.mkdir(parents=True, exist_ok=True)
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
