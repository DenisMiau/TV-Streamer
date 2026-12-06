"""Minimal MKV (Matroska/EBML) reader: list tracks and extract text subtitles to SRT."""
import re

TYPES = {1: "video", 2: "audio", 17: "subtitle"}
TEXT_SUB_CODECS = ("S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA")

_FIELDS = {
    0xD7: "number", 0x83: "type", 0x86: "codec", 0x22B59C: "lang",
    0x22B59D: "lang_ietf", 0x536E: "name", 0x88: "default", 0x55AA: "forced",
}
_INT_FIELDS = ("number", "type", "default", "forced")


def _vint(buf, pos, keep_marker):
    first = buf[pos]
    length, mask = 1, 0x80
    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1
    value = first if keep_marker else first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | buf[pos + i]
    return value, length


def _parse(buf, start, end, out, current=None):
    pos = start
    while pos < end - 2:
        eid, l1 = _vint(buf, pos, True)
        size, l2 = _vint(buf, pos + l1, False)
        data = pos + l1 + l2
        unknown = size == (1 << (7 * l2)) - 1
        if eid in (0x18538067, 0x1654AE6B):  # Segment, Tracks
            _parse(buf, data, end if unknown else min(end, data + size), out)
            return True
        if eid == 0xAE:  # TrackEntry
            entry = {}
            _parse(buf, data, data + size, out, entry)
            out.append(entry)
        elif current is not None and eid in _FIELDS:
            raw = buf[data:data + size]
            key = _FIELDS[eid]
            if key in _INT_FIELDS:
                current[key] = int.from_bytes(raw, "big")
            else:
                current[key] = raw.decode("utf-8", "replace").rstrip("\x00")
        elif eid == 0x1F43B675 and current is None and out:  # Cluster after tracks
            return True
        if unknown:
            return False
        pos = data + size
    return False


def list_tracks(path, read_bytes=32 * 1024 * 1024):
    """Return list of dicts: number, type, codec, lang, name, default, forced."""
    with open(path, "rb") as f:
        buf = f.read(read_bytes)
    if buf[:4] != b"\x1a\x45\xdf\xa3":
        return []
    _, l1 = _vint(buf, 0, True)
    size, l2 = _vint(buf, l1, False)
    tracks = []
    try:
        _parse(buf, l1 + l2 + size, len(buf), tracks)
    except IndexError:
        pass
    for t in tracks:
        t["kind"] = TYPES.get(t.get("type"), "other")
        t["language"] = t.get("lang_ietf") or t.get("lang") or "eng"
        t.setdefault("default", 1)
        t.setdefault("forced", 0)
        t.setdefault("name", "")
        t.setdefault("codec", "")
    return tracks


# ---------------------------------------------------------------- SRT extraction
def _fread_vint(f, keep_marker):
    first = f.read(1)
    if not first:
        return None, 0
    b = first[0]
    length, mask = 1, 0x80
    while length <= 8 and not (b & mask):
        mask >>= 1
        length += 1
    value = b if keep_marker else b & (mask - 1)
    for x in f.read(length - 1):
        value = (value << 8) | x
    return value, length


def _srt_time(ms):
    ms = max(0, int(ms))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


_ASS_TAG = re.compile(r"\{[^}]*\}")


def _clean_text(text, codec):
    if "ASS" in codec or "SSA" in codec:
        parts = text.split(",", 8)  # ReadOrder,Layer,Style,Name,ML,MR,MV,Effect,Text
        text = parts[-1] if len(parts) == 9 else text
        text = _ASS_TAG.sub("", text).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return text.strip()


def extract_srt(path, track_no, codec="S_TEXT/UTF8", progress=None, cancel_event=None):
    """Extract a text subtitle track to SRT. progress(fraction) is called periodically."""
    cues = []
    scale = 1_000_000
    with open(path, "rb", buffering=1024 * 1024) as f:
        f.seek(0, 2)
        file_end = f.tell()
        if file_end <= 0:
            return ""
        f.seek(0)
        eid0, _ = _fread_vint(f, True)
        size, _ = _fread_vint(f, False)
        if eid0 is None or size is None:
            return ""
        f.seek(size, 1)
        cluster_ts = 0
        group = None
        group_end = None
        last_report = 0

        def flush():
            if group and group[2] is not None:
                dur = group[1] * scale / 1e6 if group[1] is not None else None
                cues.append((group[0], dur, group[2]))

        while True:
            pos = f.tell()
            if group is not None and pos >= group_end:
                flush()
                group = group_end = None
            if pos >= file_end:
                break
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Subtitle extraction cancelled.")
            if progress and pos - last_report > 64 * 1024 * 1024:
                last_report = pos
                progress(pos / file_end)
            eid, l1 = _fread_vint(f, True)
            if eid is None:
                break
            size, l2 = _fread_vint(f, False)
            if size is None:
                break
            unknown = size == (1 << (7 * l2)) - 1
            data = f.tell()
            end = file_end if unknown else data + size
            if eid in (0x18538067, 0x1F43B675, 0x1549A966):  # Segment, Cluster, Info
                continue
            if eid == 0xA0:  # BlockGroup
                group, group_end = [None, None, None], end
                continue
            if eid == 0x2AD7B1:
                scale = int.from_bytes(f.read(size), "big")
            elif eid == 0xE7:
                cluster_ts = int.from_bytes(f.read(size), "big")
            elif eid == 0x9B and group is not None:
                group[1] = int.from_bytes(f.read(size), "big")
            elif eid in (0xA3, 0xA1):
                tn, tl = _fread_vint(f, False)
                if tn == track_no:
                    hdr = f.read(3)
                    rem = size - tl - 3
                    if len(hdr) == 3 and rem > 0:
                        rel = int.from_bytes(hdr[:2], "big", signed=True)
                        text = f.read(rem).decode("utf-8", "replace")
                        start_ms = (cluster_ts + rel) * scale / 1e6
                        if eid == 0xA1 and group is not None:
                            group[0], group[2] = start_ms, text
                        else:
                            cues.append((start_ms, None, text))
            f.seek(end)
        flush()

    cues.sort(key=lambda c: c[0])
    out = []
    n = 0
    for i, (start, dur, text) in enumerate(cues):
        text = _clean_text(text, codec)
        if not text:
            continue
        if dur is None:
            nxt = cues[i + 1][0] if i + 1 < len(cues) else start + 3000
            dur = min(nxt - start, 5000)
        n += 1
        out.append(f"{n}\n{_srt_time(start)} --> {_srt_time(start + dur)}\n{text}\n")
    if progress:
        progress(1.0)
    return "\n".join(out)
