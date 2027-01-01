"""/_info gives counts only; the names are logged after each tracking run."""
import datetime
import json

from tests.test_server_refresh_cooldown import _make_handler, server_module  # noqa: F401
from tests.test_tracking_missing_originals import _make_backup_data, _make_host, run_fetch, tracking  # noqa: F401


def test_failing_checks_report_counts_not_names(server_module):
    handler = _make_handler(server_module, method="GET")
    data = {
        "update_time": datetime.datetime.now(datetime.timezone.utc),
        "notInConfig": ["vol_one", "vol_two"],
        "notOnHost": ["vol_three"],
        "hostsFailedTracking": {"host_one": "error_detail"},
        "backupsWithoutOriginals": ["host_two/vol_four"],
        "backups": [], "hosts": {}, "volumes": [],
    }
    server_module.getAllInfo.return_value = data
    handler.infoController()

    body = handler.wfile.write.call_args[0][0].decode("utf-8")
    checks = json.loads(body)["checks"]
    assert checks["volume-config"]["debug"] == "2 volume(s) missing from lucos_configy"
    assert checks["volume-host"]["debug"] == "1 volume(s) not found on host"
    assert checks["host-tracking-failures"]["debug"] == "1 host(s) failed tracking"
    assert checks["backup-without-original"]["debug"] == "1 backup(s) without originals"
    for name in ("vol_one", "vol_three", "vol_four", "host_one", "error_detail"):
        assert name not in body


def test_tracking_run_logs_names(tracking, capsys):
    host = _make_host()
    host.getData.return_value["backups"] = [_make_backup_data("vol_gone")]
    broken_host = _make_host(name="xwing", domain="xwing.example", fail=True)
    run_fetch(tracking, [host, broken_host], configy_volumes={"vol_gone": {}})

    output = capsys.readouterr().out
    assert "Backups without originals: avalon/vol_gone" in output
    assert "Hosts which failed tracking: xwing.example: SSH timeout" in output
