import os
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), interpolate=False)


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Заполните {name} в .env")
    return value


def positive(name, default=None):
    value = int(os.getenv(name, default) if default is not None else required(name))
    if value <= 0:
        raise ValueError(f"{name} должно быть больше нуля")
    return value


def ids(name):
    return frozenset(int(value) for value in os.getenv(name, "").split())


DISCORD_TOKEN = required("DISCORD_TOKEN")
GUILD_ID = positive("GUILD_ID")
STATUS_CHANNEL_ID = positive("STATUS_CHANNEL_ID")
CHAT_CHANNEL_ID = positive("CHAT_CHANNEL_ID")
AI_CHANNEL_ID = positive("AI_CHANNEL_ID", "1556988845306814536")
SUPPORT_CATEGORY_ID = positive("SUPPORT_CATEGORY_ID", "1556988846259044460")
NEWS_CHANNEL_ID = int(os.getenv("NEWS_CHANNEL_ID") or "0")
RCON_HOST = required("RCON_HOST")
RCON_PORT = positive("RCON_PORT")
RCON_PASSWORD = required("RCON_PASSWORD")
MC_STATUS_HOST = os.getenv("MC_STATUS_HOST") or RCON_HOST
MC_STATUS_PORT = positive("MC_STATUS_PORT", "37218")
if MC_STATUS_PORT > 65535:
    raise ValueError("MC_STATUS_PORT должен быть не больше 65535")
PANEL_URL = required("PANEL_URL").rstrip("/")
panel = urlsplit(PANEL_URL)
if panel.scheme != "https" or not panel.hostname or panel.username or panel.query or panel.fragment:
    raise ValueError("PANEL_URL должен быть базовым HTTPS-адресом панели")
PANEL_API_KEY = required("PANEL_API_KEY")
SERVER_ID = required("SERVER_ID")
if not SERVER_ID.isascii() or not SERVER_ID.replace("-", "").isalnum():
    raise ValueError("Проверьте SERVER_ID")
ADMIN_USER_IDS = ids("ADMIN_USER_IDS")
ADMIN_ROLE_IDS = ids("ADMIN_ROLE_IDS")
RAM_MIB = positive("RAM_MIB")
CPU_PERCENT = positive("CPU_PERCENT", "500")
DISK_GIB = positive("DISK_GIB", "40")
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Asia/Yekaterinburg"))
STATE_DIR = Path(os.getenv("STATE_DIRECTORY", "/var/lib/aeronafftik"))
LLM_URL = "http://127.0.0.1:8080/v1/chat/completions"
