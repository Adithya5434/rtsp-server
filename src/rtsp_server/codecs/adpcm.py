"""G.722 and G.726 audio (RFC 3551): compressed samples with no header.

Both use an RTP clock of 8000. For G.722 that is a quirk of the standard:
the sound has 16000 samples a second, and each byte holds two of them.
"""
import math
from dataclasses import dataclass

from ..store import Chunks, map_file, total_size

FRAMES_PER_SECOND = 50                 # one packet for every 20 ms
# our name -> bits in each tick of the 8000 Hz clock
BITS = {"g722": 8, "g726-16": 2, "g726-24": 3, "g726-32": 4, "g726-40": 5}


@dataclass
class ADPCMAudio:
    codec: str                         # one of BITS
    frames: list[bytes]

    sample_rate = 8000                 # the RTP clock of this track
    channels = 1
    frame_duration = 1 / FRAMES_PER_SECOND
    marks_frames = False

    @property
    def payload_type(self) -> int:
        return 9 if self.codec == "g722" else 97     # G.722 has a fixed number

    @property
    def duration(self) -> float:
        return total_size(self.frames) * 8 / BITS[self.codec] / self.sample_rate

    def start(self, index: int) -> float:
        return index * self.frame_duration

    def index_at(self, seconds: float) -> int:
        return math.ceil(seconds / self.frame_duration - 1e-9)

    def sdp_lines(self) -> list[str]:
        name = self.codec.upper()      # G722, G726-32 and so on
        return [f"a=rtpmap:{self.payload_type} {name}/{self.sample_rate}"]

    def packets(self, frame: bytes, size: int) -> list[bytes]:
        return [frame]


def reorder(data: bytes, bits: int) -> bytes:
    """Turn G.726 samples packed first-sample-high (as in some WAV files) into
    the first-sample-low order of RTP, which more players understand."""
    out = bytearray()
    mask = (1 << bits) - 1
    for start in range(0, len(data) - bits + 1, bits):     # 8 samples at a time
        group = int.from_bytes(data[start:start + bits], "big")
        samples = [(group >> (bits * (7 - i))) & mask for i in range(8)]
        out += sum(value << (bits * i) for i, value in enumerate(samples)).to_bytes(bits, "little")
    return bytes(out)


def packet_size(codec: str) -> int:
    return 8000 // FRAMES_PER_SECOND * BITS[codec] // 8


def parse(data: bytes, codec: str) -> ADPCMAudio:
    bits = BITS[codec]
    if len(data) * 8 % bits:
        raise ValueError(f"{codec} audio must come in whole samples ({bits} bytes hold 8)")
    size = packet_size(codec)
    return ADPCMAudio(codec, [data[i:i + size] for i in range(0, len(data), size)])


def load(file: str, codec: str) -> ADPCMAudio:
    """A file of raw samples. A cut-off last sample is ignored."""
    data = map_file(file)
    size = len(data)
    while size and size * 8 % BITS[codec]:
        size -= 1
    if not size:
        raise ValueError(f"no audio in {file}")
    return ADPCMAudio(codec, Chunks(data, 0, size, packet_size(codec)))
