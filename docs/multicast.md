# Multicast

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
