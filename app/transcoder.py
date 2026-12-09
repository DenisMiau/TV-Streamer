"""FFmpeg/ffprobe wrapper: detect unsupported audio (DTS/TrueHD) and convert audio-only to AC3."""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading

from . import config

log = logging.getLogger(__name__)

# Audio codecs that Samsung Tizen TVs (2018+, including CU7172) do not decode natively
UNSUPPORTED_AUDIO = ("dts", "truehd", "mlp")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_binary(name):
    exe = f"{name}.exe" if sys.platform == "win32" else name
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "ffmpeg", exe))
        candidates.append(os.path.join(sys._MEIPASS, exe))
    proj_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(proj_root, "tools", "ffmpeg", exe))
    for c in candidates:
        if os.path.isfile(c):
            return c
    found = shutil.which(name)
    if found:
        return found
    # Check WinGet Links / Packages (works even before PATH refreshes)
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        link = os.path.join(local, "Microsoft", "WinGet", "Links", exe)
        if os.path.isfile(link):
            return link
        pkgs = os.path.join(local, "Microsoft", "WinGet", "Packages")
        if os.path.isdir(pkgs):
            for entry in os.listdir(pkgs):
                if "ffmpeg" in entry.lower():
                    for root, _, files in os.walk(os.path.join(pkgs, entry)):
                        if exe in files:
                            return os.path.join(root, exe)
    return None


def ffmpeg_path():
    return _find_binary("ffmpeg")


def ffprobe_path():
    return _find_binary("ffprobe")


def is_available():
    return bool(ffmpeg_path() and ffprobe_path())


def is_unsupported_audio(codec_name):
    c = (codec_name or "").lower().replace("a_", "")
    return any(c == u or c.startswith(u) for u in UNSUPPORTED_AUDIO)


def extract_subtitle_srt(path: str, sub_idx: int, duration: float = 0, progress=None, cancel_event=None) -> str:
    """Extract an embedded text subtitle track (handles zlib-compressed ASS/SSA/SRT) via FFmpeg."""
    ff = ffmpeg_path()
    if not ff:
        raise RuntimeError("FFmpeg is not available.")
    cmd = [
        ff, "-v", "error",
        "-i", path,
        "-map", f"0:s:{int(sub_idx)}",
        "-f", "srt",
        "-progress", "pipe:2", "-nostats",
        "pipe:1",
    ]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
    )
    out_chunks = []
    err_lines = []

    def _drain_out():
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                out_chunks.append(chunk)
        except OSError:
            pass

    def _drain_err():
        try:
            for raw_line in proc.stderr:
                line = raw_line.decode("utf-8", "replace").strip()
                if line.startswith("out_time_us=") and duration > 0 and progress:
                    try:
                        us = int(line.split("=", 1)[1].strip())
                        if us > 0:
                            progress(min(0.99, (us / 1_000_000) / duration))
                    except ValueError:
                        pass
                elif "=" not in line and line:
                    err_lines.append(line)
                    if len(err_lines) > 10:
                        err_lines.pop(0)
        except OSError:
            pass

    t_out = threading.Thread(target=_drain_out, daemon=True)
    t_err = threading.Thread(target=_drain_err, daemon=True)
    t_out.start()
    t_err.start()
    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            proc.terminate()
            raise RuntimeError("Subtitle extraction cancelled.")
        t_out.join(0.15)
    t_out.join(1.0)
    t_err.join(1.0)
    if proc.returncode != 0:
        err = " ".join(err_lines).strip()
        raise RuntimeError(f"FFmpeg subtitle extract failed: {err[:200]}")
    if progress:
        progress(1.0)
    return b"".join(out_chunks).decode("utf-8", "replace")


_CREDITS_CH_RE = re.compile(r"\b(end\s*credits?|credits?|outro|ending|g[ée]n[ée]rique)\b", re.IGNORECASE)


def watched_threshold(duration: float, credits_start: float | None = None) -> int:
    """Return position (seconds) at which a video should be marked watched (at end credits)."""
    dur = int(duration or 0)
    if dur <= 0:
        return 0
    if credits_start is not None:
        cs = int(credits_start)
        if int(dur * 0.85) <= cs < dur:
            return cs
    if dur >= 300:
        return max(int(dur * 0.95), dur - 360)
    return int(dur * 0.92)


def probe(path):
    """Inspect a media file using ffprobe. Returns dict or None if ffprobe is unavailable."""
    fp = ffprobe_path()
    if not fp:
        return None
    cmd = [fp, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", path]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             creationflags=_NO_WINDOW, timeout=20)
    except (subprocess.SubprocessError, OSError):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return None
    duration = float(data.get("format", {}).get("duration") or 0)
    videos, audios = [], []
    for s in data.get("streams", []):
        kind = s.get("codec_type")
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        if kind == "video" and s.get("disposition", {}).get("attached_pic") != 1:
            videos.append({
                "index": s.get("index"),
                "codec": s.get("codec_name", ""),
                "width": s.get("width", 0),
                "height": s.get("height", 0),
            })
        elif kind == "audio":
            codec = s.get("codec_name", "")
            audios.append({
                "index": s.get("index"),
                "audio_idx": len(audios),
                "codec": codec,
                "channels": int(s.get("channels") or 2),
                "language": tags.get("language", "und"),
                "title": tags.get("title", ""),
                "default": bool(s.get("disposition", {}).get("default")),
                "supported": not is_unsupported_audio(codec),
            })
    # Detect "End Credits" / "Credits" / "Outro" chapter if present in the last 15%,
    # or fall back to the last chapter marker if it sits in the last 8% (92%..98.5%) of a multi-chapter file.
    credits_start = None
    chapters = data.get("chapters") or []
    if duration > 0 and chapters:
        for ch in chapters:
            ch_tags = {k.lower(): v for k, v in (ch.get("tags") or {}).items()}
            title = str(ch_tags.get("title") or "")
            try:
                st_t = float(ch.get("start_time") or 0)
            except (ValueError, TypeError):
                continue
            if st_t >= duration * 0.85 and _CREDITS_CH_RE.search(title):
                credits_start = int(st_t)
                break
        if credits_start is None and len(chapters) >= 3:
            try:
                last_t = float(chapters[-1].get("start_time") or 0)
                if duration * 0.92 <= last_t <= duration * 0.985:
                    credits_start = int(last_t)
            except (ValueError, TypeError):
                pass

    # Pick the default audio stream (or first)
    primary = next((a for a in audios if a["default"]), audios[0] if audios else None)
    needs_transcode = bool(primary and not primary["supported"])
    return {
        "duration": duration,
        "videos": videos,
        "audios": audios,
        "primary_audio": primary,
        "needs_audio_transcode": needs_transcode,
        "credits_start": credits_start,
    }


def _transcode_dir(video_path, needed_bytes):
    default_dir = os.path.join(config.CACHE_DIR, "transcoded")
    os.makedirs(default_dir, exist_ok=True)
    if shutil.disk_usage(default_dir).free >= needed_bytes:
        return default_dir
    # Fall back to the drive where the video lives
    drive = os.path.splitdrive(os.path.abspath(video_path))[0]
    if drive:
        alt = os.path.join(drive + os.sep, ".tvstreamer_cache")
        try:
            os.makedirs(alt, exist_ok=True)
            if shutil.disk_usage(alt).free >= needed_bytes:
                return alt
        except OSError:
            pass
    return default_dir


def _cleanup_old(directory, keep_name):
    try:
        for name in os.listdir(directory):
            if name != keep_name and name.endswith(".mkv"):
                try:
                    os.remove(os.path.join(directory, name))
                except OSError:
                    pass
    except OSError:
        pass


def convert_audio_to_ac3(path, info=None, audio_idx=None, progress=None, cancel_event=None, srt_bytes=None, sub_lang="rum", for_chromecast=False):
    """Remux video untouched + convert (or copy) selected audio track in a cached MKV.

    When srt_bytes is provided, all original embedded subtitles are stripped and only
    srt_bytes is muxed into the MKV as the sole default UTF-8 SRT track (for TVs like
    older Vortex/Vestel models that ignore external DLNA subtitles).
    """
    ff = ffmpeg_path()
    if not ff:
        raise RuntimeError("FFmpeg is not installed.")
    if info is None:
        info = probe(path) or {}
    duration = float(info.get("duration") or 0)
    audios = info.get("audios") or []
    if audio_idx is None:
        chosen = info.get("primary_audio") or (audios[0] if audios else {})
    else:
        chosen = next((a for a in audios if a.get("audio_idx") == audio_idx), {})
    sel_idx = int(chosen.get("audio_idx", audio_idx or 0))
    supported = chosen.get("supported", True if not audios else False)
    channels = min(int(chosen.get("channels") or 2), 6)  # AC3 supports up to 5.1 (6ch)
    bitrate = "640k" if channels >= 6 else "384k"
    vcodec = (((info.get("videos") or [{}])[0]).get("codec") or "").lower()
    is_hevc = vcodec in ("hevc", "h265")
    mode = ("cc_aac_hvc1" if is_hevc else "cc_aac") if for_chromecast else ("copy" if supported else "ac3")
    has_sub = (not for_chromecast) and bool(srt_bytes and srt_bytes.strip())
    sub_tag = f"|s{hashlib.sha1(srt_bytes).hexdigest()[:12]}" if has_sub else ""

    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}|a{sel_idx}|{mode}{sub_tag}".encode("utf-8")).hexdigest()
    ext = "mp4" if for_chromecast else "mkv"
    filename = f"{key}.{ext}"
    out_dir = _transcode_dir(path, st.st_size + 2 * 1024**3)
    out_path = os.path.join(out_dir, filename)

    if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
        log.info("Using cached %s remux: %s", mode, out_path)
        if progress:
            progress(1.0)
        return out_path

    _cleanup_old(out_dir, filename)
    tmp_path = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp.{ext}"
    tmp_srt = None
    if has_sub:
        tmp_srt = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp.srt"
        with open(tmp_srt, "wb") as sf:
            sf.write(srt_bytes)

    if for_chromecast:
        audio_args = ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-movflags", "+faststart"]
        if is_hevc:
            audio_args = ["-tag:v", "hvc1"] + audio_args
    else:
        audio_args = ["-c:a", "copy"] if supported else ["-c:a", "ac3", "-b:a", bitrate, "-ac", str(channels)]
    iso3 = re.sub(r"[^a-z]", "", (sub_lang or "rum").lower())[:3] or "rum"
    cmd = [ff, "-y", "-v", "error", "-i", path]
    if tmp_srt:
        cmd.extend(["-sub_charenc", "UTF-8", "-i", tmp_srt])
    cmd.extend(["-map", "0:v:0"])
    if audios:
        cmd.extend(["-map", f"0:a:{sel_idx}"])
    else:
        cmd.extend(["-map", "0:a:0?"])
    if tmp_srt:
        cmd.extend([
            "-map", "1:0",
            "-c:v", "copy",
            *audio_args,
            "-c:s", "srt",
            "-metadata:s:s:0", f"language={iso3}",
            "-disposition:s:0", "default",
        ])
    else:
        cmd.extend([
            "-c:v", "copy",
            *audio_args,
            "-sn",  # subtitles are sent separately via DLNA
        ])
    cmd.extend(["-progress", "pipe:1", "-nostats", tmp_path])
    log.info("Preparing track %s (%s, embed_sub=%s): %s", sel_idx, mode, has_sub, os.path.basename(path))
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
    )
    err_lines = []
    try:
        for line in proc.stdout:
            if cancel_event and cancel_event.is_set():
                proc.terminate()
                raise RuntimeError("Audio conversion cancelled.")
            if line.startswith("out_time_us=") and duration > 0 and progress:
                try:
                    us = int(line.split("=", 1)[1].strip())
                    if us > 0:
                        progress(min(0.99, (us / 1_000_000) / duration))
                except ValueError:
                    pass
            elif "=" not in line and line.strip():
                err_lines.append(line.strip())
                if len(err_lines) > 10:
                    err_lines.pop(0)
        proc.wait()
        if proc.returncode != 0:
            err = " ".join(err_lines).strip()
            raise RuntimeError(f"FFmpeg failed (code {proc.returncode}): {err[:300]}")
    except Exception:
        if proc.poll() is None:
            proc.terminate()
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
    finally:
        if tmp_srt and os.path.exists(tmp_srt):
            try:
                os.remove(tmp_srt)
            except OSError:
                pass

    os.replace(tmp_path, out_path)
    if progress:
        progress(1.0)
    log.info("Remux/conversion complete: %s", out_path)
    return out_path
