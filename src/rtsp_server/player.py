import asyncio
import math

from . import aac
from .rtp import MAX_PAYLOAD
from .session import AUDIO, VIDEO, Session, Track


def send_packets(track: Track, payloads: list[bytes], clock: float,
                 due: float | None, mark_all: bool = False) -> None:
    timestamp = track.timestamp(clock)
    for i, payload in enumerate(payloads):
        marker = mark_all or i == len(payloads) - 1
        track.send(track.rtp.packet(payload, timestamp, marker, due))
    track.report_if_due()


def send_video(session: Session, frame: list[bytes], clock: float,
               due: float | None = None) -> None:
    track = session.tracks.get(VIDEO)
    if track:                          # the viewer may have set up audio only
        fragment = session.stream.format.fragment
        payloads = [piece for nal in frame for piece in fragment(nal, MAX_PAYLOAD)]
        send_packets(track, payloads, clock, due)


def send_audio(session: Session, frame: bytes, clock: float, due: float) -> None:
    track = session.tracks.get(AUDIO)
    if track:
        payloads = aac.packets(frame, MAX_PAYLOAD)
        # The marker goes on the packet that completes a frame
        send_packets(track, payloads, clock, due, mark_all=len(payloads) == 1)


async def play(session: Session) -> None:
    stream = session.stream
    session.need_keyframe = True
    for track in session.tracks.values():
        track.next_report = 0.0        # report right after the first frame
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
    """Send frames as send_frame() and send_audio() deliver them."""
    loop = asyncio.get_running_loop()
    latest = anchor = None
    while True:
        kind, frame, when = await session.queue.get()
        if latest is None:
            latest, anchor = when, loop.time() - when
        session.played += max(0, when - latest)
        latest = max(latest, when)
        # One link between media time and real time for both tracks, so that
        # their sender reports agree even if audio arrives in bursts
        send = send_video if kind == "video" else send_audio
        send(session, frame, when, anchor + when)
        await session.flush()


async def _play_file(session: Session) -> None:
    """Send video and audio frames in time order, each when it is due."""
    stream = session.stream
    audio = stream.audio
    loop = asyncio.get_running_loop()
    anchor = loop.time() - session.clock      # real time when the clock read 0
    while True:
        video_at = audio_at = math.inf
        if session.position < len(stream.frames):
            video_at = session.position / stream.fps
        if audio and session.audio_position < len(audio.frames):
            at = session.audio_position * audio.frame_duration
            if at < stream.duration:          # the video decides the length
                audio_at = at

        if video_at == audio_at == math.inf:  # end of the file
            session.origin += stream.duration
            session.position = session.audio_position = 0
            if not stream.loop:
                session.advance(session.origin)
                session.state = "ready"
                return
            continue

        clock = session.origin + min(video_at, audio_at)
        session.advance(clock)
        due = anchor + clock
        await asyncio.sleep(max(0, due - loop.time()))
        if video_at <= audio_at:
            if not stream.paused:
                send_video(session, stream.frames[session.position], clock, due)
            session.position += 1
        else:
            if not stream.paused:
                send_audio(session, audio.frames[session.audio_position], clock, due)
            session.audio_position += 1
        if stream.paused:
            session.touch()           # our silence, not the viewer's
        else:
            await session.flush()
