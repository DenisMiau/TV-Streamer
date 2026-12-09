"""Optional mobile notifications via Discord Webhook or Telegram Bot (strict HTTPS allowlist)."""
import json
import logging
import urllib.parse
import urllib.request

from . import dlna

log = logging.getLogger(__name__)

_ALLOWED_DISCORD_HOSTS = frozenset(("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"))


def _validate_discord_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    parsed = urllib.parse.urlparse(u)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _ALLOWED_DISCORD_HOSTS or dlna.is_lan_ip(host):
        raise ValueError("Discord webhook URL must be https://discord.com/api/webhooks/...")
    if not parsed.path.startswith("/api/webhooks/"):
        raise ValueError("Invalid Discord webhook path.")
    return u


def send_discord(webhook_url: str, message: str, timeout: float = 8.0) -> bool:
    u = _validate_discord_url(webhook_url)
    if not u:
        return False
    payload = json.dumps({"content": str(message)[:1900]}).encode("utf-8")
    req = urllib.request.Request(
        u, data=payload, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "TVStreamer/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read(256)
    return True


def send_telegram(bot_token: str, chat_id: str, message: str, timeout: float = 8.0) -> bool:
    tok = (bot_token or "").strip()
    cid = (chat_id or "").strip()
    if not tok or not cid:
        return False
    if "/" in tok or "?" in tok or "@" in tok or " " in tok:
        raise ValueError("Invalid Telegram bot token.")
    u = f"https://api.telegram.org/bot{tok}/sendMessage"
    payload = json.dumps({"chat_id": cid, "text": str(message)[:3900]}).encode("utf-8")
    req = urllib.request.Request(
        u, data=payload, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "TVStreamer/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read(256)
    return True


def is_configured(settings: dict) -> bool:
    if not isinstance(settings, dict):
        return False
    return bool(
        (settings.get("discord_webhook_url") or "").strip()
        or ((settings.get("telegram_bot_token") or "").strip() and (settings.get("telegram_chat_id") or "").strip())
    )


def send_notification(settings: dict, message: str) -> bool:
    """Send a notification to configured Discord and/or Telegram endpoints. Never raises."""
    if not message or not is_configured(settings):
        return False
    ok = False
    disc = (settings.get("discord_webhook_url") or "").strip()
    if disc:
        try:
            ok = send_discord(disc, f"📺 **TV Streamer**\n{message}") or ok
        except Exception as e:  # noqa: BLE001
            log.warning("Discord notification failed: %s", e)
    tg_tok = (settings.get("telegram_bot_token") or "").strip()
    tg_cid = (settings.get("telegram_chat_id") or "").strip()
    if tg_tok and tg_cid:
        try:
            ok = send_telegram(tg_tok, tg_cid, f"📺 TV Streamer\n{message}") or ok
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram notification failed: %s", e)
    return ok
