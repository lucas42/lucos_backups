"""/_info leaves out one-off file names and error text; they're logged."""
import datetime
import json
from unittest.mock import MagicMock

from tests.test_server_refresh_cooldown import _make_handler, server_module  # noqa: F401
from tests.test_tracking_missing_originals import _make_backup_data, _make_host, run_fetch, tracking  # noqa: F401


def _checks(server_module, volumes, one_offs):
    handler = _make_handler(server_module, method="GET")
    broken_host = MagicMock(domain="host_one.example")
    server_module.getAllInfo.return_value = {
        "update_time": datetime.datetime.now(datetime.timezone.utc),
        "notInConfig": ["vol_one", "vol_two"],
        "notOnHost": ["vol_three"],
        "hostsFailedTracking": {broken_host: "error_detail"},
        "backupsWithoutOriginals": volumes + one_offs,
        "volumesWithoutOriginals": volumes,
        "backups": [], "hosts": {}, "volumes": [],
    }
    handler.infoController()
    body = handler.wfile.write.call_args[0][0].decode("utf-8")
    assert "error_detail" not in body and "one_off_name" not in body
    return json.loads(body)["checks"]


def test_failing_checks_name_volumes_and_hosts(server_module):
    checks = _checks(server_module, ["host_two/vol_four"], ["host_two/one_off_name"])
    assert checks["volume-config"]["debug"] == "Volumes missing from lucos_configy: vol_one, vol_two"
    assert checks["volume-host"]["debug"] == "Volumes not found on host: vol_three"
    assert checks["host-tracking-failures"]["debug"] == "Hosts which failed tracking: host_one.example"
    assert checks["backup-without-original"]["debug"] == "Backups without originals: host_two/vol_four (copies on: ), 1 one-off file(s)"


def test_one_off_files_alone_are_counted(server_module):
    checks = _checks(server_module, [], ["host_two/one_off_name"])
    assert checks["backup-without-original"]["ok"] is False
    assert checks["backup-without-original"]["debug"] == "Backups without originals: 1 one-off file(s)"


def test_tracking_run_logs_detail(tracking, capsys):
    host = _make_host()
    host.getData.return_value["volumes"] = [{"name": "vol_new", "source_host": "avalon", "known": False}]
    host.getData.return_value["backups"] = [_make_backup_data("vol_gone"), _make_backup_data("one_off_name", backup_type="one-off")]
    run_fetch(tracking, [host], configy_volumes={"vol_gone": {}})

    output = capsys.readouterr().out
    assert "Volume vol_new on avalon is missing from lucos_configy" in output
    assert "Backup without original: avalon/vol_gone" in output
    assert "Backup without original: avalon/one_off_name" in output
