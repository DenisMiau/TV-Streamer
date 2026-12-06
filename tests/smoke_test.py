"""Offline smoke tests (no TV commands)."""
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, mkv  # noqa: E402
from app.media_server import MediaServer  # noqa: E402

FOLDER = r"D:\Torente\The.Lord.of.the.Rings.The.Rings.of.Power.S02.1080p.AMZN.WEB-DL.DD+5.1.H.264-playWEB"
files = config.scan_folder(FOLDER)
print("files:", len(files))
f = files[0]
tracks = mkv.list_tracks(f)
print("tracks:", len(tracks), [t["language"] for t in tracks if t["kind"] == "subtitle"][:5])
print("external subs:", config.external_subtitles(f))

srv = MediaServer(port=8790)
entry = srv.publish(f, b"1\n00:00:01,000 --> 00:00:02,000\nTest\n")
url, didl = srv.didl(entry, "Test", "127.0.0.1")
req = urllib.request.Request(url, headers={"Range": "bytes=100-199"})
with urllib.request.urlopen(req) as r:
    body = r.read()
    print("range:", r.status, r.headers["Content-Range"], len(body), r.headers.get("CaptionInfo.sec"))
with open(f, "rb") as fh:
    fh.seek(100)
    assert fh.read(100) == body
with urllib.request.urlopen(url.rsplit("/", 1)[0] + "/sub.srt") as r:
    print("srt:", r.status, r.read()[:20])
srv.shutdown()
print("OK")
