"""
Regression test for lucos_backups#374: a slow /refresh-tracking must not block
other requests (healthcheck, /_info). Runs server.py as __main__ on a real socket.
"""
import http.client
import os
import runpy
import socket
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

SERVER_PY = os.path.join(os.path.dirname(__file__), "..", "server.py")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_slow_refresh_does_not_block_other_requests():
    port = _free_port()
    release = threading.Event()
    refresh_started = threading.Event()

    TrackingNotReadyError = type("TrackingNotReadyError", (Exception,), {})
    tracking_stub = MagicMock()
    tracking_stub.TrackingNotReadyError = TrackingNotReadyError
    tracking_stub.getAllInfo.side_effect = TrackingNotReadyError

    def slow_fetch():
        refresh_started.set()
        release.wait(timeout=30)

    tracking_stub.fetchAllInfo.side_effect = slow_fetch

    stubs = {
        "utils.tracking": tracking_stub,
        "utils.auth": MagicMock(),
        "utils.config": MagicMock(),
        "schedule_tracker": MagicMock(),
    }

    server_thread = threading.Thread(
        target=lambda: runpy.run_path(SERVER_PY, run_name="__main__"), daemon=True
    )

    def post_refresh():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("POST", "/refresh-tracking")
        conn.getresponse().read()

    with patch.dict(os.environ, {"PORT": str(port)}), patch.dict("sys.modules", stubs):
        server_thread.start()
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("server did not start")

        refresher = threading.Thread(target=post_refresh, daemon=True)
        refresher.start()
        assert refresh_started.wait(timeout=5), "refresh never started"

        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("GET", "/style.css")
            assert conn.getresponse().status == 200
        finally:
            release.set()
            refresher.join(timeout=5)
