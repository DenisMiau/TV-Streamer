"""SRT subtitle timestamp shifting (sync adjustment) and automatic translation."""
import hashlib
import json
import os
import re
import threading
import urllib.parse
import urllib.request

from . import config

_TS_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)

TRANSLATE_CACHE = os.path.join(config.CACHE_DIR, "translated")

_LANG_MAP = {
    "rum": "ro", "ron": "ro", "ro": "ro",
    "eng": "en", "en": "en",
    "fre": "fr", "fra": "fr", "fr": "fr",
    "ger": "de", "deu": "de", "de": "de",
    "ita": "it", "it": "it",
    "spa": "es", "es": "es",
    "hun": "hu", "hu": "hu",
}


def target_iso(lang_code: str) -> str:
    return _LANG_MAP.get((lang_code or "ro").lower().split("-")[0], "ro")


def _to_ms(h, m, s, ms):
    return ((int(h) * 3600 + int(m) * 60 + int(s)) * 1000) + int(ms)


def _fmt_ms(total_ms):
    total_ms = max(0, int(round(total_ms)))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


_ASS_TAG_RE = re.compile(r"\{\\[^}]+\}")
_RO_CEDILLA_TABLE = str.maketrans({"ş": "ș", "ţ": "ț", "Ş": "Ș", "Ţ": "Ț"})
_RO_MOJIBAKE = (
    ("Ã®", "î"), ("ÃŽ", "Î"), ("Ã¢", "â"), ("Ã‚", "Â"),
    ("Äƒ", "ă"), ("Ä‚", "Ă"), ("È™", "ș"), ("È˜", "Ș"),
    ("È›", "ț"), ("Èš", "Ț"), ("ÅŸ", "ș"), ("Åž", "Ș"),
    ("Å£", "ț"), ("Å¢", "Ț"),
)


def clean_srt_for_tv(srt_bytes: bytes) -> bytes:
    """Normalize Romanian encoding/diacritics to clean UTF-8 and strip ASS/SSA override tags ({\\an8}, etc.)."""
    if not srt_bytes:
        return srt_bytes
    try:
        text = srt_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = srt_bytes.decode("cp1250")
        except UnicodeDecodeError:
            text = srt_bytes.decode("utf-8", "replace")
    for bad, good in _RO_MOJIBAKE:
        if bad in text:
            text = text.replace(bad, good)
    text = text.translate(_RO_CEDILLA_TABLE)
    if "{\\" in text:
        text = _ASS_TAG_RE.sub("", text)
    return text.encode("utf-8")


def shift_srt(srt_bytes: bytes, offset_seconds: float) -> bytes:
    """Shift all cues in an SRT byte buffer by offset_seconds (positive = later, negative = earlier)."""
    if not srt_bytes:
        return srt_bytes
    srt_bytes = clean_srt_for_tv(srt_bytes)
    if abs(offset_seconds) < 1e-6:
        return srt_bytes
    delta_ms = int(round(offset_seconds * 1000))
    text = srt_bytes.decode("utf-8", "replace")

    def repl(m):
        start = max(0, _to_ms(*m.groups()[:4]) + delta_ms)
        end = max(start + 200, _to_ms(*m.groups()[4:]) + delta_ms)
        return f"{_fmt_ms(start)} --> {_fmt_ms(end)}"

    return _TS_RE.sub(repl, text).encode("utf-8")


_CREDIT_SUB_RE = re.compile(
    r"(subtitr|traduc|adaptar|sync|resync|opensubtitles|addic7ed|subs\.ro|regie|"
    r"translated\s+by|subtitled\s+by|captioned\s+by|dubbing|captioning|"
    r"\[(?:music|muzic|song|c[aâ]ntec|end|sf[aâ]r[sș]it|credits|outro)[^\]]*\]|"
    r"www\.|https?://|\.com\b|\.ro\b|@|^[\s♪♫#*~-]+$)",
    re.IGNORECASE,
)


def last_dialogue_end_sec(srt_bytes: bytes, duration: float = 0) -> int | None:
    """Return timestamp (seconds + 5s) of the last real dialogue cue in an SRT subtitle."""
    if not srt_bytes:
        return None
    text = srt_bytes.decode("utf-8", "replace")
    blocks = _parse_srt(text)
    for header, body in reversed(blocks):
        if not body:
            continue
        clean = re.sub(r"<[^>]+>", "", body)
        clean = _ASS_TAG_RE.sub("", clean).strip()
        if not clean or _CREDIT_SUB_RE.search(clean):
            continue
        ts_line = header[-1] if header else ""
        m = _TS_RE.search(ts_line)
        if not m:
            continue
        end_sec = _to_ms(*m.groups()[4:]) // 1000
        if duration > 0:
            if duration * 0.78 <= end_sec <= duration:
                return min(int(duration) - 5, end_sec + 5)
            return None
        return end_sec + 5
    return None


# ---------------------------------------------------------------- SRT translation
def _parse_srt(text: str):
    """Parse SRT into list of (header_lines, text_body) blocks."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    raw_blocks = re.split(r"\n{2,}", text.strip())
    blocks = []
    for blk in raw_blocks:
        lines = blk.split("\n")
        ts_idx = None
        for i, line in enumerate(lines[:3]):
            if _TS_RE.search(line):
                ts_idx = i
                break
        if ts_idx is None:
            blocks.append((lines, None))
        else:
            header = lines[:ts_idx + 1]
            body = "\n".join(lines[ts_idx + 1:]).strip()
            blocks.append((header, body))
    return blocks


def _google_translate_text(text: str, target_lang: str) -> str:
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&dt=t"
    body = urllib.parse.urlencode({"tl": target_lang, "q": text}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    parts = [seg[0] for seg in (data[0] or []) if seg and seg[0]]
    return "".join(parts)


_SEP = "\n<<<S9X>>>\n"
_SEP_RE = re.compile(r"\s*<<<\s*S9X\s*>>>\s*", re.IGNORECASE)


def _translate_batch(texts, target_lang, cancel_event=None):
    if not texts:
        return []
    if cancel_event and cancel_event.is_set():
        raise RuntimeError("Subtitle translation cancelled.")
    joined = _SEP.join(texts)
    translated = _google_translate_text(joined, target_lang)
    if cancel_event and cancel_event.is_set():
        raise RuntimeError("Subtitle translation cancelled.")
    pieces = _SEP_RE.split(translated.strip())
    if len(pieces) == len(texts):
        return [p.strip() for p in pieces]
    # Fallback: split batch in half if delimiter count didn't match
    if len(texts) > 1:
        mid = len(texts) // 2
        return (
            _translate_batch(texts[:mid], target_lang, cancel_event=cancel_event)
            + _translate_batch(texts[mid:], target_lang, cancel_event=cancel_event)
        )
    return [translated.strip()]


def translate_srt(srt_bytes: bytes, target_lang: str = "ro", progress=None, cancel_event=None) -> bytes:
    """Translate an SRT byte buffer into target_lang (cached on disk)."""
    if not srt_bytes:
        raise RuntimeError("Empty subtitle.")
    tl = target_iso(target_lang)
    os.makedirs(TRANSLATE_CACHE, exist_ok=True)
    key = hashlib.sha1(srt_bytes + f"|{tl}".encode("utf-8")).hexdigest()
    cache_file = os.path.join(TRANSLATE_CACHE, f"{key}.{tl}.srt")
    if os.path.isfile(cache_file) and os.path.getsize(cache_file) > 0:
        if progress:
            progress(1.0)
        with open(cache_file, "rb") as f:
            return f.read()

    text = srt_bytes.decode("utf-8", "replace")
    blocks = _parse_srt(text)
    # Deduplicate identical cues (huge speedup on anime ASS subtitles with repeated signs/karaoke)
    unique_texts = []
    text_to_indices = {}
    for i, (_, body) in enumerate(blocks):
        if not body:
            continue
        clean_body = re.sub(r"\{[^}]*\}", "", body).strip()
        if not clean_body:
            continue
        if clean_body not in text_to_indices:
            text_to_indices[clean_body] = []
            unique_texts.append(clean_body)
        text_to_indices[clean_body].append(i)

    total = len(unique_texts)
    if total == 0:
        return srt_bytes

    # Group unique cues into compact batches (~1600 chars / 18 cues) for fast parallel translation
    batches = []
    cur_batch, cur_len = [], 0
    for u_idx, body in enumerate(unique_texts):
        if cur_batch and (cur_len + len(body) + len(_SEP) > 1600 or len(cur_batch) >= 18):
            batches.append(cur_batch)
            cur_batch, cur_len = [], 0
        cur_batch.append(u_idx)
        cur_len += len(body) + len(_SEP)
    if cur_batch:
        batches.append(cur_batch)

    from concurrent.futures import ThreadPoolExecutor, as_completed

    done_cues = 0
    translated_unique = {}
    prog_lock = threading.Lock()

    def _run_batch(b_idxs):
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Subtitle translation cancelled.")
        src = [unique_texts[u] for u in b_idxs]
        out = _translate_batch(src, tl, cancel_event=cancel_event)
        return b_idxs, out

    with ThreadPoolExecutor(max_workers=min(4, len(batches))) as ex:
        futs = [ex.submit(_run_batch, b) for b in batches]
        for fut in as_completed(futs):
            if cancel_event and cancel_event.is_set():
                for f in futs:
                    f.cancel()
                raise RuntimeError("Subtitle translation cancelled.")
            b_idxs, out_texts = fut.result()
            with prog_lock:
                for u_idx, tr_text in zip(b_idxs, out_texts):
                    translated_unique[u_idx] = tr_text or unique_texts[u_idx]
                done_cues += len(b_idxs)
                if progress:
                    progress(min(0.99, done_cues / total))

    translated_bodies = {}
    for u_idx, orig_text in enumerate(unique_texts):
        tr_val = translated_unique.get(u_idx, orig_text)
        for blk_i in text_to_indices[orig_text]:
            translated_bodies[blk_i] = tr_val

    out_blocks = []
    for i, (header, body) in enumerate(blocks):
        if body is None:
            out_blocks.append("\n".join(header))
        else:
            out_blocks.append("\n".join(header) + "\n" + translated_bodies.get(i, body))

    result = ("\n\n".join(out_blocks) + "\n").encode("utf-8")
    tmp = f"{cache_file}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(result)
        os.replace(tmp, cache_file)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    if progress:
        progress(1.0)
    return result
