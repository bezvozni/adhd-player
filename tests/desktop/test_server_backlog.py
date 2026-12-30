"""A burst of connections to the worker never waits for a connection retry (issue #293).

The worker's accept loop needs Python's GIL to take each connection, so while the worker's other threads keep Python
busy, new connections wait in the kernel's listen queue. With socketserver's default queue of 5 (6 on Linux) the 7th
simultaneous connection was dropped: on Linux its client tried again only after a second, and Windows answers a full
queue with a reset. The page alone opens up to six connections at once; the keys or the exe window add another.

The test holds the accept loop still, the way a busy worker does, and opens a burst of connections at once: the kernel
must take every one of them straight away. Then the server runs and each connection gets its /api/ping answer.
"""
import json
import selectors
import socket
import threading
import time
import unittest
from unittest.mock import patch

import server

BURST = 24   # far more than the page's six plus the keys and the exe window
WAIT = 0.5   # a queued connection is up within milliseconds; a dropped one is retried only after 1 s (Linux)


class ListenBacklogTests(unittest.TestCase):
    def setUp(self):
        with patch.object(server, "PORT", 0):   # the worker's own server, on a free port
            self.httpd = server.open_server()
        self.addCleanup(self.httpd.server_close)
        self.port = self.httpd.server_address[1]

    def connect_burst(self):
        """BURST connections started at once; returns them and those not up within WAIT."""
        clients = []
        for _ in range(BURST):
            client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.addCleanup(client.close)
            client.setblocking(False)
            client.connect_ex(("127.0.0.1", self.port))
            clients.append(client)
        pending = set(clients)
        deadline = time.monotonic() + WAIT
        with selectors.DefaultSelector() as waiting:
            for client in clients:
                waiting.register(client, selectors.EVENT_WRITE)
            while pending and time.monotonic() < deadline:
                for key, _ in waiting.select(max(0.0, deadline - time.monotonic())):
                    waiting.unregister(key.fileobj)
                    pending.discard(key.fileobj)
        # A refused connection (a reset) is also reported as ready: its SO_ERROR tells it apart.
        refused = [c for c in clients if c not in pending and c.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)]
        return clients, len(pending) + len(refused)

    def test_a_burst_is_queued_while_the_worker_is_too_busy_to_accept_it(self):
        clients, waiting = self.connect_burst()
        self.assertEqual(waiting, 0, f"{waiting} of {BURST} simultaneous connections were not taken within {WAIT} s "
                                     f"while the accept loop was busy: they wait for a retry")

        request = f"GET /api/ping HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: close\r\n\r\n".encode()
        for client in clients:
            client.setblocking(True)
            client.settimeout(10)
            client.sendall(request)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        for client in clients:
            answer = b""
            while chunk := client.recv(65536):
                answer += chunk
            head, _, body = answer.partition(b"\r\n\r\n")
            self.assertEqual(head.split(b" ", 2)[1:2], [b"200"], head[:80])
            self.assertIs(json.loads(body)["ok"], True)


if __name__ == "__main__":
    unittest.main()
