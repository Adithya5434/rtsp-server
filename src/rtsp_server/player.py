import asyncio
import math

from .rtp import MAX_PAYLOAD
from .session import AUDIO, VIDEO, Session, Track


def send_packets(track: Track, payloads: list[bytes], clock: float,
                 due: float | None, mark: bool = True) -> None:
    timestamp = track.timestamp(clock)
    for i, payload in enumerate(payloads):
        marker = mark and i == len(payloads) - 1
        track.send(track.rtp.packet(payload, timestamp, marker, due))
    track.report_if_due()


def send_video(session: Session, frame: list[bytes], clock: float,
               due: float | None = None) -> None:
    track = session.tracks.get(VIDEO)
    if track:                          # the viewer may have set up audio only
        fragment = session.stream.format.fragment
        payloads = [piece for nal in frame for piece in fragment(nal, MAX_PAYLOAD)]
        send_packets(track, payloads, clock, due, session.stream.format.MARKS_FRAMES)


def send_audio(session: Session, frame: bytes, clock: float, due: float) -> None:
    track = session.tracks.get(AUDIO)
    if track:
        audio = session.stream.audio
        send_packets(track, audio.packets(frame, MAX_PAYLOAD), clock, due, audio.marks_frames)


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
        if kind == "video":
            send_video(session, frame, when, anchor + when)
        else:                              # audio frames and their offsets
            for offset, piece in frame:
                send_audio(session, piece, when + offset, anchor + when + offset)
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
            video_at = stream.sent_at(session.position)
        if audio and session.audio_position < len(audio.frames):
            at = audio.start(session.audio_position)
            if at < stream.duration - 1e-6:   # the video decides the length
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
        # With B-frames the first frames are sent slightly before their slot
        session.advance(max(clock, session.clock))
        await asyncio.sleep(max(0, anchor + clock - loop.time()))
        if video_at <= audio_at:
            if not stream.paused:
                # Stamped with when it is shown, which may differ from now
                shown = session.origin + stream.shown_at(session.position)
                loops = round((session.played - video_at) / stream.duration)
                send_video(session, stream.frame(session.position, loops), shown, anchor + shown)
            session.position += 1
        else:
            if not stream.paused:
                send_audio(session, audio.frames[session.audio_position], clock, anchor + clock)
            session.audio_position += 1
        if stream.paused:
            session.touch()           # our silence, not the viewer's
        else:
            await session.flush()
