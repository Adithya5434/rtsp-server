"""Serve a file and print everything that happens, to test and find problems.

    python examples/debug_server.py movie.mkv
    python examples/debug_server.py video.h264 --fps 30000/1001 --audio sound.aac
    python examples/debug_server.py movie.mp4 --host 0.0.0.0 --user admin --password choose-your-own

Every request is printed, then each viewer as it starts, pauses, seeks or leaves.
Stop it with Ctrl+C.
"""
import argparse
import logging
import time
import warnings
from fractions import Fraction

from rtsp_server import RTSPServer

log = logging.getLogger("debug")


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve one file with debug output.")
    parser.add_argument("file", help="video to serve: .h264, .h265, .mjpeg, .ts, .mp4, .mkv and so on")
    parser.add_argument("--audio", help="sound to add, or to use instead of the file's own")
    parser.add_argument("--fps", type=Fraction, default=Fraction(25), help="for raw video files (default 25)")
    parser.add_argument("--path", default="/test", help="address of the stream (default /test)")
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 lets other devices connect")
    parser.add_argument("--port", type=int, default=8554)
    parser.add_argument("--user", help="ask for this user name")
    parser.add_argument("--password", help="and this password")
    parser.add_argument("--multicast", action="store_true", help="allow multicast viewers")
    parser.add_argument("--in-memory", action="store_true", help="hold the file in memory, not on disk")
    parser.add_argument("--once", action="store_true", help="do not start again at the end")
    return parser.parse_args()


def describe(stream) -> None:
    """Print what the server found in the file."""
    log.info("video: %s, %d frames, %d places to start from, %.1f seconds",
             stream.format.NAME, len(stream.frames), len(stream.keyframes), stream.duration)
    if stream.audio:
        log.info("sound: %s, RTP clock %d, %d channel(s), %d packets, %.1f seconds",
                 stream.audio_codec, stream.audio.sample_rate, stream.audio.channels,
                 len(stream.audio.frames), stream.audio.duration)
    else:
        log.info("sound: none")


def snapshot(server: RTSPServer) -> dict:
    """Where every viewer is now."""
    viewers = {}
    for session in list(server.sessions.values()):
        transports = {"multicast"} if session.broadcast else {
            "udp" if track.udp else "tcp" for track in session.tracks.values()}
        source = session.broadcast.session if session.broadcast else session
        viewers[session.id] = (session.state, "/".join(sorted(transports)), source.played)
    return viewers


def watch(server: RTSPServer) -> None:
    """Report viewers as they change, until the server stops."""
    before, last_report = {}, time.monotonic()
    while server.is_running:
        time.sleep(0.5)
        now = snapshot(server)
        for name, (state, transport, played) in now.items():
            old = before.get(name)
            if old is None:
                log.info("viewer %s joined over %s", name[:6], transport)
            if old is None or old[0] != state:
                log.info("viewer %s is %s at %.1f s", name[:6], state, played)
            elif state == "playing" and abs(played - old[2]) > 2:
                log.info("viewer %s jumped to %.1f s", name[:6], played)
        for name in before.keys() - now.keys():
            log.info("viewer %s left", name[:6])
        if now and time.monotonic() - last_report >= 5:
            last_report = time.monotonic()
            log.debug("positions: %s", ", ".join(
                f"{name[:6]} {played:.1f}s" for name, (_, _, played) in now.items()))
        before = now


def main() -> None:
    args = arguments()
    logging.basicConfig(level=logging.DEBUG, datefmt="%H:%M:%S",
                        format="%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s: %(message)s")
    logging.captureWarnings(True)      # show warnings, such as unclosed sockets
    warnings.simplefilter("default")

    server = RTSPServer(host=args.host, port=args.port, username=args.user, password=args.password)
    log.info("reading %s (a large file can take a minute)", args.file)
    started = time.perf_counter()
    stream = server.add_stream(args.path, multicast=args.multicast)
    stream.set_file(args.file, audio=args.audio, fps=float(args.fps),
                    loop=not args.once, in_memory=args.in_memory)
    log.info("read in %.1f seconds", time.perf_counter() - started)
    describe(stream)

    server.start()
    host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    login = f"{args.user}:PASSWORD@" if args.user else ""
    log.info("play it with:  ffplay rtsp://%s%s:%d%s", login, host, args.port, stream.path)
    try:
        watch(server)
    except KeyboardInterrupt:
        log.info("stopping")
    finally:
        server.stop()


if __name__ == "__main__":
    main()
