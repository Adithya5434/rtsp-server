"""G.711 audio (PCMA and PCMU): 8000 samples a second, one byte each (RFC 3551).

It offers the same names as aac.py's AACAudio. There is no header of any kind,
so the bytes go into RTP packets just as they are.
"""
import math
from dataclasses import dataclass

from ..store import Chunks, map_file, total_size

SAMPLE_RATE = 8000
FRAME_SIZE = 160                       # bytes in one packet: 20 ms of sound
PAYLOAD_TYPES = {"pcmu": 0, "pcma": 8}    # numbers fixed by the RTP standard


@dataclass
class G711Audio:
    codec: str                         # "pcma" or "pcmu"
    frames: list[bytes]

    sample_rate = SAMPLE_RATE          # also the RTP clock of this track
    channels = 1
    frame_duration = FRAME_SIZE / SAMPLE_RATE
    marks_frames = False               # the marker bit is not set for this audio

    @property
    def payload_type(self) -> int:
        return PAYLOAD_TYPES[self.codec]

    @property
    def duration(self) -> float:
        return total_size(self.frames) / SAMPLE_RATE

    def start(self, index: int) -> float:
        """When a frame begins, in seconds from the first."""
        return index * self.frame_duration

    def index_at(self, seconds: float) -> int:
        """The first frame that begins at or after this time."""
        return math.ceil(seconds / self.frame_duration - 1e-9)

    def sdp_lines(self) -> list[str]:
        return [f"a=rtpmap:{self.payload_type} {self.codec.upper()}/{SAMPLE_RATE}",
                "a=ptime:20"]

    def packets(self, frame: bytes, size: int) -> list[bytes]:
        return [frame]


def parse(data: bytes, codec: str) -> G711Audio:
    """Cut raw samples into 20 ms frames. The last one may be shorter."""
    frames = [data[i:i + FRAME_SIZE] for i in range(0, len(data), FRAME_SIZE)]
    return G711Audio(codec, frames)


def load(file: str, codec: str) -> G711Audio:
    data = map_file(file)
    audio = G711Audio(codec, Chunks(data, 0, len(data), FRAME_SIZE))
    if not audio.frames:
        raise ValueError(f"no audio in {file}")
    return audio
