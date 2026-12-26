"""The RTSP conversation: every method, state and error, over a real socket."""
import re
import socket
import time

import pytest

import samples
from conftest import add_file, free_port, wait_for
from rtsp_client import Client
from rtsp_server import RTSPServer

FRAMES = samples.h264_frames(100, gop=10)
VIDEO = samples.annexb([n for f in FRAMES for n in f])
AUDIO = b"".join(map(samples.adts, samples.aac_frames(188)))     # about 4 seconds


@pytest.fixture
def server(make_server, write):
    server = make_server()
    add_file(server, "/v", write("v.h264", VIDEO))
    add_file(server, "/av", write("av.h264", VIDEO), audio=write("a.aac", AUDIO))
    add_file(server, "/once", write("once.h264", VIDEO), loop=False)
    server.add_stream("/live", codec="h264")
    return server


# ---------------------------------------------------------------- OPTIONS, DESCRIBE
def test_options(server, connect):
    reply = connect(server, "/v").request("OPTIONS")
    assert reply.status == 200
    assert set(reply.headers["Public"].split(", ")) == {
        "OPTIONS", "DESCRIBE", "SETUP", "PLAY", "PAUSE", "TEARDOWN", "GET_PARAMETER"}


def test_describe(server, connect):
    client = connect(server, "/av")
    reply = client.request("DESCRIBE")
    assert reply.headers["Content-Base"] == client.url + "/"
    sdp = reply.body.decode()
    assert "m=video 0 RTP/AVP 96" in sdp and "m=audio 0 RTP/AVP 97" in sdp
    assert "a=range:npt=0-4.000" in sdp and "o=- 0 0 IN IP4 127.0.0.1" in sdp


def test_describe_with_trailing_slash(server, connect):
    assert connect(server, "/v/").request("DESCRIBE").status == 200


def test_describe_unknown_path(server, connect):
    assert connect(server, "/nothing").request("DESCRIBE").status == 404


def test_live_stream_is_503_until_settings_arrive(server, connect):
    client = connect(server, "/live")
    assert client.request("DESCRIBE").status == 503
    assert client.setup(0).status == 503
    server.streams["/live"].send_frame(samples.annexb(FRAMES[0]))
    wait_for(lambda: server.streams["/live"].ready)
    assert "a=range" not in client.describe()


@pytest.mark.parametrize("method", ["ANNOUNCE", "RECORD", "SET_PARAMETER", "REDIRECT", "PLAY_NOTIFY", "describe"])
def test_unsupported_methods_are_501(server, connect, method):
    assert connect(server, "/v").request(method).status == 501


# ---------------------------------------------------------------- SETUP
def test_setup_tcp(server, connect):
    reply = connect(server, "/v").setup(0, "tcp")
    assert reply.status == 200
    assert reply.headers["Transport"] == "RTP/AVP/TCP;unicast;interleaved=0-1"
    assert re.fullmatch(r"[0-9a-f]{16};timeout=60", reply.headers["Session"])


def test_setup_udp(server, connect):
    client = connect(server, "/v")
    transport = client.setup(0, "udp").headers["Transport"]
    first, second = map(int, re.search(r"server_port=(\d+)-(\d+)", transport).groups())
    assert first % 2 == 0 and second == first + 1
    ports = [s.getsockname()[1] for s in client.tracks[0]]
    assert f"client_port={ports[0]}-{ports[1]}" in transport


def test_setup_two_tracks_share_a_session(server, connect):
    client = connect(server, "/av")
    first = client.setup(0).headers["Session"]
    assert client.setup(1).headers["Session"] == first
    assert len(server.sessions) == 1


@pytest.mark.parametrize("path", ["/v/trackID=1", "/v/trackID=2", "/v", "/v/track0", "/nothing/trackID=0"])
def test_setup_of_something_that_is_not_there(server, connect, path):
    client = connect(server, "/v")
    url = f"rtsp://127.0.0.1:{server.port}{path}"
    assert client.request("SETUP", url, {"Transport": "RTP/AVP/TCP"}).status == 404
    assert not server.sessions


@pytest.mark.parametrize("transport", [None, "RTP/AVP", "RTP/AVP;multicast", "RAW/RAW/UDP"])
def test_setup_unsupported_transport(server, connect, transport):
    client = connect(server, "/v")
    headers = {"Transport": transport} if transport else None
    assert client.request("SETUP", client.url + "/trackID=0", headers).status == 461
    assert not server.sessions


def test_setup_with_a_bad_session(server, connect):
    client = connect(server, "/av")
    client.session = "deadbeef"
    assert client.setup(0).status == 454


def test_session_belongs_to_its_connection_and_stream(server, connect):
    owner = connect(server, "/av")
    owner.setup(0)
    thief = connect(server, "/av")
    thief.session = owner.session
    assert thief.setup(1).status == 454
    owner.url = owner.url.replace("/av", "/v")
    assert owner.setup(0).status == 454


def test_setting_up_a_track_twice_or_late(server, connect):
    client = connect(server, "/av")
    client.setup(0)
    assert client.setup(0).status == 455
    client.play()
    assert client.setup(1).status == 455


# ---------------------------------------------------------------- session states
@pytest.mark.parametrize("method", ["PLAY", "PAUSE", "TEARDOWN"])
@pytest.mark.parametrize("session", [None, "0000000000000000"])
def test_methods_need_a_real_session(server, connect, method, session):
    client = connect(server, "/v")
    client.session = session
    assert client.request(method).status == 454


def test_pause_before_play(server, connect):
    client = connect(server, "/v")
    client.open()
    assert client.request("PAUSE").status == 455


def test_teardown_ends_the_session(server, connect):
    client = connect(server, "/v")
    client.open()
    client.play()
    assert client.request("TEARDOWN").status == 200
    assert not server.sessions
    wait_for(lambda: server.streams["/v"].viewers == 0)
    assert client.request("PLAY").status == 454


def test_session_header_may_carry_the_timeout(server, connect):
    client = connect(server, "/v")
    client.open()
    client.session += ";timeout=60"
    client.play()


def test_get_parameter(server, connect):
    client = connect(server, "/v")
    assert client.request("GET_PARAMETER").status == 200
    assert client.request("GET_PARAMETER", body=b"position").status == 451
    client.open()
    reply = client.request("GET_PARAMETER")
    assert reply.status == 200 and reply.headers["Session"] == client.session
    client.session = "nope"
    assert client.request("GET_PARAMETER").status == 454


def test_disconnecting_ends_the_session(server, connect):
    client = connect(server, "/v")
    client.open("udp")
    client.play()
    wait_for(lambda: server.streams["/v"].viewers == 1)
    client.close()
    wait_for(lambda: not server.sessions and server.streams["/v"].viewers == 0, what="cleanup")


def test_silent_viewer_times_out(make_server, write, connect):
    server = make_server(session_timeout=1)
    add_file(server, "/v", write("v.h264", VIDEO))
    client = connect(server, "/v")
    client.open("udp")
    wait_for(lambda: not server.sessions, timeout=4, what="session to time out")


@pytest.mark.parametrize("keepalive", ["GET_PARAMETER", "OPTIONS"])
def test_keepalive_stops_the_timeout(make_server, write, connect, keepalive):
    server = make_server(session_timeout=1)
    add_file(server, "/v", write("v.h264", VIDEO))
    client = connect(server, "/v")
    client.open("udp")
    for _ in range(8):
        time.sleep(0.3)
        assert client.request(keepalive).status == 200
    assert client.session in server.sessions


def test_rtcp_from_the_viewer_is_a_sign_of_life(make_server, write, connect):
    server = make_server(session_timeout=1)
    add_file(server, "/v", write("v.h264", VIDEO))
    client = connect(server, "/v")
    client.open("tcp")
    for _ in range(8):
        time.sleep(0.3)
        client.send_raw(b"$\x01\x00\x04abcd")
    assert client.session in server.sessions
    assert client.request("GET_PARAMETER").status == 200      # the frames were skipped


# ---------------------------------------------------------------- Range and RTP-Info
def test_play_reply(server, connect):
    client = connect(server, "/av")
    client.open(tracks=2)
    reply = client.play()
    assert reply.headers["Range"] == "npt=0.000-"
    entries = reply.headers["RTP-Info"].split(",")
    assert [e.split(";")[0] for e in entries] == [f"url={client.url}/trackID={n}" for n in (0, 1)]
    client.pump(1, until=lambda: client.of(0) and client.of(1))
    for number, entry in enumerate(entries):
        values = dict(part.split("=", 1) for part in entry.split(";")[1:])
        first = client.of(number)[0]
        assert (first.sequence, first.timestamp) == (int(values["seq"]), int(values["rtptime"]))


@pytest.mark.parametrize("value", ["npt=abc-", "smpte=1-", "npt=5"])
def test_bad_range_is_457(server, connect, value):
    client = connect(server, "/v")
    client.open()
    assert client.request("PLAY", headers={"Range": value}).status == 457


def test_range_past_the_end(server, connect):
    once = connect(server, "/once")
    once.open()
    assert once.request("PLAY", headers={"Range": "npt=4-"}).status == 457
    looping = connect(server, "/v")
    looping.open()
    assert looping.play("npt=9-").headers["Range"] == "npt=8.800-"   # loop 2, keyframe at 0.8


def test_live_stream_ignores_range(server, connect):
    server.streams["/live"].send_frame(samples.annexb(FRAMES[0]))
    wait_for(lambda: server.streams["/live"].ready)
    client = connect(server, "/live")
    client.open()
    assert client.request("PLAY", headers={"Range": "nonsense"}).status == 200


# ---------------------------------------------------------------- broken and hostile input
@pytest.mark.parametrize("data, status", [
    (b"garbage\r\n\r\n", 400),
    (b"OPTIONS * RTSP/9.9\r\n\r\n", 505),
    (b"OPTIONS * RTSP/1.0\r\nContent-Length: x\r\n\r\n", 400),
    (b"OPTIONS * RTSP/1.0\r\nContent-Length: 1000000\r\n\r\n", 400),
    (b"\xff\xff\r\n\r\n", 400),
])
def test_broken_requests_get_an_error_and_are_dropped(server, connect, data, status):
    client = connect(server, "/v")
    client.send_raw(data)
    assert client.read_reply().status == status
    assert client.closed_by_server()


def test_endless_header_is_dropped(server, connect):
    client = connect(server, "/v")
    client.send_raw(b"OPTIONS * RTSP/1.0\r\nX: " + b"a" * 200_000)
    assert client.closed_by_server()


ODD_URLS = ["*", "/", "rtsp://h/" + "a" * 3000, "rtsp://h/%00", "rtsp://h/../../etc/passwd"]


@pytest.mark.parametrize("method", ["DESCRIBE", "SETUP", "OPTIONS", "PLAY"])
@pytest.mark.parametrize("url", ODD_URLS)
def test_odd_urls_get_an_answer(server, connect, method, url):
    client = connect(server, "/v")
    reply = client.request(method, url)
    assert 200 <= reply.status < 500


@pytest.mark.parametrize("method", ["DESCRIBE", "SETUP"])
@pytest.mark.parametrize("url", ["rtsp://[", "rtsp://[oops]/v"])
def test_malformed_urls_get_400(server, connect, method, url):
    assert connect(server, "/v").request(method, url).status == 400


def test_requests_split_and_joined(server, connect):
    client = connect(server, "/v")
    for byte in b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n":
        client.send_raw(bytes([byte]))
    assert client.read_reply().status == 200
    client.send_raw(b"OPTIONS * RTSP/1.0\r\nCSeq: 2\r\n\r\nOPTIONS * RTSP/1.0\r\nCSeq: 3\r\n\r\n")
    assert [client.read_reply().headers["CSeq"] for _ in range(2)] == ["2", "3"]


def test_body_is_consumed(server, connect):
    client = connect(server, "/v")
    assert client.request("OPTIONS", body=b"x" * 100).status == 200
    assert client.request("OPTIONS").status == 200


def test_server_survives_clients_that_vanish(server, connect):
    for data in (b"", b"DESC", b"$\x00\xff\xff123", b"OPTIONS * RTSP/1.0\r\nContent-Length: 50\r\n\r\nhalf"):
        with socket.create_connection(("127.0.0.1", server.port)) as sock:
            sock.sendall(data)
    assert connect(server, "/v").request("OPTIONS").status == 200


# ---------------------------------------------------------------- password
@pytest.fixture
def locked(make_server, write):
    server = make_server(username="admin", password="test-only")
    add_file(server, "/v", write("v.h264", VIDEO))
    return server


def test_password_is_required_for_everything_but_options(locked, connect):
    client = connect(locked, "/v")
    assert client.request("OPTIONS").status == 200
    for method in ("DESCRIBE", "SETUP", "PLAY", "PAUSE", "TEARDOWN", "GET_PARAMETER", "ANNOUNCE"):
        reply = client.request(method)
        assert reply.status == 401, method
        assert reply.headers["WWW-Authenticate"].startswith('Digest realm="rtsp-server", nonce="')


def test_right_password(locked, connect):
    client = connect(locked, "/v", username="admin", password="test-only")
    client.open()
    client.play()
    assert client.pump(2, until=lambda: client.packets)


@pytest.mark.parametrize("username, password", [("admin", "wrong"), ("root", "test-only")])
def test_wrong_password(locked, connect, username, password):
    client = connect(locked, "/v", username=username, password=password)
    assert client.request("DESCRIBE").status == 401


def test_nonce_of_another_connection_is_refused(locked, connect):
    first = connect(locked, "/v", username="admin", password="test-only")
    first.describe()
    second = connect(locked, "/v", username="admin", password="test-only")
    second.nonce = first.nonce
    assert second.request("DESCRIBE").status == 401


# ---------------------------------------------------------------- the server object
def test_username_and_password_go_together():
    for options in ({"username": "a"}, {"password": "b"}):
        with pytest.raises(ValueError):
            RTSPServer(**options)


def test_start_reports_a_busy_port(make_server):
    server = make_server()
    with pytest.raises(OSError):
        make_server(port=server.port)


def test_stop_closes_everything(make_server, write, connect):
    server = make_server()
    add_file(server, "/v", write("v.h264", VIDEO))
    client = connect(server, "/v")
    client.open("tcp")
    client.play()
    server.stop()
    assert client.closed_by_server()
    assert not server.sessions
    server.stop()                      # twice is fine
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", server.port), timeout=0.5)


def test_stop_leaves_no_socket_open(write):
    path = write("big.h264", samples.annexb([n for f in samples.h264_frames(100, size=3000) for n in f]))
    left = 0
    for _ in range(10):                # it depends on timing, so try several times
        server = RTSPServer(port=free_port())
        add_file(server, "/v", path, fps=200)
        server.start()
        clients = [Client(server.port, "/v") for _ in range(8)]
        for client in clients:
            client.open("udp")
            client.play()
        sockets = [transport.get_extra_info("socket")
                   for session in list(server.sessions.values()) for transport in session.tracks[0].udp]
        time.sleep(0.05)
        server.stop()
        left += sum(sock.fileno() != -1 for sock in sockets)
        for client in clients:
            client.close()
    assert left == 0, f"{left} sockets were left open"


def test_stop_before_start():
    RTSPServer(port=free_port()).stop()


def test_restart(make_server, connect):
    server = make_server()
    server.stop()
    server.start()
    assert connect(server, "/x").request("OPTIONS").status == 200


def test_is_running(make_server):
    server = make_server(start=False)
    assert server.is_running is False
    server.start()
    assert server.is_running is True
    server.stop()
    assert server.is_running is False
    server.start()
    assert server.is_running is True


def test_is_not_running_after_a_failed_start(make_server):
    busy = make_server()
    server = make_server(start=False, port=busy.port)
    with pytest.raises(OSError):
        server.start()
    assert server.is_running is False


@pytest.mark.parametrize("with_file", [True, False])
def test_hevc_is_another_name_for_h265(make_server, write, connect, with_file):
    frames = samples.h265_frames(10)
    data = samples.annexb([n for f in frames for n in f])
    server = make_server()
    if with_file:
        stream = add_file(server, "/x", write("video.bin", data), codec="hevc")
    else:
        stream = server.add_stream("/x", codec="hevc")
        stream.send_frame(samples.annexb(frames[0]))
        wait_for(lambda: stream.ready)
    assert stream.codec == "h265"
    assert "a=rtpmap:96 H265/90000" in connect(server, "/x").describe()


def test_paths_are_normalised_and_unique(make_server, write):
    server = make_server(start=False)
    path = write("v.h264", VIDEO)
    assert add_file(server, "cam/1/", path).path == "/cam/1"
    with pytest.raises(ValueError, match="already exists"):
        add_file(server, "/cam/1", path)
    server.remove_stream("cam/1")
    server.remove_stream("cam/1")      # removing nothing is fine
    assert not server.streams


@pytest.mark.parametrize("how", ["server", "stream"])
def test_removing_a_stream_disconnects_its_viewers(server, connect, how):
    client = connect(server, "/v")
    client.open()
    client.play()
    other = connect(server, "/av")
    other.open()
    if how == "server":
        server.remove_stream("/v")
    else:
        server.streams["/v"].remove()
    assert client.closed_by_server()
    assert other.request("OPTIONS").status == 200
    assert connect(server, "/v").request("DESCRIBE").status == 404


@pytest.mark.parametrize("options, error", [
    (dict(codec="vp9"), ValueError),
    (dict(audio_codec="aac"), ValueError),
    (dict(codec="h264", audio_codec="flac"), ValueError),
    (dict(codec="h264", audio_codec="l16", audio_channels=6), ValueError),
    (dict(codec="h264", audio_codec="l16", audio_rate=0), ValueError),
    (dict(codec="h264", audio_codec="opus", audio_channels=3), ValueError),
    (dict(codec="mpegts", audio_codec="aac"), ValueError),
])
def test_add_stream_rejects_bad_arguments(make_server, options, error):
    server = make_server(start=False)
    with pytest.raises(error):
        server.add_stream("/x", **options)
    assert not server.streams


@pytest.mark.parametrize("fps", [0, -25])
def test_set_file_rejects_a_bad_frame_rate(make_server, write, fps):
    server = make_server(start=False)
    with pytest.raises(ValueError):
        add_file(server, "/x", write("v.h264", VIDEO), fps=fps)


@pytest.mark.parametrize("name, data", [
    ("empty.h264", b""), ("text.h264", b"not a video"), ("sets.h264", samples.annexb(FRAMES[0][:2])),
    ("video.xyz", VIDEO), ("empty.h265", b""), ("h264.h265", VIDEO),
])
def test_set_file_rejects_bad_files(make_server, write, name, data):
    server = make_server(start=False)
    with pytest.raises(ValueError):
        add_file(server, "/x", write(name, data))


def test_an_empty_stream_is_not_served(make_server, connect):
    server = make_server()
    stream = server.add_stream("/x")
    assert not stream.ready and stream.duration is None and stream.codec is None
    assert connect(server, "/x").request("DESCRIBE").status == 503
    with pytest.raises(RuntimeError, match="codec"):
        stream.send_frame(b"x")


def test_a_file_that_is_refused_leaves_the_stream_empty(make_server, write):
    stream = make_server(start=False).add_stream("/x")
    with pytest.raises(FileNotFoundError):
        stream.set_file("missing.h264")
    with pytest.raises(ValueError):
        stream.set_file(write("text.h264", b"not a video"))
    assert stream.file is None and stream.codec is None
    stream.set_file(write("v.h264", VIDEO))
    assert stream.ready and stream.codec == "h264"


def test_set_file_refuses_the_wrong_stream(make_server, write):
    server = make_server()
    path = write("v.h264", VIDEO)
    stream = server.add_stream("/f")
    stream.set_file(path)
    with pytest.raises(RuntimeError, match="already has a file"):
        stream.set_file(path)
    live = server.add_stream("/live", codec="h264")
    live.send_frame(samples.annexb(FRAMES[0]))
    with pytest.raises(RuntimeError, match="live"):
        live.set_file(path)
    with pytest.raises(RuntimeError, match="live"):
        server.add_stream("/sound", codec="h264", audio_codec="aac").set_file(path)


def test_send_methods_refuse_the_wrong_stream(make_server, write):
    server = make_server()
    file = add_file(server, "/f", write("v.h264", VIDEO))
    silent = server.add_stream("/s", codec="h264")
    with pytest.raises(RuntimeError):
        file.send_frame(b"x")
    with pytest.raises(RuntimeError):
        file.send_audio(b"x")
    with pytest.raises(RuntimeError):
        silent.send_audio(b"x")
    sound = server.add_stream("/a", codec="h264", audio_codec="aac")
    with pytest.raises(ValueError):
        sound.send_audio(samples.adts(b"abc") + b"half")
