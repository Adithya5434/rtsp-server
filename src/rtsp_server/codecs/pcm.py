"""Uncompressed audio: L16 (RFC 3551) and L24 (RFC 3190).

Samples go into RTP packets with no header, most significant byte first.
Files and send_audio() give them least significant byte first, as WAV files
and microphones do, so the bytes of each sample are swapped here.
"""
import math
import struct
from dataclasses import dataclass

from ..rtp import MAX_PAYLOAD
from ..store import Chunks, map_file, total_size

PAYLOAD_TYPE = 97
WIDTHS = {"l16": 2, "l24": 3}          # bytes in one sample


@dataclass
class PCMAudio:
    codec: str                         # "l16" or "l24"
    sample_rate: int                   # also the RTP clock of this track
    channels: int
    frames: list[bytes]                # already in network byte order

    payload_type = PAYLOAD_TYPE
    marks_frames = False

    @property
    def block(self) -> int:
        """Bytes for one moment of sound: one sample of every channel."""
        return WIDTHS[self.codec] * self.channels

    @property
    def samples_per_frame(self) -> int:
        # 20 ms, or less if that would not fit in one packet
        return min(self.sample_rate // 50, MAX_PAYLOAD // self.block)

    @property
    def frame_duration(self) -> float:
        return self.samples_per_frame / self.sample_rate

    @property
    def duration(self) -> float:
        return total_size(self.frames) / self.block / self.sample_rate

    def start(self, index: int) -> float:
        """When a frame begins, in seconds from the first."""
        return index * self.frame_duration

    def index_at(self, seconds: float) -> int:
        """The first frame that begins at or after this time."""
        return math.ceil(seconds / self.frame_duration - 1e-9)

    def sdp_lines(self) -> list[str]:
        return [f"a=rtpmap:{PAYLOAD_TYPE} {self.codec.upper()}/{self.sample_rate}/{self.channels}"]

    def packets(self, frame: bytes, size: int) -> list[bytes]:
        return [frame]


def _swap(data: bytes, width: int) -> bytes:
    """Reverse the bytes of every sample."""
    swapped = bytearray(data)
    swapped[0::width] = data[width - 1::width]
    swapped[width - 1::width] = data[0::width]
    return bytes(swapped)


def parse(data: bytes, codec: str, sample_rate: int, channels: int) -> PCMAudio:
    """Cut little-endian samples into frames that fit a packet."""
    audio = PCMAudio(codec, sample_rate, channels, [])
    if len(data) % audio.block:
        raise ValueError(f"{codec} audio must come in whole samples of {audio.block} bytes")
    data = _swap(data, WIDTHS[codec])
    step = audio.samples_per_frame * audio.block
    audio.frames = [data[i:i + step] for i in range(0, len(data), step)]
    return audio


def view(data, start: int, end: int, codec: str, sample_rate: int, channels: int) -> PCMAudio:
    """Like parse(), for samples in a file: they are swapped as they are read."""
    width = WIDTHS[codec]
    audio = PCMAudio(codec, sample_rate, channels, [])
    audio.frames = Chunks(data, start, end, audio.samples_per_frame * audio.block,
                          change=lambda piece: _swap(piece, width))
    return audio


def load(file: str) -> PCMAudio:
    """Read a WAV file with 16 or 24 bit samples."""
    data = map_file(file)
    error = ValueError(f"not a 16 or 24 bit PCM WAV file: {file}")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise error
    form, start = None, 12
    while start + 8 <= len(data):      # a WAV file is a row of named chunks
        name, size = struct.unpack("<4sI", data[start:start + 8])
        first = start + 8
        length = max(0, min(size, len(data) - first))    # the file may be cut off
        if name == b"fmt " and length >= 16:
            form = struct.unpack("<HHIIHH", data[first:first + 16])
        elif name == b"data" and form:
            kind, channels, rate, _, _, bits = form
            codec = {16: "l16", 24: "l24"}.get(bits)
            # 1 is plain PCM; 0xFFFE is the extended header ffmpeg uses for 24 bit
            if kind not in (1, 0xFFFE) or codec is None or not 1 <= channels <= 2 or rate < 1000:
                raise error
            usable = length - length % (WIDTHS[codec] * channels)
            if usable:
                return view(data, first, first + usable, codec, rate, channels)
        start += 8 + size + size % 2   # chunks are padded to an even size
    raise error
