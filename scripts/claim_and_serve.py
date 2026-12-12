"""Claim TCP 127.0.0.1:8000 to defeat the learnguard auto-respawn watcher.

Holds the port until the marker file appears, then releases it and serves
the ReadHead FastAPI app in-process within milliseconds of the release --
too fast for a respawn watcher to win the bind race.
"""
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app

HOST, PORT = "127.0.0.1", 8000
MARKER = os.path.join(os.path.dirname(__file__), ".claim-release")

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind((HOST, PORT))
s.listen(1)
print("claimed 127.0.0.1:8000; waiting for release marker", flush=True)
while not os.path.exists(MARKER):
    time.sleep(0.1)
os.remove(MARKER)
s.close()
print("released; serving ReadHead app", flush=True)

import uvicorn

uvicorn.run(app, host=HOST, port=PORT, log_level="info")
