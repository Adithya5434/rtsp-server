"""MP3 audio (RFC 2250). PyAV finds the frames; here they are packed for RTP."""
import math
import struct
from bisect import bisect_left
from itertools import accumulate

PAYLOAD_TYPE = 14                      # fixed number for MPEG audio
CLOCK = 90000


class MP3Audio:
    codec = "mp3"
    sample_rate = CLOCK                # the RTP clock, not the sound's rate
    channels = 2
    payload_type = PAYLOAD_TYPE
    frame_duration = 1152 / 44100      # typical; each frame has its own length
    marks_frames = False

    def __init__(self, frames: list[bytes], durations: list[float]):
        self.frames = frames
        self._starts = [0.0, *accumulate(durations)]   # the last entry is the total

    @property
    def duration(self) -> float:
        return self._starts[-1]

    def start(self, index: int) -> float:
        return self._starts[index]

    def index_at(self, seconds: float) -> int:
        return bisect_left(self._starts, seconds - 1e-6, 0, len(self.frames))

    def sdp_lines(self) -> list[str]:
        return [f"a=rtpmap:{PAYLOAD_TYPE} MPA/{CLOCK}"]

    def packets(self, frame: bytes, size: int) -> list[bytes]:
        """Each packet starts with 2 unused bytes and its offset in the frame."""
        step = size - 4
        return [struct.pack("!HH", 0, i) + frame[i:i + step]
                for i in range(0, len(frame), step)]


class LiveMP3:
    """Turns a live MP3 byte stream, cut anywhere, into frames."""

    def __init__(self):
        try:
            import av
        except ImportError:
            raise ImportError('live MP3 needs PyAV: pip install "rtsp-server[files]"') from None
        self._av = av
        self._parser = av.CodecContext.create("mp3", "r")
        self._decoder = av.CodecContext.create("mp3", "r")
        self._length = None            # seconds of sound in each frame

    def parse(self, data: bytes) -> MP3Audio:
        frames = []
        for packet in self._parser.parse(data):
            if not packet.size:
                continue
            frame = bytes(packet)
            if self._length is None:   # decode once to learn the frame length
                try:
                    for sound in self._decoder.decode(packet):
                        self._length = sound.samples / sound.sample_rate
                except self._av.FFmpegError:
                    continue           # a tag or half a frame at the start
                if self._length is None:
                    continue
            frames.append(frame)
        return MP3Audio(frames, [self._length] * len(frames) if frames else [])
