NAL_SPS = 7
NAL_PPS = 8


def nal_type(nal: bytes) -> int:
    return nal[0] & 0x1F


def split_nals(data: bytes) -> list[bytes]:
    parts = (part.rstrip(b"\x00") for part in data.split(b"\x00\x00\x01"))
    return [part for part in parts if part]


def find_parameter_sets(nals: list[bytes]) -> tuple[bytes, bytes]:
    sps = next((n for n in nals if nal_type(n) == NAL_SPS), None)
    pps = next((n for n in nals if nal_type(n) == NAL_PPS), None)
    if sps is None or pps is None:
        raise ValueError("no SPS/PPS found: is this a raw H.264 file?")
    return sps, pps

def split_frames(nals: list[bytes]) -> list[list[bytes]]:
    frames, current, has_picture = [], [], False
    for nal in nals:
        kind = nal_type(nal)
        is_picture = kind in (1, 5)
        if has_picture and (kind in (6, 7, 8, 9) or (is_picture and nal[1] & 0x80)):
            frames.append(current)
            current, has_picture = [], False
        current.append(nal)
        has_picture = has_picture or is_picture
    if has_picture:
        frames.append(current)
    return frames