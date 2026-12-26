"""Opus audio: reading Ogg Opus files (RFC 7845), RTP and SDP (RFC 7587).

One Opus packet goes into one RTP packet, with no extra header. The RTP clock
is always 48000, whatever the sound was recorded at.
"""
import math
import struct
from bisect import bisect_left
from itertools import accumulate

from ..store import Spool, map_file

CLOCK = 48000
PAYLOAD_TYPE = 97


def samples(packet: bytes) -> int:
    """How much sound a packet holds, in 48000ths of a second (RFC 6716 3.1)."""
    if not packet:
        raise ValueError("empty Opus packet")
    config = packet[0] >> 3            # the first byte says mode and frame size
    if config < 12:                    # speech mode: 10, 20, 40 or 60 ms
        size = (480, 960, 1920, 2880)[config % 4]
    elif config < 16:                  # mixed mode: 10 or 20 ms
        size = (480, 960)[config % 2]
    else:                              # music mode: 2.5, 5, 10 or 20 ms
        size = (120, 240, 480, 960)[config % 4]
    code = packet[0] & 3               # and how many frames follow
    if code == 3 and len(packet) < 2:
        raise ValueError("broken Opus packet")
    count = (1, 2, 2)[code] if code < 3 else packet[1] & 0x3F
    if not 0 < size * count <= CLOCK * 120 // 1000:    # 120 ms at most
        raise ValueError("broken Opus packet")
    return size * count


class OpusAudio:
    codec = "opus"
    sample_rate = CLOCK
    payload_type = PAYLOAD_TYPE
    frame_duration = 0.02              # the usual length; packets may differ
    marks_frames = False

    def __init__(self, channels: int, frames: list[bytes]):
        self.channels = channels
        self.frames = frames
        # where each packet starts, in samples; the last entry is the total
        self._starts = [0, *accumulate(map(samples, frames))]

    @property
    def duration(self) -> float:
        return self._starts[-1] / CLOCK

    def start(self, index: int) -> float:
        """When a packet begins, in seconds from the first."""
        return self._starts[index] / CLOCK

    def index_at(self, seconds: float) -> int:
        """The first packet that begins at or after this time."""
        return bisect_left(self._starts, math.ceil(seconds * CLOCK - 1e-6), 0, len(self.frames))

    def sdp_lines(self) -> list[str]:
        # The SDP always says 48000/2; sprop-stereo tells what is really sent
        return [f"a=rtpmap:{PAYLOAD_TYPE} opus/{CLOCK}/2",
                f"a=fmtp:{PAYLOAD_TYPE} sprop-stereo={int(self.channels == 2)}"]

    def packets(self, frame: bytes, size: int) -> list[bytes]:
        return [frame]


def parse(data: bytes, channels: int) -> OpusAudio:
    """One live Opus packet, as an encoder produces it."""
    return OpusAudio(channels, [data] if data else [])


def _ogg_packets(data: bytes):
    """The packets inside an Ogg file, from its first stream."""
    start, serial, packet = 0, None, b""
    while start + 27 <= len(data):
        if data[start:start + 4] != b"OggS":
            raise ValueError("not an Ogg file")
        number = struct.unpack("<I", data[start + 14:start + 18])[0]
        table = data[start + 27:start + 27 + data[start + 26]]    # piece sizes
        offset = start + 27 + len(table)
        end = offset + sum(table)
        if end > len(data):
            return                     # a cut-off last page
        serial = number if serial is None else serial
        if number == serial:
            for size in table:
                packet += data[offset:offset + size]
                offset += size
                if size < 255:         # 255 means the packet carries on
                    yield packet
                    packet = b""
        start = end


def load(file: str) -> OpusAudio:
    error = ValueError(f"not an Ogg Opus file with 1 or 2 channels: {file}")
    try:
        packets = _ogg_packets(map_file(file))
        head = next(packets, b"")
        # byte 9 is the channel count, byte 18 the layout (0 = mono or stereo)
        if len(head) < 19 or head[:8] != b"OpusHead" or head[9] not in (1, 2) or head[18]:
            raise error
        next(packets, None)            # the comments packet
        # A packet may be spread over several Ogg pages, so join them on disk
        spool = Spool()
        for packet in packets:
            if packet:
                spool.add(packet)
        spool.close()
        audio = OpusAudio(head[9], spool.pieces)
    except ValueError:
        raise error from None
    if not audio.frames:
        raise error
    return audio
