"""The tracking run and config fetch each refuse to overlap, and release their lock afterwards."""
import sys
from unittest.mock import MagicMock, mock_open, patch

import pytest

from tests.test_tracking_retry import tracking  # noqa: F401


@pytest.fixture(scope="module")
def config():
    """Import utils.config with a saved config to read, so nothing is fetched."""
    yaml = MagicMock()
    yaml.safe_load.return_value = {"hosts": {}, "volumes": {}}
    sys.modules.pop("utils.config", None)
    with patch.dict("sys.modules", {"yaml": yaml, "requests": MagicMock(), "schedule_tracker": MagicMock()}), \
         patch("builtins.open", mock_open()):
        import utils.config
    yield utils.config
    sys.modules.pop("utils.config", None)


@pytest.fixture(params=[("tracking", "_tracking_lock", "fetchAllInfo", "_runTracking"), ("config", "_config_lock", "fetchConfig", "_runConfigFetch")], ids=["tracking", "config"])
def job(request):
    module, lock, run, work = request.param
    module = request.getfixturevalue(module)
    return getattr(module, lock), getattr(module, run), module, work


def test_call_while_running_does_nothing(job):
    lock, run, module, work = job
    assert lock.acquire(timeout=5), "lock was left held"
    try:
        with patch.object(module, work) as mock_work:
            assert run() is False
    finally:
        lock.release()
    mock_work.assert_not_called()


def test_lock_released_when_run_raises(job):
    lock, run, module, work = job
    with patch.object(module, work, side_effect=RuntimeError("failed")):
        with pytest.raises(RuntimeError):
            run()
    assert not lock.locked()
