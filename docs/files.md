# Serving files

```python
movie = server.add_stream("/movie")
movie.set_file("movie.mp4")
```

| `set_file()` argument | Default | Meaning |
|---|---|---|
| `file` | | The video or container file |
| `audio` | `None` | A sound file to add, or to use instead of the file's own sound |
| `loop` | `True` | Start again at the end |
| `fps` | `25` | Frame rate, for raw video files only |
| `in_memory` | `False` | Hold the file in memory |

## Container files

A container file holds video and sound together in one file. You can serve these types as they are: `.mp4`, `.m4v`, `.mkv`, `.mov`, `.webm` and `.avi`. First install the extra:

```
pip install "rtsp-server[files]"
```

The server does not convert anything, so the video and sound inside the file must already be in one of these formats:

| Inside the file | Supported formats |
|---|---|
| Video | H.264, H.265, MJPEG |
| Sound | AAC (LC or HE), Opus, MP3, G.711, G.722, G.726, PCM |

If the file holds anything else, `set_file()` raises an error. For example, a movie with AC-3 or DTS sound is refused.

You do not need to set `fps`, because the file already stores when to show each frame. Videos with B-frames work too.

## Raw video files

The codec comes from the file name.

| Video | File | Needs `[files]` |
|---|---|---|
| H.264 (Annex B) | `.h264`, `.264` | no |
| H.265 (Annex B) | `.h265`, `.265`, `.hevc` | no |
| MJPEG | `.mjpeg`, `.mjpg` | yes |
| MPEG transport stream | `.ts` | yes |

For another file name, give the codec when you create the stream:

```python
stream = server.add_stream("/test", codec="h264")
stream.set_file("video.bin")
```

For H.264, H.265 and MJPEG, set `fps` to match the video exactly, or sound and picture drift apart (for 29.97 use `fps=30000/1001`).

**MJPEG** pictures must be baseline JPEG, 4:2:0 or 4:2:2, use the standard Huffman tables and be at most 2040 pixels a side. Make width and height multiples of 8, or players may show a few extra pixels at the edges. It needs far more bandwidth than H.264.

**Transport streams** are sent as they are, with whatever sound they hold, so `fps` and `audio` are not used.

## Adding sound

```python
stream = server.add_stream("/test")
stream.set_file("video.h264", audio="sound.aac")
```

The file name picks the format:

| Sound | File | Needs `[files]` |
|---|---|---|
| AAC-LC | `.aac` (ADTS) | no |
| Opus | `.opus`, `.ogg` | no |
| MP3 | `.mp3` | yes |
| L16 or L24 (uncompressed) | `.wav` | no |
| G.711 PCMA | `.al` | no |
| G.711 PCMU | `.ul` | no |
| G.722 | `.g722` | no |
| G.726, 32 kbit/s | `.g726` | no |

- The video sets the length: longer sound is cut off, and shorter sound leaves silence.
- WAV files holding G.722, G.726 or G.711 also work, with `[files]`.
- Uncompressed sound keeps full quality but uses more bandwidth: about 1.5 Mbps for 16 bit stereo at 48,000 Hz.
- G.711 and G.726 sound like a phone call. G.722 is clearer but mono.

## Seeking

Viewers can seek in files. Playback starts at the keyframe at or before the requested time, so the closer the keyframes in the file, the more precise that is.

## Memory and disk

Files stay on disk and are read as they are played, so a long movie takes little memory. `set_file()` reads the file once to find the frames.

A few formats are first rewritten into a temporary file, which needs free disk space: MJPEG video, `.opus` and `.ogg` files, and uncompressed, G.711, G.722 or G.726 sound inside a container.

Do not change or delete a file while it is being served: remove its stream first.

With `in_memory=True` the file is held in memory instead:

```python
clip = server.add_stream("/clip")
clip.set_file("clip.mp4", in_memory=True)
```

Playing then never waits for the disk, and the file can be changed or deleted afterwards. The cost is memory at least the size of the file, so use it for small files, or for ones on a slow or network drive.
