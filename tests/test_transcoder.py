"""Test FFmpeg detection, ffprobe, and DTS -> AC3 audio-only conversion."""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import transcoder  # noqa: E402
import app.main  # noqa: E402, F401

print("ffmpeg:", transcoder.ffmpeg_path())
print("ffprobe:", transcoder.ffprobe_path())
assert transcoder.is_available(), "FFmpeg/ffprobe not found!"

# 1. Probe real EAC3 episode
ep = r"D:\Torente\The.Lord.of.the.Rings.The.Rings.of.Power.S02.1080p.AMZN.WEB-DL.DD+5.1.H.264-playWEB\The.Lord.of.the.Rings.The.Rings.of.Power.S02E01.Elven.Kings.Under.the.Sky.1080p.AMZN.WEB-DL.DD+5.1.H.264-playWEB.mkv"
if os.path.isfile(ep):
    info = transcoder.probe(ep)
    print("episode probe:", info["videos"], info["audios"], "needs_transcode:", info["needs_audio_transcode"])
    assert not info["needs_audio_transcode"]

# 2. Generate a tiny 3s MKV with DTS audio and convert it
with tempfile.TemporaryDirectory() as tmp:
    dts_mkv = os.path.join(tmp, "sample_dts.mkv")
    subprocess.run([
        transcoder.ffmpeg_path(), "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "dca", "-strict", "-2",
        dts_mkv,
    ], check=True)
    dts_info = transcoder.probe(dts_mkv)
    print("dts probe:", dts_info["audios"], "needs_transcode:", dts_info["needs_audio_transcode"])
    assert dts_info["needs_audio_transcode"], "Expected DTS to require transcode"

    pcts = []
    out_mkv = transcoder.convert_audio_to_ac3(dts_mkv, dts_info, progress=lambda f: pcts.append(round(f, 2)))
    out_info = transcoder.probe(out_mkv)
    print("converted probe:", out_info["videos"], out_info["audios"], "needs_transcode:", out_info["needs_audio_transcode"])
    print("progress steps:", pcts[-3:])
    assert out_info["videos"][0]["codec"] == "h264"
    assert out_info["audios"][0]["codec"] == "ac3"
    assert not out_info["needs_audio_transcode"]
    os.remove(out_mkv)

print("ALL TRANSCODER TESTS PASSED")
