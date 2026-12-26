"""H.265: reading NAL units, RTP packets (RFC 7798) and SDP lines.

It offers the same names as h264.py. A NAL header here is 2 bytes, not 1.
"""
import base64

from .h264 import split_nals          # start codes are the same as in H.264

NAME = "H.265"
PAYLOAD_TYPE = 96
NAL_VPS = 32
NAL_SPS = 33
NAL_PPS = 34
MARKS_FRAMES = True
PARAMETER_SETS = (NAL_VPS, NAL_SPS, NAL_PPS)
FRAGMENT = 49                          # NAL type of one piece of a split NAL


def nal_type(nal: bytes) -> int:
    return (nal[0] >> 1) & 0x3F


def is_keyframe(nal: bytes) -> bool:
    return 16 <= nal_type(nal) <= 21   # BLA, IDR and CRA pictures


def split_frames(nals, head=lambda nal: nal) -> list[list]:
    """Group NAL units into frames. head(item) gives an item's first bytes."""
    frames, current, has_picture = [], [], False
    for item in nals:
        nal = head(item)
        kind = nal_type(nal)
        is_picture = kind < 32
        # The bit after the header marks the first slice of a picture
        first_slice = is_picture and len(nal) > 2 and nal[2] & 0x80
        starts_frame = 32 <= kind <= 35 or kind == 39 or 41 <= kind <= 44 or 48 <= kind <= 55
        if has_picture and (starts_frame or first_slice):
            frames.append(current)
            current, has_picture = [], False
        current.append(item)
        has_picture = has_picture or is_picture
    if has_picture:
        frames.append(current)
    return frames


def fragment(nal: bytes, size: int) -> list[bytes]:
    """Split a NAL unit that is too big for one packet (FU)."""
    if len(nal) <= size:
        return [nal]
    # A new 2-byte header of type 49, keeping the layer and temporal ID bits
    header = bytes([(nal[0] & 0x81) | (FRAGMENT << 1), nal[1]])
    kind = nal_type(nal)
    data = nal[2:]
    step = size - 3
    chunks = [data[i:i + step] for i in range(0, len(data), step)]
    pieces = []
    for i, chunk in enumerate(chunks):
        flags = kind
        if i == 0:
            flags |= 0x80              # first piece
        if i == len(chunks) - 1:
            flags |= 0x40              # last piece
        pieces.append(header + bytes([flags]) + chunk)
    return pieces


def sdp_lines(sets: list[bytes]) -> list[str]:
    """Describe the video. sets is [VPS, SPS, PPS]."""
    vps, sps, pps = (base64.b64encode(n).decode("ascii") for n in sets)
    return [
        "a=rtpmap:96 H265/90000",
        f"a=fmtp:96 sprop-vps={vps};sprop-sps={sps};sprop-pps={pps}",
    ]
