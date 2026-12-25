"""Sends video and sound with send_frame() and send_audio().

Two files stand in for a camera and a microphone:
    python examples/live_audio.py clip.h264 clip.aac 29.97
"""
import logging
import sys
import time
from pathlib import Path

from rtsp_server import RTSPServer
from rtsp_server.codecs import aac
from rtsp_server.codecs.h264 import split_frames, split_nals

logging.basicConfig(level=logging.INFO)
video_file, audio_file = sys.argv[1], sys.argv[2]
fps = float(sys.argv[3]) if len(sys.argv) > 3 else 25

video = split_frames(split_nals(Path(video_file).read_bytes()))
data = Path(audio_file).read_bytes()

# Cut the audio file into single ADTS frames
sound, start = [], 0
while start + 7 <= len(data):
    size = ((data[start + 3] & 3) << 11) | (data[start + 4] << 3) | (data[start + 5] >> 5)
    if size < 7:
        sys.exit(f"not an AAC file in ADTS form: {audio_file}")
    sound.append(data[start:start + size])
    start += size
sound_step = aac.load(audio_file).frame_duration

server = RTSPServer()
camera = server.add_stream("/cam", codec="h264", audio_codec="aac")
server.start()

try:
    begin = time.monotonic()
    v = a = 0                          # frames sent so far
    while True:
        video_at, audio_at = v / fps, a * sound_step
        at = begin + min(video_at, audio_at)
        time.sleep(max(0, at - time.monotonic()))
        if video_at <= audio_at:
            nals = video[v % len(video)]
            camera.send_frame(b"".join(b"\x00\x00\x00\x01" + nal for nal in nals), timestamp=at)
            v += 1
        else:
            camera.send_audio(sound[a % len(sound)], timestamp=at)
            a += 1
except KeyboardInterrupt:
    pass
finally:
    server.stop()
