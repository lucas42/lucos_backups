"""Only one tracking run or config fetch happens at a time."""
from unittest.mock import patch

import pytest

from tests.test_server_refresh_cooldown import _make_handler, server_module  # noqa: F401


@pytest.mark.parametrize("controller,fetch", [("refreshTrackingController", "fetchAllInfo"), ("refreshConfigController", "fetchConfig")])
def test_overlapping_refresh_returns_429(server_module, controller, fetch):
    handler = _make_handler(server_module)
    handler.client_address = ("127.0.0.1", 12345)
    server_module._last_config_refresh = None
    with patch.object(server_module, "getAllInfo", side_effect=server_module.TrackingNotReadyError), \
         patch.object(server_module, fetch, return_value=False):
        getattr(handler, controller)()
    assert handler._response_code == 429
    assert server_module._last_config_refresh is None
