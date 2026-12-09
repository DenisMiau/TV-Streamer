"""Google Chromecast / Google TV / Android TV (CastV2) discovery and playback renderer."""
import html as _html
import logging
import re
import socket
import threading

log = logging.getLogger(__name__)

_TITLE_RE = re.compile(r"<dc:title>(.*?)</dc:title>", re.S | re.I)
_MIME_RE = re.compile(r'protocolInfo="http-get:\*:([^:"]+):', re.I)
_SUB_RE = re.compile(r"(https?://[^\"'<>]+/media/[0-9a-f]+/sub\.srt)", re.I)


def _parse_didl_meta(url: str, didl: str) -> tuple[str, str, str | None]:
    """Extract (title, content_type, vtt_subtitle_url) from a DLNA DIDL-Lite XML string."""
    title = "TV Streamer"
    m_t = _TITLE_RE.search(didl or "")
    if m_t:
        title = _html.unescape(m_t.group(1)).strip() or title

    mime = "video/mp4"
    m_m = _MIME_RE.search(didl or "")
    if url.lower().endswith(".m3u8") or "/hls/" in url.lower():
        mime = "application/x-mpegURL"
    elif m_m:
        mime = m_m.group(1).strip() or mime
    elif url.lower().endswith(".ts") or "/live/" in url.lower():
        mime = "video/mp2t"
    elif url.lower().endswith(".mkv"):
        mime = "video/x-matroska"

    # Chromecast expects standard video/x-matroska rather than video/x-mkv
    if mime == "video/x-mkv":
        mime = "video/x-matroska"

    vtt_url = None
    m_s = _SUB_RE.search(didl or "")
    if m_s:
        vtt_url = _html.unescape(m_s.group(1))[:-4] + ".vtt"
    return title, mime, vtt_url


class ChromecastRenderer:
    """Drop-in Chromecast renderer matching the dlna.Renderer interface."""

    def __init__(self, name: str, ip: str, port: int = 8009, uuid=None, model_name: str = "Chromecast"):
        self.name = name or f"Chromecast ({ip})"
        self.ip = ip
        self.port = int(port or 8009)
        self.uuid = uuid
        self.model_name = model_name or "Chromecast"
        self.is_chromecast = True
        self._cast = None
        self._lock = threading.Lock()

    def _ensure_cast(self):
        with self._lock:
            if self._cast is not None:
                sc = getattr(self._cast, "socket_client", None)
                if sc is None or getattr(sc, "is_connected", True):
                    return self._cast
                try:
                    self._cast.disconnect(timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
                self._cast = None
            import pychromecast
            cast = pychromecast.get_chromecast_from_host(
                (self.ip, self.port, self.uuid, self.model_name, self.name),
                tries=2,
                retry_wait=0.5,
                timeout=5.0,
            )
            cast.wait(timeout=6.0)
            self._cast = cast
            return cast

    def load(self, url: str, didl: str = ""):
        cast = self._ensure_cast()
        mc = cast.media_controller
        title, mime, vtt_url = _parse_didl_meta(url, didl)
        stream_type = "LIVE" if ("/live/" in url.lower() or "/hls/" in url.lower() or url.lower().endswith(".m3u8") or mime in ("video/mp2t", "application/x-mpegURL")) else "BUFFERED"
        kwargs = {
            "title": title,
            "stream_type": stream_type,
            "autoplay": True,
        }
        if vtt_url:
            kwargs["subtitles"] = vtt_url
            kwargs["subtitles_mime"] = "text/vtt"
            kwargs["subtitle_id"] = 1
        mc.play_media(url, mime, **kwargs)
        try:
            mc.block_until_active(timeout=12.0)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                f"Chromecast nu a putut reda stream-ul de pe PC ({e}). "
                "Verifică Windows Firewall (Rețea Privată + permite TV Streamer pe portul 8765)."
            ) from e
        if vtt_url:
            try:
                mc.enable_subtitle(1)
            except Exception:  # noqa: BLE001
                pass

    def play(self):
        self._ensure_cast().media_controller.play()

    def pause(self):
        self._ensure_cast().media_controller.pause()

    def stop(self):
        try:
            self._ensure_cast().media_controller.stop()
        except Exception:  # noqa: BLE001
            pass

    def seek(self, seconds: int):
        self._ensure_cast().media_controller.seek(max(0.0, float(seconds)))

    def status(self) -> dict:
        cast = self._ensure_cast()
        mc = cast.media_controller
        try:
            mc.update_status()
        except Exception:  # noqa: BLE001
            pass
        st = mc.status
        raw_state = (getattr(st, "player_state", None) or "IDLE").upper()
        state_map = {
            "PLAYING": "PLAYING",
            "BUFFERING": "TRANSITIONING",
            "PAUSED": "PAUSED_PLAYBACK",
            "IDLE": "STOPPED",
            "UNKNOWN": "NO_MEDIA_PRESENT",
        }
        pos = int(getattr(st, "adjusted_current_time", None) or getattr(st, "current_time", None) or 0)
        dur = int(getattr(st, "duration", None) or 0)
        return {
            "state": state_map.get(raw_state, "STOPPED"),
            "position": max(0, pos),
            "duration": max(0, dur),
        }

    def get_volume(self) -> int:
        cast = self._ensure_cast()
        lvl = getattr(cast.status, "volume_level", None)
        return int(round(float(lvl) * 100)) if lvl is not None else 50

    def set_volume(self, level: int):
        cast = self._ensure_cast()
        cast.set_volume(max(0.0, min(1.0, float(level) / 100.0)))

    def get_mute(self) -> bool:
        cast = self._ensure_cast()
        return bool(getattr(cast.status, "volume_muted", False))

    def set_mute(self, mute: bool):
        self._ensure_cast().set_volume_muted(bool(mute))


def discover(timeout: float = 3.5) -> list[ChromecastRenderer]:
    """Discover Google Chromecast / Google TV devices on the LAN via mDNS."""
    try:
        import pychromecast
    except ImportError:
        return []
    found = []
    browser = None
    try:
        services, browser = pychromecast.discover_chromecasts(timeout=timeout)
        seen = set()
        for svc in (services or []):
            host = getattr(svc, "host", None)
            port = getattr(svc, "port", 8009) or 8009
            fname = getattr(svc, "friendly_name", None) or f"Chromecast ({host})"
            model = getattr(svc, "model_name", None) or "Chromecast"
            uuid = getattr(svc, "uuid", None)
            if not host or host in seen:
                continue
            seen.add(host)
            disp = fname if "cast" in fname.lower() else f"{fname} (Chromecast)"
            found.append(ChromecastRenderer(disp, host, port=port, uuid=uuid, model_name=model))
    except Exception as e:  # noqa: BLE001
        log.debug("Chromecast discovery failed: %s", e)
    finally:
        if browser is not None:
            try:
                pychromecast.discovery.stop_discovery(browser)
            except Exception:  # noqa: BLE001
                pass
    return found


def probe_ip(ip: str, timeout: float = 3.0) -> ChromecastRenderer | None:
    """Directly probe an IP on port 8009 to see if a Google Chromecast is listening there."""
    ip = (ip or "").strip()
    if not ip:
        return None
    # Fast TCP check on port 8009 so non-Chromecast IPs fail in <0.5s
    try:
        with socket.create_connection((ip, 8009), timeout=min(1.5, timeout)):
            pass
    except OSError:
        return None
    try:
        import pychromecast
        cast = pychromecast.get_chromecast_from_host((ip, 8009, None, None, None), tries=1, timeout=timeout)
        cast.wait(timeout=timeout)
        fname = getattr(cast, "name", None) or getattr(cast.cast_info, "friendly_name", None) or f"Chromecast ({ip})"
        model = getattr(cast, "model_name", None) or "Chromecast"
        uuid = getattr(cast, "uuid", None)
        disp = fname if "cast" in fname.lower() else f"{fname} (Chromecast)"
        renderer = ChromecastRenderer(disp, ip, port=8009, uuid=uuid, model_name=model)
        renderer._cast = cast
        return renderer
    except Exception as e:  # noqa: BLE001
        log.debug("Chromecast probe_ip(%s) failed: %s", ip, e)
        return None
