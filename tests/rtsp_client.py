"""A small, strict RTSP client for the tests.

It checks what it receives instead of being forgiving, and hands back the raw
RTP packets so tests can compare them with what was sent in.
"""
import hashlib
import re
import select
import socket
import struct
import time
from dataclasses import dataclass


@dataclass
class Reply:
    status: int
    reason: str
    headers: dict
    body: bytes


@dataclass
class Packet:
    track: int
    marker: bool
    payload_type: int
    sequence: int
    timestamp: int
    ssrc: int
    payload: bytes
    arrived: float


@dataclass
class Report:
    track: int
    ssrc: int
    ntp: float
    timestamp: int
    packets: int
    octets: int
    cname: bytes


def parse_rtp(data: bytes, track: int) -> Packet:
    first, second, sequence, timestamp, ssrc = struct.unpack_from("!BBHII", data)
    assert first == 0x80, f"RTP version/flags byte is {first:#x}"
    return Packet(track, bool(second & 0x80), second & 0x7F, sequence, timestamp, ssrc,
                  data[12:], time.monotonic())


def parse_rtcp(data: bytes, track: int) -> Report:
    first, kind, length, ssrc, ntp, timestamp, packets, octets = struct.unpack_from("!BBHIQIII", data)
    assert (first, kind, length) == (0x80, 200, 6), "not a plain sender report"
    rest = data[28:]
    first, kind, length, description_ssrc = struct.unpack_from("!BBHI", rest)
    assert (first, kind, description_ssrc) == (0x81, 202, ssrc), "sender report without SDES"
    assert len(rest) == (length + 1) * 4, "SDES length does not match its size"
    assert rest[8] == 1, "SDES item is not CNAME"
    return Report(track, ssrc, ntp / 2**32, timestamp, packets, octets, rest[10:10 + rest[9]])


class Client:
    def __init__(self, port: int, path: str, username=None, password=None, host="127.0.0.1"):
        self.url = f"rtsp://{host}:{port}{path}"
        self.sock = socket.create_connection((host, port), timeout=5)
        self.username, self.password = username, password
        self.nonce = None
        self.cseq = 0
        self.session = None
        self.packets: list[Packet] = []
        self.reports: list[Report] = []
        self.tracks = {}               # number -> (rtp socket, rtcp socket) or channels
        self._buffer = b""

    # ------------------------------------------------------------ plumbing
    def close(self):
        for value in self.tracks.values():
            for item in value:
                if isinstance(item, socket.socket):
                    item.close()
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()

    def send_raw(self, data: bytes):
        self.sock.sendall(data)

    def _fill(self, timeout: float) -> bool:
        ready = select.select([self.sock], [], [], timeout)[0]
        if not ready:
            return False
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("the server closed the connection")
        self._buffer += data
        return True

    def _take(self):
        """One interleaved packet or one reply from the buffer, else None."""
        buffer = self._buffer
        if buffer.startswith(b"$"):
            if len(buffer) < 4:
                return None
            channel, size = struct.unpack_from("!BH", buffer, 1)
            if len(buffer) < 4 + size:
                return None
            data, self._buffer = buffer[4:4 + size], buffer[4 + size:]
            track = next((n for n, c in self.tracks.items() if channel in c), None)
            assert track is not None, f"data on channel {channel}, which was never set up"
            if channel == self.tracks[track][0]:
                self.packets.append(parse_rtp(data, track))
            else:
                self.reports.append(parse_rtcp(data, track))
            return True
        head, found, rest = buffer.partition(b"\r\n\r\n")
        if not found:
            return None
        lines = head.decode().split("\r\n")
        version, status, reason = lines[0].split(" ", 2)
        assert version == "RTSP/1.0"
        headers = dict(line.split(": ", 1) for line in lines[1:])
        length = int(headers.get("Content-Length", 0))
        if len(rest) < length:
            return None
        self._buffer = rest[length:]
        return Reply(int(status), reason, headers, rest[:length])

    def read_reply(self, timeout: float = 5) -> Reply:
        deadline = time.monotonic() + timeout
        while True:
            item = self._take()
            if isinstance(item, Reply):
                return item
            if item is None:
                left = deadline - time.monotonic()
                assert left > 0, "no reply from the server"
                self._fill(left)

    def closed_by_server(self, timeout: float = 5) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._fill(0.05)
                while self._take() is not None:
                    pass
            except ConnectionError:
                return True
        return False

    def pump(self, seconds: float = 0.0, until=None):
        """Collect packets for this long, or until until() is true."""
        deadline = time.monotonic() + seconds
        while True:
            while True:
                item = self._take()
                if item is None:
                    break
                assert not isinstance(item, Reply), f"reply nobody asked for: {item}"
            if until and until():
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            sockets = [self.sock]
            owners = {}
            for number, pair in self.tracks.items():
                for kind, item in enumerate(pair):
                    if isinstance(item, socket.socket):
                        sockets.append(item)
                        owners[item] = (number, kind)
            for ready in select.select(sockets, [], [], min(left, 0.05))[0]:
                if ready is self.sock:
                    self._fill(0)
                    continue
                number, kind = owners[ready]
                data = ready.recv(65536)
                if kind == 0:
                    self.packets.append(parse_rtp(data, number))
                else:
                    self.reports.append(parse_rtcp(data, number))

    # ------------------------------------------------------------ requests
    def _authorization(self, method: str, url: str) -> str:
        def md5(text):
            return hashlib.md5(text.encode()).hexdigest()
        secret = md5(f"{self.username}:rtsp-server:{self.password}")
        answer = md5(f"{secret}:{self.nonce}:{md5(f'{method}:{url}')}")
        return (f'Digest username="{self.username}", realm="rtsp-server", '
                f'nonce="{self.nonce}", uri="{url}", response="{answer}"')

    def request(self, method: str, url: str | None = None, headers: dict | None = None,
                body: bytes = b"") -> Reply:
        url = url or self.url
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}"]
        if self.session:
            lines.append(f"Session: {self.session}")
        if self.password and self.nonce:
            lines.append(f"Authorization: {self._authorization(method, url)}")
        lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
        if body:
            lines.append(f"Content-Length: {len(body)}")
        self.send_raw(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        reply = self.read_reply()
        assert reply.headers.get("CSeq") == str(self.cseq), "CSeq was not echoed"
        challenge = reply.headers.get("WWW-Authenticate")
        if reply.status == 401 and self.password and not self.nonce:
            self.nonce = re.search(r'nonce="([^"]+)"', challenge).group(1)
            return self.request(method, url, headers, body)
        return reply

    def describe(self) -> str:
        reply = self.request("DESCRIBE", headers={"Accept": "application/sdp"})
        assert reply.status == 200, reply
        assert reply.headers["Content-Type"] == "application/sdp"
        assert int(reply.headers["Content-Length"]) == len(reply.body)
        return reply.body.decode()

    def setup(self, track: int = 0, transport: str = "tcp") -> Reply:
        sockets = None
        if transport == "tcp":
            channels = (track * 2, track * 2 + 1)
            header = f"RTP/AVP/TCP;unicast;interleaved={channels[0]}-{channels[1]}"
        else:
            sockets = []
            for _ in range(2):
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
                sock.bind(("127.0.0.1", 0))
                sockets.append(sock)
            ports = [sock.getsockname()[1] for sock in sockets]
            header = f"RTP/AVP;unicast;client_port={ports[0]}-{ports[1]}"
        reply = self.request("SETUP", f"{self.url}/trackID={track}", {"Transport": header})
        if reply.status == 200:
            self.tracks[track] = channels if transport == "tcp" else tuple(sockets)
            self.session = reply.headers["Session"].split(";")[0]
        elif sockets:
            for sock in sockets:
                sock.close()
        return reply

    def open(self, transport: str = "tcp", tracks: int = 1):
        """DESCRIBE and SETUP every track; returns the SDP."""
        sdp = self.describe()
        for track in range(tracks):
            assert self.setup(track, transport).status == 200
        return sdp

    def play(self, start: str | None = None) -> Reply:
        reply = self.request("PLAY", headers={"Range": start} if start else None)
        assert reply.status == 200, reply
        return reply

    # ------------------------------------------------------------ results
    def of(self, track: int = 0) -> list[Packet]:
        return [p for p in self.packets if p.track == track]
