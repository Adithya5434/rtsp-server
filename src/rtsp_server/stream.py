import time
from bisect import bisect_right
from pathlib import Path

from .h264 import NAL_PPS, NAL_SPS, find_parameter_sets, nal_type, split_frames, split_nals

CODECS = {".h264": "h264", ".264": "h264"}


class Stream:
    def __init__(self, path: str, file: str | None = None, codec: str | None = None,
                 loop: bool = True, fps: float = 25, server=None):
        if file is not None:
            if not Path(file).is_file():
                raise FileNotFoundError(file)
            codec = codec or CODECS.get(Path(file).suffix.lower())
        if codec not in CODECS.values():
            raise ValueError(f"unknown or missing codec: {codec}")

        self.path = path
        self.file = file
        self.codec = codec
        self.loop = loop
        self.paused = False
        self.fps = fps
        self.frames: list[list[bytes]] = []
        self.sps = self.pps = None
        self._server = server
        self._viewers = set()          # sessions that are playing
        if file is not None:
            nals = split_nals(Path(file).read_bytes())
            self.sps, self.pps = find_parameter_sets(nals)
            self.frames = split_frames(nals)
            if not self.frames:
                raise ValueError(f"no video frames in {file}")
        # Frame numbers where decoding can start (IDR pictures)
        self.keyframes = [i for i, frame in enumerate(self.frames)
                          if any(nal_type(nal) == 5 for nal in frame)]

    @property
    def duration(self) -> float | None:
        """Length of the file in seconds; None for live streams."""
        return None if self.file is None else len(self.frames) / self.fps

    def keyframe_before(self, index: int) -> int:
        """The last keyframe at or before this frame."""
        found = bisect_right(self.keyframes, index)
        return self.keyframes[found - 1] if found else 0

    @property
    def viewers(self) -> int:
        return len(self._viewers)

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def remove(self) -> None:
        """Delete this stream and disconnect its viewers."""
        self._server.remove_stream(self.path)

    def send_frame(self, data: bytes, timestamp: float | None = None) -> None:
        """Send one encoded H.264 frame to everyone watching. Safe from any thread.

        timestamp is in seconds; leave it out to use the time of the call.
        """
        if self.file is not None:
            raise RuntimeError("send_frame() is only for streams without a file")
        when = time.monotonic() if timestamp is None else timestamp
        self._server._call(self._deliver, bytes(data), when)

    def _deliver(self, data: bytes, when: float) -> None:
        nals = split_nals(data)
        if not nals:
            return
        for nal in nals:               # remember the decoder settings for DESCRIBE
            if nal_type(nal) == NAL_SPS:
                self.sps = nal
            elif nal_type(nal) == NAL_PPS:
                self.pps = nal

        keyframe = any(nal_type(nal) == 5 for nal in nals)
        for session in self._viewers:
            if self.paused:
                session.need_keyframe = True
                session.touch()    # our silence, not the viewer's
                continue
            if session.queue.full():   # viewer too slow: skip ahead
                while not session.queue.empty():
                    session.queue.get_nowait()
                session.need_keyframe = True
            frame = nals
            if session.need_keyframe:
                if not keyframe:
                    session.touch()
                    continue
                session.need_keyframe = False
                if self.sps and self.pps and not any(nal_type(n) == NAL_SPS for n in nals):
                    frame = [self.sps, self.pps, *nals]
            session.queue.put_nowait((frame, when))
