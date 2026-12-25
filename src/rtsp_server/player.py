import asyncio

from .rtp import MAX_PAYLOAD
from .session import Session


def send_frame(session: Session, frame: list[bytes], timestamp: int) -> None:
    fragment = session.stream.format.fragment
    payloads = [piece for nal in frame for piece in fragment(nal, MAX_PAYLOAD)]
    for i, payload in enumerate(payloads):
        marker = i == len(payloads) - 1
        session.send(session.rtp.packet(payload, timestamp, marker))
    session.report_if_due()


async def play(session: Session) -> None:
    stream = session.stream
    session.need_keyframe = True
    session.next_report = 0.0                 # report right after the first frame
    while not session.queue.empty():          # drop old live frames
        session.queue.get_nowait()
    stream._viewers.add(session)
    try:
        if stream.file is None:
            await _play_live(session)
        else:
            await _play_file(session)
    except ConnectionError:
        pass
    finally:
        stream._viewers.discard(session)


async def _play_live(session: Session) -> None:
    """Send frames as send_frame() delivers them."""
    previous = None
    while True:
        frame, when = await session.queue.get()
        if previous is not None:
            session.played += when - previous
        previous = when
        send_frame(session, frame, session.timestamp + int(when * 90000))
        await session.flush()


async def _play_file(session: Session) -> None:
    """Send the file's frames at a steady rate."""
    stream = session.stream
    loop = asyncio.get_running_loop()
    next_time = loop.time()
    while True:
        if session.position >= len(stream.frames):
            if not stream.loop:
                session.position = 0
                session.state = "ready"
                return
            session.position = 0
        if stream.paused:
            session.touch()           # our silence, not the viewer's
        else:
            send_frame(session, stream.frames[session.position], session.timestamp)
            session.position += 1
            await session.flush()
        session.timestamp += round(90000 / stream.fps)
        session.played += 1 / stream.fps
        next_time += 1 / stream.fps
        await asyncio.sleep(max(0, next_time - loop.time()))
