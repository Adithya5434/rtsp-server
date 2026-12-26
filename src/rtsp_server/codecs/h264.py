"""H.264: reading NAL units, RTP packets (RFC 6184) and SDP lines.

h265.py offers the same names, so the rest of the server works with either.
"""
import base64

NAME = "H.264"
PAYLOAD_TYPE = 96
NAL_IDR = 5
NAL_SPS = 7
NAL_PPS = 8
MARKS_FRAMES = True
PARAMETER_SETS = (NAL_SPS, NAL_PPS)   # settings a decoder needs before any picture


def nal_type(nal: bytes) -> int:
    return nal[0] & 0x1F


def split_nals(data: bytes) -> list[bytes]:
    parts = (part.rstrip(b"\x00") for part in data.split(b"\x00\x00\x01"))
    return [part for part in parts if part]


def nal_spans(data):
    """(start, size) of each NAL unit: split_nals() without copying them."""
    end = len(data)
    mark = data.find(b"\x00\x00\x01")
    start = 0
    while True:
        stop = end if mark < 0 else mark
        while stop > start and data[stop - 1] == 0:
            stop -= 1
        if stop > start:
            yield start, stop - start
        if mark < 0:
            return
        start = mark + 3
        mark = data.find(b"\x00\x00\x01", start)


def is_keyframe(nal: bytes) -> bool:
    return nal_type(nal) == NAL_IDR


def fragment(nal: bytes, size: int) -> list[bytes]:
    """Split a NAL unit that is too big for one packet (FU-A)."""
    if len(nal) <= size:
        return [nal]
    indicator = (nal[0] & 0xE0) | 28
    kind = nal[0] & 0x1F
    data = nal[1:]
    step = size - 2
    chunks = [data[i:i + step] for i in range(0, len(data), step)]
    pieces = []
    for i, chunk in enumerate(chunks):
        header = kind
        if i == 0:
            header |= 0x80
        if i == len(chunks) - 1:
            header |= 0x40
        pieces.append(bytes([indicator, header]) + chunk)
    return pieces


def sdp_lines(sets: list[bytes]) -> list[str]:
    """Describe the video. sets is [SPS, PPS]."""
    profile = sets[0][1:4].hex()
    encoded = ",".join(base64.b64encode(n).decode("ascii") for n in sets)
    return [
        "a=rtpmap:96 H264/90000",     # 96 = H.264, 90000 Hz clock
        f"a=fmtp:96 packetization-mode=1;profile-level-id={profile};"
        f"sprop-parameter-sets={encoded}",
    ]

def split_frames(nals, head=lambda nal: nal) -> list[list]:
    """Group NAL units into frames. head(item) gives an item's first bytes."""
    frames, current, has_picture = [], [], False
    for item in nals:
        nal = head(item)
        kind = nal_type(nal)
        is_picture = kind in (1, 5)
        if has_picture and (kind in (6, 7, 8, 9) or (is_picture and len(nal) > 1 and nal[1] & 0x80)):
            frames.append(current)
            current, has_picture = [], False
        current.append(item)
        has_picture = has_picture or is_picture
    if has_picture:
        frames.append(current)
    return frames