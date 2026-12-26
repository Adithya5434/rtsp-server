"""H.264 and H.265: finding NAL units and frames, fragmenting and describing."""
import base64

import pytest

import depacketize
import samples
from rtsp_client import parse_rtp
from rtsp_server.codecs import h264, h265
from rtsp_server.rtp import RTPSender


def test_split_nals_with_both_start_code_lengths():
    data = b"\x00\x00\x00\x01\x67abc\x00\x00\x01\x68de\x00\x00\x00\x01\x65f\x00\x00"
    assert h264.split_nals(data) == [b"\x67abc", b"\x68de", b"\x65f"]


@pytest.mark.parametrize("data", [b"", b"\x00\x00\x01", b"\x00\x00\x00\x00", b"\x00\x00\x01\x00\x00\x01"])
def test_split_nals_of_nothing(data):
    assert h264.split_nals(data) == []


@pytest.mark.parametrize("codec, make", [(h264, samples.h264_frames), (h265, samples.h265_frames)])
def test_split_frames_gives_back_the_frames(codec, make):
    frames = make(25, gop=7)
    nals = h264.split_nals(samples.annexb([n for f in frames for n in f]))
    assert codec.split_frames(nals) == frames
    keys = [any(codec.is_keyframe(n) for n in f) for f in frames]
    assert keys == [i % 7 == 0 for i in range(25)]


def test_split_frames_keeps_several_slices_together():
    first, second = b"\x41\x9a\x01", b"\x41\x1a\x02"     # second slice: top bit clear
    assert h264.split_frames([first, second, first]) == [[first, second], [first]]


def test_split_frames_drops_a_tail_without_a_picture():
    assert h264.split_frames([b"\x41\x9a\x01", samples.H264_SPS]) == [[b"\x41\x9a\x01"]]


@pytest.mark.parametrize("codec, header, depay", [
    (h264, b"\x65", depacketize.h264_nals), (h264, b"\x41", depacketize.h264_nals),
    (h265, b"\x26\x01", depacketize.h265_nals), (h265, b"\x02\x01", depacketize.h265_nals),
])
@pytest.mark.parametrize("length", [1, 99, 100, 101, 102, 197, 198, 199, 1000, 5001])
def test_fragments_rebuild_the_nal(codec, header, depay, length):
    nal = header + samples.filler(length)
    pieces = codec.fragment(nal, 100)
    assert all(len(piece) <= 100 for piece in pieces)
    assert (len(pieces) == 1) == (len(nal) <= 100)
    sender = RTPSender()
    packets = [parse_rtp(sender.packet(p, 0, False), 0) for p in pieces]
    assert depay(packets) == [nal]


def test_nal_types():
    assert [h264.nal_type(n) for n in (samples.H264_SPS, samples.H264_PPS)] == [7, 8]
    assert [h265.nal_type(n) for n in (samples.H265_VPS, samples.H265_SPS, samples.H265_PPS)] == [32, 33, 34]
    assert [h265.is_keyframe(bytes([kind << 1, 1])) for kind in (15, 16, 19, 21, 22)] == [False, True, True, True, False]


def test_h264_sdp():
    rtpmap, fmtp = h264.sdp_lines([samples.H264_SPS, samples.H264_PPS])
    assert rtpmap == "a=rtpmap:96 H264/90000"
    assert "packetization-mode=1" in fmtp
    assert f"profile-level-id={samples.H264_SPS[1:4].hex()}" in fmtp
    sets = fmtp.split("sprop-parameter-sets=")[1].split(",")
    assert [base64.b64decode(s) for s in sets] == [samples.H264_SPS, samples.H264_PPS]


def test_h265_sdp():
    rtpmap, fmtp = h265.sdp_lines([samples.H265_VPS, samples.H265_SPS, samples.H265_PPS])
    assert rtpmap == "a=rtpmap:96 H265/90000"
    values = dict(part.split("=", 1) for part in fmtp.split(" ", 1)[1].split(";"))
    assert [base64.b64decode(values[k]) for k in ("sprop-vps", "sprop-sps", "sprop-pps")] == \
        [samples.H265_VPS, samples.H265_SPS, samples.H265_PPS]


def test_split_frames_accepts_a_picture_cut_off_after_one_byte():
    assert h264.split_frames([b"\x45", b"\x45"]) == [[b"\x45", b"\x45"]]
