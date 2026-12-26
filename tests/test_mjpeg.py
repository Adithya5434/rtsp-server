"""MJPEG: reading picture sizes and packing JPEGs."""
import pytest

import samples
from rtsp_server.codecs import mjpeg
from rtsp_server.rtp import MAX_PAYLOAD

pytest.importorskip("av")


def test_picture_size_of_a_real_jpeg():
    for width, height in ((160, 128), (640, 368), (64, 48)):
        jpeg = samples.jpeg_pictures(1, width, height)[0]
        assert mjpeg.picture_size(jpeg) == (width, height)


@pytest.mark.parametrize("data", [b"", b"\xff\xd8", b"\xff\xd8\xff\xd9" + bytes(20), b"plain text here"])
def test_picture_size_of_rubbish(data):
    assert mjpeg.picture_size(data) is None


def test_payload_headers_follow_the_standard():
    """RFC 2435: a 3 byte offset must run through the pieces; size is in eighths."""
    pack = mjpeg.Packetizer()
    for width, height in ((160, 128), (640, 368), (160, 128)):     # sizes may change
        payloads = pack(samples.jpeg_pictures(1, width, height)[0])
        offset = 0
        for number, payload in enumerate(payloads):
            assert len(payload) <= MAX_PAYLOAD
            assert int.from_bytes(payload[1:4], "big") == offset
            assert (payload[6] * 8, payload[7] * 8) == (width, height)
            tables = 0
            if payload[5] >= 128 and offset == 0:                  # quantisation tables
                tables = 4 + int.from_bytes(payload[10:12], "big")
            restart = 4 if 64 <= payload[4] <= 127 else 0
            offset += len(payload) - 8 - tables - restart


@pytest.mark.parametrize("data", [b"", b"not a jpeg", b"\xff\xd8\xff\xd9"])
def test_rejects_what_is_not_a_jpeg(data):
    with pytest.raises(ValueError, match="JPEG"):
        mjpeg.Packetizer()(data)


def test_rejects_pictures_too_large_for_rtp():
    with pytest.raises(ValueError):
        mjpeg.Packetizer()(samples.jpeg_pictures(1, 2048, 16)[0])


def test_rejects_custom_huffman_tables():
    with pytest.raises(ValueError):
        mjpeg.Packetizer()(samples.jpeg_pictures(1, huffman="optimal")[0])


def test_restart_markers_are_carried_or_refused():
    jpeg = samples.jpeg_pictures(1, threads=4)[0]
    assert b"\xff\xdd" in jpeg, "no restart markers, so nothing was tested"
    try:
        payloads = mjpeg.Packetizer()(jpeg)
    except ValueError:
        return                         # refusing is fine
    # RFC 2435: types 64 to 127 say restart markers are in use
    assert 64 <= payloads[0][4] <= 127


def test_read_file(write):
    pictures = samples.jpeg_pictures(6)
    assert list(mjpeg.read_file(write("v.mjpeg", b"".join(pictures)))) == pictures
