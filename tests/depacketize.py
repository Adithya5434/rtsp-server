"""Turns RTP payloads back into what was sent, checking the framing strictly."""
import struct


def frames_by_marker(packets):
    """Group packets into frames: the marker bit ends each one."""
    group = []
    for packet in packets:
        if group:
            assert packet.timestamp == group[0].timestamp, "timestamp changed inside a frame"
        group.append(packet)
        if packet.marker:
            yield group
            group = []


def h264_nals(packets) -> list[bytes]:
    nals, building = [], None
    for packet in packets:
        payload = packet.payload
        if payload[0] & 0x1F != 28:
            assert building is None, "a single NAL arrived inside a fragmented one"
            nals.append(payload)
            continue
        indicator, header = payload[0], payload[1]
        assert not (header & 0x80 and header & 0x40), "one fragment cannot be first and last"
        if header & 0x80:
            assert building is None
            building = bytearray([indicator & 0xE0 | header & 0x1F])
        assert building is not None, "fragment without a start"
        building += payload[2:]
        if header & 0x40:
            nals.append(bytes(building))
            building = None
    assert building is None, "fragmented NAL never ended"
    return nals


def h265_nals(packets) -> list[bytes]:
    nals, building = [], None
    for packet in packets:
        payload = packet.payload
        if (payload[0] >> 1) & 0x3F != 49:
            assert building is None
            nals.append(payload)
            continue
        header = payload[2]
        assert not (header & 0x80 and header & 0x40)
        if header & 0x80:
            assert building is None
            building = bytearray([payload[0] & 0x81 | (header & 0x3F) << 1, payload[1]])
        assert building is not None, "fragment without a start"
        building += payload[3:]
        if header & 0x40:
            nals.append(bytes(building))
            building = None
    assert building is None
    return nals


def aac(packets) -> list[bytes]:
    frames, building, size = [], b"", None
    for packet in packets:
        bits, info = struct.unpack_from("!HH", packet.payload)
        assert bits == 16 and info & 7 == 0
        if size is None:
            size = info >> 3
        assert info >> 3 == size, "pieces of one frame disagree about its size"
        building += packet.payload[4:]
        assert packet.marker == (len(building) == size), "marker must be on the last piece only"
        if packet.marker:
            frames.append(building)
            building, size = b"", None
    return frames


def mp3(packets) -> list[bytes]:
    frames = []
    for packet in packets:
        zero, offset = struct.unpack_from("!HH", packet.payload)
        assert zero == 0
        if offset == 0:
            frames.append(packet.payload[4:])
        else:
            assert offset == len(frames[-1]), "piece does not continue the frame"
            frames[-1] += packet.payload[4:]
    return frames
