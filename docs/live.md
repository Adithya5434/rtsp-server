# Live streaming

Create a stream with a codec, then send it frames. `send_frame()` and `send_audio()` are safe to call from any thread.

```python
server = RTSPServer()
camera = server.add_stream("/cam", codec="h264")
server.start()

for frame in my_frames():      # your own source
    camera.send_frame(frame)

server.stop()
```

## Video

The frames must already be encoded; raw images will not work.

| `codec` | What to pass to `send_frame()` |
|---|---|
| `"h264"`, `"h265"` (or `"hevc"`) | One frame, with start codes and without B-frames |
| `"mjpeg"` (needs `[files]`) | One JPEG picture |
| `"mpegts"` | Pieces of a transport stream, cut anywhere |

For H.264 and H.265, a new viewer waits for the next keyframe, so send one every second or two. Send the parameter sets (SPS and PPS, plus VPS for H.265) before the first one. Viewers cannot connect until these have arrived.

## Audio

Add `audio_codec` and call `send_audio()`:

```python
camera = server.add_stream("/cam", codec="h264", audio_codec="aac")
...
camera.send_frame(video_frame)
camera.send_audio(aac_frames)
```

| `audio_codec` | What to pass to `send_audio()` |
|---|---|
| `"aac"` | One or more whole frames in ADTS form |
| `"opus"` | One Opus packet |
| `"pcma"`, `"pcmu"` (G.711) | Any number of samples |
| `"l16"`, `"l24"` (uncompressed) | Raw little-endian samples, ideally about 20 ms at a time |
| `"g722"`, `"g726"` (also `"g726-16"`, `"g726-24"`, `"g726-40"`) | Any number of encoded bytes |
| `"mp3"` (needs `[files]`) | Pieces of an MP3 stream, cut anywhere |

For uncompressed audio, say what your samples are:

```python
camera = server.add_stream("/cam", codec="h264", audio_codec="l16",
                           audio_rate=48000, audio_channels=1)
```

For mono Opus use `audio_channels=1`. MPEG-TS carries its own sound, so it takes no `audio_codec`.

With AAC, viewers cannot connect until the first audio has arrived too.

## Timing

Send audio at the speed it was recorded. If it arrives faster, its timestamps run ahead of the video.

If your source gives capture times, pass them as `timestamp` to both methods (seconds, on the same clock) for exact sync.

## Examples

- [live_stream.py](https://github.com/Adithya5434/rtsp-server/blob/main/examples/live_stream.py): video
- [live_audio.py](https://github.com/Adithya5434/rtsp-server/blob/main/examples/live_audio.py): video and audio, fed from two files as if they were live
