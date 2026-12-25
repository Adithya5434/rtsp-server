"""Sends frames with send_frame(). It reads test.h264 to stand in for a camera."""
import logging
import time
from pathlib import Path

from rtsp_server import RTSPServer
from rtsp_server.codecs.h264 import split_frames, split_nals

logging.basicConfig(level=logging.INFO)
frames = split_frames(split_nals(Path("test.h264").read_bytes()))

server = RTSPServer()
camera = server.add_stream("/cam", codec="h264")
server.start()

try:
    while True:
        for nals in frames:
            camera.send_frame(b"".join(b"\x00\x00\x00\x01" + nal for nal in nals))
            time.sleep(1 / 25)
except KeyboardInterrupt:
    pass
finally:
    server.stop()
