"""AAC audio: reading .aac (ADTS) files, RTP packets (RFC 3640) and SDP lines."""
import math
import struct
from dataclasses import dataclass
from pathlib import Path

PAYLOAD_TYPE = 97
SAMPLES_PER_FRAME = 1024
SAMPLE_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000,
                22050, 16000, 12000, 11025, 8000, 7350)


@dataclass
class AACAudio:
    sample_rate: int                   # also the RTP clock of this track
    channels: int
    config: bytes                      # 2 bytes the decoder needs
    frames: list[bytes]                # without their ADTS headers

    payload_type = PAYLOAD_TYPE
    marks_frames = True                # the marker bit ends each frame

    @property
    def duration(self) -> float:
        return len(self.frames) * self.frame_duration

    def packets(self, frame: bytes, size: int) -> list[bytes]:
        return packets(frame, size)

    @property
    def frame_duration(self) -> float:
        return SAMPLES_PER_FRAME / self.sample_rate

    def start(self, index: int) -> float:
        """When a frame begins, in seconds from the first."""
        return index * self.frame_duration

    def index_at(self, seconds: float) -> int:
        """The first frame that begins at or after this time."""
        return math.ceil(seconds / self.frame_duration - 1e-9)

    def sdp_lines(self) -> list[str]:
        return [
            f"a=rtpmap:{PAYLOAD_TYPE} MPEG4-GENERIC/{self.sample_rate}/{self.channels}",
            f"a=fmtp:{PAYLOAD_TYPE} streamtype=5;profile-level-id=1;mode=AAC-hbr;"
            f"config={self.config.hex()};sizelength=13;indexlength=3;indexdeltalength=3",
        ]


def load(file: str) -> AACAudio:
    """Read an ADTS file. A cut-off last frame is ignored."""
    try:
        return parse(Path(file).read_bytes())[0]
    except ValueError:
        raise ValueError(f"not an AAC file in ADTS form: {file}") from None


def parse(data: bytes) -> tuple[AACAudio, int]:
    """Read ADTS frames, each with a small header of its own.

    Returns the audio and how many bytes made up whole frames.
    """
    error = ValueError("not AAC audio in ADTS form")
    frames, settings, start = [], None, 0
    while start + 7 <= len(data):
        head = data[start:start + 7]
        if head[0] != 0xFF or head[1] & 0xF6 != 0xF0:        # sync word
            raise error
        header_size = 7 if head[1] & 1 else 9                # 9 with a checksum
        object_type = (head[2] >> 6) + 1
        rate_index = (head[2] >> 2) & 0x0F
        channels = ((head[2] & 1) << 2) | (head[3] >> 6)
        size = ((head[3] & 3) << 11) | (head[4] << 3) | (head[5] >> 5)
        if size <= header_size or rate_index >= len(SAMPLE_RATES) or not channels or head[6] & 3:
            raise error
        if start + size > len(data):
            break                                            # cut-off last frame
        settings = settings or (object_type, rate_index, channels)
        frames.append(data[start + header_size:start + size])
        start += size
    if not frames:
        raise error
    object_type, rate_index, channels = settings
    config = struct.pack("!H", (object_type << 11) | (rate_index << 7) | (channels << 3))
    return AACAudio(SAMPLE_RATES[rate_index], channels, config, frames), start


def packets(frame: bytes, size: int) -> list[bytes]:
    """RTP payloads for one frame. A frame too big for one packet is split."""
    # 16 = bits of header that follow; then 13 bits of frame size and 3 of index
    header = struct.pack("!HH", 16, len(frame) << 3)
    step = size - len(header)
    return [header + frame[i:i + step] for i in range(0, len(frame), step)]
