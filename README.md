# rtsp-server

An RTSP 1.0 ([RFC 2326](https://www.rfc-editor.org/rfc/rfc2326)) server library for Python. Serve a video file, or your own live frames, to players such as VLC, mpv and ffplay.

- No dependencies for raw files and live H.264 or H.265
- Video: H.264, H.265, MJPEG, MPEG-TS
- Audio: AAC, Opus, MP3, G.711, G.722, G.726, L16, L24
- Several streams and viewers, seeking, multicast and password protection

## Install

Python 3.10 or newer is needed.

```
pip install rtsp-server
```

MP4, MKV and other container files, MJPEG, MPEG-TS files and MP3 also need [PyAV](https://pypi.org/project/av/):

```
pip install "rtsp-server[files]"
```

## Quick start

### Serve a file

```python
from rtsp_server import RTSPServer

server = RTSPServer()
movie = server.add_stream("/movie")
movie.set_file("movie.mp4")
server.run()   # until Ctrl+C
```

Play it:

```
ffplay rtsp://127.0.0.1:8554/movie
```

### Stream live

```python
from rtsp_server import RTSPServer

server = RTSPServer()
camera = server.add_stream("/cam", codec="h264")
server.start()                 # runs in the background

for frame in my_frames():      # your own encoder or camera
    camera.send_frame(frame)   # one encoded frame, as bytes

server.stop()
```

## Guides

| Guide | What is in it |
|---|---|
| [Serving files](https://github.com/Adithya5434/rtsp-server/blob/main/docs/files.md) | File formats, adding sound, memory use, ffmpeg commands |
| [Live streaming](https://github.com/Adithya5434/rtsp-server/blob/main/docs/live.md) | Sending video and audio from your own code |
| [Multicast](https://github.com/Adithya5434/rtsp-server/blob/main/docs/multicast.md) | One copy of the stream for many viewers |
| [Examples](https://github.com/Adithya5434/rtsp-server/tree/main/examples) | Complete scripts |

## API

### Server

| Call | What it does |
|---|---|
| `RTSPServer(host="127.0.0.1", port=8554, session_timeout=60, username=None, password=None, max_connections=100)` | Creates a server |
| `server.start()`, `server.stop()` | Runs in the background, then stops |
| `server.run()` | Runs until Ctrl+C |
| `server.is_running` | `True` while the server is running |
| `server.add_stream(path, codec=None, audio_codec=None, multicast=False, audio_rate=48000, audio_channels=2)` | Creates a stream and returns it |
| `server.remove_stream(path)` | Removes a stream and disconnects its viewers |
| `server.streams` | The streams, by path |

### Stream

| Call | What it does |
|---|---|
| `stream.set_file(file, audio=None, loop=True, fps=25, in_memory=False)` | Serves a file. Works once, and not on a live stream |
| `stream.send_frame(data, timestamp=None)` | Sends one video frame (live) |
| `stream.send_audio(data, timestamp=None)` | Sends audio (live, with `audio_codec`) |
| `stream.pause()`, `stream.resume()` | Stops and restarts sending to all viewers |
| `stream.remove()` | Same as `server.remove_stream()` |
| `stream.viewers` | Number of viewers playing |
| `stream.ready` | `True` once viewers can connect |
| `stream.duration` | Length of the file in seconds; `None` for live |

## Using it on your network

By default only your own computer can connect. To let other devices in, listen on all addresses and set a password (Digest authentication):

```python
server = RTSPServer(host="0.0.0.0", username="admin", password="choose-your-own")
```

```
ffplay rtsp://admin:choose-your-own@192.168.1.5:8554/movie
```

**The video and audio are not encrypted**, so do not expose the server to the internet.

## Development

Get the code, install it with the test tools and run the tests:

```
git clone https://github.com/Adithya5434/rtsp-server.git
cd rtsp-server
pip install -e ".[test]"
pytest
```

The tests that use ffmpeg are skipped if it is not installed.

## License

MIT, see [LICENSE](https://github.com/Adithya5434/rtsp-server/blob/main/LICENSE).
