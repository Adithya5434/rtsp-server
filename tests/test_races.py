"""Things happening at the same time: SETUP, send_audio(), start() and stop()."""
import sys
import threading

import pytest

import rtsp_server.server
import samples
from conftest import wait_for
from rtsp_server import RTSPServer

FRAME = samples.annexb(samples.h264_frames(1)[0])
UDP = "RTP/AVP;unicast;client_port=5000-5001"


@pytest.fixture
def live(make_server, connect):
    server = make_server()
    stream = server.add_stream("/v", codec="h264", audio_codec="pcmu")
    stream.send_frame(FRAME)
    client = connect(server, "/v")
    wait_for(lambda: stream.ready)
    return server, stream, client


def during_setup(monkeypatch, action):
    """Do something while the next SETUP is waiting for its sockets."""
    real = rtsp_server.server.open_udp

    async def open_udp(*args):
        result = await real(*args)
        action()
        return result

    monkeypatch.setattr(rtsp_server.server, "open_udp", open_udp)


def test_stream_removed_during_setup(live, monkeypatch):
    server, stream, client = live
    during_setup(monkeypatch, stream.remove)
    assert client.request("SETUP", client.url + "/trackID=0", {"Transport": UDP}).status == 404
    assert not server.sessions


def test_session_ended_while_adding_a_track(live, monkeypatch):
    server, _, client = live
    reply = client.request("SETUP", client.url + "/trackID=0", {"Transport": UDP})
    session_id = reply.headers["Session"].split(";")[0]
    during_setup(monkeypatch, lambda: server._end_session(server.sessions[session_id]))
    reply = client.request("SETUP", client.url + "/trackID=1",
                           {"Transport": UDP, "Session": session_id})
    assert reply.status == 454
    assert not server.sessions


def test_stream_removed_during_multicast_setup(make_server, connect, monkeypatch):
    server = make_server()
    stream = server.add_stream("/m", codec="h264", multicast=True)
    stream.send_frame(FRAME)
    client = connect(server, "/m")
    wait_for(lambda: stream.ready)
    real = rtsp_server.server.Broadcast.create

    async def create(*args):
        shared = await real(*args)
        stream.remove()
        return shared

    monkeypatch.setattr(rtsp_server.server.Broadcast, "create", create)
    reply = client.request("SETUP", client.url + "/trackID=0", {"Transport": "RTP/AVP;multicast"})
    assert reply.status == 404
    assert not server.sessions and stream._broadcast is None


def test_send_audio_from_several_threads(monkeypatch):
    stream = RTSPServer().add_stream("/a", codec="h264", audio_codec="pcmu")
    times = []
    monkeypatch.setattr(stream, "_deliver_audio", lambda audio, when: times.append(when))
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)        # switch threads as often as possible
    try:
        threads = [threading.Thread(target=lambda: [stream.send_audio(bytes(160))
                                                    for _ in range(2000)]) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert len(times) == 8000
    assert all(a < b for a, b in zip(times, times[1:]))


def test_start_twice(make_server):
    server = make_server()
    with pytest.raises(RuntimeError):
        server.start()
    server.stop()
    assert not server.is_running
    server.start()                     # and it can be started again
    assert server.is_running


def test_stop_from_two_threads(make_server):
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    errors = []

    def stop(server, together):
        together.wait()
        try:
            server.stop()
            assert not server._thread.is_alive()
        except Exception as error:
            errors.append(error)

    try:
        server = make_server(start=False)
        for _ in range(100):
            server.start()
            together = threading.Barrier(2)
            threads = [threading.Thread(target=stop, args=(server, together)) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert not errors


def test_calls_during_stop_stay_off_the_callers_thread(live, monkeypatch):
    server, stream, client = live
    client.request("OPTIONS")          # so there is a connection to close
    closing, carry_on = threading.Event(), threading.Event()
    real_close, real_deliver = server._close_connection, stream._deliver
    threads = []

    def close(*args, **kwargs):        # hold the server in the middle of stopping
        closing.set()
        carry_on.wait(5)
        real_close(*args, **kwargs)

    def deliver(*args):
        threads.append(threading.current_thread())
        real_deliver(*args)

    monkeypatch.setattr(server, "_close_connection", close)
    monkeypatch.setattr(stream, "_deliver", deliver)
    stopper = threading.Thread(target=server.stop)
    stopper.start()
    assert closing.wait(5)
    stream.send_frame(FRAME)
    ran_here = threading.current_thread() in threads
    carry_on.set()
    stopper.join(10)
    assert not ran_here
    assert not server.is_running
    stream.send_frame(FRAME)           # once stopped, it runs right here
    assert threading.current_thread() in threads
