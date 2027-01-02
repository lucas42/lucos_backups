"""Only one refresh of each kind runs at a time."""
from unittest.mock import patch

import pytest

from tests.test_server_refresh_cooldown import _make_handler, server_module  # noqa: F401


@pytest.fixture(params=[("refreshTrackingController", "fetchAllInfo", "_tracking_lock"), ("refreshConfigController", "fetchConfig", "_config_lock")], ids=["tracking", "config"])
def refresh(request, server_module):
    controller, fetch, lock = request.param
    handler = _make_handler(server_module)
    server_module._last_config_refresh = None
    with patch.object(server_module, "getAllInfo", side_effect=server_module.TrackingNotReadyError):
        yield getattr(handler, controller), handler, server_module, fetch, getattr(server_module, lock)


def test_overlapping_refresh_returns_429(refresh):
    controller, handler, server_module, fetch, lock = refresh
    assert lock.acquire(blocking=False), "lock was left held"
    try:
        with patch.object(server_module, fetch) as mock_fetch:
            controller()
    finally:
        lock.release()
    assert handler._response_code == 429
    assert handler._headers["Retry-After"] == "60"
    mock_fetch.assert_not_called()
    assert server_module._last_config_refresh is None


@pytest.mark.parametrize("error", [None, RuntimeError("failed")], ids=["success", "failure"])
def test_lock_released_after_refresh(refresh, error):
    controller, handler, server_module, fetch, lock = refresh
    with patch.object(server_module, fetch, side_effect=error):
        controller()
    assert handler._response_code == (500 if error else 303)
    assert not lock.locked()
