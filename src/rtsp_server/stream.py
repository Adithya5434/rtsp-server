import time
from bisect import bisect_right
from pathlib import Path

from . import aac, h264, h265
from .h264 import split_nals

FORMATS = {"h264": h264, "h265": h265}
EXTENSIONS = {".h264": "h264", ".264": "h264",
              ".h265": "h265", ".265": "h265", ".hevc": "h265"}


class Stream:
    def __init__(self, path: str, file: str | None = None, codec: str | None = None,
                 loop: bool = True, fps: float = 25, server=None, audio: str | None = None):
        if audio is not None and file is None:
            raise ValueError("audio needs a video file; live audio is not supported yet")
        if file is not None:
            if not Path(file).is_file():
                raise FileNotFoundError(file)
            codec = codec or EXTENSIONS.get(Path(file).suffix.lower())
        if codec not in FORMATS:
            raise ValueError(f"unknown or missing codec: {codec}")

        self.path = path
        self.file = file
        self.audio = None if audio is None else aac.load(audio)
        self.codec = codec
        self.format = FORMATS[codec]   # the h264 or h265 module
        self.loop = loop
        self.paused = False
        self.fps = fps
        self.frames: list[list[bytes]] = []
        self._sets = {}                # NAL type -> latest parameter set
        self._server = server
        self._viewers = set()          # sessions that are playing
        if file is not None:
            nals = split_nals(Path(file).read_bytes())
            for nal in nals:
                kind = self.format.nal_type(nal)
                if kind in self.format.PARAMETER_SETS:
                    self._sets.setdefault(kind, nal)
            if self.parameter_sets is None:
                raise ValueError(f"no decoder settings found: is this a raw {self.format.NAME} file?")
            self.frames = self.format.split_frames(nals)
            if not self.frames:
                raise ValueError(f"no video frames in {file}")
        # Frame numbers where decoding can start
        self.keyframes = [i for i, frame in enumerate(self.frames)
                          if any(self.format.is_keyframe(nal) for nal in frame)]

    @property
    def parameter_sets(self) -> list[bytes] | None:
        """The settings a decoder needs, in order; None until all have arrived."""
        kinds = self.format.PARAMETER_SETS
        if not all(kind in self._sets for kind in kinds):
            return None
        return [self._sets[kind] for kind in kinds]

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
        """Send one encoded frame (in this stream's codec) to everyone watching. Safe from any thread.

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
            kind = self.format.nal_type(nal)
            if kind in self.format.PARAMETER_SETS:
                self._sets[kind] = nal

        keyframe = any(self.format.is_keyframe(nal) for nal in nals)
        sets = self.parameter_sets or []
        present = {self.format.nal_type(nal) for nal in nals}
        # Settings this frame lacks, for a viewer who is just starting
        missing = [s for s in sets if self.format.nal_type(s) not in present]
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
                frame = [*missing, *nals]
            session.queue.put_nowait((frame, when))
