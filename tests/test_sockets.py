import socket

from rtsp_server.udp import _bind_pair


def test_rtp_socket_has_a_larger_send_buffer():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as plain:
        default = plain.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
    rtp, rtcp, _port = _bind_pair("127.0.0.1")
    with rtp, rtcp:
        assert rtp.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) > default


def test_viewer_connection_sends_without_delay(make_server, connect):
    server = make_server()
    server.add_stream("/live", codec="h264")
    connect(server, "/live").request("OPTIONS")
    (writer,) = server._writers
    accepted = writer.get_extra_info("socket")
    assert accepted.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
