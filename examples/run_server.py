import logging

from rtsp_server import RTSPServer

logging.basicConfig(level=logging.INFO)
server = RTSPServer(username="admin", password="test123")
stream = server.add_stream("/test")
stream.set_file("test.h264")
server.run()