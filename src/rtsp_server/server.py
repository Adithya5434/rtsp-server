import asyncio
import ipaddress
import logging
import re
import socket
import threading
import time
from concurrent.futures import Future
from urllib.parse import urlsplit

from . import auth
from .stream import Stream
from .player import play
from .message import Request, Response, RTSPError, parse_request
from .multicast import Broadcast
from .npt import parse_start
from .sdp import build_sdp
from .rtp import RTPSender
from .session import AUDIO, VIDEO, Session, Track
from .transport import parse_transport
from .udp import open_udp

log = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
SESSIONS_PER_CONNECTION = 4           # a viewer needs one
CLOSE_GRACE = 5                       # seconds to send what is left when closing


async def read_request(reader: asyncio.StreamReader, on_binary=None) -> Request:
    # Skip "$" binary frames (the viewer's RTCP reports) before a text request
    while (first := await reader.readexactly(1)) == b"$":
        header = await reader.readexactly(3)
        await reader.readexactly(int.from_bytes(header[1:], "big"))
        if on_binary:
            on_binary()
    head = first + await reader.readuntil(b"\r\n\r\n")
    request = parse_request(head)
    length = request.content_length
    if length > MAX_BODY:
        raise RTSPError(400)
    if length:
        request.body = await reader.readexactly(length)
    return request


class RTSPServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8554,
                 session_timeout: int = 60,
                 username: str | None = None, password: str | None = None,
                 max_connections: int = 100):
        if (username is None) != (password is None):
            raise ValueError("give both username and password, or neither")
        self.username = username
        self.password = password
        self.max_connections = max_connections
        self._nonces = {}              # one random value per connection
        self._heard = {}               # when each connection last made a request
        self.host = host
        self.port = port
        self.session_timeout = session_timeout
        self._loop = None
        self._thread = None
        self._lifecycle = threading.RLock()   # start() and stop(), one at a time
        self._writers = set()
        self.streams: dict[str, Stream] = {}
        self.sessions: dict[str, Session] = {}


    @property
    def is_running(self) -> bool:
        """True from a successful start() until the server stops."""
        return self._loop is not None

    def start(self) -> None:
        with self._lifecycle:
            if self._loop is not None:
                raise RuntimeError("the server is already running")
            started = Future()

            def serve():
                try:
                    asyncio.run(self._main(started))
                finally:
                    # Only now is it safe for _call() to use the caller's thread
                    self._loop = None

            self._thread = threading.Thread(target=serve, daemon=True)
            self._thread.start()
            started.result()


    def stop(self) -> None:
        with self._lifecycle:          # a second caller waits for the first
            loop = self._loop
            if loop is None:
                return
            try:
                loop.call_soon_threadsafe(self._stopping.set)
            except RuntimeError:
                pass                   # the server has just stopped by itself
            self._thread.join()


    def run(self) -> None:
        self.start()
        try:
            while self._thread.is_alive():
                self._thread.join(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()


    async def _main(self, started: Future) -> None:
        self._stopping = asyncio.Event()
        self._group_lock = asyncio.Lock()
        try:
            server = await asyncio.start_server(self._handle_client, self.host, self.port)
        except Exception as error:
            started.set_exception(error)
            return
        self._loop = asyncio.get_running_loop()
        log.info("listening on rtsp://%s:%d", self.host, self.port)
        started.set_result(None)
        reaper = asyncio.create_task(self._expire_sessions())
        async with server:
            await self._stopping.wait()
            server.close()             # no new connections from here on
            reaper.cancel()
            for session in list(self.sessions.values()):
                self._end_session(session)
            for writer in list(self._writers):
                self._close_connection(writer, grace=0)


    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        if self._stopping.is_set() or len(self._writers) >= self.max_connections:
            log.warning("refused %s: stopping, or too many connections", peer)
            writer.close()
            return
        log.info("connected %s", peer)
        self._writers.add(writer)
        self._heard[writer] = time.monotonic()
        self._nonces[writer] = auth.new_nonce()
        try:
            # Send small packets at once (not every event loop does this itself)
            writer.get_extra_info("socket").setsockopt(
                socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            while True:
                try:
                    request = await read_request(reader, lambda: self._touch_connection(writer))
                except RTSPError as error:
                    writer.write(Response(error.status).to_bytes())
                    break
                self._heard[writer] = time.monotonic()
                log.info("%s %s", request.method, request.uri)
                response = await self._handle_request(request, writer)
                if "cseq" in request.headers:
                    response.headers["CSeq"] = request.headers["cseq"]
                writer.write(response.to_bytes())
                await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            pass                   # client left
        finally:
            for session in list(self.sessions.values()):
                if session.writer is writer:
                    self._end_session(session)
            self._writers.discard(writer)
            del self._nonces[writer]
            del self._heard[writer]
            self._close_connection(writer)
            log.info("disconnected %s", peer)


    def add_stream(self, path: str, codec: str | None = None,
                   audio_codec: str | None = None, multicast: bool = False,
                   audio_rate: int = 48000, audio_channels: int = 2) -> Stream:
        """Create a stream. Give it a file with set_file(), or feed it live."""
        path = "/" + path.strip("/")
        if path in self.streams:
            raise ValueError(f"stream already exists: {path}")
        stream = Stream(path, codec, server=self, audio_codec=audio_codec, multicast=multicast,
                        audio_rate=audio_rate, audio_channels=audio_channels)
        self.streams[path] = stream
        return stream

    def remove_stream(self, path: str) -> None:
        path = "/" + path.strip("/")
        stream = self.streams.pop(path, None)
        if stream:
            self._call(self._drop_viewers, stream)

    def _call(self, function, *args) -> None:
        """Run a function on the server's thread."""
        loop = self._loop
        if loop is None:               # not running: nothing to collide with
            function(*args)
            return
        try:
            loop.call_soon_threadsafe(function, *args)
        except RuntimeError:
            pass                       # the server has just stopped

    def _drop_viewers(self, stream: Stream) -> None:
        for session in list(self.sessions.values()):
            if session.stream is stream:
                self._end_session(session)
                self._close_connection(session.writer)

    def _close_connection(self, writer: asyncio.StreamWriter, grace: float = CLOSE_GRACE) -> None:
        """Close a connection, even if the viewer has stopped reading it."""
        writer.close()
        # close() sends what is waiting first, which takes for ever if nobody
        # reads it. abort() throws it away.
        if writer.transport.get_write_buffer_size():
            if grace:
                asyncio.get_running_loop().call_later(grace, writer.transport.abort)
            else:
                writer.transport.abort()

    def _touch_connection(self, writer: asyncio.StreamWriter) -> None:
        for session in self.sessions.values():
            if session.writer is writer:
                session.touch()

    async def _expire_sessions(self) -> None:
        while True:
            await asyncio.sleep(min(self.session_timeout / 2, 5))
            now = time.monotonic()
            for session in list(self.sessions.values()):
                # A live stream keeps a waiting viewer's session alive, so one
                # that has stopped reading is noticed separately
                stalled = (session.blocked_since is not None
                           and now - session.blocked_since > self.session_timeout)
                if stalled or now - session.last_seen > self.session_timeout:
                    log.info("session %s timed out", session.id)
                    self._end_session(session)
                    if stalled:
                        self._close_connection(session.writer, grace=0)
            # A connection with no session must keep making requests
            in_use = {session.writer for session in self.sessions.values()}
            for writer in list(self._writers):
                if writer not in in_use and now - self._heard[writer] > self.session_timeout:
                    self._close_connection(writer, grace=0)

    async def _handle_request(self, request: Request, writer: asyncio.StreamWriter) -> Response:
        # OPTIONS only lists methods, so it needs no password
        if self.password is not None and request.method != "OPTIONS":
            nonce = self._nonces[writer]
            if not auth.check(request.headers.get("authorization", ""), request.method,
                              request.uri, nonce, self.username, self.password):
                return Response(401, {"WWW-Authenticate": auth.challenge(nonce)})

        try:
            host = urlsplit(request.uri).netloc.rpartition("@")[2]
            if host.startswith("["):   # Python 3.10 may not check this itself
                ipaddress.ip_address(host[1:].partition("]")[0])
        except ValueError:             # such as "rtsp://["
            return Response(400)
        session = self._find_session(request)    # also marks it as alive
        if request.method == "OPTIONS":
            return Response(200, {"Public": "OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER"})
        if request.method == "GET_PARAMETER":    # used by viewers as a keep-alive
            if request.body:
                return Response(451)
            if "session" not in request.headers:
                return Response(200)
            return Response(200, {"Session": session.id}) if session else Response(454)
        if request.method == "DESCRIBE":
            path = "/" + urlsplit(request.uri).path.strip("/")
            stream = self.streams.get(path)
            if stream is None:
                return Response(404)
            if not stream.ready:
                return Response(503)
            headers = {
                "Content-Type": "application/sdp",
                "Content-Base": request.uri.rstrip("/") + "/",
            }
            address = writer.get_extra_info("sockname")[0]
            body = build_sdp(path, stream.format.sdp_lines(stream.parameter_sets), address, stream.duration,
                             stream.audio.sdp_lines() if stream.audio else None,
                             stream.audio.payload_type if stream.audio else 97,
                             stream.format.PAYLOAD_TYPE)
            return Response(200, headers, body)

        if request.method == "SETUP":
            return await self._setup(request, writer)
        if request.method == "PLAY":
            return self._play(request)
        if request.method == "PAUSE":
            return self._pause(request)
        if request.method == "TEARDOWN":
            return self._teardown(request)
        
        return Response(501)


    async def _setup(self, request: Request, writer: asyncio.StreamWriter) -> Response:
        path, _, track = urlsplit(request.uri).path.strip("/").rpartition("/")
        stream = self.streams.get("/" + path)
        numbers = {"trackID=0": VIDEO}
        if stream and stream.has_audio:
            numbers["trackID=1"] = AUDIO
        if stream is None or track not in numbers:
            return Response(404)
        if not stream.ready:
            return Response(503)
        number = numbers[track]
        session = None
        if "session" in request.headers:    # adding the second track
            session = self._find_session(request)
            if session is None or session.writer is not writer or session.stream is not stream:
                return Response(454)
            if number in session.tracks or number in session.multicast_tracks or session.state != "ready":
                return Response(455)        # changing a track is not supported
        elif sum(s.writer is writer for s in self.sessions.values()) >= SESSIONS_PER_CONNECTION:
            return Response(453)
        choice = parse_transport(request.headers.get("transport", ""), stream.multicast)
        if choice is None:
            return Response(461)

        kind, first, second = choice
        # A session cannot mix multicast and unicast tracks
        if session and (kind == "multicast") != bool(session.multicast_tracks):
            return Response(461)
        if kind == "multicast":
            return await self._setup_multicast(stream, number, session, writer,
                                               adding="session" in request.headers)
        if number == AUDIO:
            media = Track(writer, RTPSender(stream.audio.payload_type, stream.audio.sample_rate))
        else:
            media = Track(writer, RTPSender(stream.format.PAYLOAD_TYPE))
        session = session or Session(stream, writer)
        if kind == "tcp":
            media.channels = (first, second)
            transport = f"RTP/AVP/TCP;unicast;interleaved={first}-{second}"
        else:
            # Always send to the viewer's own IP, never to an address it names
            # An IPv6 address has two more parts, which sending to it needs too
            viewer_ip, _, *extra = writer.get_extra_info("peername")
            our_ip = writer.get_extra_info("sockname")[0]
            scope = extra[1] if extra else 0
            try:
                media.udp, port = await open_udp(our_ip, viewer_ip, session.touch, scope)
            except OSError:
                return Response(500)
            gone = self._gone(stream, session, adding="session" in request.headers)
            if gone:
                media.close()
                return Response(gone)
            media.address = (viewer_ip, first, *extra)
            media.rtcp_address = (viewer_ip, second, *extra)
            transport = (f"RTP/AVP;unicast;client_port={first}-{second};"
                         f"server_port={port}-{port + 1}")

        session.tracks[number] = media
        return self._setup_reply(session, transport)

    async def _setup_multicast(self, stream: Stream, number: int, session: Session | None,
                               writer: asyncio.StreamWriter, adding: bool) -> Response:
        async with self._group_lock:   # two viewers must not create two senders
            if stream._broadcast is None:
                try:
                    stream._broadcast = await Broadcast.create(stream, self.host)
                except OSError:
                    log.exception("cannot send multicast")
                    return Response(461)
        shared = stream._broadcast
        gone = self._gone(stream, session, adding)
        if gone:
            self._release(stream, shared)
            return Response(gone)
        session = session or Session(stream, writer)
        session.broadcast = shared
        session.multicast_tracks.add(number)
        port = shared.port_of(number)
        return self._setup_reply(session, (f"RTP/AVP;multicast;destination={shared.address};"
                                           f"port={port}-{port + 1};ttl={shared.ttl}"))

    def _gone(self, stream: Stream, session: Session | None, adding: bool) -> int | None:
        """SETUP waits while opening sockets. Did something end in the meantime?

        Returns the status to answer with, or None to carry on.
        """
        if self._stopping.is_set():
            return 503
        if self.streams.get(stream.path) is not stream:
            return 404
        if adding and self.sessions.get(session.id) is not session:
            return 454
        return None

    def _release(self, stream: Stream, shared: Broadcast | None) -> None:
        """Close a multicast sender once no session uses it."""
        if shared and not any(other.broadcast is shared for other in self.sessions.values()):
            shared.close()
            if stream._broadcast is shared:
                stream._broadcast = None

    def _setup_reply(self, session: Session, transport: str) -> Response:
        self.sessions[session.id] = session
        return Response(200, {
            "Transport": transport,
            "Session": f"{session.id};timeout={self.session_timeout}",
        })

    def _find_session(self, request: Request) -> Session | None:
        session_id = request.headers.get("session", "").split(";")[0]
        session = self.sessions.get(session_id)
        if session:
            session.touch()
        return session

    def _end_session(self, session: Session) -> None:
        session.close()                # stop sending, close UDP sockets
        self.sessions.pop(session.id, None)
        shared = session.broadcast
        if shared:
            shared.leave(session)
            self._release(session.stream, shared)   # if the last viewer has gone

    def _play(self, request: Request) -> Response:
        session = self._find_session(request)
        if session is None:
            return Response(454)
        stream = session.stream
        if not stream.ready:
            return Response(503)
        shared = session.broadcast
        # A live stream cannot seek, so its Range header is ignored. Neither
        # can one multicast viewer: the others are watching the same packets.
        if stream.file is not None and not shared and "range" in request.headers:
            try:
                start = parse_start(request.headers["range"])
            except ValueError:
                return Response(457)
            if start is not None:
                if not stream.loop and start >= stream.duration:
                    return Response(457)
                if session.task:         # stop first, then start at the new place
                    session.task.cancel()
                    session.task = None
                session.seek(start)
        if shared:
            shared.join(session)
            source, numbers = shared.session, session.multicast_tracks
        else:
            if session.task is None or session.task.done():
                session.task = asyncio.create_task(play(session))
            source, numbers = session, session.tracks
        session.state = "playing"

        base = re.sub(r"/trackID=\d+$", "", request.uri.rstrip("/"))
        headers = {"Session": session.id}
        # Must not go back when the file loops, or the player freezes after PAUSE
        headers["Range"] = f"npt={source.played:.3f}-"
        info = []                      # where each track's numbering starts
        for number in sorted(numbers):
            track = source.tracks[number]
            entry = f"url={base}/trackID={number};seq={track.rtp.sequence}"
            if stream.file is not None:
                entry += f";rtptime={track.timestamp(source.clock)}"
            info.append(entry)
        headers["RTP-Info"] = ",".join(info)
        return Response(200, headers)

    def _pause(self, request: Request) -> Response:
        session = self._find_session(request)
        if session is None:
            return Response(454)
        if session.state != "playing":
            return Response(455)
        if session.broadcast:
            session.broadcast.leave(session)   # others may still be watching
        else:
            session.task.cancel()  # stop sending; position and timestamp are kept
            session.task = None
        session.state = "ready"
        return Response(200, {"Session": session.id})

    def _teardown(self, request: Request) -> Response:
        session = self._find_session(request)
        if session is None:
            return Response(454)
        self._end_session(session)
        return Response(200)
