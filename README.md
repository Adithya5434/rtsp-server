# rtsp-server

A small RTSP 1.0 ([RFC 2326](https://www.rfc-editor.org/rfc/rfc2326)) server library for Python. It streams H.264, H.265, MJPEG and MPEG-TS, with AAC, Opus, MP3, G.711, G.722, G.726 or uncompressed audio, to players such as ffplay, mpv and VLC, and has no dependencies outside the standard library (some formats need PyAV, an optional extra).

> Early version (0.x). The API may change.

## Features

- Stream H.264, H.265, MJPEG or MPEG-TS, from a file or from your own code
- Read MP4, MKV, MOV, WebM and AVI files directly
- Play, pause and seek (seeking works on files)
- AAC, Opus, MP3, G.711, G.722, G.726, L16 or L24 audio, from a file or from your own code
- RTP over UDP or over the RTSP TCP connection
- Several streams and several viewers at once
- Multicast for local networks (off unless you turn it on)

## Install

Python 3.10 or newer is needed.

```
pip install rtsp-server
```

Some formats also need PyAV: MPEG-TS files, MJPEG, MP4, MKV, MOV, WebM and AVI files, MP3 (files and live), and WAV files holding G.722, G.726 or G.711. To install it too:

```
pip install "rtsp-server[files]"
```

## Stream a file

```python
from rtsp_server import RTSPServer

server = RTSPServer()
stream = server.add_stream("/test")
stream.set_file("video.h264", fps=25)
server.run()   # until Ctrl+C
```

Then play it:

```
ffplay rtsp://127.0.0.1:8554/test
```

An MP4, MKV, MOV or WebM file works directly, with its sound (needs `[files]`, see Install):

```python
movie = server.add_stream("/test")
movie.set_file("movie.mp4")
```

The video in it must be H.264, H.265 or MJPEG, and the audio AAC (LC or HE), Opus, MP3, G.711, G.722, G.726 or PCM. Nothing is converted. `fps` is not needed, since the file has its own timing, and B-frames are fine.

Files of any kind stay on disk and are read as they are played, so a long movie takes little memory. `set_file()` reads the file once to find the frames. MP4, MKV and other containers are read in place too. A few formats have to be rewritten into a temporary file first, which needs free disk space: MJPEG video, `.opus` and `.ogg` files, and uncompressed, G.711, G.722 or G.726 sound inside a container. Do not change or delete a file while it is being served: remove its stream first.

With `in_memory=True` the file is held in memory instead:

```python
clip = server.add_stream("/clip")
clip.set_file("clip.mp4", in_memory=True)
```

Playing then never waits for the disk, and the file can be changed or deleted afterwards without affecting the stream. The cost is memory at least the size of the file, so use it for small files, or for ones on a slow or network drive.

Otherwise the file must be raw H.264 (`.h264`) or H.265 (`.h265`, `.hevc`) in Annex B form, not MP4. Set `fps` to match the video exactly, or sound and picture drift apart (for 29.97 use `fps=30000/1001`). To convert a video with ffmpeg:

```
ffmpeg -i input.mp4 -an -c:v libx264 -pix_fmt yuv420p -bf 0 -g 25 -r 25 -f h264 video.h264
```

For H.265:

```
ffmpeg -i input.mp4 -an -c:v libx265 -pix_fmt yuv420p -x265-params bframes=0:keyint=25 -r 25 -f hevc video.h265
```

MJPEG (what many webcams produce) needs `[files]`. A raw `.mjpeg` file is JPEG pictures one after another; set `fps` for it:

```
ffmpeg -i input.mp4 -an -c:v mjpeg -huffman default -pix_fmt yuvj420p -q:v 5 -f mjpeg video.mjpeg
```

The pictures must be baseline JPEG, 4:2:0 or 4:2:2, use the standard Huffman tables and be at most 2040 pixels a side. Make width and height multiples of 8, or players may show a few extra pixels at the edges. It needs far more bandwidth than H.264.

An MPEG transport stream (`.ts`, 188-byte packets) is sent as it is, with whatever sound it holds; reading the file needs `[files]`. `fps` and `audio` are not used:

```
ffmpeg -i input.mp4 -c:v libx264 -g 25 -c:a aac -f mpegts video.ts
```

Viewers can seek in files, but not in live streams. Playback starts at the keyframe at or before the requested time, so the file's keyframe spacing (`-g` above) sets how precise that is.

To add sound to a raw video file, give an audio file as well:

```python
stream = server.add_stream("/test")
stream.set_file("video.h264", audio="sound.aac")
```

The file name picks the format:

| Sound | File | Needs `[files]` | Make it with `ffmpeg -i input.mp4 -vn ...` |
|---|---|---|---|
| AAC-LC | `.aac` (ADTS) | no | `-c:a aac -f adts sound.aac` |
| Opus | `.opus`, `.ogg` | no | `-c:a libopus sound.opus` |
| MP3 | `.mp3` | yes | `-c:a libmp3lame sound.mp3` |
| Uncompressed, 16 bit (L16) or 24 bit (L24) | `.wav` | no | `-c:a pcm_s16le sound.wav` |
| G.711 PCMA | `.al` | no | `-ac 1 -ar 8000 -f alaw sound.al` |
| G.711 PCMU | `.ul` | no | `-ac 1 -ar 8000 -f mulaw sound.ul` |
| G.722 | `.g722` | no | `-ac 1 -ar 16000 -f g722 sound.g722` |
| G.726, 32 kbit/s | `.g726` | no | `-ac 1 -ar 8000 -c:a g726le -b:a 32k -f g726le sound.g726` |

- WAV files holding G.722, G.726 or G.711 also work, with `[files]`.
- Uncompressed audio keeps full quality but uses much more bandwidth: about 1.5 Mbps for 16 bit stereo at 48,000 Hz.
- G.711 and G.726 sound like a phone call, and G.722 is clearer but mono.
- The video sets the length: longer audio is cut off, and shorter audio leaves silence.

## Send frames yourself

```python
server = RTSPServer()
camera = server.add_stream("/cam", codec="h264")
server.start()                 # runs in the background

for frame in my_frames():      # your own source
    camera.send_frame(frame)   # one encoded frame, as bytes

server.stop()
```

Frames must already be encoded in the stream's codec, `h264` or `h265` (raw images will not work), with start codes and without B-frames. A new viewer waits for the next keyframe, so send one every second or two, with the parameter sets (SPS and PPS, plus VPS for H.265) before the first. Viewers cannot connect until these have arrived.

For MJPEG use `codec="mjpeg"` (needs `[files]`) and pass `send_frame()` one JPEG picture at a time.

For MPEG-TS use `codec="mpegts"` and pass `send_frame()` pieces of the transport stream, cut anywhere. It needs no extra install.

For sound, add `audio_codec="aac"` and call `send_audio()` with AAC in ADTS form, one or more whole frames at a time:

```python
camera = server.add_stream("/cam", codec="h264", audio_codec="aac")
...
camera.send_frame(video_frame)
camera.send_audio(aac_frames)
```

For G.711 use `audio_codec="pcma"` or `"pcmu"` and pass `send_audio()` any number of raw samples.

For uncompressed audio use `audio_codec="l16"` or `"l24"`, say what your samples are with `audio_rate` and `audio_channels`, and pass `send_audio()` raw little-endian samples, ideally about 20 ms at a time:

```python
camera = server.add_stream("/cam", codec="h264", audio_codec="l16",
                           audio_rate=48000, audio_channels=1)
```

For Opus use `audio_codec="opus"` (with `audio_channels=1` for mono) and pass `send_audio()` one Opus packet at a time, as your encoder produces them.

For `"g722"` or `"g726"` (also `"g726-16"`, `"g726-24"`, `"g726-40"`) pass encoded bytes. For `"mp3"` (needs `[files]`) pass pieces of an MP3 stream, cut anywhere.

Send live audio at the speed it was recorded. If it arrives faster than that, its timestamps run ahead of the video.

Viewers cannot connect until the video settings (and for AAC, the first audio) have arrived. If your source gives capture times, pass them as `timestamp` to both methods (seconds, on the same clock) for exact sync. [examples/live_audio.py](https://github.com/Adithya5434/rtsp-server/blob/main/examples/live_audio.py) feeds two files in as if they were live.

See [examples/live_stream.py](https://github.com/Adithya5434/rtsp-server/blob/main/examples/live_stream.py) for a complete example.

## API

| Call | What it does |
|---|---|
| `RTSPServer(host="127.0.0.1", port=8554, session_timeout=60, username=None, password=None)` | Creates a server |
| `server.add_stream(path, codec=None, audio_codec=None, multicast=False, audio_rate=48000, audio_channels=2)` | Creates a stream and returns it. Then give it a file, or feed it live. Live streaming needs `codec="h264"`, `"h265"` (or `"hevc"`), `"mjpeg"` or `"mpegts"` |
| `stream.set_file(file, audio=None, loop=True, fps=25, in_memory=False)` | Serves a file on the stream. The codec comes from the file; for an unusual extension, give `codec` to `add_stream()`. Works once, and not on a live stream |
| `server.remove_stream(path)` | Removes a stream and disconnects its viewers |
| `server.run()` | Runs until Ctrl+C |
| `server.start()`, `server.stop()` | Runs in the background, then stops |
| `server.is_running` | `True` while the server is running |
| `stream.send_frame(data, timestamp=None)` | Sends one frame (live streams). `timestamp` is in seconds |
| `stream.send_audio(data, timestamp=None)` | Sends audio (live streams with `audio_codec` `"aac"`, `"pcma"`, `"pcmu"`, `"l16"`, `"l24"`, `"opus"`, `"mp3"`, `"g722"` or `"g726"`) |
| `stream.pause()`, `stream.resume()` | Stops and restarts sending to all viewers |
| `stream.viewers` | Number of viewers playing |
| `stream.remove()` | Same as `server.remove_stream()` |


## Multicast

With multicast the server sends each packet once, however many viewers there are. It is off by default:

```python
server = RTSPServer(host="0.0.0.0")
stream = server.add_stream("/test", multicast=True)
stream.set_file("video.h264")
```

The player has to ask for it (other viewers still get their own copy):

```
ffplay -rtsp_transport udp_multicast rtsp://192.168.1.5:8554/test
mpv --rtsp-transport=udp_multicast rtsp://192.168.1.5:8554/test
```

- Multicast viewers share one picture, so they cannot seek, and pausing only stops it for everyone when the last one pauses.
- It reaches your local network only, and Wi-Fi often handles it badly. With the default `host="127.0.0.1"` it stays on your computer.
- The password protects the RTSP requests only. Anyone on the network who joins the group can receive the video.

## Password

Without a password, anyone who can reach the port can watch. To require one (Digest authentication):

```python
server = RTSPServer(host="0.0.0.0", username="admin", password="choose-your-own")
```

```
ffplay rtsp://admin:choose-your-own@192.168.1.5:8554/test
```

**The video is not encrypted**, so do not expose the server to the internet.

## Tests

From a copy of the repository:

```
pip install -e ".[test]"
pytest
```

The tests that use ffmpeg are skipped if it is not installed.

## TODO

- [x] Seeking
- [x] RTCP sender reports
- [x] Authentication (Digest)
- [x] H.265 video
- [x] AAC audio from files
- [x] Live audio (AAC)
- [x] G.711 audio
- [x] L16 and L24 audio
- [x] Opus audio
- [x] G.722, G.726 and MP3 audio
- [x] MJPEG video
- [x] MPEG-TS
- [ ] AV1
- [x] Multicast

## License

MIT, see [LICENSE](https://github.com/Adithya5434/rtsp-server/blob/main/LICENSE).
