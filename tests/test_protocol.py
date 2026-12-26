"""Requests, replies, Range and Transport headers, passwords and SDP."""
import hashlib

import pytest

from rtsp_server import auth
from rtsp_server.message import REASONS, Request, Response, RTSPError, parse_request
from rtsp_server.npt import parse_start
from rtsp_server.sdp import build_sdp
from rtsp_server.transport import parse_transport


def status_of(data: bytes) -> int:
    with pytest.raises(RTSPError) as error:
        parse_request(data)
    return error.value.status


# ---------------------------------------------------------------- requests
def test_request_line_and_headers():
    request = parse_request(b"DESCRIBE rtsp://h/x RTSP/1.0\r\nCSeq: 2\r\nX-Thing:  a: b \r\n\r\n")
    assert (request.method, request.uri, request.version) == ("DESCRIBE", "rtsp://h/x", "RTSP/1.0")
    assert request.headers == {"cseq": "2", "x-thing": "a: b"}


def test_header_names_ignore_case():
    assert parse_request(b"OPTIONS * RTSP/1.0\r\ncSeQ: 9\r\n\r\n").headers["cseq"] == "9"


@pytest.mark.parametrize("data", [
    b"\r\n\r\n",
    b"OPTIONS *\r\n\r\n",
    b"OPTIONS * RTSP/1.0 extra\r\n\r\n",
    b"OPTIONS * RTSP/1.0\r\nno colon here\r\n\r\n",
    b"\xff\xfe * RTSP/1.0\r\n\r\n",
])
def test_bad_requests_are_400(data):
    assert status_of(data) == 400


@pytest.mark.parametrize("version", ["RTSP/2.0", "HTTP/1.1", "rtsp/1.0"])
def test_other_versions_are_505(version):
    assert status_of(f"OPTIONS * {version}\r\n\r\n".encode()) == 505


@pytest.mark.parametrize("value", ["-1", "abc", "1.5", " ", "0x10", "\u0663"])
def test_bad_content_length_is_400(value):
    with pytest.raises(RTSPError) as error:
        Request("X", "*", headers={"content-length": value}).content_length
    assert error.value.status == 400


def test_content_length_defaults_to_zero():
    assert Request("X", "*").content_length == 0


def test_response_bytes():
    assert Response(200, {"CSeq": "1"}).to_bytes() == b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n\r\n"
    assert Response(200, body=b"abc").to_bytes() == b"RTSP/1.0 200 OK\r\nContent-Length: 3\r\n\r\nabc"


def test_every_status_has_a_line():
    for status, reason in REASONS.items():
        assert Response(status).to_bytes().startswith(f"RTSP/1.0 {status} {reason}\r\n".encode())


# ---------------------------------------------------------------- Range
@pytest.mark.parametrize("value, start", [
    ("npt=0-", 0), ("npt=0.000-", 0), ("npt=12.5-", 12.5), ("npt=12.5-20", 12.5),
    ("npt=0:00:10-", 10), ("npt=1:02:03.5-", 3723.5), (" npt=3- ;time=x", 3),
    ("npt=now-", None), ("npt=-30", None), ("npt=-1.-320-", 0), ("npt=-5-", 0),
])
def test_range_start(value, start):
    assert parse_start(value) == start


@pytest.mark.parametrize("value", [
    "", "npt", "npt=", "npt=5", "smpte=0:10:00-", "clock=19961108T142300Z-",
    "npt=abc-", "npt=1:2-", "npt=1e3-", "npt=" + "9" * 400 + "-",
])
def test_bad_ranges_are_rejected(value):
    with pytest.raises(ValueError):
        parse_start(value)


# ---------------------------------------------------------------- Transport
@pytest.mark.parametrize("header, expected", [
    ("RTP/AVP/TCP;unicast;interleaved=2-3", ("tcp", 2, 3)),
    ("RTP/AVP/TCP;unicast", ("tcp", 0, 1)),
    ("RTP/AVP/TCP;interleaved=4", ("tcp", 4, 5)),
    ("rtp/avp;unicast;client_port=5000-5001", ("udp", 5000, 5001)),
    ("RTP/AVP/UDP;unicast;client_port=5000", ("udp", 5000, 5001)),
    ("RTP/SAVP;client_port=1-2,RTP/AVP;client_port=6000-6001", ("udp", 6000, 6001)),
])
def test_transport(header, expected):
    assert parse_transport(header) == expected


@pytest.mark.parametrize("header", [
    "", "nonsense", "RTP/AVP;unicast", "RTP/AVP;client_port=0-1",
    "RTP/AVP;client_port=70000-70001", "RTP/AVP;client_port=a-b",
    "RTP/AVP;client_port=65535", "RTP/AVP/TCP;interleaved=256-257",
    "RTP/AVP;multicast",
])
def test_unusable_transports(header):
    assert parse_transport(header) is None


def test_multicast_transport_only_when_the_stream_allows_it():
    assert parse_transport("RTP/AVP;multicast", multicast=True) == ("multicast", 0, 0)
    assert parse_transport("RTP/AVP;multicast") is None


# ---------------------------------------------------------------- Digest
NONCE = "abc123"
URL = "rtsp://127.0.0.1:8554/test"


def digest(method="DESCRIBE", uri=URL, nonce=NONCE, user="admin", password="secret"):
    def md5(text):
        return hashlib.md5(text.encode()).hexdigest()
    secret = md5(f"{user}:rtsp-server:{password}")
    response = md5(f"{secret}:{nonce}:{md5(f'{method}:{uri}')}")
    return (f'Digest username="{user}", realm="rtsp-server", nonce="{nonce}", '
            f'uri="{uri}", response="{response}"')


def check(header, method="DESCRIBE", uri=URL):
    return auth.check(header, method, uri, NONCE, "admin", "secret")


def test_correct_password():
    assert check(digest())


def test_vlc_signs_the_stream_for_a_track():
    assert check(digest("SETUP", URL), "SETUP", URL + "/trackID=0")
    assert check(digest("SETUP", URL + "/"), "SETUP", URL + "/trackID=1")


@pytest.mark.parametrize("header", [
    "", "Basic YWRtaW46c2VjcmV0", "Digest", digest(password="wrong"), digest(user="other"),
    digest(nonce="stale"), digest(method="PLAY"), digest(uri=URL + "x"),
    digest()[:-8] + 'zzzz"', digest().replace("response=", "answer="),
])
def test_wrong_credentials(header):
    assert not check(header)


def test_non_ascii_response_does_not_crash():
    assert not check(digest().rsplit("response=", 1)[0] + 'response="\u00e9"')


def test_nonces_are_random():
    assert len({auth.new_nonce() for _ in range(100)}) == 100
    assert auth.challenge("n") == 'Digest realm="rtsp-server", nonce="n"'


# ---------------------------------------------------------------- SDP
def test_sdp_video_only_live():
    text = build_sdp("/cam", ["a=rtpmap:96 H264/90000"], "10.0.0.1").decode()
    assert text.startswith("v=0\r\n") and text.endswith("\r\n")
    assert "o=- 0 0 IN IP4 10.0.0.1\r\n" in text
    assert "m=video 0 RTP/AVP 96\r\n" in text and "a=control:trackID=0\r\n" in text
    assert "a=range" not in text and "m=audio" not in text


def test_sdp_file_with_audio():
    text = build_sdp("/f", ["x"], "1.2.3.4", 12.3456, ["a=rtpmap:8 PCMA/8000"], 8, 26).decode()
    assert "a=range:npt=0-12.346\r\n" in text
    assert "m=video 0 RTP/AVP 26\r\n" in text
    assert text.index("m=video") < text.index("m=audio 0 RTP/AVP 8\r\n")
    assert text.rstrip().endswith("a=control:trackID=1")
