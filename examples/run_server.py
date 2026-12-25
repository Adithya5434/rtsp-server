import logging

from rtsp_server import RTSPServer

logging.basicConfig(level=logging.INFO)
server = RTSPServer()
server.add_stream("/test", file="test.h264", loop=False)
server.run()