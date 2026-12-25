import asyncio
import logging
import threading
from concurrent.futures import Future
from urllib.parse import urlsplit

from .stream import Stream
from .player import play
from .message import Request, Response, RTSPError, parse_request
from .sdp import build_sdp
from .session import Session
from .transport import parse_interleaved

log = logging.getLogger(__name__)
MAX_BODY = 64 * 1024


async def read_request(reader: asyncio.StreamReader) -> Request:
    # Skip "$" binary frames (the viewer's RTCP reports) before a text request
    while (first := await reader.readexactly(1)) == b"$":
        header = await reader.readexactly(3)
        await reader.readexactly(int.from_bytes(header[1:], "big"))
    head = first + await reader.readuntil(b"\r\n\r\n")
    request = parse_request(head)
    length = request.content_length
    if length > MAX_BODY:
        raise RTSPError(400)
    if length:
        request.body = await reader.readexactly(length)
    return request


class RTSPServer:
    def __init__(self, host: str = "127.0.0.1" , port: int = 8554):
        self.host = host
        self.port = port
        self._loop = None
        self._thread = None
        self._writers = set()
        self.streams: dict[str, Stream] = {}
        self.sessions: dict[str, Session] = {}


    def start(self) -> None:
        started = Future()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main(started)), daemon=True)
        self._thread.start()
        started.result()  


    def stop(self) -> None:
        if self._loop:
            self._loop.call_soon_threadsafe(self._stopping.set)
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
        try:
            server = await asyncio.start_server(self._handle_client, self.host, self.port)
        except Exception as error:
            started.set_exception(error)
            return
        self._loop = asyncio.get_running_loop()
        log.info("listening on rtsp://%s:%d", self.host, self.port)
        started.set_result(None)
        async with server:
            await self._stopping.wait()
            self._loop = None
            for writer in list(self._writers):
                writer.close()


    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log.info("connected %s", peer)
        self._writers.add(writer)
        try:
            while True:
                try:
                    request = await read_request(reader)
                except RTSPError as error:
                    writer.write(Response(error.status).to_bytes())
                    break
                log.info("%s %s", request.method, request.uri)
                response = self._handle_request(request, writer)
                if "cseq" in request.headers:
                    response.headers["CSeq"] = request.headers["cseq"]
                writer.write(response.to_bytes())
                await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass                   # client left
        finally:
            for session in list(self.sessions.values()):
                if session.writer is writer:
                    self._end_session(session)
            self._writers.discard(writer)
            writer.close()
            log.info("disconnected %s", peer)


    def add_stream(self, path: str, file: str | None = None, codec: str | None = None, loop: bool = True, fps: float = 25) -> Stream:
        path = "/" + path.strip("/")
        if path in self.streams:
            raise ValueError(f"stream already exists: {path}")
        stream = Stream(path, file, codec, loop, fps)
        self.streams[path] = stream
        return stream

    def remove_stream(self, path: str) -> None:
        path = "/" + path.strip("/")
        self.streams.pop(path, None)



    def _handle_request(self, request: Request, writer: asyncio.StreamWriter) -> Response:
        if request.method == "OPTIONS":
            return Response(200, {"Public": "OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN"})
        if request.method == "DESCRIBE":
            path = "/" + urlsplit(request.uri).path.strip("/")
            stream = self.streams.get(path)
            if stream is None:
                return Response(404)
            if stream.sps is None:
                return Response(503)
            headers = {
                "Content-Type": "application/sdp",
                "Content-Base": request.uri.rstrip("/") + "/",
            }
            address = writer.get_extra_info("sockname")[0]
            body = build_sdp(path, stream.sps, stream.pps, address)
            return Response(200, headers, body)

        if request.method == "SETUP":
            return self._setup(request, writer)
        if request.method == "PLAY":
            return self._play(request)
        if request.method == "PAUSE":
            return self._pause(request)
        if request.method == "TEARDOWN":
            return self._teardown(request)
        
        return Response(501)


    def _setup(self, request: Request, writer: asyncio.StreamWriter) -> Response:
        path, _, track = urlsplit(request.uri).path.strip("/").rpartition("/")
        stream = self.streams.get("/" + path)
        if stream is None or track != "trackID=0":
            return Response(404)
        if "session" in request.headers:    # we don't support changing a session
            return Response(455)
        channels = parse_interleaved(request.headers.get("transport", ""))
        if channels is None:
            return Response(461)

        session = Session(stream, channels, writer)
        self.sessions[session.id] = session
        return Response(200, {
            "Transport": f"RTP/AVP/TCP;unicast;interleaved={channels[0]}-{channels[1]}",
            "Session": session.id,
        })

    def _find_session(self, request: Request) -> Session | None:
        session_id = request.headers.get("session", "").split(";")[0]
        return self.sessions.get(session_id)

    def _end_session(self, session: Session) -> None:
        if session.task:
            session.task.cancel()      # stop sending video
        self.sessions.pop(session.id, None)

    def _play(self, request: Request) -> Response:
        session = self._find_session(request)
        if session is None:
            return Response(454)
        if not session.stream.frames:
            return Response(503)
        if session.task is None or session.task.done():
            session.task = asyncio.create_task(play(session))
        session.state = "playing"

        base = request.uri.rstrip("/").removesuffix("/trackID=0")
        return Response(200, {
            "Session": session.id,
            "Range": f"npt={session.position / session.stream.fps:.3f}-",
            "RTP-Info": f"url={base}/trackID=0;seq={session.rtp.sequence};"
                        f"rtptime={session.timestamp & 0xFFFFFFFF}",
        })

    def _pause(self, request: Request) -> Response:
        session = self._find_session(request)
        if session is None:
            return Response(454)
        if session.state != "playing":
            return Response(455)
        session.task.cancel()      # stop sending; position and timestamp are kept
        session.task = None
        session.state = "ready"
        return Response(200, {"Session": session.id})

    def _teardown(self, request: Request) -> Response:
        session = self._find_session(request)
        if session is None:
            return Response(454)
        self._end_session(session)
        return Response(200)
