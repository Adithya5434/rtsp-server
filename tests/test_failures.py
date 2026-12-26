"""What happens when something is missing or goes wrong."""
import sys

import pytest

import samples
from rtsp_server import RTSPServer, multicast, server as server_module

VIDEO = samples.annexb([n for f in samples.h264_frames(20) for n in f])


@pytest.fixture
def no_pyav(monkeypatch):
    """Make "import av" fail, as it does when PyAV is not installed."""
    monkeypatch.setitem(sys.modules, "av", None)


@pytest.mark.parametrize("name, options", [
    ("v.mp4", {}), ("v.ts", {}), ("v.mjpeg", {}),
])
def test_files_that_need_pyav_say_so(make_server, write, no_pyav, name, options):
    with pytest.raises(ImportError, match=r"rtsp-server\[files\]"):
        make_server(start=False).add_stream("/x", file=write(name, b"x" * 188), **options)


@pytest.mark.parametrize("options", [dict(codec="mjpeg"), dict(codec="h264", audio_codec="mp3")])
def test_live_streams_that_need_pyav_say_so(make_server, no_pyav, options):
    with pytest.raises(ImportError, match=r"rtsp-server\[files\]"):
        make_server(start=False).add_stream("/x", **options)


def test_mp3_file_needs_pyav(make_server, write, no_pyav):
    with pytest.raises(ImportError, match=r"rtsp-server\[files\]"):
        make_server(start=False).add_stream("/x", file=write("v.h264", VIDEO), audio=write("a.mp3", b"x"))


def test_the_rest_works_without_pyav(make_server, write, connect, no_pyav):
    server = make_server()
    server.add_stream("/v", file=write("v.h264", VIDEO), audio=write("a.al", bytes(800)))
    server.add_stream("/live", codec="mpegts")
    client = connect(server, "/v")
    client.open(tracks=2)
    client.play()
    assert client.pump(2, until=lambda: client.of(0) and client.of(1))


def test_run_until_ctrl_c(monkeypatch):
    server = RTSPServer(port=0)
    waits = []

    def interrupted(thread, timeout=None):
        if timeout == 0.5 and not waits:
            waits.append(True)
            raise KeyboardInterrupt
        return real_join(thread, timeout)

    real_join = server_module.threading.Thread.join
    monkeypatch.setattr(server_module.threading.Thread, "join", interrupted)
    server.run()                       # must return, not raise
    assert waits and not server._thread.is_alive()


def test_no_udp_ports_left_is_500(make_server, write, connect, monkeypatch, caplog):
    async def fail(*args):
        raise OSError("no free UDP port pair")

    server = make_server()
    server.add_stream("/v", file=write("v.h264", VIDEO))
    monkeypatch.setattr(server_module, "open_udp", fail)
    client = connect(server, "/v")
    assert client.setup(0, "udp").status == 500
    assert not server.sessions
    assert client.setup(0, "tcp").status == 200


def test_multicast_that_cannot_be_set_up_is_461(make_server, write, connect, monkeypatch, caplog):
    async def fail(*args):
        raise OSError("no network")

    server = make_server()
    server.add_stream("/v", file=write("v.h264", VIDEO), multicast=True)
    monkeypatch.setattr(multicast, "_open_pair", fail)
    client = connect(server, "/v")
    reply = client.request("SETUP", client.url + "/trackID=0", {"Transport": "RTP/AVP;multicast"})
    assert reply.status == 461 and not server.sessions
    assert server.streams["/v"]._broadcast is None
    # the failure is expected here; it must not fail the run
    assert any("cannot send multicast" in r.getMessage() for r in caplog.records)
    caplog.clear()


def test_udp_pair_gives_up(monkeypatch):
    from rtsp_server import udp

    class Busy:
        def __init__(self, *args):
            pass

        def bind(self, address):
            raise OSError("in use")

        def close(self):
            pass

    monkeypatch.setattr(udp.socket, "socket", Busy)
    with pytest.raises(OSError, match="no free UDP port pair"):
        udp._bind_pair("127.0.0.1")
