import asyncio
import struct

from .rtp import fragment
from .session import Session


def send_frame(session: Session, frame: list[bytes]) -> None:
    payloads = [piece for nal in frame for piece in fragment(nal)]
    for i, payload in enumerate(payloads):
        marker = i == len(payloads) - 1
        packet = session.rtp.packet(payload, session.timestamp, marker)
        prefix = struct.pack("!cBH", b"$", session.channels[0], len(packet))
        session.writer.write(prefix + packet)


async def play(session: Session) -> None:
    stream = session.stream
    loop = asyncio.get_running_loop()
    next_time = loop.time()
    try:
        while True:
            if session.position >= len(stream.frames):
                if not stream.loop:
                    break
                session.position = 0
            if not stream.paused:
                send_frame(session, stream.frames[session.position])
                session.position += 1
                await session.writer.drain()
            session.timestamp += round(90000 / stream.fps)
            next_time += 1 / stream.fps
            await asyncio.sleep(max(0, next_time - loop.time()))
    except ConnectionError:
        pass