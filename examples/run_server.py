import logging

from rtsp_server import RTSPServer

logging.basicConfig(level=logging.INFO)
server = RTSPServer(username="admin", password="test123")
server.add_stream("/test", file="test.h264")
server.run()